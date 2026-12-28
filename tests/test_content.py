from __future__ import annotations

import io
import gzip
import sqlite3
import tempfile
import unittest
import urllib.error
from dataclasses import replace
from email.message import Message
from pathlib import Path
from unittest.mock import Mock

from argus.content import (
    MAX_DOCUMENT_CHARACTERS,
    ContentDocumentDraft,
    ContentFetchError,
    ContentFetchRequest,
    ContentLevel,
    PublicDocumentFetcher,
    article_text,
    content_availability,
    content_host_backoff_seconds,
    lead_text,
    plain_text,
    public_document_url,
    summary_says_nothing,
    supports_public_document_fetch,
)
from argus.database import Database, SCHEMA_VERSION
from argus.models import FeedFetchResult
from argus.rules import RuleSet

from helpers import observation, production_config


NOW = 1_788_363_000
PUBLIC_IP = [(2, 1, 6, "", ("93.184.216.34", 443))]


class _Response(io.BytesIO):
    def __init__(self, payload: bytes, media_type: str, url: str) -> None:
        super().__init__(payload)
        self.headers = Message()
        self.headers["Content-Type"] = media_type
        self._url = url

    def geturl(self) -> str:
        return self._url


class ContentExtractionTests(unittest.TestCase):
    def test_host_backoff_distinguishes_dead_links_from_transient_failures(self) -> None:
        self.assertEqual(0, content_host_backoff_seconds("http_404"))
        self.assertEqual(0, content_host_backoff_seconds("http_410"))
        self.assertEqual(3600, content_host_backoff_seconds("http_403"))
        self.assertEqual(900, content_host_backoff_seconds("http_429"))
        self.assertEqual(120, content_host_backoff_seconds("http_503"))
        self.assertEqual(0, content_host_backoff_seconds("empty_content"))

    def test_html_reader_prefers_article_and_removes_active_content(self) -> None:
        body = plain_text(
            "<html><body><nav>menu</nav><article><h1>Policy decision</h1>"
            "<p>The central bank changed its policy stance after a formal vote.</p>"
            "<script>alert('x')</script><p>Implementation begins tomorrow.</p>"
            "</article><footer>copyright</footer></body></html>"
        )
        self.assertIn("Policy decision", body)
        self.assertIn("Implementation begins tomorrow", body)
        self.assertNotIn("menu", body)
        self.assertNotIn("alert", body)

    def test_fetcher_rejects_private_resolution_before_opening(self) -> None:
        opener = Mock()
        fetcher = PublicDocumentFetcher(
            opener=opener,
            resolver=lambda *args, **kwargs: [(2, 1, 6, "", ("127.0.0.1", 443))],
        )
        item = self._item()
        with self.assertRaisesRegex(ContentFetchError, "non-public"):
            fetcher.fetch(item)
        opener.open.assert_not_called()

    def test_fetcher_validates_redirect_target_and_mime_and_size(self) -> None:
        redirect_headers = Message()
        redirect_headers["Location"] = "https://private.example/document"
        redirect = urllib.error.HTTPError(
            "https://official.example/document", 302, "Found", redirect_headers, None
        )
        opener = Mock()
        opener.open.side_effect = redirect
        with self.assertRaisesRegex(ContentFetchError, "allowlist"):
            PublicDocumentFetcher(opener=opener, resolver=lambda *a, **k: PUBLIC_IP).fetch(
                self._item()
            )

        for response, message in (
            (_Response(b"{}", "application/json", "https://official.example/document"), "content type"),
            (_Response(b"x" * 1025, "text/plain", "https://official.example/document"), "size limit"),
        ):
            with self.subTest(message=message):
                opener = Mock()
                opener.open.return_value = response
                with self.assertRaisesRegex(ContentFetchError, message):
                    PublicDocumentFetcher(
                        opener=opener, resolver=lambda *a, **k: PUBLIC_IP
                    ).fetch(self._item(max_response_bytes=1024))

    def test_fetcher_extracts_html_and_pdf_as_plain_text(self) -> None:
        html = ("<article><h1>Official release</h1><p>" + "Public facts. " * 12 + "</p></article>").encode()
        opener = Mock()
        opener.open.return_value = _Response(
            html, "text/html; charset=utf-8", "https://official.example/release"
        )
        document = PublicDocumentFetcher(
            opener=opener, resolver=lambda *a, **k: PUBLIC_IP
        ).fetch(self._item())
        self.assertEqual(ContentLevel.FULL_TEXT, document.level)
        self.assertEqual("public_html", document.source_method)
        self.assertNotIn("<article>", document.body)

        opener.open.return_value = _Response(
            b"%PDF-1.7 payload", "application/pdf", "https://official.example/release.pdf"
        )
        pdf = PublicDocumentFetcher(
            opener=opener,
            resolver=lambda *a, **k: PUBLIC_IP,
            pdf_extractor=lambda payload, timeout: "Official PDF content. " * 8,
        ).fetch(self._item(url="https://official.example/release.pdf"))
        self.assertEqual(ContentLevel.DOCUMENT, pdf.level)
        self.assertEqual("public_pdf", pdf.source_method)

    def test_fetcher_decodes_bounded_gzip(self) -> None:
        html = ("<article><h1>Official release</h1><p>" + "Public facts. " * 12 + "</p></article>").encode()
        response = _Response(gzip.compress(html), "text/html; charset=utf-8", "https://official.example/release")
        response.headers["Content-Encoding"] = "gzip"
        opener = Mock()
        opener.open.return_value = response
        document = PublicDocumentFetcher(opener=opener, resolver=lambda *a, **k: PUBLIC_IP).fetch(self._item())
        self.assertIn("Official release", document.body)

    def test_presscorner_uses_official_print_pdf_and_preserves_origin(self) -> None:
        url = "https://ec.europa.eu/commission/presscorner/detail/en/ip_26_1900"
        print_url = "https://ec.europa.eu/commission/presscorner/api/files/document/print/en/ip_26_1900/IP_26_1900_EN.pdf"
        item = replace(self._item(), request=ContentFetchRequest(url, ("ec.europa.eu",)))
        opener = Mock()
        opener.open.return_value = _Response(b"%PDF-1.7 public print", "application/pdf", print_url)
        document = PublicDocumentFetcher(
            opener=opener, resolver=lambda *a, **k: PUBLIC_IP,
            pdf_extractor=lambda payload, timeout: "Official Commission print document. " * 6,
        ).fetch(item)
        self.assertEqual(print_url, opener.open.call_args.args[0].full_url)
        self.assertEqual(url, document.metadata["requested_url"])
        self.assertEqual(ContentLevel.DOCUMENT, document.level)
        for other in (
            url + "?redirect=elsewhere", url.replace("ec.europa.eu", "ec.europa.eu.example"),
            url.replace("/detail/", "/other/"), url.replace("/ip_26_1900", "/../secret"),
            url.replace("https:", "http:"), url.replace("ec.europa.eu", "ec.europa.eu:8443"),
        ):
            self.assertEqual(other, public_document_url(other))

    def test_blocked_document_is_not_retried_or_replaced_by_another_endpoint(self) -> None:
        opener = Mock()
        opener.open.side_effect = urllib.error.HTTPError(
            "https://official.example/document", 403, "Forbidden", Message(), None
        )
        with self.assertRaises(ContentFetchError) as error:
            PublicDocumentFetcher(opener=opener, resolver=lambda *a, **k: PUBLIC_IP).fetch(self._item())
        self.assertEqual("http_403", error.exception.kind)
        self.assertFalse(error.exception.retryable)
        self.assertEqual(1, opener.open.call_count)

    def test_real_commission_pdf_snapshot_uses_bounded_production_extractor(self) -> None:
        url = "https://ec.europa.eu/commission/presscorner/detail/en/ip_26_1900"
        print_url = public_document_url(url)
        payload = (Path(__file__).parent / "fixtures" / "ec-ip-26-1900.pdf").read_bytes()
        opener = Mock()
        opener.open.return_value = _Response(payload, "application/pdf", print_url)
        item = replace(self._item(), request=ContentFetchRequest(url, ("ec.europa.eu",)))
        document = PublicDocumentFetcher(
            opener=opener, resolver=lambda *a, **k: PUBLIC_IP,
        ).fetch(item)
        self.assertEqual(ContentLevel.DOCUMENT, document.level)
        self.assertEqual(url, document.metadata["requested_url"])
        self.assertIn("Commission disburses", document.body)
        self.assertIn("Ukraine Support Loan", document.body)
        self.assertIn("IP/26/1900", document.body)
        self.assertGreater(len(document.body), 4000)

    def test_content_level_is_independent_of_failed_enrichment_and_analysis(self) -> None:
        for level, has_full in (("metadata", False), ("excerpt", False), ("full_text", True)):
            state = content_availability(
                [{"level": level, "body": "Saved evidence"}, {"level": "analysis", "body": "AI text"}],
                {"status": "dead", "failure_kind": "http_403"},
            )
            self.assertEqual({"level": level, "fetch_outcome": "blocked", "has_full_text": has_full}, state)

    def test_pages_that_never_work_are_not_asked_for(self) -> None:
        for url, expected in (
            ("https://earthquake.usgs.gov/earthquakes/eventpage/us7000abcd", False),
            ("https://ec.europa.eu/commission/presscorner/detail/en/fs_26_1900", False),
            ("https://ec.europa.eu/commission/presscorner/detail/en/ip_26_1900", True),
        ):
            self.assertEqual(expected, supports_public_document_fetch(url), url)

    def test_the_announcement_begins_behind_the_menu(self) -> None:
        page = "\n\n".join(["国内成品油价格调整-国家发展和改革委员会", "首页 > 新闻动态 > 新闻发布", "国内成品油价格调整", "发布时间：2026/12/24", "[ 打印 ]",
                            "自12月24日24时起，国内汽、柴油（标准品）价格每吨分别下调275元、270元。", "相关部门要加大市场监督检查力度，维护正常市场秩序。", "附件：", "排行榜"])
        lead = lead_text(page, "国内成品油价格调整")
        self.assertTrue(lead.startswith("自12月24日24时起"))
        self.assertNotIn("附件", lead)
        self.assertTrue(article_text(page, "国内成品油价格调整").startswith("自12月24日24时起"))
        boilerplate = "The Federal Reserve, the central bank of the United States, provides the nation with a safe and stable financial system."
        news = "The Federal Reserve Board on Thursday announced that it had prohibited a former employee from the banking industry."
        fed = "\n\n".join(["Skip to main content", boilerplate, "Press Release", news])
        self.assertEqual(news, lead_text(fed, "Board issues action", other_pages=[boilerplate + "\n\nAnother page"]))
        # A PDF breaks its lines anywhere.
        self.assertEqual("Today, the European Commission disbursed more than 38 billion euros to Bulgaria, Croatia, Greece, "
                         "Hungary, the Netherlands and Poland to support key investments.",
                         lead_text("Press\n\nToday, the European Commission disbursed more than 38 billion euros to Bulgaria, Croatia, Greece,\n\n"
                                   "Hungary, the Netherlands and Poland to support key investments.", "Commission disburses"))
        self.assertEqual("", lead_text("Home\n\nMenu\n\nFull Text [PDF 339KB]", "Speech by the Governor"))

    def test_a_summary_that_repeats_the_headline_says_nothing(self) -> None:
        for title, summary, expected in (
            ("Alert: Flooding", "", True), ("Alert: Flooding", "Alert: flooding", True),
            ("Alert: Flooding", "The post Alert: Flooding appeared first on U.S. Embassy.", True), ("Alert: Flooding", "Roads are closed in two counties.", False),
        ):
            self.assertEqual(expected, summary_says_nothing(title, summary), summary)

    @staticmethod
    def _item(
        *, url: str = "https://official.example/document", max_response_bytes: int = 4096
    ):
        from argus.content import ContentFetchWorkItem

        return ContentFetchWorkItem(
            1,
            2,
            ContentFetchRequest(url, ("official.example",), max_response_bytes, 10),
            "lease",
            1,
        )


class ContentPersistenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.config = production_config(Path(self.temporary.name))
        self.database = Database(self.config.service.database_path)
        self.rules = RuleSet.from_config(self.config.rules, self.config.ntfy.default_topic)

    def tearDown(self) -> None:
        self.database.close()
        self.temporary.cleanup()

    def _public_observation(self, identity: str):
        item = observation(identity, f"Breaking: official release {identity}", "Feed excerpt")
        return replace(
            item,
            content_documents=(
                ContentDocumentDraft(
                    ContentLevel.EXCERPT,
                    "rss_description",
                    "Feed excerpt",
                    canonical_url=item.url,
                ),
            ),
            content_fetch=ContentFetchRequest(
                item.url, ("www.bloomberg.com",), max_response_bytes=4096, timeout_seconds=10
            ),
        )

    def test_baseline_saves_feed_content_but_does_not_crawl_backlog(self) -> None:
        self.database.record_source_success(
            "bloomberg_markets",
            FeedFetchResult((self._public_observation("baseline"),), None, None),
            self.rules,
            NOW,
            "eos",
        )
        status = self.database.status()["content"]
        self.assertEqual({}, status["fetch_jobs"])

    def test_new_item_has_durable_lease_retry_completion_and_detail(self) -> None:
        self.database.record_source_success(
            "bloomberg_markets", FeedFetchResult((), None, None), self.rules, NOW, "eos"
        )
        self.database.record_source_success(
            "bloomberg_markets",
            FeedFetchResult((self._public_observation("new"),), None, None),
            self.rules,
            NOW + 1,
            "eos",
        )
        first = self.database.claim_content_fetch(NOW + 1, lease_seconds=20)
        self.assertIsNotNone(first)
        assert first is not None
        self.assertIsNone(self.database.claim_content_fetch(NOW + 20, lease_seconds=20))
        second = self.database.claim_content_fetch(NOW + 21, lease_seconds=20)
        self.assertIsNotNone(second)
        assert second is not None
        self.assertFalse(
            self.database.complete_content_fetch(
                first,
                ContentDocumentDraft(ContentLevel.DOCUMENT, "public_text", "stale " * 20),
                NOW + 21,
            )
        )
        state = self.database.fail_content_fetch(
            second,
            "temporary",
            NOW + 21,
            NOW + 30,
            retryable=True,
            failure_kind="timeout",
        )
        self.assertEqual("retry", state)
        third = self.database.claim_content_fetch(NOW + 30)
        assert third is not None
        self.assertTrue(
            self.database.complete_content_fetch(
                third,
                ContentDocumentDraft(
                    ContentLevel.DOCUMENT,
                    "public_text",
                    "Official document body. " * 8,
                    canonical_url=third.request.url,
                    rights_policy="public_official_document",
                ),
                NOW + 31,
            )
        )
        alert_id = int(self.database.list_alerts()[0]["id"])
        detail = self.database.get_alert_detail(alert_id)
        assert detail is not None
        self.assertEqual("document", detail["documents"][0]["level"])
        self.assertEqual("completed", detail["content_fetch"]["status"])

    def test_nonretryable_failure_becomes_dead(self) -> None:
        self.database.record_source_success(
            "bloomberg_markets", FeedFetchResult((), None, None), self.rules, NOW, "eos"
        )
        self.database.record_source_success(
            "bloomberg_markets",
            FeedFetchResult((self._public_observation("dead"),), None, None),
            self.rules,
            NOW + 1,
            "eos",
        )
        item = self.database.claim_content_fetch(NOW + 1)
        assert item is not None
        self.assertEqual(
            "dead",
            self.database.fail_content_fetch(
                item,
                "unsupported",
                NOW + 2,
                NOW + 30,
                retryable=False,
                failure_kind="unsupported_type",
            ),
        )
        detail = self.database.get_alert_detail(int(self.database.list_alerts()[0]["id"]))
        assert detail is not None
        self.assertEqual("Feed excerpt", detail["documents"][0]["body"])
        self.assertEqual(
            {"level": "excerpt", "fetch_outcome": "unsupported", "has_full_text": False},
            detail["content_availability"],
        )

    def _queue_host_items(self, *hosts: str) -> None:
        self.database.record_source_success(
            "bloomberg_markets", FeedFetchResult((), None, None), self.rules, NOW, "eos"
        )
        items = []
        for index, host in enumerate(hosts):
            item = self._public_observation(f"host-{index}")
            url = f"https://{host}/release/{index}"
            items.append(replace(item, url=url, content_fetch=ContentFetchRequest(url, (host,))))
        self.database.record_source_success(
            "bloomberg_markets", FeedFetchResult(tuple(items), None, None), self.rules, NOW + 1, "eos"
        )

    def test_parser_retry_is_explicit_bounded_and_does_not_revive_access_denial(self) -> None:
        self._queue_host_items("parser.example", "blocked.example")
        parser = self.database.claim_content_fetch(NOW + 1)
        assert parser is not None
        self.database.fail_content_fetch(parser, "empty", NOW + 2, NOW + 3,
                                        retryable=False, failure_kind="empty_content")
        blocked = self.database.claim_content_fetch(NOW + 3)
        assert blocked is not None
        self.database.fail_content_fetch(blocked, "blocked", NOW + 4, NOW + 5,
                                        retryable=False, failure_kind="http_403")
        with self.assertRaises(ValueError):
            self.database.retry_content_parser_jobs(
                [parser.id, blocked.id], reason="parser upgraded", actor="operator", now=NOW + 6,
            )
        jobs = self.database.list_content_fetch_jobs("bloomberg_markets")
        self.assertEqual({"dead"}, {job["status"] for job in jobs})
        self.assertEqual(1, self.database.retry_content_parser_jobs(
            [parser.id], reason="parser upgraded", actor="operator", now=NOW + 6,
        ))
        restarted = self.database.claim_content_fetch(NOW + 6)
        assert restarted is not None
        self.assertEqual(parser.id, restarted.id)
        self.assertEqual(1, restarted.attempts)
        audit = self.database.connection.execute(
            "SELECT details_json FROM admin_auth_audit WHERE action='content_parser_retry'"
        ).fetchone()
        self.assertIn("empty_content", audit["details_json"])

    def test_host_pause_survives_restart_without_blocking_other_hosts_or_spending_attempts(self) -> None:
        self._queue_host_items("blocked.example", "blocked.example", "other.example")
        first = self.database.claim_content_fetch(NOW + 1)
        assert first is not None
        self.database.fail_content_fetch(
            first, "forbidden", NOW + 2, NOW + 20, retryable=False, failure_kind="http_403"
        )
        other = self.database.claim_content_fetch(NOW + 3)
        assert other is not None
        self.assertEqual("https://other.example/release/2", other.request.url)
        self.database.complete_content_fetch(other, ContentDocumentDraft(ContentLevel.DOCUMENT, "public_text", "body"), NOW + 4)
        self.database.close()
        self.database = Database(self.config.service.database_path)
        self.assertIsNone(self.database.claim_content_fetch(NOW + 100))
        pending = self.database.connection.execute("SELECT attempts, failure_kind, next_attempt_at FROM content_fetch_jobs WHERE status='pending'").fetchone()
        self.assertEqual((0, "host_backoff", NOW + 3602), tuple(pending))
        probe = self.database.claim_content_fetch(NOW + 3602)
        assert probe is not None
        self.assertEqual(1, probe.attempts)
        self.assertEqual("https://blocked.example/release/1", probe.request.url)
        self.assertEqual(0, self.database.get_source_state("bloomberg_markets").consecutive_failures)

    def test_transient_host_pause_expires_without_self_extension(self) -> None:
        self._queue_host_items("temporary.example", "temporary.example")
        first = self.database.claim_content_fetch(NOW + 1)
        assert first is not None
        self.database.fail_content_fetch(
            first, "unavailable", NOW + 2, NOW + 10, retryable=True, failure_kind="http_503"
        )
        self.assertIsNone(self.database.claim_content_fetch(NOW + 12))
        self.assertIsNone(self.database.claim_content_fetch(NOW + 100))
        retry = self.database.claim_content_fetch(NOW + 122)
        assert retry is not None
        self.assertEqual(first.id, retry.id)
        self.assertEqual(2, retry.attempts)
        self.database.complete_content_fetch(retry, ContentDocumentDraft(ContentLevel.DOCUMENT, "public_text", "body"), NOW + 123)
        self.assertIsNotNone(self.database.claim_content_fetch(NOW + 123))

    def test_dead_link_does_not_pause_sibling_document_after_restart(self) -> None:
        self._queue_host_items("gone.example", "gone.example")
        first = self.database.claim_content_fetch(NOW + 1)
        assert first is not None
        self.database.fail_content_fetch(
            first, "gone", NOW + 2, NOW + 10, retryable=False, failure_kind="http_410"
        )
        self.database.close()
        self.database = Database(self.config.service.database_path)
        pending = self.database.claim_content_fetch(NOW + 3)
        assert pending is not None
        self.assertEqual("https://gone.example/release/1", pending.request.url)
        self.assertEqual(1, pending.attempts)
        first_row = self.database.connection.execute(
            "SELECT status, attempts FROM content_fetch_jobs WHERE id=?", (first.id,)
        ).fetchone()
        self.assertEqual(("dead", 1), tuple(first_row))

    def test_short_page_does_not_pause_other_pages(self) -> None:
        self._queue_host_items("official.example", "official.example")
        first = self.database.claim_content_fetch(NOW + 1)
        assert first is not None
        self.database.fail_content_fetch(
            first, "short", NOW + 2, NOW + 10, retryable=False, failure_kind="empty_content"
        )
        self.assertIsNotNone(self.database.claim_content_fetch(NOW + 3))

    # --- one text for each address, kept as long as it is of use ---------------
    def _bring(self, now: int, *items) -> None:  # type: ignore[no-untyped-def]
        self.database.record_source_success("bloomberg_markets", FeedFetchResult(items, None, None), RuleSet(()), now, "eos")

    def _official(self, identity: str, url: str = "", title: str = "", at: int = NOW):  # type: ignore[no-untyped-def]
        url = url or f"https://official.example/{identity}"
        return replace(observation(identity, title or f"Official notice number {identity}", timestamp=at), url=url,
                       content_fetch=ContentFetchRequest(url, ("official.example",)))

    def _complete(self, now: int, body: str) -> None:
        job = self.database.claim_content_fetch(now)
        assert job is not None
        self.assertTrue(self.database.complete_content_fetch(job, ContentDocumentDraft(ContentLevel.FULL_TEXT, "public_html", body, canonical_url=job.request.url), now))

    def _texts(self) -> list[str]:
        return [row[0] for row in self.database.connection.execute("SELECT body FROM content_documents ORDER BY id")]

    def test_a_bare_title_gets_its_first_paragraph_as_summary(self) -> None:
        self._bring(NOW)
        self._bring(NOW + 1, self._official("1", title="Rate decision of the board"))
        paragraph = "The board decided today to lower the key interest rate by a quarter of a percentage point to three percent."
        self._complete(NOW + 2, f"Home\n\nMenu\n\nRate decision of the board\n\n{paragraph}\n\nContact")
        self.assertEqual(paragraph, self.database.connection.execute("SELECT summary FROM observations").fetchone()[0])
        self.assertTrue(self.database.get_analysis_text(1, max_chars=4000).startswith(paragraph))

    def test_the_feed_words_are_not_stored_twice_but_still_shown(self) -> None:
        self._bring(NOW)
        self.database.record_source_success("bloomberg_markets", FeedFetchResult((observation("x", "Breaking: emergency meeting", "Feed excerpt"),), None, None),
                                            self.rules, NOW + 1, "eos")
        self.assertEqual([], self._texts())
        detail = self.database.get_alert_detail(int(self.database.list_alerts()[0]["id"]))
        assert detail is not None
        self.assertEqual([("excerpt", "Feed excerpt")], [(item["level"], item["body"]) for item in detail["documents"]])

    def test_two_sources_share_one_text_and_a_revision_replaces_it(self) -> None:
        self._bring(NOW)
        page = "https://official.example/page"
        self._bring(NOW + 1, self._official("a", page, "Bridge collapse injures 3 people"))
        self._complete(NOW + 2, "First version of the page. " * 8)
        self._bring(NOW + 3, self._official("b", page, "Same page in another list"))
        self.assertIsNone(self.database.claim_content_fetch(NOW + 4))
        self.assertTrue(self.database.get_analysis_text(2, max_chars=20).startswith("First version"))
        self._bring(NOW + 5, self._official("a", page, "Bridge collapse injures 80 people"))
        self._complete(NOW + 6, "Second version of the page. " * 8)
        self.assertEqual(1, len(self._texts()))
        for identity in (1, 2, 3):
            self.assertTrue(self.database.get_analysis_text(identity, max_chars=20).startswith("Second version"))

    def test_the_same_notice_behind_many_addresses_is_not_a_text(self) -> None:
        self._bring(NOW)
        self._bring(NOW + 1, *(self._official(str(index)) for index in range(4)))
        for index in range(4):
            self._complete(NOW + 2 + index, "The application supports most recent browsers, view supported browsers. " * 2)
        self.assertEqual(2, len(self._texts()))
        states = [tuple(row) for row in self.database.connection.execute("SELECT status,failure_kind FROM content_fetch_jobs ORDER BY id")]
        self.assertEqual([("completed", None)] * 2 + [("dead", "placeholder")] * 2, states)

    def test_a_site_that_refuses_every_page_is_asked_once_a_week(self) -> None:
        self._bring(NOW)
        now = NOW
        for index in range(5):
            now += 7200
            self._bring(now, self._official(f"r{index}", at=now))
            job = self.database.claim_content_fetch(now)
            assert job is not None
            self.database.fail_content_fetch(job, "refused", now, now, retryable=False, failure_kind="http_403")
        self._bring(now + 7200, self._official("r5", at=now + 7200))
        self.assertEqual(5, self.database.connection.execute("SELECT COUNT(*) FROM content_fetch_jobs").fetchone()[0])
        self._bring(now + 8 * 86400, self._official("r6", at=now + 8 * 86400))
        self.assertEqual(6, self.database.connection.execute("SELECT COUNT(*) FROM content_fetch_jobs").fetchone()[0])

    def test_a_job_that_never_comes_back_ends(self) -> None:
        self._bring(NOW)
        self._bring(NOW + 1, self._official("1"))
        claimed = [self.database.claim_content_fetch(NOW + index * 100, lease_seconds=60) for index in range(1, 9)]
        self.assertEqual(5, sum(item is not None for item in claimed))
        self.assertEqual("dead", self.database.connection.execute("SELECT status FROM content_fetch_jobs").fetchone()[0])

    def test_old_texts_leave_in_small_steps_unless_somebody_cited_them(self) -> None:
        self._bring(NOW)
        for index in range(1000):
            self.database.connection.execute(
                "INSERT INTO observations(id,source_id,publisher,dedupe_scope,external_id,published_at,fetched_at,title,summary,url,attributes_json) "
                "VALUES(?,'s','P','s',?,?,?,'t','','','{}')", (index + 1, str(index), NOW, NOW + (25 * 86400 if index % 2 else 0)))
            for level in ("full_text", "excerpt"):
                self.database.connection.execute(
                    "INSERT INTO content_documents(observation_id,level,source_method,body,media_type,content_hash,rights_policy,fetched_at,created_at) "
                    "VALUES(?,?,'x','body','text/plain','h','r',0,0)", (index + 1, level))
        self.database.connection.execute(
            "INSERT INTO alerts(observation_id,rule_id,dedupe_key,topic,title,message,priority,tags_json,click_url,status,next_attempt_at,created_at,"
            "notification_category) VALUES(1,'r','k','eos','t','m',3,'[]','','delivered',0,0,'news')")
        self.database.connection.commit()
        now, removed = NOW + 30 * 86400, []
        while not removed or self.database._trim_position:
            before = len(self._texts())
            self.assertIsNone(self.database.claim_content_fetch(now))
            removed.append(before - len(self._texts()))
        self.assertLessEqual(max(removed), 400)
        self.assertGreater(len(removed), 4)
        self.assertEqual(501, len(self._texts()))

    def test_a_text_has_a_size_nobody_exceeds(self) -> None:
        self.assertLessEqual(MAX_DOCUMENT_CHARACTERS, 40_000)
        self.assertLessEqual(len(plain_text("<p>" + "word " * 20_000 + "</p>")), 40_000)

    def test_schema_thirteen_migrates_content_tables(self) -> None:
        copied = Path(self.temporary.name) / "schema13.db"
        source = sqlite3.connect(self.database.path)
        target = sqlite3.connect(copied)
        source.backup(target)
        target.execute("DROP TABLE content_fetch_jobs")
        target.execute("DROP TABLE content_documents")
        target.execute("PRAGMA user_version=13")
        target.commit()
        source.close()
        target.close()
        migrated = Database(copied)
        try:
            self.assertEqual(SCHEMA_VERSION, migrated.status()["database_schema"])
            tables = {
                row[0]
                for row in migrated.connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            self.assertIn("content_documents", tables)
            self.assertIn("content_fetch_jobs", tables)
        finally:
            migrated.close()


if __name__ == "__main__":
    unittest.main()
