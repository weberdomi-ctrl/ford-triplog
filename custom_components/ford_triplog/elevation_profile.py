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
# An anchor (Open-Meteo elevation at trip start/end) is compared with the
# nearest usable GPS point within this distance.
ANCHOR_MAX_DISTANCE_M = 250.0
# Anchors must agree on the offset within this spread, else none is applied.
ANCHOR_MAX_SPREAD_M = 25.0
# Offsets beyond this are treated as bad data (geoid undulation is < 110 m).
MAX_DATUM_OFFSET_M = 120.0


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


def datum_offset(
    samples: list[tuple[float, float, float]],
    altitudes: list[float],
    anchors: list[tuple[float, float, float]] | None,
) -> float | None:
    """Offset GPS altitude minus terrain elevation, or None.

    Android reports altitude above the WGS84 ellipsoid; in Switzerland that is
    about 48 m above sea level. Anchors are (latitude, longitude, elevation_m)
    from the terrain model at trip start and end. Each is compared with the
    nearest raw GPS point (smoothing bends the ends); the median difference is used when the anchors
    agree, so a single bad fix or a late phone start does not shift the profile.
    """
    differences = []
    for anchor in anchors or []:
        try:
            latitude, longitude, elevation = (float(value) for value in anchor)
        except (TypeError, ValueError):
            continue
        if not all(isfinite(value) for value in (latitude, longitude, elevation)):
            continue
        best = None
        for index, (_distance, lat, lon) in enumerate(samples):
            gap = _distance_m((latitude, longitude), (lat, lon))
            if gap <= ANCHOR_MAX_DISTANCE_M and (best is None or gap < best[0]):
                best = (gap, index)
        if best is not None:
            differences.append(altitudes[best[1]] - elevation)
    if not differences:
        return None
    if max(differences) - min(differences) > ANCHOR_MAX_SPREAD_M:
        return None
    offset = median(differences)
    return offset if abs(offset) <= MAX_DATUM_OFFSET_M else None


def build_profile(
    routes: list[list[dict[str, Any]]],
    anchors: list[tuple[float, float, float]] | None = None,
) -> dict[str, Any] | None:
    """Profile over one or more consecutive routes (a trip or a journey).

    Returns ``points`` as [distance_km, altitude_m, longitude, latitude] plus
    ascent, descent, minimum and maximum, or None without enough data.
    ``anchors`` are terrain elevations (latitude, longitude, elevation_m) used
    to shift the GPS altitude to height above sea level.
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
    correction = datum_offset(samples, altitudes, anchors)
    if correction is not None:
        smoothed = [value - correction for value in smoothed]

    step = max(1, -(-len(samples) // MAX_PROFILE_POINTS))
    indexes = list(range(0, len(samples), step))
    if indexes[-1] != len(samples) - 1:
        indexes.append(len(samples) - 1)
    return {
        "source": "gps",
        "datum_offset_m": None if correction is None else round(correction, 1),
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
