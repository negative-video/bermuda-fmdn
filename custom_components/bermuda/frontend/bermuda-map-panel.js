/*
 * Bermuda's map page: each floor's scanned plan to scale, with the Bluetooth proxies and the tracked
 * devices on it to drag to where they really are.
 *
 * Home Assistant loads this file as a custom panel (see map_panel.py) and sets `hass` on the element.
 * The page asks for the map with `bermuda/map/get` and saves a drop with `bermuda/map/place`. A device
 * can be dropped to stay (a TV) or to be "here now" (a phone set down: `bermuda/map/here`); what the
 * proxies hear of devices at known places calibrates the distances (`bermuda/map/calibration`).
 * Plain JavaScript on purpose: no build step and no libraries.
 *
 * Everything is kept in meters (the plan's own coordinates) and turned into pixels when drawn:
 *   pixel = meter * view.s + (view.tx, view.ty)
 */

const TAG = "bermuda-map-panel";
const REFRESH_MS = 2000; // how often proxies and devices are asked for again
const CAL_EVERY = 30000; // ms: how often the known places are asked again what they say
const CAL_SETTLED = 30; // readings of every device at a known place before the page speaks up about them
const CAL_MOVES = 4; // dB a setting must differ from the one in use to be worth pointing out (readings wander by 2-3)
const CLICK_PX = 4; // a press that moves less than this is a click, not a drag
const RULER_TOP = 20; // px: the rulers along the top and the left edge
const RULER_LEFT = 30;
const FEET = 3.28084; // in a meter
const UNIT_KEY = "bermuda-map-unit"; // where the browser remembers meters or feet
const COLORS = ["#2a78d6", "#d9822b", "#2e9e6b", "#b455c8", "#d64545", "#1d9aa8", "#8a7a2c", "#6a6fd8"];

const esc = (text) =>
  String(text ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
/** Is a place inside a room's outline? */
const inside = (x, y, outline) => {
  let within = false;
  for (let i = 0, j = outline.length - 1; i < outline.length; j = i++) {
    const [ax, ay] = outline[i];
    const [bx, by] = outline[j];
    if (ay > y !== by > y && x < ((bx - ax) * (y - ay)) / (by - ay) + ax) within = !within;
  }
  return within;
};
const two = (n) => (Math.round(n * 100) / 100).toFixed(2);
const signed = (n) => `${n > 0 ? "+" : n < 0 ? "−" : ""}${Math.abs(n).toFixed(1)}`;
const round2 = (n) => Math.round(n * 100) / 100;
const round3 = (n) => Math.round(n * 1000) / 1000; // a typed place is kept to the millimeter, so feet come back as typed

const STYLE = `
  :host { display: block; height: 100vh; height: 100dvh; color: var(--primary-text-color, #1c1c1c);
    background: var(--primary-background-color, #fafafa); font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif); }
  .page { display: flex; flex-direction: column; height: 100%; min-height: 0; }
  header { display: flex; align-items: center; gap: 8px; padding: 0 12px; min-height: 56px; flex-wrap: wrap;
    background: var(--app-header-background-color, var(--primary-color, #03a9f4)); color: var(--app-header-text-color, #fff); }
  header h1 { font-size: 20px; font-weight: 400; margin: 0 12px 0 4px; white-space: nowrap; }
  nav { display: flex; gap: 4px; flex-wrap: wrap; }
  .spacer { flex: 1; }
  button { font: inherit; cursor: pointer; }
  header button { background: transparent; color: inherit; border: 1px solid transparent; border-radius: 18px;
    padding: 6px 14px; opacity: 0.8; }
  header button:hover { opacity: 1; background: rgba(255, 255, 255, 0.12); }
  header button.on { opacity: 1; background: rgba(255, 255, 255, 0.22); border-color: rgba(255, 255, 255, 0.5); }
  .body { flex: 1; display: flex; min-height: 0; }
  .stage { flex: 1; position: relative; min-width: 0; min-height: 240px; }
  svg { position: absolute; inset: 0; width: 100%; height: 100%; touch-action: none; user-select: none; display: block; }
  aside { width: 320px; overflow-y: auto; padding: 12px 16px 24px; box-sizing: border-box;
    background: var(--card-background-color, #fff); border-left: 1px solid var(--divider-color, #ddd); }
  .narrow .body { flex-direction: column; }
  .narrow aside { width: auto; max-height: 45%; border-left: 0; border-top: 1px solid var(--divider-color, #ddd); }
  aside h2 { font-size: 18px; font-weight: 500; margin: 4px 0 4px; }
  aside h3 { font-size: 13px; font-weight: 500; margin: 18px 0 6px; text-transform: uppercase; letter-spacing: 0.04em;
    color: var(--secondary-text-color, #666); }
  aside p { margin: 6px 0; font-size: 14px; line-height: 1.4; color: var(--secondary-text-color, #666); }
  ul { list-style: none; margin: 0; padding: 0; }
  li.proxy { display: grid; grid-template-columns: 22px 1fr auto; gap: 2px 8px; align-items: center; padding: 8px;
    margin: 0 -8px; border-radius: 8px; border: 1px solid transparent; }
  li.proxy.can { cursor: grab; touch-action: none; }
  li.proxy.sel { border-color: var(--primary-color, #03a9f4); background: rgba(3, 169, 244, 0.08); }
  li.proxy .mark { width: 14px; height: 14px; border-radius: 4px; border: 2px solid var(--primary-color, #03a9f4); box-sizing: border-box; }
  li.proxy .mark.pinned { background: var(--primary-color, #03a9f4); }
  li.proxy .name { font-size: 15px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  li.proxy .where { grid-column: 2 / 4; font-size: 13px; color: var(--secondary-text-color, #666); }
  li.proxy .xy { grid-column: 2 / 4; display: flex; gap: 8px; align-items: center; font-size: 13px;
    color: var(--secondary-text-color, #666); }
  input[type="number"] { width: 78px; font: inherit; font-size: 14px; padding: 4px 6px; border-radius: 6px;
    border: 1px solid var(--divider-color, #ccc); background: var(--primary-background-color, #fff); color: inherit; }
  .small { background: transparent; border: 1px solid var(--divider-color, #ccc); color: inherit; border-radius: 14px;
    padding: 3px 10px; font-size: 13px; }
  .small:hover { border-color: var(--primary-color, #03a9f4); }
  li.plain { padding: 5px 0; font-size: 14px; display: flex; justify-content: space-between; gap: 8px; }
  li.plain span:last-child { color: var(--secondary-text-color, #666); white-space: nowrap; }
  .dot { display: inline-block; width: 10px; height: 10px; border-radius: 50%; margin-right: 6px; }
  .note { position: absolute; left: 12px; right: 12px; top: 12px; padding: 10px 14px; border-radius: 8px; font-size: 14px;
    background: var(--error-color, #db4437); color: #fff; }
  .tip { position: absolute; left: 12px; bottom: 52px; padding: 6px 12px; border-radius: 16px; font-size: 13px;
    background: var(--card-background-color, #fff); border: 1px solid var(--divider-color, #ddd); pointer-events: none; }
  .zoom { position: absolute; right: 12px; bottom: 12px; display: flex; flex-direction: column; gap: 6px; }
  .zoom button { width: 36px; height: 36px; border-radius: 50%; font-size: 20px; line-height: 1; color: inherit;
    background: var(--card-background-color, #fff); border: 1px solid var(--divider-color, #ddd); }
  li.device { display: grid; grid-template-columns: 22px 1fr auto; gap: 2px 8px; align-items: center; padding: 6px 8px;
    margin: 0 -8px; border-radius: 8px; border: 1px solid transparent; }
  li.device.can { cursor: grab; touch-action: none; }
  li.device.sel { border-color: var(--primary-color, #03a9f4); background: rgba(3, 169, 244, 0.08); }
  li.device .name { font-size: 15px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  li.device .where, li.device .xy { grid-column: 2 / 4; font-size: 13px; color: var(--secondary-text-color, #666); }
  li.device .xy { display: flex; gap: 8px; align-items: center; }
  .gem { width: 11px; height: 11px; transform: rotate(45deg); margin-left: 3px; box-sizing: border-box; border: 2px solid #999; }
  .card { border: 1px solid var(--divider-color, #ddd); border-radius: 10px; padding: 10px 12px; margin: 10px 0;
    background: var(--secondary-background-color, #f5f5f5); font-size: 14px; line-height: 1.4; }
  .card.ask { border-color: var(--primary-color, #03a9f4); }
  .card b { font-weight: 600; }
  .card p { color: inherit; }
  .buttons { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 10px; }
  .main { background: var(--primary-color, #03a9f4); color: var(--text-primary-color, #fff); border: 0; border-radius: 14px;
    padding: 5px 12px; font-size: 13px; }
  .check { display: flex; gap: 6px; align-items: flex-start; font-size: 13px; margin-top: 8px; }
  progress { width: 100%; height: 6px; margin-top: 8px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; margin: 6px 0; }
  td, th { padding: 2px 6px 2px 0; text-align: left; font-weight: 400; vertical-align: top; }
  th { color: var(--secondary-text-color, #666); }
  td.n, th.n { text-align: right; white-space: nowrap; padding: 2px 0 2px 10px; }
  .fine { font-size: 12px; }
  [hidden] { display: none !important; }

  .bg { fill: var(--primary-background-color, #fafafa); }
  .grid { stroke: var(--secondary-text-color, #777); stroke-width: 1; opacity: 0.3; }
  .grid.minor { opacity: 0.12; }
  .grid.zero { opacity: 0.55; }
  .ruler { fill: var(--card-background-color, #fff); opacity: 0.9; }
  .edge { stroke: var(--divider-color, #ddd); stroke-width: 1; }
  .tick { fill: var(--secondary-text-color, #666); font-size: 10px; pointer-events: none; }
  .tick.unit { font-weight: 600; }
  .bar { stroke: var(--primary-text-color, #222); stroke-width: 2; fill: none; }
  .barback { fill: var(--card-background-color, #fff); opacity: 0.9; stroke: var(--divider-color, #ddd); }
  .bartext { fill: var(--primary-text-color, #222); font-size: 12px; pointer-events: none; }
  .device.can { cursor: grab; }
  .device .hit { fill: transparent; }
  .device.sel .hit { stroke: var(--primary-color, #03a9f4); stroke-width: 1.5; fill: rgba(3, 169, 244, 0.12); }
  .off { fill: none; stroke-width: 1.5; stroke-dasharray: 4 3; }
  .spot { fill: none; stroke: var(--secondary-text-color, #666); stroke-width: 1.5; }
  .spot.lacks circle { stroke-dasharray: 3 2.5; }
  .listen { fill: rgba(3, 169, 244, 0.15); stroke: var(--primary-color, #03a9f4); stroke-width: 2; stroke-dasharray: 5 4; }
  .room { fill: var(--card-background-color, #fff); }
  .wall { stroke: var(--primary-text-color, #222); stroke-linecap: round; opacity: 0.85; }
  .gap { stroke: var(--card-background-color, #fff); }
  .pane { stroke: #5b9bd5; }
  .roomname { fill: var(--secondary-text-color, #777); font-size: 12px; text-anchor: middle; pointer-events: none; }
  .ghost { fill: none; stroke: var(--accent-color, #ff9800); stroke-width: 2; stroke-dasharray: 7 5; }
  .ghostname { fill: var(--accent-color, #ff9800); font-size: 11px; text-anchor: middle; pointer-events: none; }
  .label { fill: var(--primary-text-color, #222); font-size: 12px; text-anchor: middle; pointer-events: none;
    paint-order: stroke; stroke: var(--card-background-color, #fff); stroke-width: 3px; stroke-linejoin: round; }
  .proxy .box { fill: var(--card-background-color, #fff); stroke: var(--primary-color, #03a9f4); stroke-width: 2.5; }
  .proxy.pinned .box { fill: var(--primary-color, #03a9f4); }
  .proxy.can { cursor: grab; }
  .proxy.sel .ring { stroke: var(--primary-color, #03a9f4); stroke-width: 1.5; fill: rgba(3, 169, 244, 0.12); }
  .proxy .ring { fill: transparent; stroke: none; }
  .proxy.else { opacity: 0.45; }
  .proxy.guess .box { stroke-dasharray: 3 2.5; }
  .card.warn { border-color: var(--warning-color, #ffa600); }
  .guide { stroke: var(--primary-color, #03a9f4); stroke-width: 1; stroke-dasharray: 4 4; }
  .readout { fill: var(--primary-color, #03a9f4); font-size: 12px; font-weight: 500; paint-order: stroke;
    stroke: var(--card-background-color, #fff); stroke-width: 3px; }
  .dragging, .dragging * { cursor: grabbing !important; }
`;

class BermudaMapPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._data = null; // the last answer of bermuda/map/get, with its floors
    this._floor = null; // the floor shown (its floor_id)
    this._view = null; // { s: pixels per meter, tx, ty }
    this._fitted = false; // the view is still the automatic fit: it follows the window's size
    this._drag = null; // what is being dragged, if anything
    this._align = false; // "line up floors": dragging moves the whole scanned floor
    this._selected = null; // the proxy or device picked in the list or on the plan
    this._pending = null; // a device just dropped on the plan: does it stay there, or is it there now?
    this._teach = true; // "it is here now" also teaches the room
    this._cal = undefined; // what the known places say the distance settings should be (undefined: not asked yet)
    this._calOpen = false;
    this._forgetOpen = false; // "Forget spots…" is showing its choices
    this._unit = null; // "m" or "ft": what the grid and the numbers are in
    this._error = "";
    this._busy = false;
    this._built = false;
  }

  // --- what Home Assistant sets ---------------------------------------------

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (this._menu) this._menu.hass = hass;
    if (first && this._built) this._load();
  }

  get hass() {
    return this._hass;
  }

  set narrow(narrow) {
    this._narrow = !!narrow;
    if (this._menu) this._menu.narrow = this._narrow;
    if (this._built) this._page.classList.toggle("narrow", this._narrow);
  }

  connectedCallback() {
    if (!this._built) this._build();
    if (this._hass && !this._data) this._load();
    this._timer = setInterval(() => this._refresh(), REFRESH_MS);
    this._sizes = new ResizeObserver(() => {
      if (!this._view || this._fitted) this._fit();
      this._draw();
    });
    this._sizes.observe(this._svg);
  }

  disconnectedCallback() {
    clearInterval(this._timer);
    if (this._sizes) this._sizes.disconnect();
  }

  // --- the page's frame --------------------------------------------------------

  _build() {
    this._built = true;
    this.shadowRoot.innerHTML = `<style>${STYLE}</style>
      <div class="page">
        <header>
          <span id="menu"></span>
          <h1>Bermuda Map</h1>
          <nav id="tabs"></nav>
          <span class="spacer"></span>
          <button id="align" hidden title="Move this floor's plan until it sits right over the floor below">Line up floors</button>
          <button id="unit" title="Show the grid and every number in meters or in feet"></button>
          <button id="fit" title="Show the whole plan">Fit</button>
        </header>
        <div class="body">
          <div class="stage">
            <svg id="plan" role="img" aria-label="Floor plan"></svg>
            <div id="note" class="note" hidden></div>
            <div id="tip" class="tip" hidden></div>
            <div class="zoom"><button id="in" title="Zoom in">+</button><button id="out" title="Zoom out">&minus;</button></div>
          </div>
          <aside id="side"></aside>
        </div>
      </div>`;
    const $ = (id) => this.shadowRoot.getElementById(id);
    this._page = this.shadowRoot.querySelector(".page");
    this._page.classList.toggle("narrow", !!this._narrow);
    this._svg = $("plan");
    this._side = $("side");
    this._tabs = $("tabs");
    this._note = $("note");
    this._tip = $("tip");
    this._alignButton = $("align");
    this._unitButton = $("unit");
    this._menu = document.createElement("ha-menu-button");
    this._menu.hass = this._hass;
    this._menu.narrow = !!this._narrow;
    $("menu").appendChild(this._menu);

    this._tabs.addEventListener("click", (ev) => {
      const tab = ev.target.closest("[data-floor]");
      if (tab) this._show(tab.dataset.floor);
    });
    $("fit").addEventListener("click", () => {
      this._fit();
      this._draw();
    });
    $("in").addEventListener("click", () => this._zoom(1.3));
    $("out").addEventListener("click", () => this._zoom(1 / 1.3));
    this._alignButton.addEventListener("click", () => {
      this._align = !this._align;
      this._pending = null;
      this._fit(); // lining up needs both floors in view
      this._drawAll();
    });
    this._unitButton.addEventListener("click", () => {
      this._unit = this._units.name === "m" ? "ft" : "m";
      try {
        localStorage.setItem(UNIT_KEY, this._unit);
      } catch (err) {
        // a browser that keeps nothing: the choice lasts until the page is closed
      }
      this._drawAll();
    });

    this._svg.addEventListener("pointerdown", (ev) => this._down(ev));
    this._svg.addEventListener("pointermove", (ev) => this._move(ev));
    this._svg.addEventListener("pointerup", (ev) => this._up(ev));
    this._svg.addEventListener("pointercancel", () => this._cancel());
    this._svg.addEventListener(
      "wheel",
      (ev) => {
        ev.preventDefault();
        const box = this._svg.getBoundingClientRect();
        this._zoom(ev.deltaY < 0 ? 1.15 : 1 / 1.15, ev.clientX - box.left, ev.clientY - box.top);
      },
      { passive: false },
    );

    this._side.addEventListener("pointerdown", (ev) => this._downInList(ev));
    this._side.addEventListener("pointermove", (ev) => this._move(ev));
    this._side.addEventListener("pointerup", (ev) => this._up(ev));
    this._side.addEventListener("pointercancel", () => this._cancel());
    this._side.addEventListener("click", (ev) => this._click(ev));
    this._side.addEventListener("change", (ev) => {
      if (ev.target.matches("[data-teach]")) {
        this._teach = ev.target.checked;
        return;
      }
      const box = ev.target.closest("[data-xy], [data-dxy]");
      if (!box) return;
      const values = [...box.querySelectorAll("input")].map((input) => Number(input.value) / this._units.per);
      if (!values.every(Number.isFinite)) return;
      if (box.dataset.xy) this._place({ pins: { [box.dataset.xy]: values.map(round3) } });
      else this._place({ devices: { [box.dataset.dxy]: [...values.map(round3), this._floor] } });
    });
    // A list that changed while a number was being typed is redrawn once the typing is over.
    this._side.addEventListener("focusout", () => {
      if (this._sideStale) setTimeout(() => this._drawSide(), 0);
    });
  }

  _click(ev) {
    const on = (name) => ev.target.closest(`[data-${name}]`);
    let hit;
    if ((hit = on("unpin"))) this._place({ pins: { [hit.dataset.unpin]: null } });
    else if ((hit = on("lift"))) this._place({ devices: { [hit.dataset.lift]: null } });
    else if ((hit = on("forget"))) this._place({ forget: [hit.dataset.forget] });
    else if ((hit = on("forget-many"))) this._forgetMany(hit.dataset.forgetMany);
    else if (on("forget-open") || on("forget-close")) {
      this._forgetOpen = !!on("forget-open");
      this._drawSide();
    }
    else if ((hit = on("floor"))) this._show(hit.dataset.floor);
    else if (on("reset")) this._place({ offsets: { [this._floor]: [0, 0] } });
    else if (on("stay") && this._pending) {
      const { address, x, y, floor } = this._pending;
      this._pending = null;
      this._place({ devices: { [address]: [x, y, floor] } });
    } else if (on("here") && this._pending) {
      const { address, x, y, floor } = this._pending;
      this._pending = null;
      this._here({ device: address, place: [x, y, floor], teach: this._teach });
    } else if (on("cancel")) {
      this._pending = null;
      this._drawAll();
    } else if (on("stop")) this._here({});
    else if (on("cal")) this._askCalibration(true);
    else if (on("cal-close")) {
      this._calOpen = false;
      this._drawSide();
    } else if (on("cal-use")) this._calibrate();
  }

  // --- talking to Bermuda -----------------------------------------------------

  get _admin() {
    return !!(this._hass && this._hass.user && this._hass.user.is_admin);
  }

  async _load() {
    try {
      this._take(await this._hass.callWS({ type: "bermuda/map/get" }));
      this._fail("");
    } catch (err) {
      this._fail(err);
    }
  }

  /** Every couple of seconds: where everything is now (the plan only when it has changed). */
  async _refresh() {
    if (!this._hass || this._drag || this._busy || document.visibilityState === "hidden") return;
    if (!this._data) return this._load();
    try {
      const now = await this._hass.callWS({ type: "bermuda/map/get", plan: false });
      if (this._drag || this._busy) return;
      if (now.revision !== this._data.revision) return this._load();
      this._merge(now);
      this._fail("");
      this._drawAll();
    } catch (err) {
      this._fail(err);
    }
  }

  /** Take an answer without the plan: everything but the floors. */
  _merge(now) {
    const readings = this._data.readings;
    this._data = { ...this._data, ...now };
    if (now.readings !== readings || Date.now() - (this._calAt || 0) > CAL_EVERY) this._askCalibration(false);
  }

  /** Save pins, fixed devices or a floor's move; Bermuda answers with the map as it is afterward. */
  async _place(what) {
    this._busy = true;
    try {
      const data = await this._hass.callWS({ type: "bermuda/map/place", ...what });
      this._drag = null; // what was dragged stayed where it was dropped until now
      this._take(data);
      this._fail("");
      this._askCalibration(false);
    } catch (err) {
      this._drag = null;
      this._fail(err);
      this._drawAll();
    } finally {
      this._busy = false;
    }
  }

  /** "It is here now": start listening to a device at a spot (nothing: stop listening). */
  async _here(what) {
    try {
      this._merge(await this._hass.callWS({ type: "bermuda/map/here", ...what }));
      this._fail("");
    } catch (err) {
      this._fail(err);
    }
    this._drawAll();
  }

  /** What the known places say about the distance settings (``open``: and show it in full). */
  async _askCalibration(open) {
    if (open) this._calOpen = true;
    this._calAt = Date.now();
    if (this._data && !this._data.readings) this._cal = null;
    else {
      try {
        this._cal = await this._hass.callWS({ type: "bermuda/map/calibration" });
        this._fail("");
      } catch (err) {
        this._fail(err);
      }
    }
    this._drawSide();
    if (open) {
      const card = this._side.querySelector("#cal");
      if (card) card.scrollIntoView({ block: "start", behavior: "smooth" });
    }
  }

  async _calibrate() {
    this._busy = true;
    try {
      await this._hass.callWS({ type: "bermuda/map/calibrate" });
      this._calOpen = false;
      this._cal = undefined; // asked for again once Bermuda is back
      this._saved = "Saved. Bermuda starts again with the new settings; the map is back in a few seconds.";
      this._fail("");
    } catch (err) {
      this._fail(err);
    } finally {
      this._busy = false;
    }
    this._drawSide();
    setTimeout(() => {
      this._saved = "";
      this._load();
    }, 6000);
  }

  _take(data) {
    this._data = data;
    const floors = data.floors || [];
    if (!floors.some((floor) => floor.floor_id === this._floor)) {
      const start = floors.find((floor) => floor.walls) || floors[0];
      this._floor = start ? start.floor_id : null;
      this._view = null;
    }
    if (!this._view) this._fit();
    this._drawAll();
    if (this._cal === undefined) this._askCalibration(false);
  }

  _fail(err) {
    this._error = err ? String(err.message || err) : "";
    if (this._note) {
      this._note.hidden = !this._error;
      this._note.textContent = this._error;
    }
  }

  // --- meters or feet -----------------------------------------------------------

  /** What lengths are shown in: Home Assistant's own unit system unless this browser was told otherwise. */
  get _units() {
    if (!this._unit) {
      let kept = null;
      try {
        kept = localStorage.getItem(UNIT_KEY);
      } catch (err) {
        kept = null;
      }
      const system = this._hass && this._hass.config && this._hass.config.unit_system;
      this._unit = kept === "m" || kept === "ft" ? kept : system && system.length === "mi" ? "ft" : "m";
    }
    return this._unit === "ft" ? { name: "ft", per: FEET } : { name: "m", per: 1 };
  }

  /** A stretch of seconds as a countdown shows it: "35 s", "4:05 min". */
  _clock(seconds) {
    const s = Math.max(0, Math.round(seconds));
    return s < 60 ? `${s} s` : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")} min`;
  }

  /** A stretch of seconds in words: "40 seconds", "5 minutes". */
  _span(seconds) {
    const minutes = Math.round(seconds / 60);
    return seconds < 90 ? `${Math.round(seconds)} seconds` : `${minutes} minutes`;
  }

  /** A length in meters as a number in the unit shown. */
  _n(meters) {
    return two(meters * this._units.per);
  }

  _len(meters) {
    return `${this._n(meters)} ${this._units.name}`;
  }

  // --- what is on this floor ----------------------------------------------------

  get _floors() {
    return (this._data && this._data.floors) || [];
  }

  get _here_() {
    return this._floors.find((floor) => floor.floor_id === this._floor) || null;
  }

  /** The floor whose outline is shown while lining floors up: the nearest one below with a scan, else any other. */
  get _other() {
    const here = this._here_;
    const others = this._floors.filter((floor) => floor.walls && floor !== here);
    if (!here || !here.walls || !others.length) return null;
    const level = (floor) => (floor.level === null || floor.level === undefined ? 0 : floor.level);
    const below = others.filter((floor) => level(floor) < level(here)).sort((a, b) => level(b) - level(a));
    return below[0] || others.sort((a, b) => Math.abs(level(a) - level(here)) - Math.abs(level(b) - level(here)))[0];
  }

  /** Proxies drawn as this floor's own: the ones in its rooms, and the ones whose room has no floor. */
  _mine(proxy) {
    return proxy.floor_id === this._floor || !proxy.floor_id;
  }

  /**
   * Bermuda's own guess for a proxy that is not pinned can be drawn: always without a scanned plan, and on a
   * scanned plan once two pins tie Bermuda's layout to it (before that the guess is not in the plan's meters).
   */
  get _guesses() {
    const here = this._here_;
    return !(here && here.walls) || this._data.proxies.filter((proxy) => proxy.pinned).length >= 2;
  }

  /** Proxies that are not pinned while others are: Bermuda guesses their places, and positions lean on the guesses. */
  get _guessed() {
    const proxies = this._data.proxies;
    if (!proxies.some((proxy) => proxy.pinned)) return [];
    return proxies.filter((proxy) => !proxy.pinned && proxy.x !== null && proxy.x !== undefined);
  }

  /**
   * Has every known place been listened to for long enough to speak up about? Bermuda starts listening again
   * whenever it starts again (saving a calibration does that), and the first few readings wander by several dB.
   */
  get _calSettled() {
    const cal = this._cal;
    return !!cal && cal.rows.length > 0 && cal.rows.every((row) => row.readings >= CAL_SETTLED);
  }

  /** Is the calibration the known places ask for worth pointing out: distances clearly better with it? */
  get _calHelps() {
    const cal = this._cal;
    return this._calSettled && cal.meters_off_before - cal.meters_off_after >= 0.5 && cal.meters_off_before >= 1.5 * cal.meters_off_after;
  }

  /** By how many dB the settings the known places ask for differ most from the ones in use. */
  get _calMoves() {
    const cal = this._cal;
    if (!cal) return 0;
    return Math.max(0, ...[...cal.proxies, ...cal.devices].map((one) => Math.abs(one.then - one.now)));
  }

  /** How far this floor's plan is being dragged while floors are lined up. */
  get _shift() {
    const drag = this._drag;
    return drag && drag.kind === "floor" ? [drag.dx, drag.dy] : [0, 0];
  }

  /** Where a proxy is drawn: where it is being dragged, else where Bermuda has it (null: nowhere yet). */
  _at(proxy) {
    const drag = this._drag;
    if (drag && drag.kind === "proxy" && drag.address === proxy.address) {
      return drag.x === null ? null : [drag.x, drag.y];
    }
    if (proxy.x === null || proxy.x === undefined) return null;
    if (!proxy.pinned && !this._guesses) return null;
    if (proxy.pinned && proxy.floor_id === this._floor) return [proxy.x + this._shift[0], proxy.y + this._shift[1]];
    return [proxy.x, proxy.y];
  }

  /** The name of the scanned room a place on this floor is in, if it is in one. */
  _roomAt(x, y) {
    const here = this._here_;
    const room = here && here.walls ? here.walls.rooms.find((one) => inside(x, y, one.outline)) : null;
    return room ? room.name : "";
  }

  /** The Home Assistant area that room is (by its name, or as the scan's rooms setting says), if it is one. */
  _areaAt(x, y) {
    const here = this._here_;
    const room = here && here.walls ? here.walls.rooms.find((one) => inside(x, y, one.outline)) : null;
    return (room && room.area) || "";
  }

  /** The pinned proxies that were not listening when a spot was made, as a sentence ("": there are none). */
  _lacks(spot) {
    const missing = spot.missing || [];
    if (!missing.length) return "";
    const one = missing.length === 1;
    return `${missing.join(", ")} ${one ? "was" : "were"} not listening when this spot was made. Set ${spot.name} down here again to add ${one ? "it" : "them"}.`;
  }

  /** The spots one choice of "Forget spots…" is about: this floor's, the ones missing a proxy, or all of them. */
  _spots(which) {
    const all = this._data.spots || [];
    if (which === "floor") return all.filter((spot) => spot.floor_id === this._floor);
    return which === "lacking" ? all.filter((spot) => (spot.missing || []).length) : all;
  }

  /** Forget those spots, once it is said how many they are and that it is meant. */
  _forgetMany(which) {
    const spots = this._spots(which);
    const one = spots.length === 1;
    const where = which === "floor" ? ` on ${this._here_.name}` : which === "lacking" ? " that a pinned proxy is missing from" : "";
    const ask = `Forget ${one ? "the one spot" : `${which === "all" ? "all" : "the"} ${spots.length} spots`}${where}? What ${one ? "it taught its room" : "they taught their rooms"} is forgotten too. This cannot be undone.`;
    if (!spots.length || !window.confirm(ask)) return;
    this._forgetOpen = false;
    this._place({ forget: spots.map((spot) => spot.id) });
  }

  /** Would a device put down here refresh a spot of its own: is one of them on this floor close enough? */
  _refreshes(address, x, y) {
    const within = this._data.here_refresh_meters || 1;
    return (this._data.spots || []).some((spot) => spot.device === address && spot.floor_id === this._floor && Math.hypot(spot.x - x, spot.y - y) <= within);
  }

  _tracked(address) {
    return (this._data.tracked || []).find((device) => device.address === address) || null;
  }

  _show(floorId) {
    if (floorId === this._floor) return;
    this._floor = floorId;
    this._align = false;
    this._selected = null;
    this._pending = null;
    this._fit();
    this._drawAll();
  }

  // --- the view: meters to pixels -------------------------------------------------

  _size() {
    const box = this._svg.getBoundingClientRect();
    return [box.width, box.height];
  }

  /** Show all of this floor's plan (without one: its proxies), with a margin; both floors while lining up. */
  _fit() {
    const [width, height] = this._size();
    if (!width || !height) return;
    const here = this._here_;
    let bounds = here && here.walls ? here.walls.bounds : null;
    const other = this._align ? this._other : null;
    if (bounds && other) {
      const theirs = other.walls.bounds;
      bounds = [Math.min(bounds[0], theirs[0]), Math.min(bounds[1], theirs[1]), Math.max(bounds[2], theirs[2]), Math.max(bounds[3], theirs[3])];
    }
    if (bounds && this._data) {
      // What is pinned or put down outside the scan (a workshop that was never scanned) is in view too.
      const here = (one) => one.x !== null && one.x !== undefined && (one.floor_id === this._floor || !one.floor_id);
      const out = [...this._data.proxies.filter((p) => p.pinned && here(p)), ...this._data.devices.filter((d) => d.placed && here(d))];
      for (const one of out) {
        bounds = [Math.min(bounds[0], one.x - 1), Math.min(bounds[1], one.y - 1), Math.max(bounds[2], one.x + 1), Math.max(bounds[3], one.y + 1)];
      }
    }
    if (!bounds && this._data) {
      const spots = this._data.proxies.filter((p) => p.x !== null && p.x !== undefined);
      if (spots.length) {
        const xs = spots.map((p) => p.x);
        const ys = spots.map((p) => p.y);
        bounds = [Math.min(...xs) - 2, Math.min(...ys) - 2, Math.max(...xs) + 2, Math.max(...ys) + 2];
      }
    }
    if (!bounds) bounds = [0, 0, 10, 8];
    const [left, top, right, bottom] = bounds;
    const pad = 56;
    const s = Math.min((width - 2 * pad) / Math.max(right - left, 1), (height - 2 * pad) / Math.max(bottom - top, 1));
    this._fitted = true;
    this._view = {
      s,
      tx: (width - (right - left) * s) / 2 - left * s,
      ty: (height - (bottom - top) * s) / 2 - top * s,
    };
  }

  _zoom(factor, px, py) {
    if (!this._view) return;
    const [width, height] = this._size();
    const cx = px === undefined ? width / 2 : px;
    const cy = py === undefined ? height / 2 : py;
    const s = Math.min(Math.max(this._view.s * factor, 4), 600);
    const k = s / this._view.s;
    this._view = { s, tx: cx - (cx - this._view.tx) * k, ty: cy - (cy - this._view.ty) * k };
    this._fitted = false;
    this._draw();
  }

  /** The plan's coordinates (meters) under a place on the screen. */
  _meters(clientX, clientY) {
    const box = this._svg.getBoundingClientRect();
    const view = this._view;
    return [(clientX - box.left - view.tx) / view.s, (clientY - box.top - view.ty) / view.s];
  }

  _over(clientX, clientY) {
    const box = this._svg.getBoundingClientRect();
    return clientX >= box.left && clientX <= box.right && clientY >= box.top && clientY <= box.bottom;
  }

  // --- dragging ---------------------------------------------------------------------

  _down(ev) {
    if (ev.button !== undefined && ev.button !== 0) return;
    if (!this._view || this._busy) return;
    const can = this._admin && !this._align;
    const proxy = can ? ev.target.closest("[data-proxy]") : null;
    const device = can && !proxy ? ev.target.closest("[data-device]") : null;
    const start = { cx: ev.clientX, cy: ev.clientY, moved: false };
    const [mx, my] = this._meters(ev.clientX, ev.clientY);
    if (proxy || device) {
      // what is dragged keeps its place under the pointer: it does not jump to the pointer's tip
      const hit = proxy || device;
      const at = [Number(hit.dataset.x), Number(hit.dataset.y)];
      const address = proxy ? proxy.dataset.proxy : device.dataset.device;
      this._selected = address;
      this._drag = { kind: proxy ? "proxy" : "device", address, x: at[0], y: at[1], gx: at[0] - mx, gy: at[1] - my, ...start };
    } else if (this._align && this._admin && this._here_ && this._here_.walls) {
      this._drag = { kind: "floor", dx: 0, dy: 0, ...start };
    } else {
      this._drag = { kind: "pan", tx: this._view.tx, ty: this._view.ty, ...start };
    }
    this._svg.setPointerCapture(ev.pointerId);
    this._svg.classList.add("dragging");
    this._drawAll();
  }

  _downInList(ev) {
    const item = ev.target.closest("li.can[data-proxy], li.can[data-device]");
    if (!item || ev.target.closest("input, button") || this._busy || !this._view) return;
    const address = item.dataset.proxy || item.dataset.device;
    this._selected = address;
    this._drag = { kind: item.dataset.proxy ? "proxy" : "device", address, x: null, y: null, gx: 0, gy: 0, list: true };
    Object.assign(this._drag, { cx: ev.clientX, cy: ev.clientY, moved: false });
    item.setPointerCapture(ev.pointerId);
    this._draw();
  }

  _move(ev) {
    const drag = this._drag;
    if (!drag) return;
    if (!drag.moved && Math.hypot(ev.clientX - drag.cx, ev.clientY - drag.cy) < CLICK_PX) return;
    drag.moved = true;
    if (drag.kind === "pan") {
      this._view = { s: this._view.s, tx: drag.tx + ev.clientX - drag.cx, ty: drag.ty + ev.clientY - drag.cy };
      this._fitted = false;
    } else if (drag.kind === "floor") {
      drag.dx = round2((ev.clientX - drag.cx) / this._view.s);
      drag.dy = round2((ev.clientY - drag.cy) / this._view.s);
    } else if (drag.list && !this._over(ev.clientX, ev.clientY)) {
      drag.x = drag.y = null; // from the list and not over the plan yet
    } else {
      const [mx, my] = this._meters(ev.clientX, ev.clientY);
      drag.x = round2(mx + drag.gx);
      drag.y = round2(my + drag.gy);
    }
    if (!this._frame) {
      this._frame = requestAnimationFrame(() => {
        this._frame = 0;
        this._draw();
      });
    }
  }

  _up() {
    const drag = this._drag;
    if (!drag) return;
    this._svg.classList.remove("dragging");
    if (!drag.moved || drag.kind === "pan" || ((drag.kind === "proxy" || drag.kind === "device") && drag.x === null)) {
      this._drag = null; // a click only picks it; let go outside the plan, nothing happens
      return this._drawAll();
    }
    if (drag.kind === "floor") {
      const was = this._here_.offset || [0, 0];
      this._place({ offsets: { [this._floor]: [round3(was[0] + drag.dx), round3(was[1] + drag.dy)] } });
    } else if (drag.kind === "proxy") {
      this._place({ pins: { [drag.address]: [drag.x, drag.y] } });
    } else if (this._data.devices.some((device) => device.address === drag.address && device.placed)) {
      this._place({ devices: { [drag.address]: [drag.x, drag.y, this._floor] } }); // a fixed device, moved
    } else {
      // a device put down on the plan: the list asks whether it stays there or is only there now
      this._pending = { address: drag.address, x: drag.x, y: drag.y, floor: this._floor };
      this._drag = null;
      this._drawAll();
    }
  }

  _cancel() {
    this._drag = null;
    if (this._svg) this._svg.classList.remove("dragging");
    this._drawAll();
  }

  // --- drawing ------------------------------------------------------------------------

  _drawAll() {
    this._drawTabs();
    this._draw();
    if (!this._drag || !this._drag.list) this._drawSide(); // the list item being dragged must stay in the page
  }

  _drawTabs() {
    this._tabs.innerHTML = this._floors
      .map((floor) => `<button data-floor="${esc(floor.floor_id)}" class="${floor.floor_id === this._floor ? "on" : ""}">${esc(floor.name)}</button>`)
      .join("");
    this._alignButton.hidden = !(this._admin && this._other);
    this._alignButton.classList.toggle("on", this._align);
    this._unitButton.textContent = this._units.name === "m" ? "Meters" : "Feet";
  }

  /** The grid, true to the plan's scale: a line every meter or foot (fewer when zoomed out), finer ones between. */
  _grid(view, width, height) {
    const unit = this._units;
    const one = view.s / unit.per; // pixels in one meter or foot
    const step = [0.5, 1, 2, 5, 10, 20, 50, 100].find((size) => size * one >= 44) || 200;
    const parts = [0.5, 5, 50].includes(step) ? 5 : 2;
    const fine = step / parts;
    const lines = [];
    const marks = [];
    const number = (value) => String(Math.round(value * 10) / 10);
    for (let k = Math.ceil(-view.tx / one / fine); k * fine * one + view.tx <= width; k++) {
      const at = (k * fine * one + view.tx).toFixed(1);
      const whole = k % parts === 0;
      lines.push(`<line class="grid${whole ? (k === 0 ? " zero" : "") : " minor"}" x1="${at}" y1="0" x2="${at}" y2="${height}"/>`);
      if (whole && Number(at) > RULER_LEFT) marks.push(`<text class="tick" x="${Number(at) + 3}" y="13">${number(k * fine)}</text>`);
    }
    for (let k = Math.ceil(-view.ty / one / fine); k * fine * one + view.ty <= height; k++) {
      const at = (k * fine * one + view.ty).toFixed(1);
      const whole = k % parts === 0;
      lines.push(`<line class="grid${whole ? (k === 0 ? " zero" : "") : " minor"}" x1="0" y1="${at}" x2="${width}" y2="${at}"/>`);
      if (whole && Number(at) > RULER_TOP + 10) marks.push(`<text class="tick" x="4" y="${Number(at) - 3}">${number(k * fine)}</text>`);
    }
    // rulers along the top and the left, over everything else, and a bar that is exactly one step long
    const length = step * one;
    const bar = [12 + RULER_LEFT, height - 18];
    const rulers =
      `<rect class="ruler" width="${width}" height="${RULER_TOP}"/><rect class="ruler" y="${RULER_TOP}" width="${RULER_LEFT}" height="${height}"/>` +
      `<line class="edge" x1="0" y1="${RULER_TOP}" x2="${width}" y2="${RULER_TOP}"/><line class="edge" x1="${RULER_LEFT}" y1="0" x2="${RULER_LEFT}" y2="${height}"/>` +
      `<text class="tick unit" x="4" y="13">${unit.name}</text>${marks.join("")}` +
      `<rect class="barback" x="${bar[0] - 8}" y="${bar[1] - 18}" width="${(length + 16).toFixed(1)}" height="30" rx="6"/>` +
      `<path class="bar" d="M${bar[0]},${bar[1] - 5}v5h${length.toFixed(1)}v-5"/>` +
      `<text class="bartext" x="${(bar[0] + length / 2).toFixed(1)}" y="${bar[1] - 7}" text-anchor="middle">${number(step)} ${unit.name}</text>`;
    return { lines: lines.join(""), rulers };
  }

  _draw() {
    const view = this._view;
    const [width, height] = this._size();
    if (!view || !width || !this._data) {
      this._svg.innerHTML = "";
      return;
    }
    const drag = this._drag;
    const shift = this._shift;
    const px = (x, y) => [x * view.s + view.tx, y * view.s + view.ty];
    const shifted = (x, y) => px(x + shift[0], y + shift[1]);
    const out = [`<rect class="bg" width="${width}" height="${height}"/>`];
    const here = this._here_;
    const can = this._admin && !this._align;

    // the floor of each room first, so the grid shows through
    if (here && here.walls) {
      out.push('<g class="room">');
      for (const room of here.walls.rooms) {
        out.push(`<polygon points="${room.outline.map(([x, y]) => shifted(x, y).map((v) => v.toFixed(1)).join(",")).join(" ")}"/>`);
      }
      out.push("</g>");
    }
    const grid = this._grid(view, width, height);
    out.push(grid.lines);

    // while floors are lined up: the other floor's rooms, in outline
    const other = this._align ? this._other : null;
    if (other) {
      for (const room of other.walls.rooms) {
        out.push(`<polygon class="ghost" points="${room.outline.map(([x, y]) => px(x, y).map((v) => v.toFixed(1)).join(",")).join(" ")}"/>`);
        const [lx, ly] = px(room.label[0], room.label[1]);
        out.push(`<text class="ghostname" x="${lx.toFixed(1)}" y="${(ly + 18).toFixed(1)}">${esc(room.name)} (${esc(other.name)})</text>`);
      }
    }

    if (here && here.walls) {
      const walls = here.walls;
      const thickest = Math.max(0.1, ...walls.walls.map((wall) => wall[4])) * view.s;
      out.push('<g class="wall">');
      for (const [x1, y1, x2, y2, thickness] of walls.walls) {
        const [ax, ay] = shifted(x1, y1);
        const [bx, by] = shifted(x2, y2);
        out.push(`<line x1="${ax.toFixed(1)}" y1="${ay.toFixed(1)}" x2="${bx.toFixed(1)}" y2="${by.toFixed(1)}" stroke-width="${Math.max(thickness * view.s, 2).toFixed(1)}"/>`);
      }
      out.push("</g>");
      for (const opening of walls.openings) {
        const [ax, ay] = shifted(opening.line[0], opening.line[1]);
        const [bx, by] = shifted(opening.line[2], opening.line[3]);
        const line = `x1="${ax.toFixed(1)}" y1="${ay.toFixed(1)}" x2="${bx.toFixed(1)}" y2="${by.toFixed(1)}"`;
        out.push(`<line class="gap" ${line} stroke-width="${(Math.max(thickest, 2) + 1.5).toFixed(1)}"/>`);
        if (opening.kind === "window") out.push(`<line class="pane" ${line} stroke-width="${Math.max(thickest / 3, 1.5).toFixed(1)}"/>`);
      }
      for (const room of walls.rooms) {
        // a proxy with the room's name standing in it is the room's name already
        const named = this._data.proxies.some((proxy) => {
          const at = this._mine(proxy) && proxy.area === (room.area || room.name) ? this._at(proxy) : null;
          return at && inside(at[0] - shift[0], at[1] - shift[1], room.outline);
        });
        if (named) continue;
        const [lx, ly] = shifted(room.label[0], room.label[1]);
        out.push(`<text class="roomname" x="${lx.toFixed(1)}" y="${(ly + 4).toFixed(1)}">${esc(room.name)}</text>`);
      }
    }

    // spots where a device was "here now": a small target
    for (const spot of this._data.spots || []) {
      if (spot.floor_id !== this._floor) continue;
      const [sx, sy] = shifted(spot.x, spot.y);
      const lacks = this._lacks(spot); // such a spot is drawn dashed
      out.push(
        `<g class="spot${lacks ? " lacks" : ""}"><title>${esc(spot.name)} was here: ${spot.proxies} ${spot.proxies === 1 ? "proxy" : "proxies"} heard it${lacks ? `. ${esc(lacks)}` : ""}</title>` +
          `<circle cx="${sx.toFixed(1)}" cy="${sy.toFixed(1)}" r="5"/><path d="M${(sx - 8).toFixed(1)},${sy.toFixed(1)}h16M${sx.toFixed(1)},${(sy - 8).toFixed(1)}v16"/></g>`,
      );
    }
    const listening = this._data.here;
    if (listening && listening.floor_id === this._floor) {
      const [sx, sy] = px(listening.x, listening.y);
      out.push(
        `<circle class="listen" cx="${sx.toFixed(1)}" cy="${sy.toFixed(1)}" r="16"/>` +
          `<text class="label" x="${sx.toFixed(1)}" y="${(sy + 32).toFixed(1)}">${esc(listening.name)}: ${this._clock(listening.seconds_left)}</text>`,
      );
    }

    // devices: a dot inside a circle where Bermuda works one out to be, a diamond where one was put
    let dragged = null;
    const gem = (x, y, color, solid) =>
      `<rect x="${(x - 6).toFixed(1)}" y="${(y - 6).toFixed(1)}" width="12" height="12" transform="rotate(45 ${x.toFixed(1)} ${y.toFixed(1)})" ` +
      `fill="${solid ? color : "var(--card-background-color, #fff)"}" stroke="${color}" stroke-width="2.5"/>`;
    const group = (device, at, body) =>
      `<g class="device${can ? " can" : ""}${this._selected === device.address ? " sel" : ""}" data-device="${esc(device.address)}" data-x="${at[0]}" data-y="${at[1]}">${body}</g>`;
    for (const device of this._data.devices) {
      // A device in a room on no floor (a workshop, the patio) is drawn on every floor, as such a proxy is.
      if (device.floor_id && device.floor_id !== this._floor) continue;
      const color = COLORS[device.slot % COLORS.length];
      const moving = drag && drag.kind === "device" && drag.address === device.address && drag.moved && drag.x !== null;
      const dot = (x, y, error) =>
        `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${Math.max(error * view.s, 6).toFixed(1)}" fill="${color}" fill-opacity="0.08" stroke="${color}" stroke-opacity="0.5"/>` +
        `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="5" fill="${color}"/>`;
      if (device.placed) {
        const at = moving ? [drag.x, drag.y] : [device.x + shift[0], device.y + shift[1]];
        const [x, y] = px(at[0], at[1]);
        let body = "";
        if (device.estimate) {
          // where Bermuda works it out to be, joined to where it really is: how far off the map is here
          const [ex, ey] = px(device.estimate.x, device.estimate.y);
          body += `<circle cx="${ex.toFixed(1)}" cy="${ey.toFixed(1)}" r="3.5" fill="${color}" fill-opacity="0.7"/><line class="off" stroke="${color}" x1="${x.toFixed(1)}" y1="${y.toFixed(1)}" x2="${ex.toFixed(1)}" y2="${ey.toFixed(1)}"/>`;
        }
        body += `<circle class="hit" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="16"/>${gem(x, y, color, true)}<text class="label" x="${x.toFixed(1)}" y="${(y + 24).toFixed(1)}">${esc(device.name)}</text>`;
        out.push(group(device, at, body));
        if (moving) dragged = { at, x, y };
      } else {
        const [x, y] = px(device.x, device.y);
        out.push(group(device, [device.x, device.y], `<circle class="hit" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="14"/>${dot(x, y, device.error)}<text class="label" x="${x.toFixed(1)}" y="${(y - 10).toFixed(1)}">${esc(device.name)}</text>`));
      }
    }
    // a device on its way to a place, or put down and waiting for its answer: a hollow diamond
    const coming = [];
    if (drag && drag.kind === "device" && drag.moved && drag.x !== null && !this._data.devices.some((d) => d.address === drag.address && d.placed && d.floor_id === this._floor)) {
      coming.push({ address: drag.address, x: drag.x, y: drag.y, moving: true });
    }
    if (this._pending && this._pending.floor === this._floor) coming.push(this._pending);
    for (const one of coming) {
      const tracked = this._tracked(one.address);
      const [x, y] = px(one.x, one.y);
      out.push(`${gem(x, y, "var(--primary-color, #03a9f4)", false)}<text class="label" x="${x.toFixed(1)}" y="${(y + 24).toFixed(1)}">${esc(tracked ? tracked.name : "")}</text>`);
      if (one.moving) dragged = { at: [one.x, one.y], x, y };
    }

    // proxies: other floors' faint and fixed, this floor's own to be dragged
    const proxies = [...this._data.proxies].sort((a, b) => this._mine(a) - this._mine(b));
    for (const proxy of proxies) {
      const at = this._at(proxy);
      if (!at) continue;
      const mine = this._mine(proxy);
      const [x, y] = px(at[0], at[1]);
      const moving = drag && drag.kind === "proxy" && drag.address === proxy.address && drag.moved;
      if (moving) dragged = { at, x, y };
      const guess = !proxy.pinned && !moving;
      const classes = ["proxy", guess ? "guess" : "pinned", mine ? "" : "else", mine && can ? "can" : "", this._selected === proxy.address ? "sel" : ""];
      const name = `${proxy.area || proxy.name}${guess && here && here.walls ? "?" : ""}`;
      out.push(
        `<g class="${classes.join(" ").trim()}"${mine ? ` data-proxy="${esc(proxy.address)}" data-x="${at[0]}" data-y="${at[1]}"` : ""}>` +
          `<circle class="ring" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="17"/>` +
          `<rect class="box" x="${(x - 7).toFixed(1)}" y="${(y - 7).toFixed(1)}" width="14" height="14" rx="4"/>` +
          `<text class="label" x="${x.toFixed(1)}" y="${(y + 24).toFixed(1)}">${esc(name)}${mine ? "" : ` (${esc(proxy.floor || "")})`}</text></g>`,
      );
    }

    out.push(grid.rulers);
    // while something is dragged: lines to the rulers and its coordinates
    if (dragged) {
      out.push(
        `<line class="guide" x1="${dragged.x.toFixed(1)}" y1="0" x2="${dragged.x.toFixed(1)}" y2="${dragged.y.toFixed(1)}"/>` +
          `<line class="guide" x1="0" y1="${dragged.y.toFixed(1)}" x2="${dragged.x.toFixed(1)}" y2="${dragged.y.toFixed(1)}"/>` +
          `<text class="readout" x="${(dragged.x + 14).toFixed(1)}" y="${(dragged.y - 12).toFixed(1)}">x ${this._n(dragged.at[0])}  y ${this._n(dragged.at[1])} ${this._units.name}${this._roomAt(dragged.at[0], dragged.at[1]) ? ` · ${esc(this._roomAt(dragged.at[0], dragged.at[1]))}` : ""}</text>`,
      );
    }
    this._svg.innerHTML = out.join("");

    let tip = "";
    if (drag && drag.kind === "floor" && here) {
      const was = here.offset || [0, 0];
      tip = `${here.name} moved by x ${this._n(was[0] + drag.dx)}, y ${this._n(was[1] + drag.dy)} ${this._units.name}`;
    } else if (this._align) {
      tip = `Drag the plan until it sits right over ${other ? other.name : "the other floor"} (in outline).`;
    }
    this._tip.hidden = !tip;
    this._tip.textContent = tip;
  }

  // --- the list beside the plan ---------------------------------------------------------

  _drawSide() {
    // not while a number is being typed: the box would lose its place
    const typing = this.shadowRoot.activeElement;
    if (typing && typing.matches("input[type=number]") && this._side.contains(typing)) {
      this._sideStale = true;
      return;
    }
    this._sideStale = false;
    const html = this._sideHtml();
    if (html === this._sideWas) return; // nothing changed: a press on a button is not cut short
    this._sideWas = html;
    this._side.innerHTML = html;
  }

  _sideHtml() {
    if (!this._data) return this._error ? "" : "<p>Loading the map…</p>";
    const here = this._here_;
    if (!here) {
      return "<h2>No floors yet</h2><p>Bermuda draws a map for each floor that has a Bluetooth proxy in one of its rooms, or a scanned floor plan. Give your proxies' rooms a floor in Home Assistant, or add a scanned plan under Bermuda's Configure → Map.</p>";
    }
    const admin = this._admin;
    const unit = this._units.name;
    const out = [`<h2>${esc(here.name)}</h2>`];
    if (this._data.problem) out.push(`<p>The scanned floor plan is not shown. ${esc(this._data.problem)}</p>`);
    else if (!here.walls) out.push("<p>This floor has no scanned plan. Things can still be placed by the grid.</p>");
    if (this._saved) out.push(`<div class="card">${esc(this._saved)}</div>`);
    out.push(this._askHtml(), this._listeningHtml(), this._noticesHtml());

    if (this._align) {
      const offset = here.offset || [0, 0];
      const other = this._other;
      out.push(
        `<h3>Lining up</h3><p>Drag the plan until it sits right over ${esc(other ? other.name : "the other floor")}, drawn in outline. What was put on this floor moves with it.</p>` +
          `<p>Moved by x ${this._n(offset[0])}, y ${this._n(offset[1])} ${unit}. ${offset[0] || offset[1] ? '<button class="small" data-reset>Back to where the scan had it</button>' : ""}</p>`,
      );
    }
    const xy = (kind, address, x, y, title) =>
      `<div class="xy" data-${kind}="${esc(address)}">x <input type="number" step="0.05" value="${this._n(x)}" aria-label="x of ${esc(title)}"> y <input type="number" step="0.05" value="${this._n(y)}" aria-label="y of ${esc(title)}"> ${unit}</div>`;

    const mine = this._data.proxies.filter((proxy) => this._mine(proxy));
    out.push("<h3>Proxies on this floor</h3>");
    if (!mine.length) out.push("<p>None. A proxy is on the floor its room is on in Home Assistant.</p>");
    else if (admin && !this._align) out.push("<p>Drag a proxy onto the plan where it really is. Drag it again, or type its place, to adjust.</p>");
    out.push("<ul>");
    for (const proxy of mine) {
      const placed = proxy.x !== null && proxy.x !== undefined && this._guesses;
      const title = proxy.area ? `${proxy.area}` : proxy.name;
      const sub = proxy.area ? proxy.name : "";
      let where;
      if (proxy.pinned && admin) where = xy("xy", proxy.address, proxy.x, proxy.y, title);
      else if (proxy.pinned) where = `<div class="where">Pinned at x ${this._n(proxy.x)}, y ${this._n(proxy.y)} ${unit}</div>`;
      else {
        where = `<div class="where">${placed ? `Not pinned: Bermuda's guess is x ${this._n(proxy.x)}, y ${this._n(proxy.y)}` : admin ? "Not placed yet: drag it onto the plan" : "Not placed yet"}${proxy.floor_id ? "" : " · its room has no floor"}</div>`;
      }
      out.push(
        `<li class="proxy${admin && !this._align ? " can" : ""}${this._selected === proxy.address ? " sel" : ""}" data-proxy="${esc(proxy.address)}">` +
          `<span class="mark${proxy.pinned ? " pinned" : ""}"></span><span class="name" title="${esc(sub)}">${esc(title)}${sub ? ` <small>· ${esc(sub)}</small>` : ""}</span>` +
          (proxy.pinned && admin ? `<button class="small" data-unpin="${esc(proxy.address)}">Unpin</button>` : "<span></span>") +
          `${where}</li>`,
      );
    }
    out.push("</ul>");

    const others = this._data.proxies.filter((proxy) => !this._mine(proxy));
    if (others.length) {
      out.push('<h3>Proxies on other floors</h3><ul>');
      for (const proxy of others) {
        const known = this._floors.some((floor) => floor.floor_id === proxy.floor_id);
        out.push(
          `<li class="plain"><span>${esc(proxy.area || proxy.name)}${proxy.pinned ? "" : " <small>· not pinned</small>"}</span><span>${known ? `<button class="small" data-floor="${esc(proxy.floor_id)}">${esc(proxy.floor)}</button>` : esc(proxy.floor || "")}</span></li>`,
        );
      }
      out.push("</ul>");
    }

    out.push(this._devicesHtml(xy), this._calibrationHtml());
    out.push(
      `<h3>Good to know</h3><p>Scroll to zoom, drag the background to move the plan. The grid is true to the scan's scale; positions are measured from the plan's top-left corner.</p>` +
        (admin ? "<p>Pin every proxy, on every floor: a proxy that is not pinned is placed by guesswork, and positions are only as good as the proxies' places.</p>" : "<p>Only an administrator can move things.</p>"),
    );
    return out.join("");
  }

  /** What stands between this map and a good one, said first: proxies not pinned, a calibration not used. */
  _noticesHtml() {
    const out = [];
    const guessed = this._guessed;
    if (guessed.length) {
      const names = guessed.map((proxy) => {
        const name = esc(proxy.area || proxy.name);
        const elsewhere = proxy.floor_id && proxy.floor_id !== this._floor && this._floors.some((floor) => floor.floor_id === proxy.floor_id);
        return elsewhere ? `<b>${name}</b> <button class="small" data-floor="${esc(proxy.floor_id)}">${esc(proxy.floor)}</button>` : `<b>${name}</b>`;
      });
      out.push(
        `<div class="card warn"><p>${names.join(", ")} ${guessed.length === 1 ? "is" : "are"} not pinned. Bermuda guesses where ${guessed.length === 1 ? "it is" : "they are"} from what the proxies hear of each other` +
          ` (marked <b>?</b> on the plan), and every position leans on that guess. ${this._admin ? "Drag it to where it really is, on its own floor." : ""}</p></div>`,
      );
    }
    if (this._calHelps && !this._calOpen) {
      const cal = this._cal;
      out.push(
        `<div class="card warn"><p>Bermuda's distances to your known places are off by <b>${this._len(cal.meters_off_before)}</b> (the middle one).` +
          ` With the settings those places ask for it would be <b>${this._len(cal.meters_off_after)}</b>.</p><div class="buttons"><button class="main" data-cal>Show them</button></div></div>`,
      );
    } else if (this._calSettled && this._calMoves >= CAL_MOVES && this._cal.meters_off_after <= this._cal.meters_off_before && !this._calOpen) {
      // (settings that would make the distances worse are not pointed out, however much they differ)
      out.push(
        `<div class="card warn"><p>The known places ask for settings that differ from the ones in use, by up to <b>${this._calMoves.toFixed(0)} dB</b>.</p>` +
          '<div class="buttons"><button class="main" data-cal>Show them</button></div></div>',
      );
    }
    return out.join("");
  }

  /** A device was just put down on the plan: does it stay there, or is it only there now? */
  _askHtml() {
    const ask = this._pending;
    const tracked = ask ? this._tracked(ask.address) : null;
    if (!ask || !tracked) return "";
    const room = this._roomAt(ask.x, ask.y);
    const area = this._areaAt(ask.x, ask.y);
    const short = this._span(this._data.here_seconds || 40);
    const long = this._span(this._data.here_teach_seconds || 300);
    const teach = area
      ? `<label class="check"><input type="checkbox" data-teach ${this._teach ? "checked" : ""}> <span>With <i>It is here now</i>, also teach Bermuda ${esc(area)} from this spot. It then has to stay there for up to ${long}, not ${short}.</span></label>`
      : `<p>With <i>It is here now</i>, no room is taught from this spot: ${room ? `${esc(room)} is not one of your areas` : "it is not in a scanned room"}.</p>`;
    const lasts = area ? `${short}, or up to ${long} when it also teaches the room (the box below)` : short;
    const again = this._refreshes(ask.address, ask.x, ask.y)
      ? `<p>${esc(tracked.name)} has a spot here already. <i>It is here now</i> refreshes that spot: the proxies that hear it now replace what they heard then${area ? ", and the room is taught again from it" : ""}.</p>`
      : "";
    return (
      `<div class="card ask"><b>${esc(tracked.name)}</b> at x ${this._n(ask.x)}, y ${this._n(ask.y)} ${this._units.name}${room ? `, in ${esc(room)}` : ""}.` +
      `<p><b>It stays here</b>: it never moves (a TV, a relay, a base station). The map shows it there, and every reading of it helps to calibrate the distances.</p>` +
      `<p><b>It is here now</b>: you have just set it down on that spot (a phone). Bermuda listens to it there until a countdown ends: ${lasts}. Leave it still until then.</p>` +
      again +
      teach +
      `<div class="buttons"><button class="main" data-stay>It stays here</button><button class="main" data-here>It is here now</button><button class="small" data-cancel>Cancel</button></div></div>`
    );
  }

  /** The "it is here now" that is listening, or how the last one ended. */
  _listeningHtml() {
    const run = this._data.here;
    const done = this._data.here_done;
    const teaching = (state) => {
      const training = state.training;
      if (!training) return state.room ? "" : "<p>The spot is not in a scanned room that is a Home Assistant area, so no room is taught.</p>";
      if (training.training) return `<p>Teaching ${esc(state.room)}: ${training.samples} of ${training.samples_wanted} samples. It ends as soon as it has them all.</p>`;
      const last = training.last_result;
      if (!last) return "";
      return last.kept ? `<p>${esc(state.room)} was taught from this spot (${last.samples} samples).</p>` : `<p>Too few samples to teach ${esc(state.room)} from this spot.</p>`;
    };
    if (run) {
      const taught = run.training && run.training.training;
      const clock = `${this._clock(run.seconds_left)} left`;
      const left = !taught ? clock : run.seconds_left > 0 ? `up to ${clock}` : "nearly done";
      // Once a spot's worth has been heard, stopping keeps the spot and only gives up the room.
      const spotHeard = run.seconds - run.seconds_left >= (this._data.here_seconds || 40);
      const stop = taught && spotHeard ? `Stop (keeps the spot, not ${esc(run.room)})` : "Stop";
      return (
        `<div class="card ask"><b>Listening to ${esc(run.name)}</b> where you put it: ${left}. Leave it still.${run.refresh ? " This refreshes the spot it has there." : ""}` +
        `<progress max="${run.seconds}" value="${run.seconds - run.seconds_left}"></progress>` +
        `<p>${run.proxies} ${run.proxies === 1 ? "proxy hears" : "proxies hear"} it so far.</p>${teaching(run)}` +
        (this._admin ? `<div class="buttons"><button class="small" data-stop>${stop}</button></div>` : "") +
        "</div>"
      );
    }
    if (done) {
      const kept = done.kept
        ? `<b>${esc(done.name)}</b>: spot ${done.refresh ? "refreshed" : "kept"}, heard by ${done.proxies} ${done.proxies === 1 ? "proxy" : "proxies"}.`
        : `<b>${esc(done.name)}</b>: no proxy heard it often enough, so nothing was kept. Is it awake and sending?`;
      return `<div class="card">${kept}${teaching(done)}</div>`;
    }
    return "";
  }

  _devicesHtml(xy) {
    const admin = this._admin;
    const can = admin && !this._align;
    const tracked = this._data.tracked || [];
    const located = new Map(this._data.devices.map((device) => [device.address, device]));
    const out = [];

    const fixed = this._data.devices.filter((device) => device.placed && (device.floor_id === this._floor || !device.floor_id));
    if (fixed.length) {
      out.push("<h3>Fixed in place on this floor</h3><ul>");
      for (const device of fixed) {
        const color = COLORS[device.slot % COLORS.length];
        const off = device.estimate ? Math.hypot(device.estimate.x - device.x, device.estimate.y - device.y) : null;
        const here = this._here_;
        const room = here && here.walls ? (this._roomAt(device.x, device.y) ? `In ${esc(this._roomAt(device.x, device.y))} · ` : "Outside the scanned rooms · ") : "";
        out.push(
          `<li class="device${can ? " can" : ""}${this._selected === device.address ? " sel" : ""}" data-device="${esc(device.address)}">` +
            `<span class="gem" style="background:${color};border-color:${color}"></span><span class="name">${esc(device.name)}</span>` +
            (admin ? `<button class="small" data-lift="${esc(device.address)}">Take off</button>` : "<span></span>") +
            (admin ? xy("dxy", device.address, device.x, device.y, device.name) : `<div class="where">At x ${this._n(device.x)}, y ${this._n(device.y)} ${this._units.name}</div>`) +
            `<div class="where">${room}${off === null ? "Bermuda has no position for it yet" : `Bermuda works it out ${this._len(off)} from here`}</div></li>`,
        );
      }
      out.push("</ul>");
    }

    const loose = tracked.filter((device) => !device.placed);
    out.push("<h3>Devices</h3>");
    if (!tracked.length) out.push("<p>Bermuda tracks no devices yet (Configure → Devices).</p>");
    else if (can) out.push("<p>Drag a device onto the plan where it really is: one that never moves, or one you have just set down. Its known place calibrates the distances.</p>");
    out.push("<ul>");
    for (const device of loose) {
      const fix = located.get(device.address);
      const here = fix && fix.floor_id === this._floor;
      const color = fix ? COLORS[fix.slot % COLORS.length] : "#999";
      // drawn inside its room: say so when the distances alone would have put it somewhere else
      const kept = here && fix.outside ? `. Kept in ${esc(fix.area || "its room")}: its distances alone put it ${this._len(fix.outside)} outside` : "";
      const where = here ? `Bermuda has it here, within ${this._len(fix.error)}${kept}` : fix ? "Located on another floor" : device.area ? `In ${esc(device.area)}, no position yet` : "No position yet";
      out.push(
        `<li class="device${can ? " can" : ""}${this._selected === device.address ? " sel" : ""}" data-device="${esc(device.address)}">` +
          `<span class="dot" style="background:${color}"></span><span class="name">${esc(device.name)}</span><span></span><div class="where">${where}</div></li>`,
      );
    }
    out.push("</ul>");

    const spots = this._spots("floor");
    const elsewhere = this._spots("all").length - spots.length;
    if (spots.length || (admin && elsewhere)) {
      out.push("<h3>Spots on this floor</h3>");
      if (admin && !this._forgetOpen) out.push('<p><button class="small" data-forget-open>Forget spots…</button></p>');
      else if (admin) {
        const choice = (which, label) => (this._spots(which).length ? `<button class="small" data-forget-many="${which}">${label} (${this._spots(which).length})</button>` : "");
        out.push(
          `<div class="card"><b>Forget spots</b><p>What a spot taught its room is forgotten with it. Which ones?</p><div class="buttons">` +
            `${choice("floor", "On this floor")}${choice("all", "All of them")}${choice("lacking", "Missing a proxy")}<button class="small" data-forget-close>Cancel</button></div></div>`,
        );
      }
      if (!spots.length) out.push(`<p>None on this floor; ${elsewhere} on ${elsewhere === 1 ? "another floor" : "other floors"}.</p>`);
      out.push("<ul>");
      for (const spot of spots) {
        const lacks = this._lacks(spot);
        const heard = lacks ? `<span title="${esc(lacks)}">heard by ${spot.counted} of ${spot.of}</span>` : `${spot.proxies} ${spot.proxies === 1 ? "proxy" : "proxies"}`;
        out.push(
          `<li class="plain"><span>${esc(spot.name)} at x ${this._n(spot.x)}, y ${this._n(spot.y)}</span><span>${heard}` +
            (admin ? ` <button class="small" data-forget="${esc(spot.id)}" title="Forget this spot, and what it taught its room">×</button>` : "") +
            "</span></li>",
        );
      }
      out.push("</ul>");
    }
    return out.join("");
  }

  /** One line about the pinned proxies whose hearing has no correction yet ("": each of them has one). */
  _uncorrectedHtml() {
    const without = this._data.proxies.filter((proxy) => proxy.pinned && !proxy.corrected);
    if (!without.length) return "";
    // the ones the known places already have a correction for get it as soon as it is used
    const proposed = new Set(((this._cal && this._cal.proxies) || []).map((proxy) => proxy.address));
    const names = (list) => list.map((proxy) => `<b>${esc(proxy.area || proxy.name)}</b>`).join(", ");
    const waiting = without.filter((proxy) => !proposed.has(proxy.address));
    const ready = without.filter((proxy) => proposed.has(proxy.address));
    const parts = [];
    if (waiting.length) {
      parts.push(`${names(waiting)} ${waiting.length === 1 ? "needs known places that it hears" : "need known places that they hear"} (a spot, or a device that stays), and then <i>Use these settings</i>.`);
    }
    if (ready.length) parts.push(`${names(ready)} ${ready.length === 1 ? "gets one" : "get one each"} with <i>Use these settings</i>.`);
    return `<p class="fine">No correction yet for ${without.length === 1 ? "one pinned proxy" : `${without.length} pinned proxies`}: ${parts.join(" ")}</p>`;
  }

  /** What the devices at known places say about the distance settings. */
  _calibrationHtml() {
    const out = ['<h3 id="cal">Distances from known places</h3>'];
    const count = this._data.readings || 0;
    if (!count) {
      out.push("<p>Nothing to go on yet. Once a proxy is pinned, every device put down at a known place gives Bermuda a real distance to compare its own with.</p>");
      return out.join("");
    }
    out.push(`<p>${count} ${count === 1 ? "pair" : "pairs"} of a device at a known place and a pinned proxy that hears it.</p>`);
    const cal = this._cal;
    if (!this._calOpen || !cal) {
      out.push(this._uncorrectedHtml(), '<button class="small" data-cal>What do they say?</button>');
      return out.join("");
    }
    const rate = cal.attenuation;
    const row = (name, now, then, suffix) => `<tr><td>${esc(name)}</td><td class="n">${now}</td><td class="n">${now === then ? "same" : `→ ${then}`}${suffix}</td></tr>`;
    out.push(
      '<div class="card"><table>' +
        (rate.fitted ? row("Fade rate", rate.now.toFixed(2), rate.then.toFixed(2), "") : `<tr><td>Fade rate</td><td class="n">${rate.now.toFixed(2)}</td><td class="n">stays</td></tr>`) +
        "</table>" +
        (rate.fitted ? "" : '<p class="fine">The known places are too alike in distance (or disagree too much) to tell the fade rate. Spots near a proxy and far from it settle it.</p>') +
        `<table><tr><th>Proxy hears</th><th class="n">now</th><th class="n">then</th></tr>${cal.proxies.map((p) => row(p.name, signed(p.now), signed(p.then), " dB")).join("")}</table>` +
        (cal.thin && cal.thin.length ? `<p class="fine">Needs more known places: ${cal.thin.map(esc).join(", ")}. A proxy heard at fewer than three keeps the correction it has.</p>` : "") +
        (cal.proxies.some((p) => Math.abs(p.then - p.now) >= 10)
          ? '<p class="fine">A change of 10 dB or more is a lot. Either that proxy really hears much better or worse than the others (one boxed in behind metal does), or a proxy or a device is not where the map has it. Worth a look before using these.</p>'
          : "") +
        `<table><tr><th>Strength at 1 m</th><th class="n">now</th><th class="n">then</th></tr>${cal.devices.map((d) => row(d.name, d.now.toFixed(0), d.then.toFixed(0), " dBm")).join("")}</table>` +
        `<p>Bermuda's distances to these known places are off by <b>${this._len(cal.meters_off_before)}</b> now and would be off by <b>${this._len(cal.meters_off_after)}</b> (the middle one of each).</p>` +
        `<table><tr><th>Device to proxy</th><th class="n">real</th><th class="n">now</th><th class="n">then</th></tr>` +
        cal.rows.map((r) => `<tr><td>${esc(r.device)} to ${esc(r.proxy)}</td><td class="n">${this._n(r.meters)}</td><td class="n">${this._n(r.before)}</td><td class="n">${this._n(r.after)}</td></tr>`).join("") +
        `</table><p class="fine">Distances in ${this._units.name}. Walls between a device and a proxy make it look further away than it is; no setting can take that out, which is why some stay off.</p>` +
        this._uncorrectedHtml() +
        (this._admin ? '<div class="buttons"><button class="main" data-cal-use>Use these settings</button><button class="small" data-cal-close>Close</button></div><p class="fine">Saving them starts Bermuda again, which takes a few seconds.</p>' : '<div class="buttons"><button class="small" data-cal-close>Close</button></div>') +
        "</div>",
    );
    return out.join("");
  }
}

if (!customElements.get(TAG)) customElements.define(TAG, BermudaMapPanel);
