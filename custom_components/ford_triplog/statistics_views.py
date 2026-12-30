"""Statistics computed in SQLite views.

The panel's statistics tab and, step by step, the statistics sensors read
from these views instead of loading the whole archive into Python.

Base views flatten the trip and charge JSON (``data``) into columns and join
the values that live in their own tables (``trip_climate``,
``charge_power_curves``). Period views aggregate per month and per year.

Dates are the local calendar dates as stored: ``start_time`` is an ISO
timestamp in Home Assistant's local time zone, so ``substr(start_time, 1, 7)``
is the local month.

Trip energy follows ``FordTriplogHistory._trip_net_energy_kwh``: the stored
signed energy wins; only legacy recuperation rows with a stored 0 are
reconstructed from SOC and the trip's battery capacity. Rows without a stored
capacity fall back to ``default_capacity_kwh`` of the vehicle (table
``statistics_settings``), which the integration writes at startup.

All functions are synchronous and take an open sqlite3 connection.
"""

from __future__ import annotations

import sqlite3

VIEW_NAMES = (
    "v_trip_years",
    "v_trip_months",
    "v_trips",
    "v_charges",
)

_TEXT = "CASE json_type(data, '$.{key}') WHEN 'object' THEN json_extract(data, '$.{key}.display') ELSE json_extract(data, '$.{key}') END"


def _address(key: str) -> str:
    return _TEXT.format(key=key)


def _city(key: str) -> str:
    return (
        f"CASE json_type(t.data, '$.{key}') WHEN 'object' THEN "
        f"COALESCE(json_extract(t.data, '$.{key}.city'), "
        f"json_extract(t.data, '$.{key}.town'), "
        f"json_extract(t.data, '$.{key}.village')) END"
    )


def ensure_views(db: sqlite3.Connection) -> None:
    """(Re)create the statistics views and their supporting objects."""

    db.execute(
        """
        CREATE TABLE IF NOT EXISTS statistics_settings (
            vehicle_id INTEGER PRIMARY KEY,
            default_capacity_kwh REAL
        )
        """
    )
    # Day and period queries filter on the trip start; without this index
    # every query parses the JSON of all trips.
    db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_trips_start_time
        ON trips (vehicle_id, json_extract(data, '$.start_time'))
        """
    )
    db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_charges_start_time
        ON charges (vehicle_id, json_extract(data, '$.start_time'))
        """
    )

    for name in VIEW_NAMES:
        db.execute(f"DROP VIEW IF EXISTS {name}")

    db.execute(
        f"""
        CREATE VIEW v_trips AS
        SELECT
            base.*,
            CASE
                WHEN base.distance_km <= 0 THEN 0.0
                WHEN abs(base.stored_energy_kwh) > 1e-9 THEN base.stored_energy_kwh
                WHEN base.start_soc IS NULL OR base.end_soc IS NULL
                    THEN base.stored_energy_kwh
                WHEN base.end_soc <= base.start_soc THEN base.stored_energy_kwh
                ELSE (base.start_soc - base.end_soc) * base.capacity_kwh / 100.0
            END AS energy_kwh
        FROM (
            SELECT
                t.vehicle_id,
                t.trip_id,
                json_extract(t.data, '$.start_time') AS start_time,
                json_extract(t.data, '$.end_time') AS end_time,
                substr(json_extract(t.data, '$.start_time'), 1, 10) AS day,
                substr(json_extract(t.data, '$.start_time'), 1, 7) AS month,
                substr(json_extract(t.data, '$.start_time'), 1, 4) AS year,
                COALESCE(json_extract(t.data, '$.include_in_statistics'), 1)
                    AS include_in_statistics,
                COALESCE(CAST(json_extract(t.data, '$.distance_km') AS REAL), 0.0)
                    AS distance_km,
                COALESCE(CAST(json_extract(t.data, '$.duration_seconds') AS INTEGER), 0)
                    AS duration_seconds,
                CAST(json_extract(t.data, '$.start_soc') AS REAL) AS start_soc,
                CAST(json_extract(t.data, '$.end_soc') AS REAL) AS end_soc,
                COALESCE(CAST(json_extract(t.data, '$.energy_used_kwh') AS REAL), 0.0)
                    AS stored_energy_kwh,
                COALESCE(
                    NULLIF(CAST(json_extract(t.data, '$.battery_capacity_kwh') AS REAL), 0),
                    s.default_capacity_kwh
                ) AS capacity_kwh,
                CAST(json_extract(t.data, '$.consumption_kwh_100km') AS REAL)
                    AS consumption_kwh_100km,
                CAST(json_extract(t.data, '$.average_speed_kmh') AS REAL)
                    AS average_speed_kmh,
                CAST(json_extract(t.data, '$.soc_recovered') AS REAL) AS soc_recovered,
                CAST(json_extract(t.data, '$.regenerated_energy_kwh') AS REAL)
                    AS regenerated_energy_kwh,
                json_extract(t.data, '$.start_latitude') AS start_latitude,
                json_extract(t.data, '$.start_longitude') AS start_longitude,
                json_extract(t.data, '$.end_latitude') AS end_latitude,
                json_extract(t.data, '$.end_longitude') AS end_longitude,
                {_address('start_address').replace('data', 't.data')} AS start_address,
                {_address('end_address').replace('data', 't.data')} AS end_address,
                {_city('start_address')} AS start_city,
                {_city('end_address')} AS end_city,
                c.start_outside_temp_c,
                c.end_outside_temp_c,
                c.avg_outside_temp_c,
                c.preconditioned,
                c.preconditioning_minutes,
                c.preconditioning_on_grid,
                c.start_elevation_m,
                c.end_elevation_m,
                c.elevation_change_m
            FROM trips t
            LEFT JOIN trip_climate c
                ON c.vehicle_id = t.vehicle_id AND c.trip_id = t.trip_id
            LEFT JOIN statistics_settings s ON s.vehicle_id = t.vehicle_id
        ) AS base
        """
    )

    # Only trips counted in the statistics; energy only from driven trips,
    # like the Python statistics (``energy_trip_count``).
    period_columns = """
            COUNT(*) AS trip_count,
            ROUND(SUM(distance_km), 1) AS distance_km,
            SUM(duration_seconds) AS duration_seconds,
            ROUND(SUM(CASE WHEN distance_km > 0 THEN energy_kwh ELSE 0 END), 2)
                AS energy_kwh,
            SUM(CASE WHEN distance_km > 0 THEN 1 ELSE 0 END) AS driven_trip_count,
            ROUND(
                CASE WHEN SUM(distance_km) > 0
                THEN SUM(CASE WHEN distance_km > 0 THEN energy_kwh ELSE 0 END)
                     * 100.0 / SUM(distance_km)
                END, 1
            ) AS consumption_kwh_100km,
            ROUND(MAX(distance_km), 1) AS longest_trip_km,
            COUNT(DISTINCT day) AS driving_days,
            ROUND(AVG(avg_outside_temp_c), 1) AS avg_outside_temp_c
    """
    db.execute(
        f"""
        CREATE VIEW v_trip_months AS
        SELECT vehicle_id, month, {period_columns}
        FROM v_trips
        WHERE include_in_statistics AND month IS NOT NULL
        GROUP BY vehicle_id, month
        """
    )
    db.execute(
        f"""
        CREATE VIEW v_trip_years AS
        SELECT vehicle_id, year, {period_columns}
        FROM v_trips
        WHERE include_in_statistics AND year IS NOT NULL
        GROUP BY vehicle_id, year
        """
    )

    db.execute(
        """
        CREATE VIEW v_charges AS
        SELECT
            ch.vehicle_id,
            ch.charge_id,
            json_extract(ch.data, '$.start_time') AS start_time,
            json_extract(ch.data, '$.end_time') AS end_time,
            json_extract(ch.data, '$.completion_time') AS completion_time,
            json_extract(ch.data, '$.detected_end_time') AS detected_end_time,
            CAST(json_extract(ch.data, '$.pause_duration_seconds') AS REAL)
                AS pause_duration_seconds,
            substr(json_extract(ch.data, '$.start_time'), 1, 10) AS day,
            substr(json_extract(ch.data, '$.start_time'), 1, 7) AS month,
            substr(json_extract(ch.data, '$.start_time'), 1, 4) AS year,
            COALESCE(json_extract(ch.data, '$.include_in_statistics'), 1)
                AS include_in_statistics,
            CAST(json_extract(ch.data, '$.start_soc') AS REAL) AS start_soc,
            CAST(json_extract(ch.data, '$.end_soc') AS REAL) AS end_soc,
            CAST(json_extract(ch.data, '$.energy_added_kwh') AS REAL) AS energy_kwh,
            json_extract(ch.data, '$.energy_source') AS energy_source,
            CAST(json_extract(ch.data, '$.energy_billed_kwh') AS REAL) AS billed_kwh,
            CAST(json_extract(ch.data, '$.charging_loss_kwh') AS REAL) AS loss_kwh,
            CAST(json_extract(ch.data, '$.cost_total') AS REAL) AS cost_total,
            upper(json_extract(ch.data, '$.currency')) AS currency,
            COALESCE(json_extract(ch.data, '$.cost_source'), 'none') AS cost_source,
            json_extract(ch.data, '$.charging_type') AS charging_type,
            CASE WHEN upper(COALESCE(json_extract(ch.data, '$.charging_type'), ''))
                LIKE 'DC%' THEN 1 ELSE 0 END AS is_dc,
            json_extract(ch.data, '$.charging_site_name') AS site_name,
            COALESCE(
                json_extract(ch.data, '$.charging_site_operator'),
                json_extract(ch.data, '$.charging_site_brand'),
                json_extract(ch.data, '$.charging_site_network')
            ) AS provider,
            CAST(json_extract(ch.data, '$.charging_site_power_kw') AS REAL) AS site_power_kw,
            json_extract(ch.data, '$.start_latitude') AS latitude,
            json_extract(ch.data, '$.start_longitude') AS longitude,
            CASE json_type(ch.data, '$.start_address')
                WHEN 'object' THEN COALESCE(
                    json_extract(ch.data, '$.start_address.display_name'),
                    json_extract(ch.data, '$.start_address.display'))
                ELSE json_extract(ch.data, '$.start_address') END AS address,
            CASE json_type(ch.data, '$.start_address') WHEN 'object' THEN COALESCE(
                json_extract(ch.data, '$.start_address.city'),
                json_extract(ch.data, '$.start_address.town'),
                json_extract(ch.data, '$.start_address.village')) END AS city,
            p.power_peak_kw,
            p.power_average_kw,
            p.power_energy_kwh
        FROM charges ch
        LEFT JOIN charge_power_curves p
            ON p.vehicle_id = ch.vehicle_id AND p.charge_id = ch.charge_id
        """
    )


def set_default_capacity(
    db: sqlite3.Connection, vehicle_id: int, capacity_kwh: float | None,
) -> None:
    """Store the configured battery capacity used for legacy trip rows."""

    db.execute(
        """
        INSERT INTO statistics_settings (vehicle_id, default_capacity_kwh)
        VALUES (?, ?)
        ON CONFLICT(vehicle_id) DO UPDATE SET
            default_capacity_kwh = excluded.default_capacity_kwh
        """,
        (int(vehicle_id), capacity_kwh),
    )


def trip_totals(
    db: sqlite3.Connection, vehicle_id: int, prefix: str | None = None,
    until: str | None = None,
) -> dict[str, float | int | None]:
    """Totals of counted trips, optionally limited to a date prefix.

    ``prefix`` is ``"2026"`` for a year or ``"2026-12"`` for a month.
    ``until`` (exclusive, ``"2026-11-20"``) cuts the period short, so a
    running month can be compared with the same days of the month before.
    """

    where = "vehicle_id = ? AND include_in_statistics"
    params: list = [int(vehicle_id)]
    if prefix:
        where += " AND start_time >= ? AND start_time < ?"
        end = _next_prefix(prefix)
        params += [prefix, min(end, until) if until else end]
    row = db.execute(
        f"""
        SELECT
            COUNT(*),
            COALESCE(SUM(distance_km), 0),
            COALESCE(SUM(duration_seconds), 0),
            COALESCE(SUM(CASE WHEN distance_km > 0 THEN energy_kwh ELSE 0 END), 0),
            SUM(CASE WHEN distance_km > 0 THEN 1 ELSE 0 END),
            MAX(distance_km),
            COUNT(DISTINCT day)
        FROM v_trips WHERE {where}
        """,
        params,
    ).fetchone()
    count, distance, duration, energy, driven, longest, days = row
    return {
        "trip_count": int(count or 0),
        "distance_km": round(float(distance), 1),
        "duration_seconds": int(duration),
        "energy_kwh": round(float(energy), 2),
        "driven_trip_count": int(driven or 0),
        "consumption_kwh_100km": (
            round(float(energy) * 100.0 / float(distance), 1) if distance else None
        ),
        "longest_trip_km": round(float(longest), 1) if longest is not None else None,
        "driving_days": int(days or 0),
    }


# Breakdown below a period: days of a month, months of a year, years overall.
_BREAKDOWN = {"month": "day", "year": "month", "all": "year"}


def _breakdown_key(db: sqlite3.Connection, view: str, vehicle_id: int, period: str) -> str:
    """Days of a month, months of a year; overall years, or months while
    there is only one year of data."""
    key = _BREAKDOWN[period]
    if period == "all":
        years = db.execute(
            f"SELECT COUNT(DISTINCT year) FROM {view} "
            "WHERE vehicle_id = ? AND include_in_statistics",
            (int(vehicle_id),),
        ).fetchone()[0]
        if years <= 1:
            return "month"
    return key


def trip_breakdown(
    db: sqlite3.Connection, vehicle_id: int, period: str, prefix: str | None,
) -> list[dict]:
    """Per-day, per-month or per-year rows of counted trips in a period."""

    key = _breakdown_key(db, "v_trips", vehicle_id, period)
    where = "vehicle_id = ? AND include_in_statistics"
    params: list = [int(vehicle_id)]
    if prefix:
        where += " AND start_time >= ? AND start_time < ?"
        params += [prefix, _next_prefix(prefix)]
    rows = db.execute(
        f"""
        SELECT {key},
            COUNT(*),
            ROUND(SUM(distance_km), 1),
            SUM(duration_seconds),
            ROUND(SUM(CASE WHEN distance_km > 0 THEN energy_kwh ELSE 0 END), 2),
            ROUND(AVG(avg_outside_temp_c), 1)
        FROM v_trips WHERE {where} AND {key} IS NOT NULL
        GROUP BY {key} ORDER BY {key}
        """,
        params,
    ).fetchall()
    result = []
    for label, count, distance, duration, energy, temperature in rows:
        result.append({
            "key": label,
            "trip_count": int(count),
            "distance_km": float(distance or 0),
            "duration_seconds": int(duration or 0),
            "energy_kwh": float(energy or 0),
            "consumption_kwh_100km": (
                round(float(energy) * 100.0 / float(distance), 1)
                if distance and energy is not None else None
            ),
            "avg_outside_temp_c": temperature,
        })
    return result


def period_trips(
    db: sqlite3.Connection, vehicle_id: int, prefix: str | None,
) -> list[dict]:
    """Counted trips of a period with the fields the statistics tab lists."""

    where = "vehicle_id = ? AND include_in_statistics"
    params: list = [int(vehicle_id)]
    if prefix:
        where += " AND start_time >= ? AND start_time < ?"
        params += [prefix, _next_prefix(prefix)]
    db.row_factory = sqlite3.Row
    try:
        return [
            dict(row) for row in db.execute(
                f"""
                SELECT trip_id, start_time, day, distance_km, duration_seconds,
                    energy_kwh, start_latitude, start_longitude, end_latitude,
                    end_longitude, start_address, end_address, start_city, end_city,
                    avg_outside_temp_c
                FROM v_trips WHERE {where} ORDER BY start_time
                """,
                params,
            )
        ]
    finally:
        db.row_factory = None


# Where a charge was paid: tariffs of the user's own places, else on the road.
_CHARGE_PLACE = (
    "CASE cost_source WHEN 'home_tariff' THEN 'home' "
    "WHEN 'work_tariff' THEN 'work' ELSE 'external' END"
)


def charge_costs(
    db: sqlite3.Connection, vehicle_id: int, prefix: str | None,
) -> list[dict]:
    """Counted charges of a period per place (home, work, external) and currency."""

    where = "vehicle_id = ? AND include_in_statistics"
    params: list = [int(vehicle_id)]
    if prefix:
        where += " AND start_time >= ? AND start_time < ?"
        params += [prefix, _next_prefix(prefix)]
    rows = db.execute(
        f"""
        SELECT {_CHARGE_PLACE} AS place, currency,
            COUNT(*),
            ROUND(COALESCE(SUM(energy_kwh), 0), 2),
            ROUND(SUM(billed_kwh), 2),
            ROUND(SUM(cost_total), 2),
            ROUND(SUM(CASE WHEN cost_total IS NOT NULL
                THEN COALESCE(billed_kwh, energy_kwh) END), 2)
        FROM v_charges WHERE {where}
        GROUP BY place, currency
        ORDER BY CASE place WHEN 'home' THEN 0 WHEN 'work' THEN 1 ELSE 2 END
        """,
        params,
    ).fetchall()
    result = []
    for place, currency, count, energy, billed, cost, priced_kwh in rows:
        result.append({
            "place": place,
            "currency": currency,
            "charge_count": int(count),
            "energy_kwh": float(energy or 0),
            "billed_kwh": billed,
            "cost": cost,
            "price_per_kwh": (
                round(cost / priced_kwh, 4) if cost is not None and priced_kwh else None
            ),
        })
    return result


VEHICLE_COST_FIELDS = (
    "financing", "insurance", "road_tax", "maintenance_repairs",
    "tolls_vignettes", "other_costs",
)


def vehicle_costs(
    db: sqlite3.Connection, vehicle_id: int, prefix: str | None,
    from_month: str | None = None,
) -> dict[str, float] | None:
    """Vehicle costs (TCO) of a period from ``v_vehicle_cost_monthly``.

    ``from_month`` (``"2026-07"``) skips months before the first recorded
    trip, so the cost per km does not divide a whole year of fixed costs
    by the kilometres of a few months.
    """

    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'view' AND name = 'v_vehicle_cost_monthly'"
    ).fetchone() is None:
        return None
    where = "vehicle_id = ?"
    params: list = [int(vehicle_id)]
    if prefix:
        where += " AND month LIKE ?"
        params.append(f"{prefix}%")
    if from_month:
        where += " AND month >= ?"
        params.append(from_month)
    sums = ", ".join(f"ROUND(COALESCE(SUM({name}), 0), 2)" for name in VEHICLE_COST_FIELDS)
    row = db.execute(
        f"SELECT COUNT(*), {sums} FROM v_vehicle_cost_monthly WHERE {where}", params
    ).fetchone()
    if not row[0]:
        return None
    values = dict(zip(VEHICLE_COST_FIELDS, row[1:]))
    return values if any(values.values()) else None


def _rows(db: sqlite3.Connection, sql: str, params: tuple) -> list[dict]:
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (sql.split(" FROM ", 1)[1].split()[0],),
    ).fetchone() is None:
        return []
    cursor = db.execute(sql, params)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


# Trips from this length show the temperature effect without short trips.
LONG_TRIP_KM = 10

# Trip length classes for "consumption by distance" (upper bounds in km).
DISTANCE_CLASSES = (2, 5, 10, 25, 50, 100)


def _trip_where(vehicle_id: int, prefix: str | None) -> tuple[str, list]:
    where = "vehicle_id = ? AND include_in_statistics AND distance_km > 0"
    params: list = [int(vehicle_id)]
    if prefix:
        where += " AND start_time >= ? AND start_time < ?"
        params += [prefix, _next_prefix(prefix)]
    return where, params


def _consumption_rows(rows) -> list[dict]:
    result = []
    for bucket, count, distance, energy in rows:
        result.append({
            "bucket": bucket,
            "trip_count": int(count),
            "distance_km": round(float(distance or 0), 1),
            "energy_kwh": round(float(energy or 0), 2),
            "consumption_kwh_100km": (
                round(float(energy) * 100 / float(distance), 1) if distance else None
            ),
        })
    return result


def consumption_by_temperature(
    db: sqlite3.Connection, vehicle_id: int, prefix: str | None, step: int = 5,
    min_distance_km: float = 0,
) -> list[dict]:
    """Consumption per outside-temperature class (``step`` °C wide).

    Uses the trip average, else the start temperature. ``bucket`` is the
    lower bound of the class, e.g. ``0`` for 0 to under 5 °C. SQLite's
    floor() needs the optional math functions, so negative values are
    shifted by 1000 °C before truncating.
    """

    where, params = _trip_where(vehicle_id, prefix)
    if min_distance_km:
        where += " AND distance_km >= ?"
        params.append(float(min_distance_km))
    temperature = "COALESCE(avg_outside_temp_c, start_outside_temp_c)"
    rows = db.execute(
        f"""
        SELECT CAST(({temperature} + 1000) / {int(step)} AS INTEGER) * {int(step)} - 1000 AS bucket,
            COUNT(*), SUM(distance_km), SUM(energy_kwh)
        FROM v_trips WHERE {where} AND {temperature} IS NOT NULL
        GROUP BY bucket ORDER BY bucket
        """,
        params,
    ).fetchall()
    return _consumption_rows(rows)


def consumption_by_distance(
    db: sqlite3.Connection, vehicle_id: int, prefix: str | None,
) -> list[dict]:
    """Consumption per trip length class; ``bucket`` is the class index."""

    where, params = _trip_where(vehicle_id, prefix)
    cases = " ".join(
        f"WHEN distance_km < {limit} THEN {index}"
        for index, limit in enumerate(DISTANCE_CLASSES)
    )
    rows = db.execute(
        f"""
        SELECT CASE {cases} ELSE {len(DISTANCE_CLASSES)} END AS bucket,
            COUNT(*), SUM(distance_km), SUM(energy_kwh)
        FROM v_trips WHERE {where}
        GROUP BY bucket ORDER BY bucket
        """,
        params,
    ).fetchall()
    return _consumption_rows(rows)


# Net elevation change classes (upper bounds in m) and the minimum trip
# length, so a car park ramp does not count as a mountain pass.
ELEVATION_CLASSES = (-300, -100, -30, 30, 100, 300)
ELEVATION_MIN_TRIP_KM = 5


def consumption_by_elevation(
    db: sqlite3.Connection, vehicle_id: int, prefix: str | None,
) -> list[dict]:
    """Consumption per net elevation change between start and end.

    ``bucket`` is the class index: 0 = more than 300 m down, last = more
    than 300 m up (bounds in ``ELEVATION_CLASSES``).
    """

    where, params = _trip_where(vehicle_id, prefix)
    where += " AND distance_km >= ? AND elevation_change_m IS NOT NULL"
    params.append(ELEVATION_MIN_TRIP_KM)
    cases = " ".join(
        f"WHEN elevation_change_m < {limit} THEN {index}"
        for index, limit in enumerate(ELEVATION_CLASSES)
    )
    rows = db.execute(
        f"""
        SELECT CASE {cases} ELSE {len(ELEVATION_CLASSES)} END AS bucket,
            COUNT(*), SUM(distance_km), SUM(energy_kwh)
        FROM v_trips WHERE {where}
        GROUP BY bucket ORDER BY bucket
        """,
        params,
    ).fetchall()
    return _consumption_rows(rows)


# Preconditioning matters in the cold; short trips would dominate otherwise.
PRECONDITIONING_MAX_TEMP_C = 10
PRECONDITIONING_MIN_TRIP_KM = 5


def preconditioning_comparison(
    db: sqlite3.Connection, vehicle_id: int, prefix: str | None,
) -> list[dict]:
    """Cold trips preconditioned on the grid, from the battery or not at all.

    Only trips with a recorded preconditioning state (since 2.9) count.
    """

    where, params = _trip_where(vehicle_id, prefix)
    temperature = "COALESCE(start_outside_temp_c, avg_outside_temp_c)"
    where += (
        f" AND preconditioned IS NOT NULL AND {temperature} < ?"
        " AND distance_km >= ?"
    )
    params += [PRECONDITIONING_MAX_TEMP_C, PRECONDITIONING_MIN_TRIP_KM]
    rows = db.execute(
        f"""
        SELECT CASE
                WHEN NOT preconditioned THEN 'none'
                WHEN preconditioning_on_grid THEN 'grid'
                ELSE 'battery' END AS bucket,
            COUNT(*), SUM(distance_km), SUM(energy_kwh),
            AVG(CASE WHEN preconditioned THEN preconditioning_minutes END),
            AVG({temperature})
        FROM v_trips WHERE {where}
        GROUP BY bucket
        ORDER BY CASE bucket WHEN 'grid' THEN 0 WHEN 'battery' THEN 1 ELSE 2 END
        """,
        params,
    ).fetchall()
    result = _consumption_rows([row[:4] for row in rows])
    for item, row in zip(result, rows):
        item["average_minutes"] = round(row[4], 0) if row[4] is not None else None
        item["average_temp_c"] = round(row[5], 1) if row[5] is not None else None
    return result


def trips_by_weekday_hour(
    db: sqlite3.Connection, vehicle_id: int, prefix: str | None,
) -> list[dict]:
    """Trip starts per local weekday (0 = Monday) and hour."""

    where, params = _trip_where(vehicle_id, prefix)
    rows = db.execute(
        f"""
        SELECT (CAST(strftime('%w', substr(start_time, 1, 19)) AS INTEGER) + 6) % 7,
            CAST(substr(start_time, 12, 2) AS INTEGER),
            COUNT(*), SUM(distance_km)
        FROM v_trips WHERE {where}
        GROUP BY 1, 2 ORDER BY 1, 2
        """,
        params,
    ).fetchall()
    return [
        {"weekday": weekday, "hour": hour, "trip_count": int(count),
         "distance_km": round(float(distance or 0), 1)}
        for weekday, hour, count, distance in rows
    ]


def climate_coverage(db: sqlite3.Connection, vehicle_id: int, prefix: str | None) -> dict:
    """How many driven trips of a period have an outside temperature."""

    where, params = _trip_where(vehicle_id, prefix)
    row = db.execute(
        f"""
        SELECT COUNT(*),
            SUM(CASE WHEN COALESCE(avg_outside_temp_c, start_outside_temp_c) IS NOT NULL
                THEN 1 ELSE 0 END)
        FROM v_trips WHERE {where}
        """,
        params,
    ).fetchone()
    return {"trip_count": int(row[0] or 0), "with_temperature": int(row[1] or 0)}


def _charge_where(vehicle_id: int, prefix: str | None) -> tuple[str, list]:
    where = "vehicle_id = ? AND include_in_statistics"
    params: list = [int(vehicle_id)]
    if prefix:
        where += " AND start_time >= ? AND start_time < ?"
        params += [prefix, _next_prefix(prefix)]
    return where, params


def charge_totals(
    db: sqlite3.Connection, vehicle_id: int, prefix: str | None = None,
    until: str | None = None,
) -> dict:
    """Totals of counted charges in a period (``until`` as in ``trip_totals``)."""

    where, params = _charge_where(vehicle_id, prefix)
    if until and prefix:
        params[-1] = min(params[-1], until)
    row = db.execute(
        f"""
        SELECT COUNT(*),
            COALESCE(SUM(energy_kwh), 0),
            SUM(billed_kwh),
            SUM(cost_total),
            SUM(CASE WHEN cost_total IS NOT NULL THEN COALESCE(billed_kwh, energy_kwh) END),
            SUM(CASE WHEN loss_kwh IS NOT NULL AND billed_kwh > 0 THEN loss_kwh END),
            SUM(CASE WHEN loss_kwh IS NOT NULL AND billed_kwh > 0 THEN billed_kwh END),
            SUM(CASE WHEN {_CHARGE_PLACE} = 'home' THEN energy_kwh ELSE 0 END),
            SUM(CASE WHEN is_dc THEN energy_kwh ELSE 0 END),
            SUM(is_dc),
            MAX(power_peak_kw)
        FROM v_charges WHERE {where}
        """,
        params,
    ).fetchone()
    (count, energy, billed, cost, priced, loss, loss_base, home, dc_energy,
     dc_count, peak) = row
    energy = float(energy or 0)
    return {
        "charge_count": int(count or 0),
        "energy_kwh": round(energy, 1),
        "billed_kwh": round(float(billed), 1) if billed is not None else None,
        "cost": round(float(cost), 2) if cost is not None else None,
        "price_per_kwh": round(cost / priced, 4) if cost is not None and priced else None,
        "loss_percent": round(loss * 100 / loss_base, 1) if loss is not None and loss_base else None,
        "home_share_percent": round(float(home or 0) * 100 / energy, 0) if energy else None,
        "dc_share_percent": round(float(dc_energy or 0) * 100 / energy, 0) if energy else None,
        "dc_count": int(dc_count or 0),
        "peak_power_kw": peak,
    }


def charge_breakdown(
    db: sqlite3.Connection, vehicle_id: int, period: str, prefix: str | None,
) -> list[dict]:
    """kWh per day, month or year, split into home, work and external."""

    key = _breakdown_key(db, "v_charges", vehicle_id, period)
    where, params = _charge_where(vehicle_id, prefix)
    rows = db.execute(
        f"""
        SELECT {key}, COUNT(*),
            ROUND(SUM(CASE WHEN {_CHARGE_PLACE} = 'home' THEN energy_kwh ELSE 0 END), 1),
            ROUND(SUM(CASE WHEN {_CHARGE_PLACE} = 'work' THEN energy_kwh ELSE 0 END), 1),
            ROUND(SUM(CASE WHEN {_CHARGE_PLACE} = 'external' THEN energy_kwh ELSE 0 END), 1),
            ROUND(SUM(cost_total), 2)
        FROM v_charges WHERE {where} AND {key} IS NOT NULL
        GROUP BY {key} ORDER BY {key}
        """,
        params,
    ).fetchall()
    return [
        {
            "key": label, "charge_count": int(count),
            "home_kwh": float(home or 0), "work_kwh": float(work or 0),
            "external_kwh": float(external or 0),
            "energy_kwh": round(float(home or 0) + float(work or 0) + float(external or 0), 1),
            "cost": cost,
        }
        for label, count, home, work, external, cost in rows
    ]


def period_charges(
    db: sqlite3.Connection, vehicle_id: int, prefix: str | None,
) -> list[dict]:
    """Counted charges of a period with the fields the charging tab lists."""

    where, params = _charge_where(vehicle_id, prefix)
    cursor = db.execute(
        f"""
        SELECT charge_id, start_time, end_time, completion_time, detected_end_time,
            pause_duration_seconds,
            start_soc, end_soc, energy_kwh, billed_kwh, cost_total, currency,
            {_CHARGE_PLACE} AS place, is_dc, charging_type, site_name, provider,
            site_power_kw, latitude, longitude, address, city,
            power_peak_kw, power_average_kw
        FROM v_charges WHERE {where} ORDER BY start_time
        """,
        params,
    )
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def charge_range(db: sqlite3.Connection, vehicle_id: int) -> tuple[str | None, str | None]:
    """First and last local day with a counted charge."""

    row = db.execute(
        "SELECT MIN(day), MAX(day) FROM v_charges "
        "WHERE vehicle_id = ? AND include_in_statistics",
        (int(vehicle_id),),
    ).fetchone()
    return row[0], row[1]


def vehicle_info(db: sqlite3.Connection, vehicle_id: int) -> dict:
    """Master data, financing, warranties, insurance and odometer of a vehicle."""

    vid = (int(vehicle_id),)
    vehicle = (_rows(db, "SELECT vin, name, manufacturer, model, battery_capacity_kwh "
                     "FROM vehicles WHERE vehicle_id = ?", vid) or [{}])[0]
    details = (_rows(db, "SELECT vin, registration_number, make, model, first_registration, "
                     "power_kw FROM vehicle_details WHERE vehicle_id = ?", vid) or [{}])[0]
    financing = _rows(
        db,
        "SELECT financing_type, provider, start_date, end_date, duration_months, "
        "regular_payment, annual_mileage, excess_km_rate, currency "
        "FROM vehicle_financing WHERE vehicle_id = ? ORDER BY start_date DESC LIMIT 1",
        vid,
    )
    warranties = _rows(
        db,
        "SELECT warranty_type, duration_years, mileage_limit_km "
        "FROM vehicle_warranties WHERE vehicle_id = ?",
        vid,
    )
    insurance = _rows(
        db,
        "SELECT provider, valid_from, valid_to FROM vehicle_insurance "
        "WHERE vehicle_id = ? ORDER BY valid_to DESC LIMIT 1",
        vid,
    )
    odometer = db.execute(
        "SELECT json_extract(data, '$.end_odometer') FROM trips WHERE vehicle_id = ? "
        "AND json_extract(data, '$.end_odometer') IS NOT NULL "
        "ORDER BY json_extract(data, '$.start_time') DESC LIMIT 1",
        vid,
    ).fetchone()
    return {
        "vin": details.get("vin") or vehicle.get("vin"),
        "name": vehicle.get("name"),
        "make": details.get("make") or vehicle.get("manufacturer"),
        "model": details.get("model") or vehicle.get("model"),
        "registration_number": details.get("registration_number"),
        "first_registration": details.get("first_registration"),
        "power_kw": details.get("power_kw"),
        "battery_capacity_kwh": vehicle.get("battery_capacity_kwh"),
        "odometer_km": odometer[0] if odometer else None,
        "financing": financing[0] if financing else None,
        "warranties": warranties,
        "insurance": insurance[0] if insurance else None,
    }


def trip_range(db: sqlite3.Connection, vehicle_id: int) -> tuple[str | None, str | None]:
    """First and last local day with a counted trip."""

    row = db.execute(
        "SELECT MIN(day), MAX(day) FROM v_trips "
        "WHERE vehicle_id = ? AND include_in_statistics",
        (int(vehicle_id),),
    ).fetchone()
    return row[0], row[1]


def _next_prefix(prefix: str) -> str:
    """Smallest string after all timestamps that start with ``prefix``."""

    if len(prefix) == 4:
        return f"{int(prefix) + 1:04d}"
    year, month = int(prefix[:4]), int(prefix[5:7])
    if month == 12:
        return f"{year + 1:04d}-01"
    return f"{year:04d}-{month + 1:02d}"
