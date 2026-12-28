# EyeOfSauron

EyeOfSauron (EOS) is a personal intelligence monitoring system, powered by
Argus, its always-on watcher engine. Argus collects data from adapters,
normalizes and deduplicates observations, evaluates rules, and delivers durable
notifications through ntfy.

News is judged by event, not by headline: every report is assessed from its own
words, grouped with other publishers' coverage of the same event, and only events
that matter, really happened and have not been reported to the reader before may
interrupt. See [docs/NEWS_QUALITY.md](docs/NEWS_QUALITY.md).

Topics that matter less by their consequences than by what they stand for are
collected from public hot lists at home and abroad and shown separately
([docs/SOCIAL_TOPICS.md](docs/SOCIAL_TOPICS.md)). Models help with judgement,
grouping and selection, chosen on a console page from what the gateway offers;
nothing stops when none answers ([docs/AI_MODELS.md](docs/AI_MODELS.md)).

Sources are news feeds, public index pages, central banks and ministries, hot lists,
market prices and the server itself. Commercial publishers are kept to title, excerpt and
original link; only public first-party documents are stored as text.

## What it does

- **Notifies** in short plain Chinese: what happened, why it matters, who reports it, and
  whether it is proven. A story is told once, and again only when it really changes.
- **Keeps quiet at night** except for what is worth waking up for, and names the rest once
  in the morning.
- **Writes a digest** every evening that can be read on the phone from start to end.
- **Forecasts the weather** from ten models corrected by local readings, and warns ahead
  ([docs/WEATHER.md](docs/WEATHER.md)).
- **Reminds**, from one line such as “每周一 9 点 交周报”, until told that it was received.
- **Watches itself**: silent sources, a failing backup, an expiring certificate, an outage
  of its own.

## Reliability

- Reports, incidents and notifications are committed in one SQLite transaction; messages
  wait in an outbox with leases and survive an outage of any length while they are of use.
- The first read of a source is a baseline and never floods old news.
- Everything works without a model, with less judgement, and catches up afterwards.
- A failing part does not stop the others, and says so.
- Verified daily backups, immutable releases, rehearsed upgrade and rollback.

## Console

A React client served by a loopback-only process behind a TLS proxy. It opens on what
matters today, shows every event with its reports and timeline, every message ever sent,
weather, reminders and the hot topics, and keeps sources, rules, models, users and the state
of the system under maintenance. Configuration is versioned and can be rolled back. Node is
needed to build it, not to run it.

## Naming

- **EyeOfSauron** is the product and whole system; **EOS** is its short name.
- **Argus** is the core watcher engine, Python package, CLI, daemon, and service
  namespace (`argus`, `argus.service`, and `argus-admin.service`).
- **eos-news**, **eos-weather**, **eos-reminders**, **eos-system** are the default
  notification topics; routes and subscriptions are managed in the admin UI.

## Local development

Python runtime dependencies are declared in `pyproject.toml`; password hashing
uses `argon2-cffi`.

```bash
cd /home/joker/services/eyeofsauron
scripts/ci/check.sh backend
scripts/ci/check.sh frontend
```

These are the same core checks used by GitHub Actions. The backend uses Python's
built-in `unittest` runner; `pytest` is intentionally not required. The scripts
prefer the repository `.venv` when present. Dependency installation and online
vulnerability audits remain explicit CI setup steps rather than hidden test
network access.

Start with [docs/README.md](docs/README.md). What the owner asked for and how far it is
met stands in [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md); read it before changing a feature.

## License

EyeOfSauron, including the Argus engine and administration UI, is licensed under
the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE) for project attribution
and [THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES) for bundled dependency licenses.
Third-party code and monitored content retain their own licenses and terms.

This change applies from the Apache-2.0 licensing commit onward. Snapshots
previously published under MIT, including tag `v0.7.0`, retain their original
MIT grants; historical tags and release artifacts are not relicensed.
