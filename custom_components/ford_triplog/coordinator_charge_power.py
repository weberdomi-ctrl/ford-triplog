"""Ford Triplog charging power curve.

FordPass reports the live charging power in kW (``elvehchargingpower``). While
a charge is open, every change of that sensor is recorded as one sample
``[epoch_seconds, kW, SOC]``. The samples are stored per charge in the
``charge_power_curves`` table, so the panel can draw a charging curve for old
charges as well (the Home Assistant recorder purges its 5-minute statistics).

At the end of a charge, the curve gives peak and average power and a separate
energy estimate (power x time), stored in columns of charge_power_curves.
"""

from __future__ import annotations

import logging
import math
import time
from typing import Any

from homeassistant.core import Event, callback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from .charge import Charge
from .utils import optional_float

_LOGGER = logging.getLogger(f"{__package__}.coordinator")

# FordPass updates the sensor about once a minute. Faster changes are merged
# into the newest sample so a noisy sensor cannot flood the curve.
CHARGE_POWER_MIN_INTERVAL_SECONDS = 20
# An unchanged value is repeated at most this often, which keeps long flat
# phases (for example 0 kW while the car waits plugged in) compact.
CHARGE_POWER_REPEAT_SECONDS = 600
# Upper bound per charge. Above it, every second sample is dropped.
CHARGE_POWER_MAX_SAMPLES = 1500
# Interim saves while charging, so a restart loses at most this much.
CHARGE_POWER_SAVE_INTERVAL_SECONDS = 120
# Values above this are treated as sensor errors.
CHARGE_POWER_MAX_KW = 500.0
# Below this the car is not charging (used for the average power).
CHARGE_POWER_IDLE_KW = 0.1

# A curve needs a few samples before its energy is trusted.
MIN_CURVE_ENERGY_SAMPLES = 3


def charge_power_value(state: Any) -> float | None:
    """Return the charging power of a state in kW, or None if unusable."""

    if state is None:
        return None
    value = optional_float(getattr(state, "state", None))
    if value is None or not math.isfinite(value):
        return None
    unit = str(
        (getattr(state, "attributes", None) or {}).get("unit_of_measurement")
        or "kW"
    ).strip()
    if unit == "W":
        value = value / 1000.0
    elif unit == "MW":
        value = value * 1000.0
    # FordPass briefly reports small negative values when a charge starts.
    value = max(0.0, value)
    if value > CHARGE_POWER_MAX_KW:
        return None
    return round(value, 2)


def summarize_charge_power(samples: list[list[Any]]) -> dict[str, Any]:
    """Return peak, average and energy of a sample list.

    The sensor only reports changes, so each value holds until the next
    sample (step function). The average counts only time with power above
    CHARGE_POWER_IDLE_KW, i.e. time the car was actually charging.
    """

    clean = [
        (int(sample[0]), float(sample[1]))
        for sample in samples
        if isinstance(sample, (list, tuple)) and len(sample) >= 2
        and sample[0] is not None and sample[1] is not None
    ]
    clean.sort(key=lambda item: item[0])
    if not clean:
        return {
            "power_peak_kw": None,
            "power_average_kw": None,
            "power_energy_kwh": None,
            "power_sample_count": 0,
        }

    energy_kwh = 0.0
    active_seconds = 0.0
    for (start, value), (end, _next) in zip(clean, clean[1:]):
        seconds = max(0, end - start)
        energy_kwh += value * seconds / 3600.0
        if value > CHARGE_POWER_IDLE_KW:
            active_seconds += seconds

    peak = max(value for _, value in clean)
    average = (
        round(energy_kwh * 3600.0 / active_seconds, 2)
        if active_seconds > 0
        else None
    )
    return {
        "power_peak_kw": round(peak, 2),
        "power_average_kw": average,
        "power_energy_kwh": round(energy_kwh, 2) if len(clean) > 1 else None,
        "power_sample_count": len(clean),
    }


def downsample_charge_power(
    samples: list[list[Any]], max_points: int = 100
) -> list[list[Any]]:
    """Reduce a curve to at most max_points for sensor attributes.

    The power is a step function, so each output point holds the
    time-weighted mean power of its interval (the energy stays the same) and
    the last SOC seen up to that interval.
    """

    clean = sorted(
        (
            [int(sample[0]), float(sample[1]),
             sample[2] if len(sample) > 2 else None]
            for sample in samples
            if isinstance(sample, (list, tuple)) and len(sample) >= 2
            and sample[0] is not None and sample[1] is not None
        ),
        key=lambda item: item[0],
    )
    if len(clean) <= max_points or max_points < 3:
        return clean

    t0, t1 = clean[0][0], clean[-1][0]
    buckets = max_points - 1
    width = (t1 - t0) / buckets
    result: list[list[Any]] = []
    index = 0
    soc = clean[0][2]
    for bucket in range(buckets):
        start = t0 + bucket * width
        end = start + width
        energy = 0.0
        # Advance to the sample active at the start of the bucket.
        while index + 1 < len(clean) and clean[index + 1][0] <= start:
            index += 1
            if clean[index][2] is not None:
                soc = clean[index][2]
        cursor = start
        i = index
        while cursor < end:
            next_change = clean[i + 1][0] if i + 1 < len(clean) else t1
            segment_end = min(end, max(next_change, cursor))
            energy += clean[i][1] * (segment_end - cursor)
            cursor = segment_end
            if cursor >= end or i + 1 >= len(clean):
                break
            i += 1
            if clean[i][2] is not None:
                soc = clean[i][2]
        result.append([int(start), round(energy / width, 2), soc])
    result.append(list(clean[-1]))
    return result


class ChargePowerMixin:
    """Record the charging power curve of the open charge."""

    # ------------------------------------------------------------------
    # Setup and shutdown
    # ------------------------------------------------------------------

    def _init_charge_power(self, entity_id: str | None) -> None:
        self.charge_power_entity: str | None = entity_id
        self._charge_power_charge_id: str | None = None
        self._charge_power_samples: list[list[Any]] = []
        self._charge_power_last_save: float = 0.0
        self._charge_power_unsub = None

    async def _async_setup_charge_power(self) -> None:
        """Restore the curve of an open charge and start listening."""

        if not self.charge_power_entity:
            return

        charge = self.current_charge
        if charge is not None and charge.charge_id:
            stored = await self.storage.database.load_charge_power_curve(
                charge.charge_id
            )
            samples = (stored or {}).get("samples")
            if isinstance(samples, list):
                self._charge_power_charge_id = charge.charge_id
                self._charge_power_samples = [
                    list(sample) for sample in samples
                    if isinstance(sample, (list, tuple))
                ]
                _LOGGER.debug(
                    "Charging power curve restored: charge=%s samples=%s",
                    charge.charge_id,
                    len(self._charge_power_samples),
                )

        self._charge_power_unsub = async_track_state_change_event(
            self.hass,
            [self.charge_power_entity],
            self._handle_charge_power_event,
        )
        # Record the value present at startup, e.g. after a restart while
        # charging.
        self._record_charge_power(self.hass.states.get(self.charge_power_entity))

    def _shutdown_charge_power(self) -> None:
        if self._charge_power_unsub is not None:
            self._charge_power_unsub()
            self._charge_power_unsub = None

    # ------------------------------------------------------------------
    # Recording
    # ------------------------------------------------------------------

    @callback
    def _handle_charge_power_event(self, event: Event) -> None:
        self._record_charge_power(event.data.get("new_state"))

    def _record_charge_power(self, state: Any) -> bool:
        """Append one sample to the open charge. Returns True if stored."""

        charge = self.current_charge
        if charge is None or not charge.charge_id:
            return False
        # A charge waiting only for FordPass data is physically finished.
        if getattr(charge, "fordpass_pending", False):
            return False

        value = charge_power_value(state)
        if value is None:
            return False

        if self._charge_power_charge_id != charge.charge_id:
            self._charge_power_charge_id = charge.charge_id
            self._charge_power_samples = []
            self._charge_power_last_save = 0.0

        now = int(time.time())
        changed_at = getattr(state, "last_changed", None)
        if changed_at is not None:
            try:
                now = int(changed_at.timestamp())
            except (AttributeError, OverflowError, ValueError):
                pass

        soc = optional_float(charge.last_live_charging_soc)
        if soc is None:
            soc_entity = self.config.get("soc")
            soc = optional_float(
                getattr(self.hass.states.get(soc_entity), "state", None)
            ) if soc_entity else None
        sample = [now, value, round(soc, 1) if soc is not None else None]

        samples = self._charge_power_samples
        if samples:
            last_time, last_value = int(samples[-1][0]), samples[-1][1]
            if now < last_time:
                return False
            if value == last_value and now - last_time < CHARGE_POWER_REPEAT_SECONDS:
                return False
            if now - last_time < CHARGE_POWER_MIN_INTERVAL_SECONDS and len(samples) > 1:
                # Keep the first sample of a step; replace a quick follow-up.
                samples[-1] = sample
            else:
                samples.append(sample)
        else:
            samples.append(sample)

        if len(samples) > CHARGE_POWER_MAX_SAMPLES:
            # Keep the first and the newest sample, drop every second one.
            self._charge_power_samples = samples[:-1:2] + [samples[-1]]

        if time.monotonic() - self._charge_power_last_save >= CHARGE_POWER_SAVE_INTERVAL_SECONDS:
            self._schedule_charge_power_save(charge.charge_id, "active")
        return True

    def _charge_power_payload(self, charge_id: str, status: str) -> dict[str, Any]:
        return {
            "charge_id": charge_id,
            "status": status,
            "entity_id": self.charge_power_entity,
            "unit": "kW",
            "fields": ["time", "power_kw", "soc"],
            "samples": list(self._charge_power_samples),
        }

    def _schedule_charge_power_save(self, charge_id: str, status: str) -> None:
        self._charge_power_last_save = time.monotonic()
        payload = self._charge_power_payload(charge_id, status)
        self.hass.async_create_task(
            self.storage.database.save_charge_power_curve(charge_id, payload)
        )

    def charge_power_live_curve(self) -> dict[str, Any] | None:
        """Return the curve of the open charge (for the panel)."""

        charge = self.current_charge
        if (
            charge is None
            or not self._charge_power_samples
            or self._charge_power_charge_id != charge.charge_id
        ):
            return None
        return self._charge_power_payload(charge.charge_id, "active")

    # ------------------------------------------------------------------
    # Finish
    # ------------------------------------------------------------------

    def _close_charge_power_curve(self, charge: Charge) -> None:
        """End the curve at 0 kW when the energy transfer stopped.

        The 0 kW update often arrives only after unplugging, when the charge
        is already waiting for FordPass data and no longer records (live
        18.12.2026: last sample 66 kW minutes before the stop, so the energy
        from the curve was 2 kWh short). The step function then ends at the
        end of the energy transfer instead of at the last change.
        """
        samples = self._charge_power_samples
        if not samples or (optional_float(samples[-1][1]) or 0.0) <= 0:
            return
        stop = None
        for value in (charge.completion_time, charge.end_time):
            parsed = dt_util.parse_datetime(str(value)) if value else None
            if parsed is not None:
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=dt_util.UTC)
                stop = int(parsed.timestamp())
                break
        if stop is None or stop <= int(samples[-1][0]):
            return
        soc = optional_float(charge.end_soc)
        samples.append([stop, 0.0, round(soc, 1) if soc is not None else None])

    def _charge_power_energy_kwh(self, charge: Charge) -> float | None:
        """Energy of the closed power curve of this charge, or None.

        Used as an energy source when the Ford charging counter is too low
        (live 19.12.2026: counter 20.5 kWh, curve 32.1 kWh, SOC 33.9 kWh).
        """
        if (
            not self._charge_power_samples
            or self._charge_power_charge_id != charge.charge_id
        ):
            return None
        self._close_charge_power_curve(charge)
        summary = summarize_charge_power(self._charge_power_samples)
        if (summary.get("power_sample_count") or 0) < MIN_CURVE_ENERGY_SAMPLES:
            return None
        energy = optional_float(summary.get("power_energy_kwh"))
        return round(energy, 2) if energy is not None and energy > 0 else None

    async def _async_complete_charge_power_curve(self, charge: Charge) -> None:
        """Save the final curve of an archived charge and reset."""

        if (
            self._charge_power_samples
            and self._charge_power_charge_id == charge.charge_id
        ):
            self._close_charge_power_curve(charge)
            # Summary in columns of charge_power_curves, not in the charge.
            summary = summarize_charge_power(self._charge_power_samples)
            await self.storage.database.save_charge_power_curve(
                charge.charge_id,
                self._charge_power_payload(charge.charge_id, "completed"),
                summary,
            )
            _LOGGER.info(
                "Charging power curve: charge=%s samples=%s peak=%s kW "
                "average=%s kW energy=%s kWh",
                charge.charge_id,
                summary["power_sample_count"],
                summary["power_peak_kw"],
                summary["power_average_kw"],
                summary["power_energy_kwh"],
            )
        self._charge_power_charge_id = None
        self._charge_power_samples = []
        self._charge_power_last_save = 0.0
