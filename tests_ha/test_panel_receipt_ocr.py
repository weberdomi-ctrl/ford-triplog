"""Panel: read an attached receipt with OCR, review and apply its values."""
from __future__ import annotations

import pytest

from custom_components.ford_triplog import receipt_values
from custom_components.ford_triplog.const import CONF_OCR_ENABLED, CONF_OCR_URL, DOMAIN
from custom_components.ford_triplog.ocr_client import FordTriplogOCRConnectionError

from .conftest import Car, setup_vehicle
from .test_panel_repair import _call, _charge

CHARGE_ID = "20261226T143052"

CHARGEON = """Quittung
chargeON
autoSense AG
Musterstrasse 1, Musterstadt
Start: 26.12.2026 08:42
Ende: 26.12.2026 08:57
Dauer: 00:14:49
Anzahl (kWh): 12.053
Verbrauchspreis 0.56 CHF 6.77
Freischaltpreis CHF 0.98
Total CHF 7.75
Transaktionsnummer 123456
"""
WALLBOX = "EV Charger\n16A\n32. 47kWh\n03: 02: 00\nCharge complete..."


@pytest.fixture
def car(hass, freezer, clocked_sleep):
    freezer.move_to("2026-12-26 18:00:00+00:00")
    return Car(hass, freezer)


class _Client:
    def __init__(self, text=None, error=None):
        self.text, self.error = text, error

    async def async_analyze(self, **_):
        if self.error:
            raise self.error
        return {"raw_text": self.text, "engine": "test"}


@pytest.fixture
async def panel(hass, car, tmp_path, monkeypatch):
    entry, runtime = await setup_vehicle(hass, car)
    async def attach(charge, text=None, error=None, fields=None):
        await runtime["coordinator"].storage.save_charge(dict(charge))
        source = tmp_path / "receipt.jpg"
        source.write_bytes(b"\xff\xd8\xff\xe0test")
        receipt = await runtime["receipt_storage"].async_import(
            source, target_type="charge", target_id=charge["charge_id"],
        )
        monkeypatch.setattr(
            "custom_components.ford_triplog.panel.ocr_client",
            lambda hass, entry: _Client(text, error),
        )
        if fields is not None:
            # Values as a user profile would extract them.
            original = runtime["receipt_storage"].async_analyze

            async def analyze(receipt_id, client):
                await original(receipt_id, client)
                return await runtime["receipt_storage"]._metadata.update_receipt(
                    receipt_id, {"parser_result": {"profile_name": "Wallbox", "fields": fields}},
                )

            monkeypatch.setattr(runtime["receipt_storage"], "async_analyze", analyze)
        return receipt["receipt_id"]

    async def call(name, **msg):
        from custom_components.ford_triplog import panel as module

        return await _call(
            hass, getattr(module, f"async_{name}"),
            type=f"ford_triplog/logbook/{name}", entry_id=entry.entry_id, **msg,
        )

    async def stored():
        return await runtime["charge_manager"].async_get_charge(CHARGE_ID)

    return runtime, attach, call, stored


def _home_charge(cost, source, **extra):
    return {
        **_charge(CHARGE_ID, "2026-12-26T14:30:49+01:00", "2026-12-26T17:32:46+01:00",
                  30.0, cost, source),
        **extra,
    }


def _home_tariff(monkeypatch, runtime, price=0.3785):
    """Price the charge like a home tariff: billed energy times price."""
    def recalculate(charge):
        energy = charge.energy_billed_kwh or charge.energy_added_kwh
        charge.energy_cost = round(energy * price, 4)
        charge.cost_total = charge.energy_cost
        charge.currency = "CHF"
        charge.cost_source = "home_tariff"

    monkeypatch.setattr(runtime["charge_manager"].cost_calculator, "recalculate", recalculate)


async def test_receipt_with_amount(panel) -> None:
    _, attach, call, stored = panel
    receipt_id = await attach(
        _home_charge(None, "none"), CHARGEON,
        fields={"energy_kwh": 12.053, "total": 7.75, "currency": "CHF", "station": "Musterstadt"},
    )

    read = await call("analyze_receipt", receipt_id=receipt_id)
    assert read.error is None, read.error
    assert read.result["recognized"] is True
    assert (read.result["energy"], read.result["total"]) == (12.053, 7.75)
    assert read.result["calculated_total"] is None
    # Reading alone changes nothing on the charge.
    assert (await stored()).cost_total is None

    applied = await call("apply_receipt", receipt_id=receipt_id,
                         energy_kwh=12.053, cost_total=7.75, currency="CHF")
    assert applied.error is None, applied.error
    charge = await stored()
    assert charge.energy_billed_kwh == 12.053
    assert charge.cost_total == 7.75
    # Activation fee is part of the total and not added again.
    assert not charge.session_fee
    assert charge.cost_source == "ocr"


async def test_wallbox_display_uses_the_home_tariff(panel, monkeypatch) -> None:
    runtime, attach, call, stored = panel
    _home_tariff(monkeypatch, runtime)
    receipt_id = await attach(
        _home_charge(11.355, "home_tariff"), WALLBOX, fields={"energy_kwh": 32.47},
    )

    read = await call("analyze_receipt", receipt_id=receipt_id)
    assert read.result["parsed_total"] is None
    assert read.result["total"] == pytest.approx(12.2899)

    # Energy corrected, proposed total untouched (shown with two decimals):
    # calculated again.
    await call("apply_receipt", receipt_id=receipt_id,
               energy_kwh=33.0, cost_total=12.29, currency="CHF")
    charge = await stored()
    assert charge.energy_billed_kwh == 33.0
    assert charge.cost_total == pytest.approx(33.0 * 0.3785, abs=0.001)
    assert charge.cost_source == "home_tariff"


async def test_manual_price_stays(panel, monkeypatch) -> None:
    runtime, attach, call, stored = panel
    _home_tariff(monkeypatch, runtime)
    receipt_id = await attach(
        _home_charge(20.0, "manual"), WALLBOX, fields={"energy_kwh": 32.47},
    )

    read = await call("analyze_receipt", receipt_id=receipt_id)
    assert read.result["total"] == 20.0
    await call("apply_receipt", receipt_id=receipt_id,
               energy_kwh=32.47, cost_total=20.0, currency="CHF")
    charge = await stored()
    assert (charge.energy_billed_kwh, charge.cost_total, charge.cost_source) == (32.47, 20.0, "manual")


async def test_nothing_recognized_and_ocr_errors(panel) -> None:
    _, attach, call, stored = panel
    receipt_id = await attach(_home_charge(11.355, "home_tariff"), "Hello")
    read = await call("analyze_receipt", receipt_id=receipt_id)
    assert read.error is None and read.result["recognized"] is False

    receipt_id = await attach(
        _home_charge(11.355, "home_tariff"), error=FordTriplogOCRConnectionError("offline"),
    )
    failed = await call("analyze_receipt", receipt_id=receipt_id)
    assert failed.error == ("ocr_failed", "offline")
    # The receipt stays attached.
    assert (await stored()).cost_total == pytest.approx(11.355)


async def test_invalid_requests(panel) -> None:
    _, attach, call, _ = panel
    receipt_id = await attach(_home_charge(11.355, "home_tariff"), "Hello")
    assert (await call("analyze_receipt", receipt_id="missing")).error[0] == "not_found"
    for energy, total in ((-1.0, 1.0), (float("nan"), 1.0), (1.0, float("inf"))):
        bad = await call("apply_receipt", receipt_id=receipt_id,
                         energy_kwh=energy, cost_total=total, currency="CHF")
        assert bad.error[0] == "invalid_format"


async def test_ocr_settings_of_the_vehicle(hass) -> None:
    from homeassistant.exceptions import HomeAssistantError
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    off = MockConfigEntry(domain=DOMAIN)
    assert receipt_values.ocr_enabled(off) is False
    with pytest.raises(HomeAssistantError):
        receipt_values.ocr_client(hass, off)

    # Options win over the data of the config entry.
    on = MockConfigEntry(
        domain=DOMAIN, data={CONF_OCR_ENABLED: False},
        options={CONF_OCR_ENABLED: True, CONF_OCR_URL: "http://ocr.test:9080"},
    )
    assert receipt_values.ocr_enabled(on) is True
    assert receipt_values.ocr_client(hass, on) is not None
