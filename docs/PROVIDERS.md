# Providers and news source catalog

## Design boundary

A provider definition is metadata, not a long-lived client object. The immutable
`ProviderSpec` describes a source kind's capabilities, settings schema,
credential references, safe connection-test strategy, URL policy, and whether a
runtime collector exists. `SourceConfig` remains the concrete configured source,
and a collector factory owns network or host access.

This separates four concerns:

1. `providers.py` declares what a provider needs and can do.
2. `config.py` validates a source through the selected registry.
3. `adapters.py` binds source kinds to collector factories.
4. collectors normalize results into the existing `Observation` contract.

`SourceCollector.fetch(SourceState) -> FeedFetchResult` is the runtime contract.
The registry rejects factories without a callable `fetch`; the result batches
retain the established `Observation`, conditional-cache fields, warning and
cursor contracts. Collectors never commit cursors or send notifications. The
repository atomically records a batch and its cursor only after a successful
fetch; adapter-specific partial-page/UID handling must preserve unseen items.
The extension contract test registers a custom replay collector, verifies first
poll baselining, replays the batch without duplicates and confirms that cursor
state changes only on ingestion. This extends the existing registry rather than
adding a second source-plugin dispatcher.

The default registry is immutable. An embedding application can call
`DEFAULT_PROVIDER_REGISTRY.extend(spec)` and pass that registry plus a factory to
configuration loading and `build_collector`; adding a provider no longer
requires another core `if kind == ...` branch.

## Built-in provider capabilities

| Kind | Main capabilities | Credential references | Connection test | Runtime |
|---|---|---|---|---|
| `rss` | feed/news items | none | one bounded HTTPS fetch | active |
| `official_list` | dated official news announcements | none | one bounded HTTPS fetch/parser pass | active |
| `hot_board` | ranked entries of a public hot list; feeds social topics, not events | none | one bounded HTTPS fetch/parser pass | active |
| `youtube` | feed/video updates | none | one bounded official channel-feed fetch | active |
| `x` | social posts | `bearer_token_env` | read-only API call | active |
| `imap` | email messages | `username_env`, `password_env` | read-only mailbox probe | active |
| `market` | Alpaca US-equity quotes and stateful incidents | `api_key_env`, `api_secret_env` | read-only Alpaca API call | active |
| `host` | host health and stateful incidents | none | non-mutating local probe | active |
| `mqtt` | sensor events | none yet | configuration only | disabled/fail-closed |
| `heartbeat` | outbound liveness | none in source config | configuration only | disabled/fail-closed |

A credential field stores only the environment variable name. Secret values stay
in the service environment and must never enter managed source JSON, the catalog,
logs, or revision history.

Connection tests are required to be side-effect free. A test must use the same
URL allowlist, TLS, timeout, response-size limit, and credential-to-host binding
as the real collector. IMAP tests select mailboxes read-only; host tests do not
start, stop, or reconfigure services.

The legacy-compatible kind name `market` is specifically the Alpaca snapshot
adapter: its authentication headers, URL path and response shape are Alpaca
contracts, not a generic JSON market interface. IBKR, Hong Kong market data, or
another vendor requires a separate provider kind and adapter so symbol semantics,
entitlements, trading calendars and response validation remain honest and
testable.

## Adding a provider

A new provider should be a narrow adapter, not a special pipeline:

1. Declare one `ProviderSpec`, including capabilities and every setting or
   credential reference.
2. Add provider-specific validation only for invariants that generic field
   metadata cannot express.
3. Implement a collector that returns normalized observations and owns a
   resumable cursor if pagination is possible.
4. Register its factory at the composition boundary.
5. Add contract tests for baseline behavior, retry/cursor safety, bounded input,
   credential-host binding, and partial failure.

Do not add a provider if it requires scraping protected article HTML, bypassing a
paywall, storing account cookies, or silently accepting an arbitrary redirect or
credential destination.

## News source catalog

`news_catalog.py` is a reviewed catalog of source templates, verified on
2026-09-05. It is deliberately not an enablement list. Nothing is collected
until an administrator selects a feed, reviews the generated draft, and saves
it. Selected public feeds default to enabled; credential-bound providers remain
disabled until credentials and stable target identifiers are configured.
Templates store feed metadata and the original article link only; they do not
fetch article pages or circumvent publisher access controls.

| Publisher | Catalog support | Access note |
|---|---|---|
| Bloomberg | Markets, Politics, Technology, Economics official RSS | mixed/public metadata; articles may require subscription |
| The Wall Street Journal | World, Markets, US Business official RSS endpoints | subscription content remains protected |
| The Economist | World this week, Finance & economics, Business, Science & technology endpoints | endpoint availability and subscription policy must be tested |
| Financial Times | World and Global Economy RSS-format endpoints | full articles remain under FT access controls |
| Reuters | no generic public URL pinned | use Reuters Connect/licensed service or a user-confirmed official URL |
| Associated Press | no generic public URL pinned | use AP Media API/licensed service or a user-confirmed official URL |
| Federal Reserve Board | all press releases, monetary policy, speeches | public official RSS |
| U.S. SEC | press releases | public official RSS; use conservative polling |
| European Central Bank | press releases | public official RSS |
| Bank of Japan | official updates | public official RSS; primary source, Japan priority 4 |
| Japan Meteorological Agency | high-frequency disaster and weather notices | public official JMAXML Atom |
| National Development and Reform Commission (China) | press releases | public official RSS; primary source |
| World Health Organization | news releases and statements | public official RSS |
| NASA | news releases | public official RSS |
| U.S. Geological Survey | significant earthquakes | public official Atom |
| NVIDIA Newsroom | technology and AI announcements | public official RSS; first-party NVIDIA statements only |
| U.S. Embassy in China | consular, disaster and security alerts | verified official Alerts RSS; bounded retries handle intermittent site throttling |

Publisher endpoints and terms can change after the verification date. Before
activation, review the catalog evidence URL, confirm the exact feed URL and host
allowlist, run the provider's connection test, and inspect a sample of normalized
observations. A failed test must leave the source disabled.

The 2026-09-05 production content check found that the public WSJ feeds return
HTTP 200 but stop at 2025-01-27. Those endpoints remain documented for diagnosis,
not endorsed as working real-time news sources. The configured WSJ sources are
disabled until a current authorized feed is available. Bloomberg, FT and The
Economist had current entries; sparse official monetary-policy announcements
must not be judged on a daily-news publication schedule.

RSS `settings.max_content_age_seconds` optionally rejects a feed whose newest
entry is older than its publishing policy (`0` disables this check). When
enabled, conditional caching is bypassed so repeated 304 responses cannot hide
stale content. Catalog news templates carry conservative publisher-specific
limits; infrequent central-bank and regulator announcements leave it disabled.
The connection test checks content freshness as well as transport/parsing.

Official HTML announcement indexes use `kind = "official_list"`. They reuse the
RSS transport's HTTPS allowlist, public-DNS, redirect, MIME and size checks. Only
dated article links beneath `settings.article_url_prefixes` are retained; date-only
values use `settings.timezone`. Script content, pagination and arbitrary links are
not followed. An empty index fails visibly so a redesign cannot appear healthy.
Current templates assume UTF-8 and TRS-style dated URLs or a nested HTML `time`;
the State Council's documented page payload uses the dedicated bounded JSON
index mode, while Japanese MOF groups links beneath dated anchors. Other layouts
need a tested adapter change. Content enrichment remains independent.
RSS 1.0/RDF is also accepted for ministries that publish that format.

RSS transport accepts identity or gzip encoding and applies the configured size
limit to both compressed and decoded content. This is required by the UN Chinese
feed's CDN and prevents a compressed response from becoming an unbounded input.
JMA's feed title is a bulletin category, so that source explicitly promotes the
entry content to the headline before rule evaluation; the category label alone
must never trigger a severe-weather alert.

JMA is intentionally a bounded evidence source, not an interrupt source. It
polls every twelve hours with default importance 1. A reviewed retention profile
drops local advisories before persistence and keeps only signals with plausible
international impact: major-tsunami warnings, maximum intensity 6-upper/7
earthquakes, magnitude-8+ earthquakes, and Nankai Trough megaquake warnings.
Every retained item is explicitly ineligible for direct notification even if an
operator later adds the source to a text rule.
Feed freshness is checked before filtering, so a healthy hour with no retained
item is not reported as a source outage. Internationally significant disasters
are alerted through the five-minute USGS significant-earthquake feed and reviewed
global breaking-news sources.

Catalog entries are templates, not live configuration. The requested September
2026 regional rollout is selected in `argus.news_rollout`; use
`scripts/operations/activate_news_sources.py --config /etc/argus/config.toml
--expect-revision N` to preview and fetch every addition. Adding `--apply` commits
the complete configuration through the managed repository in one revision after
all probes pass. Existing sources, their enabled flags, analysis and daily digest
policies remain intact. Check daemon acknowledgement and every new source's first
successful baseline before reporting rollout complete. No historical notifications
are sent at baseline. Rollback uses the previous managed revision via the admin API.

China's NDRC RSS was empty on 2026-09-12; use the HTML index. WHO's old feed stopped
at 2026-02-25, while its current page returned HTTP 403, so it is excluded from this
rollout. JMA publishes XML bulletin links; the generic HTML/PDF content worker does
not parse JMAXML, so its template keeps feed metadata only. Japan's MOFA/METI and
China's NHC returned access errors during review and are not claimed as coverage.

RSS and official indexes expose these content policies:

- `feed_metadata_and_original_link_only`: store title, Feed excerpt, and link only;
  this is mandatory for commercial or subscription publishers by default.
- `feed_full_text_allowed`: store a full body only when the Feed itself explicitly
  carries it and the operator has confirmed the right to retain it.
- `public_document_full_text`: for government, central-bank, regulator, public-health,
  and scientific first-party sources; new item links may be fetched as bounded public
  HTML/PDF documents. It must not be used to bypass paywalls.

Some legacy official feeds, including BOJ, still emit HTTP article links. The
RSS adapter upgrades a stored article link to HTTPS only when its hostname is
already in the exact source allowlist; it never fetches the article as part of
that conversion.

The catalog distinguishes three integration modes:

- `verified_rss`: a reviewed feed template is available.
- `user_confirmed_official_url`: the user must provide and confirm an official
  HTTPS feed URL.
- `licensed_provider`: use an authorized API/feed under the publisher's terms;
  no public URL is invented by EyeOfSauron and it cannot be forced through the
  generic RSS collector.

`NEWS_SOURCE_CATALOG.source_template(...)` returns an ordinary source mapping, so
it passes through the same strict configuration validator as a hand-written TOML
source. Enabling a verified template without `user_confirmed=True` fails. A
future user-supplied official RSS URL must require explicit confirmation and an
exact HTTPS host allowlist. Licensed JSON/API products require a dedicated
provider adapter that implements their authentication, pagination, and rights
metadata instead of pretending to be RSS.
