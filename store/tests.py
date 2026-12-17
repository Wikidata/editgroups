
import json
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import html5lib
from caching import invalidation
from django.conf import settings
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from pytz import UTC
from rest_framework.test import APITestCase

from revert.models import RevertTask
from tagging.utils import BatchInspectorStub, FileBasedDiffInspector

from .management.commands.listener import Command as ListenerCommand
from .management.commands.manual_listener import Command as ManualListenerCommand
from .models import Batch, Edit, Tool
from .stream import WikiEditStream


class ToolTest(TestCase):
    def setUp(self):
        invalidation.cache.clear()

    def test_or(self):
        tool = Tool.objects.get(shortid='OR')

        self.assertEqual(('ca7d7cc', 'Pintoch', 'import Charity Navigator'),
            tool.match("Pintoch",
                "/* wbeditentity-update:0| */ import Charity Navigator ([[Wikidata:Edit groups/OR/ca7d7cc|discuss]])"))

    def test_match_without_summary(self):
        tool = Tool.objects.get(shortid='OR')

        self.assertEqual(('ca7d7cc', 'Pintoch', ''),
            tool.match("Pintoch",
                "/* wbeditentity-update:0| */ ([[Wikidata:Edit groups/OR/ca7d7cc|discuss]])"))

    def test_match_empty_id(self):
        tool = Tool.objects.get(shortid='OR')

        self.assertEqual(None,
            tool.match("Pintoch",
                "/* wbeditentity-update:0| */ ([[Wikidata:Edit groups/OR/|discuss]])"))

    def test_or_setclaim(self):
        tool = Tool.objects.get(shortid='OR')
        self.assertEqual(('3990c0d', 'Pintoch', 'add EIN ids from Charity Navigator'),
             tool.match("Pintoch",
                "/* wbsetclaim-create:2||1 */ [[Property:P1297]]: 88-0302673, add EIN ids from Charity Navigator ([[:toollabs:editgroups/b/OR/3990c0d|details]])"))


    def test_qs(self):
        tool = Tool.objects.get(shortid='QSv2')

        self.assertEqual(('2120', 'Pintoch', '#quickstatements'),
            tool.match("QuickStatementsBot",
                "/* wbcreateclaim-create:1| */ [[Property:P3896]]: Data:Neighbourhoods/New York City.map, #quickstatements; [[:toollabs:quickstatements/#mode=batch&batch=2120|batch #2120]] by [[User:Pintoch|]]"))

    def test_empty_user(self):
        tool = Tool.objects.get(shortid='QSv2')

        self.assertEqual(('2120', 'QuickStatementsBot', '#quickstatements'),
            tool.match("QuickStatementsBot",
                "/* wbcreateclaim-create:1| */ [[Property:P3896]]: Data:Neighbourhoods/New York City.map, #quickstatements; [[:toollabs:quickstatements/#mode=batch&batch=2120|batch #2120]] by [[User:|]]"))

    def test_eg(self):
        tool = Tool.objects.get(shortid='EG')

        self.assertEqual(('c367abf', 'Pintoch', 'this was just dumb'),
            tool.match("Pintoch", "/* undo:0||1234|Rageux */ this was just dumb ([[:toollabs:editgroups/b/EG/c367abf|details]])"))

    def test_match_edit(self):
        tool = Tool.objects.get(shortid='EG')
        edit = {'namespace': 0, 'user': 'Pintoch',
                'comment': "/* undo:0||1234|Rageux */ this was just dumb ([[:toollabs:editgroups/b/EG/c367abf|details]])"}
        self.assertEqual('c367abf', tool.match_edit(edit).uid)
        self.assertIsNone(tool.match_edit(dict(edit, namespace=2)))

        # for deletions, undeletions
        self.assertEqual(('c367abf', 'Pintoch', 'deleting gibberish items'),
            tool.match("Pintoch", "deleting gibberish items ([[:toollabs:editgroups/b/EG/c367abf|details]])"))

    def test_nb_batches(self):
        tool = Tool.objects.get(shortid='OR')
        self.assertEqual(tool.nb_batches, 0)

    def test_nb_unique_users(self):
        tool = Tool.objects.get(shortid='OR')
        self.assertEqual(tool.nb_unique_users, 0)



class EditTest(TestCase):
    def setUp(self):
        invalidation.cache.clear()
        diff_inspector = FileBasedDiffInspector('store/testdata/diffs/')
        self.batch_inspector = BatchInspectorStub(diff_inspector=diff_inspector)

    def test_ingest_jsonlines_or(self):
        Edit.ingest_jsonlines('store/testdata/one_or_batch.json')

        self.assertEqual(1, Batch.objects.count())
        batch = Batch.objects.get()
        self.assertEqual('OR', batch.tool.shortid)
        self.assertEqual('Pintoch', batch.user)
        self.assertEqual('ca7d7cc', batch.uid)
        self.assertEqual(datetime(2018, 3, 6, 16, 39, 37, tzinfo=UTC), batch.started)
        self.assertEqual(datetime(2018, 3, 6, 16, 41, 10, tzinfo=UTC), batch.ended)
        self.assertEqual(51, batch.nb_edits)
        self.assertEqual(0, batch.nb_reverted_edits)
        self.assertEqual(0, batch.nb_new_pages)
        self.assertEqual('32.9', batch.editing_speed)

    def test_recompute_stats(self):
        Edit.ingest_jsonlines('store/testdata/one_or_batch.json')

        self.assertEqual(1, Batch.objects.count())
        # Mess around with the editing statistics
        batch = Batch.objects.get()
        batch.nb_edits = 0
        batch.nb_new_pages = 12
        batch.nb_reverted_edits = 389
        batch.nb_distinct_pages = 32
        batch.save()

        # Update them
        batch.recompute_cached_stats()
        self.assertEqual(51, batch.nb_edits)
        self.assertEqual(0, batch.nb_reverted_edits)
        self.assertEqual(0, batch.nb_new_pages)
        self.assertEqual(51, batch.nb_distinct_pages)

    def test_duration(self):
        tool = Tool.objects.get(shortid='OR')
        b = Batch(tool=tool, user='MyUser', uid='e839fda2', summary='hello',
            started=datetime(2018, 3, 3, 16, 39, 37, tzinfo=UTC),
            ended=datetime(2018, 3, 6, 16, 39, 37, tzinfo=UTC),
            nb_edits=4)
        self.assertEqual(b.duration, 3*24*3600)

    def test_ingest_eg(self):
        Edit.ingest_jsonlines('store/testdata/eg_revert.json')
        self.assertEqual(1, Batch.objects.count())
        batch = Batch.objects.get()
        self.assertEqual('EG', batch.tool.shortid)
        self.assertEqual(0, batch.nb_reverted_edits)
        self.assertEqual(0, batch.nb_new_pages)

    def test_ingest_twice(self):
        Edit.ingest_jsonlines('store/testdata/one_or_batch.json')
        Edit.ingest_jsonlines('store/testdata/one_or_batch.json')

        self.assertEqual(1, Batch.objects.count())
        batch = Batch.objects.get()
        self.assertEqual(51, batch.nb_edits)
        self.assertEqual(0, batch.nb_reverted_edits)
        self.assertEqual(0, batch.nb_new_pages)

    def test_ingest_new_items(self):
        Edit.ingest_jsonlines('store/testdata/qs_batch_with_new_items.json')
        self.assertEqual(1, Batch.objects.count())
        batch = Batch.objects.get()
        self.assertEqual(82, batch.nb_edits)
        self.assertEqual(9, batch.nb_new_pages)
        self.assertEqual(9, batch.nb_pages)
        self.assertEqual(0, batch.nb_existing_pages)
        self.assertEqual(0, batch.nb_reverted_edits)

    def test_ingest_new_items_twice(self):
        Edit.ingest_jsonlines('store/testdata/qs_batch_with_new_items.json')
        Edit.ingest_jsonlines('store/testdata/qs_batch_with_new_items.json')
        self.assertEqual(1, Batch.objects.count())
        batch = Batch.objects.get()
        self.assertEqual(82, batch.nb_edits)
        self.assertEqual(9, batch.nb_new_pages)
        self.assertEqual(9, batch.nb_pages)
        self.assertEqual(0, batch.nb_existing_pages)
        self.assertEqual(0, batch.nb_reverted_edits)

    def test_hijack(self):
        """
        Someone trying to reuse the token to artificially attribute
        edits to a batch
        """
        Edit.ingest_jsonlines('store/testdata/one_or_batch.json')
        Edit.ingest_jsonlines('store/testdata/hijack.json')

        self.assertEqual(1, Batch.objects.count())
        batch = Batch.objects.get()
        self.assertEqual(51, batch.nb_edits)

    def test_archive(self):
        Edit.ingest_jsonlines('store/testdata/one_or_batch.json')

        batch = Batch.objects.get()
        self.assertEqual(51, batch.nb_edits)
        self.assertEqual(0, batch.nb_new_pages)
        self.assertEqual(130901, batch.total_diffsize)
        self.assertEqual(datetime(2018, 3, 6, 16, 39, 37, tzinfo=UTC), batch.started)
        self.assertEqual(datetime(2018, 3, 6, 16, 41, 10, tzinfo=UTC), batch.ended)
        self.assertEqual(51, batch.edits.count())
        self.assertFalse(batch.archived)
        self.assertTrue(batch.can_be_reverted)

        # Mess up with the statistics a bit
        batch.nb_edits = 42
        batch.nb_new_pages = 42
        batch.save()

        batch.archive(self.batch_inspector)

        batch = Batch.objects.get()

        # The correct statistics have been recomputed
        self.assertEqual(51, batch.nb_edits)
        self.assertEqual(0, batch.nb_new_pages)
        self.assertEqual(130901, batch.total_diffsize)
        self.assertEqual(datetime(2018, 3, 6, 16, 39, 37, tzinfo=UTC), batch.started)
        self.assertEqual(datetime(2018, 3, 6, 16, 41, 10, tzinfo=UTC), batch.ended)
        self.assertTrue(batch.archived)
        self.assertFalse(batch.can_be_reverted)

        # Most edits were deleted
        self.assertEqual(settings.EDITS_KEPT_AFTER_ARCHIVAL, batch.edits.count())

        # If we attempt to archive again, the statistics will not be recomputed
        batch.archive(self.batch_inspector)
        self.assertTrue(batch.archived)
        self.assertEqual(51, batch.nb_edits)

    def test_archive_small_batch(self):
        # There is no point in archiving small batches
        Edit.ingest_jsonlines('store/testdata/one_qs_batch.json')
        batch = Batch.objects.get()
        batch.archive(self.batch_inspector)
        self.assertFalse(batch.archived)
        self.assertTrue(batch.can_be_reverted)

    def test_archive_old_batches(self):
        """
        Old batches get archived periodically
        """
        Edit.ingest_jsonlines('store/testdata/one_or_batch.json')

        Batch.archive_old_batches(self.batch_inspector)
        batch = Batch.objects.get()
        self.assertTrue(batch.archived)

    def test_wrong_namespace(self):
        """
        Only edits in the item and property namespaces are considered
        """
        Edit.ingest_jsonlines('store/testdata/wrong_namespace.json')
        self.assertEqual(0, Batch.objects.count())

    def test_ingest_jsonlines_qs(self):
        Edit.ingest_jsonlines('store/testdata/one_qs_batch.json')

        self.assertEqual(1, Batch.objects.count())
        batch = Batch.objects.get()
        self.assertEqual('QSv2', batch.tool.shortid)
        self.assertEqual('Pintoch', batch.user)
        self.assertEqual('2120', batch.uid)
        self.assertEqual(datetime(2018, 3, 7, 16, 20, 12, tzinfo=UTC), batch.started)
        self.assertEqual(datetime(2018, 3, 7, 16, 20, 14, tzinfo=UTC), batch.ended)
        self.assertEqual(4, batch.nb_edits)
        self.assertEqual(1, batch.nb_pages)

    def test_reverts(self):
        Edit.ingest_jsonlines('store/testdata/qs_batch_with_reverts.json')

        self.assertEqual(1, Batch.objects.count())
        batch = Batch.objects.get()
        self.assertEqual(5, batch.nb_edits)
        self.assertEqual(2, batch.nb_reverted)
        self.assertEqual(1, batch.nb_pages)

    def test_ingest_reverts_twice(self):
        # re-ingesting edits (e.g. when the listener restarts) must not
        # count the same reverted edits twice
        Edit.ingest_jsonlines('store/testdata/qs_batch_with_reverts.json')
        Edit.ingest_jsonlines('store/testdata/qs_batch_with_reverts.json')

        batch = Batch.objects.get()
        self.assertEqual(5, batch.nb_edits)
        self.assertEqual(2, batch.nb_reverted)
        self.assertEqual(2, Edit.objects.filter(reverted=True).count())

    def test_deletions(self):
        Edit.ingest_jsonlines('store/testdata/new_items_deleted.json')
        self.assertEqual(1, Batch.objects.count())
        batch = Batch.objects.get()
        self.assertEqual(1, batch.nb_new_pages)
        self.assertEqual(1, batch.nb_reverted)
        self.assertEqual(1, batch.nb_pages)

    def test_deletion_batch(self):
        Edit.ingest_jsonlines('store/testdata/deletion_edit.json')
        self.assertEqual(1, Batch.objects.count())
        batch = Batch.objects.get()
        self.assertEqual(0, batch.nb_new_pages)
        self.assertEqual(0, batch.nb_reverted)

    def test_deletion_restore(self):
        Edit.ingest_jsonlines('store/testdata/deletion_restore.json')
        self.assertEqual(2, Batch.objects.count())
        delete_batch = Edit.objects.get(changetype='delete').batch
        restore_batch = Edit.objects.get(changetype='restore').batch
        self.assertEqual(1, delete_batch.nb_reverted)
        self.assertEqual(0, restore_batch.nb_reverted)
        self.assertEqual(1, restore_batch.nb_undeleted_new_pages)

    def test_new_deletion_restore_deletion(self):
        Edit.ingest_jsonlines('store/testdata/new_deletion_restore_deletion.json')
        self.assertEqual(4, Batch.objects.count())
        new_batch = Edit.objects.get(changetype='new').batch
        restore_batch = Edit.objects.get(changetype='restore').batch
        self.assertEqual(1, new_batch.nb_reverted)
        self.assertEqual(1, restore_batch.nb_reverted)
        self.assertEqual(Edit.objects.filter(reverted=False).count(), 1)

        # This relies on the RevertTask model
        user = User.objects.create_user('fabio', 'fabio@futureproof.io', 'babebibobu')
        rt1 = RevertTask(uid='be3a1d9', batch=new_batch, user=user, comment="I really don't like this item")
        rt1.save()
        rt2 = RevertTask(uid='45bc44f', batch=restore_batch, user=user, comment="I insist, this item sucks")
        rt2.save()

        self.assertEqual(len(new_batch.reverting_batches), 1)
        first_reverting_batch = new_batch.reverting_batches[0]
        self.assertEqual(first_reverting_batch.reverted_batch, new_batch)
        self.assertEqual(len(restore_batch.reverting_batches), 1)
        second_reverting_batch = restore_batch.reverting_batches[0]
        self.assertEqual(second_reverting_batch.reverted_batch, restore_batch)

    def test_str(self):
        Edit.ingest_jsonlines('store/testdata/one_or_batch.json')

        edit = Edit.objects.all().order_by('timestamp')[0]
        self.assertEqual(f'https://www.wikidata.org/w/index.php?diff={edit.newrevid}&oldid={edit.oldrevid}', edit.url)
        self.assertEqual(f'<Edit {edit.url} >', str(edit))

    def test_current_lag(self):
        Edit.ingest_jsonlines('store/testdata/one_or_batch.json')
        current_lag = Edit.current_lag()
        self.assertTrue(current_lag.seconds > 1)

    def test_current_lag_no_edit(self):
        current_lag = Edit.current_lag()
        self.assertTrue(current_lag.total_seconds() < 1)

class BatchEditsViewTest(APITestCase):
    @classmethod
    def setUpClass(cls):
        Edit.ingest_jsonlines('store/testdata/one_or_batch.json')
        cls.batch = Batch.objects.get()

    def test_nbpages(self):
        self.assertEqual(51, self.batch.nb_pages)

    def test_avg_diffsize(self):
        self.assertTrue(2500 < self.batch.avg_diffsize)
        self.assertTrue(self.batch.avg_diffsize < 3000)

    def pagination(self):
        response = self.client.get(reverse('batch-edits', args=[self.batch.id]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.batch.edit_set.count(), response.data['count'])

    @classmethod
    def tearDownClass(cls):
        Batch.objects.all().delete()

class WikiEditStreamTest(unittest.TestCase):
    @override_settings(WIKI_CODENAME='wikidatawiki', USER_AGENT='EditGroups test')
    def test_stream(self):
        edit = {'wiki': 'wikidatawiki', 'title': 'Q42'}
        events = [
            SimpleNamespace(event='ping', data=json.dumps(edit)),
            SimpleNamespace(event='message', data='not JSON'),
            SimpleNamespace(event='message', data=json.dumps({'wiki': 'commonswiki'})),
            SimpleNamespace(event='message', data=json.dumps(edit)),
        ]
        with patch('store.stream.EventSource', return_value=events) as event_source:
            self.assertEqual(list(WikiEditStream().stream()), [edit])
        event_source.assert_called_once_with(
            'https://stream.wikimedia.org/v2/stream/recentchange',
            timeout=30,
            headers={'User-Agent': 'EditGroups test'},
        )

class ListenerLoggingTest(unittest.TestCase):
    def test_settings_configure_the_logger_by_its_module_name(self):
        # listener.py uses getLogger(__name__); if that name and the settings key drift apart,
        # the listener's logs would silently fall through to the root logger.
        self.assertEqual(settings.LISTENER_LOGGER, ListenerCommand.__module__)


def load_events(fname):
    with open(fname) as f:
        return [json.loads(line) for line in f if line.strip()]


class ManualListenerTest(TestCase):
    start = datetime(2018, 3, 6, 16, 39, 18, tzinfo=UTC)
    end = datetime(2018, 3, 6, 16, 45, 47, tzinfo=UTC)

    def setUp(self):
        invalidation.cache.clear()
        # The listener captured everything but three edits of the OR batch;
        # the QSv2 batch (one day later) falls outside of the replayed range.
        self.events = sorted(
            load_events('store/testdata/one_or_batch.json') + load_events('store/testdata/one_qs_batch.json'),
            key=lambda edit: edit['timestamp'])
        # the three first edits of the OR batch were never seen by the listener
        tool = Tool.objects.get(shortid='OR')
        matched = [edit for edit in self.events if tool.match(edit['user'], edit['comment'])]
        self.missed = [edit['id'] for edit in matched[:3]]
        Edit.ingest_edits([edit for edit in self.events if edit['id'] not in self.missed])
        self.batch = Batch.objects.get(tool__shortid='OR')
        self.kept = list(Edit.objects.filter(batch=self.batch).values())
        self.qs_batch = Batch.objects.get(tool__shortid='QSv2')
        self.qs_kept = list(Edit.objects.filter(batch=self.qs_batch).values())

    def replay(self, **overrides):
        options = {'tool': 'OR', 'start': self.start.isoformat(), 'end': self.end.isoformat()}
        options.update(overrides)
        with patch('store.management.commands.manual_listener.WikiEditStream') as stream_class:
            stream_class.return_value.stream.return_value = self.events
            call_command('manual_listener', **options)
        stream_class.return_value.stream.assert_called_once_with(
            from_time=ManualListenerCommand().parse_date(options['start'], 'start'))

    def test_ingests_missed_edits_only(self):
        # before the replay: the three missed edits are missing
        self.assertEqual(48, Edit.objects.filter(batch=self.batch).count())
        self.assertEqual(48, Batch.objects.get(id=self.batch.id).nb_edits)
        self.assertEqual(0, Edit.objects.filter(id__in=self.missed).count())

        self.replay()
        self.assertEqual(51, Edit.objects.filter(batch=self.batch).count())
        self.assertEqual(51, Batch.objects.get(id=self.batch.id).nb_edits)
        # edits that were already captured were not touched
        self.assertEqual(self.kept, list(Edit.objects.filter(batch=self.batch).exclude(id__in=self.missed).values()))
        self.assertEqual(3, Edit.objects.filter(batch=self.batch, id__in=self.missed).count())
        # the QSv2 batch is after the replayed range: it should not be touched
        self.assertEqual(self.qs_kept, list(Edit.objects.filter(batch=self.qs_batch).values()))
        self.assertEqual(1, Batch.objects.filter(tool__shortid='QSv2').count())

    def test_replaying_twice_changes_nothing(self):
        self.replay()
        before = list(Edit.objects.values()) + list(Batch.objects.values())
        self.replay()
        self.assertEqual(before, list(Edit.objects.values()) + list(Batch.objects.values()))

    def test_pure_dates(self):
        # a plain date spans the whole day, in UTC
        self.replay(start='2018-03-06', end='2018-03-06')
        self.assertEqual(51, Edit.objects.filter(batch=self.batch).count())
        self.assertEqual(51, Batch.objects.get(id=self.batch.id).nb_edits)
        with self.assertRaises(CommandError):
            self.replay(start='2018-03-06', end='2018-03-05')

    def test_invalid_range(self):
        with self.assertRaises(CommandError):
            self.replay(end='not a date')
        with self.assertRaises(CommandError):
            self.replay(end=(self.start - timedelta(minutes=1)).isoformat())

    def test_unknown_tool(self):
        with self.assertRaises(CommandError):
            self.replay(tool='NOPE')

    def test_edits_in_range_stops_past_the_end(self):
        end = datetime.fromtimestamp(self.events[0]['timestamp'], UTC)
        edits = list(ManualListenerCommand().edits_in_range(self.events, self.start - timedelta(hours=1), end))
        self.assertEqual(end, datetime.fromtimestamp(edits[-1]['timestamp'], UTC))


class PagesTest(TestCase):

    @classmethod
    def setUpClass(cls):
        cls.client = Client()
        cls.parser = html5lib.HTMLParser(strict=True)
        Edit.ingest_jsonlines('store/testdata/one_or_batch.json')
        cls.batch = Batch.objects.get()
        Edit.ingest_jsonlines('store/testdata/one_qs_batch.json')
        cls.user = User.objects.create(username="x")

    def get_page(self, url_name, **kwargs):
        return self.client.get(reverse(url_name, kwargs or None))

    def check_html(self, response):
        self.assertEqual(200, response.status_code)
        self.parser.parse(response.content)

    def test_batches_list(self):
        self.client.force_login(self.user)
        response = self.get_page('list-batches')
        self.check_html(response)

    def test_csv_batches_lists(self):
        response = self.get_page('csv-list-batches')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(
b'archived,author,avg_diffsize,duration,editing_speed,ended,entities_speed,full_uid,id,last_modified,nb_distinct_pages,nb_edits,nb_existing_pages,nb_new_pages,nb_pages,nb_reverted,nb_reverted_edits,started,summary,tags,tool.name,tool.shortid,tool.url,total_diffsize,uid,url\r\n'))

    def test_batches_list_filtered(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse('list-batches')+'?tool=OR')
        self.check_html(response)
        tag = self.batch.tags.all()[0]
        response = self.client.get(reverse('list-batches')+'?tool=OR&tags='+tag.id)
        self.check_html(response)

    def test_batch(self):
        response = self.client.get(self.batch.url)
        self.check_html(response)

    def test_csv_batch(self):
        response = self.client.get(self.batch.csv_url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b'batch,bot,changetype,comment,id,minor,namespace,newlength,newrevid,oldlength,oldrevid,parsedcomment,patrolled,revert_url,reverted,timestamp,title,uri,url,user\r\n'))

    def test_batch_404(self):
        response = self.client.get('/b/ST/3849384/')
        self.assertEqual(404, response.status_code)

    def test_batch_redirect(self):
        response = self.client.get('/b/OR/')
        self.assertEqual(301, response.status_code)
        self.assertEqual(reverse('list-batches')+'?tool=OR', response.url)

    def test_tools_list(self):
        response = self.get_page('tools')
        self.check_html(response)

    @classmethod
    def tearDownClass(cls):
        Batch.objects.all().delete()
