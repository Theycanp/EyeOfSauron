"""Sun position from date and coordinates, so no request is spent on arithmetic.

NOAA's low-precision equations: within about 0.1 degree and one minute at mid
latitudes, which is finer than anything the weather page shows.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SolarDay:
    sunrise: int | None
    sunset: int | None
    noon_at: int
    noon_elevation: float


def _orbit(at: float) -> tuple[float, float, float, float]:
    """Century since 2000, mean longitude, anomaly and apparent longitude."""
    century = (at / 86400 + 2440587.5 - 2451545.0) / 36525
    mean_longitude = math.radians((280.46646 + century * (36000.76983 + century * 0.0003032)) % 360)
    anomaly = math.radians(357.52911 + century * (35999.05029 - 0.0001537 * century))
    centre = (math.sin(anomaly) * (1.914602 - century * (0.004817 + 0.000014 * century))
              + math.sin(2 * anomaly) * (0.019993 - 0.000101 * century) + math.sin(3 * anomaly) * 0.000289)
    node = math.radians(125.04 - 1934.136 * century)
    return century, mean_longitude, anomaly, mean_longitude + math.radians(centre - 0.00569 - 0.00478 * math.sin(node))


def solar_longitude(at: float) -> float:
    """Apparent longitude in degrees: 0 at the spring equinox, 15 more for each solar term."""
    return math.degrees(_orbit(at)[3]) % 360


def _declination_and_equation_of_time(at: float) -> tuple[float, float]:
    century, mean_longitude, anomaly, apparent = _orbit(at)
    eccentricity = 0.016708634 - century * (0.000042037 + 0.0000001267 * century)
    node = math.radians(125.04 - 1934.136 * century)
    obliquity = math.radians(23.439291 - century * 0.0130042 + 0.00256 * math.cos(node))
    half = math.tan(obliquity / 2) ** 2
    equation = 4 * math.degrees(
        half * math.sin(2 * mean_longitude) - 2 * eccentricity * math.sin(anomaly)
        + 4 * eccentricity * half * math.sin(anomaly) * math.cos(2 * mean_longitude)
        - 0.5 * half * half * math.sin(4 * mean_longitude)
        - 1.25 * eccentricity * eccentricity * math.sin(2 * anomaly))
    return math.asin(math.sin(obliquity) * math.sin(apparent)), equation


def solar_day(noon_utc_guess: int, latitude: float, longitude: float) -> SolarDay:
    """Sunrise, sunset and solar noon for the day whose local noon is near ``noon_utc_guess``."""
    midnight = noon_utc_guess // 86400 * 86400
    noon = float(noon_utc_guess)
    for _ in range(2):
        _, equation = _declination_and_equation_of_time(noon)
        noon = midnight + (720 - 4 * longitude - equation) * 60
        noon += round((noon_utc_guess - noon) / 86400) * 86400
    declination, _ = _declination_and_equation_of_time(noon)
    phi = math.radians(latitude)

    def crossing(sign: int) -> int | None:
        at = noon
        for _ in range(3):
            tilt, equation = _declination_and_equation_of_time(at)
            cosine = (math.cos(math.radians(90.833)) / (math.cos(phi) * math.cos(tilt))
                      - math.tan(phi) * math.tan(tilt))
            if not -1 <= cosine <= 1:
                return None
            local_noon = midnight + (720 - 4 * longitude - equation) * 60
            local_noon += round((noon_utc_guess - local_noon) / 86400) * 86400
            at = local_noon + sign * math.degrees(math.acos(cosine)) * 240
        return round(at)

    return SolarDay(crossing(-1), crossing(1), round(noon), 90 - abs(math.degrees(phi - declination)))


def solar_position(at: int, latitude: float, longitude: float) -> tuple[float, float]:
    """Elevation and azimuth in degrees, sea level, without refraction."""
    declination, equation = _declination_and_equation_of_time(at)
    minutes = (at % 86400) / 60 + equation + 4 * longitude
    angle = math.radians(minutes / 4 - 180)
    phi = math.radians(latitude)
    sine = math.sin(phi) * math.sin(declination) + math.cos(phi) * math.cos(declination) * math.cos(angle)
    elevation = math.asin(max(-1.0, min(1.0, sine)))
    azimuth = math.atan2(math.sin(angle), math.cos(angle) * math.sin(phi) - math.tan(declination) * math.cos(phi))
    return math.degrees(elevation), (math.degrees(azimuth) + 180) % 360
