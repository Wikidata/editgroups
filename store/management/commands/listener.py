#!/usr/bin/env python
import logging
import time
from datetime import timedelta

from django.core.management.base import BaseCommand

from store.stream import WikiEditStream
from store.utils import grouper
from store.models import Edit


logger = logging.getLogger(__name__)


class Command(BaseCommand):
    """
    Amount of time to look back  when restarting
    the listener. This helps make sure that we don't
    lose any edit when the listener is restarted.
    """

    LOOKBEHIND_OFFSET = timedelta(minutes=5)
    BATCH_SIZE = 50
    PROGRESS_EVERY = 50
    help = "Listens to edits with EventStream"

    def handle(self, *args, **options):
        logger.info("Listening to edits...")
        s = WikiEditStream()
        try:
            latest_edit_seen = Edit.objects.order_by("-timestamp")[0].timestamp
            fetch_from = latest_edit_seen - self.LOOKBEHIND_OFFSET
        except IndexError:
            fetch_from = None
        offset = fetch_from.isoformat() if fetch_from else "now"
        logger.info("Starting from offset %s", offset)

        started = time.monotonic()
        edits_processed = 0
        for i, batch in enumerate(grouper(s.stream(fetch_from), self.BATCH_SIZE)):
            Edit.ingest_edits(batch)
            edits_processed += sum(edit is not None for edit in batch)
            if i % self.PROGRESS_EVERY == 0:
                logger.info(
                    "Processed %d edits in %d batches (%.0f edits/min)",
                    edits_processed,
                    i + 1,
                    edits_processed * 60 / max(time.monotonic() - started, 1),
                )

        logger.info("End of stream")
