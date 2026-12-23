"""Behaviour tests for HeatKeeper modes, presence and one-shot heat."""

from __future__ import annotations

from datetime import timedelta

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.heatkeeper import _find_power_sensor
from custom_components.heatkeeper.const import CONF_GRID_ENTITY, CONF_ZONES, DOMAIN

from .conftest import ZONES


async def _select(hass: HomeAssistant, option: str) -> None:
    await hass.services.async_call(
        "select", "select_option",
        {"entity_id": "select.heatkeeper_mode", "option": option}, blocking=True,
    )
    await hass.async_block_till_done()


async def _number(hass: HomeAssistant, entity_id: str, value: float) -> None:
    await hass.services.async_call(
        "number", "set_value", {"entity_id": entity_id, "value": value}, blocking=True
    )
    await hass.async_block_till_done()


async def _switch(hass: HomeAssistant, entity_id: str, on: bool) -> None:
    await hass.services.async_call(
        "switch", "turn_on" if on else "turn_off", {"entity_id": entity_id}, blocking=True
    )
    await hass.async_block_till_done()


async def _set(hass: HomeAssistant, entity_id: str, state: str) -> None:
    hass.states.async_set(entity_id, state)
    await hass.async_block_till_done()


def _state(hass: HomeAssistant, entity_id: str) -> str:
    return hass.states.get(entity_id).state


def _targets(calls, kind: str) -> list[str]:
    return [c.data["entity_id"] for c in calls[kind]]


async def _at(hass: HomeAssistant, freezer: FrozenDateTimeFactory, hhmm: str) -> None:
    hour, minute = map(int, hhmm.split(":"))
    now = dt_util.now()
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    freezer.move_to(target)
    async_fire_time_changed(hass, target)
    await hass.async_block_till_done()


async def _tick(hass: HomeAssistant, freezer: FrozenDateTimeFactory, **delta) -> None:
    freezer.tick(timedelta(**delta))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


ROOM_TARGET = "sensor.heatkeeper_room_zone_target"
KITCHEN_TARGET = "sensor.heatkeeper_kitchen_zone_target"


async def test_entities_and_grouped_names(hass, entry) -> None:
    """Targets live in rooms; presence switch only for rooms with an owner."""
    assert hass.states.get("number.heatkeeper_room_night_target") is not None
    assert hass.states.get("number.heatkeeper_night_target") is None
    assert hass.states.get("switch.heatkeeper_room_presence") is not None
    assert hass.states.get("switch.heatkeeper_kitchen_presence") is None
    assert hass.states.get("switch.heatkeeper_room_day_heating").state == "on"
    assert (
        hass.states.get("time.heatkeeper_cheap_start").attributes["friendly_name"]
        == "HeatKeeper Cheap tariff: start"
    )
    attrs = hass.states.get("sensor.heatkeeper_room_zone_status").attributes
    assert attrs["boost_entity"] == "switch.heatkeeper_room_boost"
    assert attrs["presence_entity"] == "switch.heatkeeper_room_presence"
    kitchen = hass.states.get("sensor.heatkeeper_kitchen_zone_status").attributes
    assert kitchen["presence_entity"] == "switch.heatkeeper_presence"


async def test_mode_off_does_nothing(hass, entry, calls) -> None:
    """Default mode is off and heaters are left alone."""
    assert _state(hass, "select.heatkeeper_mode") == "off"
    assert _state(hass, "sensor.heatkeeper_status") == "off"
    assert not calls["on"]


async def test_mode1_hysteresis_per_room(hass, entry, calls) -> None:
    """Each room keeps its own target with the shared delta."""
    await _number(hass, "number.heatkeeper_kitchen_maintain_target", 19)
    await _select(hass, "maintain")  # room 21 +-0.5, kitchen 19, temp 20
    assert _targets(calls, "on") == ["input_boolean.h1"]
    await _set(hass, "input_boolean.h1", "on")
    await _set(hass, "sensor.t1", "21.2")  # inside band while on -> keep heating
    assert _targets(calls, "off") == []
    await _set(hass, "sensor.t1", "21.5")
    assert _targets(calls, "off") == ["input_boolean.h1"]
    assert _state(hass, ROOM_TARGET) == "21.0"
    assert _state(hass, KITCHEN_TARGET) == "19.0"


async def test_disable_zone(hass, entry, calls) -> None:
    """Disabling a room switches its heater off once."""
    await _select(hass, "maintain")
    await _set(hass, "input_boolean.h1", "on")
    await _switch(hass, "switch.heatkeeper_room_enabled", False)
    assert "input_boolean.h1" in _targets(calls, "off")
    assert _state(hass, "sensor.heatkeeper_room_zone_status") == "disabled"


ROOM_STATUS = "sensor.heatkeeper_room_zone_status"


async def _no_stagger(hass: HomeAssistant) -> None:
    """Start heaters at once; for tests about other logic."""
    await _number(hass, "number.heatkeeper_restore_stagger", 0)


async def _heating_room(hass, calls) -> None:
    """Room heating in maintain mode; the kitchen stays out of the way."""
    await _no_stagger(hass)
    await _number(hass, "number.heatkeeper_kitchen_maintain_target", 19)
    await _select(hass, "maintain")
    await _set(hass, "input_boolean.h1", "on")
    calls["on"].clear()
    calls["off"].clear()
    assert _state(hass, ROOM_STATUS) == "heating"


async def test_external_off_is_respected(hass, entry, calls, freezer) -> None:
    """A heater switched off from outside stays off, even in a cold room."""
    await _heating_room(hass, calls)
    await _set(hass, "input_boolean.h1", "off")
    await _set(hass, "sensor.t1", "15.0")
    await _tick(hass, freezer, minutes=5)
    assert _targets(calls, "on") == []
    assert _state(hass, ROOM_STATUS) == "manual_off"


async def test_turning_back_on_resumes_control(hass, entry, calls) -> None:
    """After the plug is turned on again the normal cycle applies."""
    await _heating_room(hass, calls)
    await _set(hass, "input_boolean.h1", "off")
    await _set(hass, "input_boolean.h1", "on")
    assert _state(hass, ROOM_STATUS) == "heating"
    await _set(hass, "sensor.t1", "21.5")
    assert _targets(calls, "off") == ["input_boolean.h1"]
    await _set(hass, "input_boolean.h1", "off")  # our own off is not a manual one
    assert _state(hass, ROOM_STATUS) == "idle"
    await _set(hass, "sensor.t1", "20.5")
    assert _targets(calls, "on") == ["input_boolean.h1"]


async def test_mode_change_resumes_heating(hass, entry, calls) -> None:
    """Changing the mode clears a manual off."""
    await _heating_room(hass, calls)
    await _set(hass, "input_boolean.h1", "off")
    await _select(hass, "tariff")
    assert "input_boolean.h1" in _targets(calls, "on")


async def test_external_off_cancels_boost_and_boost_overrides(hass, entry, calls) -> None:
    """Off during one-shot heat cancels it; a new one-shot heat heats again."""
    await _no_stagger(hass)
    await _number(hass, "number.heatkeeper_room_maintain_target", 15)
    await _select(hass, "maintain")
    await _switch(hass, "switch.heatkeeper_room_boost", True)
    await _set(hass, "input_boolean.h1", "on")
    calls["on"].clear()
    await _set(hass, "input_boolean.h1", "off")
    assert _state(hass, ROOM_STATUS) == "manual_off"
    assert _state(hass, "switch.heatkeeper_room_boost") == "off"
    assert _targets(calls, "on") == []
    await _switch(hass, "switch.heatkeeper_room_boost", True)
    assert _targets(calls, "on") == ["input_boolean.h1"]


async def test_plug_power_loss_is_not_manual_off(hass, entry, calls) -> None:
    """A plug that went unavailable and came back off is turned on again."""
    await _heating_room(hass, calls)
    await _set(hass, "input_boolean.h1", "unavailable")
    await _set(hass, "input_boolean.h1", "off")
    assert _targets(calls, "on") == ["input_boolean.h1"]


async def test_outage_clears_manual_off(hass, entry, calls) -> None:
    """A plug reporting off right before an outage is detected does not stay held."""
    await _heating_room(hass, calls)
    await _set(hass, "input_boolean.h1", "off")
    assert _state(hass, ROOM_STATUS) == "manual_off"
    await _set(hass, "binary_sensor.grid", "off")
    await _set(hass, "binary_sensor.grid", "on")
    assert _state(hass, ROOM_STATUS) != "manual_off"


async def test_manual_off_survives_reload(hass, entry, calls) -> None:
    """The decision to keep a heater off is persisted."""
    await _heating_room(hass, calls)
    await _set(hass, "input_boolean.h1", "off")
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _targets(calls, "on") == []
    assert _state(hass, ROOM_STATUS) == "manual_off"


KITCHEN_STATUS = "sensor.heatkeeper_kitchen_zone_status"


async def test_heaters_start_one_by_one(hass, entry, calls, freezer) -> None:
    """Rooms needing heat together start spaced by the stagger, coldest first."""
    await _set(hass, "sensor.t2", "18.0")  # kitchen is colder than the room
    await _select(hass, "maintain")
    assert _targets(calls, "on") == ["input_boolean.h2"]
    assert _state(hass, ROOM_STATUS) == "queued"
    await _set(hass, "input_boolean.h2", "on")
    await _tick(hass, freezer, seconds=10)
    assert _targets(calls, "on") == ["input_boolean.h2"]
    await _tick(hass, freezer, seconds=21)
    assert _targets(calls, "on") == ["input_boolean.h2", "input_boolean.h1"]
    await _set(hass, "input_boolean.h1", "on")
    assert _state(hass, ROOM_STATUS) == "heating"
    assert _state(hass, KITCHEN_STATUS) == "heating"


async def test_stagger_zero_starts_together(hass, entry, calls) -> None:
    """With the stagger set to 0 every heater starts at once."""
    await _number(hass, "number.heatkeeper_restore_stagger", 0)
    await _select(hass, "maintain")
    assert sorted(_targets(calls, "on")) == ["input_boolean.h1", "input_boolean.h2"]


async def _limit(hass: HomeAssistant, max_heaters: int) -> None:
    await _number(hass, "number.heatkeeper_max_heaters", max_heaters)
    await _switch(hass, "switch.heatkeeper_heater_limit", True)


async def test_limit_heats_neediest_room(hass, entry, calls) -> None:
    """With a limit of 1 only the room furthest below its target heats."""
    await _no_stagger(hass)
    await _limit(hass, 1)
    await _set(hass, "sensor.t2", "18.0")  # kitchen 3 below, minus 1 for no owner
    await _select(hass, "maintain")
    assert _targets(calls, "on") == ["input_boolean.h2"]
    assert _state(hass, ROOM_STATUS) == "queued"


async def test_limit_rotates_after_min_run(hass, entry, calls, freezer) -> None:
    """A colder waiting room takes the slot, but not before the minimum run time."""
    await _no_stagger(hass)
    await _limit(hass, 1)
    await _set(hass, "sensor.t2", "18.0")
    await _select(hass, "maintain")
    await _set(hass, "input_boolean.h2", "on")
    await _set(hass, "sensor.t1", "17.0")  # room now needs heat more
    await _tick(hass, freezer, minutes=5)
    assert _targets(calls, "off") == []
    await _tick(hass, freezer, minutes=6)
    assert _targets(calls, "off") == ["input_boolean.h2"]
    assert _targets(calls, "on") == ["input_boolean.h2", "input_boolean.h1"]
    assert _state(hass, KITCHEN_STATUS) == "queued"


async def test_limit_cuts_running_heaters_at_once(hass, entry, calls) -> None:
    """Turning the limit on switches extra heaters off, even recently started ones."""
    await _no_stagger(hass)
    await _select(hass, "maintain")
    await _set(hass, "input_boolean.h1", "on")
    await _set(hass, "input_boolean.h2", "on")
    await _limit(hass, 1)
    # Same deficit: the kitchen has no owner, so it gives way.
    assert _targets(calls, "off") == ["input_boolean.h2"]
    assert _state(hass, ROOM_STATUS) == "heating"
    await _number(hass, "number.heatkeeper_max_heaters", 0)
    assert _targets(calls, "off") == ["input_boolean.h2", "input_boolean.h1"]


async def test_limit_settings_from_ui(hass, entry, calls, freezer) -> None:
    """No-owner handicap and min run time come from the number entities."""
    await _no_stagger(hass)
    await _number(hass, "number.heatkeeper_limit_no_owner_penalty", 0)
    await _number(hass, "number.heatkeeper_limit_min_run", 0)
    await _limit(hass, 1)
    await _set(hass, "sensor.t2", "19.5")  # kitchen 1.5 below, room 1.0 below
    await _select(hass, "maintain")
    assert _targets(calls, "on") == ["input_boolean.h2"]  # 1° handicap would pick the room
    await _set(hass, "input_boolean.h2", "on")
    await _set(hass, "sensor.t1", "19.0")  # room 2.0 below: swaps at once
    await _tick(hass, freezer, seconds=30)
    assert _targets(calls, "off") == ["input_boolean.h2"]
    assert _targets(calls, "on") == ["input_boolean.h2", "input_boolean.h1"]


async def test_limit_off_restores_all(hass, entry, calls) -> None:
    """Switching the limit off lets every room heat again."""
    await _no_stagger(hass)
    await _limit(hass, 0)
    await _select(hass, "maintain")
    assert _targets(calls, "on") == []
    await _switch(hass, "switch.heatkeeper_heater_limit", False)
    assert sorted(_targets(calls, "on")) == ["input_boolean.h1", "input_boolean.h2"]


async def test_mode2_schedule_and_presence(hass, entry, calls, freezer) -> None:
    """Night, pre-morning boost, and day targets from room / global presence."""
    await _select(hass, "tariff")
    await _at(hass, freezer, "02:00")
    assert _state(hass, "sensor.heatkeeper_status") == "night"
    assert _state(hass, "binary_sensor.heatkeeper_cheap_tariff") == "on"
    assert _state(hass, ROOM_TARGET) == "21.0"

    await _at(hass, freezer, "06:00")  # 60 min before 07:00, lead is 90
    assert _state(hass, "sensor.heatkeeper_status") == "preheat"
    assert _state(hass, ROOM_TARGET) == "23.0"

    await _at(hass, freezer, "12:00")
    assert _state(hass, "sensor.heatkeeper_status") == "day"
    assert _state(hass, ROOM_TARGET) == "21.0"

    # Room owner leaves: only the room drops to its away target.
    await _switch(hass, "switch.heatkeeper_room_presence", False)
    assert _state(hass, ROOM_TARGET) == "17.0"
    assert _state(hass, KITCHEN_TARGET) == "21.0"

    # Kitchen follows the global switch...
    await _switch(hass, "switch.heatkeeper_presence", False)
    assert _state(hass, KITCHEN_TARGET) == "17.0"
    # ...which in auto mode means "any owned room is home".
    await _switch(hass, "switch.heatkeeper_presence_auto", True)
    assert _state(hass, "switch.heatkeeper_presence") == "off"
    await _switch(hass, "switch.heatkeeper_room_presence", True)
    assert _state(hass, "switch.heatkeeper_presence") == "on"
    assert _state(hass, KITCHEN_TARGET) == "21.0"
    # Manual change turns auto off.
    await _switch(hass, "switch.heatkeeper_presence", False)
    assert _state(hass, "switch.heatkeeper_presence_auto") == "off"
    assert _state(hass, KITCHEN_TARGET) == "17.0"


async def test_day_heating_off_heats_only_at_night(hass, entry, calls, freezer) -> None:
    """With day heating off the room is not heated in the expensive zone."""
    await _switch(hass, "switch.heatkeeper_room_day_heating", False)
    await _at(hass, freezer, "12:00")
    await _select(hass, "tariff")
    assert _state(hass, "sensor.heatkeeper_room_zone_status") == "day_off"
    assert _targets(calls, "on") == ["input_boolean.h2"]
    await _at(hass, freezer, "02:00")
    assert _state(hass, "sensor.heatkeeper_room_zone_status") == "heating"
    assert "input_boolean.h1" in _targets(calls, "on")


async def test_mode2_tariff_entity(hass, entry, calls, freezer) -> None:
    """A tariff select with peak/offpeak decides the cheap zone."""
    options = dict(entry.options) | {"tariff_entity": "select.daily_energy"}
    hass.states.async_set("select.daily_energy", "peak")
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    await _select(hass, "tariff")
    await _at(hass, freezer, "02:00")
    assert _state(hass, "sensor.heatkeeper_status") == "day"
    await _set(hass, "select.daily_energy", "offpeak")
    assert _state(hass, "sensor.heatkeeper_status") == "night"


async def test_boost_switch_turns_itself_off(hass, entry, calls) -> None:
    """One-shot heat runs to the room's boost target, then the switch is off."""
    await _switch(hass, "switch.heatkeeper_room_boost", True)
    assert _targets(calls, "on") == ["input_boolean.h1"]
    assert _state(hass, "sensor.heatkeeper_room_zone_status") == "boost"
    assert _state(hass, "switch.heatkeeper_boost") == "on"
    await _set(hass, "input_boolean.h1", "on")
    await _set(hass, "sensor.t1", "22.1")
    assert _targets(calls, "off") == ["input_boolean.h1"]
    assert _state(hass, "switch.heatkeeper_room_boost") == "off"
    assert _state(hass, "switch.heatkeeper_boost") == "off"
    await _set(hass, "input_boolean.h1", "off")
    await _set(hass, "sensor.t1", "19")
    assert _targets(calls, "on") == ["input_boolean.h1"]  # mode off: no re-heating


async def test_boost_all_and_cancel(hass, entry, calls) -> None:
    """The global switch starts and cancels every room."""
    await _no_stagger(hass)
    await _switch(hass, "switch.heatkeeper_boost", True)
    assert set(_targets(calls, "on")) == {"input_boolean.h1", "input_boolean.h2"}
    await _set(hass, "input_boolean.h1", "on")
    await _set(hass, "input_boolean.h2", "on")
    await _switch(hass, "switch.heatkeeper_boost", False)
    assert set(_targets(calls, "off")) == {"input_boolean.h1", "input_boolean.h2"}
    assert _state(hass, "switch.heatkeeper_room_boost") == "off"


async def test_boost_queued_without_power(hass, entry, calls, freezer) -> None:
    """Boost requested during an outage starts after power + delay."""
    await _tick(hass, freezer, minutes=5)  # leave startup grace
    await _set(hass, "binary_sensor.grid", "off")
    await _set(hass, "input_boolean.h1", "unavailable")
    await _switch(hass, "switch.heatkeeper_room_boost", True)
    assert _state(hass, "switch.heatkeeper_room_boost") == "on"
    assert _state(hass, "sensor.heatkeeper_room_zone_status") == "scheduled"

    await _set(hass, "binary_sensor.grid", "on")
    await _set(hass, "input_boolean.h1", "off")
    assert not calls["on"]
    assert _state(hass, "sensor.heatkeeper_room_zone_status") == "scheduled"
    await _tick(hass, freezer, minutes=5, seconds=1)
    assert _targets(calls, "on") == ["input_boolean.h1"]
    assert _state(hass, "sensor.heatkeeper_room_zone_status") == "boost"


async def test_active_boost_cancelled_by_outage(hass, entry, calls, freezer) -> None:
    """A running boost is cancelled when the power goes out."""
    await _tick(hass, freezer, minutes=5)
    await _switch(hass, "switch.heatkeeper_room_boost", True)
    await _set(hass, "binary_sensor.grid", "unavailable")
    await _tick(hass, freezer, seconds=31)  # longer than a sensor blip
    assert _state(hass, "switch.heatkeeper_room_boost") == "off"


async def test_mode3_outage_and_auto_restore(hass, entry, calls, freezer) -> None:
    """Outage blocks heating, restore waits, then staggered recovery heat."""
    await _tick(hass, freezer, minutes=5)
    await _at(hass, freezer, "12:00")
    await _set(hass, "sensor.t1", "19.0")
    await _set(hass, "sensor.t2", "19.0")
    await _number(hass, "number.heatkeeper_kitchen_outage_target", 19.5)
    await _select(hass, "tariff_outage")
    assert _state(hass, "sensor.heatkeeper_status") == "day"
    calls["on"].clear()

    await _set(hass, "binary_sensor.grid", "unavailable")
    await _set(hass, "input_boolean.h1", "unavailable")
    await _set(hass, "input_boolean.h2", "unavailable")
    await _tick(hass, freezer, seconds=31)  # longer than a sensor blip
    assert _state(hass, "sensor.heatkeeper_status") == "outage"
    assert _state(hass, "binary_sensor.heatkeeper_grid") == "off"

    # Power back: plugs come up "on" by themselves -> forced off, then wait.
    await _set(hass, "binary_sensor.grid", "on")
    await _set(hass, "input_boolean.h1", "on")
    await _set(hass, "input_boolean.h2", "on")
    assert _state(hass, "sensor.heatkeeper_status") == "waiting"
    assert sorted(_targets(calls, "off")) == ["input_boolean.h1", "input_boolean.h2"]
    assert _state(hass, "sensor.heatkeeper_restore_at") not in ("unknown", None)
    await _set(hass, "input_boolean.h1", "off")
    await _set(hass, "input_boolean.h2", "off")
    assert not calls["on"]

    # After the 5 minute delay the first room starts, the second 30 s later.
    await _tick(hass, freezer, minutes=5, seconds=1)
    assert _state(hass, "sensor.heatkeeper_status") == "recovery"
    assert _targets(calls, "on") == ["input_boolean.h1"]
    assert _state(hass, ROOM_TARGET) == "20.0"
    await _tick(hass, freezer, seconds=31)
    assert _targets(calls, "on") == ["input_boolean.h1", "input_boolean.h2"]
    assert _state(hass, KITCHEN_TARGET) == "19.5"

    # Recovery targets reached -> back to normal day maintenance.
    await _set(hass, "input_boolean.h1", "on")
    await _set(hass, "input_boolean.h2", "on")
    await _set(hass, "sensor.t1", "20.5")
    await _set(hass, "sensor.t2", "20.5")
    assert _state(hass, "sensor.heatkeeper_status") == "day"
    assert _state(hass, ROOM_TARGET) == "21.0"


async def test_mode3_manual_resume(hass, entry, calls, freezer) -> None:
    """Without auto restore heating stays paused until the resume button."""
    await _tick(hass, freezer, minutes=5)
    await _switch(hass, "switch.heatkeeper_auto_restore", False)
    await _number(hass, "number.heatkeeper_restore_delay", 0)
    await _select(hass, "tariff_outage")
    await _set(hass, "binary_sensor.grid", "off")
    await _set(hass, "binary_sensor.grid", "on")
    assert _state(hass, "sensor.heatkeeper_status") == "paused"
    calls["on"].clear()
    await _tick(hass, freezer, minutes=1)
    assert not calls["on"]

    await hass.services.async_call(
        "button", "press", {"entity_id": "button.heatkeeper_resume"}, blocking=True
    )
    await hass.async_block_till_done()
    assert _state(hass, "sensor.heatkeeper_status") == "recovery"
    assert _targets(calls, "on") == ["input_boolean.h1"]


async def test_grid_ignored_for_heating_in_mode2(hass, entry, calls, freezer) -> None:
    """Regular heating only checks the grid in mode 3."""
    await _no_stagger(hass)
    await _tick(hass, freezer, minutes=5)
    await _set(hass, "binary_sensor.grid", "off")
    await _select(hass, "maintain")
    assert set(_targets(calls, "on")) == {"input_boolean.h1", "input_boolean.h2"}


async def test_settings_persist(hass, entry, calls) -> None:
    """Settings survive a reload."""
    await _number(hass, "number.heatkeeper_room_night_target", 22.5)
    await _select(hass, "maintain")
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _state(hass, "number.heatkeeper_room_night_target") == "22.5"
    assert _state(hass, "select.heatkeeper_mode") == "maintain"


async def test_migrates_v01_settings_and_entities(hass: HomeAssistant, hass_storage) -> None:
    """Global targets from 0.1 become room targets; old entities are removed."""
    config = MockConfigEntry(
        domain=DOMAIN,
        title="HeatKeeper",
        data={},
        options={CONF_ZONES: ZONES, CONF_GRID_ENTITY: "binary_sensor.grid"},
    )
    config.add_to_hass(hass)
    hass_storage[f"{DOMAIN}.{config.entry_id}"] = {
        "version": 1,
        "key": f"{DOMAIN}.{config.entry_id}",
        "data": {"settings": {"mode": "tariff", "night_target": 22.5}, "zones": {}},
    }
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "number", DOMAIN, f"{config.entry_id}_night_target", config_entry=config
    )
    registry.async_get_or_create(
        "button", DOMAIN, f"{config.entry_id}_z1_boost", config_entry=config
    )
    hass.states.async_set("sensor.t1", "20")
    hass.states.async_set("sensor.t2", "20")
    assert await hass.config_entries.async_setup(config.entry_id)
    await hass.async_block_till_done()
    assert _state(hass, "number.heatkeeper_room_night_target") == "22.5"
    assert _state(hass, "number.heatkeeper_kitchen_night_target") == "22.5"
    assert registry.async_get_entity_id("number", DOMAIN, f"{config.entry_id}_night_target") is None
    assert registry.async_get_entity_id("button", DOMAIN, f"{config.entry_id}_z1_boost") is None
    assert registry.async_get_entity_id("switch", DOMAIN, f"{config.entry_id}_z1_boost")


# Regression tests: command latency, unavailable devices, unload and restart.

H1 = "input_boolean.h1"
H2 = "input_boolean.h2"
STATUS = "sensor.heatkeeper_status"
GRID = "binary_sensor.grid"


async def _outage_mode(hass, calls, freezer) -> None:
    """Room heating in tariff + outages mode, after the startup grace."""
    await _tick(hass, freezer, minutes=5)
    await _no_stagger(hass)
    await _select(hass, "tariff_outage")
    await _set(hass, H1, "on")
    calls["on"].clear()
    calls["off"].clear()


async def test_own_off_confirmed_late_is_not_manual(hass, entry, calls) -> None:
    """A re-evaluation before the plug confirms must not turn our off into manual."""
    await _heating_room(hass, calls)
    await _set(hass, "sensor.t1", "21.5")
    assert _targets(calls, "off") == [H1]
    await _set(hass, "sensor.t1", "21.4")  # in band, plug still "on"
    assert _state(hass, ROOM_STATUS) == "idle"
    await _set(hass, H1, "off")
    assert _state(hass, ROOM_STATUS) == "idle"
    await _set(hass, "sensor.t1", "20.0")
    assert _targets(calls, "on") == [H1]


async def test_own_off_confirmed_after_room_got_cold(hass, entry, calls) -> None:
    """Heat is needed again before the off lands: still ours, then on again."""
    await _heating_room(hass, calls)
    await _set(hass, "sensor.t1", "21.5")
    await _set(hass, "sensor.t1", "19.0")
    await _set(hass, H1, "off")
    assert _state(hass, ROOM_STATUS) != "manual_off"
    assert _targets(calls, "on") == [H1]


async def test_manual_off_after_confirm_window(hass, entry, calls, freezer) -> None:
    """An off we sent long ago does not excuse a later manual one."""
    await _heating_room(hass, calls)
    await _set(hass, "sensor.t1", "21.5")
    await _set(hass, "sensor.t1", "19.0")  # the off got lost, keep heating
    await _tick(hass, freezer, seconds=91)
    await _set(hass, H1, "off")
    assert _state(hass, ROOM_STATUS) == "manual_off"


async def test_pending_on_is_kept_inside_band(hass, entry, calls) -> None:
    """An "on" still on its way counts as heating."""
    await _no_stagger(hass)
    await _select(hass, "maintain")
    await _set(hass, "sensor.t1", "20.8")
    assert _state(hass, ROOM_STATUS) == "heating"


async def test_pending_on_is_cancelled(hass, entry, calls, freezer) -> None:
    """Mode off right after "on" was sent still sends "off"."""
    await _no_stagger(hass)
    await _select(hass, "maintain")
    await _select(hass, "off")
    assert H1 in _targets(calls, "off")
    calls["off"].clear()
    await _set(hass, H1, "on")  # the late "on" lands anyway
    await _tick(hass, freezer, seconds=61)
    assert _targets(calls, "off") == [H1]


async def test_boost_reached_keeps_heating_if_mode_needs_it(hass, entry, calls) -> None:
    """No off/on click when the normal target is above the boost target."""
    await _heating_room(hass, calls)
    await _number(hass, "number.heatkeeper_room_maintain_target", 23)
    await _set(hass, "sensor.t1", "22.2")
    await _switch(hass, "switch.heatkeeper_room_boost", True)
    assert _state(hass, "switch.heatkeeper_room_boost") == "off"
    assert _targets(calls, "off") == []
    assert _state(hass, ROOM_STATUS) == "heating"


async def test_mode_off_waits_for_unavailable_plug(hass, entry, calls, freezer) -> None:
    """Mode off reaches a plug that was away, also across a reload."""
    await _heating_room(hass, calls)
    await _set(hass, H1, "unavailable")
    await _select(hass, "off")
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await _set(hass, H1, "on")
    assert H1 in _targets(calls, "off")


async def test_mode_off_retries_until_seen_off(hass, entry, calls, freezer) -> None:
    """A lost command is re-sent; once off, a manual on is left alone."""
    await _heating_room(hass, calls)
    await _select(hass, "off")
    await _tick(hass, freezer, seconds=61)
    assert _targets(calls, "off") == [H1, H1]
    await _set(hass, H1, "off")
    calls["off"].clear()
    await _set(hass, H1, "on")  # the user
    await _tick(hass, freezer, minutes=5)
    assert _targets(calls, "off") == []


async def test_heating_mode_drops_pending_off(hass, entry, calls) -> None:
    """Resuming control forgets an off that never reached the plug."""
    await _heating_room(hass, calls)
    await _set(hass, H1, "unavailable")
    await _select(hass, "off")
    await _select(hass, "maintain")
    await _set(hass, H1, "on")
    assert _targets(calls, "off") == []


async def test_mode_off_without_sensor_leaves_heater(hass, entry, calls) -> None:
    """A dead sensor does not switch off a user's heater in mode off."""
    await _set(hass, H1, "on")
    calls["off"].clear()
    await _set(hass, "sensor.t1", "unavailable")
    assert _targets(calls, "off") == []
    assert _state(hass, ROOM_STATUS) == "off"


async def test_unavailable_plug_takes_no_limit_slot(hass, entry, calls) -> None:
    """The limit slot goes to a room that can actually heat."""
    await _no_stagger(hass)
    await _limit(hass, 1)
    await _set(hass, "sensor.t1", "15")
    await _set(hass, H1, "unavailable")
    await _select(hass, "maintain")
    assert _targets(calls, "on") == [H2]
    assert _state(hass, ROOM_STATUS) == "no_heater"


async def test_ignoring_plug_does_not_starve_starts(hass, entry, calls, freezer) -> None:
    """A plug that never confirms does not win every start."""
    await _number(hass, "number.heatkeeper_restore_stagger", 60)
    await _set(hass, "sensor.t1", "15")
    await _select(hass, "maintain")
    await _tick(hass, freezer, seconds=61)
    assert _targets(calls, "on") == [H1, H2]


async def test_ignoring_plug_gives_up_limit_slot(hass, entry, calls, freezer) -> None:
    """After three ignored commands another room gets the only slot."""
    await _no_stagger(hass)
    await _limit(hass, 1)
    await _set(hass, "sensor.t1", "15")
    await _select(hass, "maintain")
    for _ in range(2):
        await _tick(hass, freezer, seconds=61)
    assert H2 not in _targets(calls, "on")
    await _tick(hass, freezer, seconds=61)
    assert H2 in _targets(calls, "on")


@pytest.mark.parametrize("mode", ["maintain", "tariff"])
async def test_plug_off_after_power_returns(hass, entry, calls, freezer, mode) -> None:
    """A late plain "off" after a power cut is not a manual one."""
    await _tick(hass, freezer, minutes=5)
    await _number(hass, "number.heatkeeper_restore_delay", 0)
    await _heating_room(hass, calls)
    await _select(hass, mode)
    await _set(hass, GRID, "off")
    await _set(hass, GRID, "on")
    await _set(hass, H1, "off")
    assert _state(hass, ROOM_STATUS) != "manual_off"


async def test_manual_off_after_grid_settled(hass, entry, calls, freezer) -> None:
    """Two minutes after power returned a manual off counts again."""
    await _tick(hass, freezer, minutes=5)
    await _number(hass, "number.heatkeeper_restore_delay", 0)
    await _heating_room(hass, calls)
    await _set(hass, GRID, "off")
    await _set(hass, GRID, "on")
    await _tick(hass, freezer, seconds=121)
    await _set(hass, H1, "off")
    assert _state(hass, ROOM_STATUS) == "manual_off"


async def test_removed_room_is_switched_off(hass, entry, calls) -> None:
    """A heater no room uses any more is not left heating."""
    await _heating_room(hass, calls)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_ZONES: ZONES[1:]}
    )
    await hass.async_block_till_done()
    assert _targets(calls, "off") == [H1]


async def test_changed_heater_is_switched_off(hass, entry, calls) -> None:
    """The old plug of a room is switched off when another is chosen."""
    await _heating_room(hass, calls)
    hass.states.async_set("input_boolean.h3", "off")
    zones = [{**ZONES[0], "heater": "input_boolean.h3"}, ZONES[1]]
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_ZONES: zones}
    )
    await hass.async_block_till_done()
    assert _targets(calls, "off") == [H1]


async def test_disabled_entry_switches_heaters_off(hass, entry, calls) -> None:
    """Disabling the integration does not leave heaters on."""
    await _heating_room(hass, calls)
    await hass.config_entries.async_set_disabled_by(
        entry.entry_id, ConfigEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert _targets(calls, "off") == [H1]


async def test_removed_entry_switches_heaters_off(hass, entry, calls) -> None:
    """Removing the integration does not leave heaters on."""
    await _heating_room(hass, calls)
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert _targets(calls, "off") == [H1]


async def test_reload_keeps_heating(hass, entry, calls) -> None:
    """An ordinary reload sends no off."""
    await _heating_room(hass, calls)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _targets(calls, "off") == []


async def test_removal_leaves_users_heater(hass, entry, calls) -> None:
    """A heater the user turned on in mode off is not touched on removal."""
    await _set(hass, H1, "on")
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert _targets(calls, "off") == []


@pytest.mark.parametrize("change", ["disable", "no_sensor", "no_heater"])
async def test_recovery_does_not_stick(hass, entry, calls, freezer, change) -> None:
    """A room that cannot heat does not hold the recovery phase."""
    await _tick(hass, freezer, minutes=5)
    await _select(hass, "tariff_outage")
    await _set(hass, "sensor.t1", "15")
    await _set(hass, "sensor.t2", "22")
    await _set(hass, GRID, "off")
    await _set(hass, GRID, "on")
    await _tick(hass, freezer, minutes=6)
    assert _state(hass, STATUS) == "recovery"
    if change == "disable":
        await _switch(hass, "switch.heatkeeper_room_enabled", False)
    elif change == "no_sensor":
        await _set(hass, "sensor.t1", "unavailable")
    else:
        await _set(hass, H1, "unavailable")
    await _tick(hass, freezer, minutes=1)
    assert _state(hass, STATUS) != "recovery"


async def test_grid_blip_is_not_an_outage(hass, entry, calls, freezer) -> None:
    """A short unavailable grid sensor changes nothing."""
    await _outage_mode(hass, calls, freezer)
    await _set(hass, GRID, "unavailable")
    await _tick(hass, freezer, seconds=20)
    assert _state(hass, STATUS) != "outage"
    await _set(hass, GRID, "on")
    await _tick(hass, freezer, seconds=20)
    assert _state(hass, STATUS) != "outage"
    assert _targets(calls, "off") == []


async def test_grid_unavailable_becomes_outage(hass, entry, calls, freezer) -> None:
    """After 30 s of unavailable it is an outage, without any other event."""
    await _outage_mode(hass, calls, freezer)
    await _set(hass, GRID, "unavailable")
    await _tick(hass, freezer, seconds=30)
    assert _state(hass, STATUS) == "outage"


@pytest.mark.parametrize(
    ("temp", "expected"), [("20.0", []), ("25.0", [H1]), ("unavailable", [H1])]
)
async def test_restart_with_unknown_grid(
    hass, entry, calls, freezer, temp, expected
) -> None:
    """Until the grid is known keep running heaters, start none."""
    await _outage_mode(hass, calls, freezer)
    hass.states.async_set(GRID, "unavailable")
    hass.states.async_set("sensor.t1", temp)
    hass.states.async_set("sensor.t2", "15.0")
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _targets(calls, "off") == expected
    assert _targets(calls, "on") == []


async def test_non_finite_temperature(hass, entry, calls) -> None:
    """A "nan" reading is no reading."""
    await _heating_room(hass, calls)
    await _set(hass, "sensor.t1", "nan")
    assert _state(hass, ROOM_STATUS) == "no_sensor"
    assert _targets(calls, "off") == [H1]


async def test_outage_during_boost_in_mode_off_switches_off(hass, entry, calls) -> None:
    """An outage cancels the one-shot heat; mode off must not leave the heater on."""
    await _switch(hass, "switch.heatkeeper_room_boost", True)
    await _set(hass, "input_boolean.h1", "on")
    await _set(hass, "binary_sensor.grid", "off")
    assert _state(hass, "switch.heatkeeper_room_boost") == "off"
    assert _targets(calls, "off") == ["input_boolean.h1"]


async def test_enabling_room_in_mode_off_keeps_pending_off(hass, entry, calls) -> None:
    """Toggling a room in mode off does not drop an off the plug has not got."""
    await _heating_room(hass, calls)
    await _set(hass, "input_boolean.h1", "unavailable")
    await _select(hass, "off")
    await _switch(hass, "switch.heatkeeper_room_enabled", False)
    await _switch(hass, "switch.heatkeeper_room_enabled", True)
    await _set(hass, "input_boolean.h1", "on")
    assert _targets(calls, "off") == ["input_boolean.h1"]


ROOM_PAUSE = "switch.heatkeeper_room_pause"


def _attrs(hass: HomeAssistant, entity_id: str = ROOM_STATUS) -> dict:
    return hass.states.get(entity_id).attributes


async def _paused_warm_room(hass, calls) -> None:
    """Room at its target (21), heater on, then paused."""
    await _heating_room(hass, calls)
    await _set(hass, "sensor.t1", "21.2")
    await _switch(hass, ROOM_PAUSE, True)
    assert _targets(calls, "off") == ["input_boolean.h1"]
    await _set(hass, "input_boolean.h1", "off")
    assert _state(hass, ROOM_STATUS) == "paused"


async def test_warm_pause_ends_when_room_cools_down(hass, entry, calls) -> None:
    """A warm room stays off inside the band and heats again below it."""
    await _paused_warm_room(hass, calls)
    assert _attrs(hass)["pause"] == "warm"
    assert _attrs(hass)["pause_below"] == 20.5
    await _set(hass, "sensor.t1", "20.6")
    assert _state(hass, ROOM_PAUSE) == "on"
    await _set(hass, "sensor.t1", "20.5")
    assert _state(hass, ROOM_PAUSE) == "off"
    assert _targets(calls, "on") == ["input_boolean.h1"]


async def test_cold_pause_lasts_until_tariff_change(hass, entry, calls, freezer) -> None:
    """A room below its target does not resume at once, but with the next tariff."""
    await _at(hass, freezer, "12:00")
    await _heating_room(hass, calls)  # 20.0, target 21
    await _switch(hass, ROOM_PAUSE, True)
    await _set(hass, "input_boolean.h1", "off")
    assert _attrs(hass)["pause"] == "tariff"
    assert _attrs(hass)["pause_until"] == "23:00"
    await _set(hass, "sensor.t1", "15.0")
    await _at(hass, freezer, "22:59")
    assert _state(hass, ROOM_STATUS) == "paused"
    assert _targets(calls, "on") == []
    await _at(hass, freezer, "23:01")
    assert _state(hass, ROOM_PAUSE) == "off"
    assert _targets(calls, "on") == ["input_boolean.h1"]


async def test_warm_pause_ends_with_tariff_change(hass, entry, calls, freezer) -> None:
    """A warm pause does not outlive the tariff zone either."""
    await _at(hass, freezer, "12:00")
    await _paused_warm_room(hass, calls)
    await _at(hass, freezer, "23:01")
    assert _state(hass, ROOM_PAUSE) == "off"


async def test_pause_survives_unavailable_tariff_entity(hass, entry, calls, freezer) -> None:
    """The time window is only a guess while the tariff entity is unavailable."""
    hass.states.async_set("select.daily_energy", "offpeak")
    hass.config_entries.async_update_entry(
        entry, options=dict(entry.options) | {"tariff_entity": "select.daily_energy"}
    )
    await hass.async_block_till_done()
    await _at(hass, freezer, "12:00")
    await _heating_room(hass, calls)
    await _switch(hass, ROOM_PAUSE, True)
    await _set(hass, "select.daily_energy", "unavailable")
    assert _state(hass, ROOM_PAUSE) == "on"
    await _set(hass, "select.daily_energy", "peak")
    assert _state(hass, ROOM_PAUSE) == "off"


async def test_boost_ends_pause_and_pause_ends_boost(hass, entry, calls) -> None:
    """Warm-up lifts a pause; pausing cancels a warm-up."""
    await _paused_warm_room(hass, calls)
    await _switch(hass, "switch.heatkeeper_room_boost", True)
    assert _state(hass, ROOM_PAUSE) == "off"
    assert _targets(calls, "on") == ["input_boolean.h1"]
    assert _attrs(hass)["active_target"] == "boost_target"
    await _set(hass, "input_boolean.h1", "on")
    await _switch(hass, ROOM_PAUSE, True)
    assert _state(hass, "switch.heatkeeper_room_boost") == "off"
    assert _state(hass, ROOM_STATUS) == "paused"


async def test_switching_plug_on_ends_pause(hass, entry, calls) -> None:
    """Someone turning the plug on during a pause wants heat."""
    await _paused_warm_room(hass, calls)
    calls["off"].clear()
    await _set(hass, "input_boolean.h1", "on")
    assert _state(hass, ROOM_PAUSE) == "off"
    assert _targets(calls, "off") == []


async def test_pause_switch_resumes_manual_off(hass, entry, calls) -> None:
    """A plug switched off by hand shows as paused until resumed."""
    await _heating_room(hass, calls)
    await _set(hass, "input_boolean.h1", "off")
    assert _state(hass, ROOM_PAUSE) == "on"
    assert _attrs(hass)["pause"] == "manual"
    assert _attrs(hass)["pause_until"] is None
    await _switch(hass, ROOM_PAUSE, False)
    assert _targets(calls, "on") == ["input_boolean.h1"]


async def test_pause_survives_reload(hass, entry, calls) -> None:
    """The pause and its reason are persisted."""
    await _paused_warm_room(hass, calls)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _attrs(hass)["pause"] == "warm"
    assert _targets(calls, "on") == []


async def test_pause_does_nothing_in_mode_off(hass, entry, calls) -> None:
    """There is nothing to pause, and no pause waits for the next mode."""
    await _switch(hass, ROOM_PAUSE, True)
    assert _state(hass, ROOM_PAUSE) == "off"


async def test_mode_change_ends_pause(hass, entry, calls) -> None:
    """Picking a mode starts from a clean state."""
    await _paused_warm_room(hass, calls)
    await _select(hass, "tariff")
    assert _state(hass, ROOM_PAUSE) == "off"


async def test_earlier_manual_off_survives_outage(hass, entry, calls, freezer) -> None:
    """Switched off long before the outage: still off after it, even if the plug wakes up on."""
    await _tick(hass, freezer, minutes=5)
    await _heating_room(hass, calls)
    await _set(hass, "input_boolean.h1", "off")
    await _tick(hass, freezer, minutes=10)
    await _set(hass, "binary_sensor.grid", "off")
    await _set(hass, "input_boolean.h1", "unavailable")
    await _tick(hass, freezer, minutes=10)
    await _set(hass, "binary_sensor.grid", "on")
    await _set(hass, "input_boolean.h1", "on")
    assert _targets(calls, "off") == ["input_boolean.h1"]
    await _set(hass, "input_boolean.h1", "off")
    await _tick(hass, freezer, minutes=10)
    assert _state(hass, ROOM_STATUS) == "manual_off"
    assert _targets(calls, "on") == []


async def test_pause_survives_plug_waking_up_on_after_outage(
    hass, entry, calls, freezer
) -> None:
    """A plug switching itself on when power returns does not end a pause."""
    await _tick(hass, freezer, minutes=5)
    await _paused_warm_room(hass, calls)
    calls["off"].clear()
    await _set(hass, "binary_sensor.grid", "off")
    await _tick(hass, freezer, minutes=3)
    await _set(hass, "binary_sensor.grid", "on")
    await _set(hass, "input_boolean.h1", "on")
    assert _state(hass, ROOM_PAUSE) == "on"
    assert _targets(calls, "off") == ["input_boolean.h1"]


async def test_plug_off_during_outage_is_no_pause(hass, entry, calls, freezer) -> None:
    """Switching off a plug that runs from a power station is not remembered."""
    await _tick(hass, freezer, minutes=5)
    await _heating_room(hass, calls)
    await _set(hass, "binary_sensor.grid", "off")
    await _tick(hass, freezer, minutes=5)
    await _set(hass, "input_boolean.h1", "off")
    assert _state(hass, ROOM_PAUSE) == "off"


async def test_card_attributes(hass, entry, calls, freezer) -> None:
    """The cards get everything they need from the status sensors."""
    await _at(hass, freezer, "12:00")
    await _select(hass, "tariff")
    main = _attrs(hass, "sensor.heatkeeper_status")
    assert main["zones"] == [ROOM_STATUS, KITCHEN_STATUS]
    assert main["mode"] == "tariff"
    assert main["mode_entity"] == "select.heatkeeper_mode"
    assert main["heater_limit"] is None
    await _limit(hass, 1)
    assert _attrs(hass, "sensor.heatkeeper_status")["heater_limit"] == 1
    room = _attrs(hass)
    assert room["active_target"] == "day_home_target"
    assert room["target_entities"]["night_target"] == "number.heatkeeper_room_night_target"
    assert room["pause_entity"] == ROOM_PAUSE
    assert _attrs(hass, KITCHEN_STATUS)["own_presence"] is False


async def test_power_sensor_found_on_plug_device(hass, entry) -> None:
    """Without a configured power sensor the plug's own one is used."""
    plug = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("test", "plug")}
    )
    registry = er.async_get(hass)
    for domain, uid, device_class in (
        ("input_boolean", "h1", None),
        ("sensor", "plug_power", "power"),
        ("sensor", "plug_energy", "energy"),
    ):
        registry.async_get_or_create(
            domain, "test", uid, suggested_object_id=uid, device_id=plug.id,
            original_device_class=device_class,
        )
    assert _find_power_sensor(hass, "input_boolean.test_h1") is None
    heater = registry.async_get_entity_id("input_boolean", "test", "h1")
    power = registry.async_get_entity_id("sensor", "test", "plug_power")
    assert _find_power_sensor(hass, heater) == power
