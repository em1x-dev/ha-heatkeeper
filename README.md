# HeatKeeper for Home Assistant

**English** · [Українська](README.uk.md)

![HeatKeeper](docs/banner.jpg)

Smart control of electric heaters switched by smart plugs (on/off).
Each room has one plug and one temperature sensor. The integration handles a two-zone
(day/night) tariff, per-room presence and power outages. Everything is configured in the UI.

## Installation (HACS)

1. HACS → ⋮ → **Custom repositories** → `https://github.com/em1x-dev/ha-heatkeeper`, type **Integration**.
2. Find **HeatKeeper** in HACS, install it and restart Home Assistant.
3. **Settings → Devices & services → Add integration → HeatKeeper**.

## Configuration

**Sources** (all optional; change them later via **HeatKeeper → Configure**):

| Field | Purpose |
|---|---|
| Tariff entity | Current tariff zone, e.g. `select.daily_energy` with states `peak`/`offpeak`. List the "cheap" states comma separated (default `on, offpeak`). If empty, the cheap zone comes from the "Cheap tariff: start/end" times. |
| Grid presence entity | Any entity that is on while there is power (a sensor, a plug, …). `unavailable` for 30 s or longer also counts as "no power". |

**Rooms.** For every room set a name, a heater plug, a temperature sensor, an optional humidity sensor,
an optional power sensor and the **"Room has an owner"** checkbox.
If no power sensor is set, the one on the plug's own device is used. A room with an owner gets its own presence switch. A room without an owner
(kitchen, living room) follows the shared "Presence: someone home" switch.

## Modes

| Mode | Behaviour |
|---|---|
| **Off** | Switching to this mode turns all heaters off (retrying until each plug reports off); after that they are left alone. Warm-up still works. |
| **Maintain temperature** | Heating turns on at `t ≤ target − delta` and off at `t ≥ target + delta`. |
| **Two-zone tariff** | Cheap zone: *night target*. Shortly before the cheap zone ends: *pre-morning boost*. Expensive zone: day target *home* or *away* depending on presence. With **Day heating** off, a room is heated only at night. |
| **Tariff + outages** | Same, plus power-outage protection (see below). |

Every target is set **per room**. The hysteresis (±) is shared.

> The pre-morning boost is counted from "Cheap tariff: end", even when the tariff comes from an entity.
> Set it to the time your tariff switches to `peak`.

### Presence

- **A room with an owner** has its own "Presence" switch. Drive it with anything: a phone,
  a button, an automation.
- **"Presence: someone home"** is the shared switch for rooms without an owner.
- **"Presence: auto (any room)"**, when on, makes the shared switch follow "any owner is home".
  Changing the shared switch by hand turns auto off.
- Presence has no effect at night.

### Power outages ("Tariff + outages" mode)

1. Power is gone → status **Power outage**, heating is blocked.
2. Power is back → all plugs are switched **off** right away, because smart plugs often turn
   themselves on after power returns. Then the **delay after power returns** runs.
3. After the delay:
   - **auto restore on** → rooms start one by one, spaced by *stagger between room starts*.
     Each room first heats to its *after-outage target* (`0` = skip), then returns to normal maintenance;
   - **auto restore off** → **paused** until you press **Resume heating**.

### Staggered start

Heaters are never switched on together. When several rooms need heat at once (the cheap zone starts,
the pre-morning boost begins, the mode or presence changes, Home Assistant restarts), they start
one by one, spaced by **Stagger between room starts** (`number.heatkeeper_restore_stagger`, 30 s by default),
the coldest room relative to its target first. A room waiting for its turn shows **Waiting for its turn**.
`0` switches staggering off.

This smooths the moment of switching on only: once all rooms are heating, the total load is the same.

### Heater limit

Limits how many heaters may heat at the same time, e.g. while a boiler, a charging station or a
washing machine run after an outage. Turn on **Heater limit** (`switch.heatkeeper_heater_limit`) by hand
or from an automation and set **Heater limit: max at once** (`number.heatkeeper_max_heaters`, `0` = none).

- Of the rooms that need heat, the ones furthest below their target heat. A room without an owner
  counts as warmer by **Heater limit: no-owner room handicap** (1° by default), so rooms with an owner go first.
- Rooms take turns. A room keeps its slot for at least **Heater limit: min run time** (10 min) once it heats,
  and a waiting room takes the slot only when it is further below its target than a heating one
  by **Heater limit: swap margin** (0.3°).
- A room left out shows **Waiting for its turn**; its heater is switched off.
- Turning the limit on, or lowering it, switches extra heaters off at once, ignoring the min run time.
- Paused rooms and disabled rooms do not count.
- Warm-up goes first.

The limit counts heaters, not watts: HeatKeeper does not see other appliances. Your automation decides
when to turn the limit on and how many heaters fit.

### Pause

Tap a room tile, or turn on `switch.heatkeeper_<room>_pause`, to stop heating a room for now.

| How the room was stopped | Heats again |
|---|---|
| **Paused, room at or above its target** | When it cools down to `target − delta`, or when the tariff zone changes |
| **Paused, room below its target** | When the tariff zone changes (otherwise it would heat again at once) |
| **Plug switched off while heating** (by its button, in Home Assistant or by another automation) | Only when resumed |

- **Resume any time:** tap again, turn the pause switch off, start a warm-up or turn the plug on.
  Changing the mode or toggling "Control enabled" ends a pause too.
- Pausing cancels a running warm-up. In the **Off** mode there is nothing to pause.
- Pauses survive Home Assistant restarts and power outages.
- The "until 23:00" on the cards comes from the "Cheap tariff: start/end" times, even when the tariff
  comes from an entity. The pause itself ends when the entity changes.
- With a grid entity configured, a plug switching off during a power cut or within 2 minutes after power
  returns is not treated as switched off by hand. Neither is one that switched off shortly before the
  outage was detected.
- To keep a room off for long, use its "Control enabled" switch.
- To limit the load from an automation, use the heater limit, not the plugs: a plug switched off by an
  automation waits to be resumed.
- Without a grid entity, a plug that lost power and came back reporting a plain `off`
  (without going `unavailable` first) looks like a manual off.

### Warm-up

There is a **Warm-up** switch for every room and one for the whole home.

- **On:** the room heats to its *Target: warm-up*. Then the heater turns off,
  the switch turns itself off, and the normal mode logic takes over.
- **Off by hand:** cancels the warm-up.
- **Presence** does not affect warm-up, so you can start it remotely.
- **No power** (with a grid entity configured): the request becomes **Scheduled**
  and starts after power returns and the delay passes.
- **Power lost while heating:** the warm-up is cancelled.

## Cards

The integration adds its cards to every dashboard
(it registers itself as a dashboard resource, so they load before the view is built):
**Edit dashboard → Add card → HeatKeeper**. With YAML-mode dashboards, add the resource
yourself: `/heatkeeper_static/heatkeeper-room-card.js`, type `module`.
If they are not in the list, reload the page bypassing the cache (Ctrl+Shift+R; in the mobile app:
Settings → Companion app → Reset frontend cache).

**HeatKeeper: tile** is a small room tile, half a section wide by default, with the temperature, target and the heater's
current power.

- **Tap:** pause or resume; during a warm-up, cancel it.
- **Hold:** start a warm-up, also from a pause.
- **Narrower tile:** in the card's Layout tab pick 3 of 12 columns, or any width in the precise mode.
  A narrow tile leaves out the power.

```yaml
type: custom:heatkeeper-tile-card
entity: sensor.heatkeeper_office_zone_status
show_power: true
```

**HeatKeeper: home** shows all rooms in one card. Tap a room to change its targets and presence.

- `−`/`+` change the selected target **permanently**. The one that applies now is preselected.
- The power button switches between **Off** and **Tariff + outages** for the whole home.
- The total power counts only the heaters of the rooms in the card.
- `rooms` is optional: without it all rooms are shown.

```yaml
type: custom:heatkeeper-home-card
show_header: true
rooms:
  - sensor.heatkeeper_office_zone_status
  - entity: sensor.heatkeeper_bedroom_zone_status
    name: Kids
```

Own room names can be set only in YAML.

**HeatKeeper: room** is the previous card. Tap opens the details, hold toggles a warm-up.

```yaml
type: custom:heatkeeper-room-card
entity: sensor.heatkeeper_office_zone_status
show_temperature: false
show_humidity: false
show_presence: true
```

Full dashboard example: [`dashboards/heatkeeper.yaml`](dashboards/heatkeeper.yaml).

## Entities

Entity ids do not depend on the UI language. `<room>` is the room name as a slug
(Office → `office`, Кухня → `kukhnia`).

**HeatKeeper (global):**

| Entity | Description |
|---|---|
| `select.heatkeeper_mode` | Mode |
| `switch.heatkeeper_presence`, `switch.heatkeeper_presence_auto` | Presence: someone home / auto |
| `switch.heatkeeper_boost` | Warm-up for the whole home |
| `button.heatkeeper_resume` | Resume heating after an outage |
| `number.heatkeeper_delta` | Hysteresis (±) |
| `time.heatkeeper_cheap_start`, `time.heatkeeper_cheap_end`, `number.heatkeeper_preheat_lead` | Cheap tariff: start, end, boost before end |
| `switch.heatkeeper_auto_restore`, `number.heatkeeper_restore_delay` | Outage: auto restore, delay |
| `number.heatkeeper_restore_stagger` | Stagger between room starts |
| `switch.heatkeeper_heater_limit`, `number.heatkeeper_max_heaters` | Heater limit: on/off, max at once |
| `number.heatkeeper_limit_min_run`, `number.heatkeeper_limit_swap_margin`, `number.heatkeeper_limit_no_owner_penalty` | Heater limit: min run time, swap margin, no-owner room handicap |
| `sensor.heatkeeper_status`, `binary_sensor.heatkeeper_cheap_tariff`, `binary_sensor.heatkeeper_grid`, `sensor.heatkeeper_restore_at` | Status |

**Each room:**

| Entity | Description |
|---|---|
| `switch.heatkeeper_<room>_enabled` | Control enabled |
| `switch.heatkeeper_<room>_presence` | Presence (rooms with an owner only) |
| `switch.heatkeeper_<room>_day_heating` | Day heating |
| `switch.heatkeeper_<room>_boost` | Warm-up |
| `switch.heatkeeper_<room>_pause` | Pause; also on after the plug was switched off by hand |
| `number.heatkeeper_<room>_…_target` | Targets: maintain, night, pre-morning boost, day home/away, warm-up, after outage |
| `sensor.heatkeeper_<room>_zone_status`, `sensor.heatkeeper_<room>_zone_target` | Status and current target |

Settings survive Home Assistant restarts.

## Automation examples

**Phone → room presence:**

```yaml
automation:
  - alias: Office presence
    triggers:
      - trigger: state
        entity_id: person.me
    actions:
      - action: >-
          switch.turn_{{ 'on' if trigger.to_state.state == 'home' else 'off' }}
        target:
          entity_id: switch.heatkeeper_office_presence
```

**Zigbee button → warm-up** (Zigbee2MQTT example):

```yaml
automation:
  - alias: Bedroom heat button
    triggers:
      - trigger: state
        entity_id: event.bedroom_button_action
        attribute: event_type
        to: single
    actions:
      - action: switch.toggle
        target:
          entity_id: switch.heatkeeper_bedroom_boost
```

## Safety

- If a temperature sensor is unavailable, the room heater is switched off: HeatKeeper never heats blind.
- No commands are sent to an unavailable plug: the room shows **Heater unavailable** and takes no
  heater limit slot.
- A plug that keeps ignoring the on command goes last in the start queue and gives up its limit slot.
- After a Home Assistant restart, until the grid state is known, running heaters stay on and none is started.
- Removing a room, changing its plug, or disabling or removing the integration switches off the heaters
  HeatKeeper was heating.
