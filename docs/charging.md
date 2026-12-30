# Charging Sessions

Ford Triplog automatically detects and records charging sessions without requiring any manual interaction.

Each charging session becomes a permanent part of your local vehicle history and can be linked to the surrounding trips whenever possible.

---

# Automatic Detection

Charging sessions are detected automatically by monitoring the vehicle's charging state and battery State of Charge (SOC).

No user interaction is required.

Once charging starts, Ford Triplog creates a new charging session and continuously updates it until charging has finished.

---

# Recorded Information

Each charging session contains the following information.

## Time

- Start date
- Start time
- End date
- End time
- Charging duration

---

## Battery

- Start State of Charge (SOC)
- End State of Charge (SOC)
- SOC gained

---

## Energy

Ford Triplog estimates the charged energy using the configured usable battery capacity.

Recorded values include:

- Estimated charged energy (kWh)
- Average charging rate
- Charging efficiency (future)

---

## Location

Whenever possible, the charging location is identified automatically.

Depending on the available information, the session may include:

- Charging location name
- Address
- Charging provider
- Charging network
- Operator
- Maximum charging power
- Available connectors
- Number of charging points

---

## Charging power curve

Vehicles with a charging power sensor get a charging curve per charge. The sensor is detected automatically: `elvehchargingpower` of FordPass, or the calculated charging power (kW) of the JAC connector. While a charge is open, every change of the charging power (kW) is stored together with the battery level in the Triplog database. Curves are kept like the charge itself; charges recorded before this feature have no curve.

After the charge, Ford Triplog stores:

- `power_peak_kw`: highest charging power
- `power_average_kw`: average power while charging (above 0.1 kW)
- `power_energy_kwh`: energy estimated from power × time, a cross-check for the charger and FordPass values
- `power_sample_count`: number of recorded points

The Triplog panel shows the curve for each charge ("Charging curve"). The last charge sensor carries the values above and a reduced curve (`power_curve`, at most 100 points `[unix time, kW, SOC %]`). The reduced curve is not written to the Home Assistant recorder, because the full curve already lives in the Triplog database.

Example with [ApexCharts Card](https://github.com/RomRider/apexcharts-card) (replace the entity ID with your last charge sensor):

```yaml
type: custom:apexcharts-card
header:
  show: true
  title: Last charge
graph_span: 1d
span:
  end: minute
yaxis:
  - id: power
    min: 0
  - id: soc
    opposite: true
    min: 0
    max: 100
series:
  - entity: sensor.ford_triplog_last_charge
    name: Power
    unit: kW
    yaxis_id: power
    type: area
    curve: stepline
    data_generator: |
      return (entity.attributes.power_curve || []).map(p => [p[0] * 1000, p[1]]);
  - entity: sensor.ford_triplog_last_charge
    name: Battery
    unit: "%"
    yaxis_id: soc
    curve: smooth
    data_generator: |
      return (entity.attributes.power_curve || []).filter(p => p[2] != null).map(p => [p[0] * 1000, p[2]]);
```

`graph_span` must cover the time of the last charge; use a longer span (for example `7d`) if you do not charge every day.

# Charging Location Recognition

Charging locations are resolved using the following priority.

```
Home Assistant Zones

↓

User Charging Locations

↓

FordPass

↓

OpenStreetMap Database

↓

Reverse Geocoding
```

This approach combines the strengths of all available data sources while allowing complete user customization.

---

# Linking Trips and Charging Sessions

Trips and charging sessions are stored independently.

However, Ford Triplog automatically links them whenever appropriate.

A charging session is typically associated with the previous trip when:

- the charging location is close to the trip destination
- charging starts shortly after the trip ends

This allows future dashboard views and timelines to present a complete travel history without merging the underlying records.

---

# Charging History

Every completed charging session is stored locally and is available through the charging history sensors.

Ford Triplog 2.2 can also export charging history as CSV. Optional date filtering can be used before downloading the generated file directly through Home Assistant.

Historical data remains available after:

- Home Assistant restart
- Integration update
- Vehicle restart
- System reboot

No manual backup is required beyond your normal Home Assistant backup strategy.

---

# Home Charging

Home charging locations can be created manually.

Benefits include:

- Consistent location names
- Reliable recognition
- Independent of OpenStreetMap
- Higher priority than public charging databases

Typical example:

```
Zuhause
```

---

# Workplace Charging

Workplace chargers can also be configured manually.

Typical example:

```
Arbeit
```

These locations are handled the same way as home charging locations and always take priority over the OpenStreetMap database.

---

# Public Charging

Public charging stations can be recognized automatically using:

- FordPass charging information
- User-defined locations
- OpenStreetMap charging database

If available, additional information such as provider, charging network and connectors is stored together with the charging session.

---

# Unknown Charging Locations

If Ford Triplog cannot identify a charging location, reverse geocoding is used as a fallback.

The charging session will still be recorded, typically including:

- Street
- City
- Country

You can later convert this location into a permanent user-defined charging location through the integration options.

Future charging sessions at the same place will then be recognized automatically.



---

# Charging Costs

Ford Triplog supports comprehensive charging cost tracking.

Charging sessions may contain:

- Energy costs
- Session fees
- Time-based fees
- Blocking fees
- Parking fees
- Additional costs
- Total charging cost
- Effective charging price
- Manual or automatic cost source
- Verified costs
- Receipt references

---

# Home Charging Tariffs

Charging sessions inside the configured Home zone can be priced automatically.

Supported features:

- Two seasonal tariffs
- Configurable summer and winter periods
- Automatic tariff selection
- Automatic home charging cost calculation

---

# Energy Tracking

Charging sessions distinguish between:

- Energy stored in the battery
- Energy billed by the charging provider
- Charging losses
- Effective charging price

---

# Statistics

Charging sessions contribute to the lifetime charging statistics.

Examples include:

- Total charging sessions
- Total charged energy
- Average charged energy
- Total charging time

Additional statistics will be introduced in future releases.

---

# Local Storage

Charging sessions are stored locally in the Ford Triplog storage directory.

No charging history is uploaded to external services.

This ensures:

- Full privacy
- Fast access
- Complete ownership of your data

---

# Frequently Asked Questions

## Can I edit a charging session?

The recorded vehicle data itself remains the historical basis of the charging session.

Ford Triplog allows charging-related metadata to be maintained afterwards, including costs and receipts. Clearly invalid or suspicious charging sessions, such as sessions with no charged energy, can also be selected and deleted through the integration options.

---

## Are charging sessions deleted after updates?

No.

Existing charging history is preserved during updates and storage migrations.

---

## Does Ford Triplog support AC and DC charging?

Yes.

Both AC and DC charging sessions are recorded automatically.

At present, the charging type is not explicitly distinguished in the recorded data.

---

## What happens if Home Assistant restarts during charging?

Ford Triplog includes recovery mechanisms designed to resume normal operation after a restart.

Depending on the timing of the restart and the available vehicle data, the current charging session is restored or completed automatically whenever possible.

---

## Is an internet connection required?

Only for:

- FordPass communication
- Downloading OpenStreetMap charging databases

Normal charging detection and charging history operate entirely locally.

---

## Dynamic tariffs and currencies

Since 2.7.0, the fixed home charging tariffs described above can be extended with dynamic Home Assistant electricity-price entities and vehicle-/zone-specific charging tariffs. Since 2.8.0, home tariffs support European currencies with a default currency for new tariffs, and price sensors in `p/kWh` for GBP in addition to `ct/kWh` (EUR) and `Rp/kWh` (CHF). See the [dynamic charging tariff guide](dynamic_charging_tariffs_2_7_beta.md) for setup and limitations.

## Charging in the Triplog panel

The **Triplog** sidebar panel lists charges in the day timeline. A charge in progress appears as **Charging now** with its location, battery level from start to now and energy so far, and refreshes every minute. After it is saved to the history, **Costs and receipts** lets you change its total cost and attach or download receipts. With [OCR](ocr.md) switched on, an attached receipt is read right away: check energy, total and currency, then choose **Apply**. If the receipt shows no amount (for example a photo of a wallbox display), the total is calculated with your tariff. Receipts attached earlier can be read with **Read values from …**.
