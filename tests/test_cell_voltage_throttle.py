"""Charge ceiling from the highest cell voltage: stages, hold, fail-safe and coordinator minimum."""
from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.opti_akku import cell_voltage_throttle as cvt
from custom_components.opti_akku.const import RECONCILE_SECONDS
from custom_components.opti_akku.coordinator import OptiCoordinator, validate_single_setting
from custom_components.opti_akku.device import StaleCommandError
from custom_components.opti_akku.definitions import NUMBER_DEFINITIONS
from custom_components.opti_akku.engine import Evaluation, StrategyEngine
from custom_components.opti_akku.sources import build_inputs
from tests.test_coordinator import device
from tests.test_engine import POWER, SOC, TEMP
from tests.test_sources import NOW, state

CAP = "sensor.opti_battery_capacity_kwh"
CHARGE_KEYS = ("charge_power_w", "charge_setpoint_w", "max_charge_w", "min_charge_w")
START = 3.45


def run(cells_socs, *, start=START, configured=True, hold=None):
    """Advance through (cell, soc) readings; return the hold after each."""
    holds = []
    for cell, soc in cells_socs:
        hold = cvt.advance(hold, configured=configured, start=start, cell=cell, soc=soc)
        holds.append(hold)
    return holds


# --- Pure stage logic --------------------------------------------------------

@pytest.mark.parametrize("cell, stage", [
    (3.30, 0), (3.449, 0), (3.45, 1), (3.4994, 1), (3.4995, 2), (3.50, 2), (3.549, 2), (3.55, 3), (3.645, 3),
])
def test_stage_boundaries_in_millivolt(cell, stage):
    assert cvt.measured_stage(cell, START) == stage


def test_floating_point_start_values_compare_exactly():
    # 3.35 + 0.10 is 3.4500000000000002 in binary floating point.
    assert cvt.measured_stage(3.45, 3.35) == 3


@pytest.mark.parametrize("configured, start", [(False, START), (True, 0)])
def test_off_without_source_or_with_zero_start(configured, start):
    assert run([(3.64, 80)], configured=configured, start=start) == [None]
    assert cvt.ceiling(None, configured=configured, start=start, cell=None, soc=80, capacity_kwh=12.8) is None
    assert cvt.ceiling(cvt.ThrottleHold(3, 80), configured=configured, start=start,
                       cell=3.64, soc=80, capacity_kwh=12.8) is None


def test_stage_applies_at_once_and_only_gets_stricter_while_charging():
    holds = run([(3.40, 70), (3.46, 75), (3.42, 76), (3.51, 78), (3.47, 79), (3.56, 80), (3.40, 81)])
    assert [h.stage if h else 0 for h in holds] == [0, 1, 1, 2, 2, 3, 3]
    assert holds[-1].peak_soc == 81


def test_hold_releases_two_points_below_the_highest_soc_since():
    holds = run([(3.56, 79), (3.40, 100), (3.38, 99), (3.36, 98.5), (3.35, 98)])
    # The BMS jumps the SoC to 100 %; release follows the real discharge from there.
    assert [h.stage if h else 0 for h in holds] == [3, 3, 3, 3, 0]


def test_release_with_the_cell_still_high_starts_from_the_measured_stage():
    holds = run([(3.56, 90), (3.46, 88)])
    assert holds[-1] == cvt.ThrottleHold(1, 88)


def test_unknown_soc_keeps_the_hold_and_the_next_soc_sets_the_reference():
    holds = run([(3.52, None), (3.40, None), (3.40, 70), (3.40, 69), (3.40, 68)])
    assert [h.stage if h else 0 for h in holds] == [2, 2, 2, 2, 0]
    assert holds[2].peak_soc == 70


@pytest.mark.parametrize("cell", [None, "unavailable", float("nan"), 0.0, 1.9, 4.1, 3450.0, True])
def test_missing_or_implausible_cell_keeps_the_hold(cell):
    hold = cvt.ThrottleHold(2, 80)
    assert cvt.advance(hold, configured=True, start=START, cell=cell, soc=80) == hold
    assert cvt.advance(None, configured=True, start=START, cell=cell, soc=80) is None


@pytest.mark.parametrize("stage, watts", [(1, 1280), (2, 640), (3, 256)])
def test_ceiling_is_a_share_of_the_capacity(stage, watts):
    limit = cvt.ceiling(cvt.ThrottleHold(stage, 80), configured=True, start=START, cell=3.4,
                        soc=80, capacity_kwh=12.8)
    assert limit[0] == watts
    assert limit[1].startswith(f"Zellspannungs-Drossel Stufe {stage} (ab ")


def test_note_carries_no_measured_value():
    notes = {cvt.ceiling(cvt.ThrottleHold(1, soc), configured=True, start=START, cell=cell,
                         soc=soc, capacity_kwh=12.8)[1]
             for cell, soc in ((3.451, 80), (3.47, 81), (3.30, 82))}
    assert notes == {"Zellspannungs-Drossel Stufe 1 (ab 3,45 V): 10 % der Kapazität bis zum Entladen"}


@pytest.mark.parametrize("soc, limited", [(59, False), (60, True), (95, True), (None, True)])
def test_failsafe_without_reading_from_sixty_percent(soc, limited):
    limit = cvt.ceiling(None, configured=True, start=START, cell=None, soc=soc, capacity_kwh=12.8)
    assert (limit is not None) == limited
    if limited:
        assert limit[0] == 256
        assert limit[1].startswith("Höchste Zellspannung fehlt")


def test_failsafe_below_sixty_percent_keeps_a_held_stage():
    limit = cvt.ceiling(cvt.ThrottleHold(1, 70), configured=True, start=START, cell=None,
                        soc=59, capacity_kwh=12.8)
    assert limit[0] == 1280


@pytest.mark.parametrize("capacity", [None, 0, -1])
def test_unknown_capacity_blocks_charging(capacity):
    limit = cvt.ceiling(cvt.ThrottleHold(1, 80), configured=True, start=START, cell=3.46,
                        soc=80, capacity_kwh=capacity)
    assert limit[0] == 0


# --- Setting and source --------------------------------------------------------

def test_setting_default_and_range():
    definition = NUMBER_DEFINITIONS[cvt.START_SETTING]
    assert definition["default"] == START
    assert definition["min"] == 0 and definition["max"] == cvt.MAX_START_V


@pytest.mark.parametrize("value", [0, 3.35, 3.45, 3.5])
def test_valid_start_values(value):
    assert validate_single_setting(cvt.START_SETTING, value) == value


@pytest.mark.parametrize("value", [0.01, 3.0, 3.34, 3.51, 3.65])
def test_invalid_start_values(value):
    with pytest.raises(ServiceValidationError):
        validate_single_setting(cvt.START_SETTING, value)


@pytest.mark.parametrize("value,unit,expected", [(3.47, "V", 3.47), (3470, "mV", 3.47)])
def test_highest_cell_voltage_is_normalised_to_volt(value, unit, expected):
    values, _, errors = build_inputs({}, {"sources": {"cell_voltage_max": "sensor.cells"}},
                                     {"sensor.cells": state(value, unit)}, NOW)
    assert not errors
    assert values[cvt.STATE] == pytest.approx(expected)


def test_highest_cell_voltage_uses_the_short_age_limit():
    options = {"source_max_age": 900, "sources": {"cell_voltage_max": "sensor.cells"}}
    values, _, errors = build_inputs({}, options, {"sensor.cells": state(3.4, "V", age=181)}, NOW)
    assert errors == {"cell_voltage_max": "missing_or_stale"}
    assert values[cvt.STATE] == "unavailable"


# --- Coordinator: minimum with every other limit ----------------------------------

@pytest.fixture
async def coordinator(hass):
    entry = MockConfigEntry(domain="opti_akku", title="Opti Test",
        data={"host": "127.0.0.1", "port": 15020, "unit_id": 3, "profile": "sma_stp_se"},
        options={"single_writer_confirmed": True, "single_inverter": True, "sources": {}})
    entry.add_to_hass(hass)
    engine = await hass.async_add_executor_job(StrategyEngine)
    result = OptiCoordinator(hass, entry, device(), engine)
    await result.async_restore()
    yield result
    await result.async_stop()


def with_source(coordinator, configured=True):
    sources = {"cell_voltage_max": "sensor.cell_max"} if configured else {}
    coordinator.hass.config_entries.async_update_entry(
        coordinator.entry, options={**coordinator.entry.options, "sources": sources})


def set_cell(hass, value, unit="V"):
    hass.states.async_set("sensor.cell_max", str(value), {"unit_of_measurement": unit})


def enable_writes(coordinator, hass):
    hass.config_entries.async_update_entry(
        coordinator.entry, data={**coordinator.entry.data, "backend": "sma_modbus"})
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.write_enabled = True


async def test_without_source_parameters_are_unchanged(coordinator):
    states = {SOC: 79, TEMP: 22, POWER: 2560, CAP: 12.8, cvt.STATE: 3.645}
    before = coordinator._parameters(states)
    coordinator._update_cell_throttle_hold(states)
    assert coordinator._cell_throttle_hold is None
    assert coordinator._parameters(states) == before


@pytest.mark.parametrize("cell, cap", [(3.40, None), (3.46, 1280), (3.52, 640), (3.645, 256)])
async def test_stage_lowers_every_charge_parameter_never_raises(coordinator, cell, cap):
    with_source(coordinator)
    coordinator.settings["input_number.akkusteuerung_max_ladestaerke"] = 5000
    coordinator.settings["input_number.akkusteuerung_ladestaerke_soll"] = 4500
    coordinator.settings["input_number.akkusteuerung_min_ladestaerke"] = 100
    states = {SOC: 79, TEMP: 22, POWER: 2560, CAP: 12.8, cvt.STATE: cell}
    before = coordinator._parameters({**states, cvt.STATE: 3.0})
    coordinator._update_cell_throttle_hold(states)
    after = coordinator._parameters(states)
    for key in CHARGE_KEYS:
        assert after[key] == (before[key] if cap is None else min(before[key], cap))
    assert {k: v for k, v in after.items() if k not in CHARGE_KEYS} == {
        k: v for k, v in before.items() if k not in CHARGE_KEYS}


async def test_zero_start_turns_the_throttle_off(coordinator):
    with_source(coordinator)
    coordinator.settings[cvt.START_SETTING] = 0
    states = {SOC: 79, TEMP: 22, POWER: 2560, CAP: 12.8, cvt.STATE: "unavailable"}
    coordinator._update_cell_throttle_hold(states)
    assert coordinator._cell_throttle_limit(states) is None


async def test_grid_precharge_case_from_the_field(coordinator, hass):
    """18.11.: grid precharge at 2.56 kW, highest cell 3.645 V at 79 % SoC."""
    enable_writes(coordinator, hass)
    with_source(coordinator)
    reads = coordinator.device.async_read.return_value
    reads.update({SOC: 79, TEMP: 22})
    evaluation_states = {SOC: 79, TEMP: 22, POWER: 2560, CAP: 12.8,
                         "input_number.minsoc": 10, "input_number.maxsoc": 95}
    results = []
    for cell in (3.40, 3.46, 3.53, 3.645, 3.44):
        set_cell(hass, cell)
        # The engine passes its inputs through as text.
        evaluation = Evaluation({**evaluation_states, cvt.STATE: str(cell)}, {}, "Akku Netzladen",
                                "Peak-Vorladen", {}, decision_id="peak_precharge")
        with patch.object(coordinator.engine, "evaluate", return_value=evaluation):
            data = await coordinator._async_update_data()
        params = coordinator.device.async_apply.await_args.args[1]
        notes = [n for n in data["reason_details"]["charge_power_limits"] if "Zellspannung" in n]
        results.append((params["charge_power_w"], notes))
    assert [watts for watts, _ in results] == [2560, 1280, 640, 256, 256]
    assert results[0][1] == []
    assert results[-1][1] == ["Zellspannungs-Drossel Stufe 3 (ab 3,55 V): 2 % der Kapazität bis zum Entladen"]


async def test_downstream_pv_peak_release_is_capped(coordinator, hass):
    enable_writes(coordinator, hass)
    with_source(coordinator)
    set_cell(hass, 3460, "mV")
    states = {SOC: 60, TEMP: 22, POWER: 1200, CAP: 12.8,
              "sensor.opti_house_consumption_w": 800, "sensor.opti_battery_power_w": 0,
              "binary_sensor.opti_pv_spitze": "on", "input_number.minsoc": 10,
              "input_number.maxsoc": 95, cvt.STATE: "3.46"}
    evaluation = Evaluation(states, {POWER: {"drossel_frei": False}}, "Akku nur Laden",
                            "Arbitrage-Halt", {}, decision_id="arbitrage_hold")
    with patch.object(coordinator.engine, "evaluate", return_value=evaluation):
        data = await coordinator._async_update_data()
    assert "PV-Spitze: Drossel gelöst (nachgelagerter PV-Lademodus)" in data["reason_details"]["charge_power_limits"]
    assert coordinator.device.async_apply.await_args.args[1]["charge_power_w"] == 1280


@pytest.mark.parametrize("mode", ["Akku schnell Laden", "Akku Netzladen", "Akku 0.2C Laden"])
async def test_manual_modes_obey_the_throttle_with_the_real_engine(coordinator, hass, mode):
    enable_writes(coordinator, hass)
    with_source(coordinator)
    set_cell(hass, 3.51)
    coordinator.manual_mode = mode
    coordinator.device.async_read.return_value.update({SOC: 85, TEMP: 22})
    await coordinator._async_update_data()
    params = coordinator.device.async_apply.await_args.args[1]
    for key in CHARGE_KEYS:
        assert params[key] <= 640


@pytest.mark.parametrize("soc, expected", [(55, None), (75, 256)])
async def test_stale_configured_source_is_fail_safe(coordinator, hass, soc, expected):
    with_source(coordinator)
    coordinator.device.async_read.return_value.update({SOC: soc, TEMP: 22})
    # No state for sensor.cell_max: the source is configured but missing.
    data = await coordinator._async_update_data()
    assert "cell_voltage_max" in data["source_errors"]
    notes = [n for n in data["reason_details"]["charge_power_limits"] if "Zellspannung" in n]
    assert bool(notes) == (expected is not None)
    limit = coordinator._cell_throttle_limit(data["states"])
    assert (limit[0] if limit else None) == expected


async def test_hold_survives_a_failed_cycle(coordinator):
    with_source(coordinator)
    coordinator._cell_throttle_hold = cvt.ThrottleHold(2, 80)
    with patch.object(coordinator.engine, "evaluate", side_effect=RuntimeError("boom")):
        data = await coordinator._async_update_data()
    assert data["decision_id"] == "internal_error"
    assert coordinator._cell_throttle_hold == cvt.ThrottleHold(2, 80)


# --- Review #282: restart, running writes, implausible source --------------------

@pytest.mark.parametrize("hold", [None, cvt.ThrottleHold(1, None), cvt.ThrottleHold(3, 82.5)])
def test_hold_round_trips_through_the_store(hold):
    assert cvt.restore(cvt.snapshot(hold)) == hold


@pytest.mark.parametrize("data", [None, [], {}, {"stage": 0}, {"stage": 4}, {"stage": True},
                                  {"stage": "2"}, {"stage": 2.0}])
def test_implausible_stored_hold_is_dropped(data):
    assert cvt.restore(data) is None


@pytest.mark.parametrize("peak", [-1, 101, "x", float("nan")])
def test_implausible_stored_peak_keeps_the_stage(peak):
    assert cvt.restore({"stage": 2, "peak_soc": peak}) == cvt.ThrottleHold(2, None)


def charge(watts):
    return dict.fromkeys(cvt.CHARGE_KEYS, watts)


@pytest.mark.parametrize("fresh, params, expected", [
    (None, charge(5000), False), ((640.0, ""), charge(5000), True), ((256.0, ""), charge(640), True),
    ((640.0, ""), charge(640), False), ((1280.0, ""), charge(640), False),
    # A pause or discharge command carries no charge power: nothing to supersede.
    ((256.0, ""), charge(0), False), ((256.0, ""), {}, False),
    ((256.0, ""), {**charge(0), "max_charge_w": 200}, False), ((100.0, ""), {**charge(0), "max_charge_w": 200}, True)])
def test_only_a_ceiling_below_the_carried_charge_power_supersedes(fresh, params, expected):
    assert cvt.stricter(fresh, params) is expected


def test_damaged_stored_peak_does_not_raise():
    assert cvt.restore({"stage": 2, "peak_soc": 10**309}) == cvt.ThrottleHold(2, None)


@pytest.mark.parametrize("value, unit", [(410, "V"), (1.2, "V"), (4500, "mV")])
def test_pack_voltage_or_dropped_bmu_is_a_source_error(value, unit):
    values, _, errors = build_inputs({}, {"sources": {"cell_voltage_max": "sensor.cells"}},
                                     {"sensor.cells": state(value, unit)}, NOW)
    assert errors == {"cell_voltage_max": "invalid_value"}
    assert values[cvt.STATE] == "unavailable"


async def test_hold_survives_a_restart(coordinator, hass):
    with_source(coordinator)
    set_cell(hass, 3.52)
    coordinator.device.async_read.return_value.update({SOC: 80, TEMP: 22})
    await coordinator._async_update_data()
    assert coordinator._cell_throttle_hold is not None
    held = coordinator._cell_throttle_hold
    snapshot = coordinator._stored_data()
    assert snapshot["cell_throttle_hold"] == cvt.snapshot(held)
    # The throttled cell now reads below the start voltage at the same SoC.
    set_cell(hass, 3.40)
    with patch.object(coordinator._store, "async_load", AsyncMock(return_value=snapshot)):
        await coordinator.async_restore()
    assert coordinator._cell_throttle_hold == held
    data = await coordinator._async_update_data()
    assert coordinator._cell_throttle_limit(data["states"]) is not None


async def test_stage_change_is_saved_at_once(coordinator, hass):
    with_source(coordinator)
    coordinator.device.async_read.return_value.update({SOC: 80, TEMP: 22})
    set_cell(hass, 3.40)
    await coordinator._async_update_data()
    set_cell(hass, 3.46)
    with patch.object(coordinator, "_schedule_routine_save") as save:
        await coordinator._async_update_data()
    assert save.call_args.kwargs["force"] is True


async def test_higher_stage_during_a_write_supersedes_it(coordinator, hass):
    with_source(coordinator)
    enable_writes(coordinator, hass)
    coordinator.device.async_read.return_value.update({SOC: 80, TEMP: 22})
    set_cell(hass, 3.46)
    observed = []

    async def apply(mode, params, current):
        observed.append(current())
        set_cell(hass, 3.47)  # same stage
        await asyncio.sleep(0)
        observed.append(current())
        set_cell(hass, 3.56)  # stage 3
        await asyncio.sleep(0)
        observed.append(current())

    coordinator.device.async_apply.side_effect = apply
    await coordinator._async_update_data()
    coordinator.device.async_apply.side_effect = None
    coordinator.write_enabled = False
    assert observed == [True, True, False]


# --- Running write vs. a fresh valid reading (befund df4e52a) ---------------------

def precharge(cell):
    """Grid precharge at 2.56 kW; the engine passes its inputs through as text."""
    return Evaluation({SOC: 79, TEMP: 22, POWER: 2560, CAP: 12.8, "input_number.minsoc": 10,
                       "input_number.maxsoc": 95, "sensor.opti_house_consumption_w": 800,
                       "sensor.opti_battery_power_w": 0, cvt.STATE: str(cell)}, {}, "Akku Netzladen",
                      "Peak-Vorladen", {}, decision_id="peak_precharge")


def fake_device(coordinator, hass, during_write):
    """Fake device: checks current() right before the write, like the adapters.

    ``during_write`` lists cell readings that arrive between the decision and
    the write release. Returns the list of written (mode, params) and the hold
    seen right after each check.
    """
    writes, holds = [], []

    async def apply(mode, params, current):
        for cell in during_write:
            set_cell(hass, cell)
            await asyncio.sleep(0)
        allowed = current()
        holds.append(coordinator._cell_throttle_hold)
        if not allowed:
            raise StaleCommandError("superseded")
        writes.append((mode, dict(params)))

    coordinator.device.async_apply.side_effect = apply
    return writes, holds


async def cycle(coordinator, hass, cell):
    set_cell(hass, cell)
    with patch.object(coordinator.engine, "evaluate", return_value=precharge(cell)):
        return await coordinator._async_update_data()


def make_renewal(coordinator, mode="Akku Netzladen"):
    """The mode is already confirmed and the periodic renewal is due."""
    coordinator._applied_mode = mode
    coordinator._applied_mode_since = coordinator._last_apply = time.monotonic() - RECONCILE_SECONDS - 1


@pytest.mark.parametrize("renewal", [False, True])
async def test_stricter_stage_before_the_write_blocks_the_old_command(coordinator, hass, renewal):
    enable_writes(coordinator, hass)
    with_source(coordinator)
    coordinator.device.async_read.return_value.update({SOC: 79, TEMP: 22})
    if renewal:
        make_renewal(coordinator)
    # Decision at stage 1 (1280 W); stage 3 (256 W) arrives before the release.
    writes, holds = fake_device(coordinator, hass, during_write=[3.56])
    data = await cycle(coordinator, hass, 3.46)
    assert data["mode"] == "Akku Netzladen"
    assert writes == []
    assert data["command_result_this_update"] == "superseded"
    # The check judged a copy; the stage it saw is adopted after the write.
    assert holds == [cvt.ThrottleHold(1, 79.0)]
    assert coordinator._cell_throttle_hold == cvt.ThrottleHold(3, 79.0)
    # The next evaluation takes the stricter ceiling and writes it.
    writes, _ = fake_device(coordinator, hass, during_write=[])
    data = await cycle(coordinator, hass, 3.56)
    assert coordinator._cell_throttle_hold == cvt.ThrottleHold(3, 79.0)
    assert data["command_result_this_update"] == "confirmed"
    assert [mode for mode, _ in writes] == ["Akku Netzladen"]
    for key in CHARGE_KEYS:
        assert writes[0][1][key] <= 256
    assert writes[0][1]["charge_power_w"] == 256


@pytest.mark.parametrize("renewal", [False, True])
async def test_readings_within_the_same_stage_do_not_block(coordinator, hass, renewal):
    enable_writes(coordinator, hass)
    with_source(coordinator)
    coordinator.device.async_read.return_value.update({SOC: 79, TEMP: 22})
    if renewal:
        make_renewal(coordinator)
    # Stage 2 (3.50 to 3.549 V) and back below its start: the hold keeps stage 2.
    writes, _ = fake_device(coordinator, hass, during_write=[3.53, 3.505, 3.47])
    data = await cycle(coordinator, hass, 3.51)
    assert data["mode"] == "Akku Netzladen"
    assert data["command_result_this_update"] == "confirmed"
    assert writes == [("Akku Netzladen", writes[0][1])] and writes[0][1]["charge_power_w"] == 640


async def test_source_lost_during_the_write_keeps_the_existing_rule(coordinator, hass):
    """A valid source that fails during the write supersedes it, as before."""
    enable_writes(coordinator, hass)
    with_source(coordinator)
    coordinator.device.async_read.return_value.update({SOC: 79, TEMP: 22})
    writes, _ = fake_device(coordinator, hass, during_write=["unavailable"])
    data = await cycle(coordinator, hass, 3.46)
    assert writes == []
    assert data["command_result_this_update"] == "superseded"


@pytest.mark.parametrize("soc, watts", [(55, 2560), (75, 256)])
async def test_source_missing_all_along_does_not_block(coordinator, hass, soc, watts):
    """Missing before and during the write: the fail-safe ceiling is unchanged."""
    enable_writes(coordinator, hass)
    with_source(coordinator)
    coordinator.device.async_read.return_value.update({SOC: soc, TEMP: 22})
    writes, _ = fake_device(coordinator, hass, during_write=[])
    evaluation = precharge("unavailable")
    evaluation.states[SOC] = soc
    with patch.object(coordinator.engine, "evaluate", return_value=evaluation):
        data = await coordinator._async_update_data()
    assert "cell_voltage_max" in data["source_errors"]
    assert data["mode"] == "Akku Netzladen"
    assert data["command_result_this_update"] == "confirmed"
    assert writes[0][1]["charge_power_w"] == watts


async def test_noise_at_a_stage_boundary_does_not_lose_the_stage(coordinator, hass):
    """3.449 V at the decision, 3.451 V at the write check, then 3.449 V again."""
    enable_writes(coordinator, hass)
    with_source(coordinator)
    coordinator.device.async_read.return_value.update({SOC: 79, TEMP: 22})
    writes, _ = fake_device(coordinator, hass, during_write=[3.451])
    data = await cycle(coordinator, hass, 3.449)
    assert data["command_result_this_update"] == "superseded"
    assert coordinator._cell_throttle_hold == cvt.ThrottleHold(1, 79.0)
    writes, _ = fake_device(coordinator, hass, during_write=[3.449])
    data = await cycle(coordinator, hass, 3.449)
    assert data["command_result_this_update"] == "confirmed"
    assert writes[0][1]["charge_power_w"] == 1280


async def test_stage_seen_during_a_valid_write_is_kept(coordinator, hass):
    """The command stays below the new ceiling, the stage still counts."""
    enable_writes(coordinator, hass)
    with_source(coordinator)
    coordinator.device.async_read.return_value.update({SOC: 79, TEMP: 22})
    writes, holds = fake_device(coordinator, hass, during_write=[3.56])
    small = precharge(3.40)
    small = Evaluation({**small.states, POWER: 200}, {}, small.mode, small.reason, {},
                       decision_id=small.decision_id)
    set_cell(hass, 3.40)
    with (patch.object(coordinator, "_parameters", wraps=lambda states: {
              **OptiCoordinator._parameters(coordinator, states), **dict.fromkeys(cvt.CHARGE_KEYS, 200)}),
          patch.object(coordinator.engine, "evaluate", return_value=small)):
        data = await coordinator._async_update_data()
    assert data["command_result_this_update"] == "confirmed"
    assert writes[0][1]["charge_power_w"] <= 200
    assert coordinator._cell_throttle_hold is not None
    assert coordinator._cell_throttle_hold.stage == 3
    # The cell falls again: the next command keeps the stage 3 ceiling.
    writes, _ = fake_device(coordinator, hass, during_write=[])
    await cycle(coordinator, hass, 3.40)
    assert writes[-1][1]["charge_power_w"] == 256


@pytest.mark.parametrize("mode, charge_free, expected", [
    ("Akku Pause", False, "confirmed"),
    ("Akku nur Entladen", False, "confirmed"),
    # Huawei forces 0 W charge in fast discharge; SMA writes a charge window
    # on entry, so a stricter stage supersedes it there (#286 review).
    ("Akku schnell Entladen", True, "confirmed"),
    ("Akku schnell Entladen", False, "superseded"),
])
async def test_stricter_stage_does_not_supersede_pause_or_discharge(
        coordinator, hass, mode, charge_free, expected):
    enable_writes(coordinator, hass)
    with_source(coordinator)
    coordinator.device.async_read.return_value.update({SOC: 79, TEMP: 22})
    writes, _ = fake_device(coordinator, hass, during_write=[3.56])
    evaluation = precharge(3.46)
    evaluation = Evaluation(evaluation.states, {}, mode, "Test", {}, decision_id="test")
    set_cell(hass, 3.46)
    with (patch.object(type(coordinator.device), "FAST_DISCHARGE_CHARGE_FREE", charge_free, create=True),
          patch.object(coordinator.engine, "evaluate", return_value=evaluation)):
        data = await coordinator._async_update_data()
    assert data["mode"] == mode
    assert data["command_result_this_update"] == expected
    assert coordinator._cell_throttle_hold.stage == 3
