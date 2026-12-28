"""QWeather JWT adapter: readings, forecasts, minute rain, air quality and relayed official alerts."""

from __future__ import annotations

import base64
import gzip
import io
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from .places import PlaceLookupError, PlaceResolution
from .weather import (
    AirHour, AirQuality, CurrentWeather, NowcastSlot, OfficialWeatherAlert, ProviderDay,
    WeatherNowcast, WeatherSubscription, validate_nowcast,
)
from .weather_blend import ForecastMember, MemberHour


_HOST = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)*\.qweatherapi\.com$")
_ID = re.compile(r"^[A-Z0-9]{10}$")
_MAX_BODY = 512_000


class QWeatherError(RuntimeError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request: Any, fp: Any, code: int, msg: str,
                         headers: Any, newurl: str) -> None:
        raise QWeatherError("QWeather redirect is not allowed")


def _timestamp(value: Any) -> int:
    if not isinstance(value, str):
        raise QWeatherError("QWeather timestamp is missing")
    try:
        instant = datetime.fromisoformat(value)
    except ValueError as exc:
        raise QWeatherError("QWeather timestamp is invalid") from exc
    if instant.tzinfo is None:
        raise QWeatherError("QWeather timestamp has no timezone")
    return int(instant.timestamp())


def _text(value: Any, limit: int = 200) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _number(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise QWeatherError("QWeather precipitation is invalid") from exc
    if not math.isfinite(number) or not 0 <= number <= 100:
        raise QWeatherError("QWeather precipitation is out of range")
    return number


def _decimal(value: Any, low: float, high: float) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and low <= number <= high else None


def _weather_code(icon: Any) -> int | None:
    """Map QWeather icon families to the WMO-like codes used by the console."""
    if not isinstance(icon, str) or not icon.isdigit():
        return None
    code = int(icon)
    if code in {100, 150}:
        return 0
    if code in {104, 154}:
        return 3
    if 101 <= code <= 103 or 151 <= code <= 153:
        return 2
    if code in {302, 303, 304}:
        return 95
    if code in {306, 314}:
        return 63
    if code in {301, 307, 308, 310, 311, 312, 315, 316, 317, 318, 351}:
        return 65
    if code in {404, 405, 406, 456}:
        return 68
    if 300 <= code <= 399:
        return 61
    if code in {401, 408}:
        return 73
    if code in {402, 403, 409, 410}:
        return 75
    if 400 <= code <= 499:
        return 71
    if code in {500, 501, 509, 510, 514, 515}:
        return 45
    return 3 if 502 <= code <= 513 else None


def _clock(value: Any) -> str | None:
    text = _text(value, 5)
    return text if re.fullmatch(r"[0-2]\d:[0-5]\d", text) else None


def _location(subscription: WeatherSubscription) -> str:
    return urllib.parse.quote(f"{subscription.longitude:.2f},{subscription.latitude:.2f}")


def _air_index(value: Any) -> tuple[int, str, str]:
    for item in value if isinstance(value, list) else []:
        if isinstance(item, dict) and item.get("code") == "cn-mee":
            aqi = _decimal(item.get("aqi"), 0, 500)
            pollutant = item.get("primaryPollutant")
            if aqi is not None:
                return round(aqi), _text(item.get("category"), 20), (
                    _text(pollutant.get("name"), 20) if isinstance(pollutant, dict) else "")
    raise QWeatherError("QWeather air quality has no Chinese index")


def _b64(data: bytes) -> bytes:
    return base64.urlsafe_b64encode(data).rstrip(b"=")


class QWeatherProvider:
    def __init__(self, host: str, developer_id: str, project_id: str,
                 credential_id: str, private_key_file: str) -> None:
        if not _HOST.fullmatch(host) or any(not _ID.fullmatch(value) for value in
                                        (developer_id, project_id, credential_id)):
            raise QWeatherError("QWeather host or JWT identifiers are invalid")
        key_path = Path(private_key_file)
        if not key_path.is_absolute() or key_path.is_symlink() or not key_path.is_file():
            raise QWeatherError("QWeather private-key path is invalid")
        if key_path.stat().st_mode & 0o007 or key_path.stat().st_mode & 0o030:
            raise QWeatherError("QWeather private-key permissions must not allow public or group writes")
        key = load_pem_private_key(key_path.read_bytes(), password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise QWeatherError("QWeather private key must be Ed25519")
        self.host = host
        self.developer_id = developer_id
        self.project_id = project_id
        self.credential_id = credential_id
        self.key = key
        self.opener = urllib.request.build_opener(_NoRedirect)

    @classmethod
    def from_environment(cls) -> QWeatherProvider | None:
        names = ("QWEATHER_API_HOST", "QWEATHER_DEVELOPER_ID", "QWEATHER_PROJECT_ID",
                 "QWEATHER_CREDENTIAL_ID", "QWEATHER_PRIVATE_KEY_FILE")
        values = tuple(os.environ.get(name, "") for name in names)
        if not any(values):
            return None
        if not all(values):
            raise QWeatherError("QWeather JWT configuration is incomplete")
        return cls(*values)

    def _token(self) -> str:
        now = int(time.time())
        header = _b64(json.dumps({"alg": "EdDSA", "kid": self.credential_id},
                                 separators=(",", ":")).encode())
        payload = _b64(json.dumps({"iss": self.developer_id, "sub": self.project_id,
                                  "iat": now, "exp": now + 900}, separators=(",", ":")).encode())
        signing_input = header + b"." + payload
        return (signing_input + b"." + _b64(self.key.sign(signing_input))).decode("ascii")

    def _request(self, path: str, *, timeout: float = 12) -> dict[str, Any]:
        request = urllib.request.Request(
            f"https://{self.host}{path}",
            headers={"Authorization": "Bearer " + self._token(), "Accept": "application/json",
                     "Accept-Encoding": "gzip", "User-Agent": "EyeOfSauron"},
        )
        try:
            with self.opener.open(request, timeout=timeout) as response:
                if response.status != 200 or not response.headers.get("Content-Type", "").lower().startswith("application/json"):
                    raise QWeatherError("QWeather returned an invalid HTTP response")
                raw = response.read(_MAX_BODY + 1)
                if len(raw) > _MAX_BODY:
                    raise QWeatherError("QWeather response is too large")
                if response.headers.get("Content-Encoding", "").lower() == "gzip":
                    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                        raw = stream.read(_MAX_BODY + 1)
                    if len(raw) > _MAX_BODY:
                        raise QWeatherError("QWeather decompressed response is too large")
                result = json.loads(raw)
        except urllib.error.HTTPError as exc:
            raise QWeatherError(f"QWeather returned HTTP {exc.code}") from exc
        except (OSError, ValueError) as exc:
            raise QWeatherError(f"QWeather request failed: {type(exc).__name__}") from exc
        if not isinstance(result, dict):
            raise QWeatherError("QWeather returned an invalid payload")
        code = result.get("code", "200")
        if code != "200":
            if isinstance(code, str) and re.fullmatch(r"\d{3}", code):
                raise QWeatherError(f"QWeather returned provider status {code}")
            raise QWeatherError("QWeather returned an invalid payload")
        return result

    def resolve_place(self, latitude: float, longitude: float) -> PlaceResolution:
        if (not math.isfinite(latitude) or not math.isfinite(longitude)
                or not -90 <= latitude <= 90 or not -180 <= longitude <= 180):
            raise ValueError("invalid coordinates")
        query = urllib.parse.urlencode({
            "location": f"{longitude:.6f},{latitude:.6f}", "lang": "zh", "number": "1",
        })
        try:
            payload = self._request("/geo/v2/city/lookup?" + query, timeout=5)
            locations = payload.get("location")
            item = locations[0] if isinstance(locations, list) and locations else None
            if not isinstance(item, dict):
                raise PlaceLookupError("place lookup returned no region")
            name, timezone = _text(item.get("name"), 80), _text(item.get("tz"), 80)
            if not name or not timezone:
                raise PlaceLookupError("place lookup returned an incomplete region")
            ZoneInfo(timezone)
            parts = [_text(item.get(key), 80) for key in ("country", "adm1", "name")]
            if parts[0] == "中国":
                parts = parts[1:]
            label = " · ".join(dict.fromkeys(part for part in parts if part))
            if len(label) > 100:
                raise PlaceLookupError("place name is too long")
            return PlaceResolution(label, timezone, "QWeather", "administrative")
        except (QWeatherError, ValueError, KeyError) as exc:
            raise PlaceLookupError("QWeather place lookup failed") from exc

    def fetch_minutely(self, subscription: WeatherSubscription) -> WeatherNowcast:
        payload = self._request(f"/v7/minutely/5m?location={_location(subscription)}")
        values = payload.get("minutely")
        if not isinstance(values, list) or not 1 <= len(values) <= 48:
            raise QWeatherError("QWeather minutely series is missing")
        slots = []
        for item in values:
            if not isinstance(item, dict) or item.get("type") not in {"rain", "snow"}:
                raise QWeatherError("QWeather minutely item is invalid")
            slots.append(NowcastSlot(_timestamp(item.get("fxTime")),
                                     _number(item.get("precip")), item["type"]))
        if any(right.at <= left.at for left, right in zip(slots, slots[1:])):
            raise QWeatherError("QWeather minutely times are unordered")
        issued_at = _timestamp(payload.get("updateTime"))
        now = int(time.time())
        if not now - 1800 <= issued_at <= now + 900 or slots[-1].at < now + 1800:
            raise QWeatherError("QWeather minutely forecast is stale")
        result = WeatherNowcast(issued_at=issued_at, slots=tuple(slots))
        validate_nowcast(result, now)
        return result

    def fetch_current(self, subscription: WeatherSubscription) -> CurrentWeather:
        """The latest reading; for Chinese places it follows the district's national station."""
        payload = self._request(f"/v7/weather/now?location={_location(subscription)}")
        value = payload.get("now")
        temperature = _decimal(value.get("temp"), -90, 65) if isinstance(value, dict) else None
        if not isinstance(value, dict) or temperature is None:
            raise QWeatherError("QWeather current weather is incomplete")
        observed_at = _timestamp(value.get("obsTime"))
        now = int(time.time())
        if not now - 7200 <= observed_at <= now + 900:
            raise QWeatherError("QWeather current weather is stale")
        return CurrentWeather(
            observed_at=observed_at, temperature=temperature, text=_text(value.get("text"), 20),
            precipitation=_decimal(value.get("precip"), 0, 500), humidity=_decimal(value.get("humidity"), 0, 100),
            wind_speed=_decimal(value.get("windSpeed"), 0, 400), wind_direction=_decimal(value.get("wind360"), 0, 360),
            feels_like=_decimal(value.get("feelsLike"), -100, 80), visibility=_decimal(value.get("vis"), 0, 200))

    def resolve_station(self, subscription: WeatherSubscription) -> str:
        payload = self._request(f"/geo/v2/city/lookup?location={_location(subscription)}&lang=zh&number=1")
        locations = payload.get("location")
        item = locations[0] if isinstance(locations, list) and locations else None
        identifier = _text(item.get("id"), 20) if isinstance(item, dict) else ""
        if not re.fullmatch(r"[0-9A-Z]{4,20}", identifier):
            raise QWeatherError("QWeather returned no station for this place")
        return identifier

    def fetch_history(self, subscription: WeatherSubscription, station: str, day: date) -> tuple[CurrentWeather, ...]:
        """One past day of hourly readings; the service keeps the last ten days."""
        payload = self._request(f"/v7/historical/weather?location={station}&date={day:%Y%m%d}")
        rows = payload.get("weatherHourly")
        if not isinstance(rows, list) or not 1 <= len(rows) <= 48:
            raise QWeatherError("QWeather history is missing")
        result = []
        for row in rows:
            temperature = _decimal(row.get("temp"), -90, 65) if isinstance(row, dict) else None
            if temperature is None:
                continue
            result.append(CurrentWeather(
                observed_at=_timestamp(row.get("time")), temperature=temperature, text=_text(row.get("text"), 20),
                precipitation=_decimal(row.get("precip"), 0, 500), humidity=_decimal(row.get("humidity"), 0, 100),
                wind_speed=_decimal(row.get("windSpeed"), 0, 400),
                wind_direction=_decimal(row.get("wind360"), 0, 360)))
        return tuple(result)

    def fetch_hourly(self, subscription: WeatherSubscription) -> ForecastMember:
        """Three days of hourly forecast, already fitted to the local station by the provider."""
        payload = self._request(f"/v7/weather/72h?location={_location(subscription)}")
        values = payload.get("hourly")
        if not isinstance(values, list) or not 24 <= len(values) <= 72:
            raise QWeatherError("QWeather hourly series is missing")
        hours = []
        for item in values:
            if not isinstance(item, dict):
                raise QWeatherError("QWeather hourly item is invalid")
            temperature, rain = _decimal(item.get("temp"), -90, 65), _decimal(item.get("precip"), 0, 500)
            if temperature is None or rain is None:
                raise QWeatherError("QWeather hourly item is incomplete")
            hours.append(MemberHour(_timestamp(item.get("fxTime")), temperature, rain, None,
                                    _weather_code(item.get("icon"))))
        if any(right.at - left.at != 3600 for left, right in zip(hours, hours[1:])):
            raise QWeatherError("QWeather hourly times are discontinuous")
        if not int(time.time()) - 7200 <= _timestamp(payload.get("updateTime")) <= int(time.time()) + 900:
            raise QWeatherError("QWeather hourly forecast is stale")
        return ForecastMember("qweather", tuple(hours))

    def fetch_daily(self, subscription: WeatherSubscription) -> tuple[ProviderDay, ...]:
        """A week of daily forecasts with sun and moon times, in one request."""
        payload = self._request(f"/v7/weather/7d?location={_location(subscription)}")
        values = payload.get("daily")
        if not isinstance(values, list) or not 3 <= len(values) <= 15:
            raise QWeatherError("QWeather daily series is missing")
        days = []
        for item in values:
            if not isinstance(item, dict):
                raise QWeatherError("QWeather daily item is invalid")
            low, high = _decimal(item.get("tempMin"), -90, 65), _decimal(item.get("tempMax"), -90, 65)
            if low is None or high is None or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", _text(item.get("fxDate"), 10)):
                raise QWeatherError("QWeather daily item is incomplete")
            days.append(ProviderDay(
                date=item["fxDate"], low=low, high=high, precipitation=_decimal(item.get("precip"), 0, 1000),
                text_day=_text(item.get("textDay"), 20), text_night=_text(item.get("textNight"), 20),
                uv_index=_decimal(item.get("uvIndex"), 0, 30), sunrise=_clock(item.get("sunrise")),
                sunset=_clock(item.get("sunset")), moonrise=_clock(item.get("moonrise")),
                moonset=_clock(item.get("moonset")), moon_phase=_text(item.get("moonPhase"), 20) or None))
        return tuple(days)

    def fetch_air_quality(self, subscription: WeatherSubscription) -> AirQuality:
        """Current air quality on the Chinese scale, from the provider's station network."""
        place = f"{subscription.latitude:.2f}/{subscription.longitude:.2f}"
        payload = self._request(f"/airquality/v1/current/{place}")
        aqi, category, pollutant = _air_index(payload.get("indexes"))
        concentrations: dict[str, float | None] = {}
        for item in payload.get("pollutants") or []:
            if isinstance(item, dict) and isinstance(item.get("concentration"), dict):
                concentrations[_text(item.get("code"), 10)] = _decimal(item["concentration"].get("value"), 0, 5000)
        return AirQuality(observed_at=int(time.time()), aqi=aqi, category=category, pollutant=pollutant,
                          pm2_5=concentrations.get("pm2p5"), pm10=concentrations.get("pm10"),
                          hours=self._air_hours(place))

    def _air_hours(self, place: str) -> tuple[AirHour, ...]:
        hours = []
        try:
            for item in self._request(f"/airquality/v1/hourly/{place}").get("hours") or []:
                aqi, category, _ = _air_index(item.get("indexes"))
                hours.append(AirHour(_timestamp(item.get("forecastTime")), aqi, category))
        except (QWeatherError, AttributeError):
            return ()  # The forecast is an extra; the current reading stands without it.
        return tuple(hours[:48])

    def fetch_alerts(self, subscription: WeatherSubscription) -> tuple[OfficialWeatherAlert, ...]:
        payload = self._request(
            f"/weatheralert/v1/current/{subscription.latitude:.2f}/{subscription.longitude:.2f}"
        )
        values = payload.get("alerts")
        if not isinstance(values, list) or len(values) > 100:
            raise QWeatherError("QWeather alert list is invalid")
        alerts, broken = [], None
        for item in values:
            # One unreadable warning must not hide the others.
            try:
                alerts.append(self._alert(item))
            except QWeatherError as exc:
                broken = exc
        if broken is not None and not alerts:
            raise broken
        return tuple(alerts)

    @staticmethod
    def _alert(item: Any) -> OfficialWeatherAlert:
        if not isinstance(item, dict) or not _text(item.get("id"), 128):
            raise QWeatherError("QWeather alert item is invalid")
        message_type = item.get("messageType") or {}
        event_type = item.get("eventType") or {}
        color = item.get("color") or {}
        if not isinstance(message_type, dict) or not isinstance(event_type, dict) or not isinstance(color, dict):
            raise QWeatherError("QWeather alert details are invalid")
        if message_type.get("code") not in {"alert", "update", "cancel"}:
            raise QWeatherError("QWeather alert message type is invalid")
        supersedes = message_type.get("supersedes") or []
        if not isinstance(supersedes, list) or not all(isinstance(value, str) for value in supersedes):
            raise QWeatherError("QWeather supersedes list is invalid")
        issued_at = _timestamp(item.get("issuedTime"))
        return OfficialWeatherAlert(
            alert_id=_text(item["id"], 128), issued_at=issued_at,
            # Without an end it is taken to last a day; a warning is never dropped for that.
            expires_at=_timestamp(item["expireTime"]) if item.get("expireTime") else issued_at + 86400,
            message_type=_text(message_type.get("code"), 16),
            supersedes=tuple(value[:128] for value in supersedes[:20]),
            severity=_text(item.get("severity"), 16), color=_text(color.get("code"), 16),
            kind=_text(event_type.get("name"), 80), headline=_text(item.get("headline"), 200),
            description=_text(item.get("description"), 1200),
            sender=_text(item.get("senderName"), 100),
            instruction=_text(item.get("instruction"), 1000),
        )
