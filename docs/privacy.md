# Privacy

Privacy is one of the core design principles of Ford Triplog.

The integration is designed to keep your vehicle history under your control by storing all recorded data locally inside your Home Assistant installation.

Ford Triplog does not operate a cloud service and does not require an external account.

---

# Local-First Design

Ford Triplog follows a local-first approach.

Recording and evaluation are performed inside Home Assistant, including:

- Trip recording
- Charging session recording
- Statistics
- Charging location recognition
- Charging history
- User charging locations
- Journey pause metadata
- Receipt metadata
- CSV export generation

No external database is required.

---

# What Ford Triplog Stores

The integration stores only the information required to provide its functionality.

Examples include:

- Trip history
- Charging history
- Driving statistics
- Charging statistics
- User-defined charging locations
- Configuration settings
- Charging and pause receipts
- JSON and SQLite storage data
- Generated CSV exports

All data is stored locally.

---

# External Services at a Glance

| Feature | Service | What is sent | When |
|---|---|---|---|
| Addresses | OpenStreetMap Nominatim | Position of the trip start, trip end and charge | Always |
| Map in the panel | jsDelivr, OpenFreeMap, swisstopo (aerial imagery) | Requested map section, IP address of your browser | While the map is shown |
| Outside temperature and elevation | Open-Meteo | Rounded position (about 1 km and 100 m) | Off by default |
| Older trips: temperature and elevation | Open-Meteo | Rounded positions and date ranges | Only when you call the service |
| Charging site database | Overpass API (OpenStreetMap) | Country code | Only when you download it |
| Route smoothing | The OSRM server you configure | Route points | Off by default |
| Receipt recognition | The OCR service you configure | Receipt file | Off by default |

As with every request on the internet, these services also see your IP
address. The sections below describe the details.

---

# What Ford Triplog Does NOT Upload

There is no Ford Triplog cloud service, so nothing is uploaded to the
developer. Ford Triplog does not send these to anyone:

- Trip, charging and Journey history
- Driving, charging and cost statistics
- VIN, registration number or vehicle documents
- User-defined places and charging locations
- Generated CSV exports

Single positions are sent for address lookups, see
[Reverse Geocoding](#reverse-geocoding). Route points and receipts leave Home
Assistant only if you enable OSRM or OCR, and then go to the server you
configure.

---

# FordPass Communication

Ford Triplog does not communicate directly with Ford servers.

Instead, it uses the existing Home Assistant FordPass integration.

FordPass communication is limited to retrieving vehicle information already provided by that integration.

Ford Triplog simply processes this information locally.

---

# OpenStreetMap Data

The optional charging database is generated from publicly available OpenStreetMap data.

Downloading a charging database requires an internet connection once.

After the download:

- No further internet access is required.
- All charging location lookups are performed locally.
- No vehicle locations are sent to OpenStreetMap.

---

# Triplog Panel Map

The map in the **Triplog** sidebar panel is drawn in your browser. While it is
shown, your browser loads:

- the MapLibre map library from jsDelivr (`cdn.jsdelivr.net`),
- map tiles from OpenFreeMap (`tiles.openfreemap.org`),
- for **Aerial imagery (Switzerland)**, tiles from swisstopo (`wmts.geo.admin.ch`).

These services receive your browser's IP address and the tiles being
requested. Because the map is centred on the displayed route, the requested
tiles reveal the approximate area of that route. The route coordinates
themselves are not sent; the route line is drawn locally in the browser. The
rest of the panel, including the timeline and statistics, works without these
services.

---

# Reverse Geocoding

Ford Triplog stores a readable address for the start and end of a trip and for
a charge. To get it, the position is sent to the public
[Nominatim](https://nominatim.openstreetmap.org/) service of OpenStreetMap.
This also applies to positions at home or at work. Correcting a position with
*Repair trip* or *Repair charge* can trigger a lookup as well.

Each request contains one position with its exact coordinates and the
identifier "HomeAssistant Ford Triplog". No VIN, time, battery level or other
trip data is included.

Address lookups can currently not be switched off. If Nominatim cannot be
reached, trips and charges are still recorded.

---

# OSRM Route Matching (optional)

OSRM is off by default. When enabled, the recorded route points are sent to
the OSRM server you configure. With a server in your own network, the route
does not leave it. With a public OSRM server, its operator receives the
route.

---

# OCR Receipt Recognition (optional)

OCR is off by default. When enabled, a receipt is sent to the OCR service you
configure. The Ford Triplog OCR service is meant to run in your own network
and processes receipts there.

---

# Open-Meteo (optional)

The option "Outside temperature and elevation from Open-Meteo" is off by default. When enabled, Ford Triplog sends two kinds of requests to [Open-Meteo](https://open-meteo.com/) at trip start and trip end:

- outside temperature: vehicle position rounded to 2 decimals (about 1 km)
- terrain elevation: vehicle position rounded to 3 decimals (about 100 m), matching the 90 m grid of the elevation model

No vehicle identifier, route or account data is sent. The values are stored with the trip (outside temperature, elevation and their change between start and end).

## Filling in older trips

The service `ford_triplog.backfill_trip_climate` runs only when you call it. It looks up the same values for trips recorded before this feature existed:

- outside temperature from the Open-Meteo historical weather archive (`archive-api.open-meteo.com`): start and end position rounded to 2 decimals (about 1 km) and the date range of the trips at that position
- terrain elevation (`api.open-meteo.com/v1/elevation`): start and end position rounded to 3 decimals (about 100 m), up to 100 points per request

No trip times are sent, only date ranges; no vehicle identifier, route or account data. Values that are already stored are not changed. The service works independently of the option above.

Elevation data: Copernicus DEM GLO-90 via Open-Meteo. Weather data by Open-Meteo.com (CC BY 4.0), historical data based on ERA5 (Copernicus Climate Change Service).

# Receipts and Exports

Receipt files are stored locally. Dashboard access to receipt files uses authenticated signed Home Assistant URLs rather than exposing local filesystem paths.

CSV exports are generated locally and are only downloaded when explicitly requested by the user.

---

# Home Assistant Diagnostics

Home Assistant allows diagnostics to be generated for troubleshooting.

Diagnostics are only created when explicitly requested by the user.

They are intended for debugging and support.

Before sharing diagnostics publicly, always review the file for sensitive information.

---

# Home Assistant Backups

Ford Triplog data is included in normal Home Assistant backups.

Your trip history, charging history and statistics remain under your control.

You decide:

- where backups are stored
- how long they are retained
- who can access them

---

# Open Source

Ford Triplog is an open-source project.

The complete source code is publicly available on GitHub.

Anyone can review:

- how data is collected
- how data is processed
- how data is stored

This transparency allows users to verify the privacy behaviour of the integration themselves.

---

# Data Ownership

All recorded information belongs to you.

Your driving history remains available even if:

- FordPass is temporarily unavailable
- Home Assistant restarts
- the integration is updated

Because the data is stored locally, you always retain full ownership.

---

# Best Practices

To maximise privacy, consider the following recommendations:

- Keep Home Assistant updated.
- Protect your Home Assistant installation with authentication.
- Create regular backups.
- Review diagnostics before sharing them.
- Only install charging databases for countries you actually use.

---

# Frequently Asked Questions

## Does Ford Triplog send my trips to a cloud service?

No.

Trip history is stored locally inside Home Assistant.

---

## Does Ford Triplog know my home address?

Your Home Assistant installation does: it stores the addresses of your trips
and charges. The developer of Ford Triplog does not receive them. To find an
address, the position is sent to OpenStreetMap, see
[Reverse Geocoding](#reverse-geocoding).

---

## Can I delete my history?

Yes.

You can remove the Ford Triplog storage files at any time.

Deleting the storage removes all recorded trips, charging sessions and statistics.

It is recommended to create a backup before doing so.

---

## Is an internet connection required?

Only for:

- FordPass communication
- Downloading OpenStreetMap charging databases
- Addresses of trips and charges (reverse geocoding)
- The map in the Triplog panel
- Optional: Open-Meteo, and OSRM or OCR if you use a server on the internet

Normal trip recording, charging detection and statistics operate locally.

---

## Is Ford Triplog GDPR friendly?

Ford Triplog is designed around data minimisation and local processing.

Because the integration does not operate a backend service or collect user data, the recorded history remains under the control of the Home Assistant user.