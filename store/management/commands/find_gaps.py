#!/usr/bin/env python
"""
Lists the periods of at least a day during which a tool made no edit
within a time span. Long gaps between batches usually mean that
something went wrong: with the tool, or with the ingestion of its edits.
"""

from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError

from store.management.commands.manual_listener import Command as ManualListenerCommand
from store.models import Batch


class Command(BaseCommand):
    help = "Lists the periods of at least a day without edits of a tool in a time span"

    def add_arguments(self, parser):
        for name, help_text in [("tool", "Short id of the tool"), ("start", "Start of the time span"), ("end", "End of the time span")]:
            parser.add_argument(f"--{name}", required=True, help=help_text)
        parser.add_argument("--days", type=float, default=1, help="Minimum length of a gap")

    def handle(self, *args, **options):
        parse_bound = ManualListenerCommand.parse_bound
        start, end = parse_bound(options["start"], "start"), parse_bound(options["end"], "end")
        if end < start:
            raise CommandError("The end date must be after the start date")
        min_gap = timedelta(days=options["days"])
        last_edit = None  # time of the latest edit seen so far
        batches = Batch.objects.filter(tool__shortid=options["tool"], started__lt=end, ended__gte=start).order_by("started").values("started", "ended")
        for batch in batches:
            if last_edit and batch["started"] - last_edit >= min_gap:
                gap = batch["started"] - last_edit
                self.stdout.write(f"{last_edit:%Y-%m-%d %H:%M} -> {batch['started']:%Y-%m-%d %H:%M}  ({gap.days} d {gap.seconds // 3600} h)")
            last_edit = max(last_edit or batch["ended"], batch["ended"])
