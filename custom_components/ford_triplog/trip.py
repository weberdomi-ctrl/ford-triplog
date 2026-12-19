"""
Ford Triplog

Trip model.

Version: 1.6.0
Build: 01
Changes: Central GENERATOR/VERSION constants
"""

from __future__ import annotations

from datetime import datetime
from homeassistant.util import dt as dt_util
from typing import Any

from .const import GENERATOR, VERSION, TRIP_SCHEMA_VERSION
from .utils import optional_float

DEFAULT_BATTERY_CAPACITY_KWH = 77.0

# 2.9 preview: optional climate context, absent on older trips.
CLIMATE_FIELDS = (
    "start_outside_temp_c",
    "end_outside_temp_c",
    "avg_outside_temp_c",
    "outside_temp_source",
    "end_outside_temp_source",
    "start_plug_connected",
    "unplugged_minutes_before_start",
    "preconditioned",
    "preconditioning_minutes",
    "preconditioning_on_grid",
    "preconditioning_running_at_start",
    "preconditioning_remaining_minutes",
    "outside_temp_change_c",
    "start_elevation_m",
    "end_elevation_m",
    "elevation_change_m",
)

class Trip:
    def __init__(self, *, battery_capacity_kwh=None, **data):
        self.schema=data.get("schema",TRIP_SCHEMA_VERSION)
        self.trip_id=data.get("trip_id")
        self.created=data.get("created")
        self.start_time=data.get("start_time")
        self.end_time=data.get("end_time")
        self.start_odometer=data.get("start_odometer")
        self.end_odometer=data.get("end_odometer")
        self.start_soc=data.get("start_soc")
        self.end_soc=data.get("end_soc")
        self.soc_used=data.get("soc_used")
        self.soc_recovered=data.get("soc_recovered")
        self.regenerated_energy_kwh=data.get("regenerated_energy_kwh")
        self.start_latitude=data.get("start_latitude")
        self.start_longitude=data.get("start_longitude")
        self.end_latitude=data.get("end_latitude")
        self.end_longitude=data.get("end_longitude")
        self.next_charge_id=data.get("next_charge_id")
        self.next_charge_start=data.get("next_charge_start")
        self.start_address=data.get("start_address")
        self.end_address=data.get("end_address")
        self.distance_km=data.get("distance_km")
        self.duration_seconds=data.get("duration_seconds")
        self.average_speed_kmh=data.get("average_speed_kmh")
        self.energy_used_kwh=data.get("energy_used_kwh")
        self.consumption_kwh_100km=data.get("consumption_kwh_100km")
        self.notes=data.get("notes")
        self.tags=data.get("tags",[])
        for field in CLIMATE_FIELDS:
            setattr(self, field, data.get(field))
        configured_capacity = (
            battery_capacity_kwh
            if battery_capacity_kwh is not None
            else data.get("battery_capacity_kwh", DEFAULT_BATTERY_CAPACITY_KWH)
        )
        normalized_capacity = optional_float(configured_capacity)
        self.battery_capacity_kwh = (
            normalized_capacity
            if normalized_capacity is not None and normalized_capacity > 0
            else DEFAULT_BATTERY_CAPACITY_KWH
        )

    def start(self, odometer=None, soc=None, latitude=None, longitude=None, address=None):
        now = dt_util.now()
        self.trip_id=now.strftime("%Y%m%dT%H%M%S")
        self.created = now.isoformat()
        self.start_time=now.isoformat()
        self.start_odometer=optional_float(odometer)
        self.start_soc=optional_float(soc)
        self.start_latitude=latitude
        self.start_longitude=longitude
        self.start_address=address
        

    def finish(self, odometer=None, soc=None, latitude=None, longitude=None, address=None, end_time=None):
        now = end_time or dt_util.now()    
        self.end_time=now.isoformat()
        self.end_odometer=optional_float(odometer)
        self.end_soc=optional_float(soc)
        self.end_latitude=latitude
        self.end_longitude=longitude
        self.end_address=address
        self._calculate_values()


    def apply_climate(self, values: dict[str, Any] | None) -> None:
        """Merge climate snapshot values; unknown keys are ignored."""
        for key, value in (values or {}).items():
            if key in CLIMATE_FIELDS and value is not None:
                setattr(self, key, value)

    def _calculate_values(self):
        temps = [t for t in (self.start_outside_temp_c, self.end_outside_temp_c) if t is not None]
        if temps:
            self.avg_outside_temp_c = round(sum(temps) / len(temps), 1)
        if self.start_outside_temp_c is not None and self.end_outside_temp_c is not None:
            self.outside_temp_change_c = round(
                self.end_outside_temp_c - self.start_outside_temp_c, 1
            )
        if self.start_elevation_m is not None and self.end_elevation_m is not None:
            self.elevation_change_m = round(
                self.end_elevation_m - self.start_elevation_m
            )
        if self.start_time and self.end_time:
            s=datetime.fromisoformat(self.start_time.replace("Z","+00:00"))
            e=datetime.fromisoformat(self.end_time.replace("Z","+00:00"))
            self.duration_seconds=int((e-s).total_seconds())
        if self.start_odometer is not None and self.end_odometer is not None:
            self.distance_km=round(self.end_odometer-self.start_odometer,1)
        if self.distance_km and self.duration_seconds:
            h=self.duration_seconds/3600
            if h>0:
                self.average_speed_kmh=round(self.distance_km/h,1)
        if self.start_soc is not None and self.end_soc is not None:
            self.soc_used=round(self.start_soc-self.end_soc,1)
            recovered_soc = max(self.end_soc - self.start_soc, 0.0)
            self.soc_recovered = round(recovered_soc, 1)
            self.regenerated_energy_kwh = round(
                recovered_soc * self.battery_capacity_kwh / 100,
                2,
            )
            self.energy_used_kwh=round(self.soc_used*self.battery_capacity_kwh/100,2)
            if self.distance_km and self.distance_km>0:
                self.consumption_kwh_100km=round(self.energy_used_kwh/self.distance_km*100,1)

    def to_dict(self)->dict[str,Any]:
        return {
            "schema":self.schema,
            "trip_id":self.trip_id,
            "created":self.created,
            "start_time":self.start_time,
            "end_time":self.end_time,
            "start_odometer":self.start_odometer,
            "end_odometer":self.end_odometer,
            "start_soc":self.start_soc,
            "end_soc":self.end_soc,
            "soc_used":self.soc_used,
            "soc_recovered":self.soc_recovered,
            "regenerated_energy_kwh":self.regenerated_energy_kwh,
            "start_latitude":self.start_latitude,
            "start_longitude":self.start_longitude,
            "end_latitude":self.end_latitude,
            "end_longitude":self.end_longitude,
            "next_charge_id":self.next_charge_id,
            "next_charge_start":self.next_charge_start,
            "start_address":self.start_address,
            "end_address":self.end_address,
            "distance_km":self.distance_km,
            "duration_seconds":self.duration_seconds,
            "average_speed_kmh":self.average_speed_kmh,
            "energy_used_kwh":self.energy_used_kwh,
            "consumption_kwh_100km":self.consumption_kwh_100km,
            "notes":self.notes,
            "tags":self.tags,
            "battery_capacity_kwh":self.battery_capacity_kwh,
            **{field: getattr(self, field) for field in CLIMATE_FIELDS},
            "generator": GENERATOR,
            "version": VERSION
        }

    @classmethod
    def from_dict(cls, data, *, battery_capacity_kwh=None):
        restored = dict(data)
        stored_capacity = restored.pop("battery_capacity_kwh", None)
        return cls(
            battery_capacity_kwh=(
                battery_capacity_kwh
                if battery_capacity_kwh is not None
                else stored_capacity
            ),
            **restored,
        )
