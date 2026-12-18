#!/usr/bin/env python
"""
Lists the periods of at least a day during which a tool made no edit
within a time span. Long gaps between batches usually mean that
something went wrong: with the tool, or with the ingestion of its edits.
"""

from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db.models import DurationField, ExpressionWrapper, F, Max, Window
from django.db.models.expressions import RowRange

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
        # in the database: the latest end before each batch (by start), and
        # the time between that and the start of the batch
        prev_end = Window(
            Max("ended"),
            order_by=[F("started").asc(), F("id").asc()],
            frame=RowRange(start=None, end=-1),  # UNBOUNDED PRECEDING to 1 PRECEDING
        )
        gaps = (
            Batch.objects.filter(tool__shortid=options["tool"], ended__gte=start, started__lt=end)
            .annotate(prev_end=prev_end)
            .annotate(gap=ExpressionWrapper(F("started") - F("prev_end"), output_field=DurationField()))
            .filter(gap__gte=min_gap)
            .order_by("started", "id")
            .values_list("prev_end", "started", "gap")
        )
        for prev_end, started, gap in gaps:
            self.stdout.write(
                f"{prev_end:%Y-%m-%d %H:%M} -> {started:%Y-%m-%d %H:%M}  ({gap.days} d {gap.seconds // 3600} h)"
            )
