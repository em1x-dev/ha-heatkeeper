"""Control logic for HeatKeeper.

The controller owns all editable settings (persisted in HA storage), reads the
external entities (temperature sensors, tariff, grid) and switches the heater
plugs. Entities are thin views over the controller.
"""

from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    HomeAssistant,
    callback,
    split_entity_id,
)
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_track_point_in_time,
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify

from .const import (
    BOOST_ACTIVE,
    BOOST_QUEUED,
    COMMAND_RETRY_SECONDS,
    CONF_GRID_ENTITY,
    CONF_GRID_ON_STATES,
    CONF_TARIFF_CHEAP_STATES,
    CONF_TARIFF_ENTITY,
    CONF_ZONE_HEATER,
    CONF_ZONE_HUMIDITY,
    CONF_ZONE_ID,
    CONF_ZONE_NAME,
    CONF_ZONE_OWN_PRESENCE,
    CONF_ZONE_POWER,
    CONF_ZONE_TEMPERATURE,
    CONF_ZONES,
    DEFAULT_GRID_ON_STATES,
    DEFAULT_SETTINGS,
    DEFAULT_TARIFF_CHEAP_STATES,
    DEFAULT_ZONE_SETTINGS,
    DOMAIN,
    EVAL_INTERVAL_SECONDS,
    FAILED_STARTS_LIMIT,
    GRID_LOST_SECONDS,
    GRID_SETTLE_SECONDS,
    MODE_MAINTAIN,
    MODE_OFF,
    MODE_TARIFF_OUTAGE,
    OFF_CONFIRM_SECONDS,
    PAUSE_MANUAL,
    PAUSE_TARIFF,
    PAUSE_WARM,
    PHASE_NORMAL,
    PHASE_OUTAGE,
    PHASE_PAUSED,
    PHASE_RECOVERY,
    PHASE_WAITING,
    S_AUTO_RESTORE,
    S_CHEAP_END,
    S_CHEAP_START,
    S_DELTA,
    S_HEATER_LIMIT,
    S_LIMIT_MIN_RUN,
    S_LIMIT_NO_OWNER_PENALTY,
    S_LIMIT_SWAP_MARGIN,
    S_MAX_HEATERS,
    S_MODE,
    S_PREHEAT_LEAD,
    S_PRESENCE,
    S_PRESENCE_AUTO,
    S_RESTORE_DELAY,
    S_RESTORE_STAGGER,
    SIGNAL_UPDATE,
    STARTUP_GRACE_SECONDS,
    STATUS_DAY,
    STATUS_MAINTAIN,
    STATUS_NIGHT,
    STATUS_OFF,
    STATUS_OUTAGE,
    STATUS_PAUSED,
    STATUS_PREHEAT,
    STATUS_RECOVERY,
    STATUS_WAITING,
    STORAGE_VERSION,
    T_BOOST,
    T_DAY_AWAY,
    T_DAY_HOME,
    T_MAINTAIN,
    T_NIGHT,
    T_OUTAGE,
    T_PREHEAT,
    Z_DAY_HEATING,
    Z_ENABLED,
    Z_PRESENCE,
    ZONE_BLOCKED,
    ZONE_BOOST,
    ZONE_DAY_OFF,
    ZONE_DISABLED,
    ZONE_HEATING,
    ZONE_IDLE,
    ZONE_MANUAL_OFF,
    ZONE_NO_HEATER,
    ZONE_NO_SENSOR,
    ZONE_OFF,
    ZONE_PAUSED,
    ZONE_QUEUED,
    ZONE_SCHEDULED,
    ZONE_TARGETS,
)

_LOGGER = logging.getLogger(__name__)

_BAD_STATES = (STATE_UNAVAILABLE, STATE_UNKNOWN, None)


def parse_states(value: str | None, default: str) -> set[str]:
    """Parse a comma separated list of states into a lowercase set."""
    raw = value if value else default
    return {part.strip().lower() for part in raw.split(",") if part.strip()}


def parse_time(value: str | time) -> time:
    """Parse a stored HH:MM[:SS] string."""
    if isinstance(value, time):
        return value
    parsed = dt_util.parse_time(value)
    if parsed is None:
        raise ValueError(f"Invalid time: {value}")
    return parsed


def in_window(now: time, start: time, end: time) -> bool:
    """Return True if now is within [start, end), handling midnight wrap."""
    if start == end:
        return False
    if start < end:
        return start <= now < end
    return now >= start or now < end


async def async_turn_off_heater(hass: HomeAssistant, heater: str) -> None:
    """Send "off" to a heater plug HeatKeeper is about to lose."""
    try:
        await hass.services.async_call(
            split_entity_id(heater)[0],
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: heater},
            blocking=False,
        )
    except Exception:  # noqa: BLE001 - must not break the reload or removal
        _LOGGER.exception("Failed to switch off heater %s", heater)


@dataclass
class Zone:
    """Static config plus runtime state of one heating zone."""

    id: str
    name: str
    heater: str
    temperature_entity: str
    humidity_entity: str | None = None
    power_entity: str | None = None
    own_presence: bool = True
    # Runtime state.
    boost: str | None = None
    recovering: bool = False
    start_after: datetime | None = None
    # Switch off and keep trying until the plug is seen off.
    force_off: bool = False
    # The heater was switched off from outside while heating: do not turn it
    # back on until someone else does.
    held_off: bool = False
    held_at: datetime | None = None
    # Paused from the UI: PAUSE_WARM or PAUSE_TARIFF, and whether the cheap
    # tariff was active then (the pause ends when that changes).
    pause: str | None = None
    pause_cheap: bool = False
    target: float | None = None
    # Which target applies now (key of a zone setting).
    active_target: str | None = None
    status: str = ZONE_IDLE
    current_temperature: float | None = None
    last_command: tuple[bool, datetime] | None = field(default=None, repr=False)
    # When "off" was last sent; cleared once the plug reports it.
    off_sent_at: datetime | None = field(default=None, repr=False)
    # "On" commands sent since the plug was last seen on.
    on_attempts: int = field(default=0, repr=False)
    # When the heater was last seen switching on (for the heater limit).
    on_since: datetime | None = field(default=None, repr=False)
    # Entity ids of this zone's entities, keyed by entity key (for the card).
    entity_ids: dict[str, str] = field(default_factory=dict, repr=False)

    @property
    def slug(self) -> str:
        """Slug used for entity ids."""
        return slugify(self.name) or self.id

    @property
    def pause_kind(self) -> str | None:
        """Why the room is paused, None when it is not."""
        return PAUSE_MANUAL if self.held_off else self.pause


class HeatKeeperController:
    """Central controller for all zones."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize from the config entry options."""
        self.hass = hass
        self.entry = entry
        opts = entry.options
        self.tariff_entity: str | None = opts.get(CONF_TARIFF_ENTITY)
        self.tariff_cheap_states = parse_states(
            opts.get(CONF_TARIFF_CHEAP_STATES), DEFAULT_TARIFF_CHEAP_STATES
        )
        self.grid_entity: str | None = opts.get(CONF_GRID_ENTITY)
        self.grid_on_states = parse_states(
            opts.get(CONF_GRID_ON_STATES), DEFAULT_GRID_ON_STATES
        )
        self.zones: dict[str, Zone] = {
            z[CONF_ZONE_ID]: Zone(
                id=z[CONF_ZONE_ID],
                name=z[CONF_ZONE_NAME],
                heater=z[CONF_ZONE_HEATER],
                temperature_entity=z[CONF_ZONE_TEMPERATURE],
                humidity_entity=z.get(CONF_ZONE_HUMIDITY),
                power_entity=z.get(CONF_ZONE_POWER),
                own_presence=z.get(CONF_ZONE_OWN_PRESENCE, True),
            )
            for z in opts.get(CONF_ZONES, [])
        }

        self.settings: dict[str, Any] = dict(DEFAULT_SETTINGS)
        self.zone_settings: dict[str, dict[str, Any]] = {
            zid: dict(DEFAULT_ZONE_SETTINGS) for zid in self.zones
        }
        # (platform domain, unique id) of every entity created this setup.
        self.unique_ids: set[tuple[str, str]] = set()
        # Entity ids of the global entities, keyed like Zone.entity_ids.
        self.entity_ids: dict[str, str] = {}
        # Device registry id of the main HeatKeeper device (set on setup).
        self.main_device_id: str | None = None

        # Runtime state.
        self.status: str = STATUS_OFF
        self.phase: str = PHASE_NORMAL
        self.grid_ok: bool | None = None if self.grid_entity else True
        self.cheap: bool = False
        self.restored_at: datetime | None = None
        # Since when the grid sensor has been unavailable / power came back.
        self._grid_lost_at: datetime | None = None
        self._grid_back_at: datetime | None = None
        self._grid_wakeup: CALLBACK_TYPE | None = None

        self._store: Store = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self._unsubs: list[CALLBACK_TYPE] = []
        self._wakeups: list[CALLBACK_TYPE] = []
        # Heaters start one at a time: no new start before this moment.
        self._next_start: datetime | None = None
        self._start_wakeup: CALLBACK_TYPE | None = None
        self._started_at: datetime | None = None
        self._lock = asyncio.Lock()
        self._pending = False
        self._stopped = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    @property
    def signal(self) -> str:
        """Dispatcher signal for entity updates."""
        return SIGNAL_UPDATE.format(self.entry.entry_id)

    async def async_load(self) -> None:
        """Load persisted settings (and migrate global targets to zones)."""
        data = await self._store.async_load() or {}
        stored_settings = data.get("settings") or {}
        for key, value in stored_settings.items():
            if key in self.settings:
                self.settings[key] = value
        stored_zones = data.get("zones") or {}
        for zid, zset in self.zone_settings.items():
            # Version 0.1 kept targets globally: use them as zone defaults.
            for key in ZONE_TARGETS:
                if key in stored_settings:
                    zset[key] = stored_settings[key]
            for key, value in (stored_zones.get(zid) or {}).items():
                if key in zset:
                    zset[key] = value
        for zid, state in (data.get("boost") or {}).items():
            if zid in self.zones and state in (BOOST_ACTIVE, BOOST_QUEUED):
                self.zones[zid].boost = state
        for zid in data.get("held_off") or []:
            if zid in self.zones:
                self.zones[zid].held_off = True
                if held_at := (data.get("held_at") or {}).get(zid):
                    self.zones[zid].held_at = dt_util.parse_datetime(held_at)
        for zid, pause in (data.get("pause") or {}).items():
            if zid in self.zones:
                self.zones[zid].pause = pause["kind"]
                self.zones[zid].pause_cheap = pause["cheap"]
        # Keyed by heater: a command belongs to the plug, not to the room.
        force_off = data.get("force_off") or []
        off_sent = data.get("off_sent") or {}
        for zone in self.zones.values():
            zone.force_off = zone.heater in force_off
            if sent := off_sent.get(zone.heater):
                zone.off_sent_at = dt_util.parse_datetime(sent)
        if self.grid_entity:
            self.phase = data.get("phase", PHASE_NORMAL)
            if restored := data.get("restored_at"):
                self.restored_at = dt_util.parse_datetime(restored)
            if self.phase == PHASE_RECOVERY:
                if self.settings[S_MODE] == MODE_TARIFF_OUTAGE:
                    self._begin_recovery(dt_util.utcnow())
                else:
                    self.phase = PHASE_NORMAL

    @callback
    def async_start(self) -> None:
        """Start listening to state changes and the evaluation timer."""
        watched = [eid for eid in (self.tariff_entity, self.grid_entity) if eid]
        heaters: dict[str, Zone] = {}
        for zone in self.zones.values():
            heaters[zone.heater] = zone
            watched.extend([zone.heater, zone.temperature_entity])
            if zone.humidity_entity:
                watched.append(zone.humidity_entity)

        @callback
        def _state_changed(event: Event) -> None:
            if heater_zone := heaters.get(event.data["entity_id"]):
                self._track_external_off(heater_zone, event)
                self._track_external_on(heater_zone, event)
            self.async_request_evaluate()

        @callback
        def _interval(now: datetime) -> None:
            self.async_request_evaluate()

        @callback
        def _started(hass: HomeAssistant) -> None:
            self._started_at = dt_util.utcnow()
            self.async_request_evaluate()

        if watched:
            self._unsubs.append(
                async_track_state_change_event(self.hass, watched, _state_changed)
            )
        self._unsubs.append(
            async_track_time_interval(
                self.hass, _interval, timedelta(seconds=EVAL_INTERVAL_SECONDS)
            )
        )
        self._unsubs.append(async_at_started(self.hass, _started))

    async def async_halt(self) -> None:
        """Stop controlling: no commands are sent after this returns."""
        self._stopped = True
        async with self._lock:  # let a running evaluation finish
            pass

    def controlled_heaters(self, zones: list[Zone] | None = None) -> list[str]:
        """Heaters that are on, or may still be, because of HeatKeeper."""
        now = dt_util.utcnow()
        return [
            z.heater
            for z in (self.zones.values() if zones is None else zones)
            if z.status in (ZONE_HEATING, ZONE_BOOST)
            or z.force_off
            or (self._heater_on(z) and self._off_unconfirmed(z, now))
        ]

    async def async_release(self, zones: list[Zone]) -> None:
        """Switch off what HeatKeeper heats in rooms it is about to lose."""
        heaters = self.controlled_heaters(zones)
        for zone in zones:
            if zone.heater in heaters:
                zone.off_sent_at = dt_util.utcnow()
                await async_turn_off_heater(self.hass, zone.heater)

    async def async_stop(self) -> None:
        """Stop all listeners and flush settings."""
        await self.async_halt()
        for unsub in self._unsubs + self._wakeups:
            unsub()
        self._unsubs.clear()
        self._wakeups.clear()
        if self._start_wakeup:
            self._start_wakeup()
            self._start_wakeup = None
        self._cancel_grid_wakeup()
        # Flush pending changes so a reload does not lose them.
        await self._store.async_save(self._data_to_save())

    def _data_to_save(self) -> dict[str, Any]:
        return {
            "settings": self.settings,
            "zones": self.zone_settings,
            "boost": {z.id: z.boost for z in self.zones.values() if z.boost},
            "held_off": [z.id for z in self.zones.values() if z.held_off],
            "held_at": {
                z.id: z.held_at.isoformat()
                for z in self.zones.values()
                if z.held_off and z.held_at
            },
            "pause": {
                z.id: {"kind": z.pause, "cheap": z.pause_cheap}
                for z in self.zones.values()
                if z.pause
            },
            "force_off": [z.heater for z in self.zones.values() if z.force_off],
            "off_sent": {
                z.heater: z.off_sent_at.isoformat()
                for z in self.zones.values()
                if z.off_sent_at
            },
            "phase": self.phase,
            "restored_at": self.restored_at.isoformat() if self.restored_at else None,
        }

    @callback
    def _save(self) -> None:
        self._store.async_delay_save(self._data_to_save, 1)

    # ------------------------------------------------------------------
    # Public API used by entities
    # ------------------------------------------------------------------

    @callback
    def async_request_evaluate(self) -> None:
        """Schedule an evaluation of all zones."""
        if not self._stopped:
            self.hass.async_create_task(self.async_evaluate())

    async def async_set_setting(self, key: str, value: Any) -> None:
        """Change a global setting."""
        old = self.settings.get(key)
        self.settings[key] = value
        if key == S_MODE and old != value:
            self._on_mode_changed(value)
        self._save()
        await self.async_evaluate()

    async def async_set_global_presence(self, value: bool) -> None:
        """Manually set 'someone home'; this switches automatic mode off."""
        self.settings[S_PRESENCE] = value
        self.settings[S_PRESENCE_AUTO] = False
        self._save()
        await self.async_evaluate()

    async def async_set_zone_setting(self, zone_id: str, key: str, value: Any) -> None:
        """Change a per-zone setting."""
        self.zone_settings[zone_id][key] = value
        if key == Z_ENABLED:
            zone = self.zones[zone_id]
            zone.held_off = False
            zone.pause = None
            if value:
                # In mode off a pending "off" still has to reach the plug.
                if self.settings[S_MODE] != MODE_OFF:
                    zone.force_off = False
            else:
                zone.force_off = True
                zone.boost = None
                zone.recovering = False
                zone.start_after = None
        self._save()
        await self.async_evaluate()

    async def async_start_boost(self, zone_id: str | None = None) -> None:
        """One-shot heat to the zone's boost target, then switch off.

        Without power the request is queued and starts after the grid is back
        and the restore delay has passed.
        """
        state = BOOST_ACTIVE if self._power_available() else BOOST_QUEUED
        for zone in self._select_zones(zone_id):
            if self.zone_settings[zone.id][Z_ENABLED] and not zone.boost:
                zone.boost = state
                zone.held_off = False
                zone.pause = None
        self._save()
        await self.async_evaluate()

    async def async_cancel_boost(self, zone_id: str | None = None) -> None:
        """Cancel a running or queued one-shot heat."""
        for zone in self._select_zones(zone_id):
            if zone.boost:
                zone.boost = None
                zone.force_off = True
        self._save()
        await self.async_evaluate()

    async def async_pause(self, zone_id: str) -> None:
        """Stop heating a room for now; a one-shot heat is cancelled.

        A warm room is paused until it cools down to the switch-on threshold.
        A room still below its target would resume at once that way, so it
        waits for the next tariff zone instead.
        """
        zone = self.zones[zone_id]
        if (
            zone.pause_kind
            or not self.zone_settings[zone_id][Z_ENABLED]
            or self.settings[S_MODE] == MODE_OFF
        ):
            return
        now_local = dt_util.now()
        self.cheap = self._is_cheap(now_local)
        target = self._base_target(zone, now_local)
        temp = self.read_float(zone.temperature_entity)
        warm = target is not None and temp is not None and temp >= target
        zone.pause = PAUSE_WARM if warm else PAUSE_TARIFF
        zone.pause_cheap = self.cheap
        zone.boost = None
        zone.recovering = False
        self._save()
        await self.async_evaluate()

    async def async_unpause(self, zone_id: str) -> None:
        """Return a paused or manually switched off room to normal control."""
        zone = self.zones[zone_id]
        zone.pause = None
        zone.held_off = False
        self._save()
        await self.async_evaluate()

    async def async_resume(self) -> None:
        """Manually resume heating after a power outage."""
        if (
            self.settings[S_MODE] == MODE_TARIFF_OUTAGE
            and self.phase in (PHASE_WAITING, PHASE_PAUSED)
            and self.grid_ok
        ):
            self._begin_recovery(dt_util.utcnow())
            self._save()
        await self.async_evaluate()

    @property
    def boost_on(self) -> bool:
        """True while any zone runs or waits for a one-shot heat."""
        return any(zone.boost for zone in self.zones.values())

    @property
    def global_presence(self) -> bool:
        """'Someone home': manual, or any owned room when automatic."""
        if self.settings[S_PRESENCE_AUTO]:
            owned = [z for z in self.zones.values() if z.own_presence]
            if owned:
                return any(self.zone_settings[z.id][Z_PRESENCE] for z in owned)
        return bool(self.settings[S_PRESENCE])

    def zone_home(self, zone: Zone) -> bool:
        """Presence that applies to a zone."""
        if zone.own_presence:
            return bool(self.zone_settings[zone.id][Z_PRESENCE])
        return self.global_presence

    def pause_until(self, zone: Zone) -> str | None:
        """HH:MM of the next tariff change that ends a pause."""
        if zone.held_off or not zone.pause:
            return None
        key = S_CHEAP_END if zone.pause_cheap else S_CHEAP_START
        return parse_time(self.settings[key]).strftime("%H:%M")

    def pause_below(self, zone: Zone) -> float | None:
        """Temperature that ends a pause of a warm room."""
        if zone.held_off or zone.pause != PAUSE_WARM:
            return None
        target = self._base_target(zone, dt_util.now())
        return None if target is None else round(target - self.settings[S_DELTA], 2)

    @property
    def restore_at(self) -> datetime | None:
        """When heating is allowed again after the grid came back."""
        if self.phase != PHASE_WAITING or self.restored_at is None:
            return None
        return self.restored_at + timedelta(minutes=self.settings[S_RESTORE_DELAY])

    def _select_zones(self, zone_id: str | None) -> list[Zone]:
        if zone_id is None:
            return list(self.zones.values())
        return [self.zones[zone_id]]

    def _on_mode_changed(self, mode: str) -> None:
        # Recovery and pause only exist in mode 3.
        if self.phase in (PHASE_RECOVERY, PHASE_PAUSED):
            self.phase = PHASE_NORMAL
        for zone in self.zones.values():
            zone.recovering = False
            zone.held_off = False
            zone.pause = None
            if mode == MODE_OFF:
                zone.force_off = True
            elif self.zone_settings[zone.id][Z_ENABLED]:
                zone.force_off = False

    @callback
    def _track_external_off(self, zone: Zone, event: Event) -> None:
        """Respect a heater switched off from outside while it was heating.

        Not matched: the answer to our own "off" (the status may already be
        heating again by then), plugs reacting to a power cut, and going
        through unavailable (the plug lost power).
        """
        old = event.data["old_state"]
        new = event.data["new_state"]
        if new is None or new.state != STATE_OFF:
            return
        if old is not None and old.state == STATE_OFF:
            return  # only attributes changed
        now = dt_util.utcnow()
        if (
            old is not None
            and old.state == STATE_ON
            and zone.status in (ZONE_HEATING, ZONE_BOOST)
            and not self._off_unconfirmed(zone, now)
            and not self._grid_unsettled(now)
        ):
            _LOGGER.debug("%s: heater switched off from outside", zone.name)
            zone.held_off = True
            zone.held_at = now
            self._save()
        if zone.off_sent_at or zone.force_off:
            zone.off_sent_at = None
            zone.force_off = False
            self._save()

    @callback
    def _track_external_on(self, zone: Zone, event: Event) -> None:
        """End a pause when someone switches the plug on.

        A late answer to our own command, or a plug switching itself on after
        a power cut, does not count: the pause then switches it off again.
        """
        old = event.data["old_state"]
        new = event.data["new_state"]
        now = dt_util.utcnow()
        if (
            zone.pause
            and old is not None
            and new is not None
            and old.state == STATE_OFF
            and new.state == STATE_ON
            and not self._off_unconfirmed(zone, now)
            and not self._grid_unsettled(now)
        ):
            zone.pause = None
            self._save()

    def _off_unconfirmed(self, zone: Zone, now: datetime) -> bool:
        """True while our "off" may still be on its way to the plug."""
        return zone.off_sent_at is not None and now - zone.off_sent_at < timedelta(
            seconds=OFF_CONFIRM_SECONDS
        )

    def _grid_unsettled(self, now: datetime) -> bool:
        """True while plugs may switch off by themselves because of the grid."""
        if not self.grid_entity:
            return False
        if self._grid_lost_at or self.phase in (PHASE_OUTAGE, PHASE_WAITING):
            return True
        return self._grid_back_at is not None and now - self._grid_back_at < timedelta(
            seconds=GRID_SETTLE_SECONDS
        )

    # ------------------------------------------------------------------
    # Reading external entities
    # ------------------------------------------------------------------

    def _state(self, entity_id: str | None) -> str | None:
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        return state.state if state else None

    def read_float(self, entity_id: str | None) -> float | None:
        """Read a numeric state, None when unavailable."""
        value = self._state(entity_id)
        if value in _BAD_STATES:
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    def _in_startup_grace(self, now: datetime) -> bool:
        return self._started_at is None or now - self._started_at < timedelta(
            seconds=STARTUP_GRACE_SECONDS
        )

    def _read_grid(self, now: datetime) -> bool | None:
        """True = power present, False = outage, None = not known yet."""
        if not self.grid_entity:
            return True
        value = self._state(self.grid_entity)
        if value not in _BAD_STATES:
            on = value.lower() in self.grid_on_states
            if self._grid_lost_at is not None:
                # Even a short cut may make plugs report "off".
                if on and self.grid_ok:
                    self._grid_back_at = now
                self._grid_lost_at = None
                self._cancel_grid_wakeup()
            return on
        # A grid-powered sensor staying unavailable means an outage, a short
        # gap does not; right after HA start it may not have connected yet.
        if self._grid_lost_at is None:
            self._grid_lost_at = now
        lost_until = self._grid_lost_at + timedelta(seconds=GRID_LOST_SECONDS)
        if now < lost_until:
            if self._grid_wakeup is None:
                self._schedule_grid_wakeup(lost_until)
            return None
        return None if self._in_startup_grace(now) else False

    def _power_available(self) -> bool:
        if not self.grid_entity:
            return True
        return self.grid_ok is True and self.phase not in (PHASE_OUTAGE, PHASE_WAITING)

    def _is_cheap(self, now_local: datetime) -> bool:
        if self.tariff_entity:
            value = self._state(self.tariff_entity)
            if value not in _BAD_STATES:
                return value.lower() in self.tariff_cheap_states
        return in_window(
            now_local.time(),
            parse_time(self.settings[S_CHEAP_START]),
            parse_time(self.settings[S_CHEAP_END]),
        )

    def _in_preheat(self, now_local: datetime) -> bool:
        lead = self.settings[S_PREHEAT_LEAD]
        if not lead:
            return False
        end = parse_time(self.settings[S_CHEAP_END])
        end_dt = now_local.replace(
            hour=end.hour, minute=end.minute, second=end.second, microsecond=0
        )
        if end_dt <= now_local:
            end_dt += timedelta(days=1)
        return end_dt - now_local <= timedelta(minutes=lead)

    # ------------------------------------------------------------------
    # Grid state machine
    # ------------------------------------------------------------------

    def _cancel_wakeups(self) -> None:
        for unsub in self._wakeups:
            unsub()
        self._wakeups.clear()

    def _schedule_wakeup(self, when: datetime) -> None:
        @callback
        def _wake(now: datetime) -> None:
            self.async_request_evaluate()

        self._wakeups.append(async_track_point_in_time(self.hass, _wake, when))

    def _schedule_grid_wakeup(self, when: datetime) -> None:
        @callback
        def _wake(now: datetime) -> None:
            self._grid_wakeup = None
            self.async_request_evaluate()

        self._grid_wakeup = async_track_point_in_time(self.hass, _wake, when)

    def _cancel_grid_wakeup(self) -> None:
        if self._grid_wakeup:
            self._grid_wakeup()
            self._grid_wakeup = None

    def _stagger(self, now: datetime, zones: list[Zone]) -> None:
        """Give zones start times spaced by the stagger interval."""
        step = timedelta(seconds=self.settings[S_RESTORE_STAGGER])
        for index, zone in enumerate(zones):
            zone.start_after = now + step * index
            if index:
                self._schedule_wakeup(zone.start_after)

    def _begin_recovery(self, now: datetime) -> None:
        """Mode 3: start zones one by one, each first heating to its outage target."""
        self._cancel_wakeups()
        self.phase = PHASE_RECOVERY
        self.restored_at = None
        enabled = [
            z for z in self.zones.values() if self.zone_settings[z.id][Z_ENABLED]
        ]
        for zone in enabled:
            zone.recovering = self.zone_settings[zone.id][T_OUTAGE] > 0
        self._stagger(now, enabled)

    def _finish_waiting(self, now: datetime) -> None:
        self._cancel_wakeups()
        self.restored_at = None
        queued = [z for z in self.zones.values() if z.boost == BOOST_QUEUED]
        if self.settings[S_MODE] == MODE_TARIFF_OUTAGE:
            if self.settings[S_AUTO_RESTORE]:
                self._begin_recovery(now)
                return
            self.phase = PHASE_PAUSED
        else:
            self.phase = PHASE_RECOVERY if queued else PHASE_NORMAL
        self._stagger(now, queued)

    def _update_grid(self, now: datetime) -> None:
        grid = self._read_grid(now)
        if grid is None:
            return
        self.grid_ok = grid
        if not self.grid_entity:
            return
        if not grid:
            if self.phase != PHASE_OUTAGE:
                _LOGGER.info("Power outage detected")
                self._cancel_wakeups()
                self.phase = PHASE_OUTAGE
                self.restored_at = None
                for zone in self.zones.values():
                    if zone.boost == BOOST_ACTIVE:
                        zone.boost = None
                        # In mode off nothing else would switch it off.
                        zone.force_off = True
                    zone.recovering = False
                    zone.start_after = None
                    # A plug that lost power may report plain "off" before the
                    # grid sensor does: not a decision by anyone, so it must
                    # not stop heating later. An earlier one is kept.
                    if zone.held_at and now - zone.held_at < timedelta(
                        seconds=GRID_SETTLE_SECONDS + GRID_LOST_SECONDS
                    ):
                        zone.held_off = False
                self._save()
            return

        if self.phase == PHASE_OUTAGE:
            _LOGGER.info("Power restored, waiting before heating")
            self.phase = PHASE_WAITING
            self.restored_at = now
            self._grid_back_at = now
            self._save()
        if self.phase == PHASE_WAITING:
            restore_at = self.restore_at
            if restore_at is None or now >= restore_at:
                self._finish_waiting(now)
                self._save()
            elif not self._wakeups:
                self._schedule_wakeup(restore_at)

        if self.phase not in (PHASE_OUTAGE, PHASE_WAITING):
            for zone in self.zones.values():
                if zone.boost == BOOST_QUEUED:
                    zone.boost = BOOST_ACTIVE
                if zone.start_after is not None and now >= zone.start_after:
                    zone.start_after = None

    def _finish_recovery(self) -> None:
        """Leave the recovery phase once no room is still on its way."""
        if self.phase == PHASE_RECOVERY and all(
            z.start_after is None
            # A room that cannot heat must not hold everyone in recovery.
            and (not z.recovering or z.status in (ZONE_NO_SENSOR, ZONE_NO_HEATER))
            for z in self.zones.values()
        ):
            self.phase = PHASE_NORMAL
            self._save()

    # ------------------------------------------------------------------
    # Evaluation
    # ------------------------------------------------------------------

    async def async_evaluate(self) -> None:
        """Evaluate all zones; coalesces concurrent requests."""
        if self._stopped:
            return
        if self._lock.locked():
            self._pending = True
            return
        async with self._lock:
            while True:
                self._pending = False
                await self._evaluate()
                if not self._pending or self._stopped:
                    break

    def _base_target_key(self, zone: Zone, now_local: datetime) -> str | None:
        """Which target the current mode uses; None = day heating off."""
        if self.settings[S_MODE] == MODE_MAINTAIN:
            return T_MAINTAIN
        if self.cheap:
            return T_PREHEAT if self._in_preheat(now_local) else T_NIGHT
        if not self.zone_settings[zone.id][Z_DAY_HEATING]:
            return None
        return T_DAY_HOME if self.zone_home(zone) else T_DAY_AWAY

    def _base_target(self, zone: Zone, now_local: datetime) -> float | None:
        """Target of the current mode; None = do not heat (day heating off)."""
        key = self._base_target_key(zone, now_local)
        return None if key is None else self.zone_settings[zone.id][key]

    def _expire_pause(self, zone: Zone, temp: float | None, now_local: datetime) -> None:
        """End a pause when the tariff zone changed or the room cooled down."""
        if not zone.pause:
            return
        # While the tariff entity is unavailable `cheap` is only a guess.
        known = not self.tariff_entity or (
            self._state(self.tariff_entity) not in _BAD_STATES
        )
        ended = known and self.cheap != zone.pause_cheap
        if zone.pause == PAUSE_WARM and temp is not None:
            target = self._base_target(zone, now_local)
            if target is not None and temp <= target - self.settings[S_DELTA]:
                ended = True
        if ended:
            zone.pause = None
            self._save()

    def _global_status(self, now_local: datetime) -> str:
        mode = self.settings[S_MODE]
        if mode == MODE_OFF:
            return STATUS_OFF
        if mode == MODE_TARIFF_OUTAGE:
            phase_status = {
                PHASE_OUTAGE: STATUS_OUTAGE,
                PHASE_WAITING: STATUS_WAITING,
                PHASE_PAUSED: STATUS_PAUSED,
                PHASE_RECOVERY: STATUS_RECOVERY,
            }.get(self.phase)
            if phase_status:
                return phase_status
        if mode == MODE_MAINTAIN:
            return STATUS_MAINTAIN
        if self.cheap:
            return STATUS_PREHEAT if self._in_preheat(now_local) else STATUS_NIGHT
        return STATUS_DAY

    def _heater_on(self, zone: Zone) -> bool | None:
        value = self._state(zone.heater)
        if value in _BAD_STATES:
            return None
        return value == STATE_ON

    def _decide(self, zone: Zone, now: datetime, now_local: datetime) -> bool | None:
        """Return desired heater state (None = leave as is); sets zone status."""
        zset = self.zone_settings[zone.id]
        mode = self.settings[S_MODE]
        temp = self.read_float(zone.temperature_entity)
        zone.current_temperature = temp
        zone.target = None
        zone.active_target = (
            None if mode == MODE_OFF else self._base_target_key(zone, now_local)
        )
        self._expire_pause(zone, temp, now_local)

        if not zset[Z_ENABLED]:
            zone.status = ZONE_DISABLED
            return False if zone.force_off else None

        waiting_power = bool(self.grid_entity) and self.phase in (
            PHASE_OUTAGE,
            PHASE_WAITING,
        )
        # Just restarted: keep what is running, but start nothing new.
        unknown_grid = self.grid_ok is None and not waiting_power
        staggered = (
            not unknown_grid
            and zone.start_after is not None
            and now < zone.start_after
        )
        if mode == MODE_TARIFF_OUTAGE and (waiting_power or staggered):
            zone.status = ZONE_SCHEDULED if zone.boost else ZONE_BLOCKED
            return False

        if mode != MODE_OFF:
            zone.force_off = False  # normal control takes over

        heater_on = self._heater_on(zone)
        if heater_on is None and (mode != MODE_OFF or zone.boost):
            # Nothing to control: take no slot, keep a pending one-shot heat.
            zone.status = (
                ZONE_SCHEDULED if zone.boost == BOOST_QUEUED else ZONE_NO_HEATER
            )
            return None

        if zone.held_off:
            if not heater_on:
                zone.status = ZONE_MANUAL_OFF
                zone.recovering = False
                if zone.boost:
                    zone.boost = None
                    self._save()
                return None
            if mode != MODE_OFF and self._grid_unsettled(now):
                # Plugs often switch themselves on when power returns.
                zone.status = ZONE_MANUAL_OFF
                return False
            # Someone turned it back on: normal control resumes.
            zone.held_off = False
            self._save()

        if zone.pause and mode != MODE_OFF:
            zone.status = ZONE_PAUSED
            zone.target = self._base_target(zone, now_local)
            return False

        if temp is None:
            if mode == MODE_OFF and zone.boost != BOOST_ACTIVE:
                zone.status = ZONE_OFF
                return False if zone.force_off else None
            # Never heat blind.
            zone.status = ZONE_NO_SENSOR
            return False

        if zone.boost == BOOST_ACTIVE and not staggered:
            zone.force_off = False
            zone.target = zset[T_BOOST]
            zone.active_target = T_BOOST
            if temp < zone.target:
                zone.status = ZONE_BOOST
                desired: bool | None = True
            else:
                # Reached: hand control back. Keep heating only if the mode
                # really needs it, so the plug does not click off and on.
                zone.boost = None
                zone.active_target = (
                    None if mode == MODE_OFF else self._base_target_key(zone, now_local)
                )
                zone.force_off = mode == MODE_OFF
                self._save()
                desired = self._decide_mode(zone, temp, now, now_local, False)
        else:
            current = heater_on
            if self._off_unconfirmed(zone, now):
                current = False
            elif self._command_pending(zone, True, now):
                current = True
            desired = self._decide_mode(zone, temp, now, now_local, current)
            if zone.boost and not desired:
                zone.status = ZONE_SCHEDULED

        if mode == MODE_TARIFF_OUTAGE and unknown_grid and desired and not heater_on:
            zone.status = ZONE_SCHEDULED if zone.boost else ZONE_BLOCKED
            return False
        return desired

    def _decide_mode(
        self,
        zone: Zone,
        temp: float,
        now: datetime,
        now_local: datetime,
        current: bool | None,
    ) -> bool | None:
        """Decision of the current mode; `current` is kept inside the band."""
        zset = self.zone_settings[zone.id]
        mode = self.settings[S_MODE]
        if mode == MODE_OFF:
            zone.status = ZONE_OFF
            return False if zone.force_off else None

        if mode == MODE_TARIFF_OUTAGE and self.phase == PHASE_PAUSED:
            zone.status = ZONE_BLOCKED
            return False

        if zone.recovering:
            zone.target = zset[T_OUTAGE]
            if temp < zone.target:
                zone.status = ZONE_HEATING
                zone.active_target = T_OUTAGE
                return True
            zone.recovering = False

        target = self._base_target(zone, now_local)
        if target is None:
            zone.status = ZONE_DAY_OFF
            return False
        zone.target = target
        delta = self.settings[S_DELTA]
        if temp <= target - delta:
            desired: bool | None = True
        elif temp >= target + delta:
            desired = False
        else:
            desired = current
        zone.status = ZONE_HEATING if desired else ZONE_IDLE
        return desired

    def _command_pending(self, zone: Zone, desired: bool, now: datetime) -> bool:
        """True while the same command was sent recently and not yet confirmed."""
        return (
            zone.last_command is not None
            and zone.last_command[0] == desired
            and now - zone.last_command[1] < timedelta(seconds=COMMAND_RETRY_SECONDS)
        )

    async def _apply(self, zone: Zone, desired: bool | None, now: datetime) -> bool:
        """Switch the heater if needed; True when a command was sent."""
        if desired is None:
            return False
        is_on = self._heater_on(zone)
        if is_on is None:
            return False
        # An "on" still on its way must be overridden even if the plug reads off.
        cancel_on = not desired and self._command_pending(zone, True, now)
        if is_on == desired and not cancel_on:
            zone.last_command = None
            return False
        if self._command_pending(zone, desired, now):
            return False
        zone.last_command = (desired, now)
        if desired:
            zone.off_sent_at = None
            zone.on_attempts += 1
        else:
            zone.off_sent_at = now
            self._save()
        domain = split_entity_id(zone.heater)[0]
        _LOGGER.debug("%s: turning heater %s", zone.name, "on" if desired else "off")
        await self.hass.services.async_call(
            domain,
            SERVICE_TURN_ON if desired else SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: zone.heater},
            blocking=False,
        )
        return True

    async def _safe_apply(self, zone: Zone, desired: bool | None, now: datetime) -> bool:
        try:
            return await self._apply(zone, desired, now)
        except Exception:  # noqa: BLE001 - keep controlling other zones
            _LOGGER.exception("Failed to switch heater %s", zone.heater)
            return False

    def _failed_starts(self, zone: Zone, now: datetime) -> int:
        """Count the start commands the plug has ignored in a row."""
        return max(zone.on_attempts - self._command_pending(zone, True, now), 0)

    def _limit_score(self, zone: Zone) -> float:
        """How much a room needs heat: degrees below target, owners first."""
        score = (zone.target or 0) - (zone.current_temperature or 0)
        if not zone.own_presence:
            score -= self.settings[S_LIMIT_NO_OWNER_PENALTY]
        if zone.boost == BOOST_ACTIVE:
            score += 100  # asked for explicitly
        return score

    def _apply_limit(self, wants: list[Zone], now: datetime) -> list[Zone]:
        """Rooms allowed to heat while the heater limit is on.

        A room that started recently keeps its slot for the minimum run time;
        otherwise a waiting room takes a slot only when it needs heat more than
        a heating one by the swap margin. The limit itself always wins.
        """
        if not self.settings[S_HEATER_LIMIT]:
            return wants
        limit = max(int(self.settings[S_MAX_HEATERS]), 0)
        if len(wants) <= limit:
            return wants

        def rank(zone: Zone) -> tuple[bool, bool, float]:
            running = bool(self._heater_on(zone)) or self._command_pending(
                zone, True, now
            )
            locked = zone.on_since is not None and now - zone.on_since < timedelta(
                minutes=self.settings[S_LIMIT_MIN_RUN]
            )
            margin = self.settings[S_LIMIT_SWAP_MARGIN] if running else 0
            # A plug that keeps ignoring "on" must not hold a slot others need.
            works = self._failed_starts(zone, now) < FAILED_STARTS_LIMIT
            return (works, locked, self._limit_score(zone) + margin)

        return sorted(wants, key=rank, reverse=True)[:limit]

    def _start_allowed(self, now: datetime) -> bool:
        return (
            not self.settings[S_RESTORE_STAGGER]
            or self._next_start is None
            or now >= self._next_start
        )

    def _note_start(self, now: datetime) -> None:
        """Hold further starts for the stagger interval and wake up after it."""
        step = self.settings[S_RESTORE_STAGGER]
        if not step:
            return
        self._next_start = now + timedelta(seconds=step)
        if self._start_wakeup:
            self._start_wakeup()

        @callback
        def _wake(when: datetime) -> None:
            self._start_wakeup = None
            self.async_request_evaluate()

        self._start_wakeup = async_track_point_in_time(
            self.hass, _wake, self._next_start
        )

    async def _evaluate(self) -> None:
        now = dt_util.utcnow()
        now_local = dt_util.now()
        self.cheap = self._is_cheap(now_local)
        self._update_grid(now)

        wants: list[Zone] = []
        for zone in self.zones.values():
            if self._heater_on(zone):
                zone.on_since = zone.on_since or now
                zone.on_attempts = 0
            else:
                zone.on_since = None
            desired = self._decide(zone, now, now_local)
            if desired:
                wants.append(zone)
            else:
                zone.on_attempts = 0
                await self._safe_apply(zone, desired, now)
            if (
                zone.force_off
                and self._heater_on(zone) is False
                and not self._off_unconfirmed(zone, now)
            ):
                zone.force_off = False
                self._save()

        allowed = self._apply_limit(wants, now)
        starts: list[Zone] = []
        for zone in wants:
            if zone not in allowed:
                zone.status = ZONE_QUEUED
                await self._safe_apply(zone, False, now)
            elif self._heater_on(zone) is False:
                starts.append(zone)
            else:
                await self._safe_apply(zone, True, now)

        # Start heaters one by one, the coldest (relative to its target) first,
        # so many rooms switching on together do not hit the supply at once.
        # Plugs that ignored "on" go last, or they would win every start.
        starts.sort(
            key=lambda z: (
                self._failed_starts(z, now),
                (z.current_temperature or 0) - (z.target or 0),
            )
        )
        for zone in starts:
            if not self._command_pending(zone, True, now) and not self._start_allowed(
                now
            ):
                zone.status = ZONE_QUEUED
                continue
            if await self._safe_apply(zone, True, now):
                self._note_start(now)

        # Recovery may have finished in this pass.
        self._finish_recovery()
        self.status = self._global_status(now_local)
        async_dispatcher_send(self.hass, self.signal)
