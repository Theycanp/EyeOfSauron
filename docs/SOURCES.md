# Source lifecycle and reviewed coverage

## Catalog and adapters

The catalog in `news_catalog.py` is inert reviewed metadata. It declares exact
HTTPS endpoints, host allowlists, access model, content policy, region, source
tier, default importance, and evidence. Runtime sources are managed configuration
and are instantiated through provider/collector ports. A catalog entry alone does
not run a collector.

Before a source is enabled by a rollout, the operations script performs a real
network fetch and parser pass. If any new source fails, no configuration revision
is written. First success establishes a baseline, so adding an existing feed does
not flood ntfy with historical entries.

Offline parser replay fixtures in `tests/fixtures/` retain short attributed
public RSS/RDF and official HTML excerpts. `tests/test_source_replay.py` checks
stable IDs, publication times, publisher metadata, duplicate filtering and
fail-closed behavior when a page layout or encoding changes. Add a reviewed
fixture when a source-specific parser is introduced or repaired.

## Current policy

Commercial sources retain feed metadata/excerpts and original links. Public
first-party sources may queue bounded text extraction for published HTML/PDF.
Exact host allowlists, public-address DNS checks, manual redirect validation,
timeouts, compressed/output size limits, and content-type checks constrain access.

Source regions use the macro taxonomy `EAST_ASIA`, `NORTH_AMERICA`, `EUROPE`,
`AUSTRALIA_OCEANIA`, `SOUTHEAST_ASIA`, `MIDDLE_EAST`, `SOUTH_AMERICA`, and
`AFRICA`, with `GLOBAL`/`OTHER` fallbacks. Historical `CN`, `JP`, and `US`
values remain accepted and are mapped to their macro families only for ranking;
there is no forced region quota.

Normal government, science, and corporate announcements enter the digest.
Auditable weighted rules send immediate messages only for high-signal patterns
such as major emergencies, material monetary-policy changes, severe disasters,
or embassy security alerts. A source being primary does not mean every item is
urgent.

USGS significant earthquakes, GDACS alerts and independently reviewed global
reporting decide whether a disaster has enough international impact to interrupt
the user. The JMA weather stream was retired on 2026-12-28: it never carried the
earthquake and tsunami bulletins it had been subscribed for.

## Source diagnostics and long-term quality

In the administration **监测来源** page, use **查看来源诊断** to inspect an
enabled or disabled source. The read-only route
`GET /api/source-health/<source_id>` uses `SourceHealthRepository`; SQL remains
inside the SQLite adapter. It reads one consistent transaction and never creates
collector state or changes quality weights. No schema migration is required.

The fields deliberately describe different things:

| Field | Evidence and interpretation |
|---|---|
| Last success / consecutive failures | Current collector state; a recovered failure is not an active outage. |
| Cumulative success rate | Persisted `success_count / poll_count`; a successful 304 counts as a successful poll. Counters include no per-attempt transport retry history. The start timestamp is unknown for migrated counters. |
| 24-hour / 7-day output | Distinct retained observations first ingested in the requested window, not all articles published then. Shared-scope deduplication attributes an item only to its first stored source. |
| Full-text coverage | Distinct observations in that 7-day ingestion cohort with a non-empty `full_text` or `document`; multiple document versions count once. This is content availability, not extraction success rate. |
| Content queue / error kinds | Current statuses of enrichment jobs attached to the same cohort. Metadata-only sources and first-poll baseline articles need not have such jobs. |

There is no per-poll history table, so `window_success_rate` is explicitly null;
the UI must not label cumulative counters as a 7-day success rate. Short
observation retention can make output counts incomplete; all counts refer to
data still retained. The diagnostic timestamp is displayed and refresh failures
retain the last readable snapshot with an error. This page does not trigger any
network request to the publisher. Connection tests remain a separate, bounded,
read-only action in the source editor; enable/disable still creates a managed
configuration revision.

**信源质量 → 权重调整记录** shows the existing audited feedback, override and
override-removal operations (latest 100), including actor, time and reason.
Quality remains based on explicit feedback: a 90-day decay half-life, at least
30 effective samples spanning at least 90 days, an 8-positive/2-negative prior,
automatic weights between 0.70 and 1.15, and at most 0.05 change per 30 days.
Manual bounded overrides take precedence. Transport failures and missing paid
article bodies do not become negative quality votes. Existing feedback/audit
records are preserved to support long-horizon evidence and accountability.
The UI also exposes the formula: each sample decays by `0.5^(age_days/90)`,
score is `(8 + positive) / (10 + positive + negative)`, and target weight is
`1 + (score - 0.8) * 0.75`, followed by eligibility, bounds and rate limiting.
Neutral votes count toward effective sample size but not the score denominator.

To roll back this UI/API addition, use the previous compatible release; no
source configuration or historical evidence is rewritten. Exact 7-day poll
availability remains deferred until a bounded history repository has an agreed
retention and schema migration. It must record every completed poll, including
304 and failures, survive restarts, and expose missing coverage before its rate
can be displayed honestly.

## 2026-12-27 coverage review

The first systematic measurement of what EOS receives, and what it misses.

**Against an independent list.** The day pages of Wikipedia's *Current events*
portal for 27 November to 26 December 2026 name 180 events with citations. A model
matched each against everything EOS had stored within a day and a half before and
two and a half days after, and rated its importance for this reader:

| Importance | Received |
| --- | --- |
| 4–5 (belongs in a daily digest) | 29 of 44 (66%) |
| 3 | 38 of 83 (46%) |
| Armed conflict, 4–5 | 13 of 26 (50%) |
| Politics and elections, 4–5 | 8 of 8 |

Missed events were mostly cited to Al Jazeera, Reuters and AFP: strikes in Yemen and
Iraq, tankers in the Strait of Hormuz, eastern Ukraine. All English world news came
from five newsrooms (Bloomberg, FT, New York Times, CNA, The Economist).

**Against every candidate at once.** 213 candidate addresses were read from the
production host. For the three days to 27 December all readable feeds and EOS were
grouped together: 161 events were important by the same rules, EOS had 76 (47%).

**What each existing source contributed** in 30 days showed one plain waste: the
all-of-government UK feed delivered 6,381 items, 0.3% of them news.

Changes, applied with `activate_news_sources.py --coverage` (idempotent; operator
choices are kept; `--skip-failing` leaves out what cannot be read at that moment):

- 17 newsrooms on every continent, among them BBC, Al Jazeera, France 24 and The
  Straits Times (which carry AFP and Reuters copy), The Hindu, Yonhap, SCMP, RTHK and
  China News Service; The Wall Street Journal under its new address; CNBC; six
  technology desks;
- first-party lists of the People's Bank of China, SAFE, MOFCOM, MIIT, the U.S.
  Treasury and State Department; five more central banks and statistics offices, the
  White House, USTR, the EU Council, and GDACS orange and red disaster alerts;
- public hot lists for [社会热点](SOCIAL_TOPICS.md);
- the UK feed is replaced by Downing Street and HM Treasury;
- the newsrooms that break or confirm news are read every two to three minutes.

Not connected, because the publisher refuses automated readers and this project does
not work around that: Reuters (401), Associated Press (403), AFP (403), Politico
Europe, The Times of Israel, Al Arabiya, Arab News, IMF, OPEC, NHC and China Customs
(403/412), BLS (403 for this collector). Their news arrives through other outlets.

### Collection rules added with this review

- **A date is not a time.** Lists that print only a day, and feeds that stamp every
  item with one fixed clock time, are marked `published_date_only`. After the first
  poll such an item counts as published when it was first seen. Before, an
  announcement of the Chinese statistics office looked ten hours old on arrival and
  could never interrupt.
- `index_format = "html_dated"` reads the most exact time a page offers: a second-exact
  stamp inside the address, a `<time>` element, or the date printed beside the link.
- The first successful poll is a baseline: its items may confirm an event but never
  cause a push, and undated ones stay out of the day entirely.
- An unchanged answer (HTTP 304) is trusted while the newest item seen is within the
  feed's freshness limit, so freshness no longer costs a full download every poll.
- A news source is reported as failing after three failures *and* six hours, with the
  others that are nearly there in the same message. Six or more that fail together for
  an hour produce one message about the connection instead; when it is over, whatever
  stays broken is judged by the ordinary rule again.
- The region of a report follows the countries in its headline; the desk's region is
  only a fallback.

## 2026-12-28: findings of the audit

`activate_news_sources.py --audit` applies the configuration part (idempotent, operator
choices are kept): JMA retired; freshness limits for the feeds that had none; the source
`market_quotes` with its rule `market_moves`; the server checks for backup, certificate,
and failed units.

**One item, one decision.** `sqlite_ingest.py` sorts every listed item before it takes the
write lock: *new*, *revised*, *seen* or *too old*.

- Spellings of one address are one item: `http`/`https`, and the time of the last edit
  that gov.uk appends (`#2026-12-23T10:00:00Z`) or the edition the BBC counts (`#3`).
- `seen_items` remembers what is listed, refreshed once a day, for a month after the item
  left the list (400 days without a date). Retention can delete a report without making
  it new again; dated items older than the retention period are skipped.
- A changed headline of an item younger than three days is a *revision* when it says
  something else: other figures, less than half of the words kept, or a clearly higher
  salience. The new version becomes a report of its own, dated when it was first seen,
  with `attributes.revises`, `earlier_title` and `first_published_at`; the earlier row
  stays as evidence. Polish, "live update" prefixes and wordings of another section are
  only remembered. At most six headlines count for one item.

**Silence.** A source that answers but brings nothing new for three times its longest
pause of the last 90 days (at least a day, at most 60; without the hours this server
was away) is told once at low priority and listed by `database.source_problems()`.
Hot lists count as silent when their entries stop moving for 12 hours. Replayed over the
three recorded months this finds one pause, of the Federal Reserve's speeches.

**Pages.** Texts are kept 21 days, longer only when a digest or notification cites the
item; one text for each address; at most 40,000 characters. The first real paragraph
becomes the summary of announcements that arrive as bare titles. Not fetched: USGS event
pages, Commission fact sheets, and any site that refused five pages in a row (tried again
after a week). The same short text behind several addresses is a notice, not a text.

**Market prices** (`quotes.py`) need no key. Three services are asked every five minutes and
each may fail alone: Tencent's quote service (indices, the largest companies, exchange rates,
oil, gold), the quote service behind CNBC's own pages (government bonds, VIX, dollar index)
and the public statistics of the Coinbase exchange. Sina refuses automated readers (403) and
Stooq excludes them in robots.txt, so neither is used. The robots.txt of CNBC's quote host
itself answers 403, so it neither allows nor forbids anything.

- `market_watch.py` holds the list in its groups and the threshold of each instrument, with
  the table of five years of daily prices behind it: about four messages a year for an index
  or a yield, about three for a company. Yields move in basis points; VIX is told at 30, 40
  and 50.
- `market_course.py` draws the line beside each price and says how rare a move is; pure, from
  `market_history`. A line fills up from the readings, so an instrument added today has a
  day's line at once and a month's after ten trading days.
- `market_moves.py` gathers. The first unusual move goes out at once, the next ones together
  an hour later. Twice the threshold and the index of a market not named yet break through. A company falling with its index, or
  a second bond of one country, makes no message of its own.
- Replayed over January 2022 to December 2026: 50 messages a year with one look at every
  close (42 days a year with any), about 77 with an invented path between the day's open,
  high, low and close (51 days a year); 2022 alone has twice as many as the years after it.
- Below the prices stand at most two headlines of the last twelve hours that name what moved,
  or the weightiest economic ones. They are called news of the same hours, never the cause.

**Agenda** (`agenda.py`, kind `agenda`) is what comes next, not news: it brings no reports and
no events, and its failures are shown on the console only. Both parts are the public calendar
of wallstreetcn.com, already in Chinese and by Beijing's clock. The economic calendar is asked
every two hours. Kept are figures its editors grade 3 or higher for the large economies (4 for
others), with what the market expects, and of the events those that move prices: decisions and
speeches of central banks, Treasury auctions, holidays of the exchanges, tariffs and export
controls, index changes, occasions of the giants. The dates of company reports are read once a
day and kept for about twenty companies named in the module. Where only the day is known the
text claims no hour. The result is the preference `agenda`, replaced with every good reading.

Tried before it: the calendar of faireconomy.media (English, without auctions, China's figures
graded low) and Nasdaq's earnings calendar (its robots.txt never answered, nor, at times, the
service itself).

Removed from the catalogue because they never worked for this collector: WHO headquarters
(stopped in February 2026), the Australian Prime Minister (403) and UN OCHA (406).

## 2026-12-28: the markets

The owner follows the world's markets and wants the most important only: rates, bonds,
policy and its tools, macro figures, the mood, and companies of the largest size.
`activate_news_sources.py --finance` adds, idempotently:

| Source | Every | What it is for |
|---|---|---|
| 华尔街见闻 重要快讯 (`wscn_flash`) | 2 min | the fastest Chinese desk. Its editors grade each flash; only grades 2 and 3 are kept, about 40 of 280 a day. All figures of one release (same minute, same country) become one report, sent once the minute is 90 seconds old |
| CNBC Economy; FT Markets, Companies | 5 min | policy and markets from desks that explain |
| 香港电台 财经; SCMP Business | 5, 10 min | the Hong Kong side |
| 香港交易所; 香港证监会 | 15 min | first-hand rules of the Hong Kong market |

Looked at and left out: Sina's 7×24 list and 10jqka (ungraded, a thousand lines a day,
mostly answers of small companies to investors), 财联社 (needs a signed request), Jin10
(needs a key of its app), the U.S. Bureau of Labor Statistics (refuses automated readers
after the first request; the flashes carry its figures with the expectation beside them),
CSRC (its public list has stood still since 2021), Eastmoney quotes (closed by robots.txt),
Yahoo, Investing.com and MarketBeat (gone, or stock tips).

## 2026-09-15 additions

- U.S. Embassy and Consulates in China official Alerts RSS. It refused the
  collector for a day in September and has answered 99% of all polls since.
- NVIDIA Newsroom official RSS:
  `https://nvidianews.nvidia.com/rss.xml`. It provides first-party AI,
  semiconductor, product, and corporate announcements and is added to the daily
  technology coverage. It cannot replace independent reporting about customer
  restrictions or confidential enterprise policy.

Sina's own feeds have carried nothing new since 2018. Its technology channel is read from
the public rolling list instead, see below.

## Chinese newsrooms without a feed (2026-12-28)

The owner had named Lianhe Zaobao, Global Times, Sina Technology and Google News.

| Source | How it is read | Note |
|---|---|---|
| 联合早报 中国、国际 | the public page of the latest news, 50 headlines | the page shows days, not times; the first sight counts |
| 环球网 国际、国内、社会 | world: the public rolling list, 20 headlines with a first paragraph; the others: the channel page, some ten headlines | world news is mostly Xinhua and CCTV copy, minutes old |
| 新浪科技 | the public rolling list, 30 headlines with a first paragraph | much company news, left to the headline grading |
| 谷歌新闻 | not read | robots.txt closes `/rss` to every reader; its entry left the catalogue |

Only headlines, the first paragraph where the list has one, and the link are kept. Zaobao
closes its site to the crawlers of AI companies by name and leaves these pages open to other
readers; EOS reads one page every five minutes for one person and republishes nothing.

## Activation and change control

The [Tibo reset-announcement subscription](TIBO_RESETS.md) uses a reviewed
third-party Atom relay and a narrow rule of its own. Completion confirmation,
upstream-heartbeat checks and dual-source failover remain deferred.

Use `scripts/operations/activate_news_sources.py --coverage` or `--audit` with the
active configuration revision. Run without `--apply` first; it lists additions and probes every one.
The planner is idempotent and extends existing reviewed rules without replacing
operator-edited thresholds or patterns. With `--apply`, one validated immutable
configuration revision is written. Then wait for Argus to acknowledge that exact
revision and verify every new source baseline and failure counter.

Disabling a source is an operator choice and rollout code must preserve it. A feed
that becomes stale, forbidden, or structurally invalid should be disabled or
marked unavailable rather than silently scraped through an unofficial mirror.
