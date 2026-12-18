#!/usr/bin/env python
"""
Replays the edit history of the wiki for a given tool and time range,
ingesting the edits that the regular listener missed.
"""

import re
from time import monotonic
from collections import defaultdict
from datetime import datetime, time

from django.core.management.base import BaseCommand, CommandError
from django.utils.dateparse import parse_date, parse_datetime
from pytz import UTC

from store.models import Batch, Edit, Tool
from store.utils import grouper
from store.wikihistory import WikiHistory


class Command(BaseCommand):
    help = (
        "Replays the edit history between two dates for a single tool, "
        "ingesting edits that the listener missed. Edits already "
        "captured are left untouched."
    )

    BATCH_SIZE = 50
    PROGRESS_EVERY = 20  # batches

    def add_arguments(self, parser):
        parser.add_argument(
            "--tool",
            required=True,
            metavar="SHORTID",
            help="Short id (e.g. OR) or numeric id of the tool to replay edits for",
        )
        parser.add_argument(
            "--start",
            required=True,
            metavar="ISO8601",
            help="Start of the time range, e.g. 2026-12-17T02:00:00Z or 2026-12-17",
        )
        parser.add_argument(
            "--end",
            required=True,
            metavar="ISO8601",
            help="End of the time range, e.g. 2026-12-17T03:00:00Z or 2026-12-17",
        )

    @staticmethod
    def parse_bound(value, name):
        """
        Parses an ISO 8601 datetime, or a plain date (yyyy-mm-dd) which is
        taken as the start (00:00:00) or the end (23:59:59) of that day, in UTC.
        """
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            try:
                day = parse_date(value)
            except ValueError:  # e.g. invalid month
                day = None
            if day is None:
                raise CommandError(f"Invalid {name} date: {value}")
            day_time = time.max if name == "end" else time.min
            return datetime.combine(day, day_time, tzinfo=UTC)
        parsed = parse_datetime(value)
        if parsed is not None:
            if parsed.tzinfo is None:
                return parsed.replace(tzinfo=UTC)
            return parsed.astimezone(UTC)
        raise CommandError(f"Invalid {name} date: {value}")

    @staticmethod
    def known_revisions(tool, changes):
        """
        Returns the ids of the changes made with the tool, and among those
        the ones already captured. The listener stores edits under their
        recent change id, which the replay does not know, so revisions are
        matched by revision id and deletions/restorations by page and time.
        """
        tool_changes = set()
        changes_by_uid = defaultdict(list)
        for change in changes:
            match = tool.match_edit(change)
            if match:
                tool_changes.add(change["id"])
                changes_by_uid[match.uid].append(change)
        known = set()
        for uid, uid_changes in changes_by_uid.items():
            batches = Batch.objects.filter(tool=tool, uid=uid)
            if not batches:
                continue
            revids = [c["revision"]["new"] for c in uid_changes if c["revision"]]
            captured_revids = set(
                Edit.objects.filter(batch__in=batches, newrevid__in=revids).values_list(
                    "newrevid", flat=True
                )
            )
            for change in uid_changes:
                if change["revision"]:
                    if change["revision"]["new"] in captured_revids:
                        known.add(change["id"])
                else:
                    log = Edit.objects.filter(
                        batch__in=batches,
                        changetype=change["log_action"],
                        title=change["title"],
                        timestamp=datetime.fromtimestamp(change["timestamp"], UTC),
                    )
                    if log.exists():
                        known.add(change["id"])
        return tool_changes, known

    def get_tool(self, tool_id):
        try:
            return Tool.objects.get(shortid=tool_id)
        except Tool.DoesNotExist:
            try:
                return Tool.objects.get(id=int(tool_id))
            except (ValueError, Tool.DoesNotExist):
                raise CommandError(f"No tool with short id or id: {tool_id}")

    def handle(self, *args, **options):
        tool = self.get_tool(options["tool"])
        start = self.parse_bound(options["start"], "start")
        end = self.parse_bound(options["end"], "end")
        if end < start:
            raise CommandError("The end date must be after the start date")

        self.stdout.write(
            f"Replaying the history of {tool.name} between {start.isoformat()} and {end.isoformat()}"
        )

        nb_changes = nb_seen = nb_known = 0
        unresolved = []  # ingested edits whose length before the edit is unknown
        history = WikiHistory()
        started = monotonic()
        for i, batch in enumerate(
            grouper(history.changes(start, end), self.BATCH_SIZE)
        ):
            changes_in_batch = [change for change in batch if change]
            nb_changes += len(changes_in_batch)
            tool_changes, known = self.known_revisions(tool, changes_in_batch)
            nb_seen += len(tool_changes)
            nb_known += len(known)
            # edits already captured (under another id) are left untouched
            new_changes = [
                c for c in changes_in_batch if c["id"] in tool_changes - known
            ]
            unresolved.extend(
                c for c in new_changes if c["revision"] and c["length"]["old"] is None
            )
            # other users' edits are ingested too: undos and deletions in the
            # range revert the edits that the listener had missed
            Edit.ingest_edits(
                [c for c in changes_in_batch if c["id"] not in known], tools=[tool]
            )
            if i % self.PROGRESS_EVERY == 0:
                self.stdout.write(
                    f"[{start}] {nb_seen} edits seen so far, {nb_known} already captured"
                )

        if not nb_changes:
            raise CommandError("No change was found in this range")

        self.stdout.write(f"Replayed in {(monotonic() - started) / 60:.0f} minutes")
        nb_resolved = self.resolve_old_lengths(history, unresolved)
        self.stdout.write(
            f"Resolved lengths in {(monotonic() - started) / 60:.0f} minutes"
        )
        self.stdout.write(
            f"Done: {nb_seen} edits by {tool.name} in this range, "
            f"{nb_known} already captured, {nb_seen - nb_known} newly ingested, "
            f"length found before {nb_resolved} of {len(unresolved)} of them."
        )

    @staticmethod
    def resolve_old_lengths(history, changes):
        """
        Fills the length of the page before each of the given ingested edits,
        which was not in the results of the replay, and corrects the total
        diff size of their batches accordingly. Returns the number of
        edits for which it could be found.
        """
        if not changes:
            return 0
        edits = Edit.objects.in_bulk([change["id"] for change in changes])
        sizes = history.sizes_of({change["revision"]["old"] for change in changes})
        delta_by_batch = defaultdict(int)
        resolved = []
        for change in changes:
            edit = edits.get(change["id"])
            size = sizes.get(change["revision"]["old"])
            if edit is not None and size is not None:
                edit.oldlength = size
                resolved.append(edit)
                delta_by_batch[edit.batch_id] -= size
        Edit.objects.bulk_update(resolved, ["oldlength"])
        batches = Batch.objects.in_bulk(delta_by_batch)
        for batch_id, delta in delta_by_batch.items():
            batches[batch_id].total_diffsize += delta
        Batch.objects.bulk_update(batches.values(), ["total_diffsize"])
        return len(resolved)
