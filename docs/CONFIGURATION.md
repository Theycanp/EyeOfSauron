# Configuration and feature controls

## Authorities

Configuration has three layers:

1. `/etc/argus/config.toml` contains host-level paths, listener addresses,
   notifier endpoint, and bootstrap settings.
2. The active immutable `config_revisions` row in SQLite contains managed
   sources, rules, analysis policy, digest policy and notification routing. It is the authority after
   the one-time legacy JSON import.
3. Root-owned environment files contain secret values. Configuration contains
   only the environment-variable names.

The admin API validates the complete managed set and activates it using a
compare-and-swap revision. Argus notices a new desired revision, exits with
status 75, and systemd restarts it with the new validated snapshot. Rollback
creates another revision; it never edits history.

## Feature switches

- `notifications.routes`: news/weather/reminders/system map to destination IDs;
  `null` mutes newly generated notifications of that category, not collection.
- `notifications.destinations`: ID, provisioned ntfy topic, display label and
  notes; topics and IDs must be unique. Referenced entries cannot be deleted.
- `notifications.fallback`: required destination ID for future/unclassified
  categories. Severity remains the message priority, not a routing category.
- `ntfy.allowed_topics`: root-controlled exact publisher capabilities. The
  application cannot change ntfy ACLs; provision matching write-only permissions
  first. The default topic must be in this list. See `NOTIFICATIONS.md`.

- `[digest].enabled`, `daily_time`, `timezone`: when the digest is written.
- `[digest].api_summary`: whether a model writes the overview; without it the digest is the
  list of headlines.
- `[digest].notify`: whether it goes to the phone. `item_limit` is a ceiling, not a target.
- `analysis.enabled` and `analysis.api_enabled`: whether models are used at all;
  `api_base_url` and `api_key_env` say where. `api_model` and `api_model_fallbacks` only seed
  the digest's choice: models are chosen on the console, see `AI_MODELS.md`.
- `analysis.region_weights`: how much a region interests the reader, see below.
- Files and stored revisions may still hold settings of parts that are gone (local analysis,
  shadow mode, prompt numbers, the per-item budget, a limit on delivery attempts); they are
  accepted and ignored.
- individual source `enabled`: collector activation.
- reminders, host checks and the heartbeat are independent.
- local weather settings live in `weather_subscriptions` (place, morning message,
  switches) and `weather_alert_settings` (evening time, minute rain, quiet hours,
  temperature drop), outside the managed source revision. Both use their own
  revision check and audit trail; see `WEATHER.md`.
- Weather background provider policies (schema 28) independently control
  `enabled`, `interval_seconds` and UTC daily HTTP budget for each channel.
  They are runtime settings outside config revisions and take effect without
  restarting; see the Weather budget panel and `WEATHER.md` for defaults.
  Turning off condition notifications does not turn off collection; turning off
  a provider channel does stop its background requests. Quota/disabled state
  must not be mistaken for an upstream outage.
- Map/browser coordinate naming uses the existing optional QWeather JWT
  environment in the admin service. It runs on explicit selection or the name
  lookup button, independently of forecast channel switches. No QWeather
  configuration means timezone-only fallback plus an editable place name.
  Successful lookups are cached for 24 hours (128 entries); missing names for
  60 seconds. The shared admin process limits uncached selections to 60/hour;
  restarting the process clears this derived cache and limit. See `WEATHER.md`.

New credential-free source features should default on only after a real fetch and
parser probe succeeds. Credential-dependent and device-control features remain
off until explicitly configured. The admin UI exposes supported switches and
labels the digest item value as a maximum, not a target.

## Server checks

Each check of a `host` source is a small state machine. A finding has to hold for two
samples, or as long as the check asks for, and its end for ten minutes, before a message
goes out. A check taken out of the configuration ends silently.

| Setting | Meaning |
|---|---|
| `disk_used_percent`, `inode_used_percent` | told at the limit, for the disk again at 95 and 98%; over 3 points below it |
| `memory_used_percent` | for ten minutes |
| `units` | services that must run. A restart is not a failure, a finished one-shot job neither |
| `watch_failed_units` | any other unit that stays failed for half an hour, all in one quiet message |
| `backup_status_file`, `backup_max_age_hours` | JSON `{"verified_at": epoch, …}` of the daily backup, 36 hours by default |
| `certificate_host` | `host` or `host:port`; told 14 and 3 days before the certificate ends |
| `allowed_listen_ports`, `required_listen_ports` | numbers, or `tcp:443`, `tcp:ipv4:443` |

A disk that would be full within a week at the pace of the last days is told as well.

A high load is no fault and never told: the machine is there to work. Told is what the
kernel counts as lost time (`/proc/pressure`), when over ten minutes everybody waits more
than 10% of the time for memory or 60% for the disk, or EOS itself 50% for a processor;
and, silently, a background service that has kept a whole processor for six hours. What
a person starts in a terminal is not looked at. `load1` and `load_sustain_seconds` of
older configurations are ignored.
The rule that names the host source decides whether these messages are sent; text and
priority come from the check.

## Regional taxonomy and weighting

New source templates should use macro-region codes: `EAST_ASIA`,
`NORTH_AMERICA`, `EUROPE`, `AUSTRALIA_OCEANIA`, `SOUTHEAST_ASIA`,
`MIDDLE_EAST`, `SOUTH_AMERICA`, or `AFRICA`. `GLOBAL` and `OTHER` remain
valid neutral fallbacks. Existing `CN`, `JP`, and `US` observations and
configuration keys remain valid; they are mapped to East Asia or North America
only when resolving a policy weight, so historical data does not need a
migration.

Regional weights are soft ranking preferences, not quotas. The built-in
defaults place East Asia first, North America/Europe/Australia-Oceania next,
then Southeast Asia/Middle East, with South America/Africa lower. Operators can
override any subset in `[analysis.region_weights]`; omitted regions continue to
use the defaults. Exact legacy keys such as `CN` override their mapped macro
family for backward-compatible control.

## Secrets

Production secret files are `/etc/argus/ntfy.env`, `/etc/argus/providers.env`,
and `/etc/argus/admin.env`, owned by `root:argus` with mode `0640`. Never place
secret values in a command argument, log, Prompt, docs, managed revision, Git
remote, or test fixture. Changing an environment file requires restarting the
affected service because it is outside managed configuration revisions.

## Production profile

The Tibo Codex-reset announcement source and its priority-4 rule are managed
configuration and use the **news** notification route; disable `tibo_codex_resets` in
the source settings to stop polling. Package upgrades do not add or replace them. See
[`TIBO_RESETS.md`](TIBO_RESETS.md) for provenance and the completion/heartbeat gaps.

The production template is `config/argus.production.toml`. It contains only the
base Bloomberg set; reviewed managed sources are installed by the rollout tools
and live in SQLite. This separation prevents a package upgrade from replacing
operator choices. Use the status API/CLI to inspect the effective merged
configuration and applied revision.
