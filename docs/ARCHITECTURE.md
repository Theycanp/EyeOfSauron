# EyeOfSauron architecture

## Scope

EyeOfSauron (EOS) is an event system, not a scraper dedicated to one website.
Argus is its always-on watcher engine. Inputs produce immutable `Observation`
records. Rules turn observations into
`AlertCandidate` records. SQLite stores source cursors, deduplication state,
rule output, and the notification outbox. A `NotificationRouter` port resolves
message categories to authorized destinations inside the enqueue transaction;
schema 29 preserves both category and configuration revision. Notifiers deliver
the frozen outbox destination without reevaluating current routes. Routing policy
uses the managed-configuration authority, never ntfy administration credentials.
See `NOTIFICATIONS.md` for permissions and subscription migration.

For multi-source intelligence, the durable direction is
`Observation -> Event -> EventReport -> Claim/Timeline`. An event is a stable
real-world subject; reports remain parallel evidence with source-tier and
conflict relationships. The event repository is enabled in the digest path;
the legacy digest fields remain a compatibility projection for older readers.
Matching and scoring belong to the event domain, not the React client or HTTP adapter.

Schema 30 introduces the attention boundary: `attention.py` is a pure policy over
event evidence, `attention_engine.py` applies it, and `SQLiteAttention` stores the
outcome together with its outbox row. Collectors and rules no longer decide
interruptions for ordinary news; three broad headline rules only leave a hint. The
optional model reviewer is an advisory port with its own call log and daily cap.
See `NEWS_QUALITY.md`.

Schema 28 composes content parser administration, fact-job administration,
manual fact correction, human quality review and weather policy/accounting
through feature repository protocols at the control-plane boundary. SQLite is
the current adapter; the React/API and Argus service do not query those tables
directly. Digest facts are immutable selected-report snapshots rather than live
Claim references. A manual correction updates the live graph, audit and outbox
atomically while historical digest snapshots remain unchanged. See `DATA.md`,
`EVENT_FACTS.md`, and `WEATHER.md` for migration, fact, and provider details.

```text
collectors -> normalized observations -> triage -> rules -> incidents -> SQLite outbox -> notifiers
                     |                       |
                     +---- repository ports -+
```

## Contracts

- A collector owns network access and returns normalized observations.
- A rule is deterministic for an observation and configuration.
- A notifier knows nothing about collectors or rules.
- Delivery depends only on the `Notifier.publish` port. Ntfy is the current
  adapter; email, webhooks, or other channels must implement the same port and
  inherit the outbox lease, retry, dead-letter, and audit behavior.
- A dedupe scope plus external ID identifies the same item across collectors.
- A rule ID plus observation identity identifies the same alert.
- A matching rule records confidence and human-readable evidence. A normalized
  incident key suppresses repeated headlines from independent feeds for a short
  window while retaining the original observation and link.
- Every observation stores importance, urgency, relevance, confidence, region,
  topic, source tier, information type, handling route, and processing state.
  These are durable fields for digest and read APIs, not values hidden in a
  notification payload.
- The deterministic triage policy is authoritative. Optional local or remote
  semantic analyzers implement a narrow advisory port and cannot independently
  escalate an item to immediate delivery. Invalid, slow, or unavailable
  analyzers fall back to the deterministic result.

These contracts allow future adapters for market APIs, X, host events, webhooks,
and MQTT without changing delivery reliability.

Administrator-created events are a control-plane input to the same durable
domain pipeline. The API validates a `ManualEventSpec`, then creates its
immutable observation, `event / recorded` incident, and pending alert in one
repository transaction. It records the authenticated actor in observation
attributes, marks the observation analyzed so an optional model cannot rewrite
the operator's classification, and uses `handling = immediate`; the event is
therefore both notified and eligible for the daily digest. The API cannot write
an isolated display row or call ntfy directly.

Semantic enrichment depends only on the `Analyzer.analyze` port. Prompt text is
versioned configuration owned by the analysis subsystem, never concatenated
from article instructions or accepted from an untrusted feed. Remote API and
local-model adapters are optional and disabled by default; their structured
output is bounded, validated, and advisory. Each adapter can be wrapped in an
ordered failover chain. A candidate is abandoned on transport failure or
validation failure, and the next candidate is tried without bypassing the
single logical API budget reservation. If every candidate fails, deterministic
analysis or the algorithmic digest remains authoritative.

Incidents are durable records separate from notification attempts. An `event`
is a one-off fact such as a breaking-news match and is immediately `recorded`;
it never pretends to need recovery. A `stateful` incident represents a condition
that can clear, such as source, host, or market health, and moves from `open` to
`recovered` when the same stable incident identity reports recovery. Incidents
collect source IDs, evidence, confidence, timestamps, and the latest alert
details; multiple alerts can refer to one incident while the outbox remains
at-least-once. This prevents notification deduplication from erasing operational
history or ordinary news from polluting the unresolved-health count.

Configuration changes are revisioned and audited. SQLite is the current
repository implementation, not a business-layer dependency: engine, digest,
analysis, and HTTP code consume narrow repository protocols from
`persistence.py`. A future PostgreSQL or remote implementation can replace the
adapter while retaining those contracts and transaction semantics. SQLite is
the authoritative configuration store: the management API validates the complete managed set and
atomically activates an immutable revision with compare-and-swap protection.
The legacy private JSON file is imported once when there is no active database
revision; it is not rewritten in database-backed operation. Current settings
are available through the management API, not that legacy file.
Rollback creates and activates a new revision instead of mutating history.

Migration cost is an implementation cost, not a reason to weaken a domain
boundary. New durable facts belong in explicit typed repository contracts and
versioned schema, even when adding a column or table requires migration and
release work. Do not hide unrelated facts in a convenient JSON state blob,
duplicate state across adapters, or make a provider-specific payload the API
contract merely to avoid an upgrade. Evaluate data ownership, forward migration,
old-record behavior, backup/rollback compatibility, and API readers together.
If a correct migration cannot be safely completed in the release, defer the
feature rather than ship a knowingly misleading data model.

Argus compares its applied revision with the desired SQLite revision. A change
causes a controlled exit with status 75; after its restart delay systemd starts a fresh
process, which validates and applies the active revision before announcing
readiness. This keeps configuration activation automatic without adding a
second process manager or an in-process partial reload path.

The management surface is split into a Python standard-library HTTP server and
a static React/Vite client. React is compiled during development and the
resulting HTML/CSS/JavaScript is served by the same loopback-only process, so
the production host does not run Node or expose another application port. A
dedicated TLS reverse proxy is the only public edge. Accounts use Argon2id
password hashes and absolute 14-day server-side sessions; only token hashes are
stored. `__Host-` Secure/SameSite cookies, session-bound double-submit CSRF tokens,
same-origin checks, edge and application login throttles, and backend RBAC guard
all state changes. Role changes, disablement, and password resets revoke every
existing session. The legacy bearer credential is a loopback-only recovery path.

## Delivery semantics

The outbox is at-least-once. An alert is inserted in the same transaction as its
observation. A worker claims one due alert with a lease, publishes it, then marks
it delivered. If the process dies after publish but before acknowledgement, the
lease expires and the notification may be repeated. This favors a rare duplicate
over silently losing a critical alert.

No external message queue is needed at current volume. The database and in-process
async tasks form the queue boundary. A future transport can implement the same
contracts with NATS JetStream if workers are ever split across hosts.

## Daily digests

The daily digest builder reads the continuously maintained event pool and source
coverage only through repository ports. New eligible observations are projected
in bounded batches before selection, and the same event read model powers the
28-hour daily-event browser. Its algorithmic version ranks by the durable triage
fields, source quality, configured regional interest, and source diversity.
Corroboration from independent sources raises an event modestly but never rewrites
the underlying observations. The configured
`item_limit` is a hard ceiling, not a fixed daily count: each ranked cluster's
bounded score contributes to a signal budget, so quiet days yield shorter
digests and information-dense days use more of the ceiling. Immediate events
are retained whenever the ceiling permits them; no model call is involved in
this sizing decision.

Digest drafts are immutable, monotonically versioned documents. Publishing one
version atomically supersedes the previously published version for the same
digest key, preserving both audit history and rollback capability. Optional API
polishing creates another draft; it cannot mutate or erase the algorithmic
version. Digest items retain their observation IDs, source IDs, and links so a
reader can inspect the evidence behind a summary.

The API digest stage runs only after deterministic selection and receives every
selected item within a distributed input budget. Its JSON output must cite valid
item numbers. A first-attempt failure publishes and notifies the algorithmic draft
immediately; four persistent retries follow at hourly intervals inside a
five-hour window. Success publishes a new immutable API version and notifies it.
Each digest has its own five-attempt budget, separate from per-observation API
triage. Fully exhausted days form a durable streak; the third consecutive day
enqueues one operator alert, while the next successful AI digest resets it.

Source coverage is captured with every digest and is distinct from item count.
`covered` means the source produced observations, while `quiet` means polling
succeeded but produced none. `degraded`, `stale`, `disabled`, and `unknown`
remain explicit so an apparently quiet day cannot conceal a collector outage.
Candidate filtering happens in the repository before the row limit, and ranking
uses a soft repeated-source penalty so a high-volume weather feed cannot crowd
all other sectors out. Rule-notified observations retain `immediate` handling and
are included even when their source publication timestamp predates delivery.

`DigestScheduler` owns wall-clock scheduling and depends on digest input,
versioned storage, and notification repository ports. It resolves consecutive
IANA-timezone boundaries, catches up the latest missed local day after downtime,
and uses the digest key plus version as the outbox identity. Repeated scans are
therefore idempotent. The authenticated HTTP reader depends on the narrower
read-only digest repository and cannot publish or enqueue anything.

## Durable reminders

Manual reminders are first-class SQLite records rather than cron entries or
browser timers. The management backend accepts a future timestamp, a relative
delay, or a daily wall-clock time. Relative delays are immediately converted to
absolute one-time timestamps, so restarting the process never restarts a
countdown. Daily reminders retain an IANA timezone and calculate each next
occurrence with the standard timezone database.

When a reminder becomes due, advancing its schedule and inserting its outbox
entry happen in one transaction. The occurrence identity includes the stored
scheduled timestamp, making repeated scheduler scans idempotent. A one-time
reminder missed during downtime is queued when service returns. Multiple missed
daily occurrences are coalesced into one notification and the next occurrence
is scheduled after the current time. Ambiguous fall-back times use the first
occurrence; nonexistent spring-forward times move to the first valid minute.

Editing, disabling, or deleting a reminder cancels pending outbox rows belonging
to it. A notification already claimed by the delivery worker may have left the
host and cannot be recalled. Actual delivery remains at-least-once and therefore
retains the same rare post-publish crash duplicate boundary as other alerts.

Optional acknowledgement is scoped to each scheduled occurrence, including each
day of a daily reminder. The reminder, occurrence, and outbox entry are committed
together. Each successful delivery starts the configured repeat interval; no
repeat is queued while a prior delivery is still pending or failing. A unique
occurrence/repeat dedupe key prevents duplicate scheduling after restart. The
notification opens the authenticated reminder page, which shows the exact
occurrence and a CSRF-protected acknowledgement action. Confirming stops that
occurrence's future repeats and removes pending copies. A repeat count of zero
means unlimited; finite counts refer to additional sends after the first.
Occurrence title, message, and acknowledgement setting are immutable snapshots,
not cascading children of the parent reminder. Deleting a reminder stops its
repeats but leaves delivered occurrence links readable until retention cleanup.
If an outbox alert becomes dead-letter, no successful delivery occurred to start
the next interval; operator retry is required.

## Bloomberg stage

The source is Bloomberg's public official RSS service, not scraped article HTML.
Markets, politics, technology, and economics feeds are polled independently.
The feeds do not expose a reliable `breaking` field, so the first rule is a
transparent weighted classifier over titles and summaries. Its patterns,
threshold, priority, and topic are configuration, not hidden application logic.

This classifier is deliberately conservative and auditable. It cannot understand
every important event and may produce false positives. Later improvements can add
an optional semantic classifier as a second opinion while retaining deterministic
rules as the reliable fallback.

## Content documents

Observations own zero or more immutable `content_documents`. The normalized levels
are `metadata`, `excerpt`, `full_text`, `document`, and `analysis`. RSS/Atom parsing
stores only what the configured policy permits. Commercial-media templates use
`feed_metadata_and_original_link_only`; an explicitly authorized Feed can use
`feed_full_text_allowed`; public first-party sources can use
`public_document_full_text`.

Public-document enrichment is a separate durable job queue. New observations are
leased to a bounded HTTPS fetcher with exact-host allowlists, public-DNS checks,
manual redirect validation, MIME/size/time limits, and sandboxed `pdftotext` resource
limits. The initial source baseline never schedules historical page fetches. Fetch
failure retries independently and cannot change collector health. Raw HTML and PDF
bytes are discarded after plain-text extraction.

## Configurable sources

`kind = "rss"` is the generic HTTPS RSS/Atom adapter, so publisher-specific
feeds are configuration rather than hard-coded integrations. The compatibility
name `kind = "market"` identifies the Alpaca snapshot adapter (it is not a
generic JSON market API) and stores a compact per-symbol cursor; it supports
price moves, gaps, volume spikes and cooldowns. `kind = "imap"`, `"x"`, and
`"youtube"` use UID, numeric user ID, and channel ID cursors respectively.
All are disabled until explicitly configured.

Provider metadata is centralized in an immutable capability registry. Each
`ProviderSpec` declares provider-specific fields, environment credential
references, URL policy, a side-effect-free connection-test strategy, and runtime
support. Configuration loading and collector construction accept an extended
registry, so a new provider can be composed without adding another core dispatch
branch. The reviewed news source catalog is separate from runtime configuration:
it is inert until an administrator explicitly selects a feed and saves the
generated draft. Public feeds selected this way default to enabled; providers
that require credentials remain disabled until credentials and stable IDs exist.
See `docs/PROVIDERS.md` for the extension contract and catalog policy.

`kind = "host"` is an opt-in low-frequency local probe for disk/inode,
memory, load and selected systemd units. It emits transitions (including
recovery) rather than storing every sample. For CPU, temperature, SMART,
network rates and certificate age, use Prometheus exporters and forward only
alert events.

Continuous host metrics should be collected by Prometheus exporters and sent as
already-evaluated incidents. EyeOfSauron also includes outbound heartbeat,
MQTT sensor normalization, and an allowlisted command policy for future
devices; neither opens an inbound public control port nor persists high-rate
telemetry in SQLite.

## Security

- Runtime secrets arrive only through environment variable names declared in
  configuration.
- Feed redirects must remain HTTPS and inside the configured hostname allowlist.
- Remote responses are size-limited before XML parsing.
- The service has no inbound network listener and needs no firewall rule.
- The systemd account has no shell, capabilities, device access, or writable
  paths outside its state directory.
