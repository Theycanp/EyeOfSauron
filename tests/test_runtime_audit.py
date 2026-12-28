from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from argus.config import parse_source_config
from argus.database import Database
from argus.models import FeedFetchResult
from argus.news_catalog import NEWS_SOURCE_CATALOG
from argus.official_list import OfficialListCollector
from argus.rss import FeedError
from argus.rules import RuleSet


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



if __name__ == '__main__':
    unittest.main()
