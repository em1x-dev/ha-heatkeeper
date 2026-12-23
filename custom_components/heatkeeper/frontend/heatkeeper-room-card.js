/*
 * HeatKeeper room card.
 *
 * type: custom:heatkeeper-room-card
 * entity: sensor.heatkeeper_<room>_zone_status
 * name: optional override
 * show_temperature / show_humidity / show_presence: optional, default false
 *
 * Tap opens the room details, hold toggles the warm-up.
 */

const STRINGS = {
  en: {
    entity: "Room (HeatKeeper status sensor)",
    name: "Name (optional)",
    show_temperature: "Show temperature",
    show_humidity: "Show humidity",
    show_presence: "Show presence switch",
    hold_hint: "Hold to toggle warm-up",
    missing: "Entity not found",
    home: "Home",
    away: "Away",
  },
  uk: {
    entity: "Кімната (сенсор стану HeatKeeper)",
    name: "Назва (необовʼязково)",
    show_temperature: "Показувати температуру",
    show_humidity: "Показувати вологість",
    show_presence: "Показувати перемикач присутності",
    hold_hint: "Утримуйте, щоб увімкнути або вимкнути прогрів",
    missing: "Сутність не знайдено",
    home: "Вдома",
    away: "Нікого",
  },
};

const HOLD_MS = 500;

function lang(hass) {
  const code = (hass && (hass.locale?.language || hass.language)) || "en";
  return STRINGS[code.split("-")[0]] ? code.split("-")[0] : "en";
}

function t(hass, key) {
  return STRINGS[lang(hass)][key] ?? STRINGS.en[key] ?? key;
}

function isZoneSensor(state) {
  return (
    state &&
    state.entity_id.startsWith("sensor.") &&
    state.attributes &&
    "boost_entity" in state.attributes
  );
}

const STATUS_STYLE = {
  heating: { color: "var(--state-climate-heat-color, #ff8100)", icon: "mdi:radiator" },
  boost: { color: "var(--state-climate-heat-color, #ff8100)", icon: "mdi:fire" },
  scheduled: { color: "var(--warning-color, #ffa600)", icon: "mdi:clock-outline" },
  queued: { color: "var(--warning-color, #ffa600)", icon: "mdi:timer-sand" },
  blocked: { color: "var(--error-color, #db4437)", icon: "mdi:power-plug-off" },
  no_sensor: { color: "var(--error-color, #db4437)", icon: "mdi:thermometer-off" },
  no_heater: { color: "var(--error-color, #db4437)", icon: "mdi:power-plug-off-outline" },
  disabled: { color: "var(--disabled-color, #bdbdbd)", icon: "mdi:radiator-off" },
  manual_off: { color: "var(--warning-color, #ffa600)", icon: "mdi:radiator-off" },
  paused: { color: "var(--warning-color, #ffa600)", icon: "mdi:pause" },
  off: { color: "var(--disabled-color, #bdbdbd)", icon: "mdi:radiator-off" },
  day_off: { color: "var(--disabled-color, #bdbdbd)", icon: "mdi:radiator-disabled" },
  idle: { color: "var(--state-inactive-color, #7c8a95)", icon: "mdi:radiator" },
};

class HeatKeeperRoomCard extends HTMLElement {
  static getConfigForm() {
    return {
      schema: [
        {
          name: "entity",
          required: true,
          selector: {
            entity: {
              filter: { integration: "heatkeeper", domain: "sensor", device_class: "enum" },
            },
          },
        },
        { name: "name", selector: { text: {} } },
        { name: "show_temperature", selector: { boolean: {} } },
        { name: "show_humidity", selector: { boolean: {} } },
        { name: "show_presence", selector: { boolean: {} } },
      ],
      computeLabel: (schema, _data, hass) => t(hass, schema.name),
    };
  }

  static getStubConfig(hass) {
    const zone = Object.values(hass.states).find(
      (s) => isZoneSensor(s) && s.entity_id.startsWith("sensor.heatkeeper_")
    );
    return { entity: zone ? zone.entity_id : "" };
  }

  setConfig(config) {
    if (!config || !config.entity) {
      throw new Error("entity is required");
    }
    this._config = { ...config };
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  getCardSize() {
    return this._config && (this._config.show_temperature || this._config.show_humidity) ? 2 : 1;
  }

  getGridOptions() {
    return { columns: 6, rows: this.getCardSize() };
  }

  connectedCallback() {
    this._render();
  }

  _build() {
    const root = this.attachShadow({ mode: "open" });
    root.innerHTML = `
      <style>
        ha-card { height: 100%; box-sizing: border-box; padding: 10px 12px;
          cursor: pointer; user-select: none; -webkit-user-select: none;
          display: flex; flex-direction: column; justify-content: center; gap: 8px; }
        .row { display: flex; align-items: center; gap: 12px; min-width: 0; }
        .icon { flex: none; width: 36px; height: 36px; border-radius: 50%;
          display: flex; align-items: center; justify-content: center; position: relative; }
        .icon::before { content: ""; position: absolute; inset: 0; border-radius: 50%;
          background: currentColor; opacity: 0.2; }
        .icon.active ha-icon { animation: pulse 2s ease-in-out infinite; }
        @keyframes pulse { 50% { opacity: 0.55; } }
        .text { flex: 1; min-width: 0; }
        .name { font-weight: 500; font-size: 14px; line-height: 20px;
          white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .status { font-size: 12px; line-height: 16px; color: var(--secondary-text-color);
          display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
          overflow: hidden; }
        .chip { flex: none; display: flex; align-items: center; gap: 4px; padding: 4px 8px;
          border-radius: 16px; font-size: 12px; background: var(--secondary-background-color);
          color: var(--primary-text-color); }
        .chip.on { color: var(--state-active-color, var(--primary-color)); }
        .chip ha-icon { --mdc-icon-size: 16px; }
        .metrics { display: flex; gap: 16px; padding-left: 48px; font-size: 13px;
          color: var(--secondary-text-color); }
        .metrics span { display: flex; align-items: center; gap: 4px; }
        .metrics ha-icon { --mdc-icon-size: 16px; }
        .hidden { display: none !important; }
        .warning { color: var(--error-color); padding: 8px; }
      </style>
      <ha-card>
        <div class="row">
          <div class="icon"><ha-icon></ha-icon></div>
          <div class="text"><div class="name"></div><div class="status"></div></div>
          <div class="chip presence"><ha-icon></ha-icon><span></span></div>
        </div>
        <div class="metrics">
          <span class="temp"><ha-icon icon="mdi:thermometer"></ha-icon><b></b></span>
          <span class="hum"><ha-icon icon="mdi:water-percent"></ha-icon><b></b></span>
        </div>
      </ha-card>`;
    const card = root.querySelector("ha-card");
    card.addEventListener("pointerdown", (ev) => this._down(ev));
    card.addEventListener("pointerup", () => this._up());
    card.addEventListener("pointerleave", () => this._cancelHold());
    card.addEventListener("pointercancel", () => this._cancelHold());
    card.addEventListener("contextmenu", (ev) => ev.preventDefault());
    root.querySelector(".presence").addEventListener("pointerdown", (ev) => ev.stopPropagation());
    root.querySelector(".presence").addEventListener("pointerup", (ev) => {
      ev.stopPropagation();
      this._togglePresence();
    });
    this._els = {
      card,
      icon: root.querySelector(".icon"),
      iconEl: root.querySelector(".icon ha-icon"),
      name: root.querySelector(".name"),
      status: root.querySelector(".status"),
      presence: root.querySelector(".presence"),
      presenceIcon: root.querySelector(".presence ha-icon"),
      presenceText: root.querySelector(".presence span"),
      metrics: root.querySelector(".metrics"),
      temp: root.querySelector(".temp"),
      tempVal: root.querySelector(".temp b"),
      hum: root.querySelector(".hum"),
      humVal: root.querySelector(".hum b"),
    };
  }

  _down(ev) {
    if (ev.button !== undefined && ev.button !== 0) return;
    this._held = false;
    this._holdTimer = setTimeout(() => {
      this._held = true;
      this._toggleBoost();
    }, HOLD_MS);
  }

  _up() {
    const wasHeld = this._held;
    this._cancelHold();
    if (!wasHeld) this._moreInfo();
  }

  _cancelHold() {
    clearTimeout(this._holdTimer);
    this._holdTimer = undefined;
    this._held = false;
  }

  _moreInfo() {
    this.dispatchEvent(
      new CustomEvent("hass-more-info", {
        bubbles: true,
        composed: true,
        detail: { entityId: this._config.entity },
      })
    );
  }

  _toggleBoost() {
    const state = this._hass?.states[this._config.entity];
    const boost = state?.attributes.boost_entity;
    if (!boost) return;
    if (navigator.vibrate) navigator.vibrate(50);
    this._hass.callService("switch", "toggle", { entity_id: boost });
  }

  _togglePresence() {
    const state = this._hass?.states[this._config.entity];
    const presence = state?.attributes.presence_entity;
    if (presence) this._hass.callService("switch", "toggle", { entity_id: presence });
  }

  _format(stateObj, fallback) {
    try {
      return this._hass.formatEntityState(stateObj);
    } catch (_err) {
      return fallback;
    }
  }

  _render() {
    if (!this._config || !this._hass) return;
    if (!this.shadowRoot) this._build();
    const hass = this._hass;
    const cfg = this._config;
    const els = this._els;
    const state = hass.states[cfg.entity];

    if (!isZoneSensor(state)) {
      els.name.textContent = cfg.name || cfg.entity;
      els.status.textContent = t(hass, "missing");
      els.presence.classList.add("hidden");
      els.metrics.classList.add("hidden");
      return;
    }

    const a = state.attributes;
    const style = STATUS_STYLE[state.state] || STATUS_STYLE.idle;
    els.icon.style.color = style.color;
    els.iconEl.setAttribute("icon", style.icon);
    els.icon.classList.toggle("active", state.state === "heating" || state.state === "boost");
    els.name.textContent = cfg.name || a.zone_name || a.friendly_name;
    let status = this._format(state, state.state);
    if (a.target_temperature !== null && a.target_temperature !== undefined) {
      status += ` · ${Number(a.target_temperature).toFixed(1)}°`;
    }
    els.status.textContent = status;
    els.card.title = t(hass, "hold_hint");

    const presence = a.presence_entity ? hass.states[a.presence_entity] : undefined;
    const showPresence = cfg.show_presence && presence;
    els.presence.classList.toggle("hidden", !showPresence);
    if (showPresence) {
      const home = presence.state === "on";
      els.presence.classList.toggle("on", home);
      els.presenceIcon.setAttribute("icon", home ? "mdi:account" : "mdi:account-off-outline");
      els.presenceText.textContent = t(hass, home ? "home" : "away");
    }

    const showT = cfg.show_temperature && a.current_temperature !== null && a.current_temperature !== undefined;
    const showH = cfg.show_humidity && a.current_humidity !== null && a.current_humidity !== undefined;
    els.metrics.classList.toggle("hidden", !(showT || showH));
    els.temp.classList.toggle("hidden", !showT);
    els.hum.classList.toggle("hidden", !showH);
    if (showT) els.tempVal.textContent = `${Number(a.current_temperature).toFixed(1)} °C`;
    if (showH) els.humVal.textContent = `${Math.round(Number(a.current_humidity))} %`;
  }
}

if (!customElements.get("heatkeeper-room-card")) {
  customElements.define("heatkeeper-room-card", HeatKeeperRoomCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "heatkeeper-room-card",
    name: "HeatKeeper: room",
    description: "Room heating status; hold to toggle warm-up.",
    preview: true,
  });
}

/* ------------------------------------------------------------------------
 * Room tile and whole-home card.
 *
 * type: custom:heatkeeper-tile-card
 * entity: sensor.heatkeeper_<room>_zone_status
 * name: optional override
 * show_power: default true
 *
 * type: custom:heatkeeper-home-card
 * rooms: optional list of room status sensors, or {entity, name} objects;
 *        default: all rooms
 * show_header: default true
 * ---------------------------------------------------------------------- */

const UI_STRINGS = {
  en: {
    entity: "Room (HeatKeeper status sensor)",
    name: "Name (optional)",
    rooms: "Rooms (empty = all)",
    show_power: "Show power",
    show_header: "Show the header with the power button",
    missing: "Entity not found",
    not_ready: "HeatKeeper is not available",
    heating: "Heating",
    off: "off",
    s_warm: "warm",
    s_paused: "paused",
    s_queued: "in queue",
    s_scheduled: "scheduled",
    s_blocked: "no power",
    s_no_sensor: "no sensor data",
    s_no_heater: "offline",
    s_disabled: "control off",
    s_day_off: "night only",
    until: "until {0}",
    l_heating: "Heating to {0}",
    l_boost: "Warm-up to {0}",
    l_idle: "Warm, target {0}",
    l_queued: "Waiting for its turn",
    l_scheduled: "Warm-up after power returns",
    l_blocked: "No power",
    l_no_sensor: "No sensor data",
    l_no_heater: "Plug unavailable",
    l_disabled: "Control is off",
    l_day_off: "Heated only at night",
    l_off: "Off",
    l_paused: "Paused",
    l_paused_until: "Paused until {0}",
    l_paused_warm: "Paused until {0} or {1}",
    l_manual: "Paused: plug was switched off",
    night: "Night tariff",
    day: "Day tariff",
    active: "{0} of {1} heating",
    limit: "limit {0}",
    turn_off: "Turn heating off",
    turn_on: "Turn heating on: tariff + outages",
    pause: "Pause",
    resume: "Resume",
    boost: "Warm-up",
    boost_cancel: "Cancel warm-up",
    decrease: "Lower",
    increase: "Raise",
    home: "Home",
    away: "Away",
    shared: "Shared presence",
    now: "now",
    t_maintain_target: "Maintain",
    t_night_target: "Night",
    t_preheat_target: "Morning",
    t_day_home_target: "Home",
    t_day_away_target: "Away",
    t_boost_target: "Warm-up",
    t_outage_target: "After outage",
    watt: "W",
    kilowatt: "kW",
    tile_hint: "Tap: pause or resume. Hold: warm-up",
  },
  uk: {
    entity: "Кімната (сенсор стану HeatKeeper)",
    name: "Назва (необовʼязково)",
    rooms: "Кімнати (порожньо = усі)",
    show_power: "Показувати потужність",
    show_header: "Показувати рядок із кнопкою живлення",
    missing: "Сутність не знайдено",
    not_ready: "HeatKeeper недоступний",
    heating: "Опалення",
    off: "вимкнено",
    s_warm: "тепло",
    s_paused: "пауза",
    s_queued: "черга",
    s_scheduled: "заплановано",
    s_blocked: "нема світла",
    s_no_sensor: "нема датчика",
    s_no_heater: "офлайн",
    s_disabled: "без керування",
    s_day_off: "лише вночі",
    until: "до {0}",
    l_heating: "Гріє до {0}",
    l_boost: "Прогрів до {0}",
    l_idle: "Тепло, ціль {0}",
    l_queued: "Чекає черги",
    l_scheduled: "Прогрів після появи світла",
    l_blocked: "Нема світла",
    l_no_sensor: "Нема даних датчика",
    l_no_heater: "Розетка недоступна",
    l_disabled: "Керування вимкнено",
    l_day_off: "Гріється лише вночі",
    l_off: "Вимкнено",
    l_paused: "Пауза",
    l_paused_until: "Пауза до {0}",
    l_paused_warm: "Пауза до {0} або {1}",
    l_manual: "Пауза: розетку вимкнули вручну",
    night: "Нічний тариф",
    day: "Денний тариф",
    active: "гріють {0} з {1}",
    limit: "ліміт {0}",
    turn_off: "Вимкнути опалення",
    turn_on: "Увімкнути опалення: тариф + світло",
    pause: "Пауза",
    resume: "Відновити",
    boost: "Прогрів",
    boost_cancel: "Скасувати прогрів",
    decrease: "Зменшити",
    increase: "Збільшити",
    home: "Вдома",
    away: "Нікого",
    shared: "Присутність спільна",
    now: "зараз",
    t_maintain_target: "Тримати",
    t_night_target: "Ніч",
    t_preheat_target: "Ранок",
    t_day_home_target: "Вдома",
    t_day_away_target: "Нікого",
    t_boost_target: "Прогрів",
    t_outage_target: "Після світла",
    watt: "Вт",
    kilowatt: "кВт",
    tile_hint: "Дотик: пауза або відновлення. Утримання: прогрів",
  },
};

const MODE_TARGETS = {
  maintain: ["maintain_target", "boost_target"],
  tariff: ["night_target", "preheat_target", "day_home_target", "day_away_target", "boost_target"],
  tariff_outage: [
    "night_target", "preheat_target", "boost_target",
    "day_home_target", "day_away_target", "outage_target",
  ],
};

// Look of a room by its status: [css class, icon].
const LOOK = {
  heating: ["heat", "mdi:fire"],
  boost: ["boost", "mdi:lightning-bolt"],
  scheduled: ["wait", "mdi:clock-outline"],
  queued: ["wait", "mdi:timer-sand"],
  paused: ["pause", "mdi:pause"],
  manual_off: ["pause", "mdi:pause"],
  blocked: ["bad", "mdi:power-plug-off"],
  no_heater: ["bad", "mdi:power-plug-off"],
  no_sensor: ["bad", "mdi:thermometer-off"],
  idle: ["", "mdi:check"],
  day_off: ["", "mdi:weather-night"],
  disabled: ["", "mdi:radiator-off"],
  off: ["", "mdi:power"],
};
const UNKNOWN_LOOK = ["", "mdi:help"];
// Statuses in which pausing would change nothing the user can see.
const NOT_PAUSABLE = ["blocked", "no_heater", "disabled", "off"];

const UI_STYLE = `
  :host { display: block; height: 100%; container-type: inline-size; }
  ha-card { --hk-heat: var(--state-climate-heat-color, #ff8100); --hk-boost: var(--pink-color, #e91e63);
    --hk-pause: var(--blue-color, #2196f3); --hk-wait: var(--warning-color, #ffa600);
    --hk-bad: var(--error-color, #db4437); --hk-on: var(--success-color, #43a047);
    --hk-mute: var(--secondary-text-color, #727272);
    --hk-tint: color-mix(in srgb, var(--hk-mute) 16%, transparent); }
  .heat { --hk: var(--hk-heat); } .boost { --hk: var(--hk-boost); } .pause { --hk: var(--hk-pause); }
  .wait { --hk: var(--hk-wait); } .bad { --hk: var(--hk-bad); } .on { --hk: var(--hk-on); }
  .ic { position: relative; flex: none; width: 36px; height: 36px; border-radius: 50%;
    display: flex; align-items: center; justify-content: center; color: var(--hk, var(--hk-mute));
    --mdc-icon-size: 20px; }
  .ic::before { content: ""; position: absolute; inset: 0; border-radius: 50%;
    background: currentColor; opacity: 0.16; }
  .ic ha-icon { position: relative; display: flex; }
  .cut { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .name { font-weight: 500; font-size: 14px; line-height: 20px; color: var(--primary-text-color); }
  .sub { font-size: 12px; line-height: 16px; color: var(--hk-mute); }
  .grow { flex: 1; min-width: 0; }
`;

function ui(hass, key, ...args) {
  const text = UI_STRINGS[lang(hass)][key] ?? UI_STRINGS.en[key] ?? key;
  return args.reduce((out, arg, i) => out.replace(`{${i}}`, arg), text);
}

function esc(value) {
  return String(value ?? "").replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]
  );
}

function isNumber(value) {
  return value !== null && value !== undefined && value !== "" && Number.isFinite(Number(value));
}

function num(hass, value, digits) {
  return Number(value).toLocaleString(lang(hass), {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function deg(hass, value) {
  return isNumber(value) ? `${num(hass, value, 1)}°` : "–";
}

/** Like deg(), but without a needless ".0". */
function shortDeg(hass, value) {
  return isNumber(value) ? `${num(hass, value, Number.isInteger(Number(value)) ? 0 : 1)}°` : "–";
}

/** Power of a room in watts; null when there is no usable sensor. */
function watts(hass, zone) {
  const state = hass.states[zone.attributes.power_sensor];
  if (!state || !isNumber(state.state)) return null;
  const factor = { kW: 1000, mW: 0.001 }[state.attributes.unit_of_measurement] ?? 1;
  return Number(state.state) * factor;
}

function powerText(hass, value) {
  return value >= 1000
    ? `${num(hass, value / 1000, 1)} ${ui(hass, "kilowatt")}`
    : `${num(hass, value, 0)} ${ui(hass, "watt")}`;
}

/** Status after the temperature: [hidden on a narrow tile, always shown]. */
function shortStatus(hass, zone) {
  const a = zone.attributes;
  switch (zone.state) {
    case "heating":
    case "boost":
      return ["", `→ ${shortDeg(hass, a.target_temperature)}`];
    case "paused": {
      const until = isNumber(a.pause_below) ? shortDeg(hass, a.pause_below) : a.pause_until;
      return until ? [ui(hass, "until", ""), until] : ["", ui(hass, "s_paused")];
    }
    case "manual_off":
      return ["", ui(hass, "s_paused")];
    case "idle":
      return ["", ui(hass, "s_warm")];
    case "off":
      return ["", ui(hass, "off")];
    default:
      return ["", UI_STRINGS.en[`s_${zone.state}`] ? ui(hass, `s_${zone.state}`) : zone.state];
  }
}

function longStatus(hass, zone) {
  const a = zone.attributes;
  if (zone.state === "manual_off") return ui(hass, "l_manual");
  if (zone.state === "paused") {
    if (isNumber(a.pause_below)) {
      return ui(hass, "l_paused_warm", deg(hass, a.pause_below), a.pause_until);
    }
    return a.pause_until ? ui(hass, "l_paused_until", a.pause_until) : ui(hass, "l_paused");
  }
  const key = `l_${zone.state}`;
  return UI_STRINGS.en[key] ? ui(hass, key, deg(hass, a.target_temperature)) : zone.state;
}

function haptic(element, type) {
  element.dispatchEvent(
    new CustomEvent("haptic", { bubbles: true, composed: true, detail: type })
  );
}

function turn(hass, entityId, on) {
  if (entityId) hass.callService("switch", on ? "turn_on" : "turn_off", { entity_id: entityId });
}

const ROOM_FILTER = { integration: "heatkeeper", domain: "sensor", device_class: "enum" };

class HeatKeeperTileCard extends HTMLElement {
  static getConfigForm() {
    return {
      schema: [
        { name: "entity", required: true, selector: { entity: { filter: ROOM_FILTER } } },
        { name: "name", selector: { text: {} } },
        { name: "show_power", default: true, selector: { boolean: {} } },
      ],
      computeLabel: (schema, _data, hass) => ui(hass, schema.name),
    };
  }

  static getStubConfig(hass) {
    return HeatKeeperRoomCard.getStubConfig(hass);
  }

  setConfig(config) {
    if (!config || !config.entity) throw new Error("entity is required");
    this._config = { ...config };
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  getCardSize() {
    return 1;
  }

  getGridOptions() {
    // No min_columns: outside its precise mode the size picker of Home Assistant
    // rounds it up to a multiple of 3. The tile adapts to its width instead.
    return { columns: 6, rows: 1 };
  }

  disconnectedCallback() {
    this._release();
  }

  _build() {
    const root = this.attachShadow({ mode: "open" });
    root.innerHTML = `
      <style>${UI_STYLE}
        ha-card { position: relative; overflow: hidden; box-sizing: border-box; height: 100%;
          min-height: 56px; padding: 0 10px; display: flex; align-items: center; gap: 10px;
          cursor: pointer; user-select: none; -webkit-user-select: none;
          -webkit-touch-callout: none; touch-action: manipulation; }
        ha-card:focus-visible { outline: 2px solid var(--primary-color); outline-offset: -2px; }
        .fill { position: absolute; inset: 0 auto 0 0; width: 0; background: var(--hk-boost); opacity: 0.2; }
        .hold .fill { width: 100%; transition: width ${HOLD_MS}ms linear; }
        .text { position: relative; }
        .top { display: flex; align-items: baseline; gap: 6px; }
        .power { flex: none; font-size: 11px; color: var(--hk-mute); font-variant-numeric: tabular-nums; }
        @container (max-width: 150px) {
          ha-card { padding: 0 6px; gap: 6px; }
          .ic { width: 28px; height: 28px; --mdc-icon-size: 16px; }
          .name { font-size: 13px; }
          .sub { font-size: 11px; }
          .power, .wide { display: none; }
        }
        @container (max-width: 100px) {
          .ic { width: 4px; height: 32px; border-radius: 2px; }
          .ic::before { border-radius: 2px; opacity: 1; }
          .ic ha-icon { display: none; }
        }
      </style>
      <ha-card role="button" tabindex="0">
        <div class="fill"></div>
        <div class="ic"><ha-icon></ha-icon></div>
        <div class="text grow">
          <div class="top"><div class="name cut grow"></div><div class="power"></div></div>
          <div class="sub cut"><span class="temp"></span><span class="wide"></span><span class="status"></span></div>
        </div>
      </ha-card>`;
    const card = root.querySelector("ha-card");
    this._els = { card };
    for (const key of ["ic", "name", "power", "temp", "wide", "status"]) this._els[key] = root.querySelector(`.${key}`);
    this._els.icon = root.querySelector("ha-icon");
    card.addEventListener("pointerdown", (ev) => this._press(ev));
    card.addEventListener("pointermove", (ev) => {
      if (this._start && Math.hypot(ev.clientX - this._start[0], ev.clientY - this._start[1]) > 10) {
        this._release();
      }
    });
    for (const type of ["pointerup", "pointerleave", "pointercancel"]) {
      card.addEventListener(type, () => this._release());
    }
    card.addEventListener("contextmenu", (ev) => ev.preventDefault());
    // The browser sends no click after scrolling, so a scroll never pauses.
    card.addEventListener("click", () => {
      if (this._held) this._held = false;
      else this._tap();
    });
    card.addEventListener("keydown", (ev) => {
      if ((ev.key !== "Enter" && ev.key !== " ") || ev.repeat) return;
      ev.preventDefault();
      this._tap();
    });
  }

  get _zone() {
    const state = this._hass?.states[this._config.entity];
    return isZoneSensor(state) ? state : undefined;
  }

  _press(ev) {
    this._held = false;
    this._release();
    const zone = this._zone;
    if (ev.button || !zone || zone.attributes.boost || zone.state === "disabled") return;
    this._start = [ev.clientX, ev.clientY];
    this._els.card.classList.add("hold");
    this._timer = setTimeout(() => {
      this._held = true;
      this._release();
      haptic(this, "medium");
      turn(this._hass, this._zone?.attributes.boost_entity, true);
    }, HOLD_MS);
  }

  _release() {
    clearTimeout(this._timer);
    this._start = undefined;
    this._els?.card.classList.remove("hold");
  }

  _tap() {
    const zone = this._zone;
    if (!zone) return;
    const a = zone.attributes;
    if (a.boost) turn(this._hass, a.boost_entity, false);
    else if (NOT_PAUSABLE.includes(zone.state)) return;
    else turn(this._hass, a.pause_entity, !a.pause);
    haptic(this, "light");
  }

  _render() {
    if (!this._config || !this._hass) return;
    if (!this.shadowRoot) this._build();
    const hass = this._hass;
    const els = this._els;
    const zone = this._zone;
    const [cls, icon] = (zone && LOOK[zone.state]) || UNKNOWN_LOOK;
    els.ic.className = `ic ${cls}`;
    els.icon.setAttribute("icon", icon);
    if (!zone) {
      els.name.textContent = this._config.name || this._config.entity;
      els.temp.textContent = els.wide.textContent = "";
      els.status.textContent = ui(hass, "missing");
      els.power.textContent = "";
      return;
    }
    const a = zone.attributes;
    const power = this._config.show_power === false ? null : watts(hass, zone);
    els.name.textContent = this._config.name || a.zone_name;
    els.power.textContent = power >= 1 ? powerText(hass, power) : "";
    const [wide, status] = shortStatus(hass, zone);
    els.temp.textContent = `${deg(hass, a.current_temperature)}${status.startsWith("→") ? " " : " · "}`;
    els.wide.textContent = wide;
    els.status.textContent = status;
    els.card.title = ui(hass, "tile_hint");
    els.card.setAttribute(
      "aria-label",
      `${els.name.textContent}, ${deg(hass, a.current_temperature)}, ${longStatus(hass, zone)}`
    );
  }
}

class HeatKeeperHomeCard extends HTMLElement {
  static getConfigForm() {
    return {
      schema: [
        {
          name: "rooms",
          selector: { entity: { multiple: true, reorder: true, filter: ROOM_FILTER } },
        },
        { name: "show_header", default: true, selector: { boolean: {} } },
      ],
      computeLabel: (schema, _data, hass) => ui(hass, schema.name),
      assertConfig: (config) => {
        if (config.rooms?.some((room) => typeof room !== "string")) {
          throw new Error("Rooms with own names can be edited only in YAML");
        }
      },
    };
  }

  static getStubConfig() {
    return {};
  }

  setConfig(config) {
    if (config?.rooms && !Array.isArray(config.rooms)) throw new Error("rooms must be a list");
    this._config = { ...config };
    this._html = undefined;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  getCardSize() {
    return 1 + this._rooms().length;
  }

  getGridOptions() {
    return { columns: 12, rows: "auto" };
  }

  disconnectedCallback() {
    // Do not lose a target changed just before leaving the page.
    for (const id of Object.keys(this._pending || {})) this._sendTarget(id);
  }

  /** The global status sensor: lists rooms and the mode entity. */
  get _main() {
    const states = this._hass?.states ?? {};
    if (!isMainSensor(states[this._mainId])) {
      this._mainId = Object.keys(states).find((id) => isMainSensor(states[id]));
    }
    return states[this._mainId];
  }

  _rooms() {
    const states = this._hass?.states ?? {};
    const list = this._config?.rooms?.length ? this._config.rooms : this._main?.attributes.zones ?? [];
    return list
      .map((room) => (typeof room === "string" ? { entity: room } : room ?? {}))
      .map((room) => ({ ...room, zone: states[room.entity] }));
  }

  _build() {
    const root = this.attachShadow({ mode: "open" });
    root.innerHTML = `
      <style>${UI_STYLE}
        ha-card { padding: 6px 12px; }
        button { all: unset; box-sizing: border-box; cursor: pointer; -webkit-tap-highlight-color: transparent;
          touch-action: manipulation; }
        button:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 1px; }
        .row { display: flex; align-items: center; gap: 8px; }
        .room { padding: 6px 0; }
        .room + .room, .head + .room { border-top: 1px solid var(--divider-color, rgba(127,127,127,.2)); }
        .head { padding: 4px 0 8px; }
        .total { font-size: 18px; font-weight: 500; white-space: nowrap; }
        .open { flex: 1; min-width: 0; display: flex; align-items: center; gap: 10px; border-radius: 10px; }
        button.ic:hover::before { opacity: 0.26; }
        .hint { color: var(--hk-boost); }
        .hint::before { background: var(--hk-mute); }
        button.boost { color: #fff; }
        button.boost::before, button.boost:hover::before { background: var(--hk-boost); opacity: 1; }
        .title { display: flex; gap: 4px; }
        .targets { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; padding-top: 8px; }
        .targets button { text-align: center; padding: 6px 4px; border-radius: 10px;
          background: var(--hk-tint); color: var(--primary-text-color); }
        .targets button[aria-pressed="true"] { box-shadow: inset 0 0 0 2px var(--primary-color); }
        .targets b { font-weight: 500; font-size: 14px; }
        .targets span { display: block; font-size: 12px; line-height: 16px; }
        .edit { padding: 8px 0 4px; }
        .chip { display: inline-flex; align-items: center; gap: 6px; height: 36px; padding: 0 12px;
          border-radius: 18px; font-size: 13px; background: var(--hk-tint);
          color: var(--primary-text-color); --mdc-icon-size: 18px; }
        .value { min-width: 56px; text-align: center; font-size: 18px; font-weight: 500; }
        @container (max-width: 260px) {
          .row { flex-wrap: wrap; justify-content: flex-end; }
          .open, .head .grow { flex-basis: 100%; }
          .edit { justify-content: center; }
          .edit .chip, .edit .grow.sub { flex-basis: 100%; justify-content: center; text-align: center; }
          .edit .grow:not(.sub) { display: none; }
          .targets { grid-template-columns: repeat(2, minmax(0, 1fr)); }
        }
      </style>
      <ha-card></ha-card>`;
    this._card = root.querySelector("ha-card");
    this._card.addEventListener("click", (ev) => {
      const button = ev.composedPath().find((el) => el.dataset?.act);
      if (button) this._act(button.dataset);
    });
    // Replacing the content between press and release would lose the click.
    this._card.addEventListener("pointerdown", () => (this._pressed = true));
    for (const type of ["pointerup", "pointercancel", "pointerleave"]) {
      this._card.addEventListener(type, () => {
        if (!this._pressed) return;
        this._pressed = false;
        setTimeout(() => this._render(), 100);
      });
    }
  }

  _act({ act, entity, key }) {
    const hass = this._hass;
    if (act === "open") {
      this._open = this._open === entity ? undefined : entity;
      this._selected = undefined;
      this._render();
      return;
    }
    if (act === "select") {
      this._selected = key;
      this._render();
      return;
    }
    haptic(this, "light");
    if (act === "power") {
      const main = this._main;
      hass.callService("select", "select_option", {
        entity_id: main.attributes.mode_entity,
        option: main.attributes.mode === "off" ? "tariff_outage" : "off",
      });
      return;
    }
    const zone = hass.states[entity];
    if (!zone) return;
    const a = zone.attributes;
    if (act === "pause") turn(hass, a.pause_entity, !a.pause);
    else if (act === "boost") turn(hass, a.boost_entity, !a.boost);
    else if (act === "presence") {
      turn(hass, a.presence_entity, hass.states[a.presence_entity]?.state !== "on");
    } else if (act === "step") this._step(a.target_entities[this._key(zone)], Number(key));
  }

  /** Target being edited: picked by the user, else the one that applies now. */
  _key(zone) {
    const keys = this._keys(zone);
    if (keys.includes(this._selected)) return this._selected;
    const active = zone.attributes.active_target;
    return keys.includes(active) ? active : keys[0];
  }

  _keys(zone) {
    const mode = this._main?.attributes.mode;
    const have = zone.attributes.target_entities ?? {};
    return (MODE_TARGETS[mode] ?? MODE_TARGETS.tariff_outage).filter((key) => have[key]);
  }

  _value(id) {
    return this._pending?.[id]?.value ?? this._hass.states[id]?.state;
  }

  /** Change a target; several quick taps are sent as one command. */
  _step(id, direction) {
    const state = this._hass.states[id];
    const current = this._value(id);
    if (!state || !isNumber(current)) return;
    const { min = 5, max = 30, step = 0.5 } = state.attributes;
    const value = Math.min(max, Math.max(min, Number(current) + direction * step));
    this._pending ??= {};
    clearTimeout(this._pending[id]?.timer);
    this._pending[id] = { value, timer: setTimeout(() => this._sendTarget(id), 600) };
    this._render();
  }

  async _sendTarget(id) {
    const item = this._pending?.[id];
    if (!item || item.sent) return;
    clearTimeout(item.timer);
    item.sent = true;
    try {
      await this._hass.callService("number", "set_value", { entity_id: id, value: item.value });
    } catch (_err) {
      // Home Assistant shows the error; the card returns to the real value.
    }
    if (this._pending[id] === item) delete this._pending[id];
    this._render();
  }

  _button(act, icon, label, { cls = "", entity = "", key = "" } = {}) {
    return `<button class="ic ${cls}" data-act="${act}" data-entity="${esc(entity)}" data-key="${esc(key)}"
      aria-label="${esc(label)}" title="${esc(label)}"><ha-icon icon="${icon}"></ha-icon></button>`;
  }

  _headHtml(rooms) {
    const hass = this._hass;
    const main = this._main;
    const a = main.attributes;
    const on = a.mode !== "off";
    const zones = rooms.map((room) => room.zone).filter(isZoneSensor);
    const heating = zones.filter((z) => z.state === "heating" || z.state === "boost").length;
    const powers = zones.map((z) => watts(hass, z)).filter((w) => w !== null);
    const parts = [
      on ? ui(hass, a.cheap_tariff ? "night" : "day") : ui(hass, "l_off"),
      ui(hass, "active", heating, zones.length),
    ];
    if (isNumber(a.heater_limit)) parts.push(ui(hass, "limit", a.heater_limit));
    const total = powers.reduce((sum, w) => sum + w, 0);
    return `<div class="row head"><div class="grow"><div class="name">${ui(hass, "heating")}</div>
      <div class="sub">${parts.map(esc).join(" · ")}</div></div>
      ${powers.length ? `<div class="total">${powerText(hass, total)}</div>` : ""}
      ${this._button("power", "mdi:power", ui(hass, on ? "turn_off" : "turn_on"), { cls: on ? "on" : "" })}</div>`;
  }

  _roomHtml(room) {
    const hass = this._hass;
    const zone = room.zone;
    if (!isZoneSensor(zone)) {
      return `<div class="row room"><div class="ic bad"><ha-icon icon="mdi:help"></ha-icon></div>
        <div class="grow"><div class="name cut">${esc(room.name || room.entity)}</div>
        <div class="sub">${ui(hass, "missing")}</div></div></div>`;
    }
    const a = zone.attributes;
    const entity = zone.entity_id;
    const name = room.name || a.zone_name;
    const [cls, icon] = LOOK[zone.state] || UNKNOWN_LOOK;
    const power = watts(hass, zone);
    const open = this._open === entity;
    let status = longStatus(hass, zone);
    if (power >= 1) status += ` · ${powerText(hass, power)}`;
    let buttons = "";
    if (!NOT_PAUSABLE.includes(zone.state)) {
      buttons += this._button(
        "pause", a.pause ? "mdi:play" : "mdi:pause", `${ui(hass, a.pause ? "resume" : "pause")}: ${name}`,
        { entity, cls: a.pause ? "pause" : "" }
      );
    }
    if (zone.state !== "disabled") {
      buttons += this._button(
        "boost", "mdi:lightning-bolt", `${ui(hass, a.boost ? "boost_cancel" : "boost")}: ${name}`,
        { entity, cls: a.boost ? "boost" : "hint" }
      );
    }
    return `<div class="room"><div class="row">
      <button class="open" data-act="open" data-entity="${esc(entity)}" aria-expanded="${open}">
        <div class="ic ${cls}"><ha-icon icon="${icon}"></ha-icon></div>
        <div class="grow"><div class="title"><span class="name cut">${esc(name)}</span>
          <span class="name" style="font-weight:400;flex:none">· ${deg(hass, a.current_temperature)}</span></div>
          <div class="sub cut">${esc(status)}</div></div>
      </button>${buttons}</div>${open ? this._detailsHtml(zone) : ""}</div>`;
  }

  _detailsHtml(zone) {
    const hass = this._hass;
    const a = zone.attributes;
    const entity = zone.entity_id;
    const keys = this._keys(zone);
    if (!keys.length) return "";
    const selected = this._key(zone);
    const tiles = keys.map((key) => {
      const now = key === a.active_target ? ` · ${ui(hass, "now")}` : "";
      return `<button data-act="select" data-entity="${esc(entity)}" data-key="${key}" aria-pressed="${key === selected}">
        <span class="cut">${ui(hass, `t_${key}`)}${now}</span><b>${deg(hass, this._value(a.target_entities[key]))}</b></button>`;
    });
    const home = hass.states[a.presence_entity]?.state === "on";
    const presence = a.own_presence
      ? `<button class="chip" data-act="presence" data-entity="${esc(entity)}" aria-pressed="${home}">
          <ha-icon icon="${home ? "mdi:account" : "mdi:account-off-outline"}"></ha-icon>${ui(hass, home ? "home" : "away")}</button>
          <div class="grow"></div>`
      : `<div class="grow sub">${ui(hass, "shared")}</div>`;
    const label = ui(hass, `t_${selected}`);
    return `<div class="targets">${tiles.join("")}</div><div class="row edit">${presence}
      ${this._button("step", "mdi:minus", `${ui(hass, "decrease")}: ${label}`, { entity, key: "-1" })}
      <div class="value">${deg(hass, this._value(a.target_entities[selected]))}</div>
      ${this._button("step", "mdi:plus", `${ui(hass, "increase")}: ${label}`, { entity, key: "1" })}</div>`;
  }

  _render() {
    if (!this._config || !this._hass || this._pressed) return;
    if (!this.shadowRoot) this._build();
    const rooms = this._rooms();
    let html = this._config.show_header !== false && this._main ? this._headHtml(rooms) : "";
    html += rooms.map((room) => this._roomHtml(room)).join("");
    if (!html) html = `<div class="sub room">${ui(this._hass, "not_ready")}</div>`;
    // Home Assistant sets hass on every state change in the house.
    if (html === this._html) return;
    this._html = html;
    const { act, entity, key } = this.shadowRoot.activeElement?.dataset ?? {};
    this._card.innerHTML = html;
    if (act) {
      [...this._card.querySelectorAll("[data-act]")]
        .find((el) => el.dataset.act === act && (el.dataset.entity ?? "") === (entity ?? "") && (el.dataset.key ?? "") === (key ?? ""))
        ?.focus({ preventScroll: true });
    }
  }
}

function isMainSensor(state) {
  return Boolean(state?.attributes && "mode_entity" in state.attributes && "zones" in state.attributes);
}

for (const [type, cls, name, description] of [
  ["heatkeeper-tile-card", HeatKeeperTileCard, "HeatKeeper: tile", "Room tile: tap to pause, hold to warm up."],
  ["heatkeeper-home-card", HeatKeeperHomeCard, "HeatKeeper: home", "All rooms, targets and total heater power."],
]) {
  if (customElements.get(type)) continue;
  customElements.define(type, cls);
  window.customCards = window.customCards || [];
  window.customCards.push({ type, name, description, preview: true });
}
