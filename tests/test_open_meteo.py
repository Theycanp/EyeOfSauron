from __future__ import annotations

import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from argus.open_meteo import MODELS, OpenMeteoProvider, WeatherProviderError
from argus.weather import WeatherSubscription

PLACE = WeatherSubscription("home", "昌平", 40.156254, 116.283581, "Asia/Shanghai", "07:00", True, True, 1)
START = datetime(2026, 12, 1)


def payload(models=MODELS, hours=48):  # type: ignore[no-untyped-def]
    hourly: dict[str, list[object]] = {"time": [(START + timedelta(hours=index)).strftime("%Y-%m-%dT%H:%M") for index in range(hours)]}
    for model in models:
        hourly |= {f"temperature_2m_{model}": [1.5] * hours, f"precipitation_{model}": [0.2] * hours,
                   f"wind_gusts_10m_{model}": [30.0] * hours, f"weather_code_{model}": [61] * hours}
    return {"hourly": hourly}


class OpenMeteoTests(unittest.TestCase):
    def fetch(self, value):  # type: ignore[no-untyped-def]
        with patch("argus.open_meteo._request_json", return_value=value) as request:
            result = OpenMeteoProvider().fetch_members(PLACE)
        return result, request

    def test_all_models_and_their_past_come_from_one_request(self) -> None:
        members, request = self.fetch(payload())
        self.assertEqual(MODELS, tuple(member.name for member in members))
        self.assertEqual(1, request.call_count)
        parameters = request.call_args.args[2]
        self.assertEqual(("30", "8"), (parameters["past_days"], parameters["forecast_days"]))
        self.assertEqual((1.5, 0.2, 30.0, 61), (members[0].hours[0].temperature, members[0].hours[0].precipitation,
                                                members[0].hours[0].wind_gust, members[0].hours[0].weather_code))

    def test_rain_and_gusts_belong_to_the_hour_that_begins(self) -> None:
        value = payload(MODELS[:3])
        value["hourly"][f"precipitation_{MODELS[0]}"] = [float(index) for index in range(48)]
        members, _ = self.fetch(value)
        self.assertEqual([1.0, 2.0], [hour.precipitation for hour in members[0].hours[:2]])
        self.assertIsNone(members[0].hours[-1].precipitation)

    def test_missing_models_and_impossible_values_are_left_out(self) -> None:
        value = payload(MODELS[:4])
        value["hourly"][f"temperature_2m_{MODELS[0]}"] = [None] * 48
        value["hourly"][f"precipitation_{MODELS[0]}"] = [None] * 48
        value["hourly"][f"temperature_2m_{MODELS[1]}"][3] = 480
        value["hourly"][f"wind_gusts_10m_{MODELS[1]}"] = "broken"
        members, _ = self.fetch(value)
        self.assertEqual(list(MODELS[1:4]), [member.name for member in members])
        self.assertIsNone(members[0].hours[3].temperature)
        self.assertIsNone(members[0].hours[0].wind_gust)

    def test_too_few_models_or_bad_times_are_failures(self) -> None:
        for broken in (payload(MODELS[:2]), {}, {"hourly": {"time": ["x"] * 48}}, {"hourly": {"time": []}}):
            with self.subTest(broken=str(broken)[:40]), self.assertRaises(WeatherProviderError):
                self.fetch(broken)

    def test_air_quality_is_marked_as_a_model_on_the_us_scale(self) -> None:
        reply = {"current": {"time": "2026-12-28T09:00", "us_aqi": 120, "pm2_5": 40.0, "pm10": 60.0}}
        with patch("argus.open_meteo._request_json", return_value=reply):
            value = OpenMeteoProvider().fetch_air_quality(PLACE)
        self.assertEqual((120, "us", "Open-Meteo"), (value.aqi, value.scale, value.source))
        with patch("argus.open_meteo._request_json", return_value={"current": {}}), self.assertRaises(WeatherProviderError):
            OpenMeteoProvider().fetch_air_quality(PLACE)

    def test_timezone_lookup_accepts_only_known_zones(self) -> None:
        with patch("argus.open_meteo._request_json", return_value={"timezone": "Asia/Tokyo"}):
            self.assertEqual("Asia/Tokyo", OpenMeteoProvider().resolve_timezone(35.0, 139.0))
        with patch("argus.open_meteo._request_json", return_value={"timezone": "../../etc/passwd"}), self.assertRaises(WeatherProviderError):
            OpenMeteoProvider().resolve_timezone(35.0, 139.0)
        with self.assertRaises(ValueError):
            OpenMeteoProvider().resolve_timezone(95.0, 139.0)


if __name__ == "__main__":
    unittest.main()
