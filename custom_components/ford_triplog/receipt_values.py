"""Billing values of a recognized receipt: proposal and transfer to a charge.

Shared by the options flow and the Triplog panel, so both treat home tariffs,
manually entered prices and totals from a receipt the same way.
"""

from __future__ import annotations

from copy import copy
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    CONF_OCR_API_KEY,
    CONF_OCR_ENABLED,
    CONF_OCR_TIMEOUT,
    CONF_OCR_URL,
)
from .ocr_client import FordTriplogOCRClient

# The forms may show the total with two decimals: below half a cent of
# difference the user left the proposed total unchanged.
_TOTAL_TOLERANCE = 0.0051


def _settings(entry: ConfigEntry) -> dict[str, Any]:
    return {**entry.data, **entry.options}


def ocr_enabled(entry: ConfigEntry) -> bool:
    """Return whether OCR is switched on for this vehicle."""

    return bool(_settings(entry).get(CONF_OCR_ENABLED, False))


def ocr_client(hass: HomeAssistant, entry: ConfigEntry) -> FordTriplogOCRClient:
    """Return the client for the OCR service configured for this vehicle."""

    settings = _settings(entry)
    if not settings.get(CONF_OCR_ENABLED, False):
        raise HomeAssistantError("OCR is not enabled")
    return FordTriplogOCRClient(
        async_get_clientsession(hass),
        str(settings.get(CONF_OCR_URL) or ""),
        str(settings.get(CONF_OCR_API_KEY) or ""),
        int(settings.get(CONF_OCR_TIMEOUT, 15)),
    )


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _parser_result(receipt: dict[str, Any]) -> dict[str, Any]:
    result = receipt.get("parser_result")
    return result if isinstance(result, dict) else {}


def receipt_fields(receipt: dict[str, Any]) -> dict[str, Any]:
    """Return the values the parser found on the receipt."""

    fields = _parser_result(receipt).get("fields")
    return fields if isinstance(fields, dict) else {}


def _calculated_total(manager, charge, energy: float | None) -> float | None:
    """Total for a receipt without an amount, such as a wallbox display."""

    if str(charge.cost_source or "").lower() == "manual":
        # A price entered by hand stays, see async_set_billed_energy().
        return _number(charge.cost_total)
    preview = copy(charge)
    preview.begin_manual_cost_edit()
    preview.energy_billed_kwh = energy
    preview.energy_billed_source = "receipt"
    preview.cost_source = "none"
    for name in (
        "cost_total", "energy_cost", "session_fee", "time_fee",
        "blocking_fee", "parking_fee", "other_cost",
    ):
        setattr(preview, name, None)
    manager.cost_calculator.recalculate(preview)
    total = _number(preview.cost_total)
    return None if total is None else round(total, 4)


def receipt_proposal(manager, charge, receipt: dict[str, Any]) -> dict[str, Any]:
    """Return the values to review before they are applied to the charge."""

    fields = receipt_fields(receipt)
    parsed_energy = _number(fields.get("energy_kwh"))
    parsed_total = _number(fields.get("amount_payable"))
    if parsed_total is None:
        parsed_total = _number(fields.get("total"))
    energy = (
        parsed_energy
        if parsed_energy is not None
        else _number(charge.energy_billed_kwh)
    )
    calculated = (
        _calculated_total(manager, charge, energy) if parsed_total is None else None
    )
    return {
        "recognized": parsed_energy is not None or parsed_total is not None,
        "parsed_energy": parsed_energy,
        "parsed_total": parsed_total,
        "energy": energy,
        "total": parsed_total if parsed_total is not None else calculated,
        # The total was not on the receipt: home tariff or the manual price.
        "calculated_total": calculated,
        "currency": str(
            fields.get("currency") or charge.currency or "CHF"
        ).upper(),
        "profile": _parser_result(receipt).get("profile_name"),
        "station": fields.get("station"),
        "start": fields.get("charging_start"),
        "end": fields.get("charging_end"),
    }


async def async_apply_receipt_values(
    manager,
    receipt_storage,
    receipt: dict[str, Any],
    charge,
    *,
    energy: float | None,
    total: float | None,
    currency: str,
):
    """Store reviewed receipt values and mark the receipt as applied."""

    proposal = receipt_proposal(manager, charge, receipt)
    calculated = proposal["calculated_total"]
    # An unchanged calculated total is not a price from the receipt: a changed
    # energy value must calculate it again instead of freezing it.
    explicit_total = total is not None and (
        proposal["parsed_total"] is not None
        or calculated is None
        or abs(total - calculated) > _TOTAL_TOLERANCE
    )
    if explicit_total:
        result = await manager.async_set_cost(
            charge.charge_id,
            currency=currency,
            cost_total=None,
            energy_billed_kwh=energy,
            energy_cost=total,
            session_fee=0.0,
            time_fee=0.0,
            blocking_fee=0.0,
            parking_fee=0.0,
            other_cost=0.0,
            energy_billed_source="receipt",
            cost_source="ocr",
        )
    else:
        result = await manager.async_set_billed_energy(
            charge.charge_id,
            energy_billed_kwh=energy,
            energy_billed_source="receipt",
            replace_ocr_total=True,
        )
    if result.updated:
        saved = result.charge
        await receipt_storage.async_mark_applied(
            receipt["receipt_id"],
            charge_id=charge.charge_id,
            applied_values={
                "energy_billed_kwh": energy,
                "cost_total": _number(saved.cost_total) or 0.0,
                "currency": str(saved.currency or currency).upper(),
            },
        )
    return result
