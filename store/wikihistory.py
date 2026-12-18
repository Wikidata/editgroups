"""
Fetchs the edits of a time range from the wiki's Action API:
`list=allrevisions` for the edits and `list=logevents` for deletions
and restorations. Unlike the edit stream (~9 days) or `list=recentchanges`
(~30 days), this covers the whole history of the wiki.
"""

import heapq
import time
from urllib.parse import quote
from datetime import datetime

import requests
from django.conf import settings

# 'patrolled' needs a patrol right, and 'flags' only tells 'minor':
# the bot flag is not available there.
ARVPROP = "ids|timestamp|user|comment|parsedcomment|size|flags"
LEPROP = "ids|type|user|timestamp|comment|parsedcomment|title"


def page_uri(title):
    return settings.MEDIAWIKI_BASE_URL + quote(title.replace(" ", "_"), safe="/:")


def to_unix_timestamp(iso_timestamp):
    return int(datetime.fromisoformat(iso_timestamp.replace("Z", "+00:00")).timestamp())


def to_stream_change(rc, page, old_length=None):
    """
    Converts a revision returned by `list=allrevisions` (formatversion=2)
    to the format of the Event Stream, which the ingestion understands.
    The id of the change is the revision id (the stream uses the recent
    change id instead). The length before the edit is None when unknown.
    """
    return {
        "id": rc["revid"],
        "type": "edit",
        "namespace": page["ns"],
        "title": page["title"],
        # comment and user are omitted when revision-deleted
        "user": rc.get("user", ""),
        "comment": rc.get("comment", ""),
        "parsedcomment": rc.get("parsedcomment", ""),
        "bot": False,
        "minor": rc.get("minor", False),
        "patrolled": False,
        "timestamp": to_unix_timestamp(rc["timestamp"]),
        "revision": {"old": rc["parentid"], "new": rc["revid"]},
        "length": {"old": 0 if rc["parentid"] == 0 else old_length, "new": rc["size"]},
        "meta": {"uri": page_uri(page["title"])},
    }


def to_stream_log_event(log):
    """
    Converts a deletion or restoration returned by `list=logevents`
    (formatversion=2) to the format of the Event Stream.
    """
    return {
        # negative, so that log ids do not collide with the revision ids
        "id": -log["logid"],
        "type": "log",
        "log_action": log["action"],
        "namespace": log["ns"],
        "title": log["title"],
        "user": log.get("user", ""),
        "comment": log.get("comment", ""),
        "parsedcomment": log.get("parsedcomment", ""),
        "bot": False,
        "minor": False,
        "patrolled": False,
        "timestamp": to_unix_timestamp(log["timestamp"]),
        "revision": {},
        "length": {},
        "meta": {"uri": page_uri(log["title"])},
    }


class WikiHistory:
    def __init__(self, endpoint=None, session=None):
        self.endpoint = endpoint or settings.MEDIAWIKI_API_ENDPOINT
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = settings.USER_AGENT

    MAX_RETRIES = 5
    RETRY_DELAY = 2  # seconds, doubled at each retry

    def query(self, params):
        """
        Queries the API, following pagination, and yields each response.
        Errors and rate limits are retried with an increasing delay.
        """
        params = dict(params, action="query", format="json", formatversion=2)
        while True:
            data = self.get(params)
            yield data
            if "continue" not in data:
                break
            params.update(data["continue"])

    def get(self, params):
        """
        Returns one API response. Network errors, rate limits, server
        errors and non-JSON bodies are retried with an increasing delay;
        API errors are raised right away, as retrying would not help.
        """
        for attempt in range(self.MAX_RETRIES):
            try:
                response = self.session.get(self.endpoint, params=params, timeout=30)
            except requests.RequestException:
                response = None
            data = None
            if response is not None:
                try:
                    data = response.json()
                except requests.exceptions.JSONDecodeError:
                    data = None
                if data is not None and "error" in data:
                    raise RuntimeError(data["error"].get("info", "MediaWiki API error"))
                transient = (
                    response.status_code == 429
                    or response.status_code >= 500
                    or data is None
                )
                if not transient:
                    return data
            if attempt == self.MAX_RETRIES - 1:
                if response is None:
                    raise
                if data is None:
                    response.raise_for_status()
                    raise RuntimeError("MediaWiki API returned a non-JSON response")
                response.raise_for_status()
            retry_after = response.headers.get("Retry-After", "") if response else ""
            delay = self.RETRY_DELAY * 2**attempt
            time.sleep(int(retry_after) if retry_after.isdigit() else delay)

    def changes(self, start, end):
        """
        Yields the changes of the watched namespaces whose timestamp lies
        between both dates (inclusive), oldest first, in the format of
        the Event Stream.
        """
        namespaces = "|".join(str(ns) for ns in settings.WATCHED_NAMESPACES)
        revisions = self.revisions(
            list="allrevisions",
            arvprop=ARVPROP,
            arvlimit="max",
            arvdir="newer",
            arvnamespace=namespaces,
            arvstart=start.isoformat(),
            arvend=end.isoformat(),
        )
        log_events = self.log_events(
            list="logevents",
            letype="delete",
            leprop=LEPROP,
            lelimit="max",
            ledir="newer",
            lestart=start.isoformat(),
            leend=end.isoformat(),
        )
        return heapq.merge(
            revisions, log_events, key=lambda change: change["timestamp"]
        )

    def revisions(self, **params):
        """
        Yields the revisions page by page, oldest first. The length of the
        page before the revision is only given when the parent revision is
        in the same (or previous) page of results; otherwise it is None,
        to be resolved later with `sizes_of` for the revisions of interest.
        """
        previous_sizes = {}  # sizes in the previous response, for parents of the first revisions of a page group
        for data in self.query(params):
            sizes = {}  # revision id -> size, in this response
            for page in data["query"]["allrevisions"]:
                for rc in page["revisions"]:
                    sizes[rc["revid"]] = rc["size"]
            sizes_with_previous = {**previous_sizes, **sizes}
            previous_sizes = sizes
            changes = [
                to_stream_change(
                    rc, page, old_length=sizes_with_previous.get(rc["parentid"])
                )
                for page in data["query"]["allrevisions"]
                for rc in page["revisions"]
            ]
            # the revisions of a page are listed together, not by increasing date
            changes.sort(key=lambda change: change["timestamp"])
            yield from changes

    def sizes_of(self, revision_ids):
        """
        Returns the sizes of the given revisions (at most 50 per request).
        """
        sizes = {}
        revision_ids = list(revision_ids)
        for i in range(0, len(revision_ids), 50):
            data = next(
                self.query(
                    {
                        "prop": "revisions",
                        "revids": "|".join(map(str, revision_ids[i : i + 50])),
                        "rvprop": "ids|size",
                    }
                )
            )
            for page in data["query"]["pages"]:
                for rc in page.get("revisions", []):
                    sizes[rc["revid"]] = rc["size"]
        return sizes

    def log_events(self, **params):
        for data in self.query(params):
            for log in data["query"]["logevents"]:
                yield to_stream_log_event(log)
