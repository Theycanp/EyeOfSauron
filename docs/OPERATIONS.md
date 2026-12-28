# Operations

## Paths

- Source project: `/home/joker/services/eyeofsauron`
- Active immutable release: `/opt/eyeofsauron/current`
- Configuration: `/etc/argus/config.toml`
- State database: `/var/lib/argus/state.db`
- Service unit: `/etc/systemd/system/argus.service`
- Managed sources/rules authority: revisioned records in `/var/lib/argus/state.db`
- Legacy configuration migration input: `/var/lib/argus/managed-sources.json`
- Management unit: `/etc/systemd/system/argus-admin.service`
- ntfy credentials: `/etc/argus/ntfy.env`, root-owned and never printed
- optional provider credentials: `/etc/argus/providers.env`, root-owned
- loopback-only emergency admin credential: `/etc/argus/admin.env`, root-owned
  and never logged or accepted through the public proxy
- admin UI build: `src/argus/admin_web/` (static React/Vite output)

## Commands

```bash
sudo systemctl status argus
sudo journalctl -u argus -n 100 --no-pager
sudo -u argus env PYTHONPATH=/opt/eyeofsauron/current/src \
  /usr/bin/python3 -m argus --config /etc/argus/config.toml status
```

The ntfy topics are `eos-news`, `eos-weather`, `eos-reminders`, and `eos-system`.
Subscribe to the desired topics on the existing ntfy server as the existing
`joker` account. The service uses a separate write-only ntfy user;
its token cannot subscribe or access other topics.

Local weather is managed at `/#/weather` on the same public admin origin.
The API, message rules, limits and data are described in `WEATHER.md`. After a
rollout, check that every enabled channel on the page has a recent success, that the
present reading is plausible, and that no message was repeated; do not simulate a
severe warning on the production ntfy topic. Keep JWT identifiers and the private-key
path in `/etc/argus/qweather.env` (root:argus 0640), loaded by the daemon and by the
admin service (the latter for operator-triggered place naming).
Neither service exposes credentials in admin responses. See `WEATHER.md` for
variable names and `RELEASES.md` for selecting
the locked, root-owned runtime using `ARGUS_PYTHON`.
On explicit operator request, `argus weather-test` queues one labelled current
weather snapshot through the normal outbox. It refuses missing or stale forecasts
and does not alter the daily/rain alert state; verify delivery in outbox status.

## Management backend

The Weather page includes per-provider/channel enable, polling interval and UTC
daily HTTP budget controls. These settings persist immediately without restarting
Argus or creating a source-config revision. `GET /api/weather/providers` includes
usage and configuration availability, never credentials; mutations require
`settings:write`, origin and CSRF checks. Disabled, unconfigured and exhausted-budget
states are not upstream outages.

Fact diagnostics, fact correction, parser repair, quality labels and prompt
editing no longer have an HTTP endpoint; the recorded data shows no use of them.

Install the unit from `deploy/argus-admin.service`, then check that `[admin]` is
enabled in `/etc/argus/config.toml`. Keep the application listener on loopback:

```bash
sudo install -m 0644 deploy/argus-admin.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now argus-admin
```

Create the initial administrator, or get back in after losing access, from a
local root shell. The helper reads the password interactively or from a protected
file; never place it in the command line. A reset also re-enables the account and
restores the admin role. The helper refuses a path without a database; add
`--create-database` only on a new installation whose service never started:

```bash
sudo -u argus env PYTHONPATH=/opt/eyeofsauron/current/src \
  /usr/bin/python3 /opt/eyeofsauron/current/scripts/operations/manage_admin_user.py joker
```

Install `deploy/nginx/eos-rate-limits.conf` under `/etc/nginx/conf.d/` and the
dedicated `deploy/nginx/eos.juggler.cc.conf` virtual host under
`/etc/nginx/sites-available/`, enable it, test Nginx, then reload. Install both
together: the site uses the zones and the caller key of the limits file. The site
compresses text (a first visit falls from about 1.1 MB to 0.27 MB) and keeps the
one-time keys of reminder buttons out of the access log. The public
origin is `https://eos.juggler.cc:10008`; it reuses the existing TLS port through
SNI while ntfy retains its own hostname. No firewall rule is added, and
`127.0.0.1:18080` remains unreachable from the network.
The EOS virtual host permits geolocation only for its own origin through
`geolocation=(self)`; camera and microphone remain disabled. This allows the
weather location button to request browser permission, not to bypass consent.
An existing browser denial still requires changing that site's permission.
Release activation does not install Nginx virtual hosts: apply reviewed template
changes separately, run `nginx -t`, reload, and verify the actual public header.
Install `deploy/certbot/nginx-reload` as an executable Certbot deploy hook so a
successfully renewed certificate is loaded only after `nginx -t` succeeds.

The browser signs in with an individual username and password. Its server-side
session has a fixed 14-day lifetime. The session cookie uses the browser-enforced
`__Host-` prefix and is Secure, HttpOnly, and SameSite Strict; changing a role,
disabling a user, resetting a password, or
using “force logout” revokes applicable sessions immediately. `admin` can manage
users and every setting, `operator` can manage sources, reminders, events, source
quality, and queue operations, and `viewer` is read-only. The final enabled
administrator cannot be disabled or demoted. The user page lists logins and failed
attempts with address and browser.

Every route is registered in `admin_pages.py` (reading) or `admin_actions.py`
(changing) with its permission beside it; a path without a route has no access.
The process answers with eight threads that take turns on one database
connection and release it during place lookups and password checks. A busy
database is answered with 503 and `Retry-After`, any unexpected failure with 500
and the request number that is also in the log.

The API supports `GET /api/config`, `POST /api/source-bundles` (a source plus its
notification rule in one revision), the individual `POST /api/sources` and
`POST /api/rules`, and DELETE on source bundles and rules. Deleting a source takes
it out of rules that watch others too and deletes only rules left without a
source. Every change of the configuration must name the revision it was made on
in `If-Match`. POST bodies are validated against the same configuration parser as the
service. SQLite stores the authoritative immutable revision; the old JSON file
is a one-time migration input, not a live export. Argus notices a desired
revision change, waits until no further change has come for 20 seconds (at most
three minutes), exits with status 75, and systemd starts a fresh process that
loads it, so several changes in a row cost one restart. The UI may briefly show “waiting for Argus” until the new process
reports the revision as applied. The listener stays loopback-only. Cookie-backed
state changes require both a session-bound CSRF token and an exact same-origin
request. Login attempts are limited at both the reverse proxy and application;
the application tracks account/address and address-wide failures, counting an IPv6
/64 as one address. Five failures lock for five minutes, every further one twice
as long up to an hour, until a day without failures. The legacy bearer credential works only on a direct loopback
request and the public reverse proxy removes incoming Authorization headers.

Security review (2026-09-21, source review and regression tests): these controls
already exist; they must not be described as future additions or replaced by
another login system. The cookie is `SameSite=Strict`, not Lax. The readable
CSRF cookie is intentionally distinct from the HttpOnly session cookie; the
server binds its hash to the session. Password hashes and raw session tokens
are never returned in user APIs. Source diagnostics and quality-audit reads
require an authenticated reader; changes still require the corresponding write
permission and CSRF/origin checks. This review does not change the 14-day login
lifetime or force users to sign in again. MFA, fresh-password confirmation for
sensitive actions and automatic hash-cost upgrades are not currently implemented
and must not be claimed as deployed controls. Any future password-cost upgrade
should use a conditional hash update after successful verification, preserving
concurrent password resets and existing valid sessions.

The same API also provides `POST /api/test-source`,
`GET /api/revisions`, `POST /api/revisions/<id>/rollback`,
`POST /api/sources/<id>/enable|disable`, `GET /api/incidents`, and `/metrics`.
`GET /api/status` is the small answer a page may poll: engine state, revision and
the problems the owner should act on. `GET /api/today`, `GET /api/messages`,
`GET /api/alerts/<id>`, `GET /api/news-events/<key>` and
`GET /api/source-report?days=30` feed the pages of the same names.
Every accepted change receives a revision and audit record; rollback creates a
new revision rather than mutating history.

`POST /api/events` accepts an authenticated manual event with a title, detailed
summary, importance from 1 to 5, region, topic, and an optional credential-free
HTTPS source URL. It requires `events:write` plus the normal same-origin and
CSRF checks. The repository atomically stores the observation, recorded event,
and pending outbox alert; a successful `201` response returns the same detail
document used by `/events/<alert-id>`. These events are immediately eligible
for ntfy delivery and remain available to the daily digest. Do not use this API
for recurring reminders or recoverable health incidents.

Do not confuse the manual-event command or `/events/<alert-id>` alert reader
with the unified daily event pool. The read-only pool uses
`GET /api/news-events?hours=28&sort=newest&limit=50`; `hours` is adjustable,
`sort` accepts `newest` or `importance`, and subsequent requests pass the opaque
`pagination.next_cursor`. The response reports its effective window and whether
more rows remain. Operators must not query or edit the event tables directly.
Capacity limits, diagnostics, and acceptance tests are maintained in `EVENTS.md`.

Analysis policy uses `POST /api/analysis`, daily publication policy
`POST /api/digest-config`. Both need `enabled` and keep every field that is not
sent. The authenticated read surface is
`GET /api/digests?before=<date>` and `GET /api/digests/<digest-key>`; browser routes under
`/digests` support direct refresh. Configure `[digest].public_base_url` as the
externally reachable HTTPS origin before enabling notifications.

Set `[admin].public_base_url` to the externally reachable, credential-free HTTPS
origin of the administration service. Event-backed ntfy messages then use
`/events/<alert-id>` as their primary click target and expose the publisher URL
as a secondary `查看原文` action. The reader requires a normal administration
session; after login the original deep link is retained. Alerts without event
context, including reminders and digest publication notices, keep their existing
click targets. Changing this setting affects future deliveries only because ntfy
messages already accepted by the server cannot be rewritten.

Model secrets remain in `/etc/argus/providers.env`; configuration stores only
the variable name. Local model HTTP endpoints are restricted to loopback.
Remote endpoints require HTTPS. The default `shadow_mode = true` records model
advice without changing the deterministic result; disable shadow mode only
after reviewing model behavior and false positives.

`analysis.api_enabled` supplies the remote adapter used by the daily summary;
`digest.api_summary` controls that low-frequency stage. Keep
`analysis.api_triage_enabled = false` unless individual-item advisory calls are
worth their separate daily budget. The daily digest has an independent allowance
of five attempts. If the first attempt fails, the algorithmic digest is published
on time; Argus retries four times at hourly intervals within five hours and
publishes a new AI version if one succeeds. Three consecutive fully failed digest
days enqueue an operator alert. All state survives restart and errors are logged
without response secrets. Set
`analysis.api_model_fallbacks` and `analysis.local_model_fallbacks` to ordered
arrays of model IDs when more than one model is available. A call consumes one
budget unit regardless of how many candidates are attempted; transport errors,
timeouts, invalid JSON, and invalid digest citations advance to the next model.
`send_full_text` uses
only content already retained under its source rights policy; it never triggers
an extra crawl or bypasses a paywall.

The Tibo reset-announcement subscription is an ordinary managed source and rule.
What it covers and what it does not is in [`TIBO_RESETS.md`](TIBO_RESETS.md).

### Health check, watchdog and release gate

Every recurring part of the engine (delivery, reminders, weather, digest, news
decisions and so on) runs in one runner (`loops.py`): a pass that fails is logged,
counted and repeated after 5 s up to a minute, and the other parts go on. The
heartbeat, on a path of its own, saves the state of every part and the start of
every poll every 15 s; `argus status --json` shows them as `loops` and
`sources[].last_poll_started_at`. The process ends by itself only when no part has
managed a pass for ten minutes, or through systemd when the heartbeat stays away.

`argus status` opens the database read-only. It never creates, upgrades or repairs
anything and refuses a schema other than its own.

`check_status.py` judges that status in two ways:

- **For a release** everything counts: heartbeat, applied settings, schema, every
  source polling, every part working, the length of the queue. The gate
  (`health-gate.sh --stable-seconds 60`) wants one and the same process to stay
  healthy for a minute, so that a release which crashes or restarts is not accepted.
- **For the watchdog** (`--watchdog`) only what a restart can repair counts: the
  service is down, the heartbeat is stale, or no source has been asked for anything.
  A lost network, failing sources, a missing credential and a full queue are
  warnings. Restarting during an outage used to happen every eight minutes and lost
  the messages that report the outage. After three bad checks it clears the start
  limit, restarts, and appends time and reason to
  `/var/lib/argus/watchdog-restarts.jsonl` (the last 50). A status that cannot be
  read (exit status 3) is no reason to restart.

The watchdog says nothing while all is well and writes an unchanged report only
once. Undeliverable messages count as a warning for one day. It holds a shared lock
on the install root's `.release.lock` while it checks; releases and rollbacks hold
it exclusively, the daily backup shares it. During a release the watchdog skips its
turn; a release that meets a running check waits up to five minutes for it. A
missing or unreadable release lock is an error, not a silently successful check.

When the engine starts more than 30 minutes after its last heartbeat it tells the
owner from when to when EOS was off, and how often the watchdog had restarted it.

Host collectors use a dedicated collection semaphore and bounded local I/O
capacity, independent of outbound source and network thread capacity. Inactive
services with a listening activation socket count as available; failed services
still fail even if that socket remains open.

The admin supports HEAD with the same status, headers and authentication as GET,
without a response body. The browser icon is served locally; `/favicon.ico`
aliases `/favicon.svg` for older clients, not an anonymous business API.
A warning is not cleared by restarting the daemon; inspect the sanitized delivery
error, correct the provider or payload issue, and retry through the repository or
authenticated operations API.

The browser UI is compiled from `frontend/` with Node/Vite. Node and npm are
not required on the production host: the running service serves the compiled
files from `src/argus/admin_web/`. Keep the admin listener loopback-only.

### Reminders

Reminders are written directly to SQLite and need no restart. `POST /api/reminders`
takes one of:

- `{"text": "每周一 9 点 交周报"}`: one line of plain Chinese. `POST
  /api/reminders/preview` with the same body returns title, rule, the schedule in
  words and the next three times without saving anything. A line that is not
  understood is refused with a sentence saying what is missing.
- `{"title", "message", "rule": {...}}` with one of these rules: `once {at}`,
  `every {seconds, at}`, `daily {time, every, start}`, `weekly {time, days 1-7}`,
  `monthly {time, days 1-31, before}`, `yearly {time, month, day, before}`,
  `lunar {time, month, day, before}`, `workdays {time}`.
- the older `schedule_kind` forms `once`, `after` and `daily`.

`before` is the number of days ahead. A day a month does not have is its last day.
A lunar date is kept in the ordinary month, also in a year that has it twice; the
30th falls on the 29th of a short month. Working days follow the holiday plan of the
State Council, which is in `calendar_zh.py` for 2026 and 2027; other years are Monday
to Friday until the plan is added there (it appears every November).

A reminder more than five minutes late says when it was planned. After a gap a
repeated reminder rings once, not once per missed day; one with an interval of
minutes or hours simply goes on. A new occurrence ends the older ones of the same
reminder, so one that nobody confirms rings as often on the tenth day as on the
first. Changing a repeated reminder keeps the message that is already due.

With `ack_enabled` a reminder repeats every `repeat_interval_seconds` until it is
confirmed, at most `repeat_max_attempts` times (0: without limit). Repeats start
after actual delivery. What still waits for an answer is listed separately from the
reminders themselves.

Each notification has the buttons 已收到, 10 分钟后 and 1 小时后. They call `POST
/api/reminders/ack/<token>` or `/api/reminders/snooze/<token>?minutes=10` without a sign-in. A token
is made when the message is sent, is stored only as a hash, works once, for seven
days, and can do nothing but settle or put off that one occurrence.

The emergency bearer credential is for local recovery only. Retrieve it only
when performing a direct loopback API repair; do not send it through chat or
store it in the project:

```bash
sudo sed -n 's/^ARGUS_ADMIN_TOKEN=//p' /etc/argus/admin.env
```

For a stock source, use `kind = "market"` and put symbols and thresholds in
`settings`: `symbols`, `price_change_threshold`, `gap_threshold`,
`volume_multiplier`, and `cooldown_seconds`. Keep provider secrets in a root
owned environment file and reference only its variable names. X sources must
use the platform numeric `user_id`; YouTube sources use `channel_id`; IMAP
sources use `username_env` and `password_env`. The names must start with `X_` or
`TWITTER_`, `ALPACA_` or `APCA_`, and `IMAP_` or `MAIL_` respectively, and X and
Alpaca requests go only to their own API hosts: a source cannot send the
credentials of another service, or its own, anywhere else.

Host checks can be enabled with `kind = "host"` and a `settings` table containing
`paths`, `units`, `disk_used_percent`, `inode_used_percent`,
`memory_used_percent`, `load1`, `allowed_listen_ports`, and
`required_listen_ports`. This probe is
transition-based and intentionally low frequency; use node_exporter,
smartctl_exporter and blackbox_exporter for continuous metrics.

Provider variables referenced by managed sources belong in
`/etc/argus/providers.env` with mode `0640`, owner `root`, and group
`argus`. Environment-file changes are outside the revision store, so restart the
main service after changing this file. Never paste the values into the web form,
managed export, logs, or this document.

## Optional heartbeat and devices

`argus.heartbeat.HeartbeatSender` is outbound-only and intentionally not
enabled by the production config. A systemd timer can call it with a URL and
token from a root-owned environment file; it sends no host metadata. The MQTT
module normalizes ESPHome/Zigbee2MQTT state messages and validates device
commands against an explicit device/action allowlist, expiry, and idempotency
key. Add Mosquitto/Home Assistant only after selecting the broker and device
fail-safe behavior; do not expose a generic MQTT or control port publicly.

## Safe restart

```bash
sudo systemctl restart argus
sudo systemctl is-active argus
```

Pending outbox rows and collector baselines survive a restart. Restarting does
not cause the current feed contents or an already-enqueued reminder occurrence
to be sent again. A publish acknowledged by ntfy immediately before a process
crash can still be repeated after its lease expires, by the documented
at-least-once policy.

Content enrichment runs inside the Argus daemon but uses its own persisted queue.
`argus status --json` reports `content.documents` by level and `content.fetch_jobs`
by state. A `dead` content job means the Feed item and notification remain valid but
the optional public-document body could not be retained. Correct the source URL or
policy and wait for a newly observed item; do not treat this as an RSS outage.

The main unit uses `Type=notify`: Argus declares readiness only after database
setup and runtime registration, then emits watchdog heartbeats. Exit status 75
is reserved for controlled configuration activation and is explicitly treated
as restartable by systemd. Repeated startup failures remain bounded by the unit's
start-rate limit.

## Backup and restore

Create backups with the SQLite Online Backup API. The resulting private bundle
contains a standalone database, checksums, integrity results, row counts, schema
version, and an optional managed-source snapshot.

```bash
sudo install -d -m 0700 -o root -g root /var/backups/eyeofsauron
sudo env PYTHONPATH=/opt/eyeofsauron/current/src \
  /usr/bin/python3 -m argus.backup backup \
  --database /var/lib/argus/state.db \
  --output /var/backups/eyeofsauron/manual-YYYYMMDDTHHMMSSZ \
  --managed-config /var/lib/argus/managed-sources.json \
  --source-revision manual
sudo env PYTHONPATH=/opt/eyeofsauron/current/src \
  /usr/bin/python3 -m argus.backup verify /var/backups/eyeofsauron/manual-YYYYMMDDTHHMMSSZ
```

The online backup includes committed WAL transactions and does not require a
service outage. Take one before every release or configuration migration and at
least daily once the service contains information that cannot be reconstructed.
The initial operating objectives are RPO 24 hours and RTO 30 minutes.
For a non-disruptive database-only restore drill, run
`python scripts/operations/restore_drill.py --bundle BACKUP_DIRECTORY --report artifacts/restore-drill-YYYYMMDD.json`.
The command verifies the bundle, restores into a private temporary directory,
checks SQLite integrity, foreign keys and table counts, and reports the backup
age and measured database restore time. It never writes the production database
or restarts services. Its `rto_database_seconds` does not establish the full
service RTO; activation and readiness must be measured separately.

`argus-backup.timer` runs daily at 03:15 UTC with up to ten minutes of jitter;
missed runs execute after boot. Enable it after confirming the first manual run:

```bash
sudo install -d -m 0700 /var/backups/eyeofsauron
sudo systemctl start argus-backup.service
sudo systemctl enable --now argus-backup.timer
```

The copy is made inside one read transaction, so it finishes however often the
engine writes. Each run first removes what an interrupted run left behind and checks
the free space, verifies the new bundle, keeps the newest 14 under
`/var/backups/eyeofsauron/daily`, and reads one older bundle again, so that each is
checked once more in the middle of its life. Only daily bundle names inside that
private directory are ever removed. The result is written to
`/var/lib/argus/backup-status.json` (`verified_at`, `path`, `bytes`, and `damaged`
with the name of an older bundle that no longer verifies), which the engine reads to
warn the owner when the last good backup is too old. A run that fails, for example
because a release is being installed, is repeated after 20 minutes, up to four times.

A bundle holds the database, the base configuration `config.toml` (it names secrets
but contains none) and `NOT-INCLUDED.txt`, the list of what a new machine needs
besides: credentials, nginx and certificates, the ntfy server with its accounts, and
the program itself. These local backups protect against bad changes, not against the
loss of the host's storage.

Releases and rollbacks each leave a full copy of the database under
`/var/backups/eyeofsauron`. `prune_backups.py` lists what may go: of each kind the
newest five stay, and everything younger than 14 days. It changes nothing without
`--apply`, and refuses to run while a release is being installed.

```bash
sudo env PYTHONPATH=/opt/eyeofsauron/current/src /usr/bin/python3 \
  /opt/eyeofsauron/current/scripts/operations/prune_backups.py          # lists only
```

Restore only during a maintenance window:

```bash
sudo systemctl stop argus-admin argus
sudo test ! -e /var/lib/argus/state.db-wal -a ! -e /var/lib/argus/state.db-shm
sudo env PYTHONPATH=/opt/eyeofsauron/current/src \
  /usr/bin/python3 -m argus.backup restore BACKUP_DIRECTORY \
  --database /var/lib/argus/state.db --replace
sudo chown argus:argus /var/lib/argus/state.db
sudo chmod 0600 /var/lib/argus/state.db
sudo systemctl start argus argus-admin
```

A restore refuses to run while WAL/SHM companions exist. With `--replace`, the
old database is renamed rather than overwritten; keep it until the restored
service passes the health gate. Restore `managed-sources.json` separately from
the verified bundle only for a legacy database without configuration revisions.
For schema 7 and later, restoring the database also restores the authoritative
configuration. The old JSON file is not regenerated; editing or restoring it
cannot override an existing SQLite revision. Export current settings using the
authenticated management API.

## Immutable releases and rollback

Release archives are built only from a clean Git commit. Prepare and activate
them under versioned, root-owned directories:

```bash
scripts/release/package-release.sh /tmp/eyeofsauron-RELEASE.tar.gz RELEASE
sudo scripts/release/install-release.sh --archive /tmp/eyeofsauron-RELEASE.tar.gz \
  --release-id RELEASE --checksum /tmp/eyeofsauron-RELEASE.tar.gz.sha256 \
  --prepare-only
sudo scripts/release/install-release.sh --archive /tmp/eyeofsauron-RELEASE.tar.gz \
  --release-id RELEASE --checksum /tmp/eyeofsauron-RELEASE.tar.gz.sha256
sudo scripts/release/rollback-release.sh PREVIOUS_RELEASE [PRE_RELEASE_BACKUP]
```

Activation stops both SQLite writers, creates and verifies a pre-release backup,
atomically switches `/opt/eyeofsauron/current`, installs matching unit templates,
and runs a bounded health gate. Any failed activation restores the previous
database, managed configuration, release symlink, units, and services. A schema
downgrade requires the matching pre-release bundle.

Release operations hold a host-local lock to prevent simultaneous activation or
rollback. The backup includes the exact installed service and timer unit files,
so recovery retains local changes to those files. If database or unit restoration
fails, recovery leaves both writers stopped and reports the recoverable backup
path. The health gate is described above. A source counts as stuck when it has
started no poll for three intervals plus the time it may wait behind the timeouts
of all other sources; newly registered ones have the same grace period.

Production uses `/opt/eyeofsauron/current` as a symlink to a read-only release.
The one-time migration instructions in `RELEASES.md` apply only to older
installations that still use a normal directory; the installer refuses to
reinterpret such a directory as a symlink.

## Remove or disable

```bash
sudo systemctl disable --now argus
```

Disabling the unit leaves its code, configuration, and database recoverable.
Do not delete `/var/lib/argus` unless the alert history and feed baseline
are intentionally being discarded.

Local ntfy on the same host may use `http://127.0.0.1:10009` (or literal
`[::1]`). This exception does not accept hostnames or remote HTTP. Local
delivery ignores environment HTTP proxies and never follows redirects; public
endpoints and notification detail links continue to require HTTPS. Validate the
notifier against the intended environment before restarting either service.
