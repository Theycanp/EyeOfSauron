from __future__ import annotations

import json
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from argus.config import _parse_rule, parse_source_config
from argus.database import Database
from argus.host import HostHealthCollector, _matches
from argus.models import FeedFetchResult, SourceState
from argus.news_catalog import NEWS_SOURCE_CATALOG
from argus.news_rollout import plan_official_news
from argus.official_list import OfficialListCollector
from argus.rss import FeedError, parse_feed
from argus.rules import RuleSet
from argus.runtime_rollout import plan_runtime_audit


class RuntimeAuditTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / 'audit.db')
        self.now = 1789214400  # 2026-09-12 12:00 UTC (daily publication boundary)

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def ingest(self, item, rules=None):
        return self.db.record_source_success(item.source_id, FeedFetchResult((item,), None, None),
                                             rules or RuleSet(()), self.now - 10, 'eos')

    def test_starting_retry_again_preserves_existing_window_and_attempts(self):
        key = 'daily:2026-09-12'
        self.db.start_digest_retry(key, 1, self.now, self.now+18000, last_error='first error')
        state = self.db.record_digest_retry(key, attempts=3, status='pending',
                                           next_attempt_at=self.now+10800, last_error='third error', now=self.now+7200)
        self.assertEqual(state, self.db.start_digest_retry(key, 1, self.now+7500, self.now+25500))

    def test_host_initial_alert_and_unknown_disk_not_false_recovery(self):
        source = parse_source_config({'id':'host_test','kind':'host','publisher':'bk','section':'Host','dedupe_scope':'host',
                                      'enabled':True,'poll_interval_seconds':60, 'request_timeout_seconds':20,
                                      'request_attempts':1,'retry_base_seconds':1,'max_response_bytes':1024,
                                      'settings':{'paths':['/'], 'disk_used_percent':90}})
        state = SourceState(source.id, False, None, None, None, None, 0, False, None)
        rules = RuleSet.from_config((_parse_rule({'id':'host_rule','kind':'weighted_text','source_ids':[source.id],
            'threshold':1,'priority':4,'notification_title':'Host','tags':['computer'],'max_item_age_seconds':3600,
            'patterns':[{'label':'all','regex':'.','title_weight':2,'summary_weight':0}]},0),), 'eos')
        with patch('argus.host.shutil.disk_usage', return_value=Mock(total=100, used=95)), patch('argus.host._mem_percent', return_value=10), patch('argus.host.os.getloadavg', return_value=(0,0,0)):
            initial = HostHealthCollector(source).fetch(state)
        result = self.db.record_source_success(source.id, initial, rules, int(time.time()), 'eos')
        self.assertGreater(result.queued_alerts, 0)
        with patch('argus.host.shutil.disk_usage', side_effect=OSError), patch('argus.host._mem_percent', return_value=10), patch('argus.host.os.getloadavg', return_value=(0,0,0)):
            unknown = HostHealthCollector(source).fetch(replace(state, initialized=True, cursor=initial.cursor))
        self.assertFalse(any(x.attributes.get('recovery') and x.attributes['check']=='disk:/' for x in unknown.observations))
        self.assertTrue(_matches(('tcp','ipv4',22),('tcp','0.0.0.0',22)))
        self.assertTrue(_matches(('tcp','ipv6',22),('tcp','::',22)))
        self.assertFalse(_matches(('tcp','ipv4',22),('tcp','::',22)))

    def test_official_json_and_japanese_group_dates(self):
        raw = NEWS_SOURCE_CATALOG.source_template('china_state_council','announcements','council',enabled=True,user_confirmed=True)
        collector = OfficialListCollector(parse_source_config(raw))
        payload = json.dumps([{'URL':'https://www.gov.cn/zhengce/content/202609/content_123.htm','TITLE':'国务院政策公告','DOCRELPUBTIME':'2026-09-11'}]).encode()
        self.assertEqual(1,len(collector.parse_payload(payload)))
        with self.assertRaises(FeedError):
            collector.parse_payload(b'{"unexpected": []}')
        raw = NEWS_SOURCE_CATALOG.source_template('japan_mof','announcements','jpmof',enabled=True,user_confirmed=True)
        item = OfficialListCollector(parse_source_config(raw)).parse_payload(b'<a name="a20260911"></a><a class="information-item-inner" href="/english/policy/budget/release.html">Budget announcement</a>')[0]
        self.assertEqual(2026,item.published_at.year)

    def test_jma_retains_only_exceptional_evidence_without_direct_alerting(self):
        raw = NEWS_SOURCE_CATALOG.source_template('japan_meteorological_agency','high_frequency','jma',enabled=True,user_confirmed=True)
        source = parse_source_config(raw)
        planned,_ = plan_official_news({})
        rule = planned['rules'][0];rule['source_ids']=['jma']
        rules = RuleSet.from_config((_parse_rule(rule,0),),'eos')
        for summary, retained in [('濃霧による視程障害に注意してください。',False),('大津波警報を発表。直ちに避難してください。',True)]:
            payload = f'<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>1</id><title>気象特別警報・警報・注意報</title><content>{summary}</content><updated>2026-09-12T11:59:00Z</updated></entry></feed>'.encode()
            items = parse_feed(payload,source)
            self.assertEqual(retained, bool(items))
            if items:
                self.assertFalse(items[0].attributes['notification_eligible'])
                self.assertEqual((), rules.evaluate(items[0], self.now))

    def test_runtime_rollout_defaults_to_current_digest_model(self):
        current, _ = plan_official_news({})
        current['rules'].append({
            'id': 'global_breaking', 'kind': 'weighted_text', 'source_ids': [],
            'threshold': 1, 'max_item_age_seconds': 86400,
            'notification_title': 'Global', 'priority': 4, 'tags': ['newspaper'],
            'patterns': [{'label': 'all', 'regex': '.', 'title_weight': 1, 'summary_weight': 0}],
        })
        planned, _ = plan_runtime_audit(current)
        self.assertEqual('gpt-6.1-sol', planned['analysis']['api_model'])
        self.assertEqual(['gpt-6-astra'], planned['analysis']['api_model_fallbacks'])

    def test_runtime_rollout_is_idempotent_and_preserves_operator_choices(self):
        current, _ = plan_official_news({})
        current['rules'].append({
            'id': 'global_breaking', 'kind': 'weighted_text', 'source_ids': [],
            'threshold': 1, 'max_item_age_seconds': 86400,
            'notification_title': 'Global', 'priority': 4, 'tags': ['newspaper'],
            'patterns': [{'label': 'all', 'regex': '.', 'title_weight': 1, 'summary_weight': 0}],
        })
        current['sources'].append({
            **NEWS_SOURCE_CATALOG.source_template(
                'economist', 'business', 'economist_business',
                enabled=False, user_confirmed=True,
            ),
        })
        current['analysis'] = {'enabled': False, 'api_enabled': False}
        current['digest'] = {'api_summary': False}
        planned, first_probes = plan_runtime_audit(current)
        repeated, second_probes = plan_runtime_audit(planned)

        self.assertEqual(planned, repeated)
        self.assertTrue(first_probes)
        self.assertEqual([], second_probes)
        economist = next(source for source in planned['sources'] if source['id'] == 'economist_business')
        self.assertFalse(economist['enabled'])
        self.assertEqual({'enabled': False, 'api_enabled': False}, planned['analysis'])
        self.assertFalse(planned['digest']['api_summary'])
        memberships = {rule['id']: set(rule['source_ids']) for rule in planned['rules']}
        self.assertTrue({
            'china_state_council_announcements', 'japan_mof_announcements',
            'federal_reserve_press_all', 'federal_reserve_speeches',
        } <= memberships['official_news_critical'])
        self.assertTrue({
            'economist_world_this_week', 'economist_business',
            'financial_times_global_economy',
        } <= memberships['global_breaking'])
        self.assertEqual({'host_health'}, memberships['host_health_notify'])

    def test_runtime_rollout_migrates_only_the_legacy_region_defaults(self):
        current, _ = plan_official_news({})
        current['rules'].append({
            'id': 'global_breaking', 'kind': 'weighted_text', 'source_ids': [],
            'threshold': 1, 'max_item_age_seconds': 86400,
            'notification_title': 'Global', 'priority': 4, 'tags': ['newspaper'],
            'patterns': [{'label': 'all', 'regex': '.', 'title_weight': 1, 'summary_weight': 0}],
        })
        current['analysis'] = {
            'enabled': True,
            'region_weights': {'CN': 5, 'JP': 4, 'US': 5, 'GLOBAL': 3, 'OTHER': 3},
        }
        current['digest'] = {'api_summary': True}
        planned, _ = plan_runtime_audit(current)
        self.assertEqual(5, planned['analysis']['region_weights']['EAST_ASIA'])
        self.assertEqual(4, planned['analysis']['region_weights']['NORTH_AMERICA'])
        self.assertNotIn('CN', planned['analysis']['region_weights'])
        self.assertEqual('digest', planned['digest']['prompt_id'])
        self.assertEqual(4, planned['digest']['prompt_version'])

        custom = dict(current)
        custom['analysis'] = {'region_weights': {'CN': 3, 'US': 2}}
        preserved, _ = plan_runtime_audit(custom)
        self.assertEqual({'CN': 3, 'US': 2}, preserved['analysis']['region_weights'])


if __name__ == '__main__':
    unittest.main()
