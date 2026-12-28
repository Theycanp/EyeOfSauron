# Architecture

EyeOfSauron (EOS) watches many sources for one person and interrupts only when something
that matters has really happened. The phone notification is the product; the daily digest
and the console are for reading more. **Argus** is its always-on engine.

Two processes share one SQLite database: `argus.service` collects, judges and sends;
`argus-admin.service` serves the console behind nginx. Neither needs a message queue or
another database at some thousands of reports a day.

## From a source to the phone

```text
sources ─► collector ─► ingest ─► reports ─► headline grading (model) ─┐
  115       bounded      dedupe,    one row     every headline, before  │
            transport    revisions  per item    anything can drop it    ▼
                                                          events: same thing, one entry
hot lists ─► why people care ─► topics page, digest       (words, then a model for the unsure)
                 │ public danger                                        │
                 └──────────────► reviewed as news ◄────────────────────┤
                                                                        ▼
weather, reminders, server checks ─────────┐          review of candidates (model):
                                           │          grave? really happened? new to the reader?
                                           ▼                            │
                                        outbox ◄────────────────────────┤ push, or “续报”
                                           │                            ▼
                                 ntfy ─► phone               digest at 20:00, morning summary
```

1. **Collect.** An adapter reads one source with limits on size, time, redirects and hosts,
   and returns normalized reports. The first read of a source is a baseline, never news.
2. **Ingest.** Items seen before are dropped, a changed text is a revision of its report, a
   source that stands still or fails is noticed. Reports, incidents and outbox rows of one
   poll are one transaction.
3. **Assess.** `news_assessment.py` scores a report from its own words; a cheap model grades
   every headline (`triage.py`), because rules only know the words somebody thought of.
4. **Group.** Reports of the same thing become one event (`event_similarity.py`); a model
   decides unsure pairs and whether an event continues an earlier one (`event_linker.py`).
5. **Decide.** The event, not the headline, is judged (`attention.py`). A model reviews
   candidates against what the reader already knows (`event_judge.py`): how grave, proven or
   claimed, what is new, worth waking somebody. The policy has the last word.
6. **Deliver.** A message waits in the outbox until it is sent or no longer of use
   (`delivery.py`). Nights ring like days unless the owner switches
   silent nights on; then only grave news does, and the morning names the rest once.
7. **Summarise.** At 20:00 the day's events are ranked, one entry per storyline, and a model
   writes the overview (`digest*.py`).

[NEWS_QUALITY.md](NEWS_QUALITY.md) holds the scores, thresholds and measurements,
[EVENTS.md](EVENTS.md) grouping and timelines, [DIGESTS.md](DIGESTS.md) the digest,
[SOCIAL_TOPICS.md](SOCIAL_TOPICS.md) hot lists, [WEATHER.md](WEATHER.md) the weather module,
which shares only the outbox with the rest.

## Rules that hold everywhere

- **Nothing depends on a model.** The account is shared and may be empty. Every task has a
  way to work without one and catches up afterwards ([AI_MODELS.md](AI_MODELS.md)).
- **A model advises, code decides.** Its answer is parsed, bounded and stored beside the
  rule's own result; text from a source is data and cannot give it orders.
- **At least once.** An alert is written in the transaction of its cause, leased, sent and
  then marked. A crash in between can repeat a message, never lose it. Dedupe keys make
  repeated scans harmless.
- **A part that fails does not stop the others.** `loops.py` runs every loop with its own
  retry, records when it last worked, and the console and the watchdog read that.
- **A recorded fact is not a state.** News is an event that was recorded. Only a condition
  that can clear, such as a failing source or a full disk, is an open incident.
- **History is not rewritten.** Digests are immutable versions, configuration changes are new
  revisions, retired tables stay until no release needs them.
- **Time and place are explicit.** Times are stored in UTC seconds; every wall-clock rule
  names its time zone.

## Modules

| Area | Modules in `src/argus` |
|---|---|
| Process | `cli`, `service`, `loops`, `runtime_io`, `config`, `managed_config` |
| Collectors | `adapters`, `http_fetch`, `rss`, `official_list`, `hot_boards`, `quotes` (with `market_watch`, `market_moves`), `agenda` (with `agenda_names`), `market`, `host`; the catalogue `news_catalog*`, `news_rollout`; the registry `providers`, `provider_validation` |
| Ingest | `sqlite_ingest`, `source_watch`, `content`, `sqlite_content` |
| News judgement | `news_text`, `news_assessment`, `coverage_model`, `triage`, `attention`, `attention_engine`, `event_judge`, `sqlite_attention`, `sqlite_briefs` |
| Events | `event_similarity`, `event_clustering`, `event_identity`, `event_pool`, `event_linker`, `events`, `sqlite_event_workspace`, `manual_events` |
| Hot topics | `social_topics`, `sqlite_social` |
| Digest | `digest`, `digest_selection`, `digest_overview`, `digest_text`, `digest_schedule` |
| Models | `ai_gateway`, `ai_models`, `ai_trial`, `prompts`, `sqlite_ai` |
| Messages | `delivery`, `sqlite_outbox`, `notifications`, `notifier`, `rules`, `sqlite_preferences` |
| Weather | `weather*`, `open_meteo`, `qweather`, `solar`, `places`, `sqlite_weather*` |
| Reminders | `reminders`, `reminder_rules`, `reminder_text`, `calendar_zh`, `sqlite_reminders` |
| Console | `admin` (server), `admin_http`, `admin_pages`, `admin_actions`, `admin_queries`, `admin_views`, `admin_context`, `auth`; `frontend/` is its React source |
| Storage | `database` (connection, migrations, configuration, digests, accounts), `sqlite_*`, `sqlite_upgrade`, `backup`, `persistence` |

What thinks does not store, and what stores does not decide: policies are plain functions
over values, a `sqlite_*` module owns the SQL of one area, and workers in between open the
transaction. Business code sees a small `Protocol`, not the database. `database.py` still
holds what has not needed a change; a part moves out when it is next worked on.

## Extending

- **A source** with a feed is configuration; a new kind of source is a collector with a
  `ProviderSpec` ([PROVIDERS.md](PROVIDERS.md)). Reviewed additions go through the catalogue
  and a rollout that probes them first ([SOURCES.md](SOURCES.md)).
- **A way to notify** implements `Notifier.publish` and inherits leases, retries and routing
  ([NOTIFICATIONS.md](NOTIFICATIONS.md)).
- **A model** is chosen on the console from what the gateway offers.
- **A stored fact** gets a typed column or table and a migration, not a corner of a JSON
  blob. The cost of a migration is no reason for a wrong model of the data ([DATA.md](DATA.md)).

## Configuration

The active revision in SQLite is the authority for sources, rules, digest and routing. The
console validates the whole set and activates a new immutable revision, refused if somebody
changed it meanwhile. The engine notices, exits with status 75, and systemd starts it with
the new set. Settings that belong to the owner rather than to a source (quiet hours, push
thresholds, models, weather) apply without a restart. See [CONFIGURATION.md](CONFIGURATION.md).

## Security

- Both processes run as the unprivileged `argus` user under systemd hardening. The console
  listens on loopback only; nginx terminates TLS and limits requests.
- Argon2id passwords, server-side sessions of at most 14 days, `__Host-` cookies, CSRF
  tokens, same-origin checks, a login lock that grows, roles checked on the server. A button
  in a notification carries a token for that one reminder and nothing else.
- Sources may only be read over HTTPS from their listed hosts; private addresses are refused.
  A source names the environment variable of its secret, and only one of its own kind.
- Secrets live in root-owned environment files, never in the database, repository or logs.
- Commercial publishers are kept to title, excerpt and link; no paywall is bypassed and a
  site that refuses automated readers is left alone ([CONTENT.md](CONTENT.md)).
