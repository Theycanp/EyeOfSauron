from __future__ import annotations

import base64
import gzip
import json
import tempfile
import unittest
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

from argus.qweather import QWeatherError, QWeatherProvider
from argus.places import PlaceLookupError
from argus.weather import WeatherSubscription


NOW = 1_790_000_000


def iso(at: int) -> str:
    return datetime.fromtimestamp(at, UTC).isoformat()


def clock():  # type: ignore[no-untyped-def]
    return patch("argus.qweather.time.time", return_value=NOW)


class QWeatherTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.key = Ed25519PrivateKey.generate()
        path = Path(self.temp.name) / "private.pem"
        path.write_bytes(self.key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
        path.chmod(0o600)
        self.provider = QWeatherProvider("test.xy.qweatherapi.com", "Q123456789", "P123456789",
                                        "C123456789", str(path))
        self.subscription = WeatherSubscription("home", "Test", 39.90, 116.41,
                                                "Asia/Shanghai", "07:00", True, True, 1)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_jwt_signature_expiry_and_identity(self) -> None:
        with patch("argus.qweather.time.time", return_value=NOW):
            token = self.provider._token()
        header, payload, signature = token.split(".")
        decode = lambda value: base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        self.assertEqual({"alg": "EdDSA", "kid": "C123456789"}, json.loads(decode(header)))
        self.assertEqual({"iss": "Q123456789", "sub": "P123456789", "iat": NOW,
                          "exp": NOW + 900}, json.loads(decode(payload)))
        self.key.public_key().verify(decode(signature), f"{header}.{payload}".encode())

    def test_place_lookup_names_region_without_snapping_the_coordinates(self) -> None:
        from urllib.parse import parse_qs, urlsplit
        payload = {"location": [{"name": "东城", "adm1": "北京市", "country": "中国",
                                 "tz": "Asia/Shanghai", "lat": "40.21809", "lon": "116.23591"}]}
        with patch.object(self.provider, "_request", return_value=payload) as request:
            result = self.provider.resolve_place(39.9042, 116.4074)
        self.assertEqual("北京市 · 东城", result.label)
        self.assertEqual("administrative", result.precision)
        self.assertEqual("Asia/Shanghai", result.timezone)
        query = parse_qs(urlsplit(request.call_args.args[0]).query)
        self.assertEqual(["116.407400,39.904200"], query["location"])
        self.assertEqual(5, request.call_args.kwargs["timeout"])

    def test_place_lookup_rejects_missing_names_and_invalid_timezones(self) -> None:
        for payload in ({}, {"location": []}, {"location": ["invalid"]},
                        {"location": [{"name": "东城", "tz": "Invalid/Zone"}]},
                        {"location": [{"name": "", "tz": "Asia/Shanghai"}]}):
            with self.subTest(payload=payload), patch.object(self.provider, "_request", return_value=payload):
                with self.assertRaises(PlaceLookupError):
                    self.provider.resolve_place(40, 116)
        with patch.object(self.provider, "_request", side_effect=QWeatherError("HTTP 429")):
            with self.assertRaises(PlaceLookupError):
                self.provider.resolve_place(40, 116)

    def test_bounded_gzip_json_request_hides_authentication_from_url(self) -> None:
        body = gzip.compress(json.dumps({"code": "200", "minutely": []}).encode())
        response = Mock(status=200, headers={"Content-Type": "application/json", "Content-Encoding": "gzip"})
        response.read.return_value = body
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        self.provider.opener = Mock()
        self.provider.opener.open.return_value = response
        self.assertEqual("200", self.provider._request("/v7/minutely/5m")["code"])
        request = self.provider.opener.open.call_args.args[0]
        self.assertEqual("https://test.xy.qweatherapi.com/v7/minutely/5m", request.full_url)
        self.assertTrue(request.get_header("Authorization").startswith("Bearer "))
        self.assertEqual(12, self.provider.opener.open.call_args.kwargs["timeout"])
        response.read.return_value = gzip.compress(b" " * 512_001)
        with self.assertRaisesRegex(QWeatherError, "too large"):
            self.provider._request("/v7/minutely/5m")

    def test_minutely_normalizes_and_rejects_stale_series(self) -> None:
        payload = {"code": "200", "updateTime": iso(NOW), "minutely": [
            {"fxTime": iso(NOW + index * 300), "precip": "0.1", "type": "rain"}
            for index in range(24)
        ]}
        with patch.object(self.provider, "_request", return_value=payload), patch("argus.qweather.time.time", return_value=NOW):
            result = self.provider.fetch_minutely(self.subscription)
            self.assertEqual(24, len(result.slots))
            self.assertEqual(0.1, result.slots[0].precipitation)
            payload["updateTime"] = iso(NOW - 1801)
            with self.assertRaisesRegex(QWeatherError, "stale"):
                self.provider.fetch_minutely(self.subscription)

    def test_provider_status_429_is_visible_without_returning_payload_details(self) -> None:
        response = Mock(status=200, headers={"Content-Type": "application/json"})
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        self.provider.opener = Mock()
        self.provider.opener.open.return_value = response
        response.read.return_value = json.dumps({"code": "429", "details": "not-for-error-output"}).encode()
        with self.assertRaisesRegex(QWeatherError, "provider status 429"):
            self.provider._request("/v7/weather/24h")

    def test_official_alerts_preserve_supersedes_and_issuer(self) -> None:
        payload = {"alerts": [{
            "id": "warning", "issuedTime": "2026-09-26T07:00Z", "expireTime": "2026-09-27T07:00Z",
            "messageType": {"code": "update", "supersedes": ["previous"]},
            "eventType": {"name": "wind"}, "color": {"code": "orange"},
            "severity": "severe", "headline": "Strong wind", "description": "Be careful",
            "senderName": "Local weather authority",
        }]}
        with patch.object(self.provider, "_request", return_value=payload):
            alerts = self.provider.fetch_alerts(self.subscription)
        self.assertEqual(("previous",), alerts[0].supersedes)
        self.assertEqual("Local weather authority", alerts[0].sender)
        with patch.object(self.provider, "_request", return_value={}):
            with self.assertRaises(QWeatherError):
                self.provider.fetch_alerts(self.subscription)

    def test_one_unreadable_warning_does_not_hide_the_others(self) -> None:
        good = {"id": "red", "issuedTime": "2026-09-26T07:00Z", "expireTime": None, "messageType": {"code": "alert"},
                "eventType": {"name": "暴雨"}, "color": {"code": "red"}}
        with self.reply({"alerts": [{"id": "broken"}, good]}):
            alerts = self.provider.fetch_alerts(self.subscription)
        self.assertEqual([("red", 86400)], [(alert.alert_id, alert.expires_at - alert.issued_at) for alert in alerts])
        with self.reply({"alerts": [{"id": "broken"}]}), self.assertRaises(QWeatherError):
            self.provider.fetch_alerts(self.subscription)

    def reply(self, *payloads: object):  # type: ignore[no-untyped-def]
        return patch.object(self.provider, "_request", side_effect=payloads)

    def test_current_reading_is_typed_and_rejected_when_stale(self) -> None:
        now = {"obsTime": iso(NOW - 600), "temp": "-4", "text": "晴", "precip": "0.0", "humidity": "44", "windSpeed": "13",
               "wind360": "45", "feelsLike": "-8", "vis": "30"}
        with self.reply({"now": now}), clock():
            value = self.provider.fetch_current(self.subscription)
        self.assertEqual((-4.0, "晴", 0.0, 13.0, -8.0), (value.temperature, value.text, value.precipitation, value.wind_speed, value.feels_like))
        for broken in ({**now, "obsTime": iso(NOW - 7300)}, {**now, "temp": ""}, None):
            with self.subTest(broken=broken), self.reply({"now": broken}), clock(), self.assertRaises(QWeatherError):
                self.provider.fetch_current(self.subscription)

    def test_history_uses_the_resolved_station(self) -> None:
        with self.reply({"location": [{"id": "101010700"}]}):
            self.assertEqual("101010700", self.provider.resolve_station(self.subscription))
        with self.reply({"location": [{"id": "../etc"}]}), self.assertRaises(QWeatherError):
            self.provider.resolve_station(self.subscription)
        rows = [{"time": iso(NOW + index * 3600), "temp": str(index), "precip": "0.1"} for index in range(24)]
        with self.reply({"weatherHourly": [*rows, {"time": iso(NOW), "temp": ""}]}) as request:
            values = self.provider.fetch_history(self.subscription, "101010700", date(2026, 9, 25))
        self.assertIn("location=101010700&date=20260925", request.call_args.args[0])
        self.assertEqual(24, len(values))

    def test_hourly_becomes_a_model_member_without_invented_gusts(self) -> None:
        start = NOW // 3600 * 3600 + 3600
        payload = {"updateTime": iso(NOW), "hourly": [
            {"fxTime": iso(start + index * 3600), "temp": "-2.5", "precip": "0.2", "icon": "404"} for index in range(72)]}
        with self.reply(payload) as request, clock():
            result = self.provider.fetch_hourly(self.subscription)
        self.assertIn("/v7/weather/72h?", request.call_args.args[0])
        self.assertEqual(("qweather", 72), (result.name, len(result.hours)))
        self.assertEqual((-2.5, 0.2, None, 68), (result.hours[0].temperature, result.hours[0].precipitation,
                                                result.hours[0].wind_gust, result.hours[0].weather_code))
        gap = {**payload, "hourly": payload["hourly"][:30] + payload["hourly"][31:]}
        for broken in ({**payload, "updateTime": iso(NOW - 7201)}, gap, {**payload, "hourly": payload["hourly"][:5]}):
            with self.reply(broken), clock(), self.assertRaises(QWeatherError):
                self.provider.fetch_hourly(self.subscription)

    def test_daily_carries_the_sky_calendar(self) -> None:
        day = {"fxDate": "2026-12-28", "tempMin": "-5", "tempMax": "4", "precip": "0.0", "textDay": "晴", "textNight": "多云",
               "uvIndex": "2", "sunrise": "07:36", "sunset": "16:56", "moonrise": "", "moonset": "10:37", "moonPhase": "亏凸月"}
        with self.reply({"daily": [day] * 7}):
            value = self.provider.fetch_daily(self.subscription)[0]
        self.assertEqual((-5.0, 4.0, 2.0, "07:36", None, "亏凸月"),
                         (value.low, value.high, value.uv_index, value.sunrise, value.moonrise, value.moon_phase))
        with self.reply({"daily": [{**day, "tempMin": None}] * 7}), self.assertRaises(QWeatherError):
            self.provider.fetch_daily(self.subscription)

    def test_air_quality_uses_the_chinese_index_and_survives_a_missing_forecast(self) -> None:
        index = {"code": "cn-mee", "aqi": 160, "category": "中度污染", "primaryPollutant": {"name": "PM 2.5"}}
        now = {"indexes": [{"code": "us-epa", "aqi": 90}, index],
               "pollutants": [{"code": "pm2p5", "concentration": {"value": 121.0}}]}
        hours = {"hours": [{"forecastTime": "2026-12-28T01:00Z", "indexes": [{**index, "aqi": 210}]}]}
        with self.reply(now, hours):
            value = self.provider.fetch_air_quality(self.subscription)
        self.assertEqual((160, "中度污染", "PM 2.5", 121.0, "cn"), (value.aqi, value.category, value.pollutant, value.pm2_5, value.scale))
        self.assertEqual([210], [hour.aqi for hour in value.hours])
        with self.reply(now, QWeatherError("down")):
            self.assertEqual((), self.provider.fetch_air_quality(self.subscription).hours)
        with self.reply({"indexes": []}), self.assertRaises(QWeatherError):
            self.provider.fetch_air_quality(self.subscription)

    def test_host_is_not_an_arbitrary_credential_destination(self) -> None:
        with self.assertRaisesRegex(QWeatherError, "host"):
            QWeatherProvider("evil.example", "Q123456789", "P123456789", "C123456789", "/secret.pem")
        with patch.dict("os.environ", {"QWEATHER_API_HOST": "test.qweatherapi.com"}, clear=True):
            with self.assertRaisesRegex(QWeatherError, "incomplete"):
                QWeatherProvider.from_environment()
        with patch.dict("os.environ", {}, clear=True):
            self.assertIsNone(QWeatherProvider.from_environment())


if __name__ == "__main__":
    unittest.main()
