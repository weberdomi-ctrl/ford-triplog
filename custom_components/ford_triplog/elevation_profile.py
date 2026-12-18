"""Elevation profile of a route from the phone GPS altitude.

Route points store ``altitude`` and ``vertical_accuracy`` from the Companion
App (since 17.12.2026). Start and end elevation alone say little when a pass
lies in between, so the panel shows a profile above the route map.

GPS altitude is noisy: only points with good vertical accuracy are used, the
series is smoothed (median, then moving average), and ascent/descent only
count changes beyond a hysteresis threshold, so a flat road does not add up
phantom metres.

Pure functions, no Home Assistant imports.
"""

from __future__ import annotations

from datetime import datetime
from math import asin, cos, isfinite, radians, sin, sqrt
from statistics import median
from typing import Any

# Points with a worse vertical accuracy (metres) are not used.
MAX_VERTICAL_ACCURACY_M = 15.0
# Points with a worse horizontal accuracy are not used.
MAX_HORIZONTAL_ACCURACY_M = 35.0
# Height changes below this do not count as ascent or descent.
ASCENT_THRESHOLD_M = 5.0
# A profile needs at least this many usable points.
MIN_PROFILE_POINTS = 10
# The panel gets at most this many points.
MAX_PROFILE_POINTS = 400
SMOOTHING_WINDOW = 5


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) else None


def _time(point: dict[str, Any]) -> float | None:
    value = point.get("timestamp")
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _distance_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(radians, (a[0], a[1], b[0], b[1]))
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 2 * 6_371_000 * asin(min(1.0, sqrt(h)))


def usable_points(points: list[dict[str, Any]]) -> list[tuple[float, float, float, float]]:
    """Return (time, latitude, longitude, altitude) of trustworthy points."""
    result = []
    for point in points or []:
        if not isinstance(point, dict):
            continue
        latitude = _number(point.get("latitude"))
        longitude = _number(point.get("longitude"))
        altitude = _number(point.get("altitude"))
        timestamp = _time(point)
        if None in (latitude, longitude, altitude, timestamp):
            continue
        horizontal = _number(point.get("gps_accuracy"))
        if horizontal is not None and (horizontal <= 0 or horizontal > MAX_HORIZONTAL_ACCURACY_M):
            continue
        vertical = _number(point.get("vertical_accuracy"))
        if vertical is not None and vertical > MAX_VERTICAL_ACCURACY_M:
            continue
        result.append((timestamp, latitude, longitude, altitude))
    result.sort(key=lambda item: item[0])
    return result


def smooth(values: list[float], window: int = SMOOTHING_WINDOW) -> list[float]:
    """Median filter (removes spikes), then moving average (removes jitter)."""
    if len(values) < 3:
        return list(values)
    half = window // 2
    medians = [
        median(values[max(0, i - half): i + half + 1]) for i in range(len(values))
    ]
    return [
        sum(medians[max(0, i - half): i + half + 1])
        / len(medians[max(0, i - half): i + half + 1])
        for i in range(len(medians))
    ]


def ascent_descent(values: list[float], threshold: float = ASCENT_THRESHOLD_M) -> tuple[float, float]:
    """Sum of climbs and drops larger than ``threshold`` (hysteresis)."""
    if not values:
        return 0.0, 0.0
    ascent = descent = 0.0
    reference = values[0]
    for value in values[1:]:
        if value - reference >= threshold:
            ascent += value - reference
            reference = value
        elif reference - value >= threshold:
            descent += reference - value
            reference = value
    return ascent, descent


def build_profile(routes: list[list[dict[str, Any]]]) -> dict[str, Any] | None:
    """Profile over one or more consecutive routes (a trip or a journey).

    Returns ``points`` as [distance_km, altitude_m, longitude, latitude] plus
    ascent, descent, minimum and maximum, or None without enough data.
    """
    samples: list[tuple[float, float, float]] = []  # distance_m, lat, lon
    altitudes: list[float] = []
    offset = 0.0
    for points in routes:
        usable = usable_points(points)
        previous = None
        for _time_value, latitude, longitude, altitude in usable:
            if previous is not None:
                offset += _distance_m(previous, (latitude, longitude))
            previous = (latitude, longitude)
            samples.append((offset, latitude, longitude))
            altitudes.append(altitude)
    if len(samples) < MIN_PROFILE_POINTS or offset < 100:
        return None

    smoothed = smooth(altitudes)
    ascent, descent = ascent_descent(smoothed)

    step = max(1, -(-len(samples) // MAX_PROFILE_POINTS))
    indexes = list(range(0, len(samples), step))
    if indexes[-1] != len(samples) - 1:
        indexes.append(len(samples) - 1)
    return {
        "source": "gps",
        "points": [
            [
                round(samples[i][0] / 1000.0, 3),
                round(smoothed[i], 1),
                round(samples[i][2], 6),
                round(samples[i][1], 6),
            ]
            for i in indexes
        ],
        "ascent_m": round(ascent),
        "descent_m": round(descent),
        "min_m": round(min(smoothed)),
        "max_m": round(max(smoothed)),
        "distance_km": round(offset / 1000.0, 2),
    }
