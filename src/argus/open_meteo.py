"""Bounded Open-Meteo adapter: many models in one request, with their recent past."""

from __future__ import annotations

import json
import math
import re
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from .weather import AirQuality, WeatherSubscription, aqi_category
from .weather_blend import ForecastMember, MemberHour


_FORECAST_ORIGIN = "https://api.open-meteo.com"
_GEOCODE_ORIGIN = "https://geocoding-api.open-meteo.com"
_MAX_BODY = 1_500_000
# Place lookups are answered while somebody waits in front of the page.
LOOKUP_TIMEOUT = 5
# Independent global models. The first is the finest one with open data; the
# regional ones a provider blends in are included in its "seamless" name.
MODELS = ("ecmwf_ifs", "ecmwf_ifs025", "ecmwf_aifs025_single", "icon_seamless", "ukmo_seamless",
          "cma_grapes_global", "gem_seamless", "jma_seamless", "meteofrance_seamless", "gfs_seamless")
MINIMUM_MODELS = 3
# Past days are compared with station readings to remove each model's error.
PAST_DAYS = 30
FORECAST_DAYS = 8
_VARIABLES = ("temperature_2m", "precipitation", "wind_gusts_10m", "weather_code")
_LIMITS = {"temperature_2m": (-90.0, 65.0), "precipitation": (0.0, 500.0),
           "wind_gusts_10m": (0.0, 400.0), "weather_code": (0.0, 99.0)}
_LOCAL_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")


class WeatherProviderError(RuntimeError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request: Any, fp: Any, code: int, msg: str,
                         headers: Any, newurl: str) -> None:
        raise WeatherProviderError("weather provider redirect is not allowed")


def _number(value: Any) -> float | None:
    if type(value) not in (int, float):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _request_json(origin: str, path: str, params: Mapping[str, str], *, timeout: float = 20) -> dict[str, Any]:
    url = origin + path + "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers={"User-Agent": "EyeOfSauron (+personal weather alerts)",
                                                   "Accept": "application/json"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout) as response:
            if response.status != 200:
                raise WeatherProviderError(f"weather provider returned HTTP {response.status}")
            if not response.headers.get("Content-Type", "").lower().startswith("application/json"):
                raise WeatherProviderError("weather provider returned non-JSON content")
            body = response.read(_MAX_BODY + 1)
            if len(body) > _MAX_BODY:
                raise WeatherProviderError("weather provider response is too large")
        value = json.loads(body)
    except (OSError, ValueError) as exc:
        raise WeatherProviderError(f"weather provider request failed: {type(exc).__name__}") from exc
    if not isinstance(value, dict) or value.get("error"):
        raise WeatherProviderError("weather provider returned an invalid response")
    return value


def _bounded(variable: str, value: Any) -> float | None:
    number = _number(value)
    if number is None:
        return None
    low, high = _LIMITS[variable]
    return number if low <= number <= high else None


def _local_epoch(value: Any, zone: ZoneInfo) -> int:
    if not isinstance(value, str) or not _LOCAL_TIME.fullmatch(value):
        raise WeatherProviderError("weather provider hourly time is invalid")
    try:
        return int(datetime.fromisoformat(value).replace(tzinfo=zone).timestamp())
    except ValueError as exc:
        raise WeatherProviderError("weather provider hourly time is invalid") from exc


class OpenMeteoProvider:
    def resolve_timezone(self, latitude: float, longitude: float) -> str:
        if (not math.isfinite(latitude) or not math.isfinite(longitude)
                or not -90 <= latitude <= 90 or not -180 <= longitude <= 180):
            raise ValueError("latitude or longitude is invalid")
        payload = _request_json(_FORECAST_ORIGIN, "/v1/forecast", {
            "latitude": f"{latitude:.6f}",
            "longitude": f"{longitude:.6f}",
            "timezone": "auto",
            "current": "temperature_2m",
            "forecast_days": "1",
        }, timeout=LOOKUP_TIMEOUT)
        timezone = payload.get("timezone")
        if not isinstance(timezone, str) or not 1 <= len(timezone) <= 80:
            raise WeatherProviderError("weather provider timezone is missing")
        try:
            ZoneInfo(timezone)
        except (ValueError, KeyError) as exc:
            raise WeatherProviderError("weather provider timezone is invalid") from exc
        return timezone

    def fetch_members(self, subscription: WeatherSubscription) -> tuple[ForecastMember, ...]:
        """Every model's last month and next week for one place, in one request."""
        payload = _request_json(_FORECAST_ORIGIN, "/v1/forecast", {
            "latitude": f"{subscription.latitude:.4f}", "longitude": f"{subscription.longitude:.4f}",
            "timezone": subscription.timezone, "past_days": str(PAST_DAYS), "forecast_days": str(FORECAST_DAYS),
            "models": ",".join(MODELS), "hourly": ",".join(_VARIABLES),
        })
        hourly = payload.get("hourly")
        raw_times = hourly.get("time") if isinstance(hourly, dict) else None
        if not isinstance(hourly, dict) or not isinstance(raw_times, list) or not 24 <= len(raw_times) <= 24 * 60:
            raise WeatherProviderError("weather provider hourly times are invalid")
        zone = subscription.zone
        times = [_local_epoch(value, zone) for value in raw_times]

        def following(column: list[Any]) -> list[Any]:
            """Rain and gusts are published for the preceding hour; move them to where that hour begins."""
            return [*column[1:], None]
        members = []
        for model in MODELS:
            columns = []
            for variable in _VARIABLES:
                column = hourly.get(f"{variable}_{model}")
                column = column if isinstance(column, list) and len(column) == len(times) else [None] * len(times)
                columns.append(following(column) if variable in ("precipitation", "wind_gusts_10m") else column)
            hours = tuple(
                MemberHour(at, _bounded("temperature_2m", temperature), _bounded("precipitation", rain),
                           _bounded("wind_gusts_10m", gust),
                           code if type(code) is int and 0 <= code <= 99 else None)
                for at, temperature, rain, gust, code in zip(times, *columns)
                if _number(temperature) is not None or _number(rain) is not None)
            if hours:
                members.append(ForecastMember(model, hours))
        if len(members) < MINIMUM_MODELS:
            raise WeatherProviderError(f"weather provider returned only {len(members)} usable models")
        return tuple(members)

    def fetch_air_quality(self, subscription: WeatherSubscription) -> AirQuality:
        """A 40 km model estimate, used only where no station-based source exists."""
        payload = _request_json("https://air-quality-api.open-meteo.com", "/v1/air-quality", {
            "latitude": f"{subscription.latitude:.4f}", "longitude": f"{subscription.longitude:.4f}",
            "timezone": subscription.timezone, "forecast_days": "1", "current": "pm10,pm2_5,us_aqi",
        })
        current = payload.get("current")
        aqi = _number(current.get("us_aqi")) if isinstance(current, dict) else None
        if not isinstance(current, dict) or aqi is None or not 0 <= aqi <= 2000:
            raise WeatherProviderError("air quality values are missing")
        return AirQuality(
            observed_at=_local_epoch(current.get("time"), subscription.zone), aqi=round(aqi),
            category=aqi_category(round(aqi)), pm2_5=_number(current.get("pm2_5")), pm10=_number(current.get("pm10")),
            scale="us", source="Open-Meteo")

    def search_places(self, query: str) -> list[dict[str, Any]]:
        if not 2 <= len(query.strip()) <= 80:
            raise WeatherProviderError("place search must contain 2 to 80 characters")
        payload = _request_json(_GEOCODE_ORIGIN, "/v1/search", {
            "name": query.strip(), "count": "8", "language": "zh", "format": "json",
        }, timeout=LOOKUP_TIMEOUT)
        results = payload.get("results", [])
        if not isinstance(results, list):
            raise WeatherProviderError("place search returned invalid results")
        places = []
        for item in results[:8]:
            if not isinstance(item, dict):
                continue
            lat, lon = _number(item.get("latitude")), _number(item.get("longitude"))
            if (lat is None or lon is None or not -90 <= lat <= 90 or not -180 <= lon <= 180
                    or not isinstance(item.get("name"), str)):
                continue
            # The last part names the place in every message.
            parts = [str(item[key]) for key in ("country", "admin1", "name") if item.get(key)]
            places.append({"label": " · ".join(dict.fromkeys(parts[1:] if parts[0] == "中国" else parts)),
                           "latitude": lat, "longitude": lon,
                           "timezone": str(item.get("timezone") or "UTC")})
        return places
