"""Panel charging tab: charging statistics per month, year and overall."""
from __future__ import annotations

import pytest

from .conftest import HOME, Car, setup_vehicle
from .test_panel_zones import _Connection


@pytest.fixture
def car(hass, freezer, clocked_sleep):
    freezer.move_to("2026-12-19 10:00:00+00:00")
    return Car(hass, freezer)


def _charge(charge_id, start, end, kwh, cost, source, *, billed=None, dc=False,
            site=None, operator=None, position=HOME, loss=None, soc=(40, 80), **extra):
    return {
        "charge_id": charge_id, "start_time": start, "end_time": end,
        "start_soc": soc[0], "end_soc": soc[1], "energy_added_kwh": kwh,
        "energy_billed_kwh": billed, "charging_loss_kwh": loss,
        "cost_total": cost, "currency": "CHF", "cost_source": source,
        "charging_type": "DC_FAST" if dc else "AC_BASIC",
        "charging_site_name": site, "charging_site_operator": operator,
        "start_latitude": position[0], "start_longitude": position[1],
        "start_address": {"display_name": "Bahnhofplatz, 8640 Rapperswil", "city": "Rapperswil"},
        **extra,
    }


ROAD = (47.2310, 8.6720)


async def _statistics(hass, **query):
    from custom_components.ford_triplog.panel import async_charging_statistics

    connection = _Connection()
    async_charging_statistics(hass, connection, {"id": 1, "type": "ford_triplog/charging_statistics", **query})
    await hass.async_block_till_done(wait_background_tasks=True)
    return connection


async def test_charging_statistics(hass, car) -> None:
    await hass.config.async_update(latitude=HOME[0], longitude=HOME[1], location_name="Home")
    entry, runtime = await setup_vehicle(hass, car)
    storage = runtime["coordinator"].storage
    charges = [
        _charge("20261118T180000", "2026-11-18T18:00:00+01:00", "2026-11-18T21:00:00+01:00",
                30.0, 11.4, "home_tariff", billed=32.0, loss=2.0),
        # After 19 November: not in the comparison with 1-19 December.
        _charge("20261125T180000", "2026-11-25T18:00:00+01:00", "2026-11-25T21:00:00+01:00",
                30.0, 11.4, "home_tariff", billed=32.0),
        _charge("20261202T180000", "2026-12-02T18:00:00+01:00", "2026-12-02T21:30:00+01:00",
                32.0, 12.1, "home_tariff", billed=34.5, loss=2.5),
        _charge("20261216T184900", "2026-12-16T18:49:00+01:00", "2026-12-16T19:05:00+01:00",
                18.2, 6.5, "ocr", dc=True, site="Electra Wädenswil", operator="Electra", position=ROAD,
                soc=(55, 80)),
        _charge("20261218T070000", "2026-12-18T07:00:00+01:00", "2026-12-18T07:15:00+01:00",
                17.5, 6.22, "ocr", dc=True, site="Electra Wädenswil", operator="Electra", position=ROAD,
                soc=(28, 51)),
        _charge("20261219T121847", "2026-12-19T12:18:00+01:00", "2026-12-19T15:52:00+01:00",
                32.09, 13.06, "home_tariff", billed=34.51, loss=2.42, pause_duration_seconds=1020,
                site="Home", operator="Home"),
    ]
    charges += [
        # At home without the home tariff (before it was set up).
        _charge("20260828T120000", "2026-08-28T12:00:00+02:00", "2026-08-28T15:00:00+02:00",
                25.0, 6.0, "manual", site="Bahnhofplatz 1, 8640 Rapperswil"),
        # On the road without operator or site name: the town stands for it.
        _charge("20260830T120000", "2026-08-30T12:00:00+02:00", "2026-08-30T12:30:00+02:00",
                20.0, 9.0, "ocr", position=(47.30, 8.60)),
    ]
    for charge in charges:
        assert await storage.save_charge(dict(charge))
    database = storage.database
    await database.save_charge_power_curve(
        "20261216T184900", {"samples": []},
        {"status": "complete", "power_peak_kw": 74.2, "power_average_kw": 69.2,
         "power_energy_kwh": 18.2, "power_sample_count": 13},
    )

    result = await _statistics(hass, entry_id=entry.entry_id, period="month", key="2026-12")
    assert result.error is None, result.error
    data = result.result
    totals = data["totals"]
    assert totals["charge_count"] == 4
    assert totals["energy_kwh"] == pytest.approx(99.8, abs=0.05)
    assert totals["cost"] == pytest.approx(37.88)
    assert totals["dc_count"] == 2
    assert totals["dc_share_percent"] == round(35.7 * 100 / 99.79)
    assert totals["home_share_percent"] == round(64.09 * 100 / 99.79)
    assert totals["loss_percent"] == pytest.approx(round(4.92 * 100 / 69.01, 1))
    assert totals["peak_power_kw"] == 74.2
    # Running month: compared with 1-19 November only.
    assert data["previous_until"] == "2026-11-20"
    assert data["previous_totals"]["charge_count"] == 1

    days = {row["key"]: row for row in data["breakdown"]}
    assert days["2026-12-16"]["external_kwh"] == 18.2
    assert days["2026-12-19"]["home_kwh"] == 32.1

    places = {item["name"]: item for item in data["top_places"]}
    assert places["Home"]["count"] == 2
    assert places["Electra Wädenswil"]["count"] == 2
    providers = {item["name"]: item for item in data["top_providers"]}
    # Home tariff wins over a stored site operator.
    assert providers["@home"]["count"] == 2
    electra = providers["Electra"]
    assert electra["price_per_kwh"] == pytest.approx(round(12.72 / 35.7, 4))
    assert electra["peak_kw"] == 74.2
    # Curve average where recorded, else energy over transfer time (15 min).
    assert electra["average_kw"] == pytest.approx((69.2 + 70.0) / 2, abs=0.05)

    assert data["largest_charges"][0]["charge_id"] == "20261219T121847"
    fastest = data["fastest_charges"]
    assert [c["charge_id"] for c in fastest[:2]] == ["20261218T070000", "20261216T184900"]
    # Pauses do not count: 214 min connected, 17 min paused.
    home_19 = next(c for c in data["largest_charges"] if c["charge_id"] == "20261219T121847")
    assert home_19["duration_seconds"] == (214 - 17) * 60

    overall = await _statistics(hass, entry_id=entry.entry_id, period="all")
    assert overall.result["totals"]["charge_count"] == 8
    assert overall.result["previous_totals"] is None
    # One year of data: the overall view shows months.
    assert [row["key"] for row in overall.result["breakdown"]] == ["2026-08", "2026-11", "2026-12"]
    providers = {item["name"]: item for item in overall.result["top_providers"]}
    assert providers["@home"]["count"] == 5
    assert providers["Rapperswil"]["count"] == 1
    assert "?" not in providers


async def test_invalid_period(hass, car) -> None:
    entry, _runtime = await setup_vehicle(hass, car)
    bad = await _statistics(hass, entry_id=entry.entry_id, period="week")
    assert bad.error[0] == "invalid_format"
