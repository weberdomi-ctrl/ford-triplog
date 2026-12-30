"""
Ford Triplog

Track your Ford.

Central constants used throughout the integration.

"""

from __future__ import annotations

from typing import Final

#
# Integration
#

DOMAIN: Final = "ford_triplog"
NAME: Final = "Ford Triplog"
GENERATOR: Final = "Ford Triplog"
VERSION: Final = "2.9.0-beta.4"
BUILD: Final = "29004"

# Test-only energy meter, fed by the TEST Dynamic simulation service.
SIGNAL_DYNAMIC_TEST_ENERGY_UPDATED: Final = "ford_triplog_dynamic_test_energy_updated"

#
# Storage
#

STORAGE_SCHEMA_VERSION: Final = 1
TRIP_SCHEMA_VERSION: Final = 2
CHARGE_SCHEMA_VERSION: Final = 7

STORAGE_DIR: Final = "ford_triplog"
TRIPS_DIR: Final = "trips"
CACHE_DIR: Final = "cache"

# User-defined charging sites (Phase 3)
USER_CHARGING_SITES_FILE: Final = "user_charging_sites.json"
USER_CHARGING_SITES_SCHEMA_VERSION: Final = 1
PENDING_CHARGING_SITES_FILE: Final = "pending_charging_sites.json"
PENDING_CHARGING_SITES_SCHEMA_VERSION: Final = 1
PENDING_CHARGING_SITE_DEDUP_RADIUS: Final = 100.0
DEFAULT_USER_CHARGING_SITE_RADIUS: Final = 50.0

CURRENT_TRIP_FILE: Final = "current_trip.json"
LAST_TRIP_FILE: Final = "last_trip.json"
STATISTICS_FILE: Final = "statistics.json"
DIAGNOSTICS_FILE: Final = "diagnostics.json"


#
# Journey
#

JOURNEY_SCHEMA_VERSION: Final = 2

JOURNEYS_DIR: Final = "journeys"

CURRENT_JOURNEY_FILE: Final = "current_journey.json"
LAST_JOURNEY_FILE: Final = "last_journey.json"
METADATA_FILE: Final = "metadata.json"
METADATA_SCHEMA_VERSION: Final = 1
RECEIPTS_DIR: Final = "receipts"
# External OCR service, stored per vehicle in the config entry.
CONF_OCR_ENABLED: Final = "ocr_enabled"
CONF_OCR_URL: Final = "ocr_url"
CONF_OCR_API_KEY: Final = "ocr_api_key"
CONF_OCR_TIMEOUT: Final = "ocr_timeout"

RECEIPT_MAX_SIZE_BYTES: Final = 20 * 1024 * 1024

#
# Config Flow
#

CONF_IGNITION: Final = "ignition"
CONF_ODOMETER: Final = "odometer"
CONF_TRACKER: Final = "tracker"
CONF_SOC: Final = "soc"
CONF_CHARGING: Final = "charging"
# Runtime-only optional plug-state source. It is auto-detected from the
# selected Ford vehicle device and is intentionally not exposed in the
# config flow.
CONF_PLUG_STATUS: Final = "plug_status"
CONF_LAST_CHARGE: Final = "last_charge"
# FordPass charge log (energy transfer log): auto-detected, not a flow field.
CONF_CHARGE_LOG: Final = "charge_log"
# 2.9 preview: optional outside temperature source (sensor or weather entity).
CONF_OUTSIDE_TEMPERATURE: Final = "outside_temperature"
# Look up the outside temperature at the vehicle position via Open-Meteo.
CONF_OUTSIDE_TEMPERATURE_OPEN_METEO: Final = "outside_temperature_open_meteo"
CONF_CHARGE_POWER: Final = "charge_power"
# 2.9 preview: optional outside temperature source (sensor or weather entity).
CONF_OUTSIDE_TEMPERATURE: Final = "outside_temperature"
# Look up the outside temperature at the vehicle position via Open-Meteo.
CONF_OUTSIDE_TEMPERATURE_OPEN_METEO: Final = "outside_temperature_open_meteo"
CONF_BATTERY_CAPACITY: Final = "battery_capacity_kwh"
CONF_VEHICLE_ID: Final = "vehicle_id"
CONF_VEHICLE_NAME: Final = "vehicle_name"
CONF_VEHICLE_TEST_ALIAS: Final = "vehicle_test_alias"
CONF_VEHICLE_ALIAS_OF: Final = "vehicle_alias_of"
DEFAULT_BATTERY_CAPACITY_KWH: Final = 77.0

# Storage read backend (Phase 2)


#
# Route Tracker
#

ROUTE_SCHEMA_VERSION: Final = 1
ROUTES_DIR: Final = "routes"

CONF_ROUTE_TRACKER_ENABLED: Final = "route_tracker_enabled"
CONF_ROUTE_SOURCE_TYPE: Final = "route_source_type"

CONF_ROUTE_LATITUDE_ENTITY: Final = "route_latitude_entity"
CONF_ROUTE_LONGITUDE_ENTITY: Final = "route_longitude_entity"
CONF_ROUTE_GEOCODED_ENTITY: Final = "route_geocoded_entity"
CONF_ROUTE_DEVICE_TRACKER_ENTITY: Final = "route_device_tracker_entity"
CONF_ROUTE_SECONDARY_DEVICE_TRACKER_ENTITY: Final = "route_secondary_device_tracker_entity"

ROUTE_SOURCE_ABRP: Final = "abrp"
ROUTE_SOURCE_HA_GEOCODED: Final = "ha_geocoded"
ROUTE_SOURCE_HA_DEVICE_TRACKER: Final = "ha_device_tracker"

# Optional local OSRM map matching
CONF_OSRM_ENABLED: Final = "osrm_enabled"
CONF_OSRM_URL: Final = "osrm_url"
CONF_OSRM_MATCH_RADIUS: Final = "osrm_match_radius"
CONF_OSRM_MIN_TRIP_DISTANCE_KM: Final = "osrm_min_trip_distance_km"

DEFAULT_OSRM_ENABLED: Final = False
DEFAULT_OSRM_URL: Final = ""
DEFAULT_OSRM_MATCH_RADIUS: Final = 15
DEFAULT_OSRM_MIN_TRIP_DISTANCE_KM: Final = 3.0


CONF_SMART_TRIP: Final = "smart_trip"
CONF_SMART_TRIP_TIMEOUT: Final = "smart_trip_timeout"


CONF_JOURNEY_HOME_ZONE: Final = "journey_home_zone"
CONF_JOURNEY_HOME_TIMEOUT: Final = "journey_home_timeout_minutes"
CONF_JOURNEY_MAX_GAP_HOURS: Final = "journey_max_gap_hours"

DEFAULT_JOURNEY_HOME_ZONE: Final = "zone.home"
DEFAULT_JOURNEY_HOME_TIMEOUT: Final = 15
DEFAULT_JOURNEY_MAX_GAP_HOURS: Final = 24

# Charging defaults

DEFAULT_CHARGE_MATCH_TIMEOUT: Final = 300  # 5 minutes
DEFAULT_CHARGE_MATCH_RADIUS: Final = 50.0  # meters
DEFAULT_LAST_CHARGE_STABLE_TIME: Final = 15  # seconds

#
# Vehicle source health
#

VEHICLE_SOURCE_HEALTH_HEALTHY: Final = "healthy"
VEHICLE_SOURCE_HEALTH_DEGRADED: Final = "degraded"
VEHICLE_SOURCE_HEALTH_GRACE: Final = "grace_period"
VEHICLE_SOURCE_HEALTH_UNAVAILABLE: Final = "unavailable"
VEHICLE_SOURCE_HEALTH_UNKNOWN: Final = "unknown"
DEFAULT_VEHICLE_SOURCE_UNAVAILABLE_GRACE_SECONDS: Final = 20 * 60

#
# Events
#

EVENT_TRIP_STARTED: Final = "ford_triplog_trip_started"
EVENT_TRIP_FINISHED: Final = "ford_triplog_trip_finished"
EVENT_JOURNEY_STARTED: Final = "ford_triplog_journey_started"
EVENT_JOURNEY_FINISHED: Final = "ford_triplog_journey_finished"

#
# Sensor Unique IDs
#

SENSOR_LAST_TRIP: Final = "last_trip"
SENSOR_STATISTICS: Final = "statistics"
SENSOR_STATUS: Final = "triplog"
SENSOR_LAST_JOURNEY: Final = "last_journey"

#
# Common Trip Attributes
#

ATTR_TRIP_ID: Final = "trip_id"
ATTR_JOURNEY_ID: Final = "journey_id"

ATTR_START_TIME: Final = "start_time"
ATTR_END_TIME: Final = "end_time"

ATTR_START_ADDRESS: Final = "start_address"
ATTR_END_ADDRESS: Final = "end_address"

ATTR_START_ZONE: Final = "start_zone"
ATTR_END_ZONE: Final = "end_zone"

ATTR_START_LATITUDE: Final = "start_latitude"
ATTR_START_LONGITUDE: Final = "start_longitude"

ATTR_END_LATITUDE: Final = "end_latitude"
ATTR_END_LONGITUDE: Final = "end_longitude"

ATTR_START_ODOMETER: Final = "start_odometer"
ATTR_END_ODOMETER: Final = "end_odometer"

ATTR_DISTANCE: Final = "distance_km"
ATTR_DURATION: Final = "duration_seconds"

ATTR_START_SOC: Final = "start_soc"
ATTR_END_SOC: Final = "end_soc"

ATTR_VEHICLE: Final = "vehicle"
ATTR_TRIP_COUNT: Final = "trip_count"
ATTR_CHARGE_COUNT: Final = "charge_count"

#
# Status
#

STATUS_IDLE: Final = "idle"
STATUS_DRIVING: Final = "driving"
STATUS_READY: Final = "ready"

#
# Dispatcher Signals
#

SIGNAL_LAST_TRIP_UPDATED: Final = "ford_triplog_last_trip_updated"
SIGNAL_STATISTICS_UPDATED: Final = "ford_triplog_statistics_updated"
SIGNAL_STATUS_UPDATED: Final = "ford_triplog_status_updated"
SIGNAL_LAST_JOURNEY_UPDATED: Final = "ford_triplog_last_journey_updated"
SIGNAL_CHARGE_DATA_UPDATED: Final = "ford_triplog_charge_data_updated"
SIGNAL_VEHICLE_CONTEXT_UPDATED: Final = "ford_triplog_vehicle_context_updated"
SIGNAL_VEHICLE_DATA_UPDATED: Final = "ford_triplog_vehicle_data_updated"
SIGNAL_VEHICLE_LIST_UPDATED: Final = "ford_triplog_vehicle_list_updated"

#Smart Trip Timeout
SMART_TRIP_TIMEOUT: Final = 300  # 5 minutes