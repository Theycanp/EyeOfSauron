# Data, schema, and persistence

## Repository boundary

SQLite is an adapter, not a business dependency. Protocols in `persistence.py`
and feature modules expose the operations needed by collection, analysis,
digests, reminders, admin, and delivery. Business code must not issue SQL or rely
on SQLite row layout. A replacement repository must preserve transaction,
idempotency, leasing, and compare-and-swap semantics.

## Production database

The production database is `/var/lib/argus/state.db`. It uses WAL mode and
`synchronous=FULL`. Both `argus.service` and `argus-admin.service` are SQLite
writers and must be stopped for an offline restore or schema downgrade.

| Tables | Hold |
|---|---|
| `observations`, `seen_items`, `content_*` | reports with their assessment and headline grade, what was seen before, page texts and the queue that fetches them |
| `collector_state`, `source_runtime`, `source_watch`, `source_polls` | where each source stands and how it has done |
| `events`, `event_reports`, `event_attention`, `event_judgements`, `event_developments`, `event_continuations`, … | events, their reports, the decision about each, and how it developed |
| `hot_topics`, `hot_topic_boards`, `digest_social` | hot-list topics and their digest snapshots |
| `alerts`, `incidents` | every message with its delivery, and conditions that can clear |
| `digests`, `digest_items`, … | digest versions with their items and coverage |
| `weather_*` | place, settings, readings, forecasts on record, messages, channel health |
| `reminders`, `reminder_occurrences`, `reminder_tokens` | reminders, each time one was due, and the buttons under it |
| `ai_*` | model choice, catalogue, health, calls, same-event answers |
| `reviews` | weekly and monthly reviews as they were published |
| `event_ledger`, `topic_weeks` | what outlives the raw reports: weighty events with a few dated headlines, reports per term and week |
| `hot_topic_events` | the news event a hot topic is about, empty while none was found |
| `market_history` | every price read for eight days, then the last one of each day, kept for good (about 12,000 short rows a year) |
| `market_quotes`, `loop_health`, `preferences` | latest prices, the service's own health, quiet hours and the agenda of coming releases |
| `config_revisions`, `config_audit` | immutable configuration and who changed it |
| `admin_*` | accounts, sessions, throttling, audit |

## Schema and migrations

`SCHEMA_VERSION` in `database.py` and `PRAGMA user_version` are authoritative.
Startup applies forward-only, transactional, idempotent migrations in order and
refuses a database newer than the running code.

**Schema 34** (v0.33.0) adds columns and tables for headline grades, event developments,
quiet hours, reminder rules, source records, market prices and the service's own health, and
empties tables nothing uses any more without dropping them. Going back to schema 33 needs
`scripts/operations/downgrade_audit_schema.py` with both services stopped; v0.32
then runs as before, with the emptied tables empty. Roll the configuration back to a
revision without the `quotes` source first: v0.32 does not know that kind and would not start; the same holds for the `agenda` source and v0.33. `market_history` (v0.35), `hot_topic_events` (v0.36), `reviews`,
`event_ledger` and `topic_weeks` (v0.37) came under the same number: older versions never look at them. Older steps, newest first:

| Schema | Added | Way back |
|---|---|---|
| 33 | weather readings, forecasts on record, messages, channel health instead of the caches of 23–26 | `downgrade_weather_schema.py` |
| 32, 31 | hot-list topics; model settings, health and accounting | see `SOCIAL_TOPICS.md`, `AI_MODELS.md` |
| 30 | report assessments, event decisions, model reviews, feedback, the vocabulary prior | `downgrade_attention_schema.py` |
| 29, 27, 24–23 | message categories and routing revision; reminder acknowledgement; weather | the backup made before the release |
| 19–15 | digest attempts and retries, the event projection, frozen report snapshots | the backup made before the release |

## Retention and backup

Observations and delivered alerts are normally retained for 90 days; the ledger, the reviews and
the closing prices are kept for good (`DIGESTS.md`); operational
audit and configuration history have their own cleanup rules. Cleanup never
removes an active outbox lease or current runtime state.

Backups use SQLite's Online Backup API and include integrity results, row counts,
checksums, schema version, and release/config metadata. The daily timer keeps 14
verified backups. A release deployment creates a verified pre-release recovery
point while both services are coordinated by the release lock. See
`OPERATIONS.md` and `RELEASES.md` for exact restore and rollback rules.
