#!/usr/bin/env python
"""
Replays the Wikimedia edit stream for a given tool and time range,
ingesting the edits that the regular listener missed.
"""

import re
from datetime import datetime, time, timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils.dateparse import parse_date, parse_datetime
from pytz import UTC

from store.models import Edit, Tool
from store.stream import WikiEditStream
from store.utils import grouper


class Command(BaseCommand):
    help = (
        "Replays the edit stream between two dates for a single tool, "
        "ingesting edits that the listener missed. Edits already "
        "captured are left untouched."
    )

    BATCH_SIZE = 50
    PROGRESS_EVERY = 20  # batches
    # Events of a given second can be delivered slightly after later ones,
    # so keep reading the stream a bit past the end date before stopping.
    MAX_EVENT_DELAY = timedelta(minutes=5)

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

    def parse_date(self, value, name):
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

    def get_tool(self, tool_id):
        try:
            return Tool.objects.get(shortid=tool_id)
        except Tool.DoesNotExist:
            try:
                return Tool.objects.get(id=int(tool_id))
            except (ValueError, Tool.DoesNotExist):
                raise CommandError(f"No tool with short id or id: {tool_id}")

    def edits_in_range(self, stream, start, end):
        """
        Yields the edits of the stream whose timestamp lies between
        both dates (inclusive), stopping once the stream is past the range.
        """
        for edit in stream:
            timestamp = datetime.fromtimestamp(edit["timestamp"], tz=UTC)
            if timestamp > end + self.MAX_EVENT_DELAY:
                break
            if start <= timestamp <= end:
                yield edit

    @staticmethod
    def is_edit_of_tool(tool, edit):
        return (
            edit.get("namespace") in settings.WATCHED_NAMESPACES
            and tool.match(edit.get("user"), edit.get("comment")) is not None
        )

    def handle(self, *args, **options):
        tool = self.get_tool(options["tool"])
        start = self.parse_date(options["start"], "start")
        end = self.parse_date(options["end"], "end")
        if end < start:
            raise CommandError("The end date must be after the start date")

        self.stdout.write(
            f"Replaying edits of {tool.name} between {start.isoformat()} and {end.isoformat()}"
        )

        nb_seen = nb_known = 0
        stream = WikiEditStream().stream(from_time=start)
        batches = grouper(self.edits_in_range(stream, start, end), self.BATCH_SIZE)
        for i, batch in enumerate(batches):
            edits = [
                edit for edit in batch if edit and self.is_edit_of_tool(tool, edit)
            ]
            nb_seen += len(edits)
            nb_known += Edit.objects.filter(
                id__in=[edit["id"] for edit in edits]
            ).count()
            Edit.ingest_edits(batch, tools=[tool])
            if i % self.PROGRESS_EVERY == 0:
                self.stdout.write(
                    f"{nb_seen} edits seen so far, {nb_known} already captured"
                )

        self.stdout.write(
            f"Done: {nb_seen} edits by {tool.name} in this range, "
            f"{nb_known} already captured, {nb_seen - nb_known} newly ingested."
        )
