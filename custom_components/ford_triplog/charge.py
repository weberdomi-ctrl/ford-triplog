"""
Ford Triplog

Charge object.

Version: 2.4.0
Release: 2.4.0
"""

from __future__ import annotations

from typing import Any

from homeassistant.util import dt as dt_util

from .const import CHARGE_SCHEMA_VERSION, GENERATOR, VERSION
from .utils import optional_float


class Charge:
    """Represents one charging session."""

    def __init__(self) -> None:
        self.schema: int = CHARGE_SCHEMA_VERSION
        self.charge_id: str | None = None
        self.created: str | None = None

        self.start_time: str | None = None
        self.end_time: str | None = None

        # Locally detected timestamps are retained even when Ford Last Charge
        # later supplies the canonical session timestamps.
        self.detected_start_time: str | None = None
        self.detected_end_time: str | None = None

        self.start_soc: float | None = None
        self.end_soc: float | None = None

        # Charging-SOC provenance. The first live value is never discarded; a
        # later stable value may be preferred locally and Ford Last Charge may
        # still become the canonical session SOC after completion.
        self.initial_start_soc: float | None = None
        self.stabilized_start_soc: float | None = None
        self.stabilized_start_soc_time: str | None = None
        self.start_soc_source: str = "live_initial"
        self.completion_soc: float | None = None
        self.completion_time: str | None = None
        self.end_soc_source: str = "live"
        self.fordpass_start_soc: float | None = None
        self.fordpass_end_soc: float | None = None

        # Snapshot values from the configured charging-status entity. These
        # are deliberately separate from Ford Last Charge because Ford Connect
        # can publish them at different times.
        self.charging_type: str | None = None
        self.charger_energy_output_kwh: float | None = None
        # When a Ford remains plugged in after reaching its target SOC, a
        # later preconditioning event can start a second energy-transfer
        # segment while the physical plug session is still the same charge.
        # Keep already completed segment energy separate from the raw current
        # segment counter so the charging-status total can be accumulated.
        self.charging_energy_accumulated_kwh: float = 0.0
        self.charging_resume_count: int = 0
        self.pause_count: int = 0
        self.pause_started_at: str | None = None
        self.pause_duration_seconds: float = 0.0
        # Wait for the first meaningful counter change after resuming.
        self.charging_resume_pending: bool = False
        self.last_live_charging_soc: float | None = None
        self.last_live_charging_status: str | None = None
        self.last_live_charging_updated_at: str | None = None

        self.start_latitude: float | None = None
        self.start_longitude: float | None = None

        self.end_latitude: float | None = None
        self.end_longitude: float | None = None

        self.start_address: dict[str, Any] | None = None
        self.end_address: dict[str, Any] | None = None

        self.manual_location: str | None = None
        self.notes: str | None = None
        self.tags: list[str] = []
        self.auto_memo: str | None = None

        self.trip_id: str | None = None
        self.previous_trip_id: str | None = None

        self.charging_site_id: str | None = None
        self.charging_site_name: str | None = None
        self.charging_site_brand: str | None = None
        self.charging_site_operator: str | None = None
        self.charging_site_network: str | None = None
        self.charging_site_power_kw: list[float] = []
        self.charging_site_capacity: list[str] = []
        self.charging_site_connectors: list[str] = []
        self.charging_site_quality: str | None = None
        self.charging_site_type: str | None = None
        self.charging_site_distance_m: float | None = None

        # FordPass Last Charge data is initially retained as a complete raw
        # snapshot. Field-by-field normalization follows in the next phase.
        self.fordpass_last_charge: dict[str, Any] | None = None
        # Stable FordPass session ID from the charge log (energy transfer
        # log). Links this charge to exactly one FordPass dataset.
        self.fordpass_charge_id: str | None = None
        # Summary of the recorded charging power curve (kW). The samples
        # themselves live in the charge_power_curves table.
        self.power_peak_kw: float | None = None
        self.power_average_kw: float | None = None
        self.power_energy_kwh: float | None = None
        self.power_sample_count: int = 0
        self.last_charge_baseline_signature: str | None = None
        self.fordpass_pending: bool = False
        self.data_source: str = "local"

        self.energy_added_kwh: float | None = None
        self.energy_added_kwh_fordpass: float | None = None
        self.energy_added_kwh_charging_status: float | None = None
        self.energy_added_kwh_calculated: float | None = None
        self.energy_source: str = "soc_calculated"

        # Billed energy and charging losses
        self.energy_billed_kwh: float | None = None
        self.energy_billed_source: str = "none"
        # External HA grid meter for optional dynamic tariff, per charge.
        # The counter snapshots are persisted so delayed FordPass completion
        # and Home Assistant restarts cannot replace the original endpoint.
        self.external_meter_entity_id: str | None = None
        self.external_meter_zone_id: str | None = None
        self.external_meter_kind: str | None = None
        self.external_meter_mode: str = "auto"
        self.external_meter_start_kwh: float | None = None
        self.external_meter_last_kwh: float | None = None
        self.external_meter_end_kwh: float | None = None
        self.external_meter_reset_seen: bool = False
        self.external_meter_end_captured: bool = False
        # R7: real dynamic tariff price snapshots, captured during the
        # charging session and persisted along with the current charge.
        self.dynamic_price_sensor: str | None = None
        self.dynamic_price_currency: str | None = None
        self.dynamic_price_samples: list[dict[str, Any]] = []
        self.dynamic_price_valid: bool = False
        self.dynamic_price_finished: bool = False
        self.dynamic_price_failure_reason: str | None = None
        self.dynamic_meter_pricing_applied: bool = False
        self.dynamic_meter_allocation_method: str | None = None
        self.dynamic_price_steps: list[dict[str, Any]] = []
        self.charging_loss_kwh: float | None = None
        self.charging_loss_percent: float | None = None

        # Charging costs
        self.energy_cost: float | None = None
        self.session_fee: float | None = None
        self.time_fee: float | None = None
        self.blocking_fee: float | None = None
        self.parking_fee: float | None = None
        self.other_cost: float | None = None

        self.cost_total: float | None = None
        self.currency: str | None = None
        self.energy_price_per_kwh: float | None = None
        self.effective_price_per_kwh: float | None = None

        # Backward-compatible alias for effective_price_per_kwh.
        self.price_per_kwh: float | None = None

        self.cost_source: str = "none"
        self.cost_verified: bool = False
        self.cost_finalized: bool = False
        self._finalized_cost_snapshot: dict[str, Any] | None = None
        self.receipt_filename: str | None = None

        self.include_in_statistics: bool = True
        self.exclusion_reason: str | None = None


    def start(
        self,
        soc,
        latitude,
        longitude,
        address,
    ) -> None:
        now = dt_util.now()

        self.charge_id = now.strftime("%Y%m%dT%H%M%S")
        self.created = now.isoformat()
        self.start_time = now.isoformat()
        self.detected_start_time = self.start_time

        self.start_soc = optional_float(soc)
        self.initial_start_soc = self.start_soc
        self.start_soc_source = "live_initial"

        self.start_latitude = latitude
        self.start_longitude = longitude

        self.start_address = address

    def finish(
        self,
        soc,
        latitude,
        longitude,
        address,
    ) -> None:
        self.end_time = dt_util.now().isoformat()
        self.detected_end_time = self.end_time

        self.end_soc = optional_float(soc)
        self.end_soc_source = "live"

        self.end_latitude = latitude
        self.end_longitude = longitude

        self.end_address = address

    # Only explicit user actions may replace a finalized cost snapshot.
    _FROZEN_COST_FIELDS = (
        "energy_cost", "session_fee", "time_fee", "blocking_fee",
        "parking_fee", "other_cost", "cost_total", "currency",
        "energy_price_per_kwh", "effective_price_per_kwh", "price_per_kwh",
        "cost_source", "cost_verified",
    )

    def finalize_costs(self) -> None:
        """Freeze the costs of a completed charging session."""
        self.recalculate_costs()
        self.cost_finalized = True
        self._finalized_cost_snapshot = {
            key: getattr(self, key) for key in self._FROZEN_COST_FIELDS
        }

    def begin_manual_cost_edit(self) -> None:
        """Allow an explicit user edit, not an automatic recalculation."""
        self.cost_finalized = False
        self._finalized_cost_snapshot = None

    def recalculate_costs(self) -> None:
        """Recalculate billed energy, charging losses and cost values."""

        frozen = self._finalized_cost_snapshot if self.cost_finalized else None

        self.energy_billed_kwh = self._optional_non_negative_float(
            self.energy_billed_kwh
        )
        self.energy_billed_source = str(
            self.energy_billed_source or "none"
        ).strip().lower()
        if self.energy_billed_source not in {
            "none",
            "manual",
            "receipt",
            "ocr",
            "meter",
            "estimated",
        }:
            self.energy_billed_source = "none"

        self.energy_cost = self._optional_non_negative_float(
            self.energy_cost
        )
        self.session_fee = self._optional_non_negative_float(
            self.session_fee
        )
        self.time_fee = self._optional_non_negative_float(
            self.time_fee
        )
        self.blocking_fee = self._optional_non_negative_float(
            self.blocking_fee
        )
        self.parking_fee = self._optional_non_negative_float(
            self.parking_fee
        )
        self.other_cost = self._optional_non_negative_float(
            self.other_cost
        )
        self.cost_total = self._optional_non_negative_float(
            self.cost_total
        )

        if self.currency is not None:
            normalized_currency = str(self.currency).strip().upper()
            self.currency = normalized_currency or None

        self.cost_source = str(self.cost_source or "none").strip().lower()
        if self.cost_source not in {
            "none",
            "manual",
            "ocr",
            "home_tariff",
            "work_tariff",
        }:
            self.cost_source = "none"

        self.cost_verified = bool(self.cost_verified)

        if self.receipt_filename is not None:
            normalized_filename = str(self.receipt_filename).strip()
            self.receipt_filename = normalized_filename or None

        cost_components = (
            self.energy_cost,
            self.session_fee,
            self.time_fee,
            self.blocking_fee,
            self.parking_fee,
            self.other_cost,
        )

        if any(value is not None for value in cost_components):
            self.cost_total = round(
                sum(value or 0.0 for value in cost_components),
                4,
            )

        added_energy = self._optional_non_negative_float(
            self.energy_added_kwh
        )

        self.charging_loss_kwh = None
        self.charging_loss_percent = None

        if (
            self.energy_billed_kwh is not None
            and added_energy is not None
            and self.energy_billed_kwh > 0
        ):
            raw_loss = round(
                self.energy_billed_kwh - added_energy,
                4,
            )

            # Ignore small measurement differences and never report
            # negative charging losses.
            LOSS_TOLERANCE_KWH = 0.2

            if raw_loss <= LOSS_TOLERANCE_KWH:
                self.charging_loss_kwh = 0.0
                self.charging_loss_percent = 0.0
            else:
                self.charging_loss_kwh = raw_loss
                self.charging_loss_percent = round(
                    raw_loss
                    / self.energy_billed_kwh
                    * 100,
                    2,
                )

        pricing_energy = (
            self.energy_billed_kwh
            if self.energy_billed_kwh is not None
            and self.energy_billed_kwh > 0
            else added_energy
        )

        self.energy_price_per_kwh = None
        self.effective_price_per_kwh = None
        self.price_per_kwh = None

        if pricing_energy is not None and pricing_energy > 0:
            if self.energy_cost is not None:
                self.energy_price_per_kwh = round(
                    self.energy_cost / pricing_energy,
                    4,
                )

            if self.cost_total is not None:
                self.effective_price_per_kwh = round(
                    self.cost_total / pricing_energy,
                    4,
                )
                self.price_per_kwh = self.effective_price_per_kwh

        memo_parts: list[str] = []
        if self.charging_type:
            memo_parts.append(str(self.charging_type))
        if self.start_soc is not None and self.end_soc is not None:
            try:
                start_soc = float(self.start_soc)
                end_soc = float(self.end_soc)
                memo_parts.append(
                    f"SOC {start_soc:g} → {end_soc:g} % "
                    f"({end_soc - start_soc:+g} %)"
                )
            except (TypeError, ValueError):
                pass
        if added_energy is not None:
            memo_parts.append(f"vehicle {added_energy:.2f} kWh")
        if self.energy_billed_kwh is not None:
            memo_parts.append(f"billed {self.energy_billed_kwh:.2f} kWh")
        if self.charging_loss_kwh is not None:
            loss_text = f"loss {self.charging_loss_kwh:.2f} kWh"
            if self.charging_loss_percent is not None:
                loss_text += f" ({self.charging_loss_percent:.1f} %)"
            memo_parts.append(loss_text)
        self.auto_memo = " · ".join(memo_parts) or None

        if frozen is not None:
            for key, value in frozen.items():
                setattr(self, key, value)

    @staticmethod
    def _optional_non_negative_float(
        value: Any,
    ) -> float | None:
        """Return one optional non-negative float."""

        if value is None or isinstance(value, bool):
            return None

        try:
            normalized = float(value)
        except (TypeError, ValueError):
            return None

        return max(0.0, normalized)

    def to_dict(self) -> dict[str, Any]:
        """Return the charging session as a serializable dictionary."""

        self.recalculate_costs()

        return {
            "schema": self.schema,
            "charge_id": self.charge_id,
            "created": self.created,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "detected_start_time": self.detected_start_time,
            "detected_end_time": self.detected_end_time,
            "start_soc": self.start_soc,
            "end_soc": self.end_soc,
            "initial_start_soc": self.initial_start_soc,
            "stabilized_start_soc": self.stabilized_start_soc,
            "stabilized_start_soc_time": self.stabilized_start_soc_time,
            "start_soc_source": self.start_soc_source,
            "completion_soc": self.completion_soc,
            "completion_time": self.completion_time,
            "end_soc_source": self.end_soc_source,
            "fordpass_start_soc": self.fordpass_start_soc,
            "fordpass_end_soc": self.fordpass_end_soc,
            "charging_type": self.charging_type,
            "charger_energy_output_kwh": self.charger_energy_output_kwh,
            "charging_energy_accumulated_kwh": (
                self.charging_energy_accumulated_kwh
            ),
            "charging_resume_count": self.charging_resume_count,
            "pause_count": self.pause_count,
            "was_paused": self.pause_count > 0,
            "pause_started_at": self.pause_started_at,
            "pause_duration_seconds": self.pause_duration_seconds,
            "charging_resume_pending": self.charging_resume_pending,
            "last_live_charging_soc": self.last_live_charging_soc,
            "last_live_charging_status": self.last_live_charging_status,
            "last_live_charging_updated_at": (
                self.last_live_charging_updated_at
            ),
            "start_latitude": self.start_latitude,
            "start_longitude": self.start_longitude,
            "end_latitude": self.end_latitude,
            "end_longitude": self.end_longitude,
            "start_address": self.start_address,
            "end_address": self.end_address,
            "manual_location": self.manual_location,
            "notes": self.notes,
            "tags": self.tags,
            "auto_memo": self.auto_memo,
            "trip_id": self.trip_id,
            "previous_trip_id": self.previous_trip_id,
            "charging_site_id": self.charging_site_id,
            "charging_site_name": self.charging_site_name,
            "charging_site_brand": self.charging_site_brand,
            "charging_site_operator": self.charging_site_operator,
            "charging_site_network": self.charging_site_network,
            "charging_site_power_kw": self.charging_site_power_kw,
            "charging_site_capacity": self.charging_site_capacity,
            "charging_site_connectors": self.charging_site_connectors,
            "charging_site_quality": self.charging_site_quality,
            "charging_site_type": self.charging_site_type,
            "charging_site_distance_m": self.charging_site_distance_m,
            "fordpass_last_charge": self.fordpass_last_charge,
            "fordpass_charge_id": self.fordpass_charge_id,
            "power_peak_kw": self.power_peak_kw,
            "power_average_kw": self.power_average_kw,
            "power_energy_kwh": self.power_energy_kwh,
            "power_sample_count": self.power_sample_count,
            "last_charge_baseline_signature": (
                self.last_charge_baseline_signature
            ),
            "fordpass_pending": self.fordpass_pending,
            "data_source": self.data_source,
            "energy_added_kwh": self.energy_added_kwh,
            "energy_added_kwh_fordpass": self.energy_added_kwh_fordpass,
            "energy_added_kwh_charging_status": (
                self.energy_added_kwh_charging_status
            ),
            "energy_added_kwh_calculated": (
                self.energy_added_kwh_calculated
            ),
            "energy_source": self.energy_source,
            "energy_billed_kwh": self.energy_billed_kwh,
            "energy_billed_source": self.energy_billed_source,
            "external_meter_entity_id": self.external_meter_entity_id,
            "external_meter_zone_id": self.external_meter_zone_id,
            "external_meter_kind": self.external_meter_kind,
            "external_meter_mode": self.external_meter_mode,
            "external_meter_start_kwh": self.external_meter_start_kwh,
            "external_meter_last_kwh": self.external_meter_last_kwh,
            "external_meter_end_kwh": self.external_meter_end_kwh,
            "external_meter_reset_seen": self.external_meter_reset_seen,
            "external_meter_end_captured": self.external_meter_end_captured,
            "dynamic_price_sensor": self.dynamic_price_sensor,
            "dynamic_price_currency": self.dynamic_price_currency,
            "dynamic_price_samples": self.dynamic_price_samples,
            "dynamic_price_valid": self.dynamic_price_valid,
            "dynamic_price_finished": self.dynamic_price_finished,
            "dynamic_price_failure_reason": self.dynamic_price_failure_reason,
            "dynamic_meter_pricing_applied": self.dynamic_meter_pricing_applied,
            "dynamic_meter_allocation_method": self.dynamic_meter_allocation_method,
            "dynamic_price_steps": self.dynamic_price_steps,
            "charging_loss_kwh": self.charging_loss_kwh,
            "charging_loss_percent": self.charging_loss_percent,
            "energy_cost": self.energy_cost,
            "session_fee": self.session_fee,
            "time_fee": self.time_fee,
            "blocking_fee": self.blocking_fee,
            "parking_fee": self.parking_fee,
            "other_cost": self.other_cost,
            "cost_total": self.cost_total,
            "currency": self.currency,
            "energy_price_per_kwh": self.energy_price_per_kwh,
            "effective_price_per_kwh": self.effective_price_per_kwh,
            "price_per_kwh": self.price_per_kwh,
            "cost_source": self.cost_source,
            "cost_verified": self.cost_verified,
            "cost_finalized": self.cost_finalized,
            "receipt_filename": self.receipt_filename,
            "include_in_statistics": self.include_in_statistics,
            "exclusion_reason": self.exclusion_reason,
            "generator": GENERATOR,
            "version": VERSION,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Charge":
        """Create a charging session from stored data."""
        charge = cls()

        try:
            charge.schema = max(
                int(data.get("schema", CHARGE_SCHEMA_VERSION)),
                CHARGE_SCHEMA_VERSION,
            )
        except (TypeError, ValueError):
            charge.schema = CHARGE_SCHEMA_VERSION
        charge.charge_id = data.get("charge_id")
        charge.created = data.get("created")

        charge.start_time = data.get("start_time")
        charge.end_time = data.get("end_time")
        charge.detected_start_time = data.get(
            "detected_start_time",
            charge.start_time,
        )
        charge.detected_end_time = data.get(
            "detected_end_time",
            charge.end_time,
        )

        charge.start_soc = data.get("start_soc")
        charge.end_soc = data.get("end_soc")
        charge.initial_start_soc = data.get(
            "initial_start_soc",
            charge.start_soc,
        )
        charge.stabilized_start_soc = data.get("stabilized_start_soc")
        charge.stabilized_start_soc_time = data.get(
            "stabilized_start_soc_time"
        )
        charge.start_soc_source = data.get(
            "start_soc_source",
            "live_initial",
        )
        charge.completion_soc = data.get(
            "completion_soc",
            charge.end_soc,
        )
        charge.completion_time = data.get("completion_time")
        charge.end_soc_source = data.get(
            "end_soc_source",
            "live",
        )
        charge.fordpass_start_soc = data.get("fordpass_start_soc")
        charge.fordpass_end_soc = data.get("fordpass_end_soc")
        charge.charging_type = data.get("charging_type")
        charge.charger_energy_output_kwh = data.get(
            "charger_energy_output_kwh"
        )
        try:
            charge.charging_energy_accumulated_kwh = max(
                0.0,
                float(data.get("charging_energy_accumulated_kwh", 0.0) or 0.0),
            )
        except (TypeError, ValueError):
            charge.charging_energy_accumulated_kwh = 0.0
        try:
            charge.charging_resume_count = max(
                0,
                int(data.get("charging_resume_count", 0) or 0),
            )
        except (TypeError, ValueError):
            charge.charging_resume_count = 0
        try:
            charge.pause_count = max(0, int(data.get("pause_count", 0) or 0))
        except (TypeError, ValueError):
            charge.pause_count = 0
        charge.pause_started_at = data.get("pause_started_at")
        try:
            charge.pause_duration_seconds = max(
                0.0, float(data.get("pause_duration_seconds", 0.0) or 0.0)
            )
        except (TypeError, ValueError):
            charge.pause_duration_seconds = 0.0
        charge.charging_resume_pending = bool(
            data.get("charging_resume_pending", False)
        )
        charge.last_live_charging_soc = data.get(
            "last_live_charging_soc"
        )
        charge.last_live_charging_status = data.get(
            "last_live_charging_status"
        )
        charge.last_live_charging_updated_at = data.get(
            "last_live_charging_updated_at"
        )

        charge.start_latitude = data.get("start_latitude")
        charge.start_longitude = data.get("start_longitude")

        charge.end_latitude = data.get("end_latitude")
        charge.end_longitude = data.get("end_longitude")

        charge.start_address = data.get("start_address")
        charge.end_address = data.get("end_address")

        charge.manual_location = data.get("manual_location")
        charge.notes = data.get("notes")
        charge.tags = data.get("tags", [])
        charge.auto_memo = data.get("auto_memo")

        charge.trip_id = data.get("trip_id")
        charge.previous_trip_id = data.get("previous_trip_id")

        charge.charging_site_id = data.get("charging_site_id")
        charge.charging_site_name = data.get("charging_site_name")
        charge.charging_site_brand = data.get("charging_site_brand")
        charge.charging_site_operator = data.get("charging_site_operator")
        charge.charging_site_network = data.get("charging_site_network")
        charge.charging_site_power_kw = data.get("charging_site_power_kw", [])
        charge.charging_site_capacity = data.get("charging_site_capacity", [])
        charge.charging_site_connectors = data.get("charging_site_connectors", [])
        charge.charging_site_quality = data.get("charging_site_quality")
        charge.charging_site_type = data.get("charging_site_type")
        charge.charging_site_distance_m = data.get("charging_site_distance_m")

        charge.fordpass_last_charge = data.get("fordpass_last_charge")
        charge.fordpass_charge_id = data.get("fordpass_charge_id")
        charge.power_peak_kw = data.get("power_peak_kw")
        charge.power_average_kw = data.get("power_average_kw")
        charge.power_energy_kwh = data.get("power_energy_kwh")
        try:
            charge.power_sample_count = int(data.get("power_sample_count") or 0)
        except (TypeError, ValueError):
            charge.power_sample_count = 0
        charge.last_charge_baseline_signature = data.get(
            "last_charge_baseline_signature"
        )
        charge.fordpass_pending = bool(
            data.get("fordpass_pending", False)
        )
        charge.data_source = data.get("data_source", "local")

        charge.energy_added_kwh = data.get("energy_added_kwh")
        charge.energy_added_kwh_fordpass = data.get(
            "energy_added_kwh_fordpass"
        )
        charge.energy_added_kwh_charging_status = data.get(
            "energy_added_kwh_charging_status",
            charge.charger_energy_output_kwh,
        )
        charge.energy_added_kwh_calculated = data.get(
            "energy_added_kwh_calculated"
        )
        charge.energy_source = data.get(
            "energy_source",
            (
                "ford_last_charge"
                if charge.energy_added_kwh_fordpass is not None
                else "charging_status"
                if charge.energy_added_kwh_charging_status is not None
                else "soc_calculated"
            ),
        )

        charge.energy_billed_kwh = data.get("energy_billed_kwh")
        charge.energy_billed_source = data.get(
            "energy_billed_source",
            "none",
        )
        charge.external_meter_entity_id = data.get("external_meter_entity_id")
        charge.external_meter_zone_id = data.get("external_meter_zone_id")
        charge.external_meter_kind = data.get("external_meter_kind")
        charge.external_meter_mode = data.get("external_meter_mode") or "auto"
        charge.external_meter_start_kwh = data.get("external_meter_start_kwh")
        charge.external_meter_last_kwh = data.get("external_meter_last_kwh")
        charge.external_meter_end_kwh = data.get("external_meter_end_kwh")
        charge.external_meter_reset_seen = bool(data.get("external_meter_reset_seen", False))
        charge.external_meter_end_captured = bool(data.get("external_meter_end_captured", False))
        charge.dynamic_price_sensor = data.get("dynamic_price_sensor")
        charge.dynamic_price_currency = data.get("dynamic_price_currency")
        charge.dynamic_price_samples = list(data.get("dynamic_price_samples") or [])
        charge.dynamic_price_valid = bool(data.get("dynamic_price_valid", False))
        charge.dynamic_price_finished = bool(data.get("dynamic_price_finished", False))
        charge.dynamic_price_failure_reason = data.get("dynamic_price_failure_reason")
        charge.dynamic_meter_pricing_applied = bool(data.get("dynamic_meter_pricing_applied", False))
        charge.dynamic_meter_allocation_method = data.get("dynamic_meter_allocation_method")
        charge.dynamic_price_steps = list(data.get("dynamic_price_steps") or [])
        charge.charging_loss_kwh = data.get("charging_loss_kwh")
        charge.charging_loss_percent = data.get(
            "charging_loss_percent"
        )

        charge.energy_cost = data.get("energy_cost")
        charge.session_fee = data.get("session_fee")
        charge.time_fee = data.get("time_fee")
        charge.blocking_fee = data.get("blocking_fee")
        charge.parking_fee = data.get("parking_fee")
        charge.other_cost = data.get("other_cost")

        charge.cost_total = data.get("cost_total")
        charge.currency = data.get("currency")
        charge.energy_price_per_kwh = data.get(
            "energy_price_per_kwh"
        )
        charge.effective_price_per_kwh = data.get(
            "effective_price_per_kwh",
            data.get("price_per_kwh"),
        )
        charge.price_per_kwh = data.get("price_per_kwh")
        charge.cost_source = data.get("cost_source", "none")
        charge.cost_verified = bool(
            data.get("cost_verified", False)
        )
        charge.receipt_filename = data.get("receipt_filename")
        # Legacy archived charges have no flag: their costs are already final.
        charge.cost_finalized = bool(data.get("cost_finalized", bool(charge.end_time)))
        if charge.cost_finalized:
            charge._finalized_cost_snapshot = {
                key: getattr(charge, key) for key in charge._FROZEN_COST_FIELDS
            }
        charge.recalculate_costs()

        charge.include_in_statistics = bool(
            data.get("include_in_statistics", True)
        )
        charge.exclusion_reason = data.get("exclusion_reason")

        return charge
