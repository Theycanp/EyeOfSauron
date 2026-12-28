# Local weather

One subscribed place gets a corrected local forecast, a morning message, and
messages about rain, snow, sharp temperature drops, wind, heat, haze and official
warnings. This page describes 0.32.0, where the module was rewritten. Why the
rules are what they are is in
[evidence/2026-12-28-weather.md](evidence/2026-12-28-weather.md).

## Design in one page

| Step | Module | What it does |
|---|---|---|
| Collect | `weather_engine.py`, `open_meteo.py`, `qweather.py` | One loop; every channel has its own interval, daily budget and quick retry |
| Combine | `weather_blend.py` | Ten global models, each corrected by its own recent local error, weighted by recent skill |
| Judge | `weather_rules.py` | Pure functions: which days hold something notable, and whether to say it now |
| Write | `weather_report.py` | Morning message and the page snapshot |
| Keep | `sqlite_weather.py` | Place, settings, hourly readings, forecasts on record, sent messages and their outcome |

No AI model is used. Forecast and rules are deterministic and replayable.

**A day runs from 06:00 to 06:00.** The owner decided this on 2026-09-30: the night
belongs to the day before it, in messages, in the chart, in “tomorrow” and in the
record of what came true. `weather_blend.weather_date` is the only place that knows
it. Version 0.32.0 used calendar days by mistake; 0.33.0 restored the decision.

## Forecast

`GET /v1/forecast` returns, in one request, 30 past and 8 coming days from ten
models: ECMWF HRES, ECMWF 0.25°, ECMWF AIFS, ICON, UKMO, CMA GRAPES, GEM, JMA,
Météo-France and GFS. At least three must be usable, otherwise the poll failed.
QWeather's 72-hour forecast joins as an eleventh member and is the fallback when
Open-Meteo is away.

1. **Correction.** For each model, the mean difference between its daily lows and
   highs and the measured ones over the last 30 days is removed. A short history
   is pulled towards no correction; under four days none is applied.
2. **Weights.** Members are averaged with the inverse square of their remaining
   error. QWeather returns no past days, so it is judged by its forecasts on
   record and counts as a typical member until it has four.
3. **Range.** Models peak at different hours, which would flatten the averaged
   day; the hourly curve is stretched back to the averaged low and high.
4. **Now.** The difference to the present reading is added and fades over six hours.
5. **Rain.** The share of models with at least 0.3 mm is the probability. Shown
   chances are scaled by 0.87, the observed frequency. At 1.5 °C or below it is
   snow, up to 3 °C sleet.
6. **Gusts.** Grid models understate station gusts; each is multiplied by a fixed
   factor (1.13 to 1.35) measured on the Beijing plain.

The page shows one day as a line from 06:00 to 06:00 with faint lines for its low and
high, rain drawn by strength with a label, and the hours of any of the next seven days
on tapping it. The morning message also names humidity, UV, sun, moon and moon phase.

Readings come from QWeather's current weather. Around Beijing it follows the
district's national station. They are stored
hourly for 400 days. For a new place or after an outage the last ten days are
fetched once from the provider's history.

## Messages

| Message | When | Priority |
|---|---|---|
| Morning | At the set time (07:00). Low, high and sky in the title, official warnings in force, today's hazards, the present reading, air, the next three days | 3, or 4 with a serious hazard |
| Evening | At the set time (20:30), only when tomorrow has rain, snow, a drop, wind, heat or haze, or tonight rain or snow not told yet; after a start it waits up to ten minutes for the models | 3, or 4 |
| Early | Serious weather one to three days ahead, as soon as two forecasts 25 minutes apart agree | 4 |
| Today | The forecast for today changed from what was said in the morning | 3 to 5 |
| Rain or snow about to start | Within an hour: when, how strong, how long. Once per spell, again if it turns heavy or into a downpour, with the time of that | 3; 4 for snow or heavy rain |
| Official warning | New ones, upgrades, downgrades and the end. The same warning from city and district is told once | blue 3, yellow 4, orange and red 5; ends 2 |

| Hazard | Mentioned or told (level 1) | Told early (level 2) | Severe (level 3) |
|---|---|---|---|
| Rain | 60 % of the models | upper quartile 20 mm, mean 10 mm | 45 mm / 25 mm |
| Snow | 45 % of the models | the same and 1 mm of water | 8 mm |
| Colder than the day before | set threshold (6 °C) less 1; more for distant days; or 3 above it over two days | threshold + 1.5 | 12 °C |
| Gusts | 50 km/h | 60 km/h | 89 km/h |
| Heat | 35 °C | 37 °C | 40 °C |
| Air (Chinese AQI, third-worst hour) | above 150 | above 200 | above 300 |

- What was told is remembered per kind and day. A front that slips into the next day is
  the same event; one that comes a day early, or a higher level, is a new one. Heat, haze
  or wind that goes on is not repeated, nor is one snowfall across six in the morning.
- The hours after midnight belong to the evening before and carry their date: “明天夜里有雨，
  30 日凌晨 1–5 点”. A day too dry for any single wet hour names the hours with most of it.
- “有” needs about three chances in four for rain and 60 % for snow, else it is “可能有”. Title
  and text name the same grade. Fewer than three forecasts give no probability.
- One degree more on the same day is no message; light snow the radar does not see is.
- Early announcements due at the time of the morning message are part of it.
- There is no message that announced weather is off again. In five replayed months it was
  sent twice and was wrong twice; the next morning and evening messages show the change.
- An official warning the user was told replaces our own messages about the same kind of
  weather, if it is at least as serious. Lightning does not stand for a rainstorm.
- Before the morning message only severe weather of the day itself is told.
- Messages about tomorrow and later wait for the morning (23:00–07:00); nothing is lost by it. Everything else rings at night as by day.
- Silent nights are one switch for all of EOS (`sqlite_preferences.py`), **off** until the owner turns it on. Then same-day messages wait, light rain and blue
  warnings arrive without sound, heavy rain, snow and yellow or higher warnings ring.
- A weak radar echo that fewer than a quarter of the models support is ignored.
- Disappearance from the list of warnings is not a cancellation.
- Switching “天气提醒” off leaves only the morning message.

## Sources and request limits

| Provider / channel | Interval | Requests per UTC day |
|---|---|---|
| Open-Meteo `forecast` | 30 min | 96 |
| Open-Meteo `air_quality` | 60 min, only without a QWeather value | 48 |
| QWeather `current` | 10 min | 200 |
| QWeather `minutely` | 5 min | 400 |
| QWeather `alerts` | 5 min | 400 |
| QWeather `hourly` | 60 min | 48 |
| QWeather `daily` (with sun, moon, UV) | 3 h | 24 |
| QWeather `air_quality` (2 requests) | 60 min | 60 |
| QWeather `history` | 12 h, only for missing days | 40 |

Normal use is about 800 QWeather requests a day, 24,000 a month; the provider's
free allowance was 50,000 a month when checked on 2026-12-28, then CNY 0.0007 each.
Open-Meteo's free non-commercial limit is 10,000 weighted calls a day; this uses
under 1,000. Limits, intervals and switches are on the page under “数据来源与请求上限”
and apply without a restart. A refused request is not an outage.

Failures are retried after 30 s, 1, 2, 4 … minutes up to the normal interval. Polls
avoid the first 90 seconds of an hour, when a third of the failures happened. Three
hours without a forecast or without official warnings cause one system message, and
one more when they are back.

Sunrise, sunset and solar noon are computed locally (`solar.py`).

Not used: scraping of the national weather service's pages (reuse is restricted),
and Open-Meteo's `dust` variable (Saharan dust). Sandstorms are covered by official
warnings only.

Credentials: `/etc/argus/qweather.env` with `QWEATHER_API_HOST`,
`QWEATHER_DEVELOPER_ID`, `QWEATHER_PROJECT_ID`, `QWEATHER_CREDENTIAL_ID` and
`QWEATHER_PRIVATE_KEY_FILE` (Ed25519 PEM under `/etc/argus`, no public or group
write). Tokens live 15 minutes and travel only in the Authorization header. No
credential is returned by the API or written to logs. Without this file the module
works on Open-Meteo alone: no readings, correction, minute rain or official warnings.

## Checking itself

At 20:00 local time the forecasts for the next three days are put on record: ours,
QWeather's and a single uncorrected model. The page compares them with the readings
of the last 30 days, and marks each rain, snow or cold message as come true or not.
Gust, heat and haze messages have no verdict: the readings contain no gusts.

`scripts/evaluation/replay_weather.py` repeats the two-year evaluation for any place
with an airport; run it before changing a threshold.

## API

- `GET /api/weather`: place, settings, snapshot, channel health, accuracy, recent
  messages, warnings in force. Any signed-in user.
- `POST /api/weather`: place, morning time and switches. `POST /api/weather/settings`:
  evening time, minute rain, quiet hours, temperature drop. Both need
  `settings:write`, same origin, CSRF token and the current revision, and are audited.
- `GET /api/weather/providers`, `POST /api/weather/providers/{provider}/{kind}`.
- `GET /api/weather/places`, `/place-resolution` (`settings:write`): user-initiated
  search and naming. QWeather GeoAPI names the district; its city-centre coordinates
  never replace the pin. Both share 60 uncached lookups an hour, answer within five
  seconds per provider and are cached for 24 hours. Without
  QWeather the user names the place.

Moving the place deletes readings, forecasts on record and message history, because
they belong to the old place, and fetches everything again within seconds.

## Data and rollback

Schema 33 adds `weather_alert_settings`, `weather_channels`, `weather_observations`,
`weather_forecast_log` and `weather_notices`, extends the channel list of
`weather_provider_policy` (an operator's “off” is kept, intervals and budgets are
reset to the table above) and drops four tables that only cached the last reply.
Warnings already announced are carried over.

To return to 0.31.1, stop both services, take a backup and run
`scripts/operations/downgrade_weather_schema.py --database … --lock … --apply`.
The place, its schedule and all sent notifications stay.

## Limits

- Local summer thunderstorms cannot be announced a day ahead; of 26 days with 25 mm
  or more, fewer than half were called heavy the evening before. The minute forecast and
  official warnings are the defence.
- Thresholds were chosen on the same two years they are reported for; both years give
  similar results, but there is no untouched test period.
- Gust factors and the snow boundary were measured in Beijing.
- The minute-rain rules could only be checked on 19 autumn and winter alerts.
- One place. A second one needs its own state, not a second copy of the engine.

## Location Search Upgrade (Planned, Awaiting Key)

Research date: 2026-09-29. This is a deferred plan, not implemented or enabled.
The operator will obtain a Key later; do not purchase services, replace the map,
or change the active subscription as part of recording this plan.

Current search uses Open-Meteo's settlement-oriented geocoding API. A read-only
query for a university campus in
Chinese returned no results, while `Beijing` returned city results. The current
Leaflet/OpenStreetMap picker supports manual coordinates and QWeather
city/district naming, but does not provide detailed reverse geocoding.
Browser location requests currently allow a
ten-minute cached result and do not request high accuracy.

Prefer a Tencent proof of concept for personal use; keep Amap as an alternative.
Both document school/shop POI search and detailed address resolution, but neither
has been tested with a map Key for this project. Do not claim a coverage winner.

| Reviewed personal-developer allowance | Tencent | Amap |
| --- | --- | --- |
| Place search | 200/day | Search-category pool: 5,000/month |
| Input suggestions | 6,000/day | Shares the search-category pool |
| Forward/reverse geocoding | 6,000/day each | Basic-service pool: 150,000/month |
| Web map | Free for non-commercial use | Free quota subject to account terms |

Amap's reviewed terms specify one year of free monthly allowances from personal
verification. Tencent's reviewed page does not state that one-year limit;
neither snapshot guarantees permanent rights or an individual account's quota.
Verify current console limits, use eligibility, attribution, privacy, allowed
storage and use of place data with other weather providers before integration.
Use one provider's map and place results together unless cross-provider display
is explicitly permitted. Public Nominatim is not a drop-in autocomplete option:
its policy prohibits autocomplete and limits aggregate application traffic to
one request/second. Do not self-host a large POI database for this scope.

Implementation and acceptance:

1. Obtain the chosen provider's required browser-map and server API credentials
   as applicable. Keep secrets outside Git and admin responses; restrict browser
   credentials to the EOS origin and backend calls to authenticated users.
2. Test a campus, a shop, same-name places in different cities and an
   empty query result. Show candidate names, addresses and city context; never
   silently select the first match. Set explicit search/request limits.
3. Separate place search/reverse-geocoding adapters from `WeatherProvider`.
   Define coordinate-system metadata and a verified conversion path before
   mixing browser/OSM WGS84 with domestic-map GCJ-02. Preserve existing locations
   with explicit migration rules; do not guess their coordinate system.
4. Resolve map clicks to an address without snapping the user's pin to a nearby
   POI. Request fresh high-accuracy browser coordinates and show accuracy radius
   and timestamp for confirmation. A prior denial needs site-permission guidance,
   not a promise that the website can force another permission prompt. Never
   silently replace the chosen position with an IP-derived location.
5. Call place services only for user actions, with debouncing and allowed caching,
   not on weather polls. On quota exhaustion, timeout or blocked tiles, retain
   manual coordinates and the last saved location. Keep current RBAC, CSRF,
   revision checks and audit boundaries; do not add continuous location tracking.
6. Verify coordinate alignment, rapid-selection stale-response protection,
   save-triggered forecast refresh, failure states and secret redaction. Inspect
   actual desktop/mobile screenshots before PR. More precise place selection
   does not improve the forecast product's underlying spatial resolution.

Official references: [Tencent quotas and authorization](https://lbs.qq.com/quotaImprove),
[Tencent POI search](https://lbs.qq.com/service/webService/webServiceGuide/search/webServiceSearch),
[Tencent reverse geocoding](https://lbs.qq.com/service/webService/webServiceGuide/webServiceGcoder),
[Amap pricing](https://lbs.amap.com/upgrade),
[Amap terms](https://lbs.amap.com/home/terms/),
[Amap coordinate conversion](https://lbs.amap.com/api/webservice/guide/api/convert),
[Nominatim policy](https://operations.osmfoundation.org/policies/nominatim/).
