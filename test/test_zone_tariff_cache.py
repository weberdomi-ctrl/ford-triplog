"""Zone tariff cache: no SQLite in the event loop, same results as before.

Runs without Home Assistant (minimal stubs):
  python -m pytest test/test_zone_tariff_cache.py -v
"""
from __future__ import annotations

import asyncio
import importlib
import sqlite3
import sys
import tempfile
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SRC = Path(__file__).resolve().parents[1] / "custom_components" / "ford_triplog"


def _install_stubs() -> None:
    if "homeassistant" in sys.modules and not getattr(
        sys.modules["homeassistant"], "_ft_stub", False
    ):
        return
    ha = types.ModuleType("homeassistant")
    ha._ft_stub = True
    core = types.ModuleType("homeassistant.core")
    core.HomeAssistant = object
    util = types.ModuleType("homeassistant.util")
    dt = types.ModuleType("homeassistant.util.dt")
    dt.UTC = timezone.utc
    dt.parse_datetime = lambda value: datetime.fromisoformat(value)
    dt.as_local = lambda value: value
    util.dt = dt
    ha.core, ha.util = core, util
    sys.modules.update(
        {
            "homeassistant": ha,
            "homeassistant.core": core,
            "homeassistant.util": util,
            "homeassistant.util.dt": dt,
        }
    )
    # Import component modules without running the integration __init__.
    pkg = types.ModuleType("ft_cache_pkg")
    pkg.__path__ = [str(SRC)]
    sys.modules["ft_cache_pkg"] = pkg


_install_stubs()
costs = importlib.import_module("ft_cache_pkg.charging_costs")
storage_mod = importlib.import_module("ft_cache_pkg.zone_tariff_storage")

ZONE = "zone.home"
LAT, LON = 47.0, 8.0


class FakeHass:
    def __init__(self, root: Path) -> None:
        self.data: dict = {}
        self.config = SimpleNamespace(path=lambda *parts: str(root.joinpath(*parts)))
        zone = SimpleNamespace(
            entity_id=ZONE,
            attributes={"latitude": LAT, "longitude": LON, "radius": 200},
        )
        self.states = SimpleNamespace(async_all=lambda domain: [zone])

    async def async_add_executor_job(self, func, *args):
        return func(*args)


def charge(start: str, **extra):
    return SimpleNamespace(
        start_latitude=LAT,
        start_longitude=LON,
        end_latitude=LAT,
        end_longitude=LON,
        start_time=start,
        **extra,
    )


class ZoneTariffCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.hass = FakeHass(Path(self._tmp.name))
        self.store = storage_mod.ZoneTariffStorage(self.hass)
        self.store.database.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.store._setup_vehicle_tariffs()
        self.calc = costs.FordTriplogChargingCostCalculator(
            self.hass, {costs.CONF_VEHICLE_ID: 2}
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_async(self, coro):
        return asyncio.run(coro)

    def seed_seasonal(self) -> None:
        self.run_async(
            self.store.async_save_vehicle(
                vehicle_id=2, zone_id=ZONE, mode="seasonal", currency="CHF"
            )
        )
        for start, end, price in (
            ("2026-01-01", "2026-03-31", 0.30),
            ("2026-04-01", "2026-09-30", 0.20),
            ("2026-10-01", "2026-12-31", 0.35),
        ):
            self.run_async(
                self.store.async_save_vehicle_period(
                    vehicle_id=2, zone_id=ZONE, period_id=None,
                    valid_from=start, valid_to=end,
                    price_per_kwh=price, currency="CHF",
                )
            )

    def no_sqlite(self):
        return mock.patch.object(
            costs.sqlite3, "connect",
            side_effect=AssertionError("SQLite opened in event loop"),
        )

    def test_cache_matches_direct_read_without_opening_sqlite(self):
        self.seed_seasonal()
        dates = [
            "2026-01-01T08:00:00+00:00", "2026-03-31T23:00:00+00:00",
            "2026-04-01T00:30:00+00:00", "2026-07-15T12:00:00+00:00",
            "2026-12-31T22:00:00+00:00", "2025-12-31T12:00:00+00:00",
        ]
        cached = None
        with self.no_sqlite():
            cached = [self.calc._zone_tariff_for_charge(charge(d)) for d in dates]
        # Drop the cache: the fallback reads SQLite directly (old behaviour).
        self.hass.data.pop(storage_mod._CACHE_KEY)
        direct = [self.calc._zone_tariff_for_charge(charge(d)) for d in dates]
        self.assertEqual(cached, direct)
        self.assertEqual(cached[3], (ZONE, 0.20, "CHF"))
        self.assertIsNone(cached[5])

    def test_writes_refresh_cache(self):
        self.seed_seasonal()
        self.run_async(
            self.store.async_save_vehicle(
                vehicle_id=2, zone_id=ZONE, mode="fixed",
                price_per_kwh=0.25, currency="EUR",
            )
        )
        with self.no_sqlite():
            self.assertEqual(
                self.calc._zone_tariff_for_charge(charge("2026-07-15T12:00:00+00:00")),
                (ZONE, 0.25, "EUR"),
            )

    def test_dynamic_lookups_use_cache(self):
        self.run_async(
            self.store.async_save_vehicle(
                vehicle_id=2, zone_id=ZONE, mode="dynamic",
                price_sensor="sensor.price", energy_sensor="sensor.meter",
                energy_meter_mode="session", currency="CHF",
            )
        )
        with self.no_sqlite():
            self.assertIsNone(
                self.calc._zone_tariff_for_charge(charge("2026-07-15T12:00:00+00:00"))
            )
            self.assertEqual(
                self.calc.dynamic_energy_sensor_for_charge(charge("2026-07-15T12:00:00+00:00")),
                (ZONE, "sensor.meter", "session"),
            )
            self.assertEqual(
                self.calc.dynamic_price_tariff_for_charge(
                    charge(
                        "2026-07-15T12:00:00+00:00",
                        external_meter_zone_id=ZONE,
                        external_meter_entity_id="sensor.meter",
                    )
                ),
                ("sensor.price", "CHF"),
            )

    def test_loader_fills_cache_for_existing_rows(self):
        self.seed_seasonal()
        self.hass.data.pop(storage_mod._CACHE_KEY)
        self.run_async(self.calc.async_load_zone_tariff_cache())
        with self.no_sqlite():
            self.assertEqual(
                self.calc._zone_tariff_for_charge(charge("2026-11-02T10:00:00+00:00")),
                (ZONE, 0.35, "CHF"),
            )

    def test_missing_tables_give_empty_cache(self):
        hass = FakeHass(Path(self._tmp.name) / "fresh")
        store = storage_mod.ZoneTariffStorage(hass)
        store.database.db_path.parent.mkdir(parents=True, exist_ok=True)
        sqlite3.connect(store.database.db_path).close()
        self.run_async(store.async_refresh_vehicle_cache(2))
        self.assertEqual(
            storage_mod.get_cached_vehicle_zone_tariffs(hass, 2),
            {"tariffs": {}, "periods": {}},
        )


if __name__ == "__main__":
    unittest.main()
