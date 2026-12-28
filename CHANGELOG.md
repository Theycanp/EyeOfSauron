# Changelog

All notable changes to EyeOfSauron are documented here. The project follows
Semantic Versioning and the Keep a Changelog structure.

## [Unreleased]

## [0.38.2] - 2026-12-28

### Fixed

- A headline about a market move no longer weighs like the event it names as the reason: “oil
  edges up as U.S. strike on Cuba adds risk” is news about oil.
- While no model answers, the headline itself is compared with what was pushed, not only the
  event it was filed under.
- The greatest stories of a day are joined too. A limit of 120 reports kept the strike on Cuba
  in three pieces although the model had called them one event.

## [0.38.1] - 2026-12-28

### Fixed

- Two events of one matter that come up in the same round are told once: the second is put to
  the model again, which then knows the first.
- While no model answers, news close to something already pushed waits for one instead of
  going out in other words.

## [0.38.0] - 2026-12-28

### Changed

- Far fewer follow-ups. A second message about a story needs another stage of it: a decision
  where there was a rumour, a strike back, a ceasefire, a toll many times higher. Confirmation,
  a few more casualties, statements, markets and travel advice wait for the digest. Two a day
  at most, the second only for the gravest news, and none by the rules alone.

### Fixed

- A story that came in as several events is counted as one. The strike on Cuba was told five
  times on 28 December.
- A review made for the digest is told what was already pushed; its opinion used to let the
  same story through as a new one.

## [0.37.1] - 2026-12-28

### Fixed

- A review knows what was reported between the end of its period and the morning it is written,
  so that it does not call open what has been decided. The first one asked whether a bill would
  be signed that the president had refused to sign a few hours before.

## [0.37.0] - 2026-12-28

### Added

- A weekly review on Monday and a monthly one on the first, both at half past eight: what is
  visible only over the whole time. One model looks for leads, the program fetches the reports
  behind each, older ones included, a second model writes from these alone, and every
  paragraph is checked against its evidence. The page shows what each claim rests on, how the
  prices moved, and what comes next. Without a model the plain list of what mattered goes out
  after four hours and the text follows. Each can be switched off in the settings.
- A ledger that outlives the reports: weighty events with a few dated headlines, and how much
  was written about what in each week, beside the closing prices.

## [0.36.1] - 2026-12-28

### Changed

- A matter may stand among the news and among the hot topics of one page or digest: people look
  at it from another side, and often at another time. The two still lead to each other.

## [0.36.0] - 2026-12-28

### Added

- A hot topic and the news about the same matter know of each other: the topic leads to the
  reporting, the event says what people make of it, and lists mark an event that is talked
  about. Words nominate up to five events, the model for equal events decides; without a
  model only near-identical wording counts. Unanswered topics are looked at again every two
  hours, because the reporting follows the talk.
- The page of the hot topics marks what came since the last visit and can show only that.

### Changed

- Hot topics took the place of the digest in the menu and in the bar of the phone, below the
  news they belong to; the digest moved behind them. On the first page they stand under the
  news.
- One matter has one place on a page: topics about one event are one row, and what is among
  the news of the first page or of a digest is not told again as a topic.

### Fixed

- A price no longer counts as live after the closing bell because its source keeps renewing
  the time.

## [0.35.0] - 2026-12-28

### Added

- Prices one can take in at a glance, right below the weather: colour says which way, its
  depth how rare such a move is for that instrument, and a small line how it got there, for
  the day or the last month. Fear has a scale and a word. Red rises; the settings offer the
  other custom. On a phone the indices stand alone until all are unfolded, so that the
  messages stay on the first screen.
- Every price read is kept for eight days and one a day after that, for good
  (`market_history`); v0.34 ignores the table.
- A calendar for the digests with the days that have one, and the issue before and after.
  Weekly, monthly and yearly reports get the same once there are any
  (`GET /api/digest-dates`, `GET /api/digests?kind=`).

### Changed

- Hot topics from home and abroad are read through each other, on their page, on the first
  page and in the digest, instead of everything from home first. The page can be narrowed to
  either side and shows thirty at a time.
- The headline of an event names its main fact, not the last reaction to it.

## [0.34.0] - 2026-12-28

What the owner asked for on 28 December: the markets, only the most important; a busy
server is no alarm; urgent messages ring at night.

### Added

- Criteria of their own for the markets in the first look, the review and the digest:
  central banks, leading figures against expectation, bonds, policy and its tools, whole
  markets, companies of hundreds of billions; never opinions, price targets or the
  personnel of smaller companies. The first look also says what a headline is about.
- Eight sources, among them the flashes a Chinese finance desk grades as important, two
  minutes old, with all figures of one release in one report.
- A finance section in the digest with places of its own, the day's prices and what comes
  next.
- The watched prices grew from ten to 33: Hang Seng Tech, KOSPI, the seven largest American
  companies with TSMC, Tencent and Alibaba, eight government bond yields, the dollar index,
  the yen and VIX. Yields move in basis points, VIX is told at 30, 40 and 50.
- An agenda of what comes next: central banks, figures, Treasury auctions, holidays of the
  exchanges and the reports of the giants, on the first page and in the evening digest.
- A silent message at eight in the morning about the night's session, grave market news that
  was not pushed, and the day's appointments. It can be switched off with the push policy.

### Changed

- Silent nights are a switch, and it is off: what arrives at night rings as by day. Messages
  about tomorrow's weather and later still wait for the morning.
- A high load is no longer reported. Reported is what the kernel counts as lost time: ten
  minutes in which programs wait for memory, the disk or, in the case of EOS, a processor;
  and, silently, a background service that has kept a processor busy for six hours.
  `load1` and `load_sustain_seconds` are ignored.
- Unusual moves are gathered, so that a crash is a few messages instead of one for every
  instrument. The message names prices, the rest of the picture and the news of the same
  hours; news about a move already told is not pushed again.

## [0.33.1] - 2026-12-28

The weather module, written the day before, was read by somebody else. Forecasts are as
accurate as before; when and how they are told changes.

### Fixed

- Rain in the hours after midnight read as if it came a day earlier (18 of 176 messages in
  two years): it now carries its date, and the morning no longer asks for an umbrella.
- A gale or a cold front that came a day earlier than told was silent.
- The morning message did not mention official warnings in force.
- After a restart around half past eight the evening message could rest on one provider.
- Rain that became a downpour was not told, or without the time of the change.
- One snowfall across six in the morning was told twice; 35 °C after 34 °C was a change;
  light snow the radar misses passed without a word.
- Title and text could name different grades; “有小雪” stood for an even chance.
- One failed write lost the other replies of the round, an official warning among them; a
  new place waited half an hour for its first forecast; places found by search were called
  “中国”.
- The proxy keeps its counting zones apart by name, so that a reload takes the new limits.

## [0.33.0] - 2026-12-28

The whole project was audited file by file, with every module checked against 90 days of
recorded results as well as its code; what the owner had asked for since September was
collected in `docs/REQUIREMENTS.md` and compared with what the system really did.

### Added

- Every new headline is graded by a cheap model before anything can discard it. On five
  labelled days the most important reports that a review could see rose from 56 % to 100 %,
  important ones from 44 % to 84 %, for about 0.007 USD per thousand headlines.
- Events are followed: the review compares with what the reader was told, writes down what
  is new, how much changed and whether it is proven. This is the event's timeline, the
  reason for a follow-up message, and what a later digest prints.
- Events that continue an earlier one know it, across ten days.
- News is silent during the quiet hours unless it is worth waking the owner; the morning
  names what came in once. One quiet-hours setting for everything.
- After an outage of the push server or of EOS itself the owner is told how long it lasted
  and what was missed.
- Public dangers at the top of hot lists are weighed for a push.
- Lianhe Zaobao, Global Times online and Sina Technology, read from their public lists.
- A fast model reads the whole list of events twice an hour and names what may be one and
  the same; a second one confirms each pair. Hot topics are tidied the same way.
- Unusual moves of ten indices, currencies and commodities, without any key.
- Reminders in one line of Chinese, with weekly, monthly, yearly, working-day and lunar
  rules; “received” and “later” buttons in the notification.
- Checks for an old backup, an expiring certificate, any failed unit and a disk that fills.
- The console opens on what matters today, can be installed, has a page for every event,
  every message ever sent, and a record of what each source contributed.
- `docs/REQUIREMENTS.md`; replays record and reuse real model answers.

### Changed

- The digest is written for the phone: the news in the title, four to seven points, whole
  lines only. Its day starts where the last digest ended, late arrivals are in the next one,
  yesterday's entry needs something new, and a failing review cannot stop it.
- Notification texts are short plain Chinese without rule names, scores or source ids.
- Messages are retried as long as they are of use, not twelve times.
- A story told once is not told again under another event or after a day; a turn of events
  or a toll many times higher is.
- Corrected or rewritten items count as revisions; items that merely stay listed never
  return as new; official notices carry their first paragraph.
- Page texts are kept for three weeks unless cited; the database shrinks by about half.
- One runner for all loops, one bounded way to fetch, one table of console routes.
- The watchdog also restarts a console that no longer answers.
- A network outage no longer makes the watchdog restart a healthy engine; a release must
  stay healthy for a minute.
- Weather days run from 06:00 to 06:00 again, with the chart lines, rain labels, humidity
  and moon phase the owner had asked for; 0.32.0 had dropped them by mistake.

### Fixed

- Digests repeated a headline from an earlier day over newer reports.
- Forward-looking words anywhere made a fact a forecast; “WHO” was read as a question;
  tolls between 1,900 and 2,100 counted as none; an attack at a concert was entertainment.
- One central-bank decision became several events, one earthquake two.
- Notices of a ministry were grouped by their formulas instead of their subject, and the
  load of the server appeared among the news.
- A turn within half an hour of a push was swallowed; an old toll repeated a day later was
  taken for a new one; a merge forgot what a digest had printed and the reader had said.
- Deleting a source removed rules other sources used. A slow place lookup froze the
  console; a busy database gave no answer; the login lock never grew. A source definition
  could send any credential to any host.
- Backups could restart for ever while the engine wrote; a failed backup went unnoticed.
- A failure that returned within half an hour of “recovered” was never reported.

### Removed

- The regular-expression fact extractor (18 facts from 63,614 reports, two of them wrong),
  manual fact correction, quality labels, read/ignore marks, digest include/exclude, source
  weights by hand, per-item model analysis, the prompt editor, the JMA feed, MQTT, and the
  one-time rollout scripts. None had been used in 90 days. Their tables stay for a rollback.

## [0.32.1] - 2026-12-28

### Fixed

- Hours that are already over show the measured temperature instead of a forecast, so the
  chart no longer starts with a false jump.

## [0.32.0] - 2026-12-28

The weather module was rewritten and checked against two years of past forecasts and
airport reports; see `docs/evidence/2026-12-28-weather.md`.

### Added

- Ten weather models in one request, each corrected by its own recent error at this
  place and weighted by recent skill, plus QWeather's hourly forecast.
- Station readings every ten minutes, kept hourly, with the last ten days fetched for a
  new place.
- An evening message when tomorrow has rain, snow, a temperature drop, wind, heat or
  haze, and early messages one to three days before serious weather.
- Rain and snow messages say when, how strong and how long; snow and sleet are told
  apart from rain; heavy rain that develops during a shower is announced again.
- Blue official warnings, downgrades, quiet hours and an adjustable temperature drop.
- The page shows the present reading, the coming week, 48 hours, how accurate the
  day-ahead forecasts were, and whether recent messages came true.
- `scripts/evaluation/replay_weather.py`, `scripts/operations/downgrade_weather_schema.py`.

### Changed

- Temperature drops compare whole days instead of one hour with the next day's.
- The same official warning from city and district is told once; its end is short and
  silent. Weak radar echoes without support from any model are ignored.
- The morning message leaves at the set minute and puts the essentials in its title.
- Air quality is the Chinese index from stations instead of a 40 km model estimate.
- Failed requests are retried after 30 seconds. Only three hours without a forecast or
  without official warnings cause a message about the outage.
- Sun times are computed locally; the astronomy requests are gone.
- Schema 33.

### Fixed

- Snow was announced as rain.
- Wind alerts compared model gusts with station thresholds and almost never fired.

## [0.31.1] - 2026-12-28

### Changed

- Items chosen for the daily digest that no model has read yet are read once more
  before printing: they get a Chinese headline, and what does not belong drops out.
- Technology items the model finds unimportant earn neither the bonus nor a reserved
  place in the digest.
- Attacks on ships and airliners have a rule of their own, in Chinese too. "Near" and
  "close to" mark an expectation only before a deal or another outcome, not a place.

## [0.31.0] - 2026-12-28

### Added

- “AI 模型” page: choose a first model and fallbacks for every AI task from the list
  the gateway offers, follow the newest version of a family, try a model on a fixed
  invented exam with its measured cost, and see health, pauses and use.
- One router for all news-related model calls: ordered fallbacks, per-model and
  account-wide pauses with automatic recovery, call accounting and strict parsing.
  Events the rules held back during an outage are reviewed once it ends.
- Same-event judgement: word similarity nominates pairs, a model decides, and the
  result is an ordinary, audited merge that a person can split and AI will not redo.
- “社会热点”: topics of public concern from ten public hot-list publishers at home and
  abroad, sorted by what they stand for rather than by severity, on their own page
  and in a separate digest section. They never cause pushes.
- A technology section in the daily digest with reserved places.
- 52 newsrooms and authorities after the first systematic coverage review, 12 hot lists, and first-party lists
  whose dates stand beside the links. See `docs/SOURCES.md`.

### Changed

- Reports printed by several papers under one agency headline count as half a
  confirmation each, for importance and for the push line.
- The region of a report follows the countries in its headline.
- Without a wanted model review the push line is six points higher.
- News sources are reported as failing after an hour; a widespread outage produces one
  message. The all-of-government UK feed is replaced by two ministries.
- AI switches moved from the attention policy to the AI settings.

### Fixed

- Items that state only a day looked many hours old and could never interrupt.
- Items a new source already carried at its first poll could be pushed as news.
- Later analysis erased the breaking-rule hint and other collection facts.
- Claiming one kind of background job marked running jobs of other kinds as failed.
- Freshness-checked feeds were downloaded in full at every poll.
- Labour strikes, lightning and cricket no longer read as military strikes, ousted
  leaders and trials no longer as new coups, and traditional Chinese is understood.
- One title a model refuses no longer costs the whole batch its answers, and a refusal
  never rests a model that works.
- While same-event judgement is available, weak word matches no longer join reports on
  their own; two stories sharing one round number or place name stay apart.
- Columns and commentary of Chinese state media are no longer read as summit news.
- One outage met by several AI tasks at once is counted once, so pauses stay short.
- Merged events are named after their clearest report instead of the latest reaction.
- The settings page showed default values for a moment before the saved ones.
- The source diagnostics tests were never executed.

## [0.30.1] - 2026-12-27

### Fixed

- Treat a headline that counts at least five deaths as an accomplished fact in any
  section. A fatal crush before a concert had been filed as entertainment, and
  rising death tolls as expectations.
- Recognise states and institutions as speakers in title-case headlines, stop
  "firing squad" and "novel ways" from meaning sports or books, and add country names
  that were missing from the shared vocabulary.
- Stop counting host-health records as news still waiting for assessment.

## [0.30.0] - 2026-12-27

### Added

- Assess every news report from its own words (what happened, to whom, how large,
  whether it already happened) and store a 0-100 salience with readable reasons.
- Decide pushes per event through an attention engine with independent-publisher
  confirmation, story cooldown, freshness and a daily limit. Three broad headline
  rules and the content-free Fed release rule become hints; explicit subscriptions
  still notify directly.
- Learn a vocabulary prior daily from local cross-publisher coverage, without any
  external service.
- Optional model review of candidate events with Chinese headlines and reasons,
  strict validation, a daily call cap, token accounting and rule fallback.
  Disabled by default.
- Add the “重要性与推送” page: pushes, near misses, reasons, settings, model use and
  reader feedback; show the same evidence on daily events.
- Add replay and evaluation tools with labelled development and held-out days.
- Version the optional Tibo/Codex reset-announcement rollout script, offline
  parser/configuration regression tests and source/operations handoff. Explicit
  config paths and revision checks support reproducible preview/apply without
  overwriting operator choices. The runtime subscription is unchanged; completed
  resets, upstream-heartbeat alarms and automatic fallback are documented gaps.

### Changed

- Group reports by shared unusual words, names and figures weighted by the recent
  corpus. One event spans at most 72 hours; candidate recall no longer depends on
  how many unrelated events are recent.
- Select digests by event value with one entry per storyline instead of rotating
  through sources. Routine notices are archived and no longer enter the event pool.
- Rank the daily-event page, digests and pushes with one shared event score.
- Schema 30 (additive). Old reports are re-assessed in the background and the last
  48 hours of machine-made events are regrouped once after upgrading.

### Fixed

- Stop unrelated reports from merging because they share an institution or the word
  "decision"; one production event had collected 192 unrelated reports.
- Stop words such as "record-breaking" or "urgent" in a summary from causing
  top-priority pushes.
- Limit publication times to collection time: a page dated weeks ahead stayed on top
  of the newest list and could stall grouping.
- Remove event shells whose evidence already left the retention window.
- Avoid re-reading the whole archive on every idle projection poll.

## [0.29.7] - 2026-10-15

### Fixed

- Permit literal loopback HTTP for local ntfy delivery without public DNS/TLS
  dependencies; bypass environment proxies and continue rejecting redirects,
  remote plaintext endpoints and embedded credentials.
- Reserve independent collection and thread capacity for host checks so blocked
  external requests cannot starve local health sampling.
- Treat an inactive service with a listening activation socket as available;
  continue reporting failed services even when their socket is open.
- Emit compact warnings from the quiet watchdog instead of repeatedly dumping
  all source diagnostics. Full diagnostics remain available on failure.

## [0.29.6] - 2026-10-04

### Changed

- Use `gpt-6.1-sol` as the default daily-digest API model; retain the existing
  `gpt-6-astra` fallback and managed configuration interface.
- Always show the hourly temperature trend, including dry weather. Give rain/snow
  a separate labelled scale on the same timeline, with hour selection and a
  responsive overview, daily-life and astronomy layout.
- Shorten new daily weather messages; retain detailed optional measurements on
  the weather page and full labelled test snapshots. Saved old messages are unchanged.
- Require UI state/screenshot evidence in PRs and retain CI screenshot artifacts
  for review. No forecast polling, alert thresholds or database migration changes.

### Fixed

- Render dry precipitation as “无降水”; distinguish partial/unknown coverage
  and leave missing chart hours blank rather than inventing zero values.
- Group acknowledgement reminder repeat controls into a bordered, responsive
  repeat-policy section so the fields stay aligned on desktop and stack cleanly
  on mobile.
- Freeze both scheduler and quota-list clocks in the astronomy budget rollover
  regression so it remains valid after the historical test date.

## [0.29.5] - 2026-10-01

### Fixed

- Label QWeather channel timestamps as the last query time so they are not
  mistaken for a precipitation timestamp.
- Refresh QWeather astronomy immediately after the subscribed location's local
  date rolls over, and wake independent channels when their UTC budget resets.
  Preserve the request budget and retry backoff; no schema change is required.

## [0.29.4] - 2026-09-30

### Fixed

- Resolve map/browser coordinates to a readable nearby administrative name
  through QWeather GeoAPI. Keep the chosen WGS84 pin unchanged, display its
  coordinates below the heading, and retain editable names and timezone fallback.
- Ignore superseded coordinate lookups and preserve names/timezones manually
  edited while a lookup is pending. Add a manual name-resolution action.

### Notes

- The admin service now loads the optional existing QWeather environment file.
  City/district naming does not provide school/shop POI lookup. No schema or
  forecast-policy change is required; place requests are operator initiated,
  cached and limited to 60 uncached selections per process per hour.

## [0.29.3] - 2026-09-30

### Fixed

- Send an origin-only Referer to the official OpenStreetMap tile endpoint,
  as its usage policy requires, while keeping page paths private. Detect failed
  tile loads and show the existing manual-location fallback.
- Bundle the Leaflet location marker explicitly so it renders in production.

## [0.29.2] - 2026-09-30

### Changed

- Display and summarize each local weather day from 06:00 to the following
  06:00, using the previous day's window before 06:00. Existing saved
  notifications are unchanged; no schema or provider-query change is required.

### Notes

- Mobile notification links remain controlled by ntfy and the browser. A web
  page cannot reliably replace an already open tab launched by another app.

## [0.29.1] - 2026-09-29

### Fixed

- Require five minutes of successive over-threshold host load samples before
  notifying, suppressing brief build/browser-test spikes and their recovery noise.
- Persist pending load evidence across engine restarts; reset it after unknown
  samples, failed collection, stale sampling, clock rollback or policy changes.
- Treat invalid load readings as unknown, never as proof of incident recovery.
  Keep disk, memory, service and listening-port checks immediate.

## [0.29.0] - 2026-09-29

### Added

- Manage notification destinations, category routes, muting, subscription links,
  delivery state and explicit topic tests in a desktop/mobile administration view.
- Route news/digests, weather, reminders and system failures/recoveries centrally;
  freeze the destination and configuration revision when enqueuing, not retrying.
- Restrict administrator routing to root-provisioned, exact publisher topics;
  the application never receives ntfy administrator or ACL-management credentials.
- Add schema 29 notification category/revision fields and a guarded four-topic
  activation tool; document subscription migration and schema/ACL rollback.

### Fixed

- Preserve analysis, digest and notification policy when reading and rolling back
  historical managed revisions, including file-backed configuration snapshots.
- Accept managed overrides containing policy sections without source/rule arrays.
- Return destination, notification category and routing revision in saved details.

## [0.28.0] - 2026-09-29

### Added

- Open weather notifications in an authenticated, saved-message detail view,
  with a separate weather-home link; later forecasts do not replace sent content.

### Fixed

- Match weather temperature references to the displayed hourly window; leave
  missing hours blank and do not connect temperature lines across gaps.
- Keep the mobile hourly chart readable with a horizontally scrollable timeline.
- Keep displayed weather timestamps tied to the saved subscription timezone,
  not unsaved location edits; use the forecast-window date after midnight.

### Changed

- Show and summarize weather from local midnight through next-day 06:00, with
  separate early-morning precipitation and explicit partial coverage. Past model
  hours are not observations and do not count as future rain.
- Default new acknowledgement-reminder drafts to five-minute repeats, preserving
  existing reminder intervals and the opt-in acknowledgement setting.

## [0.27.0] - 2026-09-27

### Added

- Add bounded, permission-checked content parser repair and active-version fact
  job diagnostics/retry/backfill; new extractor versions avoid implicit full
  historical replay.
- Add durable per-channel weather HTTP accounting, daily budgets, polling and
  enable controls with an administration panel and credential-free statuses.
- Add conditional QWeather hourly fallback with source/freshness/unit metadata,
  independently scheduled air quality and persisted fallback cooldown.
- Migrate to schema 28; rollback to schema 27 requires the pre-release backup.

### Changed

- Keep public-document 404/410 failures terminal per URL without pausing good
  sibling documents; access/rate failures retain their bounded host backoff.
- Add transparent event-quality label metrics for bounded human review samples;
  merge precision/recall-like values include explicit denominators and do not
  claim full-corpus accuracy.
- Freeze selected Claim/Evidence snapshots with digest reports, preserve them
  through later corrections and retention, and pass only frozen bounded facts
  to AI synthesis retries.
- Add a previewed, primary-evidence-only manual fact correction transaction with
  retained prior evidence, audited supersedes links and idempotent outbox delivery.

## [0.26.2] - 2026-09-26

### Fixed

- Allow same-origin browser geolocation in the EOS Nginx template while keeping
  camera and microphone blocked; deployment must apply the reviewed host template.
- Preserve the watchdog runtime directory between oneshot polls so consecutive
  failure counting survives systemd service stops.

## [0.26.1] - 2026-09-26

### Fixed

- Keep successful watchdog checks quiet while preserving warnings and failures;
  hold the shared release lock to avoid self-healing during planned activation.
- Support authenticated HEAD requests with GET-equivalent headers and no body;
  provide the existing eye brand as a browser favicon.
- Refresh roadmap facts and document safe cleanup of development worktrees,
  branches and reproducible artifacts separately from production recovery data.

## [0.26.0] - 2026-09-26

### Added

- Add opt-in, per-occurrence reminder acknowledgement and durable repeat
  notifications with configurable interval and finite or unlimited repeats.
- Add a map picker, browser-location recovery guidance, UV maximum and an
  hourly precipitation/temperature timeline to the weather management page.

### Changed

- Refresh weather promptly after subscription changes, show the subscribed
  location in weather titles, and persist a bounded hourly forecast snapshot.
- Migrate reminder occurrence state to schema 27, preserving existing reminder
  settings and delivery history.

## [0.25.0] - 2026-09-26

### Changed

- Preserve same-day daily weather delivery after a missed schedule window.
- Track QWeather astronomy health and recovery as a first-class channel;
  migrate the provider-state constraint to schema 26.

## [0.24.3] - 2026-09-26

### Changed

- Use a separately sampled, approximate solar-noon elevation in the daily weather
  notification. The admin page keeps the poll-time angle distinct and displays
  both timestamps. Noon is approximated by the sunrise/sunset midpoint, not
  claimed as a mathematically exact daily maximum.
- Add schema 25 typed noon angle and sample time. Old astronomy rows remain
  readable with noon data unavailable until the next successful poll.

## [0.24.2] - 2026-09-26

### Fixed

- Supply the required altitude parameter and correctly formatted timezone
  offset to QWeather's solar-angle endpoint. `alt=0` is an explicit sea-level
  reference, not a measured elevation for the subscribed location.

## [0.24.1] - 2026-09-26

### Added

- Expand daily weather and the responsive admin view with humidity, wind,
  sunrise/sunset, lunar and Gregorian dates, supported festivals, air-quality
  estimates, moonrise/moonset, moon phase and optional solar elevation.
- Add schema 24 typed air-quality and astronomy records. Optional-provider
  failures do not overwrite the validated forecast or official warnings.
- Add an operator-requested, clearly labelled weather snapshot test through
  the normal notification outbox.

### Changed

- Label old forecasts as historical and hide stale optional data; distinguish
  European from US AQI and model estimates from station measurements.
- Document that migration effort never justifies weakening data ownership or
  domain contracts. Schema rollback requires a matching backup.

## [0.24.0] - 2026-09-26

### Added

- Add local weather subscription for one place, an authenticated
  responsive management page, hourly validated Open-Meteo forecasts, one daily
  forecast, and durable rain-change / significant-weather alerts. Model forecasts
  are explicitly distinguished from official warnings.
- Add QWeather Ed25519 JWT integration for minute precipitation and relayed
  official alerts, independent outage tracking, durable episode dedupe and
  warning upgrade/cancellation handling. Hourly cross-check/fallback is deferred.
- Add schema 23 weather state and settings audit with repository/provider ports.

## [0.23.0] - 2026-09-26

### Added

- Persist conservative, source-backed event occurrence identities and bounded
  automatic fact jobs, preserving report-level evidence and audited manual
  merge/split behavior. Expose an event evidence graph in the admin reader.

### Fixed

- Keep distinct verified occurrences separate across batches and publication
  dates, and stop source configuration reloads from waiting indefinitely for
  blocked network calls.

## [0.22.6] - 2026-09-26

### Changed

- Reduce Japan Meteorological Agency sampling from every six hours to every
  twelve hours and retain only signals with plausible international impact:
  major-tsunami warnings, maximum intensity 6-upper/7 earthquakes, magnitude-8+
  earthquakes, and Nankai Trough megaquake warnings. Routine Japanese emergency
  weather, volcano, early-earthquake, and ordinary tsunami bulletins are no
  longer stored. All retained JMA evidence remains importance 1 and ineligible
  for direct notification; five-minute USGS and global-news disaster alerts are
  unchanged.

### Fixed

- Namespace finance-ministry entities by jurisdiction, preventing similar
  announcements from different countries or ambiguous multi-ministry stories
  from being merged as one event.
- Expose bounded event Claim/Evidence/Timeline and linked notification history
  through a single read snapshot, with explicit missing/truncated states in the
  responsive administration reader. Automatic fact projection remains pending.

## [0.22.5] - 2026-09-25

### Changed

- Sample JMA's nationwide bulletin feed every six hours, retaining its
  importance-1, exceptional-evidence-only, no-direct-notification policy.
  Apply the same defaults to backend and administration catalog drafts;
  five-minute USGS significant-earthquake coverage is unchanged.

### Fixed

- Persist digest projection and build failures separately from the five-attempt
  AI budget, expose their stage and sanitized error in digest run history, and
  clear the failure record after successful preparation.
- Add bounded offline source parser replays and an isolated database restore
  drill, with explicit evidence that database restore time is not full service
  recovery time.
- Exercise release activation, readiness failure, explicit rollback, and
  automatic recovery in an isolated CI drill without touching production.

## [0.22.4] - 2026-09-25

### Fixed

- Keep ntfy push previews below its 4 KiB attachment boundary. The 24 September
  daily digest body at exactly 4,096 UTF-8 bytes was rejected with HTTP 400;
  the full digest remains available through its detail URL.
- Freeze selected EventReport evidence when each digest version is saved, so
  later report changes and observation retention cannot rewrite published
  evidence. Existing older versions retain their legacy read behavior.
- Read all event-pool pages within the digest candidate budget before source
  filtering; eligible events on later pages are no longer hidden by page one.
- Stop low-score event volume alone from filling the daily 50-item ceiling.
  Production read-only replays for 18–25 September selected 21–38 items instead
  of 50 every day; previously published digests were not modified.
- Correct late-primary report relations in one event-projection transaction,
  preserving true context reports and marking a same-source official report as
  primary.
- Scope Claim evidence and Timeline links to their event, reject invalid
  supersedes chains, and make digest run publication lookup deterministic.

## [0.22.3] - 2026-09-23

### Changed

- Reduce the JMA nationwide bulletin feed to hourly collection at importance 1.
  Retain only reviewed exceptional-hazard categories as supporting evidence and
  mark every retained JMA observation ineligible for direct notifications.
  USGS significant earthquakes and global news remain the authorities for
  internationally significant disaster alerts.

### Fixed

- Keep the daemon watchdog responsive by yielding between expensive event-pool
  projections instead of processing a burst of 50 on the asyncio thread.
- Bound ntfy title and message fields by UTF-8 bytes, preserving the authenticated
  detail link for long Chinese daily summaries.
- Recover XML feeds containing isolated invalid UTF-8 bytes without accepting
  structurally malformed XML, restoring the affected ASEAN feed.
- Stop the war-declaration rule from matching unrelated words such as
  `declaration software`.
- Surface dead-letter notifications in the operations health report.

## [0.22.2] - 2026-09-21

### Changed

- Treat the Japan Meteorological Agency high-frequency feed as digest-only local
  evidence: poll it every 15 minutes at importance 2 and exclude it from all
  immediate notification rules. USGS significant earthquakes and reviewed
  global breaking-news sources retain their existing alert cadence and weight.

## [0.22.1] - 2026-09-21

### Fixed

- Coalesce repeated Japan Meteorological Agency warning bulletins into a
  persistent weather incident. Re-publications no longer send another alert;
  a changed hazard, severity, or normalized area receives a new notification,
  while every raw observation remains available to the event page and digest.

## [0.22.0] - 2026-09-21

### Added

- Add conservative multilingual event clustering for reviewed Chinese, English,
  and Japanese institution and action aliases, with unit-normalized amounts,
  contradiction retention, and persistent event-pool replay coverage.
- Add matching explanations for canonical signals and decisive action boundaries;
  primary, secondary, and social reports remain parallel evidence.

### Fixed

- Keep opposite rate decisions and unrelated capital actions in separate events
  even when they share an institution or ministry.

## [0.21.0] - 2026-09-21

### Added

- Add bounded digest generation attempt history, provider trace metadata, durable
  retry controls, sanitized errors, and an authenticated idempotent “retry now”
  operation.
- Add source health diagnostics that separate collector availability, retained
  ingestion, full-text coverage, content failures, and long-term quality audits.
- Add event lifecycle management, matching evidence, account preferences, global
  digest include/exclude choices, audited merge/split review, and responsive daily
  event workbench controls.
- Add content enrichment outcomes, rights-aware fallback display, and persistent
  host backoff for repeated blocked or transient document fetches.

### Changed

- Digest selection now consumes event editorial choices: global exclusions remove
  candidates and inclusions receive priority while the existing time window,
  adaptive count, source policy, and hard limit remain authoritative.

## [0.20.1] - 2026-09-21

### Fixed

- Recombine duplicate stable event identities at the digest event-pool boundary
  before adaptive selection and database publication, preserving reports and
  retaining same-source updates alongside their representative link.
- Place all four AI retries inside the five-hour window, anchored at hourly
  offsets so polling jitter does not lose the final retry. Expiry no longer
  invents an inference attempt and retry reconstruction preserves the deadline.
- Route invalid summarizer output through algorithmic fallback and durable
  retries; validate local evidence before reserving inference budget.
- Recover notifications and AI retry acknowledgement after a publication crash,
  retain the initial failure reason, prevent retry-window resets, and emit the
  consecutive-failure notification only at the third failed day.
- Keep one representative link per source in the digest reader while retaining
  all evidence updates, and count covered/quiet sources as healthy.

### Documentation

- Add an implementation roadmap with verified baseline, staged acceptance
  criteria, current progress and explicit remaining work; correct the historical
  duplicate-key incident timeline.

## [0.20.0] - 2026-09-17

### Fixed

- Share narrowly scoped central-bank decision identities between event matching
  and immediate notifications, normalizing institution aliases and constraining
  matches by local decision day, six-hour window and compatible rate direction.
- Suppress same/lower-priority duplicate decision notifications across rules
  using durable outbox history, while retaining announcement-to-direction
  updates and priority upgrades. Dead/cancelled delivery does not block updates;
  host/source recovery and explicit collector identities retain their old policy.
- Preserve market-reaction reports as context without losing original evidence.
- Restore daily-event filters from shareable URLs and browser navigation; retain
  existing readable results when a refresh fails.

### Added

- Add read-only real-alert replay and explicit, evidence-checked decision-group
  repair tools through a dedicated repository port. Repair retains observations,
  notifications, historical digest snapshots and old event containers, and
  records original assignments and source tiers in the event timeline.
- Add a compare-and-swap rollout to fill missing legacy Federal Reserve source
  metadata, preserving explicit settings and disabled-source choices.

## [0.19.0] - 2026-09-17

### Added

- Add a continuously maintained daily-event pool for all observations that pass
  deterministic triage, with bounded incremental projection and stable event
  identities independent from the daily digest schedule.
- Add an authenticated, cursor-paginated daily-events API and responsive React
  reader. It defaults to the latest 28 hours, supports a custom window, and can
  sort by recency or importance while retaining the underlying source reports.

### Changed

- Build daily digest candidates from the same persisted event pool used by the
  reader, while preserving immediate notifications, adaptive item counts,
  source-quality weighting, regional policy, and source-diversity ranking.
- Document the event-pool contract, operating boundaries, performance limits,
  troubleshooting steps, and the remaining event-lifecycle work.
- Yield between small event-backfill batches during async digest preparation so
  notification, collection, and heartbeat workers can continue during rollout.

### Fixed

- Recombine digest candidates that resolve to the same historical event identity,
  preserving all reports instead of rejecting the algorithmic fallback with
  duplicate cluster keys.
- Atomically persist event/report projections, including competing assignments,
  and retain delayed immediate notifications in their notification-day window.
- Keep historical digest evidence scoped to its frozen observation selection and
  count multiple feeds from one publisher as one independent confirmation.
- Read event pages in a consistent transaction, rank historical windows by their
  own evidence, and freeze time/report/alert boundaries across pagination.

## [0.18.1] - 2026-09-16

### Fixed

- Keep the Australian Prime Minister RSS catalog-only after its production
  rollout probe returned HTTP 403, so it cannot roll back healthy additions.

## [0.18.0] - 2026-09-16

### Added

- Add stable event, report, claim, evidence, and timeline repository contracts
  with schema 17 persistence and event-aware digest/admin presentation.
- Add reviewed regional primary and secondary sources across Europe,
  Australia/Oceania, Southeast Asia, the Middle East, Africa, South America,
  North America, and technology coverage; inaccessible candidates remain
  catalog-only instead of breaking atomic rollout.
- Add a maintainer workflow and PR checklist that require documentation,
  migration, test, rollback, and production-acceptance updates with each change.

### Changed

- Add the versioned `digest@4` regional-neutrality policy: Chinese is only the
  output language, selection remains evidence-led, similarly important topics
  retain reasonable cross-region coverage, and no mechanical quotas are used.
- Make event-centric clustering the default digest path, persist stable events
  and parallel source reports (schema 17), and keep legacy digest reads intact.
- Migrate the previous built-in region-weight profile to macro regions and
  explicitly activate `digest@4` during the reviewed production rollout while
  preserving operator-customized weights.

## [0.17.0] - 2026-09-15

### Added

- Publish an algorithmic digest immediately when AI synthesis fails, persist four
  retries over five hours, republish a successful AI version, and alert after
  three consecutive fully failed days.
- Choose the daily digest size deterministically from weighted information
  density, with the configured limit retained as a hard ceiling.
- Add verified U.S. Embassy in China Alerts RSS and NVIDIA Newsroom RSS sources,
  including a dedicated embassy security-alert rule.
- Add a maintainer-oriented documentation map covering architecture, configuration,
  digest policy, persistence, sources, operations, and fresh reproduction.

### Changed

- Digest AI attempt accounting is persistent and independent from per-observation
  analysis budget (schema 15).
- Use a browser-compatible, honest product User-Agent for public RSS endpoints
  that reject library-only agents.

## [0.16.3] - 2026-09-15

### Changed

- Let the digest model choose any number of topics that genuinely require
  deeper synthesis instead of imposing a twelve-topic selection limit.
- Let the model choose a concise, fact-complete summary length based on the
  material rather than recommending a fixed word range.
- Keep bounded request and response budgets as reliability safeguards, and
  preserve strict citation validation for every selected topic.

## [0.16.2] - 2026-09-15

### Fixed

- Give the model an explicit versioned contract for the index and synthesis
  stages so large digests perform semantic topic selection instead of always
  falling back to the deterministic top twelve.
- Deduplicate model-selected topic identifiers before synthesis.

## [0.16.1] - 2026-09-15

### Fixed

- Preserve the original daily topic numbers through staged AI selection so
  citations in the synthesized summary point to the correct visible items.

## [0.16.0] - 2026-09-15

### Added

- Configurable ordered model failover for local and remote analysis.
- Staged daily digest synthesis: full-topic indexing followed by focused evidence synthesis.

### Changed

- Daily digest model processing now retries the next configured model after transport or validation failures while preserving one logical budget reservation.
- The React settings page exposes local and remote fallback model lists.

## [0.15.3] - 2026-09-14

### Changed

- Raise the default daily digest limit from 30 to 50 clustered topics.

### Fixed

- Keep one representative article link per actual source in each digest topic,
  instead of presenting repeated updates from a high-frequency feed as dozens
  of separate sources. The reader now labels repeated observations as merged
  updates and also limits legacy digest links to the recorded source count.

## [0.15.2] - 2026-09-12

### Fixed

- Prevent host health probe subprocesses from inheriting Argus's
  `NOTIFY_SOCKET`, which caused misleading systemd "notification from non-main
  PID" warnings during routine checks.

## [0.15.1] - 2026-09-12

### Fixed

- Distinguish the model output limit `max_tokens` from credential-bearing
  fields while applying the same exact secret-field policy to writes and API
  response redaction.

## [0.15.0] - 2026-09-12

### Added

- Add bounded, citation-checked API synthesis for daily digests with an
  algorithmic fallback, shared call budget, versioned prompt, and UI controls.
- Add production-ready host health configuration and a regular React editor for
  disk, inode, memory, load and systemd unit checks.
- Add verified State Council and Japanese Ministry of Finance official indexes,
  plus current Economist, FT and Federal Reserve feeds to the rollout plan.

### Fixed

- Decode gzip RSS responses within compressed and decompressed size limits;
  this fixes the UN Chinese feed's intermittent failure/recovery loop.
- Preserve rule-selected immediate events through later semantic analysis and
  guarantee they remain eligible for the daily digest.
- Prevent the JMA category label from generating severe-weather false alerts;
  evaluate the actual bulletin text instead.
- Filter daily candidates to enabled sources before the database limit, retain
  fractional quality scores, and apply a soft source-diversity penalty.
- Keep failed analysis and digest form edits dirty, align browser limits with
  backend validation, and reject ambiguous model endpoint URLs.
- Make wildcard listener family checks accurate and prevent unknown disk probes
  from being reported as recovery.
- Resolve stale source-outage incidents when a source is explicitly disabled or
  removed, without sending a misleading recovery notification.
- Keep known binary official attachments as linked metadata instead of creating
  unsupported full-text extraction jobs.
- Align catalog confirmation text with the reviewed default-on behavior for
  public sources; credential-bound providers still default off.

## [0.14.0] - 2026-09-12

### Fixed

- Complete the requested CN/JP/US/international news rollout: a catalog template
  alone does not activate production collection. Add a probe-before-apply command
  with revision checks, idempotency and explicit daemon/baseline acceptance.
- Replace the empty NDRC RSS endpoint with its official announcement index; mark
  the stale WHO feed unavailable instead of treating HTTP 200 as fresh coverage.
- Preserve region, source tier, importance and topic when creating sources from
  the React catalog.

### Added

- Official announcement indexes for China's finance ministry, NDRC, statistics
  bureau, foreign ministry and science ministry, plus Japan's prime minister.
- RSS 1.0/RDF parsing for Japan's health ministry and JAXA, sharing existing
  transport, dates, identity and content-policy behavior.
- Reviewed activation of 16 additional feeds, conservative multilingual urgent
  rules, and a visual official-index editor. Japanese sources start at importance 4.

## [0.13.0] - 2026-09-10

### Added

- Add policy-aware content documents with Feed excerpts, authorized Feed full text,
  and bounded public official HTML/PDF extraction.
- Add a durable content-fetch queue with leases, retry/dead states, SSRF defenses,
  MIME/size/time limits, and isolated source-health reporting.
- Show the best available saved content and its provenance in notification details;
  commercial publishers remain metadata/excerpt-only by default.

### Changed

- Upgrade SQLite schema to 14 and include content tables in verified backups.
- Add explicit content-policy controls to the RSS source editor with copyright guidance.

## [0.12.0] - 2026-09-10

### Added

- Add administrator-created events with strict validation, dedicated RBAC,
  creator attribution, and atomic observation/incident/outbox persistence.
- Add a responsive event dialog that opens the saved detail immediately and
  exercises the same ntfy and daily-digest path as collected intelligence.
- Add backend transaction, validation, CSRF, role, and digest tests plus desktop
  and mobile browser coverage for the complete manual-event workflow.

### Fixed

- Make the local and GitHub frontend quality gate stop on its first failed
  lint, type, unit, browser, or build command instead of allowing a later
  successful command to mask the failure.

## [0.11.0] - 2026-09-10

### Added

- Add authenticated, responsive notification detail pages that preserve the
  exact observation, incident context, triage fields, and triggering evidence.
- Add desktop and mobile integration coverage for notification deep links that
  survive the login flow.

### Changed

- Route event-backed ntfy notification clicks to the saved EyeOfSauron detail
  instead of the publisher website, while retaining the original article as a
  secondary `查看原文` action.
- Give the administration origin its own validated `admin.public_base_url`;
  reminder and digest links retain their existing destinations.

### Fixed

- Keep the strict mypy gate scoped to its declared type-checking islands while
  retaining imported type information, instead of reporting unrelated legacy
  modules reached transitively.
- Remove a five-second CPU-speed assumption from memory-hard Argon2 HTTP tests,
  add actionable failure annotations, and use one shared local/Actions check
  entry point so CI failures are reproducible instead of opaque.
- Upgrade official Actions to their Node 24-compatible major versions.

## [0.10.2] - 2026-09-07

### Changed

- Show the audited news catalog without a hidden disclosure step and distinguish
  enabled, disabled, and not-yet-added feeds in the administration interface.
- Explain that catalog templates remain inactive until their generated draft is
  explicitly saved, and surface catalog notes for disabled managed sources.

### Fixed

- Install the pinned runtime dependency set in CI before running authentication
  tests, while retaining the no-dependency editable package verification step.

## [0.10.1] - 2026-09-07

### Fixed

- Keep daily digest SQLite work on the event-loop thread so scheduled
  generation does not fail from cross-thread connection use.

## [0.10.0] - 2026-09-07

### Added

- Add Argon2id username/password accounts, 14-day server-side Cookie sessions,
  strict CSRF/origin validation, login throttling, and security audit history.
- Add administrator, operator, and viewer roles with backend-enforced permissions.
- Add responsive account management for user creation, role and status changes,
  password resets, active-session visibility, and immediate session revocation.
- Add a hardened HTTPS reverse-proxy template for the public management origin.
- Add a guarded Certbot deploy hook that validates and reloads Nginx after renewal.

### Changed

- Keep the application listener on loopback and restrict the legacy emergency
  bearer credential to direct loopback requests only.
- Upgrade the SQLite schema to 13 for account, session, throttle, and audit state.

## [0.9.1] - 2026-09-07

- Include immediate observations in daily digests while retaining their real-time notification path.
- Add long-horizon, decayed source-quality scoring with conservative eligibility thresholds, manual overrides, feedback, and audit history.
- Add the authenticated admin quality-management page and API; quality weights affect digest ranking only.
- Upgrade the SQLite schema to 12 with an isolated persistence boundary for quality data.
- Rate-limit automatic reputation changes by elapsed time rather than page refresh frequency.

## [0.8.0] - 2026-09-06

### Added

- Durable information triage fields and an audited deterministic/local/API
  analysis pipeline with shadow mode, leases, versioned Prompts, and daily API budgets.
- Versioned cross-source daily digests, source coverage reporting, authenticated
  responsive reading views, and idempotent timezone-aware publication notices.
- Official Bank of Japan, JMA, NDRC, WHO, NASA, and USGS source templates with
  region, source-tier, topic, and default-importance metadata.
- Dedicated analysis and digest management APIs with revision conflict protection.

### Changed

- Adopt Apache-2.0 for the project, synchronize Python/frontend metadata and
  release manifests, and include project and bundled third-party notices.
  Previously published MIT snapshots, including v0.7.0, retain their MIT grants.

## [0.7.0] - 2026-09-05

### Added

- Online SQLite backup bundles with checksums, integrity metadata, verification,
  and guarded restore support.
- Immutable release packaging, health gates, bounded watchdog templates, and
  automatic state/code recovery when activation or rollback fails.
- CI gates for tests, coverage, Ruff, strict type-checking islands, Bandit,
  Python and npm dependency audits, wheel smoke tests, and CycloneDX SBOMs.
- Dependabot policy for Python tooling, frontend dependencies, and Actions.
- A provider capability registry, reviewed news-source catalog, asynchronous
  source-test jobs, dead-letter controls, and engine/source runtime telemetry.

### Changed

- Systemd templates now target the atomic `current` release symlink and define
  explicit memory, task, file-descriptor, start-rate, and startup limits.
- Operations documentation now uses WAL-safe backups and versioned releases.
- Managed configuration is revisioned in SQLite and applied by a bounded,
  systemd-supervised Argus restart instead of a manual restart workflow.
- The administration client is now strict TypeScript with provider-driven forms
  and modern responsive interaction states.

## [0.6.0] - 2026-09-05

### Changed

- Renamed the product to EyeOfSauron, with EOS as the abbreviation and Argus as
  the watcher engine, CLI, Python package, and service namespace.
- Added the React administration application and explicit event versus stateful
  incident semantics.

## [0.3.0] - 2026-09-04

### Added

- Durable incidents, managed configuration revisions, operational metrics, and
  hardened production service templates.

## [0.2.0] - 2026-09-04

### Added

- Extensible market, X, YouTube, IMAP, host-health, heartbeat, and MQTT support.

## [0.1.0] - 2026-09-02

### Added

- Initial Bloomberg RSS monitoring, weighted alert rules, SQLite outbox, ntfy
  delivery, failure/recovery notifications, and baseline suppression.

[Unreleased]: https://github.com/Theycanp/EyeOfSauron/compare/v0.16.3...HEAD
[0.16.3]: https://github.com/Theycanp/EyeOfSauron/compare/v0.16.2...v0.16.3
[0.16.2]: https://github.com/Theycanp/EyeOfSauron/compare/v0.16.1...v0.16.2
[0.16.1]: https://github.com/Theycanp/EyeOfSauron/compare/v0.16.0...v0.16.1
[0.16.0]: https://github.com/Theycanp/EyeOfSauron/compare/v0.15.3...v0.16.0
[0.15.3]: https://github.com/Theycanp/EyeOfSauron/compare/v0.15.2...v0.15.3
[0.15.2]: https://github.com/Theycanp/EyeOfSauron/compare/v0.15.1...v0.15.2
[0.15.1]: https://github.com/Theycanp/EyeOfSauron/compare/v0.15.0...v0.15.1
[0.15.0]: https://github.com/Theycanp/EyeOfSauron/compare/v0.14.0...v0.15.0
[0.14.0]: https://github.com/Theycanp/EyeOfSauron/compare/v0.13.0...v0.14.0
[0.13.0]: https://github.com/Theycanp/EyeOfSauron/compare/v0.12.0...v0.13.0
[0.12.0]: https://github.com/Theycanp/EyeOfSauron/compare/v0.11.0...v0.12.0
[0.11.0]: https://github.com/Theycanp/EyeOfSauron/compare/v0.10.2...v0.11.0
[0.10.2]: https://github.com/Theycanp/EyeOfSauron/compare/v0.10.1...v0.10.2
[0.10.1]: https://github.com/Theycanp/EyeOfSauron/compare/v0.10.0...v0.10.1
[0.10.0]: https://github.com/Theycanp/EyeOfSauron/compare/v0.9.1...v0.10.0
[0.9.1]: https://github.com/Theycanp/EyeOfSauron/compare/v0.8.0...v0.9.1
[0.8.0]: https://github.com/Theycanp/EyeOfSauron/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/Theycanp/EyeOfSauron/compare/v0.3.0...v0.7.0
[0.6.0]: https://github.com/Theycanp/EyeOfSauron/commits/1e12855
[0.3.0]: https://github.com/Theycanp/EyeOfSauron/releases/tag/v0.3.0
[0.2.0]: https://github.com/Theycanp/EyeOfSauron/releases/tag/v0.2.0
[0.1.0]: https://github.com/Theycanp/EyeOfSauron/releases/tag/v0.1.0
