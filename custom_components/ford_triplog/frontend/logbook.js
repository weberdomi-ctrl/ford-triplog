const MAPLIBRE_ASSETS = "https://cdn.jsdelivr.net/npm/maplibre-gl@5.12.0/dist";
const BASEMAP_STYLES = {
  dark: "https://tiles.openfreemap.org/styles/dark",
  light: "https://tiles.openfreemap.org/styles/liberty",
};
const SWISS_IMAGERY = "https://wmts.geo.admin.ch/1.0.0/ch.swisstopo.swissimage/default/current/3857/{z}/{x}/{y}.jpeg";
const MAP_MODE_KEY = "ford-triplog-map-mode";

let mapLibrary;
function loadMapLibrary() {
  if (!mapLibrary) {
    mapLibrary = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = `${MAPLIBRE_ASSETS}/maplibre-gl.js`;
      script.integrity = "sha384-7+0QVD3+GoeOjaW35yTmpj0FR1K45ugw4ZUY0qEFomHSmAude6e9nB6/Xy5aPnzQ";
      script.crossOrigin = "anonymous";
      script.onload = () => {
        if (window.maplibregl?.Map) resolve(window.maplibregl);
        else reject(new Error("MapLibre is unavailable"));
      };
      script.onerror = () => {
        script.remove();
        reject(new Error("MapLibre could not be loaded"));
      };
      document.head.append(script);
    }).catch((error) => {
      mapLibrary = null;
      throw error;
    });
  }
  return mapLibrary;
}

const elementName = "ford-triplog-logbook";
// One color per drive, shared by the timeline and the map.
const TRIP_COLORS = ["#ff304f", "#2f7ff5", "#f59f00", "#12b886", "#ae3ec9", "#00a2c7", "#e8590c", "#5c7cfa"];
const LIVE_REFRESH_MS = 60000;
// With the MIME types: the file picker of the Home Assistant app for Android
// does not work reliably with file extensions only.
const RECEIPT_TYPES = ".pdf,.jpg,.jpeg,.png,.webp,application/pdf,image/jpeg,image/png,image/webp";
const ICONS = {
  trip: "mdi:car",
  charge: "mdi:ev-station",
  pause: "mdi:map-marker-outline",
};

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function icon(name) {
  const node = element("ha-icon");
  node.setAttribute("icon", name);
  return node;
}

function field(form, name, label, type, value = "") {
  const wrapper = element("label", label);
  const input = element("input");
  input.name = name;
  input.type = type;
  input.value = value ?? "";
  if (type === "number") {
    input.min = "0";
    input.step = "any";
  }
  wrapper.append(input);
  form.append(wrapper);
  return input;
}

// "Home → Work": zone names win over the town of the start/end address.
function tripTitle(row) {
  const from = row.start_zone || placeName(row.start_location) || "?";
  const to = row.end_zone || placeName(row.end_location) || "?";
  return from === to ? from : `${from} → ${to}`;
}

// "Wiesentalstrasse 4, 8730 Uznach" -> "Uznach"; "Home" -> "Home".
function placeName(text) {
  if (!text) return null;
  const parts = String(text).split(",").map((part) => part.trim()).filter(Boolean);
  if (!parts.length) return null;
  const last = parts[parts.length - 1].replace(/^(?:[A-Z]{1,2}-)?\d{4,5}\s+/, "");
  return last || parts[0];
}

const STYLE = `
  :host { display: block; min-height: 100%; color: var(--primary-text-color);
    background: var(--lovelace-background, var(--primary-background-color));
    --tl-radius: var(--ha-card-border-radius, 12px);
    --tl-card: var(--card-background-color, var(--ha-card-background));
    --tl-line: var(--divider-color);
    --tl-muted: var(--secondary-text-color);
    --tl-accent: var(--primary-color);
    --tl-soft: var(--secondary-background-color); }
  main { margin: auto; max-width: 84rem; padding: 0 1rem 2rem; }
  header { display: flex; align-items: center; gap: .5rem; min-height: 56px; }
  header h1 { flex: 1; }
  .vehicle-picture { height: 64px; max-width: 12rem; object-fit: contain; margin-block: .25rem; }
  .vehicle-picture[hidden] { display: none; }
  @media (max-width: 600px) { .vehicle-picture { height: 40px; max-width: 7rem; } }
  h1 { font-size: 1.5rem; font-weight: 500; margin: 0; }
  h2 { font-size: 1rem; font-weight: 500; margin: 0; }
  .toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: .5rem; margin: .25rem 0 1rem; }
  .day { display: flex; align-items: center; gap: .25rem; }
  select, input, button { box-sizing: border-box; font: inherit; color: inherit;
    border: 1px solid var(--tl-line); border-radius: 8px; padding: .45rem .65rem;
    background: var(--tl-card); min-height: 38px; }
  select:focus-visible, input:focus-visible, button:focus-visible, .card:focus-visible {
    outline: 2px solid var(--tl-accent); outline-offset: 1px; }
  button { cursor: pointer; display: inline-flex; align-items: center; gap: .35rem; }
  button:hover { background: var(--tl-soft); }
  button:disabled { cursor: default; opacity: .6; }
  button.icon { padding: .45rem; min-width: 38px; justify-content: center; }
  button.ghost { border-color: transparent; background: transparent; color: var(--tl-accent); padding-inline: .4rem; }
  button.ghost:hover { background: var(--tl-soft); }
  button.primary { color: var(--text-primary-color, #fff); background: var(--tl-accent); border-color: var(--tl-accent); }
  button ha-icon { --mdc-icon-size: 18px; }
  .kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(9.5rem, 1fr)); gap: .6rem; margin-bottom: 1rem; }
  .kpi { background: var(--tl-card); border: 1px solid var(--tl-line); border-radius: var(--tl-radius); padding: .7rem .9rem; }
  .kpi span { display: block; font-size: .8rem; color: var(--tl-muted); }
  .kpi b { display: block; font-size: 1.35rem; font-weight: 500; margin-top: .15rem; overflow-wrap: anywhere; }
  @media (max-width: 600px) {
    .kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .kpi b { font-size: 1.1rem; }
  }
  .layout { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1.15fr); gap: 1rem; align-items: start; }
  .map-column { position: sticky; top: 1rem; }
  @media (max-width: 900px) {
    .layout { grid-template-columns: minmax(0, 1fr); }
    .map-column { position: static; order: -1; }
  }
  .timeline { list-style: none; margin: 0; padding: 0; position: relative; }
  .timeline::before { content: ""; position: absolute; left: 4.15rem; top: .5rem; bottom: .5rem;
    width: 2px; background: var(--tl-line); }
  .item { display: grid; grid-template-columns: 3.1rem 2.2rem minmax(0, 1fr); gap: 0 .5rem;
    align-items: start; padding: .3rem 0; }
  .time { font-size: .85rem; color: var(--tl-muted); text-align: right; padding-top: .55rem;
    font-variant-numeric: tabular-nums; }
  .dot { position: relative; z-index: 1; width: 2.2rem; height: 2.2rem; border-radius: 50%;
    display: flex; align-items: center; justify-content: center; box-sizing: border-box;
    background: var(--tl-card); border: 2px solid var(--tl-line); color: var(--tl-muted); }
  .dot ha-icon { --mdc-icon-size: 18px; }
  .trip .dot { border-color: var(--trip-color, var(--tl-accent)); color: var(--trip-color, var(--tl-accent)); }
  .trip.selected .card { border-color: var(--trip-color, var(--tl-accent)); box-shadow: inset 3px 0 0 var(--trip-color, var(--tl-accent)); }
  .live .dot { animation: pulse 2s ease-in-out infinite; }
  .live .label::after { content: ""; display: inline-block; width: .5rem; height: .5rem; margin-left: .4rem;
    border-radius: 50%; background: var(--success-color, #43a047); vertical-align: middle; }
  @keyframes pulse { 50% { box-shadow: 0 0 0 .35rem color-mix(in srgb, var(--success-color, #43a047) 25%, transparent); } }
  @media (prefers-reduced-motion: reduce) { .live .dot { animation: none; } }
  .charge .dot { border-color: var(--success-color, #43a047); color: var(--success-color, #43a047); }
  .card { background: var(--tl-card); border: 1px solid var(--tl-line); border-radius: var(--tl-radius);
    padding: .65rem .85rem; min-width: 0; }
  .trip .card { cursor: pointer; }
  .trip .card:hover { border-color: var(--tl-muted); }
  .title { font-weight: 500; overflow-wrap: anywhere; }
  .chips { display: flex; flex-wrap: wrap; gap: .35rem; margin-top: .4rem; }
  .chip { font-size: .8rem; padding: .1rem .5rem; border-radius: 999px; background: var(--tl-soft);
    color: var(--tl-muted); white-space: nowrap; }
  .line { padding-top: .5rem; display: flex; flex-wrap: wrap; align-items: center; gap: .25rem .6rem; min-width: 0; }
  .line .label { font-weight: 500; }
  .line .meta { color: var(--tl-muted); overflow-wrap: anywhere; }
  .line .note { width: 100%; color: var(--tl-muted); font-style: italic; }
  .line > button.icon { margin-left: auto; }
  .line form, .line .actions { width: 100%; }
  .actions { display: flex; flex-wrap: wrap; gap: .4rem; margin-top: .2rem; }
  details { margin-top: .4rem; }
  summary { cursor: pointer; color: var(--tl-accent); font-size: .9rem; width: fit-content; }
  .curve { width: 100%; margin-top: .4rem; }
  .curve svg { display: block; width: 100%; height: auto; overflow: visible; }
  .curve .axis { stroke: var(--tl-line); stroke-width: 1; }
  .curve .power { fill: none; stroke: var(--success-color, #43a047); stroke-width: 2; stroke-linejoin: round; }
  .curve .area { fill: color-mix(in srgb, var(--success-color, #43a047) 15%, transparent); stroke: none; }
  .curve .soc { fill: none; stroke: var(--tl-accent); stroke-width: 1.5; stroke-dasharray: 4 3; }
  .curve text { font-size: 11px; fill: var(--tl-muted); font-variant-numeric: tabular-nums; }
  .curve .legend { display: flex; flex-wrap: wrap; gap: .3rem .9rem; font-size: .8rem; color: var(--tl-muted); margin-top: .25rem; }
  .curve .legend span::before { content: ""; display: inline-block; width: .9rem; height: 0; margin-right: .3rem;
    vertical-align: middle; border-top: 2px solid var(--success-color, #43a047); }
  .curve .legend span.soc-key::before { border-top: 2px dashed var(--tl-accent); }
  dl { display: grid; grid-template-columns: auto 1fr; gap: .3rem .9rem; margin: .5rem 0 0; font-size: .9rem; }
  dt { color: var(--tl-muted); }
  dd { margin: 0; overflow-wrap: anywhere; }
  .map-card { background: var(--tl-card); border: 1px solid var(--tl-line); border-radius: var(--tl-radius); padding: .75rem; }
  .map-header { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: .5rem; margin-bottom: .6rem; }
  .map-header label { display: flex; align-items: center; gap: .4rem; font-size: .9rem; color: var(--tl-muted); }
  .map-buttons { display: flex; flex-wrap: wrap; gap: .4rem; margin-bottom: .6rem; }
  .elevation { margin-bottom: .5rem; }
  .elevation svg { display: block; width: 100%; height: auto; touch-action: none; cursor: crosshair; }
  .elevation .area { fill: color-mix(in srgb, var(--tl-accent) 18%, transparent); }
  .elevation .line { fill: none; stroke: var(--tl-accent); stroke-width: 1.8; stroke-linejoin: round; }
  .elevation .grid { stroke: var(--tl-line); stroke-width: 1; }
  .elevation .cursor { stroke: var(--tl-text, currentColor); stroke-width: 1; stroke-dasharray: 3 2; }
  .elevation text { font-size: 11px; fill: var(--tl-muted); font-variant-numeric: tabular-nums; }
  .elevation .facts { display: flex; flex-wrap: wrap; gap: .2rem .9rem; font-size: .85rem; color: var(--tl-muted); margin-bottom: .25rem; }
  .elevation .facts b { color: var(--tl-text, inherit); font-weight: 600; }
  .elevation-marker { width: 12px; height: 12px; border-radius: 50%; background: var(--tl-accent); border: 2px solid #fff; box-shadow: 0 0 0 1px rgba(0,0,0,.35); }
  .route-map { height: clamp(18rem, 60vh, 38rem); border-radius: 10px; overflow: hidden; background: var(--tl-soft); }
  .map-empty { height: 14rem; border-radius: 10px; background: var(--tl-soft); color: var(--tl-muted);
    display: flex; align-items: center; justify-content: center; text-align: center; padding: 1rem; }
  .empty { background: var(--tl-card); border: 1px dashed var(--tl-line); border-radius: var(--tl-radius);
    padding: 2rem 1rem; text-align: center; color: var(--tl-muted); }
  form { margin: .6rem 0 0; padding: .8rem; border-radius: 10px; background: var(--tl-soft);
    display: grid; grid-template-columns: minmax(0, 1fr); gap: .6rem; cursor: default; }
  form input, form button { max-width: 100%; box-sizing: border-box; }
  form > button { justify-self: start; white-space: normal; overflow-wrap: anywhere; text-align: left; }
  form h2 { font-size: .95rem; }
  label { display: grid; grid-template-columns: minmax(0, 1fr); gap: .25rem; font-size: .9rem; }
  .segmented { display: inline-flex; border: 1px solid var(--tl-line); border-radius: 8px; overflow: hidden; }
  .segmented button { border: 0; border-radius: 0; min-height: 36px; }
  .segmented button + button { border-left: 1px solid var(--tl-line); }
  .segmented button[aria-pressed="true"] { background: var(--tl-accent); color: var(--text-primary-color, #fff); }
  .tabs { margin: .25rem 0 .75rem; }
  .period { display: flex; align-items: center; gap: .25rem; }
  .period-label { min-width: 9rem; text-align: center; font-weight: 500; }
  [hidden] { display: none !important; }
  .kpi small { display: block; font-size: .78rem; color: var(--tl-muted); margin-top: .1rem; }
  .kpi small.up { color: var(--warning-color, #f57c00); }
  .kpi small.down { color: var(--success-color, #43a047); }
  .statistics { display: grid; gap: 1rem; }
  .section-title { margin: .5rem 0 0; font-size: 1.05rem; }
  .facts-list { list-style: none; margin: .4rem 0 0; padding: 0; font-size: .8rem; color: var(--tl-muted); }
  .card-title { display: flex; justify-content: space-between; align-items: center; gap: .5rem; flex-wrap: wrap; margin-bottom: .5rem; }
  .card-title h2 { margin: 0; }
  .segmented.small button { min-height: 28px; padding: .15rem .6rem; font-size: .8rem; }
  .insight-pair { display: grid; grid-template-columns: repeat(auto-fit, minmax(20rem, 1fr)); gap: 1rem; }
  .bars text.value { fill: var(--primary-text-color); font-size: 13px; }
  .bars text.count { font-size: 11px; }
  .heatmap svg { max-width: 56rem; }
  .heatmap rect.heat { fill: var(--tl-accent); }
  .heatmap rect.heat.empty { fill: var(--tl-line); opacity: .35; }
  .stats-card p.detail { color: var(--tl-muted); font-size: .8rem; margin: .4rem 0 0; }
  .vehicle-card { margin-bottom: 1rem; }
  .vehicle-card h2 { margin-bottom: .5rem; }
  .vehicle-card .facts { display: grid; grid-template-columns: repeat(auto-fill, minmax(13rem, 1fr)); gap: .7rem 1.2rem; }
  .vehicle-card .fact span { display: block; font-size: .8rem; color: var(--tl-muted); }
  .vehicle-card .fact b { display: block; font-weight: 500; overflow-wrap: anywhere; }
  .vehicle-card .fact small { display: block; font-size: .8rem; color: var(--tl-muted); }
  .vehicle-card .fact small.warn { color: var(--warning-color, #f57c00); }
  .stats-row { display: grid; grid-template-columns: minmax(0, 2fr) minmax(16rem, 1fr); gap: 1rem; align-items: start; }
  @media (max-width: 900px) { .stats-row { grid-template-columns: minmax(0, 1fr); } }
  .costs dl { margin-top: 0; }
  .costs dd b { font-weight: 500; }
  .costs .detail { display: block; color: var(--tl-muted); font-size: .8rem; }
  .costs dl.total { border-top: 1px solid var(--tl-line); padding-top: .5rem; margin-top: .6rem; font-weight: 600; }
  .stats-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(18rem, 1fr)); gap: 1rem; }
  .stats-card h2 { margin-bottom: .5rem; }
  .bars svg { display: block; width: 100%; height: auto; }
  .bars .bar-group { cursor: pointer; outline: none; }
  .bars rect.bar, .bars rect.home { fill: var(--tl-accent); }
  .bars rect.work { fill: #7e57c2; }
  .bars rect.external { fill: #f9a825; }
  .bars .bar-group:hover rect, .bars .bar-group:focus-visible rect { filter: brightness(1.25); }
  .legend { display: flex; gap: 1rem; flex-wrap: wrap; font-size: .8rem; color: var(--tl-muted); margin-top: .35rem; }
  .legend .swatch { display: inline-block; width: .7rem; height: .7rem; border-radius: 2px; margin-right: .35rem; vertical-align: -1px; }
  .legend .swatch.home { background: var(--tl-accent); }
  .legend .swatch.work { background: #7e57c2; }
  .legend .swatch.external { background: #f9a825; }
  .bars .axis { stroke: var(--tl-line); }
  .bars text { font-size: 13px; fill: var(--tl-muted); font-variant-numeric: tabular-nums; }
  .ranking { list-style: none; margin: 0; padding: 0; }
  .ranking li { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: .1rem .75rem; padding: .45rem 0; border-top: 1px solid var(--tl-line); }
  .ranking li:first-child { border-top: 0; }
  .ranking .what { overflow-wrap: anywhere; }
  .ranking .value { text-align: right; font-variant-numeric: tabular-nums; }
  .ranking .meta { grid-column: 1 / -1; font-size: .8rem; color: var(--tl-muted); }
  .ranking button.ghost { padding: 0; min-height: 0; text-align: left; }
  table.periods { width: 100%; border-collapse: collapse; font-size: .9rem; font-variant-numeric: tabular-nums; }
  table.periods th, table.periods td { padding: .35rem .4rem; border-top: 1px solid var(--tl-line); text-align: right; }
  table.periods th:first-child, table.periods td:first-child { text-align: left; }
  table.periods thead th { border-top: 0; color: var(--tl-muted); font-weight: 500; }
  [role=status] { color: var(--tl-muted); }
  [role=alert] { color: var(--error-color); }
  p { margin: .4rem 0; }
  p:empty { display: none; }
  .repair { margin-top: 10px; }
  .repair fieldset { border: 1px solid var(--divider-color); border-radius: 8px; margin: 8px 0; padding: 8px 10px; display: grid; gap: 6px; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); }
  .repair legend { font-weight: 600; padding: 0 4px; }
  .repair .row-actions { grid-column: 1 / -1; display: flex; flex-wrap: wrap; gap: 6px; }
  .repair-map { grid-column: 1 / -1; height: 240px; border-radius: 8px; overflow: hidden; }
  .repair .danger { color: var(--error-color, #db4437); }
  .repair-log { margin-top: 16px; }
  .repair-log li { display: flex; gap: 8px; align-items: center; justify-content: space-between; padding: 4px 0; border-bottom: 1px solid var(--divider-color); }
  .repair-log .undone { opacity: .55; text-decoration: line-through; }
`;

class FordTriplogLogbook extends HTMLElement {
  set hass(value) {
    const wasDark = this._hass?.themes?.darkMode;
    this._hass = value;
    if (this.mapMode === "auto" && wasDark !== value?.themes?.darkMode) this.updateBasemap();
    if (this.isConnected && !this.main) this.start();
    this.updatePicture();
  }

  set narrow(value) {
    this._narrow = value;
    if (this.menu) this.menu.narrow = value;
  }

  connectedCallback() {
    if (this._hass && !this.main) this.start();
    else if (this.routeTarget) void this.showRoute(this.routeTarget);
    if (this.hasLive) this.startLiveRefresh();
  }

  disconnectedCallback() {
    this.routeRequest = null;
    this.clearMap();
    this.stopLiveRefresh();
  }

  start() {
    this.lang = this._hass.language?.startsWith("de") ? "de" : "en";
    this.mapMode = "auto";
    try {
      const saved = localStorage.getItem(MAP_MODE_KEY);
      if (["auto", "light", "dark", "swiss-imagery"].includes(saved)) this.mapMode = saved;
    } catch {
      // Storage may be disabled in embedded browsers.
    }
    const root = this.attachShadow({ mode: "open" });
    this.main = element("main");

    const header = element("header");
    this.menu = element("ha-menu-button");
    this.menu.hass = this._hass;
    this.menu.narrow = this._narrow;
    this.picture = element("img", null, "vehicle-picture");
    this.picture.alt = "";
    this.picture.hidden = true;
    this.picture.addEventListener("error", () => { this.picture.hidden = true; });
    header.append(
      this.menu, element("h1", "Triplog"), this.picture,
      this.iconButton("mdi:refresh", this.t("Refresh", "Aktualisieren"), () => this.refresh()),
    );

    const toolbar = element("div", null, "toolbar");
    this.vehicle = element("select");
    this.vehicle.setAttribute("aria-label", this.t("Vehicle", "Fahrzeug"));
    this.vehicle.addEventListener("change", () => this.refresh());
    const day = element("div", null, "day");
    this.day = element("input");
    this.day.type = "date";
    this.day.setAttribute("aria-label", this.t("Date", "Datum"));
    this.day.addEventListener("change", () => { if (this.day.value) this.load(); });
    day.append(
      this.iconButton("mdi:chevron-left", this.t("Previous day", "Vorheriger Tag"), () => this.shiftDay(-1)),
      this.day,
      this.iconButton("mdi:chevron-right", this.t("Next day", "Nächster Tag"), () => this.shiftDay(1)),
      this.button(this.t("Today", "Heute"), () => {
        this.day.value = "";
        this.load();
      }),
    );
    this.dayControls = day;
    this.periodControls = element("div", null, "period");
    this.periodSwitch = element("div", null, "segmented");
    this.periodButtons = {};
    for (const [period, label] of [
      ["month", this.t("Month", "Monat")], ["year", this.t("Year", "Jahr")], ["all", this.t("All", "Gesamt")],
    ]) {
      const button = this.button(label, () => {
        this.statsPeriod = period;
        this.statsKey = null;
        this.loadStatistics();
      });
      this.periodButtons[period] = button;
      this.periodSwitch.append(button);
    }
    this.periodLabel = element("span", null, "period-label");
    this.periodPrevious = this.iconButton("mdi:chevron-left", this.t("Previous period", "Vorheriger Zeitraum"), () => this.shiftPeriod(-1));
    this.periodNext = this.iconButton("mdi:chevron-right", this.t("Next period", "Nächster Zeitraum"), () => this.shiftPeriod(1));
    this.periodControls.append(this.periodSwitch, this.periodPrevious, this.periodLabel, this.periodNext);
    toolbar.append(this.vehicle, day, this.periodControls);

    this.tabs = element("div", null, "segmented tabs");
    this.tabButtons = {
      logbook: this.button(this.t("Logbook", "Logbuch"), () => this.setView("logbook")),
      statistics: this.button(this.t("Statistics", "Statistik"), () => this.setView("statistics")),
      charging: this.button(this.t("Charging", "Laden"), () => this.setView("charging")),
    };
    this.tabs.append(this.tabButtons.logbook, this.tabButtons.statistics, this.tabButtons.charging);
    this.statsPeriod = "month";
    this.statsKey = null;

    this.status = element("p");
    this.status.setAttribute("role", "status");
    this.error = element("p");
    this.error.setAttribute("role", "alert");
    this.kpis = element("section", null, "kpis");
    this.kpis.setAttribute("aria-label", this.t("Day summary", "Tagesübersicht"));

    const layout = element("div", null, "layout");
    const timelineColumn = element("section");
    timelineColumn.setAttribute("aria-label", this.t("Timeline", "Tagesablauf"));
    this.timeline = element("ol", null, "timeline");
    this.repairLog = element("details", null, "repair-log");
    this.repairLog.append(element("summary", this.t("Change log", "Änderungsprotokoll")));
    this.repairLog.addEventListener("toggle", () => { if (this.repairLog.open) void this.loadRepairLog(); });
    timelineColumn.append(this.timeline, this.repairLog);
    const mapColumn = element("aside", null, "map-column");
    this.mapCard = element("div", null, "map-card");
    mapColumn.append(this.mapCard);
    layout.append(timelineColumn, mapColumn);

    this.layout = layout;
    this.statsView = element("section", null, "statistics");
    this.statsView.setAttribute("aria-label", this.t("Statistics", "Statistik"));
    this.vehicleCard = element("section", null, "card vehicle-card");
    this.vehicleCard.setAttribute("aria-label", this.t("Vehicle", "Fahrzeug"));
    this.main.append(header, this.tabs, toolbar, this.status, this.error, this.vehicleCard, this.kpis, layout, this.statsView);
    const style = element("style", STYLE);
    const mapStyle = element("link");
    mapStyle.rel = "stylesheet";
    mapStyle.href = `${MAPLIBRE_ASSETS}/maplibre-gl.css`;
    mapStyle.integrity = "sha384-mnM9NG1099tBMNxdDQNDKIxYcn/fmqQXFJvbT5l1MsrWvzfxBEffceBsw75/cW2R";
    mapStyle.crossOrigin = "anonymous";
    this.mapStyleReady = new Promise((resolve) => {
      mapStyle.addEventListener("load", () => resolve(true), { once: true });
      mapStyle.addEventListener("error", () => resolve(false), { once: true });
    });
    root.append(style, mapStyle, this.main);
    this.setView("logbook");
  }

  setView(view) {
    this.view = view;
    const stats = view === "statistics" || view === "charging";
    for (const [name, button] of Object.entries(this.tabButtons)) {
      button.setAttribute("aria-pressed", String(name === view));
    }
    this.dayControls.hidden = stats;
    this.periodControls.hidden = !stats;
    this.layout.hidden = stats;
    this.statsView.hidden = !stats;
    this.vehicleCard.hidden = true;
    if (stats) {
      this.stopLiveRefresh();
      this.clearMap();
      this.loadStatistics();
    } else {
      this.load();
    }
  }

  refresh() {
    if (this.view !== "logbook") this.loadStatistics();
    else this.load();
  }

  shiftPeriod(step) {
    const key = this.statsKey;
    if (!key || this.statsPeriod === "all") return;
    if (this.statsPeriod === "year") {
      this.statsKey = String(Number(key) + step);
    } else {
      const [year, month] = key.split("-").map(Number);
      const date = new Date(year, month - 1 + step, 1);
      this.statsKey = `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}`;
    }
    this.loadStatistics();
  }

  periodName(period, key) {
    if (period === "all" || !key) return this.t("All time", "Gesamt");
    if (period === "year") return key;
    const [year, month] = key.split("-").map(Number);
    return new Intl.DateTimeFormat(this.lang, { month: "long", year: "numeric" }).format(new Date(year, month - 1, 1));
  }

  // Open the logbook on one day, e.g. from a bar of the month chart.
  openDay(day) {
    this.day.value = day;
    this.setView("logbook");
  }

  async loadStatistics() {
    const request = Symbol();
    this.request = request;
    this.status.textContent = this.t("Loading…", "Wird geladen…");
    this.error.textContent = "";
    for (const [period, button] of Object.entries(this.periodButtons)) {
      button.setAttribute("aria-pressed", String(period === this.statsPeriod));
    }
    const charging = this.view === "charging";
    const query = {
      type: charging ? "ford_triplog/charging_statistics" : "ford_triplog/statistics",
      period: this.statsPeriod,
    };
    if (this.vehicle.value) query.entry_id = this.vehicle.value;
    if (this.statsKey) query.key = this.statsKey;
    try {
      const data = await this._hass.callWS(query);
      if (request !== this.request) return;
      if (!this.vehicle.options.length) {
        for (const [id, name] of Object.entries(data.vehicles)) {
          const option = element("option", String(name).replace(/^Ford Triplog\s*[–-]\s*/, ""));
          option.value = id;
          this.vehicle.append(option);
        }
      }
      this.vehicle.value = data.entry_id ?? "";
      this.statsKey = data.key;
      this.status.textContent = "";
      if (charging) this.renderCharging(data);
      else this.renderStatistics(data);
    } catch (error) {
      if (request !== this.request) return;
      this.status.textContent = "";
      this.error.textContent = error.message ?? String(error);
    }
  }

  // "+12 % vs. previous month"; lower consumption is shown as good.
  change(current, previous, label, lowerIsBetter = false) {
    if (current == null || previous == null || !Number(previous)) return null;
    const percent = (Number(current) - Number(previous)) / Math.abs(Number(previous)) * 100;
    if (Math.abs(percent) < 0.5) return { text: `± 0 % ${label}`, className: "" };
    const sign = percent > 0 ? "+" : "−";
    const better = lowerIsBetter ? percent < 0 : null;
    return {
      text: `${sign}${this.number(Math.abs(percent), 0)} % ${label}`,
      className: better == null ? "" : better ? "down" : "up",
    };
  }

  updatePeriodControls(data) {
    const period = data.period;
    this.periodLabel.textContent = this.periodName(period, data.key);
    const today = new Date();
    const currentMonth = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, "0")}`;
    const first = data.first_day ?? null;
    this.periodPrevious.disabled = period === "all" || !first || (data.key ?? "") <= first.slice(0, data.key.length);
    this.periodNext.disabled = period === "all" || (data.key ?? "") >= currentMonth.slice(0, (data.key ?? "").length);
    this.periodPrevious.hidden = this.periodNext.hidden = period === "all";
  }

  renderStatistics(data) {
    const period = data.period;
    this.updatePeriodControls(data);

    this.renderVehicle(data.vehicle);
    const totals = data.totals;
    const previous = data.previous_totals;
    const versus = this.versusLabel(period, data.previous_key, data.previous_until);
    if (!totals || !totals.trip_count) {
      this.kpis.hidden = true;
      this.statsView.replaceChildren(element("div", this.t("No trips in this period.", "Keine Fahrten in diesem Zeitraum."), "empty"));
      return;
    }
    const tiles = [
      [this.t("Trips", "Fahrten"), this.number(totals.trip_count, 0), this.change(totals.trip_count, previous?.trip_count, versus)],
      [this.t("Distance", "Distanz"), this.measure(totals.distance_km, "km", 0), this.change(totals.distance_km, previous?.distance_km, versus)],
      [this.t("Driving time", "Fahrzeit"), this.duration(totals.duration_seconds), null],
      [this.t("Energy used", "Fahrenergie"), this.measure(totals.energy_kwh, "kWh", 0), null],
      [this.t("Consumption", "Verbrauch"), this.measure(totals.consumption_kwh_100km, "kWh/100 km"),
        this.change(totals.consumption_kwh_100km, previous?.consumption_kwh_100km, versus, true)],
      [this.t("Driving days", "Fahrtage"), this.number(totals.driving_days, 0), null],
      [this.t("Longest trip", "Längste Fahrt"), this.measure(totals.longest_trip_km, "km"), null],
    ].filter(([, value]) => value);
    this.kpis.replaceChildren(...tiles.map(([label, value, delta]) => {
      const tile = element("div", null, "kpi");
      tile.append(element("span", label), element("b", value));
      if (delta) tile.append(element("small", delta.text, delta.className));
      return tile;
    }));
    this.kpis.hidden = false;

    const chartCard = element("div", null, "card stats-card bars");
    chartCard.append(element("h2", this.t("Distance", "Distanz")));
    chartCard.append(this.barChart(this.chartRows(data), period));
    const top = element("div", null, "stats-row");
    top.append(chartCard, this.costCard(data));
    const cards = [top];
    if (period !== "month") cards.push(this.periodTable(data.breakdown, period));
    const grid = element("div", null, "stats-grid");
    grid.append(
      this.rankingCard(this.t("Longest trips", "Längste Fahrten"), data.top_trips, (trip) => ({
        what: `${trip.from} → ${trip.to}`,
        value: this.measure(trip.distance_km, "km"),
        meta: [new Intl.DateTimeFormat(this.lang, { dateStyle: "medium" }).format(new Date(trip.start_time)),
          trip.duration_seconds ? this.duration(trip.duration_seconds) : null,
          this.measure(trip.consumption_kwh_100km, "kWh/100 km")].filter(Boolean).join(" · "),
        day: trip.start_time.slice(0, 10),
      })),
      this.rankingCard(this.t("Frequent routes", "Häufige Strecken"), data.top_routes, (route) => ({
        what: route.from === route.to ? route.from : `${route.from} → ${route.to}`,
        value: `${this.number(route.count, 0)}×`,
        meta: [this.measure(route.distance_km, "km", 0), this.measure(route.consumption_kwh_100km, "kWh/100 km")].filter(Boolean).join(" · "),
      })),
      this.rankingCard(this.t("Frequent destinations", "Häufige Ziele"), data.top_destinations, (item) => ({
        what: item.name, value: `${this.number(item.count, 0)}×`,
      })),
    );
    this.statsView.replaceChildren(...cards, grid, ...this.insights(data.insights));
  }

  renderCharging(data) {
    const period = data.period;
    this.updatePeriodControls(data);
    this.vehicleCard.hidden = true;
    const totals = data.totals;
    const previous = data.previous_totals;
    const currency = data.currency || "CHF";
    const versus = this.versusLabel(period, data.previous_key, data.previous_until);
    if (!totals || !totals.charge_count) {
      this.kpis.hidden = true;
      this.statsView.replaceChildren(element("div", this.t("No charges in this period.", "Keine Ladungen in diesem Zeitraum."), "empty"));
      return;
    }
    const tiles = [
      [this.t("Charges", "Ladungen"), this.number(totals.charge_count, 0), this.change(totals.charge_count, previous?.charge_count, versus)],
      [this.t("Charged", "Geladen"), this.measure(totals.energy_kwh, "kWh", 0), this.change(totals.energy_kwh, previous?.energy_kwh, versus)],
      [this.t("Costs", "Kosten"), totals.cost != null ? this.money(totals.cost, currency, totals.cost >= 1000 ? 0 : 2) : null, this.change(totals.cost, previous?.cost, versus, true)],
      [this.t("Average price per kWh", "Ø Preis pro kWh"), totals.price_per_kwh != null ? this.money(totals.price_per_kwh, currency) : null,
        this.change(totals.price_per_kwh, previous?.price_per_kwh, versus, true)],
      [this.t("Charging losses", "Ladeverluste"), totals.loss_percent != null ? `${this.number(totals.loss_percent, 1)} %` : null, null],
      [this.t("At home", "Zuhause"), totals.home_share_percent != null ? `${this.number(totals.home_share_percent, 0)} %` : null, null],
      [this.t("DC fast charging", "DC-Schnellladen"), totals.dc_share_percent != null ? `${this.number(totals.dc_share_percent, 0)} %` : null,
        totals.dc_count ? { text: `${this.number(totals.dc_count, 0)}×`, className: "" } : null],
    ].filter(([, value]) => value);
    this.kpis.replaceChildren(...tiles.map(([label, value, delta]) => {
      const tile = element("div", null, "kpi");
      tile.append(element("span", label), element("b", value));
      if (delta) tile.append(element("small", delta.text, delta.className));
      return tile;
    }));
    this.kpis.hidden = false;

    const placeNames = { "@home": this.t("Home", "Zuhause"), "@work": this.t("Work", "Arbeit"), "?": this.t("Unknown", "Unbekannt") };
    const series = [
      { key: "home_kwh", className: "home", label: this.t("At home", "Zuhause") },
      { key: "work_kwh", className: "work", label: this.t("At work", "Arbeit") },
      { key: "external_kwh", className: "external", label: this.t("On the road", "Unterwegs") },
    ].filter((item) => data.breakdown.some((row) => row[item.key]));
    const chartCard = element("div", null, "card stats-card bars");
    chartCard.append(element("h2", this.t("Charged energy", "Geladene Energie")));
    const rows = this.chartRows(data).map((row) => ({ home_kwh: 0, work_kwh: 0, external_kwh: 0, ...row }));
    chartCard.append(this.barChart(rows, period, {
      series: series.length ? series : [{ key: "energy_kwh", className: "home" }],
      label: this.t("Charged energy per period", "Geladene Energie pro Zeitraum"),
      describe: (row) => [
        this.measure(row.energy_kwh, "kWh"),
        `${this.number(row.charge_count, 0)} ${this.t("charges", "Ladungen")}`,
        row.cost != null ? this.money(row.cost, currency) : null,
      ],
    }));
    const top = element("div", null, "stats-row");
    const cards = [top];
    if (period !== "month") {
      const card = element("div", null, "card stats-card");
      const monthly = data.breakdown[0]?.key.length === 7;
      card.append(element("h2", monthly ? this.t("Months", "Monate") : this.t("Years", "Jahre")));
      const table = element("table", null, "periods");
      const head = element("tr");
      const columns = [
        [monthly ? this.t("Month", "Monat") : this.t("Year", "Jahr"), null],
        [this.t("Charges", "Ladungen"), null],
        [this.t("Home kWh", "Zuhause kWh"), "home_kwh"],
        [this.t("Work kWh", "Arbeit kWh"), "work_kwh"],
        [this.t("Road kWh", "Unterwegs kWh"), "external_kwh"],
        [this.t("Costs", "Kosten"), null],
      ].filter(([, key]) => !key || data.breakdown.some((row) => row[key]));
      const shown = new Set(columns.map(([, key]) => key).filter(Boolean));
      for (const [label] of columns) head.append(element("th", label));
      const thead = element("thead");
      thead.append(head);
      const tbody = element("tbody");
      for (const row of data.breakdown) {
        const line = element("tr");
        const name = monthly
          ? new Intl.DateTimeFormat(this.lang, { month: "long", year: period === "all" ? "numeric" : undefined }).format(new Date(Number(row.key.slice(0, 4)), Number(row.key.slice(5, 7)) - 1, 1))
          : row.key;
        for (const value of [name, this.number(row.charge_count, 0),
          ...["home_kwh", "work_kwh", "external_kwh"].filter((key) => shown.has(key)).map((key) => this.number(row[key], 0)),
          row.cost != null ? this.money(row.cost, currency) : "–"]) line.append(element("td", value));
        tbody.append(line);
      }
      table.append(thead, tbody);
      card.append(table);
      cards.push(card);
    }

    const chargeLine = (charge) => ({
      what: `${charge.place}${charge.is_dc ? " · DC" : ""}`,
      value: this.measure(charge.energy_kwh, "kWh", 1),
      meta: [new Intl.DateTimeFormat(this.lang, { dateStyle: "medium" }).format(new Date(charge.start_time)),
        charge.start_soc != null && charge.end_soc != null ? `${this.number(charge.start_soc, 0)} → ${this.number(charge.end_soc, 0)} %` : null,
        charge.duration_seconds ? this.duration(charge.duration_seconds) : null,
        charge.average_kw ? `Ø ${this.measure(charge.average_kw, "kW")}` : null,
        charge.cost != null ? this.money(charge.cost, charge.currency || currency) : null].filter(Boolean).join(" · "),
      day: charge.start_time.slice(0, 10),
    });
    const groupLine = (item, withPower) => ({
      what: placeNames[item.name] ?? item.name,
      value: `${this.number(item.count, 0)}×`,
      meta: [this.measure(item.energy_kwh, "kWh", 0),
        item.cost != null ? this.money(item.cost, item.currency || currency) : null,
        item.price_per_kwh != null ? `Ø ${this.money(item.price_per_kwh, item.currency || currency)}/kWh` : null,
        withPower && item.average_kw ? `Ø ${this.measure(item.average_kw, "kW")}` : null,
        withPower && item.peak_kw ? `max. ${this.measure(item.peak_kw, "kW", 0)}` : null].filter(Boolean).join(" · "),
    });
    top.append(chartCard, this.rankingCard(this.t("Fastest charges", "Schnellste Ladungen"), data.fastest_charges, (charge) => ({
      ...chargeLine(charge), value: this.measure(charge.average_kw, "kW", 1),
    })));
    const grid = element("div", null, "stats-grid");
    grid.append(
      this.rankingCard(this.t("Charging places", "Ladeorte"), data.top_places, (item) => groupLine(item, false)),
      this.rankingCard(this.t("Providers", "Anbieter"), data.top_providers, (item) => groupLine(item, true)),
      this.rankingCard(this.t("Largest charges", "Grösste Ladungen"), data.largest_charges, chargeLine),
    );
    this.statsView.replaceChildren(...cards, grid);
  }

  // "noch 22 Monate" / "noch 12 Tage" / "abgelaufen".
  remaining(days) {
    if (days == null) return null;
    if (days < 0) return this.t("expired", "abgelaufen");
    if (days > 60) {
      const months = Math.round(days / 30.44);
      return months >= 24
        ? this.t(`${this.number(months / 12, 1)} years left`, `noch ${this.number(months / 12, 1)} Jahre`)
        : this.t(`${months} months left`, `noch ${months} Monate`);
    }
    return this.t(`${days} days left`, `noch ${days} Tage`);
  }

  shortDate(value) {
    if (!value) return null;
    const date = new Date(`${value.slice(0, 10)}T12:00:00`);
    return Number.isNaN(date.getTime()) ? value : new Intl.DateTimeFormat(this.lang, { dateStyle: "medium" }).format(date);
  }

  renderVehicle(info) {
    this.vehicleCard.replaceChildren();
    if (!info) {
      this.vehicleCard.hidden = true;
      return;
    }
    const title = [info.make, info.model].filter(Boolean).join(" ") || info.name || this.t("Vehicle", "Fahrzeug");
    this.vehicleCard.append(element("h2", title));
    const facts = element("div", null, "facts");
    const add = (label, value, detail, warn = false) => {
      if (value == null || value === "") return;
      const fact = element("div", null, "fact");
      fact.append(element("span", label), element("b", value));
      if (detail) fact.append(element("small", detail, warn ? "warn" : ""));
      facts.append(fact);
    };
    add(this.t("VIN", "FIN"), info.vin);
    add(this.t("Registration", "Kennzeichen"), info.registration_number);
    add(this.t("First registration", "1. Inverkehrsetzung"), this.shortDate(info.first_registration));
    add(this.t("Odometer", "Kilometerstand"), this.measure(info.odometer_km, "km", 0));
    add(this.t("Power / battery", "Leistung / Akku"), [this.measure(info.power_kw, "kW", 0),
      this.measure(info.battery_capacity_kwh, "kWh", 1)].filter(Boolean).join(" · ") || null);
    const financing = info.financing;
    if (financing) {
      const kind = financing.financing_type === "leasing" ? this.t("Leasing", "Leasing") : this.t("Financing", "Finanzierung");
      const km = financing.allowed_km
        ? [financing.driven_km != null
            ? `${this.number(financing.driven_km, 0)} / ${this.number(financing.allowed_km, 0)} km`
            : this.t(`${this.number(financing.allowed_km, 0)} km included`, `${this.number(financing.allowed_km, 0)} km inklusive`),
          financing.allowed_km_today != null ? this.t(`plan today ${this.number(financing.allowed_km_today, 0)} km`,
            `Soll heute ${this.number(financing.allowed_km_today, 0)} km`) : null].filter(Boolean).join(" · ")
        : null;
      const over = financing.driven_km != null && financing.allowed_km_today != null
        && financing.driven_km > financing.allowed_km_today;
      add(`${kind}${financing.provider ? ` (${financing.provider})` : ""}`,
        financing.end_date ? this.t(`until ${this.shortDate(financing.end_date)}`, `bis ${this.shortDate(financing.end_date)}`) : null,
        [this.remaining(financing.days_left), km].filter(Boolean).join(" · "), over);
      if (financing.projected_km != null) {
        const excess = financing.projected_excess_km;
        const sign = excess > 0 ? "+" : excess < 0 ? "−" : "±";
        add(this.t("Projection at contract end", "Hochrechnung Vertragsende"),
          `~${this.number(financing.projected_km, 0)} km`,
          [`${sign}${this.number(Math.abs(excess), 0)} km`,
            financing.projected_excess_cost != null
              ? this.t(`about ${this.money(financing.projected_excess_cost, financing.currency)} for extra km`,
                `ca. ${this.money(financing.projected_excess_cost, financing.currency)} Mehrkilometer`) : null,
          ].filter(Boolean).join(" · "), excess > 0);
      }
    }
    const warrantyNames = {
      vehicle: this.t("Vehicle warranty", "Garantie Fahrzeug"),
      ev_components: this.t("EV components warranty", "Garantie E-Komponenten"),
      hv_battery: this.t("HV battery warranty", "Garantie HV-Batterie"),
    };
    for (const warranty of info.warranties ?? []) {
      add(warrantyNames[warranty.type] ?? warranty.type,
        warranty.end_date ? this.t(`until ${this.shortDate(warranty.end_date)}`, `bis ${this.shortDate(warranty.end_date)}`)
          : this.measure(warranty.mileage_limit_km, "km", 0),
        [this.remaining(warranty.days_left),
          warranty.mileage_limit_km ? (warranty.km_left != null
            ? this.t(`${this.number(warranty.km_left, 0)} of ${this.number(warranty.mileage_limit_km, 0)} km left`,
              `noch ${this.number(warranty.km_left, 0)} von ${this.number(warranty.mileage_limit_km, 0)} km`)
            : this.measure(warranty.mileage_limit_km, "km", 0)) : null].filter(Boolean).join(" · "),
        warranty.days_left != null && warranty.days_left < 0);
    }
    if (info.insurance) {
      add(this.t("Insurance", "Versicherung") + (info.insurance.provider ? ` (${info.insurance.provider})` : ""),
        info.insurance.valid_to ? this.t(`until ${this.shortDate(info.insurance.valid_to)}`, `bis ${this.shortDate(info.insurance.valid_to)}`) : null,
        this.remaining(info.insurance.days_left), info.insurance.days_left != null && info.insurance.days_left < 30);
    }
    this.vehicleCard.append(facts);
    this.vehicleCard.hidden = false;
  }

  // "vs. Nov 1–19" in a running month, "vs. previous month" otherwise.
  versusLabel(period, previousKey, until) {
    if (until && period === "month" && previousKey) {
      const [year, month] = previousKey.split("-").map(Number);
      const monthName = new Intl.DateTimeFormat(this.lang, { month: "short" }).format(new Date(year, month - 1, 1));
      const lastDay = Number(until.slice(8, 10)) - 1;
      return this.lang === "de" ? `ggü. 1.–${lastDay}. ${monthName}` : `vs. ${monthName} 1–${lastDay}`;
    }
    if (until && period === "year") {
      const last = new Date(`${until}T12:00:00`);
      last.setDate(last.getDate() - 1);
      const date = new Intl.DateTimeFormat(this.lang, { day: "numeric", month: "numeric" }).format(last);
      return this.t(`vs. previous year until ${date}`, `ggü. Vorjahr bis ${date}`);
    }
    return period === "month" ? this.t("vs. previous month", "ggü. Vormonat")
      : this.t("vs. previous year", "ggü. Vorjahr");
  }

  costCard(data) {
    const card = element("div", null, "card stats-card costs");
    card.append(element("h2", this.t("Costs", "Kosten")));
    const currency = data.currency || "CHF";
    const list = element("dl");
    let total = 0;
    let hasCost = false;
    const add = (label, value, detail) => {
      if (value == null) return;
      list.append(element("dt", label));
      const dd = element("dd");
      dd.append(element("b", value));
      if (detail) dd.append(element("span", detail, "detail"));
      list.append(dd);
    };
    const places = {
      home: this.t("Charging at home", "Laden zuhause"),
      work: this.t("Charging at work", "Laden Arbeit"),
      external: this.t("Charging on the road", "Laden unterwegs"),
    };
    for (const row of data.charge_costs ?? []) {
      const sameCurrency = !row.currency || row.currency === currency;
      if (row.cost != null && sameCurrency) {
        total += row.cost;
        hasCost = true;
      }
      add(
        places[row.place] ?? row.place,
        row.cost != null ? this.money(row.cost, row.currency || currency) : this.measure(row.energy_kwh, "kWh", 0),
        [row.cost != null ? this.measure(row.billed_kwh ?? row.energy_kwh, "kWh", 0) : null,
          row.price_per_kwh != null ? `Ø ${this.money(row.price_per_kwh, row.currency || currency)}/kWh` : null,
          `${this.number(row.charge_count, 0)}×`].filter(Boolean).join(" · "),
      );
    }
    const vehicleLabels = {
      financing: this.t("Financing / leasing", "Finanzierung / Leasing"),
      insurance: this.t("Insurance", "Versicherung"),
      road_tax: this.t("Road tax", "Verkehrssteuer"),
      maintenance_repairs: this.t("Maintenance and repairs", "Service und Reparaturen"),
      tolls_vignettes: this.t("Tolls and vignettes", "Maut und Vignette"),
      other_costs: this.t("Other costs", "Übrige Kosten"),
    };
    for (const [key, label] of Object.entries(vehicleLabels)) {
      const value = data.vehicle_costs?.[key];
      if (!value) continue;
      total += value;
      hasCost = true;
      add(label, this.money(value, currency));
    }
    if (!hasCost && !list.childElementCount) {
      card.append(element("p", this.t("No costs in this period.", "Keine Kosten in diesem Zeitraum.")));
      return card;
    }
    card.append(list);
    const from = data.first_day;
    if (data.vehicle_costs && from && (!data.key || from.slice(0, data.key.length) === data.key)
        && from.slice(0, 7) !== (data.key ?? "").slice(0, 7)) {
      const start = new Intl.DateTimeFormat(this.lang, { month: "long", year: "numeric" })
        .format(new Date(Number(from.slice(0, 4)), Number(from.slice(5, 7)) - 1, 1));
      card.append(element("p", this.t(`Vehicle costs from ${start}, when the first trip was recorded.`,
        `Fahrzeugkosten ab ${start}, dem Beginn der Aufzeichnung.`), "detail"));
    }
    if (hasCost) {
      const distance = data.totals?.distance_km;
      const summary = element("dl", null, "total");
      summary.append(element("dt", this.t("Total", "Total")), element("dd", this.money(total, currency)));
      if (distance) {
        summary.append(element("dt", this.t("Per km", "Pro km")), element("dd", this.money(total / distance, currency)));
      }
      card.append(summary);
    }
    return card;
  }

  // Consumption by temperature and trip length, trip starts by weekday/hour.
  insights(insights) {
    if (!insights) return [];
    const heading = element("h2", this.t("Insights", "Auswertungen"), "section-title");
    const pair = element("div", null, "insight-pair");

    const temperature = element("div", null, "card stats-card");
    const title = element("div", null, "card-title");
    title.append(element("h2", this.t("Consumption by outside temperature", "Verbrauch nach Aussentemperatur")));
    const chartSlot = element("div");
    const longKm = insights.long_trip_km ?? 10;
    const showTemperature = (long) => {
      this.temperatureLongOnly = long;
      const rows = (long ? insights.by_temperature_long : insights.by_temperature) ?? [];
      for (const [key, button] of Object.entries(toggle.buttons)) {
        button.setAttribute("aria-pressed", String((key === "long") === long));
      }
      chartSlot.replaceChildren(rows.length
        ? this.categoryChart(rows.map((row) => ({ ...row, label: `${row.bucket}…${row.bucket + 5} °C` })))
        : element("p", this.t("No trips with an outside temperature yet.", "Noch keine Fahrten mit Aussentemperatur."), "detail"));
    };
    const toggle = element("div", null, "segmented small");
    toggle.buttons = {
      all: this.button(this.t("All trips", "Alle Fahrten"), () => showTemperature(false)),
      long: this.button(this.t(`From ${longKm} km`, `Ab ${longKm} km`), () => showTemperature(true)),
    };
    toggle.append(toggle.buttons.all, toggle.buttons.long);
    title.append(toggle);
    temperature.append(title, chartSlot);
    showTemperature(Boolean(this.temperatureLongOnly));
    const coverage = insights.climate_coverage;
    if (coverage && coverage.with_temperature < coverage.trip_count) {
      temperature.append(element("p", this.t(
        `${coverage.with_temperature} of ${coverage.trip_count} trips have an outside temperature.`,
        `${coverage.with_temperature} von ${coverage.trip_count} Fahrten haben eine Aussentemperatur.`), "detail"));
    }

    const distance = element("div", null, "card stats-card");
    distance.append(element("h2", this.t("Consumption by trip length", "Verbrauch nach Fahrtlänge")));
    const limits = insights.distance_classes ?? [];
    const distanceLabel = (index) => index === 0 ? `< ${limits[0]} km`
      : index >= limits.length ? `> ${limits[limits.length - 1]} km`
        : `${limits[index - 1]}–${limits[index]} km`;
    distance.append(this.categoryChart((insights.by_distance ?? []).map((row) => ({
      ...row, label: distanceLabel(row.bucket),
    }))));
    pair.append(temperature, distance);

    const second = element("div", null, "insight-pair");
    const elevation = element("div", null, "card stats-card");
    elevation.append(element("h2", this.t("Consumption by elevation change", "Verbrauch nach Höhenunterschied")));
    const bounds = insights.elevation_classes ?? [];
    const signed = (value) => `${value > 0 ? "+" : value < 0 ? "−" : "±"}${Math.abs(value)}`;
    const elevationLabel = (index) => index === 0 ? `< ${signed(bounds[0])} m`
      : index >= bounds.length ? `> ${signed(bounds[bounds.length - 1])} m`
        : `${signed(bounds[index - 1])}…${signed(bounds[index])}`;
    if (insights.by_elevation?.length) {
      elevation.append(this.categoryChart(insights.by_elevation.map((row) => ({ ...row, label: elevationLabel(row.bucket) }))));
      elevation.append(element("p", this.t("Trips from 5 km; difference between start and end, not the climb on the way.",
        "Fahrten ab 5 km; Differenz zwischen Start und Ziel, nicht die Steigung unterwegs."), "detail"));
    } else {
      elevation.append(element("p", this.t("No trips with start and end elevation yet.", "Noch keine Fahrten mit Start- und Zielhöhe."), "detail"));
    }

    const heating = element("div", null, "card stats-card");
    const maxTemp = insights.preconditioning_max_temp_c ?? 10;
    heating.append(element("h2", this.t(`Preconditioning below ${maxTemp} °C`, `Vorheizen unter ${maxTemp} °C`)));
    const heatingNames = {
      grid: this.t("On the grid", "Am Netz"),
      battery: this.t("From the battery", "Aus dem Akku"),
      none: this.t("Not preconditioned", "Nicht vorgeheizt"),
    };
    if (insights.preconditioning?.length) {
      heating.append(this.categoryChart(insights.preconditioning.map((row) => ({ ...row, label: heatingNames[row.bucket] ?? row.bucket }))));
      const facts = element("ul", null, "facts-list");
      for (const row of insights.preconditioning) {
        facts.append(element("li", [heatingNames[row.bucket] ?? row.bucket,
          row.average_minutes != null ? this.t(`Ø ${row.average_minutes} min preconditioning`, `Ø ${row.average_minutes} min vorgeheizt`) : null,
          row.average_temp_c != null ? `Ø ${this.number(row.average_temp_c, 1)} °C` : null].filter(Boolean).join(" · ")));
      }
      heating.append(facts);
    } else {
      heating.append(element("p", this.t("Recorded since version 2.9; cold trips will appear here over the winter.",
        "Wird seit Version 2.9 erfasst; kalte Fahrten erscheinen hier über den Winter."), "detail"));
    }
    second.append(elevation, heating);

    const times = element("div", null, "card stats-card");
    times.append(element("h2", this.t("When you drive", "Wann gefahren wird")));
    times.append(this.heatmap(insights.by_weekday_hour ?? []));
    return [heading, pair, second, times];
  }

  // Bars of consumption per class; the label sits under the bar.
  categoryChart(rows) {
    const ns = "http://www.w3.org/2000/svg";
    const width = 520;
    const height = 220;
    const top = 22;
    const bottom = 34;
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    svg.setAttribute("role", "img");
    const values = rows.map((row) => row.consumption_kwh_100km ?? 0);
    const max = Math.max(1, ...values);
    const plot = height - top - bottom;
    const slot = width / Math.max(rows.length, 1);
    const add = (tag, attributes, text, parent = svg) => {
      const node = document.createElementNS(ns, tag);
      for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
      if (text != null) node.textContent = text;
      parent.append(node);
      return node;
    };
    add("line", { x1: 0, x2: width, y1: top + plot, y2: top + plot, class: "axis" });
    rows.forEach((row, index) => {
      const value = row.consumption_kwh_100km ?? 0;
      const barHeight = Math.max(value, 0) / max * plot;
      const x = index * slot + slot * 0.18;
      const group = add("g", { class: "bar-group", tabindex: 0 });
      add("rect", { x, y: top + plot - barHeight, width: slot * 0.64, height: Math.max(barHeight, 1), rx: 2, class: "bar" }, null, group);
      add("title", {}, [row.label, this.measure(row.consumption_kwh_100km, "kWh/100 km"),
        this.measure(row.distance_km, "km", 0), `${this.number(row.trip_count, 0)} ${this.t("trips", "Fahrten")}`].filter(Boolean).join(" · "), group);
      add("text", { x: index * slot + slot / 2, y: top + plot - barHeight - 6, "text-anchor": "middle", class: "value" },
        row.consumption_kwh_100km == null ? "–" : this.number(row.consumption_kwh_100km, 1));
      add("text", { x: index * slot + slot / 2, y: height - 16, "text-anchor": "middle" }, row.label);
      add("text", { x: index * slot + slot / 2, y: height - 2, "text-anchor": "middle", class: "count" },
        `${this.number(row.trip_count, 0)}×`);
    });
    const wrap = element("div", null, "bars");
    wrap.append(svg);
    wrap.append(element("p", "kWh/100 km", "detail"));
    return wrap;
  }

  // Trip starts per weekday (rows) and hour (columns).
  heatmap(cells) {
    const ns = "http://www.w3.org/2000/svg";
    const left = 34;
    const cell = 26;
    const top = 4;
    const width = left + 24 * cell;
    const height = top + 7 * cell + 20;
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", this.t("Trip starts by weekday and hour", "Fahrtbeginne nach Wochentag und Stunde"));
    const max = Math.max(1, ...cells.map((item) => item.trip_count));
    const byKey = new Map(cells.map((item) => [`${item.weekday}-${item.hour}`, item]));
    const add = (tag, attributes, text, parent = svg) => {
      const node = document.createElementNS(ns, tag);
      for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
      if (text != null) node.textContent = text;
      parent.append(node);
      return node;
    };
    const dayNames = Array.from({ length: 7 }, (_, index) =>
      new Intl.DateTimeFormat(this.lang, { weekday: "short" }).format(new Date(2026, 0, 5 + index)));
    for (let day = 0; day < 7; day += 1) {
      add("text", { x: left - 6, y: top + day * cell + cell * 0.65, "text-anchor": "end" }, dayNames[day]);
      for (let hour = 0; hour < 24; hour += 1) {
        const item = byKey.get(`${day}-${hour}`);
        const rect = add("rect", {
          x: left + hour * cell + 1, y: top + day * cell + 1, width: cell - 2, height: cell - 2, rx: 3,
          class: item ? "heat" : "heat empty",
          style: item ? `opacity: ${0.18 + 0.82 * item.trip_count / max}` : "",
        });
        if (item) {
          add("title", {}, `${dayNames[day]} ${hour}:00–${hour + 1}:00 · ${this.number(item.trip_count, 0)} ${this.t("trips", "Fahrten")} · ${this.measure(item.distance_km, "km", 0)}`, rect);
        }
      }
    }
    for (let hour = 0; hour < 24; hour += 3) {
      add("text", { x: left + hour * cell + cell / 2, y: height - 4, "text-anchor": "middle" }, String(hour));
    }
    const wrap = element("div", null, "bars heatmap");
    wrap.append(svg);
    return wrap;
  }

  // Breakdown rows with gaps filled: every day of a month, every month of a year.
  chartRows(data) {
    const byKey = new Map(data.breakdown.map((row) => [row.key, row]));
    const pad = (value) => String(value).padStart(2, "0");
    let keys = data.breakdown.map((row) => row.key);
    if (data.period === "month" && data.key) {
      const [year, month] = data.key.split("-").map(Number);
      const days = new Date(year, month, 0).getDate();
      keys = Array.from({ length: days }, (_, index) => `${data.key}-${pad(index + 1)}`);
    } else if (data.period === "year" && data.key) {
      keys = Array.from({ length: 12 }, (_, index) => `${data.key}-${pad(index + 1)}`);
    }
    return keys.map((key) => byKey.get(key) ?? { key, distance_km: 0, trip_count: 0 });
  }

  barLabel(key, period) {
    if (key.length === 10) return String(Number(key.slice(8, 10)));
    if (key.length === 7) {
      return new Intl.DateTimeFormat(this.lang, { month: "short" }).format(new Date(Number(key.slice(0, 4)), Number(key.slice(5, 7)) - 1, 1));
    }
    return key;
  }

  // Bars per period; several series are stacked (e.g. home / work / road).
  // options: { series: [{ key, className, label }], unit, describe(row) }
  barChart(rows, period, options = null) {
    const series = options?.series ?? [{ key: "distance_km", className: "bar" }];
    const unit = options?.unit ?? "km";
    const describe = options?.describe ?? ((row) => [
      this.measure(row.distance_km, "km"),
      `${this.number(row.trip_count, 0)} ${this.t("trips", "Fahrten")}`,
      this.measure(row.consumption_kwh_100km, "kWh/100 km"),
    ]);
    const ns = "http://www.w3.org/2000/svg";
    const width = 760;
    const height = 240;
    const bottom = 22;
    const top = 8;
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", options?.label ?? this.t("Distance per period", "Distanz pro Zeitraum"));
    const total = (row) => series.reduce((sum, item) => sum + (row[item.key] || 0), 0);
    const max = Math.max(1, ...rows.map(total));
    // Room for the largest axis label, e.g. "3.207" or "12,345".
    const left = 12 + this.number(max, 0).length * 8;
    const plot = height - top - bottom;
    const slot = (width - left) / Math.max(rows.length, 1);
    const add = (tag, attributes, text, parent = svg) => {
      const node = document.createElementNS(ns, tag);
      for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
      if (text != null) node.textContent = text;
      parent.append(node);
      return node;
    };
    add("line", { x1: left, x2: width, y1: top + plot, y2: top + plot, class: "axis" });
    add("text", { x: left - 4, y: top + 10, "text-anchor": "end" }, this.number(max, 0));
    add("text", { x: left - 4, y: top + plot, "text-anchor": "end" }, "0");
    const every = rows.length > 16 ? 5 : 1;
    rows.forEach((row, index) => {
      const value = total(row);
      const x = left + index * slot + slot * 0.15;
      if (value > 0) {
        const group = add("g", { class: "bar-group", tabindex: 0 });
        let base = top + plot;
        for (const item of series) {
          const part = row[item.key] || 0;
          if (!part) continue;
          const barHeight = part / max * plot;
          base -= barHeight;
          add("rect", { x, y: base, width: slot * 0.7, height: Math.max(barHeight, 1), rx: 2, class: item.className }, null, group);
        }
        add("title", {}, [this.barLabel(row.key, period), ...describe(row)].filter(Boolean).join(" · "), group);
        const open = () => {
          if (row.key.length === 10) this.openDay(row.key);
          else {
            this.statsPeriod = row.key.length === 7 ? "month" : "year";
            this.statsKey = row.key;
            this.loadStatistics();
          }
        };
        group.addEventListener("click", open);
        group.addEventListener("keydown", (event) => { if (event.key === "Enter") open(); });
      }
      if (index % every === 0 || row.key.length !== 10) {
        add("text", { x: left + index * slot + slot / 2, y: height - 6, "text-anchor": "middle" }, this.barLabel(row.key, period));
      }
    });
    if (series.length > 1) {
      const legend = element("div", null, "legend");
      for (const item of series) {
        const entry = element("span", item.label);
        entry.prepend(element("i", null, `swatch ${item.className}`));
        legend.append(entry);
      }
      const wrap = element("div");
      wrap.append(svg, legend);
      return wrap;
    }
    void unit;
    return svg;
  }

  periodTable(rows, period) {
    const card = element("div", null, "card stats-card");
    const monthly = rows[0]?.key.length === 7;
    card.append(element("h2", monthly ? this.t("Months", "Monate") : this.t("Years", "Jahre")));
    const table = element("table", null, "periods");
    const head = element("tr");
    for (const label of [
      monthly ? this.t("Month", "Monat") : this.t("Year", "Jahr"),
      this.t("Trips", "Fahrten"), "km", "kWh", "kWh/100 km", "°C",
    ]) head.append(element("th", label));
    const thead = element("thead");
    thead.append(head);
    const tbody = element("tbody");
    for (const row of rows) {
      const line = element("tr");
      const name = monthly
        ? new Intl.DateTimeFormat(this.lang, { month: "long", year: period === "all" ? "numeric" : undefined }).format(new Date(Number(row.key.slice(0, 4)), Number(row.key.slice(5, 7)) - 1, 1))
        : row.key;
      for (const value of [
        name, this.number(row.trip_count, 0), this.number(row.distance_km, 0), this.number(row.energy_kwh, 0),
        row.consumption_kwh_100km == null ? "–" : this.number(row.consumption_kwh_100km, 1),
        row.avg_outside_temp_c == null ? "–" : this.number(row.avg_outside_temp_c, 1),
      ]) line.append(element("td", value));
      tbody.append(line);
    }
    table.append(thead, tbody);
    card.append(table);
    return card;
  }

  rankingCard(title, items, describe) {
    const card = element("div", null, "card stats-card");
    card.append(element("h2", title));
    if (!items?.length) {
      card.append(element("p", "–"));
      return card;
    }
    const list = element("ol", null, "ranking");
    for (const item of items) {
      const entry = describe(item);
      const line = element("li");
      const what = entry.day
        ? this.button(entry.what, () => this.openDay(entry.day), "ghost what")
        : element("span", entry.what, "what");
      line.append(what, element("span", entry.value, "value"));
      if (entry.meta) line.append(element("span", entry.meta, "meta"));
      list.append(line);
    }
    card.append(list);
    return card;
  }

  // The image URL carries an access token that Home Assistant rotates,
  // so read it from the live state whenever hass updates.
  updatePicture() {
    if (!this.picture) return;
    const url = this.pictureEntity
      ? this._hass?.states?.[this.pictureEntity]?.attributes?.entity_picture : null;
    if (!url) {
      this.picture.hidden = true;
      this.picture.removeAttribute("src");
      return;
    }
    if (this.picture.getAttribute("src") !== url) {
      this.picture.hidden = false;
      this.picture.src = url;
    }
    this.picture.alt = this.vehicle?.selectedOptions?.[0]?.textContent ?? "";
  }

  t(english, german) {
    return this.lang === "de" ? german : english;
  }

  button(label, action, className) {
    const button = element("button", label, className);
    button.type = "button";
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      action(event);
    });
    return button;
  }

  iconButton(iconName, label, action) {
    const button = this.button(null, action, "icon");
    button.setAttribute("aria-label", label);
    button.title = label;
    button.append(icon(iconName));
    return button;
  }

  shiftDay(days) {
    const current = this.day.value ? new Date(`${this.day.value}T12:00:00`) : new Date();
    current.setDate(current.getDate() + days);
    const pad = (value) => String(value).padStart(2, "0");
    this.day.value = `${current.getFullYear()}-${pad(current.getMonth() + 1)}-${pad(current.getDate())}`;
    this.load();
  }

  number(value, digits = 1) {
    return new Intl.NumberFormat(this.lang, { maximumFractionDigits: digits }).format(value);
  }

  // "start → end unit (±difference)"; a single value when one side is missing.
  rangeWithChange(start, end, unit, digits) {
    if (start != null && end != null) {
      const change = Number(end) - Number(start);
      const sign = change > 0 ? "+" : change < 0 ? "−" : "±";
      return `${this.number(Number(start), digits)} → ${this.number(Number(end), digits)} ${unit}`
        + ` (${sign}${this.number(Math.abs(change), digits)} ${unit})`;
    }
    return this.measure(start ?? end, unit, digits);
  }

  temperatureRange(row) {
    return this.rangeWithChange(row.start_outside_temp_c, row.end_outside_temp_c, "°C", 1);
  }

  elevationRange(row) {
    return this.rangeWithChange(row.start_elevation_m, row.end_elevation_m, "m", 0);
  }

  preconditioningText(row) {
    if (row.preconditioned == null) return null;
    if (!row.preconditioned) return this.t("No", "Nein");
    const parts = [this.t("Yes", "Ja")];
    if (row.preconditioning_minutes != null) parts.push(this.measure(row.preconditioning_minutes, "min", 0));
    if (row.preconditioning_on_grid === true) parts.push(this.t("on grid", "am Netz"));
    else if (row.preconditioning_on_grid === false) parts.push(this.t("from battery", "aus Akku"));
    return parts.join(" · ");
  }

  measure(value, unit, digits = 1) {
    return value == null || value === "" ? null : `${this.number(Number(value), digits)} ${unit}`;
  }

  money(value, currency, digits = null) {
    if (value == null) return null;
    const options = { style: "currency", currency: currency || "CHF" };
    if (digits != null) options.minimumFractionDigits = options.maximumFractionDigits = digits;
    try {
      return new Intl.NumberFormat(this.lang, options).format(value);
    } catch {
      return `${this.number(value, digits ?? 2)} ${currency ?? ""}`.trim();
    }
  }

  async load() {
    const request = Symbol();
    this.request = request;
    this.status.textContent = this.t("Loading…", "Wird geladen…");
    this.error.textContent = "";
    this.routeRequest = null;
    this.routeTarget = null;
    this.clearMap();
    this.stopLiveRefresh();
    const query = { type: "ford_triplog/logbook" };
    if (this.vehicle.value) query.entry_id = this.vehicle.value;
    if (this.day.value) query.date = this.day.value;

    try {
      const data = await this._hass.callWS(query);
      if (request !== this.request) return;
      this.vehicle.replaceChildren();
      for (const [id, name] of Object.entries(data.vehicles)) {
        const option = element("option", String(name).replace(/^Ford Triplog\s*[–-]\s*/, ""));
        option.value = id;
        this.vehicle.append(option);
      }
      this.vehicle.value = data.entry_id ?? "";
      this.day.value = data.date;
      this.pictureEntity = data.vehicle_picture_entity ?? null;
      this.updatePicture();
      this.status.textContent = "";
      this.assignTripColors(data.rows);
      this.renderSummary(data.rows);
      this.dayRows = data.rows;
      this.ocrEnabled = Boolean(data.ocr_enabled);
      this.renderTimeline(data.rows);
      this.renderMapCard(data);
      this.hasLive = data.rows.some((row) => row.live);
      if (this.hasLive) this.startLiveRefresh();
    } catch (error) {
      if (request !== this.request) return;
      this.status.textContent = "";
      this.error.textContent = error.message ?? String(error);
      if (error.code === "not_found") this.vehicle.replaceChildren();
    }
  }

  renderSummary(rows) {
    const trips = rows.filter((row) => row.type === "trip");
    const charges = rows.filter((row) => row.type === "charge");
    const sum = (items, key) => items.reduce((total, item) => total + (Number(item[key]) || 0), 0);
    const distance = sum(trips, "distance_km");
    const energy = sum(trips, "energy_used_kwh");
    const driving = sum(trips, "duration_seconds");
    const priced = charges.filter((row) => row.cost_total != null);
    const currencies = new Set(priced.map((row) => row.currency || ""));
    const tiles = [
      [this.t("Distance", "Distanz"), trips.length ? this.measure(distance, "km") : null],
      [this.t("Driving time", "Fahrzeit"), driving ? this.duration(driving) : null],
      [this.t("Energy used", "Fahrenergie"), energy ? this.measure(energy, "kWh") : null],
      [this.t("Consumption", "Verbrauch"), energy && distance ? this.measure(energy / distance * 100, "kWh/100 km") : null],
      [this.t("Charged", "Geladen"), charges.length ? this.measure(sum(charges, "energy_kwh"), "kWh") : null],
      [this.t("Charging cost", "Ladekosten"), priced.length && currencies.size === 1
        ? this.money(sum(priced, "cost_total"), [...currencies][0]) : null],
    ].filter(([, value]) => value);
    this.kpis.replaceChildren(...tiles.map(([label, value]) => {
      const tile = element("div", null, "kpi");
      tile.append(element("span", label), element("b", value));
      return tile;
    }));
    this.kpis.hidden = !tiles.length;
  }

  assignTripColors(rows) {
    this.tripColors = new Map();
    rows.filter((row) => row.trip_id).forEach((row, index) => {
      this.tripColors.set(row.trip_id, TRIP_COLORS[index % TRIP_COLORS.length]);
    });
  }

  startLiveRefresh() {
    this.stopLiveRefresh();
    this.liveTimer = setInterval(() => void this.refreshLive(), LIVE_REFRESH_MS);
  }

  stopLiveRefresh() {
    if (this.liveTimer) clearInterval(this.liveTimer);
    this.liveTimer = null;
  }

  // Update the summary and timeline while a charge is running, without
  // reloading the map or closing open forms.
  async refreshLive() {
    if (!this.isConnected || this.timeline.querySelector("form")) return;
    const request = this.request;
    try {
      const data = await this._hass.callWS({
        type: "ford_triplog/logbook", entry_id: this.vehicle.value, date: this.day.value,
      });
      if (request !== this.request) return;
      this.assignTripColors(data.rows);
      this.renderSummary(data.rows);
      this.renderTimeline(data.rows);
      this.highlightTrip(this.routeTarget?.trip_id);
      this.hasLive = data.rows.some((row) => row.live);
      if (!this.hasLive) this.stopLiveRefresh();
    } catch {
      // Keep the last view; the next interval tries again.
    }
  }

  renderTimeline(rows) {
    this.timeline.replaceChildren();
    if (!rows.length) {
      this.timeline.append(element(
        "li",
        this.t("No drives or charges on this day.", "An diesem Tag gibt es keine Fahrten oder Ladungen."),
        "empty",
      ));
      return;
    }
    for (const row of rows) this.timeline.append(this.renderItem(row));
  }

  renderItem(row) {
    const item = element("li", null, `item ${row.type}${row.live ? " live" : ""}`);
    if (row.trip_id) {
      item.dataset.tripId = row.trip_id;
      const color = this.tripColors?.get(row.trip_id);
      if (color) item.style.setProperty("--trip-color", color);
    }
    const time = element("div", this.clock(row.start_time), "time");
    const dot = element("div", null, "dot");
    dot.append(icon(ICONS[row.type] ?? "mdi:circle-small"));
    const body = row.type === "trip" ? this.renderTrip(row)
      : row.type === "charge" ? this.renderCharge(row)
        : this.renderStop(row);
    item.append(time, dot, body);
    return item;
  }

  renderTrip(row) {
    const card = element("div", null, "card");
    card.tabIndex = 0;
    card.setAttribute("role", "button");
    const title = tripTitle(row);
    card.setAttribute("aria-label", `${this.t("Show route", "Route anzeigen")}: ${title}`);
    card.append(element("div", title, "title"));
    const chips = element("div", null, "chips");
    const soc = [row.start_soc, row.end_soc].every((value) => value != null)
      ? `${this.number(row.start_soc, 0)} → ${this.number(row.end_soc, 0)} %` : null;
    for (const value of [
      this.measure(row.distance_km, "km"),
      row.duration_seconds == null ? null : this.duration(row.duration_seconds),
      this.measure(row.consumption_kwh_100km, "kWh/100 km"),
      soc,
    ]) {
      if (value) chips.append(element("span", value, "chip"));
    }
    card.append(chips, this.tripDetails(row));
    const select = () => this.showRoute({ trip_id: row.trip_id, start_time: row.start_time, label: title });
    card.addEventListener("click", (event) => {
      if (!row.trip_id || event.target.closest("details, form, button")) return;
      void select();
    });
    card.addEventListener("keydown", (event) => {
      if (row.trip_id && (event.key === "Enter" || event.key === " ") && event.target === card) {
        event.preventDefault();
        void select();
      }
    });
    return card;
  }

  renderCharge(row) {
    if (row.live) return this.renderLiveCharge(row);
    const body = element("div", null, "line");
    body.append(element("span", this.t("Charging", "Laden"), "label"));
    const meta = [
      row.location || row.detected_location,
      this.socRange(row.start_soc, row.end_soc),
      this.measure(row.energy_kwh, "kWh"),
      this.money(row.cost_total, row.currency),
      row.power_peak_kw ? `${this.t("max.", "max.")} ${this.measure(row.power_peak_kw, "kW")}` : null,
    ].filter(Boolean).join(" · ");
    if (meta) body.append(element("span", meta, "meta"));
    if (row.note) body.append(element("span", row.note, "note"));
    body.append(this.chargeDetails(row));
    if (row.has_power_curve && row.charge_id) body.append(this.chargeCurve(row));
    const actions = element("div", null, "actions");
    for (const receipt of row.receipts ?? []) {
      const button = this.button(receipt.name, () => this.downloadReceipt(receipt));
      button.prepend(icon("mdi:paperclip"));
      actions.append(button);
    }
    const edit = this.button(this.t("Costs and receipts", "Kosten und Belege"), () => this.editRow(row, body), "ghost");
    edit.prepend(icon("mdi:pencil-outline"));
    actions.append(edit);
    if (row.charge_id && this.isAdmin()) {
      const repair = this.button(this.t("Repair charge", "Ladung reparieren"), () => this.repairCharge(row, body), "ghost");
      repair.prepend(icon("mdi:wrench-outline"));
      actions.append(repair);
    }
    body.append(actions);
    return body;
  }

  socRange(start, end) {
    if (start == null || end == null) return null;
    return `${this.number(Number(start), 0)} → ${this.number(Number(end), 0)} %`;
  }

  // Clock time; with the date when it is not the day of the reference time.
  clockOn(value, reference) {
    const day = (v) => new Intl.DateTimeFormat("en-CA", { timeZone: this._hass.config.time_zone }).format(new Date(v));
    if (!reference || day(value) === day(reference)) return this.clock(value);
    const date = new Intl.DateTimeFormat(this.lang, {
      day: "2-digit", month: "2-digit", timeZone: this._hass.config.time_zone,
    }).format(new Date(value));
    return `${date} ${this.clock(value)}`;
  }

  chargeDetails(row) {
    const details = element("details");
    details.append(element("summary", this.t("Details", "Details")));
    const fields = element("dl");
    const types = { AC_BASIC: "AC", AC: "AC", DC_FAST: "DC", DC: "DC" };
    const type = row.charging_type ? (types[row.charging_type] ?? row.charging_type) : null;
    const sources = {
      fordpass: "FordPass", ford_last_charge: "FordPass", charging_status: this.t("vehicle", "Fahrzeug"),
      charger: this.t("charger", "Ladegerät"), soc_calculated: this.t("calculated from SOC", "aus SOC berechnet"),
      external_meter: this.t("energy meter", "Zähler"), receipt: this.t("receipt", "Beleg"),
      power_curve: this.t("charging curve", "Ladekurve"),
    };
    const energy = row.energy_added_kwh == null ? null : [
      this.measure(row.energy_added_kwh, "kWh"),
      row.energy_source ? `(${sources[row.energy_source] ?? row.energy_source})` : null,
    ].filter(Boolean).join(" ");
    const soc = row.start_soc != null && row.end_soc != null
      ? `${this.socRange(row.start_soc, row.end_soc)} (+${this.number(Number(row.soc_added), 0)} %)`
      : this.measure(row.start_soc ?? row.end_soc, "%", 0);
    const power = [
      row.power_peak_kw != null ? `${this.t("max.", "max.")} ${this.measure(row.power_peak_kw, "kW")}` : null,
      row.power_average_kw != null ? `Ø ${this.measure(row.power_average_kw, "kW")}` : null,
    ].filter(Boolean).join(" · ") || null;
    for (const [label, value] of [
      [this.t("Location", "Ort"), row.location || row.site_name || row.detected_location],
      [this.t("Provider", "Anbieter"), row.provider],
      [this.t("Address", "Adresse"), row.address],
      [this.t("Start", "Start"), row.start_time ? this.clockOn(row.start_time) : null],
      [this.t("Stop", "Ende"), row.end_time ? this.clockOn(row.end_time, row.start_time) : null],
      [this.t("Unplugged", "Ausgesteckt"), row.plug_out_time ? this.clockOn(row.plug_out_time, row.start_time) : null],
      [this.t("Charging time", "Ladedauer"), row.duration_seconds == null ? null : [
        this.duration(row.duration_seconds),
        row.resume_count > 0
          ? `(${row.resume_count} ${row.resume_count === 1 ? this.t("interruption", "Unterbruch") : this.t("interruptions", "Unterbrüche")})`
          : null,
      ].filter(Boolean).join(" ")],
      [this.t("Type", "Typ"), type],
      [this.t("Battery", "Batterie"), soc],
      [this.t("Energy", "Energie"), energy],
      [this.t("Billed", "Verrechnet"), row.energy_billed_kwh != null && row.energy_billed_kwh !== row.energy_added_kwh
        ? this.measure(row.energy_billed_kwh, "kWh") : null],
      [this.t("Charging losses", "Ladeverluste"), row.charging_loss_percent != null ? this.measure(row.charging_loss_percent, "%") : null],
      [this.t("Power", "Leistung"), power],
      [this.t("Price", "Preis"), row.price_per_kwh != null ? `${this.money(row.price_per_kwh, row.currency)}/kWh` : null],
      [this.t("Cost", "Kosten"), this.money(row.cost_total, row.currency)],
    ]) {
      if (value != null && value !== "") fields.append(element("dt", label), element("dd", value));
    }
    details.append(fields);
    return details;
  }

  renderLiveCharge(row) {
    const body = element("div", null, "line");
    body.append(element("span", this.t("Charging now", "Lädt gerade"), "label"));
    const soc = row.start_soc != null && row.current_soc != null
      ? `${this.number(row.start_soc, 0)} → ${this.number(row.current_soc, 0)} %`
      : this.measure(row.current_soc ?? row.start_soc, "%", 0);
    const meta = [
      row.location || row.detected_location,
      soc,
      row.energy_kwh ? this.measure(row.energy_kwh, "kWh") : null,
      row.power_kw != null ? this.measure(row.power_kw, "kW") : null,
    ].filter(Boolean).join(" · ");
    if (meta) body.append(element("span", meta, "meta"));
    if (row.has_power_curve && row.charge_id) body.append(this.chargeCurve(row));
    return body;
  }

  // Collapsible charging curve; loaded when opened. Open curves stay open
  // across the live refresh, which rebuilds the timeline.
  chargeCurve(row) {
    const details = element("details");
    details.append(element("summary", this.t("Charging curve", "Ladekurve")));
    const holder = element("div", null, "curve");
    details.append(holder);
    this.openCurves ??= new Set();
    const load = async () => {
      try {
        const data = await this._hass.callWS({
          type: "ford_triplog/logbook/charge_power",
          entry_id: this.vehicle.value,
          charge_id: row.charge_id,
        });
        this.drawCurve(holder, data);
      } catch {
        holder.replaceChildren(element("span", this.t("No charging curve available.", "Keine Ladekurve vorhanden."), "meta"));
      }
    };
    details.addEventListener("toggle", () => {
      if (details.open) {
        this.openCurves.add(row.charge_id);
        void load();
      } else {
        this.openCurves.delete(row.charge_id);
      }
    });
    if (this.openCurves.has(row.charge_id)) details.open = true;
    return details;
  }

  drawCurve(holder, data) {
    const samples = (data.samples ?? []).filter((s) => Array.isArray(s) && s[0] != null && s[1] != null);
    if (samples.length < 2) {
      holder.replaceChildren(element("span", this.t("Not enough data yet.", "Noch zu wenig Daten."), "meta"));
      return;
    }
    const ns = "http://www.w3.org/2000/svg";
    const make = (tag, attrs) => {
      const node = document.createElementNS(ns, tag);
      for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
      return node;
    };
    const W = 360, H = 150, L = 34, R = 30, T = 8, B = 20;
    const t0 = samples[0][0], t1 = samples[samples.length - 1][0];
    const span = Math.max(1, t1 - t0);
    const peak = Math.max(...samples.map((s) => s[1]));
    const step = peak > 50 ? 50 : peak > 20 ? 10 : peak > 8 ? 5 : 2;
    const top = Math.max(step, Math.ceil(peak / step) * step);
    const x = (t) => L + (t - t0) / span * (W - L - R);
    const y = (kw) => T + (1 - kw / top) * (H - T - B);
    const ySoc = (soc) => T + (1 - soc / 100) * (H - T - B);

    const svg = make("svg", { viewBox: `0 0 ${W} ${H}`, role: "img",
      "aria-label": this.t("Charging power over time", "Ladeleistung über die Zeit") });
    for (let kw = 0; kw <= top; kw += step) {
      svg.append(make("line", { x1: L, x2: W - R, y1: y(kw), y2: y(kw), class: "axis" }));
      const label = make("text", { x: L - 4, y: y(kw) + 4, "text-anchor": "end" });
      label.textContent = this.number(kw, 0);
      svg.append(label);
    }
    for (const soc of [0, 50, 100]) {
      const label = make("text", { x: W - R + 4, y: ySoc(soc) + 4 });
      label.textContent = `${soc}%`;
      svg.append(label);
    }
    // Step line: each value holds until the next sample.
    let path = `M${x(samples[0][0]).toFixed(1)},${y(samples[0][1]).toFixed(1)}`;
    for (let i = 1; i < samples.length; i += 1) {
      path += `H${x(samples[i][0]).toFixed(1)}V${y(samples[i][1]).toFixed(1)}`;
    }
    svg.append(make("path", { d: `${path}V${y(0)}H${x(t0)}Z`, class: "area" }));
    svg.append(make("path", { d: path, class: "power" }));
    const socPoints = samples.filter((s) => s[2] != null);
    if (socPoints.length > 1) {
      svg.append(make("polyline", {
        points: socPoints.map((s) => `${x(s[0]).toFixed(1)},${ySoc(s[2]).toFixed(1)}`).join(" "),
        class: "soc",
      }));
    }
    const fmt = (t) => new Intl.DateTimeFormat(this.lang, {
      timeStyle: "short", timeZone: this._hass.config.time_zone,
    }).format(new Date(t * 1000));
    for (const [t, anchor] of [[t0, "start"], [t1, "end"]]) {
      const label = make("text", { x: x(t), y: H - 4, "text-anchor": anchor });
      label.textContent = fmt(t);
      svg.append(label);
    }
    const legend = element("div", null, "legend");
    legend.append(element("span", `${this.t("Power", "Leistung")} (kW)`));
    if (socPoints.length > 1) legend.append(element("span", this.t("Battery (%)", "Akku (%)"), "soc-key"));
    const facts = [
      data.power_peak_kw != null ? `${this.t("Peak", "Spitze")} ${this.measure(data.power_peak_kw, "kW")}` : null,
      data.power_average_kw != null ? `${this.t("Average", "Schnitt")} ${this.measure(data.power_average_kw, "kW")}` : null,
      data.power_energy_kwh != null ? `≈ ${this.measure(data.power_energy_kwh, "kWh")}` : null,
    ].filter(Boolean).join(" · ");
    if (facts) legend.append(element("b", facts));
    holder.replaceChildren(svg, legend);
  }

  renderStop(row) {
    const body = element("div", null, "line");
    const details = row.details ?? {};
    body.append(element("span", details.title || this.t("Stop", "Halt"), "label"));
    const meta = [
      row.duration_seconds == null ? null : this.duration(row.duration_seconds),
      details.location || row.detected_location,
      details.category,
      this.money(details.cost_total, details.currency),
    ].filter(Boolean).join(" · ");
    if (meta) body.append(element("span", meta, "meta"));
    const edit = this.iconButton("mdi:pencil-outline", this.t("Edit stop", "Halt bearbeiten"), () => this.editRow(row, body));
    edit.classList.add("ghost");
    body.append(edit);
    if (details.note) body.append(element("span", details.note, "note"));
    return body;
  }

  clock(value) {
    return new Intl.DateTimeFormat(this.lang, {
      timeStyle: "short", timeZone: this._hass.config.time_zone,
    }).format(new Date(value));
  }

  tripDetails(row) {
    const details = element("details");
    details.append(element("summary", this.t("Details", "Details")));
    const fields = element("dl");
    const soc = [row.start_soc, row.end_soc].every((value) => value != null)
      ? `${row.start_soc} → ${row.end_soc} %`
      : this.measure(row.start_soc ?? row.end_soc, "%");
    for (const [label, value] of [
      [this.t("From", "Start"), [row.start_zone, row.start_location].filter(Boolean).join(" · ") || null],
      [this.t("To", "Ziel"), [row.end_zone, row.end_location].filter(Boolean).join(" · ") || null],
      [this.t("Time", "Zeit"), row.end_time ? `${this.clock(row.start_time)}–${this.clock(row.end_time)}` : null],
      [this.t("Driving time", "Fahrzeit"), row.duration_seconds == null ? null : this.duration(row.duration_seconds)],
      [this.t("Energy", "Energie"), this.measure(row.energy_used_kwh, "kWh", 2)],
      [this.t("Consumption", "Verbrauch"), this.measure(row.consumption_kwh_100km, "kWh/100 km")],
      [this.t("Average speed", "Ø Tempo"), this.measure(row.average_speed_kmh, "km/h")],
      [this.t("Battery", "Batterie"), soc],
      [this.t("SOC used", "SOC-Verbrauch"), this.measure(row.soc_used, "%")],
      [this.t("SOC recovered", "SOC-Rekuperation"), row.soc_recovered > 0 ? this.measure(row.soc_recovered, "%") : null],
      [this.t("Outside temp.", "Aussentemp."), this.temperatureRange(row)],
      [this.t("Elevation", "Höhe"), this.elevationRange(row)],
      [this.t("Preconditioning", "Vorklimatisierung"), this.preconditioningText(row)],
    ]) {
      if (value != null && value !== "") fields.append(element("dt", label), element("dd", value));
    }
    details.append(fields);
    if (row.trip_id && this.isAdmin()) {
      const body = element("div");
      const repair = this.button(this.t("Repair trip", "Fahrt reparieren"), () => this.repairTrip(row, body), "ghost");
      repair.prepend(icon("mdi:wrench-outline"));
      details.append(repair, body);
    }
    return details;
  }

  renderMapCard(data) {
    this.mapCard.replaceChildren();
    const journeys = (data.journeys ?? []).filter((journey) => journey.has_trips);
    const trips = data.rows.filter((row) => row.trip_id);
    this.mapJourneys = journeys;
    if (!journeys.length && !trips.length) {
      this.mapCard.append(element("div", this.t("No route on this day.", "An diesem Tag gibt es keine Route."), "map-empty"));
      return;
    }
    const latest = trips.at(-1);
    void this.showRoute(journeys.length
      ? this.journeyTarget(journeys[0], 0, journeys.length)
      : { trip_id: latest.trip_id, start_time: latest.start_time, label: tripTitle(latest) });
  }

  journeyTarget(journey, index, count) {
    return {
      journey_id: journey.journey_id,
      start_time: journey.start_time,
      label: count > 1 ? `${this.t("Journey", "Journey")} ${index + 1}` : this.t("Whole journey", "Ganze Journey"),
    };
  }

  clearMap() {
    this.mapResize?.disconnect();
    this.routeMap?.remove();
    this.mapResize = null;
    this.routeMap = null;
  }

  basemapStyle() {
    if (this.mapMode === "dark" || this.mapMode === "light") return BASEMAP_STYLES[this.mapMode];
    return BASEMAP_STYLES[this._hass?.themes?.darkMode ? "dark" : "light"];
  }

  updateBasemap() {
    this.routeMap?.setStyle(this.basemapStyle(), { diff: false });
  }

  mapHeader(title) {
    const header = element("div", null, "map-header");
    const label = element("label", this.t("Map", "Karte"));
    const select = element("select");
    for (const [value, name] of [
      ["auto", this.t("Automatic", "Automatisch")],
      ["light", this.t("Light", "Hell")],
      ["dark", this.t("Dark", "Dunkel")],
      ["swiss-imagery", this.t("Aerial imagery (Switzerland)", "Luftbild Schweiz")],
    ]) {
      const option = element("option", name);
      option.value = value;
      select.append(option);
    }
    select.value = this.mapMode;
    select.addEventListener("change", () => {
      this.mapMode = select.value;
      try {
        localStorage.setItem(MAP_MODE_KEY, this.mapMode);
      } catch {
        // The selection remains active for this panel session.
      }
      this.updateBasemap();
    });
    label.append(select);
    header.append(element("h2", title), label);
    return header;
  }

  mapButtons(target) {
    const journeys = this.mapJourneys ?? [];
    const buttons = element("div", null, "map-buttons");
    journeys.forEach((journey, index) => {
      if (target.journey_id === journey.journey_id) return;
      const journeyTarget = this.journeyTarget(journey, index, journeys.length);
      const button = this.button(journeyTarget.label, () => this.showRoute(journeyTarget));
      button.prepend(icon("mdi:map-outline"));
      buttons.append(button);
    });
    return buttons.childElementCount ? buttons : null;
  }

  // MapLibre expression: color each drive like its timeline entry.
  routeColor() {
    const pairs = [...(this.tripColors ?? new Map())].flat();
    return pairs.length ? ["match", ["get", "trip_id"], ...pairs, TRIP_COLORS[0]] : TRIP_COLORS[0];
  }

  highlightTrip(tripId) {
    for (const node of this.timeline.querySelectorAll(".item.trip")) {
      node.classList.toggle("selected", Boolean(tripId) && node.dataset.tripId === tripId);
    }
  }

  async showRoute(target) {
    const request = Symbol();
    this.routeRequest = request;
    this.routeTarget = target;
    this.clearMap();
    this.highlightTrip(target.trip_id);
    const title = target.journey_id
      ? (target.label ?? this.t("Whole journey", "Ganze Journey"))
      : `${this.t("Route", "Route")} · ${target.label ?? this.clock(target.start_time)}`;
    const status = element("p", this.t("Loading route…", "Route wird geladen…"));
    status.setAttribute("role", "status");
    const buttons = this.mapButtons(target);
    this.mapCard.replaceChildren(this.mapHeader(title), ...(buttons ? [buttons] : []), status);
    if (this._narrow && target.trip_id) this.mapCard.scrollIntoView({ block: "nearest", behavior: "smooth" });

    try {
      const route = await this._hass.callWS({
        type: "ford_triplog/logbook/route", entry_id: this.vehicle.value,
        ...(target.journey_id ? { journey_id: target.journey_id } : { trip_id: target.trip_id }),
      });
      if (this.routeRequest !== request) return;
      if (!route.features.length) {
        status.textContent = this.t("No route recorded.", "Keine Route gespeichert.");
        return;
      }
      const [styleReady, library] = await Promise.all([this.mapStyleReady, loadMapLibrary()]);
      if (this.routeRequest !== request) return;
      if (!styleReady) throw new Error(this.t("Map stylesheet could not be loaded.", "Kartenstil konnte nicht geladen werden."));

      const profile = route.properties?.elevation_profile;
      const elevation = profile ? this.elevationProfile(profile) : null;
      if (elevation) this.mapCard.append(elevation.node);
      const container = element("div", null, "route-map");
      container.setAttribute("aria-label", title);
      this.mapCard.append(container);
      const bounds = new library.LngLatBounds();
      for (const feature of route.features) {
        for (const coordinate of feature.geometry.coordinates) bounds.extend(coordinate);
      }
      const fitOptions = { padding: 28, maxZoom: 17, animate: false };
      const map = new library.Map({
        container, style: this.basemapStyle(), bounds,
        fitBoundsOptions: fitOptions,
        maxZoom: 19, scrollZoom: false,
      });
      // Re-fit the route when the map's size settles (sticky column,
      // panel layout), until the user pans or zooms themselves.
      let userMoved = false;
      const markMoved = (event) => { if (event.originalEvent) userMoved = true; };
      map.on("movestart", markMoved);
      map.on("zoomstart", markMoved);
      const refit = () => {
        map.resize();
        if (!userMoved) map.fitBounds(bounds, fitOptions);
      };
      this.routeMap = map;
      map.addControl(new library.NavigationControl({ showCompass: false }), "top-left");
      if (elevation) {
        // Profile and map follow each other: hovering the profile marks the
        // position on the route, hovering the route marks the profile.
        const marker = new library.Marker({ element: element("div", null, "elevation-marker") });
        elevation.onPoint = (point) => {
          if (point) marker.setLngLat([point[2], point[3]]).addTo(map);
          else marker.remove();
        };
        map.on("mousemove", "triplog-route-recorded", (event) => {
          elevation.showNearest(event.lngLat.lng, event.lngLat.lat);
        });
        map.on("mouseleave", "triplog-route-recorded", () => elevation.clear());
      }
      map.on("style.load", () => {
        if (this.routeRequest !== request) return;
        if (this.mapMode === "swiss-imagery") {
          map.addSource("triplog-imagery", {
            type: "raster", tiles: [SWISS_IMAGERY], tileSize: 256, minzoom: 8, maxzoom: 19,
            bounds: [5.95, 45.8, 10.5, 47.82],
            attribution: '<a href="https://www.swisstopo.admin.ch/">© swisstopo</a>',
          });
          const firstLabel = map.getStyle().layers.find((layer) => layer.type === "symbol");
          map.addLayer({ id: "triplog-imagery", type: "raster", source: "triplog-imagery" }, firstLabel?.id);
        }
        map.addSource("triplog-route", { type: "geojson", data: route });
        for (const direct of [false, true]) {
          map.addLayer({
            id: direct ? "triplog-route-direct" : "triplog-route-recorded",
            type: "line",
            source: "triplog-route",
            filter: ["==", ["coalesce", ["get", "direct_line"], false], direct],
            layout: { "line-cap": "round", "line-join": "round" },
            paint: {
              "line-color": this.routeColor(), "line-width": 4,
              ...(direct ? { "line-dasharray": [2, 2] } : {}),
            },
          });
        }
        status.remove();
        refit();
      });
      map.on("error", () => {
        if (this.routeRequest === request && status.isConnected) {
          status.textContent = this.t("Basemap could not be loaded.", "Grundkarte konnte nicht geladen werden.");
        }
      });
      this.mapResize = new ResizeObserver(refit);
      this.mapResize.observe(container);
    } catch (error) {
      if (this.routeRequest === request) {
        this.clearMap();
        this.mapCard.querySelector(".route-map")?.remove();
        status.textContent = error.message ?? String(error);
      }
    }
  }

  // Elevation profile above the route map; x = distance along the route.
  elevationProfile(profile) {
    const points = (profile.points ?? []).filter((p) => Array.isArray(p) && p.length >= 4);
    if (points.length < 2) return null;
    const ns = "http://www.w3.org/2000/svg";
    const make = (tag, attrs) => {
      const node = document.createElementNS(ns, tag);
      for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
      return node;
    };
    const W = 600, H = 120, L = 40, R = 8, T = 8, B = 18;
    const total = Math.max(points[points.length - 1][0], 0.001);
    const low = Math.min(...points.map((p) => p[1]));
    const high = Math.max(...points.map((p) => p[1]));
    const step = high - low > 400 ? 200 : high - low > 150 ? 100 : high - low > 60 ? 50 : 20;
    const bottom = Math.floor(low / step) * step;
    const top = Math.max(bottom + step, Math.ceil(high / step) * step);
    const x = (km) => L + km / total * (W - L - R);
    const y = (m) => T + (1 - (m - bottom) / (top - bottom)) * (H - T - B);

    const svg = make("svg", { viewBox: `0 0 ${W} ${H}`, role: "img",
      "aria-label": this.t("Elevation profile", "Höhenprofil") });
    for (let m = bottom; m <= top; m += step) {
      svg.append(make("line", { x1: L, x2: W - R, y1: y(m), y2: y(m), class: "grid" }));
      const label = make("text", { x: L - 4, y: y(m) + 4, "text-anchor": "end" });
      label.textContent = `${this.number(m, 0)} m`;
      svg.append(label);
    }
    const line = points.map((p, i) => `${i ? "L" : "M"}${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join("");
    svg.append(make("path", { d: `${line}L${x(total)},${y(bottom)}L${x(0)},${y(bottom)}Z`, class: "area" }));
    svg.append(make("path", { d: line, class: "line" }));
    for (const [km, anchor] of [[0, "start"], [total, "end"]]) {
      const label = make("text", { x: x(km), y: H - 3, "text-anchor": anchor });
      label.textContent = `${this.number(km, 1)} km`;
      svg.append(label);
    }
    const cursor = make("line", { y1: T, y2: H - B, class: "cursor", visibility: "hidden" });
    const readout = make("text", { y: T + 10, visibility: "hidden" });
    svg.append(cursor, readout);

    const facts = element("div", null, "facts");
    const fact = (label, value) => {
      const span = element("span", `${label} `);
      span.append(element("b", value));
      facts.append(span);
    };
    fact("↑", `${this.number(profile.ascent_m, 0)} m`);
    fact("↓", `${this.number(profile.descent_m, 0)} m`);
    fact(this.t("max.", "max."), `${this.number(profile.max_m, 0)} m`);
    fact(this.t("min.", "min."), `${this.number(profile.min_m, 0)} m`);

    const node = element("div", null, "elevation");
    node.append(facts, svg);
    const api = { node, onPoint: null };
    const mark = (index) => {
      const point = points[index];
      const px = x(point[0]);
      cursor.setAttribute("x1", px);
      cursor.setAttribute("x2", px);
      cursor.setAttribute("visibility", "visible");
      readout.textContent = `${this.number(point[0], 1)} km · ${this.number(point[1], 0)} m`;
      const right = px > W * 0.7;
      readout.setAttribute("x", right ? px - 6 : px + 6);
      readout.setAttribute("text-anchor", right ? "end" : "start");
      readout.setAttribute("visibility", "visible");
      api.onPoint?.(point);
    };
    api.clear = () => {
      cursor.setAttribute("visibility", "hidden");
      readout.setAttribute("visibility", "hidden");
      api.onPoint?.(null);
    };
    api.showNearest = (lng, lat) => {
      let best = 0;
      let bestDistance = Infinity;
      points.forEach((p, i) => {
        const d = (p[2] - lng) ** 2 + (p[3] - lat) ** 2;
        if (d < bestDistance) { bestDistance = d; best = i; }
      });
      mark(best);
    };
    const fromEvent = (event) => {
      const box = svg.getBoundingClientRect();
      const km = ((event.clientX - box.left) / box.width * W - L) / (W - L - R) * total;
      let best = 0;
      points.forEach((p, i) => { if (Math.abs(p[0] - km) < Math.abs(points[best][0] - km)) best = i; });
      mark(best);
    };
    svg.addEventListener("pointermove", fromEvent);
    svg.addEventListener("pointerdown", fromEvent);
    svg.addEventListener("pointerleave", () => api.clear());
    return api;
  }

  duration(seconds) {
    const minutes = Math.round(seconds / 60);
    const hours = Math.floor(minutes / 60);
    return hours ? `${hours} ${this.t("hr", "Std.")} ${minutes % 60} min` : `${minutes} min`;
  }

  async downloadReceipt(receipt) {
    try {
      const response = await this._hass.fetchWithAuth(`/api/ford_triplog/receipts/${encodeURIComponent(receipt.id)}`);
      if (!response.ok) throw new Error(this.t("Could not open receipt.", "Beleg konnte nicht geöffnet werden."));
      const url = URL.createObjectURL(await response.blob());
      const link = element("a");
      link.href = url;
      link.download = receipt.name;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
    } catch (error) {
      this.error.textContent = error.message ?? String(error);
    }
  }

  async attachReceipt(entry_id, charge_id, file) {
    const body = new FormData();
    body.append("file", file);
    const response = await this._hass.fetchWithAuth("/api/file_upload", { method: "POST", body });
    if (!response.ok) throw new Error(this.t("Receipt upload failed.", "Beleg konnte nicht hochgeladen werden."));
    const { file_id } = await response.json();
    return this._hass.callWS({ type: "ford_triplog/logbook/attach_receipt", entry_id, charge_id, file_id });
  }

  // Read a stored receipt with OCR, then review the values before they are
  // applied. The receipt itself is already saved: closing keeps it attached.
  async readReceipt(row, container, receipt_id) {
    const entry_id = this.vehicle.value;
    const box = element("form");
    box.addEventListener("click", (event) => event.stopPropagation());
    box.addEventListener("submit", (event) => event.preventDefault());
    const status = element("p", this.t("Reading receipt…", "Beleg wird gelesen…"));
    status.setAttribute("role", "status");
    box.append(element("h2", this.t("Receipt values", "Belegwerte")), status);
    container.querySelector("form")?.remove();
    container.append(box);
    const close = () => {
      const actions = element("div", null, "actions");
      actions.append(this.button(this.t("Close", "Schliessen"), () => { box.remove(); void this.load(); }));
      box.append(actions);
    };

    let values;
    try {
      values = await this._hass.callWS({ type: "ford_triplog/logbook/analyze_receipt", entry_id, receipt_id });
    } catch (error) {
      status.textContent = this.t(
        "The receipt is attached, but it could not be read:",
        "Der Beleg ist angehängt, konnte aber nicht gelesen werden:",
      ) + ` ${error.message ?? String(error)}`;
      close();
      return;
    }
    if (!box.isConnected) return;
    if (!values.recognized) {
      status.textContent = this.t(
        "The receipt is attached, but no energy or amount was recognized. A receipt profile can be created in the Triplog options.",
        "Der Beleg ist angehängt, aber es wurden weder Energie noch Betrag erkannt. Ein Belegprofil lässt sich in den Triplog-Einstellungen erstellen.",
      );
      close();
      return;
    }

    const { form, finish } = this.form(container, this.t("Check receipt values", "Belegwerte prüfen"), async (input) => {
      const energy = input.get("energy_kwh");
      const total = input.get("cost_total");
      const currency = input.get("currency").trim().toUpperCase();
      if (!/^[A-Z]{3}$/.test(currency)) {
        throw new Error(this.t("Enter a three-letter currency.", "Währung mit drei Buchstaben eingeben."));
      }
      await this._hass.callWS({
        type: "ford_triplog/logbook/apply_receipt", entry_id, receipt_id, currency,
        energy_kwh: energy === "" ? null : Number(energy),
        cost_total: total === "" ? null : Number(total),
      });
    }, { submit: this.t("Apply", "Übernehmen"), cancel: this.t("Do not apply", "Nicht übernehmen"), onCancel: () => this.load() });
    const source = [values.profile, values.station].filter(Boolean).join(" · ");
    if (source) form.append(element("p", source));
    field(form, "energy_kwh", this.t("Billed energy (kWh)", "Verrechnete Energie (kWh)"), "number", values.energy);
    field(form, "cost_total", this.t("Total cost", "Gesamtkosten"), "number",
      values.total == null ? null : Math.round(values.total * 100) / 100);
    field(form, "currency", this.t("Currency", "Währung"), "text", values.currency).maxLength = 3;
    if (values.parsed_total == null && values.total != null) {
      form.append(element("p", this.t(
        "There is no amount on the receipt. The total is the calculated or manually entered price; leave it unchanged to keep it that way.",
        "Auf dem Beleg steht kein Betrag. Vorgeschlagen ist der berechnete oder von Hand eingetragene Preis. Unverändert lassen, damit das so bleibt.",
      )));
    }
    finish();
  }

  isAdmin() {
    return Boolean(this._hass?.user?.is_admin);
  }

  repairCall(payload) {
    return this._hass.callWS({ type: "ford_triplog/repair", entry_id: this.vehicle.value, ...payload });
  }

  // ISO time with offset -> value of a datetime-local input (browser time).
  localInput(value) {
    if (!value) return "";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "";
    const pad = (number) => String(number).padStart(2, "0");
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
  }

  // Only the fields the user changed go to the backend.
  repairChanges(values, stored, names) {
    const changes = {};
    for (const name of names) {
      if (!values.has(name)) continue;
      const raw = String(values.get(name)).trim();
      if (name.endsWith("_time")) {
        if (raw && raw !== this.localInput(stored[name])) changes[name] = new Date(raw).toISOString();
        continue;
      }
      const before = stored[name] == null ? "" : String(stored[name]);
      if (raw === before) continue;
      if (name === "notes" || name === "currency") changes[name] = raw || null;
      else changes[name] = raw === "" ? null : Number(raw);
    }
    return changes;
  }

  repairFieldset(form, legend, fields, stored) {
    const set = element("fieldset");
    set.append(element("legend", legend));
    for (const [name, label, type] of fields) {
      const value = type === "datetime-local" ? this.localInput(stored[name]) : stored[name];
      const input = field(set, name, label, type, value);
      if (type === "number" && /latitude|longitude/.test(name)) input.min = "-180";
      if (type === "number" && /latitude|longitude/.test(name)) input.step = "0.000001";
    }
    form.append(set);
    return set;
  }

  // Home Assistant zones as quick positions; the panel then shows the zone name.
  zonePicker(set, prefix) {
    const zones = Object.values(this._hass.states)
      .filter((state) => state.entity_id.startsWith("zone.") && state.attributes.latitude != null && !state.attributes.passive)
      .sort((a, b) => String(a.attributes.friendly_name).localeCompare(String(b.attributes.friendly_name)));
    if (!zones.length) return null;
    const label = element("label", this.t("Zone", "Zone"));
    const select = element("select");
    const none = element("option", "–");
    none.value = "";
    select.append(none);
    for (const zone of zones) {
      const option = element("option", zone.attributes.friendly_name ?? zone.entity_id);
      option.value = zone.entity_id;
      select.append(option);
    }
    select.addEventListener("change", () => {
      const zone = this._hass.states[select.value];
      if (!zone) return;
      set.querySelector(`[name=${prefix}_latitude]`).value = Number(zone.attributes.latitude).toFixed(6);
      set.querySelector(`[name=${prefix}_longitude]`).value = Number(zone.attributes.longitude).toFixed(6);
    });
    label.append(select);
    return label;
  }

  // Small map with a draggable pin; moving it fills the coordinate fields.
  async repairMap(set, prefix, stored) {
    const lat = set.querySelector(`[name=${prefix}_latitude]`);
    const lon = set.querySelector(`[name=${prefix}_longitude]`);
    const container = element("div", null, "repair-map");
    set.append(container);
    try {
      const library = await loadMapLibrary();
      const center = [Number(stored[`${prefix}_longitude`] ?? this._hass.config.longitude),
        Number(stored[`${prefix}_latitude`] ?? this._hass.config.latitude)];
      const map = new library.Map({ container, style: this.basemapStyle(), center, zoom: 16, maxZoom: 19 });
      map.addControl(new library.NavigationControl({ showCompass: false }), "top-left");
      const marker = new library.Marker({ draggable: true }).setLngLat(center).addTo(map);
      const place = (lngLat) => {
        marker.setLngLat(lngLat);
        lat.value = lngLat.lat.toFixed(6);
        lon.value = lngLat.lng.toFixed(6);
      };
      marker.on("dragend", () => place(marker.getLngLat()));
      map.on("click", (event) => place(event.lngLat));
      new ResizeObserver(() => map.resize()).observe(container);
    } catch (error) {
      container.replaceWith(element("p", error.message ?? String(error)));
    }
  }

  async repairLoad(container, payload) {
    container.querySelector("form")?.remove();
    const loading = element("p", this.t("Loading…", "Lade…"));
    container.append(loading);
    try {
      const result = await this.repairCall(payload);
      this.repairSources = result.route_sources ?? [];
      return result.data;
    } catch (error) {
      this.error.textContent = error.message ?? String(error);
      return null;
    } finally {
      loading.remove();
    }
  }

  async repairAction(confirmText, payload) {
    if (confirmText && !window.confirm(confirmText)) return;
    try {
      await this.repairCall(payload);
      await this.load();
    } catch (error) {
      this.error.textContent = error.message ?? String(error);
    }
  }

  async repairTrip(row, container) {
    const stored = await this.repairLoad(container, { action: "get_trip", trip_id: row.trip_id });
    if (!stored) return;
    const names = ["start_time", "end_time", "start_odometer", "end_odometer", "start_soc", "end_soc",
      "start_latitude", "start_longitude", "end_latitude", "end_longitude", "notes"];
    const { form, finish } = this.form(container, this.t("Repair trip", "Fahrt reparieren"), async (values) => {
      const changes = this.repairChanges(values, stored, names);
      // Sent even without changes: the backend also repairs broken addresses.
      await this.repairCall({ action: "update_trip", trip_id: row.trip_id, changes });
    });
    form.classList.add("repair");
    form.append(element("p", this.t(
      "Distance, energy and consumption are recalculated. Every change can be undone in the change log.",
      "Distanz, Energie und Verbrauch werden neu berechnet. Jede Änderung lässt sich im Änderungsprotokoll rückgängig machen.",
    )));
    this.repairFieldset(form, this.t("Time, odometer, battery", "Zeit, Kilometerstand, Batterie"), [
      ["start_time", this.t("Start", "Start"), "datetime-local"],
      ["end_time", this.t("End", "Ende"), "datetime-local"],
      ["start_odometer", this.t("Odometer start (km)", "Km-Stand Start"), "number"],
      ["end_odometer", this.t("Odometer end (km)", "Km-Stand Ziel"), "number"],
      ["start_soc", this.t("SOC start (%)", "SOC Start (%)"), "number"],
      ["end_soc", this.t("SOC end (%)", "SOC Ziel (%)"), "number"],
    ], stored);
    for (const [prefix, legend, source, copyLabel] of [
      ["start", this.t("Start position", "Startort"), "previous", this.t("Take end of previous trip", "Ziel der vorherigen Fahrt übernehmen")],
      ["end", this.t("End position", "Zielort"), "next", this.t("Take start of next trip", "Start der nächsten Fahrt übernehmen")],
    ]) {
      const set = this.repairFieldset(form, legend, [
        [`${prefix}_latitude`, this.t("Latitude", "Breitengrad"), "number"],
        [`${prefix}_longitude`, this.t("Longitude", "Längengrad"), "number"],
      ], stored);
      const zone = this.zonePicker(set, prefix);
      if (zone) set.append(zone);
      const address = stored[`${prefix}_address`];
      if (address) set.append(element("p", typeof address === "string" ? address : (address.display ?? address.display_name ?? "")));
      const rowActions = element("div", null, "row-actions");
      rowActions.append(
        this.button(copyLabel, () => this.repairAction(null, {
          action: "copy_endpoint", trip_id: row.trip_id, endpoint: prefix, source,
        })),
        this.button(this.t("Set on map", "Auf Karte setzen"), (event) => {
          event.target.disabled = true;
          void this.repairMap(set, prefix, stored);
        }),
      );
      set.append(rowActions);
    }
    form.append(this.routeRebuild(row));
    field(form, "notes", this.t("Note", "Notiz"), "text", stored.notes).maxLength = 2000;
    const remove = this.button(this.t("Delete trip", "Fahrt löschen"), () => this.repairAction(
      this.t("Delete this trip? It can be restored from the change log.",
        "Diese Fahrt löschen? Sie lässt sich im Änderungsprotokoll wiederherstellen."),
      { action: "delete_trip", trip_id: row.trip_id },
    ), "ghost danger");
    finish();
    form.querySelector(".actions")?.append(remove);
  }

  // Route from the Home Assistant recorder history (phone positions).
  routeRebuild(row) {
    const set = element("fieldset");
    set.append(element("legend", this.t("Route", "Route")));
    set.append(element("p", this.t(
      "Rebuilds the route from the phone positions in the Home Assistant history (kept 10 days by default) and matches it to the roads again.",
      "Baut die Route aus den Handy-Positionen im Home-Assistant-Verlauf neu auf (standardmässig 10 Tage gespeichert) und gleicht sie wieder mit den Strassen ab.",
    )));
    const label = element("label", this.t("Phone", "Handy"));
    const select = element("select");
    const automatic = element("option", this.t("Automatic", "Automatisch"));
    automatic.value = "";
    select.append(automatic);
    for (const entity of this.repairSources ?? []) {
      const option = element("option", this._hass.states[entity]?.attributes?.friendly_name ?? entity);
      option.value = entity;
      select.append(option);
    }
    label.append(select);
    const result = element("p");
    result.setAttribute("role", "status");
    const rowActions = element("div", null, "row-actions");
    const rebuild = this.button(this.t("Rebuild route from history", "Route aus HA-Verlauf neu aufbauen"), async () => {
      rebuild.disabled = true;
      result.textContent = this.t("Rebuilding…", "Wird neu aufgebaut…");
      try {
        const done = await this.repairCall({
          action: "rebuild_route", trip_id: row.trip_id, ...(select.value ? { entity_id: select.value } : {}),
        });
        const matched = { complete: this.t("matched to roads", "auf Strassen abgeglichen"),
          partial: this.t("partly matched", "teilweise abgeglichen") }[done.osrm_match_status]
          ?? this.t("raw GPS", "rohes GPS");
        result.textContent = `${this._hass.states[done.entity_id]?.attributes?.friendly_name ?? done.entity_id}: ${done.points} ${this.t("points", "Punkte")}, ${matched}`;
        await this.load();
      } catch (error) {
        result.textContent = error.message ?? String(error);
        rebuild.disabled = false;
      }
    });
    rowActions.append(rebuild);
    set.append(label, rowActions, result);
    return set;
  }

  async repairCharge(row, container) {
    const stored = await this.repairLoad(container, { action: "get_charge", charge_id: row.charge_id });
    if (!stored) return;
    const names = ["start_time", "end_time", "start_soc", "end_soc", "energy_added_kwh", "energy_billed_kwh",
      "cost_total", "currency", "start_latitude", "start_longitude", "notes"];
    const { form, finish } = this.form(container, this.t("Repair charge", "Ladung reparieren"), async (values) => {
      const changes = this.repairChanges(values, stored, names);
      if (changes.currency && !/^[A-Z]{3}$/.test(changes.currency.toUpperCase())) {
        throw new Error(this.t("Enter a three-letter currency.", "Währung mit drei Buchstaben eingeben."));
      }
      if (changes.currency) changes.currency = changes.currency.toUpperCase();
      if (Object.keys(changes).length) await this.repairCall({ action: "update_charge", charge_id: row.charge_id, changes });
    });
    form.classList.add("repair");
    form.append(element("p", this.t(
      "Losses and costs are recalculated. Every change can be undone in the change log.",
      "Verluste und Kosten werden neu berechnet. Jede Änderung lässt sich im Änderungsprotokoll rückgängig machen.",
    )));
    this.repairFieldset(form, this.t("Time and battery", "Zeit und Batterie"), [
      ["start_time", this.t("Start", "Start"), "datetime-local"],
      ["end_time", stored.completion_time ? this.t("Unplugged", "Ausgesteckt") : this.t("End", "Ende"), "datetime-local"],
      ["start_soc", this.t("SOC start (%)", "SOC Start (%)"), "number"],
      ["end_soc", this.t("SOC end (%)", "SOC Ende (%)"), "number"],
    ], stored);
    this.repairFieldset(form, this.t("Energy and costs", "Energie und Kosten"), [
      ["energy_added_kwh", this.t("Charged (kWh)", "Geladen (kWh)"), "number"],
      ["energy_billed_kwh", this.t("Billed (kWh)", "Verrechnet (kWh)"), "number"],
      ["cost_total", this.t("Total cost", "Gesamtkosten"), "number"],
      ["currency", this.t("Currency", "Währung"), "text"],
    ], stored);
    const set = this.repairFieldset(form, this.t("Location", "Ort"), [
      ["start_latitude", this.t("Latitude", "Breitengrad"), "number"],
      ["start_longitude", this.t("Longitude", "Längengrad"), "number"],
    ], stored);
    const zone = this.zonePicker(set, "start");
    if (zone) set.append(zone);
    const site = [stored.charging_site_name, stored.charging_site_operator].filter(Boolean).join(" · ");
    if (site) set.append(element("p", site));
    const rowActions = element("div", null, "row-actions");
    rowActions.append(this.button(this.t("Set on map", "Auf Karte setzen"), (event) => {
      event.target.disabled = true;
      void this.repairMap(set, "start", stored);
    }));
    set.append(rowActions);
    const others = (this.dayRows ?? []).filter((item) => item.charge_id && item.charge_id !== row.charge_id && !item.live);
    if (others.length) {
      const merge = element("fieldset");
      merge.append(element("legend", this.t("Merge", "Zusammenführen")));
      const label = element("label", this.t("Merge this charge with", "Diese Ladung zusammenführen mit"));
      const select = element("select");
      for (const other of others) {
        const option = element("option", `${this.clock(other.start_time)} · ${this.measure(other.energy_kwh, "kWh") ?? ""} ${this.money(other.cost_total, other.currency) ?? ""}`);
        option.value = other.charge_id;
        select.append(option);
      }
      label.append(select);
      const mergeActions = element("div", null, "row-actions");
      mergeActions.append(this.button(this.t("Merge", "Zusammenführen"), () => this.repairAction(
        this.t("Merge the selected charge into this one? Energy and costs are added.",
          "Gewählte Ladung in diese übernehmen? Energie und Kosten werden addiert."),
        { action: "merge_charges", charge_id: row.charge_id, other_id: select.value },
      )));
      merge.append(label, mergeActions);
      form.append(merge);
    }
    field(form, "notes", this.t("Note", "Notiz"), "text", stored.notes).maxLength = 2000;
    const remove = this.button(this.t("Delete charge", "Ladung löschen"), () => this.repairAction(
      this.t("Delete this charge? It can be restored from the change log.",
        "Diese Ladung löschen? Sie lässt sich im Änderungsprotokoll wiederherstellen."),
      { action: "delete_charge", charge_id: row.charge_id },
    ), "ghost danger");
    finish();
    form.querySelector(".actions")?.append(remove);
  }

  async loadRepairLog() {
    this.repairLog.querySelectorAll("ol, p").forEach((node) => node.remove());
    if (!this.isAdmin()) {
      this.repairLog.append(element("p", this.t("Only administrators can repair.", "Nur Administratoren können reparieren.")));
      return;
    }
    let entries;
    try {
      ({ entries } = await this._hass.callWS({ type: "ford_triplog/repair_log", entry_id: this.vehicle.value }));
    } catch (error) {
      this.repairLog.append(element("p", error.message ?? String(error)));
      return;
    }
    if (!entries.length) {
      this.repairLog.append(element("p", this.t("No repairs yet.", "Noch keine Reparaturen.")));
      return;
    }
    const actions = {
      update: this.t("changed", "geändert"), delete: this.t("deleted", "gelöscht"),
      merge: this.t("merged", "zusammengeführt"), copy_start: this.t("start taken over", "Start übernommen"),
      copy_end: this.t("end taken over", "Ziel übernommen"),
      route: this.t("route rebuilt", "Route neu aufgebaut"),
      recalculate: this.t("recalculated", "neu berechnet"),
    };
    const list = element("ol");
    for (const entry of entries) {
      const item = element("li");
      const kind = entry.kind === "trip" ? this.t("Trip", "Fahrt") : this.t("Charge", "Ladung");
      const when = new Date(entry.created_at).toLocaleString(this._hass.locale?.language ?? undefined);
      const text = element("span", `${when} · ${kind} ${entry.item_id} ${actions[entry.action] ?? entry.action}${entry.summary && entry.action === "update" ? ` (${entry.summary})` : ""}`);
      if (entry.undone_at) text.classList.add("undone");
      item.append(text);
      if (!entry.undone_at) {
        item.append(this.button(this.t("Undo", "Rückgängig"), async () => {
          try {
            await this.repairCall({ action: "undo", log_id: entry.log_id });
            await this.load();
            await this.loadRepairLog();
          } catch (error) {
            this.error.textContent = error.message ?? String(error);
          }
        }, "ghost"));
      }
      list.append(item);
    }
    this.repairLog.append(list);
  }

  // save() may return false when it opens the next form itself.
  form(container, title, save, labels = {}) {
    const form = element("form");
    form.append(element("h2", title));
    const error = element("p");
    error.setAttribute("role", "alert");
    const actions = element("div", null, "actions");
    const submit = element("button", labels.submit ?? this.t("Save", "Speichern"), "primary");
    const cancel = this.button(labels.cancel ?? this.t("Cancel", "Abbrechen"), () => {
      form.remove();
      labels.onCancel?.();
    });
    actions.append(submit, cancel);
    form.addEventListener("click", (event) => event.stopPropagation());
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      submit.disabled = true;
      cancel.disabled = true;
      error.textContent = "";
      try {
        if (await save(new FormData(form)) !== false) await this.load();
      } catch (reason) {
        error.textContent = reason.message ?? String(reason);
        submit.disabled = false;
        cancel.disabled = false;
      }
    });
    container.querySelector("form")?.remove();
    container.append(form);
    return { form, finish: () => {
      form.append(actions, error);
      form.querySelector("input")?.focus();
    } };
  }

  editRow(row, container) {
    const entry_id = this.vehicle.value;
    const details = row.details ?? row;
    const data = { entry_id };
    const title = row.pause_id ? this.t("Edit stop", "Halt bearbeiten") : this.t("Costs and receipts", "Kosten und Belege");
    const { form, finish } = this.form(container, title, async (values) => {
      const total = values.get("cost_total");
      const currency = values.get("currency").trim().toUpperCase();
      if (total !== "" && !/^[A-Z]{3}$/.test(currency)) {
        throw new Error(this.t("Enter a three-letter currency.", "Währung mit drei Buchstaben eingeben."));
      }
      if (row.pause_id) {
        await this._hass.callService("ford_triplog", "edit_pause", {
          ...data, journey_id: row.journey_id, pause_id: row.pause_id,
          title: values.get("title"), category: values.get("category"),
          location: values.get("location"), note: values.get("note"),
          cost_total: total === "" ? null : Number(total), currency: currency || null,
        });
      } else {
        const file = values.get("receipt");
        if (total !== String(row.cost_total ?? "") || currency !== (row.currency ?? "")) {
          await this._hass.callWS({
            type: "ford_triplog/logbook/edit_charge", ...data, charge_id: row.charge_id,
            cost_total: total === "" ? null : Number(total), currency: currency || null,
          });
          row.cost_total = total === "" ? null : Number(total);
          row.currency = currency;
        }
        if (file?.size) {
          const receipt = await this.attachReceipt(entry_id, row.charge_id, file);
          if (receipt?.ocr_enabled) {
            void this.readReceipt(row, container, receipt.receipt_id);
            return false;
          }
        }
      }
      return true;
    });
    if (row.pause_id) {
      field(form, "title", this.t("Title", "Titel"), "text", details.title);
      field(form, "category", this.t("Category", "Kategorie"), "text", details.category);
      const location = field(form, "location", this.t("Location", "Ort"), "text", details.location);
      location.maxLength = 200;
      location.placeholder = row.detected_location ?? "";
      field(form, "note", this.t("Note", "Notiz"), "text", details.note).maxLength = 2000;
    } else {
      field(form, "receipt", this.t("Attach receipt", "Beleg anhängen"), "file").accept = RECEIPT_TYPES;
      if (this.ocrEnabled) {
        for (const receipt of row.receipts ?? []) {
          const read = this.button(
            `${this.t("Read values from", "Werte auslesen aus")} ${receipt.name}`,
            () => this.readReceipt(row, container, receipt.id), "ghost",
          );
          read.prepend(icon("mdi:text-recognition"));
          form.append(read);
        }
      }
    }
    field(form, "cost_total", this.t("Total cost", "Gesamtkosten"), "number", details.cost_total);
    field(form, "currency", this.t("Currency", "Währung"), "text", details.currency).maxLength = 3;
    finish();
  }
}

if (!customElements.get(elementName)) customElements.define(elementName, FordTriplogLogbook);
