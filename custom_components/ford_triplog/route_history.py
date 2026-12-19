"""
Ford Triplog

Historical route GeoJSON builder

Version: 2.0.1-dev
Phase: 2 - Journey route aggregation

Purpose:
- Build one GeoJSON FeatureCollection from multiple stored Trip routes.
- Preserve Journey Trip ID order.
- Prefer OSRM matched geometry.
- Preserve separate observed GPS segments when full route coverage is unavailable.
- Otherwise retain the quality-filtered raw route when OSRM cannot match it.
- Keep this logic independent from Home Assistant entities/UI.
"""

from __future__ import annotations

from typing import Any

from .elevation_profile import build_profile
from .route_storage import FordTriplogRouteStorage
from .route_quality import geometry_coordinates, has_quality
from .route_matching import evaluate_stored_osrm_match, choose_display_geometry


def _raw_coordinates(route: dict[str, Any]) -> list[list[float]]:
    """Return valid raw GPS coordinates as [longitude, latitude]."""

    coordinates: list[list[float]] = []

    points = route.get("points")
    if not isinstance(points, list):
        return coordinates

    for point in points:
        if not isinstance(point, dict):
            continue

        try:
            latitude = float(point.get("latitude"))
            longitude = float(point.get("longitude"))
        except (TypeError, ValueError):
            continue

        coordinates.append([longitude, latitude])

    return coordinates


def _matched_coordinates(route: dict[str, Any]) -> list[list[float]]:
    """Return OSRM coordinates only if confidence and geometry are sound."""
    matched = route.get('matched_route')
    usable, _, _ = evaluate_stored_osrm_match(route)
    return geometry_coordinates(matched.get('geometry')) if usable else []


def _route_feature(
    route: dict[str, Any],
    *,
    sequence: int,
) -> dict[str, Any] | None:
    """Build one map-ready GeoJSON feature for a stored route."""

    raw_coordinates = _raw_coordinates(route)
    matched_route = route.get('matched_route')
    geometry, geometry_source, match_status, match_reason = choose_display_geometry(route)
    if geometry is None:
        return None  # No valid endpoint/trace: preserve raw data only.
    coordinates = geometry_coordinates(geometry)

    matched_route = route.get("matched_route")
    matched_route = (
        matched_route
        if isinstance(matched_route, dict)
        else {}
    )

    properties: dict[str, Any] = {
        "trip_id": str(route.get("trip_id") or ""),
        "sequence": sequence,
        "source_type": route.get("source_type"),
        "geometry_source": geometry_source,
        "raw_point_count": len(raw_coordinates),
        "point_count": len(coordinates),
        "gps_quality_filtered": has_quality(route.get('points') or []) and geometry_source == 'raw',
        "direct_line": geometry_source == 'direct',
        "osrm_match_status": match_status,
        "osrm_match_reason": match_reason,
        "route_incomplete": match_status in ("incomplete", "partial"),
    }

    if geometry_source == "osrm":
        properties.update(
            {
                "osrm_confidence": matched_route.get("confidence"),
                "osrm_matched_tracepoints": matched_route.get(
                    "matched_tracepoints"
                ),
                "osrm_unmatched_tracepoints": matched_route.get(
                    "unmatched_tracepoints"
                ),
            }
        )

        # Partial matches report OSRM section distance only, not entire Trip.
        if match_status == "complete":
            try:
                properties["osrm_distance_km"] = round(
                    float(matched_route.get("distance_m")) / 1000.0,
                    3,
                )
            except (TypeError, ValueError):
                pass

    properties = {
        key: value
        for key, value in properties.items()
        if value is not None
    }

    return {
        "type": "Feature",
        "properties": properties,
        "geometry": geometry,
    }


async def async_build_route_feature_collection(
    route_storage: FordTriplogRouteStorage,
    trip_ids: list[str],
    *,
    journey_id: str | None = None,
    journey_date: str | None = None,
    elevation_anchors: list[tuple[float, float, float]] | None = None,
) -> dict[str, Any]:
    """Build a FeatureCollection for the supplied ordered Trip IDs.

    ``elevation_anchors`` (latitude, longitude, elevation_m) from the terrain
    model correct the GPS altitude of the elevation profile to sea level.
    """

    normalized_trip_ids = [
        str(trip_id).strip()
        for trip_id in trip_ids
        if str(trip_id).strip()
    ]

    routes = await route_storage.async_load_routes_for_trip_ids(
        normalized_trip_ids
    )

    route_by_trip_id = {
        str(route.get("trip_id") or ""): route
        for route in routes
        if route.get("trip_id")
    }

    features: list[dict[str, Any]] = []
    missing_trip_ids: list[str] = []
    osrm_route_count = 0
    raw_route_count = 0
    direct_route_count = 0

    for sequence, trip_id in enumerate(normalized_trip_ids, start=1):
        route = route_by_trip_id.get(trip_id)

        if route is None:
            missing_trip_ids.append(trip_id)
            continue

        feature = _route_feature(route, sequence=sequence)
        if feature is None:
            missing_trip_ids.append(trip_id)
            continue

        if feature["properties"]["geometry_source"] == "osrm":
            osrm_route_count += 1
        else:
            raw_route_count += 1  # Non-OSRM route count retained for existing consumers.
            if feature["properties"]["geometry_source"] == "direct":
                direct_route_count += 1

        # Older history/Leaflet consumers accept LineString features more
        # consistently than a single MultiLineString. Do not connect parts.
        geometry = feature.get("geometry", {})
        if geometry.get("type") == "MultiLineString":
            parts = [part for part in geometry.get("coordinates", [])
                     if isinstance(part, list) and len(part) >= 2]
            for part_number, part in enumerate(parts, start=1):
                features.append({
                    "type": "Feature",
                    "geometry": {"type": "LineString", "coordinates": part},
                    "properties": {**feature["properties"],
                                   "segment_index": part_number,
                                   "segment_count": len(parts),
                                   "point_count": len(part)},
                })
        else:
            features.append(feature)

    # Elevation profile from the phone altitude of the raw route points, in
    # trip order (a journey gives one continuous profile).
    elevation_profile = build_profile([
        route_by_trip_id[trip_id].get("points") or []
        for trip_id in normalized_trip_ids
        if trip_id in route_by_trip_id
    ], elevation_anchors)

    return {
        "type": "FeatureCollection",
        "features": features,
        "properties": {
            "elevation_profile": elevation_profile,
            "journey_id": journey_id,
            "date": journey_date,
            "requested_trip_count": len(normalized_trip_ids),
            "route_count": len(normalized_trip_ids) - len(missing_trip_ids),
            "feature_count": len(features),
            "osrm_route_count": osrm_route_count,
            "raw_route_count": raw_route_count,
            "direct_route_count": direct_route_count,
            "missing_route_count": len(missing_trip_ids),
            "missing_trip_ids": missing_trip_ids,
        },
    }


async def async_build_journey_route_feature_collection(
    route_storage: FordTriplogRouteStorage,
    journey: Any,
) -> dict[str, Any]:
    """Build a FeatureCollection directly from a Journey object/dict."""

    if isinstance(journey, dict):
        trip_ids = journey.get("trip_ids", [])
        journey_id = journey.get("journey_id")
        journey_date = journey.get("date")
    else:
        trip_ids = getattr(journey, "trip_ids", [])
        journey_id = getattr(journey, "journey_id", None)
        journey_date = getattr(journey, "date", None)

    if not isinstance(trip_ids, list):
        trip_ids = list(trip_ids) if trip_ids else []

    return await async_build_route_feature_collection(
        route_storage,
        trip_ids,
        journey_id=str(journey_id) if journey_id else None,
        journey_date=str(journey_date) if journey_date else None,
    )
