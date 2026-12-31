"""Synthetic HA services; no inverter is contacted."""

from unittest.mock import AsyncMock, patch
import asyncio
import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from custom_components.opti_akku.device import (
    PV_SURPLUS_ONLY,
    PendingCommandError,
    StaleCommandError,
)
from custom_components.opti_akku.huawei_control import (
    HuaweiController,
    HuaweiControlError,
    MSC,
    TOU,
)
from custom_components.opti_akku.sma import (
    MODES,
    PAUSE,
    AUTO,
    DYNAMIC,
    ONLY_CHARGE,
    GRID_CHARGE,
    FAST_DISCHARGE,
    CHARGE_02C,
)
from tests.test_huawei import make_backend
from custom_components.opti_akku.huawei_control import NUMBER_KEYS

CONTROLS = {
    "mode": "select.test_mode",
    "excess_pv": "select.test_excess",
    "grid_charge": "switch.test_grid",
    "charge_limit": "number.test_charge",
    "discharge_limit": "number.test_discharge",
    "grid_limit": "number.test_grid",
    "cutoff_soc": "number.test_cutoff",
    "forced_status": "sensor.test_force",
}
PARAMS = dict(
    max_charge_w=4000,
    max_discharge_w=4000,
    charge_power_w=1500,
    charge_setpoint_w=2000,
    discharge_setpoint_w=1000,
    capacity_wh=10000,
    max_soc=95,
    min_charge_w=0,
    min_discharge_w=0,
)


def make_controller(hass, *, grid_surplus=False):
    device, entry, inverter, battery = make_backend(hass)
    dr.async_get(hass).async_update_device(battery.id, model="Batteries")
    device.grid_charge_for_surplus = grid_surplus
    registry = er.async_get(hass)
    for role, entity in CONTROLS.items():
        domain, name = entity.split(".")
        registry.async_get_or_create(
            domain,
            "huawei_solar",
            role,
            config_entry=entry,
            device_id=battery.id
            if role in ("mode", "excess_pv", "forced_status", "grid_charge")
            else inverter.id,
            suggested_object_id=name,
            translation_key=NUMBER_KEYS.get(role),
        )
        if role == "mode":
            value, attrs = MSC, {"options": [MSC, TOU]}
        elif role == "excess_pv":
            value, attrs = "charge", {"options": ["charge", "fed_to_grid"]}
        elif role == "grid_charge":
            value, attrs = "off", {}
        elif role == "forced_status":
            value, attrs = "Stopped", {}
        else:
            value = 100 if role == "cutoff_soc" else 5000
            attrs = {
                "min": 20 if role == "cutoff_soc" else 0,
                "max": 100 if role == "cutoff_soc" else 5000,
                "step": 0.1 if role == "cutoff_soc" else 1,
                "unit_of_measurement": "%" if role == "cutoff_soc" else "W",
            }
        hass.states.async_set(entity, value, attrs)
    calls = []

    def set_state(entity, value):
        hass.states.async_set(entity, value, hass.states.get(entity).attributes)

    async def handler(call):
        calls.append((call.domain, call.service, dict(call.data)))
        if call.domain == "homeassistant":
            entity = call.data.get("entity_id", CONTROLS["forced_status"])
            set_state(entity, hass.states.get(entity).state)
        elif call.domain == "number":
            set_state(call.data["entity_id"], call.data["value"])
        elif call.domain == "select":
            set_state(call.data["entity_id"], call.data["option"])
        elif call.domain == "switch":
            set_state(call.data["entity_id"], "on" if call.service == "turn_on" else "off")
        elif call.service == "set_tou_periods":
            set_state(CONTROLS["grid_charge"], "off")
        else:
            set_state(
                CONTROLS["forced_status"],
                "Stopped" if call.service == "stop_forcible_charge" else "Discharging",
            )

    for domain, services in {
        "number": ["set_value"],
        "select": ["select_option"],
        "switch": ["turn_on", "turn_off"],
        "huawei_solar": ["set_tou_periods", "stop_forcible_charge", "forcible_discharge"],
        "homeassistant": ["update_entity"],
    }.items():
        for service in services:
            hass.services.async_register(domain, service, handler)
    controller = HuaweiController(device, CONTROLS, sleep=AsyncMock())
    device.controller = controller
    return controller, calls, handler


@pytest.mark.parametrize(
    "problem",
    [
        "inverter_model",
        "missing_binding",
        "battery_model",
        "mixed_batteries",
        "unit",
        "range",
        "nonzero_floor",
        "mode_options",
        "excess_options",
        "grid_state",
    ],
)
def test_validate_rejects_unsafe_actuator_contracts(hass, problem):
    c, _, _ = make_controller(hass)
    registry = er.async_get(hass)
    devices = dr.async_get(hass)

    if problem == "inverter_model":
        devices.async_update_device(c.device.device_id, model="Unsupported")
    elif problem == "missing_binding":
        registry.async_remove(CONTROLS["mode"])
    elif problem == "battery_model":
        devices.async_update_device(registry.async_get(CONTROLS["mode"]).device_id, model="Other")
    elif problem == "mixed_batteries":
        other = devices.async_get_or_create(
            config_entry_id=c.device.entry_id,
            identifiers={("huawei_solar", "INV123/other-storage")},
            via_device_id=c.device.device_id,
            model="Batteries",
        )
        registry.async_update_entity(CONTROLS["grid_charge"], device_id=other.id)
    else:
        role = {
            "unit": "charge_limit",
            "range": "charge_limit",
            "nonzero_floor": "charge_limit",
            "mode_options": "mode",
            "excess_options": "excess_pv",
            "grid_state": "grid_charge",
        }[problem]
        entity_id = CONTROLS[role]
        state = hass.states.get(entity_id)
        attributes = dict(state.attributes)
        if problem == "unit":
            attributes["unit_of_measurement"] = "kW"
        elif problem == "range":
            attributes.update(min=6000, max=5000)
        elif problem == "nonzero_floor":
            attributes["min"] = 1
        elif problem == "mode_options":
            attributes["options"] = [MSC]
        elif problem == "excess_options":
            attributes["options"] = ["charge"]
        hass.states.async_set(
            entity_id,
            "invalid" if problem == "grid_state" else state.state,
            attributes,
        )

    with pytest.raises(HuaweiControlError):
        c.validate()


@pytest.mark.parametrize("value", ["not-a-number", object()])
def test_number_parser_rejects_non_numeric_values(hass, value):
    c, _, _ = make_controller(hass)
    with pytest.raises(HuaweiControlError, match="Non-numeric"):
        c._number(value)


async def test_direct_set_uses_each_bound_entity_domain(hass):
    c, calls, _ = make_controller(hass)
    await c._set("charge_limit", 1000, lambda: True)
    await c._set("mode", TOU, lambda: True)
    await c._set("grid_charge", "on", lambda: True)
    assert [(domain, service) for domain, service, _ in calls] == [
        ("number", "set_value"),
        ("select", "select_option"),
        ("switch", "turn_on"),
    ]


async def test_invalid_step_and_mode_fail_before_service_calls(hass):
    c, calls, _ = make_controller(hass)
    state = hass.states.get(CONTROLS["charge_limit"])
    hass.states.async_set(
        CONTROLS["charge_limit"], state.state, {**state.attributes, "step": 0}
    )
    with pytest.raises(HuaweiControlError, match="step"):
        c._target("charge_limit", 1000)
    with pytest.raises(HuaweiControlError, match="Unsupported Huawei mode"):
        c._targets("unsupported", PARAMS)
    assert calls == []


async def test_force_command_exhaustion_is_explicit(hass):
    c, _, _ = make_controller(hass)
    calls = []

    async def ignored(call):
        calls.append(call.service)

    hass.services.async_register("huawei_solar", "stop_forcible_charge", ignored)
    hass.services.async_register("homeassistant", "update_entity", ignored)
    failures = await c._restrict((("force_stop", {}),), lambda: True)
    assert [str(err) for err in failures] == ["Restriction not confirmed: force_stop"]
    assert calls.count("stop_forcible_charge") == 2


async def test_pause_collects_force_failure_after_zero_restrictions(hass):
    c, _, _ = make_controller(hass)

    async def ignored(_call):
        return None

    hass.services.async_register("huawei_solar", "stop_forcible_charge", ignored)
    hass.services.async_register("homeassistant", "update_entity", ignored)
    with pytest.raises(HuaweiControlError, match="not fully confirmed"):
        await c._pause(lambda: True)
    assert float(hass.states.get(CONTROLS["charge_limit"]).state) == 0
    assert float(hass.states.get(CONTROLS["discharge_limit"]).state) == 0


async def test_recent_failed_cleanup_stays_failed_without_new_calls(hass):
    c, calls, _ = make_controller(hass)
    c._cleanup_at = 100
    c._cleanup_ok = False
    with patch("custom_components.opti_akku.huawei_control.time.monotonic", return_value=101):
        assert await c._cleanup() is False
    assert calls == []


@pytest.mark.parametrize(("mode", "expected"), [
    (ONLY_CHARGE, 1500.0), (DYNAMIC, 1500.0), (AUTO, 4000.0)])
def test_charge_limit_follows_the_strategy_charge_power(hass, mode, expected):
    """Like the SMA window, 'nur Laden' obeys the computed charge power (taper, temperature)."""
    c, _, _ = make_controller(hass)
    assert c._targets(mode, PARAMS)["charge_limit"] == expected


def test_steady_mode_tightens_existing_limits_before_other_steps(hass):
    c, _, _ = make_controller(hass)
    c.last_mode = AUTO
    c._grid_on_sent = False  # a fresh controller treats 'on' as unexplained
    targets = c._targets(AUTO, PARAMS)
    targets["charge_limit"] = 1000
    plan = c._plan(AUTO, targets)
    assert plan[0] == ("charge_limit", 1000)


@pytest.mark.parametrize("mode", MODES)
async def test_all_modes_confirm_targets(hass, mode):
    c, calls, _ = make_controller(hass)
    await c.apply(mode, PARAMS, lambda: True)
    assert c.last_mode == mode and c.last_write is not None
    if mode == PAUSE:
        assert float(hass.states.get(CONTROLS["charge_limit"]).state) == 0
        assert float(hass.states.get(CONTROLS["discharge_limit"]).state) == 0
    if mode in (GRID_CHARGE, "Akku schnell Laden", CHARGE_02C):
        assert hass.states.get(CONTROLS["mode"]).state == TOU
        assert hass.states.get(CONTROLS["grid_charge"]).state == "on"
        assert float(hass.states.get(CONTROLS["cutoff_soc"]).state) == 95
        i = next(i for i, (_, action, _) in enumerate(calls) if action == "set_tou_periods")
        assert all(
            data.get("value", 0) == 0
            for _, _, data in calls[:i]
            if data.get("entity_id") in (CONTROLS["charge_limit"], CONTROLS["discharge_limit"])
        )
    if mode == FAST_DISCHARGE:
        assert calls[-2][1:] == (
            "forcible_discharge",
            {"device_id": c.validate(), "power": 1000, "duration": 30},
        )
        assert calls[-1][1:] == ("update_entity", {"entity_id": CONTROLS["forced_status"]})


async def test_02c_capacity_and_ceiling(hass):
    c, _, _ = make_controller(hass)
    await c.apply(CHARGE_02C, {**PARAMS, "capacity_wh": 5000, "max_charge_w": 700}, lambda: True)
    assert float(hass.states.get(CONTROLS["charge_limit"]).state) == 700


@pytest.mark.parametrize("value", [19, float("nan"), -1, True])
async def test_invalid_cutoff_before_writes(hass, value):
    c, calls, _ = make_controller(hass)
    with pytest.raises(HuaweiControlError):
        await c.apply(GRID_CHARGE, {**PARAMS, "max_soc": value}, lambda: True)
    assert calls == []


async def test_shadow_cannot_write(hass):
    c, calls, _ = make_controller(hass)
    with pytest.raises(PermissionError):
        await c.device.async_apply(AUTO, PARAMS, lambda: True)
    assert calls == []


async def test_pending_readback_retries_once(hass):
    c, _, handler = make_controller(hass)
    attempted = 0

    async def delayed(call):
        nonlocal attempted
        if call.data.get("entity_id") == CONTROLS["charge_limit"]:
            attempted += 1
            if attempted == 1:
                return
        await handler(call)

    hass.services.async_register("number", "set_value", delayed)
    with patch("custom_components.opti_akku.huawei_control.time.monotonic", return_value=100):
        with pytest.raises(PendingCommandError):
            await c.apply(AUTO, PARAMS, lambda: True)
    assert c.last_write is None
    with patch("custom_components.opti_akku.huawei_control.time.monotonic", return_value=116):
        await c.apply(AUTO, PARAMS, lambda: True)
    assert c.last_mode == AUTO and attempted == 3


async def test_stale_force_status_not_confirmation(hass):
    c, _, handler = make_controller(hass)

    async def ignored(call):
        if call.data.get("entity_id", CONTROLS["forced_status"]) != CONTROLS["forced_status"]:
            await handler(call)

    hass.services.async_register("huawei_solar", "stop_forcible_charge", ignored)
    hass.services.async_register("homeassistant", "update_entity", ignored)
    with pytest.raises(PendingCommandError):
        await c.apply(AUTO, PARAMS, lambda: True)
    assert c.last_write is None and c._steps[0][0] == "force_stop"


async def test_stopped_report_during_dispatch_is_no_confirmation(hass):
    """The stop command is lost; an old 'Stopped' lands while it is sent."""
    c, calls, handler = make_controller(hass)

    async def silent_status(call):
        if call.data["entity_id"] != CONTROLS["forced_status"]:
            await handler(call)

    hass.services.async_register("homeassistant", "update_entity", silent_status)
    for _ in range(3):
        with pytest.raises(PendingCommandError):
            await c.apply(PAUSE, PARAMS, lambda: True)
    assert c._steps[0][0] == "force_stop"
    assert not await c._cleanup()
    assert not any(service == "select_option" for _, service, _ in calls)


async def test_stale_intent_cleanup_locks(hass):
    c, calls, handler = make_controller(hass)
    current = True

    async def supersede(call):
        nonlocal current
        await handler(call)
        current = False

    hass.services.async_register("number", "set_value", supersede)
    with pytest.raises(StaleCommandError) as exc:
        await c.apply(GRID_CHARGE, PARAMS, lambda: current)
    assert not exc.value.cleanup_failed
    assert not any(data.get("value", 0) > 0 for _, _, data in calls)
    assert not any(service == "set_tou_periods" for _, service, _ in calls)


async def test_foreign_battery_rejected(hass):
    c, calls, _ = make_controller(hass)
    other = dr.async_get(hass).async_get_or_create(
        config_entry_id=c.device.entry_id,
        identifiers={("huawei_solar", "OTHER")},
        model="Batteries",
    )
    er.async_get(hass).async_update_entity(CONTROLS["forced_status"], device_id=other.id)
    with pytest.raises(HuaweiControlError):
        await c.apply(AUTO, PARAMS, lambda: True)
    assert calls == []


async def test_missing_service_blocks_activation(hass):
    c, calls, _ = make_controller(hass)
    hass.services.async_remove("huawei_solar", "forcible_discharge")
    with pytest.raises(HuaweiControlError):
        await c.apply(AUTO, PARAMS, lambda: True)
    assert not calls


async def test_shutdown_pause(hass):
    c, _, _ = make_controller(hass)
    c.device.read_only = False
    await c.apply(FAST_DISCHARGE, PARAMS, lambda: True)
    await c.device.async_shutdown_control()
    assert hass.states.get(CONTROLS["forced_status"]).state == "Stopped"
    assert float(hass.states.get(CONTROLS["charge_limit"]).state) == 0
    assert float(hass.states.get(CONTROLS["discharge_limit"]).state) == 0
    assert hass.states.get(CONTROLS["mode"]).state == MSC
    assert not c._steps


@pytest.mark.parametrize("enabled", [True, False])
async def test_surplus_setting(hass, enabled):
    c, _, _ = make_controller(hass, grid_surplus=enabled)
    await c.apply(AUTO, PARAMS, lambda: True)
    assert hass.states.get(CONTROLS["grid_charge"]).state == ("on" if enabled else "off")


@pytest.mark.parametrize("mode", [AUTO, DYNAMIC, ONLY_CHARGE])
async def test_surplus_setting_stays_off_for_pv_surplus_only(hass, mode):
    """#283: 'Laden nur aus PV-Überschuss' never enables grid charging in MSC."""
    c, calls, _ = make_controller(hass, grid_surplus=True)
    await c.apply(mode, {**PARAMS, PV_SURPLUS_ONLY: 1.0}, lambda: True)
    assert hass.states.get(CONTROLS["grid_charge"]).state == "off"
    assert "cutoff_soc" not in c._targets(mode, {**PARAMS, PV_SURPLUS_ONLY: 1.0})
    assert not any(
        call == ("switch", "turn_on", {"entity_id": CONTROLS["grid_charge"]}) for call in calls
    )


async def test_pv_surplus_only_switches_running_grid_charge_off(hass):
    """#283: a steady Dynamic with grid charge on turns it off for a PV-only decision."""
    c, _, _ = make_controller(hass, grid_surplus=True)
    await c.apply(DYNAMIC, PARAMS, lambda: True)
    assert hass.states.get(CONTROLS["grid_charge"]).state == "on"
    await c.apply(DYNAMIC, {**PARAMS, PV_SURPLUS_ONLY: 1.0}, lambda: True)
    assert hass.states.get(CONTROLS["grid_charge"]).state == "off"
    assert hass.states.get(CONTROLS["mode"]).state == MSC
    await c.apply(DYNAMIC, PARAMS, lambda: True)
    assert hass.states.get(CONTROLS["grid_charge"]).state == "on"


async def test_pv_surplus_only_during_phased_dynamic_never_enables_grid(hass):
    """#283: a PV-only decision in a phased Dynamic transaction drops the grid step."""
    c, _, handler = make_controller(hass, grid_surplus=True)

    async def delayed(call):
        if call.data.get("entity_id") != CONTROLS["discharge_limit"]:
            await handler(call)

    hass.services.async_register("number", "set_value", delayed)
    with pytest.raises(PendingCommandError):
        await c.apply(DYNAMIC, PARAMS, lambda: True)
    assert ("grid_charge", "on") in c._steps
    hass.services.async_register("number", "set_value", handler)
    hass.states.async_set(
        CONTROLS["discharge_limit"], 0, hass.states.get(CONTROLS["discharge_limit"]).attributes
    )
    await c.apply(DYNAMIC, {**PARAMS, PV_SURPLUS_ONLY: 1.0}, lambda: True)
    assert hass.states.get(CONTROLS["grid_charge"]).state == "off"
    assert c.last_mode == DYNAMIC


async def test_pv_surplus_only_after_unconfirmed_grid_on_sends_fresh_off(hass):
    """#286 review: an 'on' still in flight must not survive the switch-off.

    HA still shows 'off', so a plain readback would skip turn_off. Cleanup
    sends it anyway and waits for a state reported after that command.
    """
    c, calls, handler = make_controller(hass, grid_surplus=True)

    async def delayed_on(call):
        if call.service == "turn_on":
            calls.append((call.domain, call.service, dict(call.data)))
            return  # readback of 'on' still in flight
        await handler(call)

    hass.services.async_register("switch", "turn_on", delayed_on)
    with pytest.raises(PendingCommandError):
        await c.apply(DYNAMIC, PARAMS, lambda: True)
    assert c._steps[0] == ("grid_charge", "on")
    assert hass.states.get(CONTROLS["grid_charge"]).state == "off"
    sent_on = max(i for i, call in enumerate(calls) if call[1] == "turn_on")
    await c.apply(DYNAMIC, {**PARAMS, PV_SURPLUS_ONLY: 1.0}, lambda: True)
    after = calls[sent_on + 1:]
    off = next(i for i, call in enumerate(after)
               if call == ("switch", "turn_off", {"entity_id": CONTROLS["grid_charge"]}))
    assert ("homeassistant", "update_entity", {"entity_id": CONTROLS["grid_charge"]}) in after[off:]
    first_release = next(
        i for i, (_, _, data) in enumerate(after)
        if data.get("entity_id") == CONTROLS["charge_limit"] and data.get("value", 0) > 0
    )
    assert off < first_release
    assert hass.states.get(CONTROLS["grid_charge"]).state == "off"
    assert not c._grid_on_sent


@pytest.mark.parametrize("silent_off", [False, True])
async def test_failed_fresh_off_still_blocks_the_next_release(hass, silent_off):
    """#286 review R2: after a failed cleanup the next plan sends 'off' again.

    HA still shows the old 'off'; no positive charge limit may follow before
    a freshly reported 'off'.
    """
    c, calls, handler = make_controller(hass, grid_surplus=True)
    broken = {"off": False}

    async def switch(call):
        if call.service == "turn_on":
            calls.append((call.domain, call.service, dict(call.data)))
            return  # readback of 'on' still in flight
        if broken["off"]:
            raise HomeAssistantError("turn_off failed")
        if silent_off:
            calls.append((call.domain, call.service, dict(call.data)))
            return  # state only refreshes on update_entity
        await handler(call)

    hass.services.async_register("switch", "turn_on", switch)
    hass.services.async_register("switch", "turn_off", switch)
    for _ in range(10):  # the start already confirms 'off' freshly (R3)
        with pytest.raises(PendingCommandError):
            await c.apply(DYNAMIC, PARAMS, lambda: True)
        if c._steps[0] == ("grid_charge", "on"):
            break
    assert c._steps[0] == ("grid_charge", "on")
    broken["off"] = True
    with pytest.raises(HuaweiControlError):
        await c.apply(DYNAMIC, {**PARAMS, PV_SURPLUS_ONLY: 1.0}, lambda: True)
    assert c._grid_on_sent
    assert hass.states.get(CONTROLS["grid_charge"]).state == "off"
    broken["off"] = False
    c._cleanup_at = None
    start = len(calls)
    for _ in range(10):
        try:
            await c.apply(DYNAMIC, {**PARAMS, PV_SURPLUS_ONLY: 1.0}, lambda: True)
            break
        except PendingCommandError:
            continue
    after = calls[start:]
    off = next(i for i, call in enumerate(after)
               if call == ("switch", "turn_off", {"entity_id": CONTROLS["grid_charge"]}))
    release = next(
        i for i, (_, _, data) in enumerate(after)
        if data.get("entity_id") == CONTROLS["charge_limit"] and data.get("value", 0) > 0
    )
    assert off < release
    if silent_off:
        refresh = after.index(
            ("homeassistant", "update_entity", {"entity_id": CONTROLS["grid_charge"]}))
        assert off < refresh < release
    assert not c._grid_on_sent and c.last_mode == DYNAMIC


async def test_drifted_confirmed_zero_aborts_instead_of_tightening(hass):
    """#286 review R3: a confirmed 0 W bound that drifts is never rewritten upwards."""
    c, calls, handler = make_controller(hass, grid_surplus=True)

    async def delayed(call):
        if call.data.get("entity_id") != CONTROLS["discharge_limit"]:
            await handler(call)

    hass.services.async_register("number", "set_value", delayed)
    with pytest.raises(PendingCommandError):
        await c.apply(DYNAMIC, {**PARAMS, PV_SURPLUS_ONLY: 1.0}, lambda: True)
    assert c._expected.get("charge_limit") == 0.0
    hass.services.async_register("number", "set_value", handler)
    hass.states.async_set(
        CONTROLS["charge_limit"], 2000, hass.states.get(CONTROLS["charge_limit"]).attributes
    )
    start = len(calls)
    with pytest.raises(HuaweiControlError):
        await c.apply(
            DYNAMIC, {**PARAMS, PV_SURPLUS_ONLY: 1.0, "charge_power_w": 1200}, lambda: True
        )
    assert not any(
        data.get("entity_id") == CONTROLS["charge_limit"] and data.get("value", 0) > 0
        for _, _, data in calls[start:]
    )
    assert float(hass.states.get(CONTROLS["charge_limit"]).state) == 0


@pytest.mark.parametrize("role", ["charge_limit", "discharge_limit", "grid_limit"])
async def test_shutdown_pause_overrides_positive_limit_still_in_flight(hass, role):
    """#292: a shown 0 W is no evidence while a positive limit is unconfirmed."""
    c, calls, handler = make_controller(hass)
    c.device.read_only = False
    entity = CONTROLS[role]
    inverter = {}

    async def delayed_readback(call):
        if call.data["entity_id"] == entity and call.data["value"] > 0:
            calls.append((call.domain, call.service, dict(call.data)))
            inverter[entity] = call.data["value"]  # accepted, HA still shows 0 W
            return
        inverter[call.data["entity_id"]] = call.data["value"]
        await handler(call)

    hass.services.async_register("number", "set_value", delayed_readback)
    for _ in range(20):
        with pytest.raises(PendingCommandError):
            await c.apply(GRID_CHARGE if role == "grid_limit" else AUTO, PARAMS, lambda: True)
        if inverter.get(entity, 0) > 0:
            break
    assert inverter[entity] > 0 and float(hass.states.get(entity).state) == 0
    await c.device.async_shutdown_control()
    assert inverter[entity] == 0
    assert not c._power_sent


@pytest.mark.parametrize("reported", [False, True])
async def test_shutdown_pause_needs_limit_reported_after_the_zero(hass, reported):
    """#292: without a state reported after 0 W was sent, the pause stays owed."""
    c, calls, handler = make_controller(hass)
    c.device.read_only = False
    entity = CONTROLS["charge_limit"]
    hass.states.async_set(entity, 0, hass.states.get(entity).attributes)

    async def silent(call):
        calls.append((call.domain, call.service, dict(call.data)))
        if call.data["entity_id"] != entity:
            await handler(call)

    async def refresh(call):
        if reported or call.data["entity_id"] != entity:
            await handler(call)

    hass.services.async_register("number", "set_value", silent)
    hass.services.async_register("homeassistant", "update_entity", refresh)
    if reported:
        await c.device.async_shutdown_control()
    else:
        with pytest.raises(HuaweiControlError):
            await c.device.async_shutdown_control()
    assert ("number", "set_value", {"entity_id": entity, "value": 0.0}) in calls
    assert ("charge_limit" in c._power_sent) is not reported


async def test_silent_power_limits_do_not_starve_the_other_restrictions(hass):
    """The 80 s cleanup budget must cover every restriction, not one after another."""
    c, calls, handler = make_controller(hass)
    slept = []

    async def sleep(seconds):
        slept.append(seconds)

    async def silent(call):
        calls.append((call.domain, call.service, dict(call.data)))
        if not call.data["entity_id"].startswith("number."):
            await handler(call)

    c._sleep = sleep
    hass.services.async_register("number", "set_value", silent)
    hass.services.async_register("homeassistant", "update_entity", silent)
    assert not await c._cleanup()
    services = [service for _, service, _ in calls]
    assert services.count("turn_off") == services.count("stop_forcible_charge") == 1
    assert sum(slept) <= 30
    assert not any(service == "select_option" for service in services)
    assert c._power_sent == {"charge_limit", "discharge_limit", "grid_limit"}


async def test_hanging_refreshes_run_together_after_all_restrictions(hass):
    c, calls, handler = make_controller(hass)
    waiting = 0
    all_waiting = asyncio.Event()

    async def hanging(call):
        nonlocal waiting
        waiting += 1
        services = [service for _, service, _ in calls]
        assert "turn_off" in services and "stop_forcible_charge" in services
        if waiting == 5:
            all_waiting.set()
        await all_waiting.wait()  # returns only if all five run at once
        raise RuntimeError("no answer")

    hass.services.async_register("homeassistant", "update_entity", hanging)

    async def sleep(_seconds):
        for role in ("charge_limit", "discharge_limit", "grid_limit", "grid_charge", "forced_status"):
            state = hass.states.get(CONTROLS[role])
            hass.states.async_set(CONTROLS[role], state.state, state.attributes)

    c._sleep = sleep
    targets = (("charge_limit", 0.0), ("discharge_limit", 0.0), ("grid_limit", 0.0),
               ("grid_charge", "off"), ("force_stop", {}))
    # A failed refresh is no failure once the regular polling answers.
    async with asyncio.timeout(5):
        assert not await c._restrict(targets, lambda: True)


async def test_limit_moving_during_cleanup_blocks_the_mode_change(hass):
    c, calls, handler = make_controller(hass)
    charge, discharge = CONTROLS["charge_limit"], CONTROLS["discharge_limit"]

    async def slow_discharge(call):
        if call.data["entity_id"] != discharge:
            await handler(call)

    async def sleep(_seconds):
        hass.states.async_set(charge, 2000, hass.states.get(charge).attributes)
        hass.states.async_set(discharge, 0, hass.states.get(discharge).attributes)

    c._sleep = sleep
    hass.services.async_register("homeassistant", "update_entity", slow_discharge)
    assert not await c._cleanup()
    assert not any(service == "select_option" for _, service, _ in calls)


async def test_foreign_limit_after_a_confirmed_pause_needs_fresh_zero(hass):
    c, calls, handler = make_controller(hass)
    entity = CONTROLS["charge_limit"]
    assert await c._cleanup() and not c._power_sent
    c._cleanup_at = None
    hass.states.async_set(entity, 2000, hass.states.get(entity).attributes)

    async def silent(call):
        if call.data["entity_id"] != entity:
            await handler(call)

    # The 0 W command is lost, an old 0 W is reported while it is sent.
    hass.services.async_register("homeassistant", "update_entity", silent)
    assert not await c._cleanup()
    assert c._power_sent == {"charge_limit"}


@pytest.mark.parametrize("mode", [PAUSE, AUTO])
async def test_regular_mode_change_switches_grid_charge_off_again(hass, mode):
    """The inverter enables grid charging with the mode, HA still shows 'off'."""
    c, calls, handler = make_controller(hass)
    c._grid_on_sent = False
    hass.states.async_set(CONTROLS["mode"], TOU, hass.states.get(CONTROLS["mode"]).attributes)
    await c.apply(mode, PARAMS, lambda: True)
    mode_call = next(i for i, (_, service, _) in enumerate(calls) if service == "select_option")
    off = ("switch", "turn_off", {"entity_id": CONTROLS["grid_charge"]})
    assert off in calls[mode_call:]
    if mode == AUTO:
        positive = next(i for i, (_, _, data) in enumerate(calls) if data.get("value", 0) > 0)
        assert calls.index(off, mode_call) < positive


async def test_grid_switch_stays_owed_after_an_aborted_mode_change(hass):
    c, calls, handler = make_controller(hass)
    entity = CONTROLS["discharge_limit"]
    hass.states.async_set(CONTROLS["mode"], TOU, hass.states.get(CONTROLS["mode"]).attributes)

    async def mode_with_foreign_limit(call):
        await handler(call)
        hass.states.async_set(entity, 2000, hass.states.get(entity).attributes)

    hass.services.async_register("select", "select_option", mode_with_foreign_limit)
    assert not await c._cleanup()
    calls.clear()
    c._cleanup_at = None
    assert await c._cleanup()
    assert ("switch", "turn_off", {"entity_id": CONTROLS["grid_charge"]}) in calls


@pytest.mark.parametrize("moved", ["discharge_limit", "forced_status"])
async def test_restriction_moving_during_the_mode_change_stops_its_retry(hass, moved):
    c, calls, handler = make_controller(hass)
    entity = CONTROLS[moved]
    hass.states.async_set(CONTROLS["mode"], TOU, hass.states.get(CONTROLS["mode"]).attributes)

    async def lost_mode(call):
        calls.append((call.domain, call.service, dict(call.data)))
        hass.states.async_set(entity, 2000 if moved == "discharge_limit" else "Discharging",
                              hass.states.get(entity).attributes)

    hass.services.async_register("select", "select_option", lost_mode)
    assert not await c._cleanup()
    assert sum(service == "select_option" for _, service, _ in calls) == 1


async def test_zero_reported_during_dispatch_after_a_confirmed_limit(hass):
    """The 0 W command is lost although HA shows 0 W while it is sent."""
    c, calls, handler = make_controller(hass)
    entity = CONTROLS["charge_limit"]
    await c.apply(AUTO, PARAMS, lambda: True)
    assert float(hass.states.get(entity).state) > 0 and "charge_limit" in c._power_sent

    async def silent(call):
        if call.data["entity_id"] != entity:
            await handler(call)

    hass.services.async_register("homeassistant", "update_entity", silent)
    assert not await c._cleanup()
    assert not any(service == "select_option" for _, service, _ in calls[-20:])


async def test_report_in_the_last_waiting_second_confirms(hass):
    c, _, handler = make_controller(hass)
    entity = CONTROLS["charge_limit"]
    seconds = 0

    async def sleep(_seconds):
        nonlocal seconds
        seconds += 1
        if seconds % 15 == 0:
            hass.states.async_set(entity, 0, hass.states.get(entity).attributes)

    async def late(call):
        if call.data["entity_id"] != entity:
            await handler(call)

    c._sleep = sleep
    hass.services.async_register("number", "set_value", late)
    hass.services.async_register("homeassistant", "update_entity", late)
    assert not await c._restrict((("charge_limit", 0.0),), lambda: True)
    assert seconds == 15


async def test_stale_zero_reported_during_dispatch_releases_nothing(hass):
    """A 0 W read before the inverter got the command is no confirmation."""
    c, calls, handler = make_controller(hass)

    async def stale(call):
        if call.data["entity_id"] != CONTROLS["charge_limit"]:
            await handler(call)
        elif call.service == "set_value":
            await handler(call)  # still the old reading
        # the refresh afterwards stays unanswered

    hass.services.async_register("number", "set_value", stale)
    hass.services.async_register("homeassistant", "update_entity", stale)
    for _ in range(3):
        with pytest.raises(PendingCommandError):
            await c.apply(GRID_CHARGE, PARAMS, lambda: True)
    assert "charge_limit" in c._power_sent
    # A changed target must not turn the stale 0 W into a confirmed bound.
    with pytest.raises(PendingCommandError):
        await c.apply(GRID_CHARGE, {**PARAMS, "charge_power_w": 900}, lambda: True)
    assert "charge_limit" not in c._expected
    assert not any(data.get("value", 0) > 0 for _, _, data in calls)
    assert not any(service in ("set_tou_periods", "turn_on") for _, service, _ in calls)


async def test_pause_mode_resends_zero_after_unconfirmed_positive_limit(hass):
    """#292: the regular pause command must not trust the old 0 W either."""
    c, calls, handler = make_controller(hass)
    for _ in range(10):
        try:
            await c.apply(PAUSE, PARAMS, lambda: True)
            break
        except PendingCommandError:
            continue
    assert c.last_mode == PAUSE and not c._power_sent
    calls.clear()
    await c.apply(PAUSE, PARAMS, lambda: True)
    assert not calls  # settled: a renewal writes nothing
    c._power_sent.add("discharge_limit")
    for _ in range(10):
        try:
            await c.apply(PAUSE, PARAMS, lambda: True)
            break
        except PendingCommandError:
            continue
    zero = ("number", "set_value", {"entity_id": CONTROLS["discharge_limit"], "value": 0.0})
    assert calls.count(zero) == 1 and not c._power_sent


async def test_new_controller_confirms_grid_off_freshly(hass):
    """#286 review R3: after a reload an 'on' of the old controller may be in flight."""
    c, calls, _ = make_controller(hass, grid_surplus=False)
    assert c._grid_on_sent
    for _ in range(10):
        try:
            await c.apply(AUTO, PARAMS, lambda: True)
            break
        except PendingCommandError:
            continue
    off = calls.index(("switch", "turn_off", {"entity_id": CONTROLS["grid_charge"]}))
    release = next(
        i for i, (_, _, data) in enumerate(calls)
        if data.get("entity_id") == CONTROLS["charge_limit"] and data.get("value", 0) > 0
    )
    assert off < release and not c._grid_on_sent


async def test_pause_rechecks_grid_switch_after_mode_change(hass):
    """#286 review R3: Huawei may switch grid charging on with the mode change."""
    c, calls, handler = make_controller(hass)
    c._grid_on_sent = False
    hass.states.async_set(CONTROLS["mode"], TOU, hass.states.get(CONTROLS["mode"]).attributes)

    async def mode_turns_grid_on(call):
        await handler(call)
        if call.data.get("entity_id") == CONTROLS["mode"]:
            hass.states.async_set(CONTROLS["grid_charge"], "on")

    hass.services.async_register("select", "select_option", mode_turns_grid_on)
    assert await c._cleanup()
    assert hass.states.get(CONTROLS["grid_charge"]).state == "off"
    mode_call = calls.index(("select", "select_option",
                             {"entity_id": CONTROLS["mode"], "option": MSC}))
    assert ("switch", "turn_off", {"entity_id": CONTROLS["grid_charge"]}) in calls[mode_call:]


async def test_pause_confirms_grid_off_freshly_after_mode_change(hass):
    """#286 Sourcery: the mode change may enable grid charging while HA still
    shows the old 'off'; only a refresh reveals it."""
    c, calls, handler = make_controller(hass)
    c._grid_on_sent = False
    hass.states.async_set(CONTROLS["mode"], TOU, hass.states.get(CONTROLS["mode"]).attributes)
    device = {"grid": "off"}

    async def inverter(call):
        entity = call.data.get("entity_id")
        if call.domain == "select" and entity == CONTROLS["mode"]:
            device["grid"] = "on"  # not yet reported to HA
        if call.domain == "switch":
            device["grid"] = "on" if call.service == "turn_on" else "off"
        await handler(call)
        if call.domain == "homeassistant" and entity == CONTROLS["grid_charge"]:
            hass.states.async_set(entity, device["grid"])

    for domain, service in (("select", "select_option"), ("switch", "turn_on"),
                            ("switch", "turn_off"), ("homeassistant", "update_entity")):
        hass.services.async_register(domain, service, inverter)
    assert await c._cleanup()
    assert device["grid"] == "off"
    mode_call = calls.index(("select", "select_option",
                             {"entity_id": CONTROLS["mode"], "option": MSC}))
    assert ("switch", "turn_off", {"entity_id": CONTROLS["grid_charge"]}) in calls[mode_call:]


async def test_off_report_during_dispatch_does_not_confirm(hass):
    """#286 Sourcery: an 'off' reported before turn_off completed is no
    confirmation; the refresh after the command must answer."""
    c, calls, _ = make_controller(hass)

    async def lost_off(call):
        calls.append((call.domain, call.service, dict(call.data)))
        if call.service == "turn_off":
            # stale 'off' report lands while the command is dispatched; the
            # command itself is lost and later refreshes stay silent
            hass.states.async_set(CONTROLS["grid_charge"], "off")

    hass.services.async_register("switch", "turn_off", lost_off)
    hass.services.async_register("homeassistant", "update_entity", lost_off)
    assert await c._restrict((("grid_charge", "off"),), lambda: True)
    assert c._grid_on_sent


async def test_pause_plan_ends_on_grid_switch(hass):
    c, _, _ = make_controller(hass)
    c.last_mode = DYNAMIC
    assert c._plan(PAUSE, c._targets(PAUSE, PARAMS))[-1] == ("grid_charge", "off")


@pytest.mark.parametrize("next_power", [1600, 1400])
async def test_own_pending_limit_report_is_not_drift(hass, next_power):
    """#286 review R4/R5: the in-flight step reporting its own value is no drift.

    Rising and falling targets, each with a freshly pending 1500 W release.
    """
    c, calls, handler = make_controller(hass, grid_surplus=True)
    c._grid_on_sent = False
    held = {}

    async def delayed(call):
        if call.data.get("entity_id") == CONTROLS["charge_limit"] and call.data["value"] > 0:
            calls.append((call.domain, call.service, dict(call.data)))
            held["value"] = call.data["value"]
            return  # readback arrives later
        await handler(call)

    hass.services.async_register("number", "set_value", delayed)
    for _ in range(10):
        try:
            await c.apply(DYNAMIC, {**PARAMS, PV_SURPLUS_ONLY: 1.0}, lambda: True)
        except PendingCommandError:
            if c._steps and c._steps[0][0] == "charge_limit" and c._pending:
                break
    assert c._steps[0] == ("charge_limit", 1500.0) and c._expected["charge_limit"] == 0.0
    hass.states.async_set(
        CONTROLS["charge_limit"], held["value"],
        hass.states.get(CONTROLS["charge_limit"]).attributes,
    )
    hass.services.async_register("number", "set_value", handler)
    for _ in range(10):
        try:
            await c.apply(
                DYNAMIC, {**PARAMS, PV_SURPLUS_ONLY: 1.0, "charge_power_w": next_power},
                lambda: True,
            )
            break
        except PendingCommandError:
            continue
    assert c.last_error is None
    assert float(hass.states.get(CONTROLS["charge_limit"]).state) == next_power
    assert not any(
        data.get("entity_id") == CONTROLS["charge_limit"] and data.get("value") == 0
        for _, _, data in calls[calls.index(("number", "set_value",
                                             {"entity_id": CONTROLS["charge_limit"],
                                              "value": 1500.0})):]
    )


async def test_grid_block_in_same_mode_closes_behind_zero_limits(hass):
    """#286 review R4: allowed -> blocked in one mode goes through 0 W first."""
    c, calls, _ = make_controller(hass, grid_surplus=True)
    for _ in range(10):
        try:
            await c.apply(DYNAMIC, PARAMS, lambda: True)
            break
        except PendingCommandError:
            continue
    assert hass.states.get(CONTROLS["grid_charge"]).state == "on"
    start = len(calls)
    plan = c._plan(DYNAMIC, c._targets(DYNAMIC, {**PARAMS, PV_SURPLUS_ONLY: 1.0}))
    off = plan.index(("grid_charge", "off"))
    assert plan[:3] == [("charge_limit", 0.0), ("discharge_limit", 0.0), ("grid_limit", 0.0)]
    assert all(value == 0.0 for role, value in plan[:off] if role.endswith("_limit"))
    assert calls[start:] == []


async def test_single_failed_off_still_retried_by_cleanup(hass):
    """#286 review R4: one failed 'off' must not stop the safety cleanup from retrying."""
    c, calls, handler = make_controller(hass)
    hass.states.async_set(CONTROLS["grid_charge"], "on")
    failures = {"left": 1}

    async def flaky(call):
        if call.service == "turn_off" and failures["left"]:
            failures["left"] -= 1
            raise HomeAssistantError("transient")
        await handler(call)

    hass.services.async_register("switch", "turn_off", flaky)
    hass.services.async_register("switch", "turn_on", flaky)
    with pytest.raises(HomeAssistantError):
        await c.apply(PAUSE, PARAMS, lambda: True)
    assert hass.states.get(CONTROLS["grid_charge"]).state == "off"
    assert "cleanup confirmed" in c.last_error


async def test_steady_pause_verifies_all_pause_targets(hass):
    """#286 review R4: a repeated pause also checks mode and forced status."""
    c, _, handler = make_controller(hass)
    for _ in range(10):
        try:
            await c.apply(PAUSE, PARAMS, lambda: True)
            break
        except PendingCommandError:
            continue
    hass.states.async_set(CONTROLS["charge_limit"], 300,
                          hass.states.get(CONTROLS["charge_limit"]).attributes)

    async def foreign_force(call):
        await handler(call)
        if call.data.get("entity_id") == CONTROLS["charge_limit"]:
            hass.states.async_set(CONTROLS["forced_status"], "Discharging")

    hass.services.async_register("number", "set_value", foreign_force)
    with pytest.raises(HuaweiControlError):
        await c.apply(PAUSE, {**PARAMS, "max_charge_w": 3999}, lambda: True)


async def test_grid_charge_returns_after_pv_surplus_only_phase(hass):
    """#286 review: the reverse flag change mid-transaction re-enables grid charge."""
    c, _, handler = make_controller(hass, grid_surplus=True)

    async def delayed(call):
        if call.data.get("entity_id") != CONTROLS["discharge_limit"]:
            await handler(call)

    hass.services.async_register("number", "set_value", delayed)
    with pytest.raises(PendingCommandError):
        await c.apply(DYNAMIC, {**PARAMS, PV_SURPLUS_ONLY: 1.0}, lambda: True)
    assert ("grid_charge", "off") in c._steps
    hass.services.async_register("number", "set_value", handler)
    hass.states.async_set(
        CONTROLS["discharge_limit"], 0, hass.states.get(CONTROLS["discharge_limit"]).attributes
    )
    await c.apply(DYNAMIC, PARAMS, lambda: True)
    assert hass.states.get(CONTROLS["grid_charge"]).state == "on"
    assert float(hass.states.get(CONTROLS["cutoff_soc"]).state) == 95


async def test_cleanup_attempts_remaining_restrictions(hass):
    c, calls, handler = make_controller(hass)
    hass.states.async_set(CONTROLS["charge_limit"], "unavailable")

    async def skips_unavailable(call):  # like Home Assistant's entity services
        if call.data["entity_id"] != CONTROLS["charge_limit"]:
            await handler(call)

    hass.services.async_register("number", "set_value", skips_unavailable)
    assert not await c._cleanup()
    assert float(hass.states.get(CONTROLS["discharge_limit"]).state) == 0
    assert any(action == "stop_forcible_charge" for _, action, _ in calls)


async def test_unconfirmed_zero_never_enables_after_retry_exhausted(hass):
    c, calls, handler = make_controller(hass)

    async def ignored(call):
        if call.data.get("entity_id") != CONTROLS["charge_limit"]:
            await handler(call)

    hass.services.async_register("number", "set_value", ignored)
    for now in (100, 116):
        with patch("custom_components.opti_akku.huawei_control.time.monotonic", return_value=now):
            with pytest.raises(PendingCommandError):
                await c.apply(GRID_CHARGE, PARAMS, lambda: True)
    with patch("custom_components.opti_akku.huawei_control.time.monotonic", return_value=132):
        with pytest.raises(HuaweiControlError):
            await c.apply(GRID_CHARGE, PARAMS, lambda: True)
    assert not any(action == "set_tou_periods" for _, action, _ in calls)
    assert not any(data.get("value", 0) > 0 for _, _, data in calls)
    assert "FAILED" in c.last_error


async def test_completed_restriction_drift_aborts_enabling(hass):
    c, calls, handler = make_controller(hass)

    async def delayed(call):
        if call.data.get("entity_id") != CONTROLS["discharge_limit"]:
            await handler(call)

    hass.services.async_register("number", "set_value", delayed)
    with pytest.raises(PendingCommandError):
        await c.apply(GRID_CHARGE, PARAMS, lambda: True)
    hass.states.async_set(
        CONTROLS["charge_limit"], 5000, hass.states.get(CONTROLS["charge_limit"]).attributes
    )
    hass.services.async_register("number", "set_value", handler)
    with pytest.raises(HuaweiControlError, match="restriction changed"):
        await c.apply(GRID_CHARGE, PARAMS, lambda: True)
    assert not any(action == "set_tou_periods" for _, action, _ in calls)


async def test_invalid_new_request_pauses_previous_forced_discharge(hass):
    c, _, _ = make_controller(hass)
    await c.apply(FAST_DISCHARGE, PARAMS, lambda: True)
    with pytest.raises(HuaweiControlError):
        await c.apply(GRID_CHARGE, {**PARAMS, "max_soc": 10}, lambda: True)
    assert hass.states.get(CONTROLS["forced_status"]).state == "Stopped"
    assert float(hass.states.get(CONTROLS["discharge_limit"]).state) == 0


async def test_active_factory_defaults_off_then_explicit_manual_control(
    hass, enable_custom_integrations
):
    from pytest_homeassistant_custom_component.common import MockConfigEntry
    from tests.test_huawei import SOURCES

    c, calls, handler = make_controller(hass)
    entry = MockConfigEntry(
        domain="opti_akku",
        data={
            "backend": "huawei_solar",
            "profile": "huawei_solar",
            "shadow_mode": False,
            "huawei_entry_id": c.device.entry_id,
            "huawei_device_id": c.device.device_id,
            "huawei_sources": SOURCES,
            "grid_positive": "export",
            "huawei_controls": CONTROLS,
            "serial_number": "INV123",
        },
        options={
            "strategy_enabled": False,
            "plant_mode": "balance",
            "plant_meter_confirmed": True,
            "sources": {},
            "single_writer_confirmed": True,
        },
    )
    entry.add_to_hass(hass)
    with patch(
        "custom_components.opti_akku.async_get_unit", side_effect=AssertionError("No Modbus socket")
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        # HA platform setup installs the generic entity services. Replace their
        # transport endpoints with the synthetic Huawei provider after setup.
        for domain, services in {
            "number": ["set_value"],
            "select": ["select_option"],
            "switch": ["turn_on", "turn_off"],
        }.items():
            for service in services:
                hass.services.async_register(domain, service, handler)
        coordinator = entry.runtime_data
        assert (
            PAUSE in coordinator.supported_modes and FAST_DISCHARGE in coordinator.supported_modes
        )
        assert not coordinator.write_enabled and not calls
        await coordinator.async_set_mode(PAUSE)
        await coordinator.async_set_write_enabled(True)
        assert coordinator.write_enabled
        assert coordinator._last_apply is not None
        assert calls
        await coordinator.async_set_write_enabled(False)
        assert not coordinator.write_enabled
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_cancellation_finishes_cleanup_before_unlocking(hass):
    import asyncio

    c, calls, handler = make_controller(hass)
    first = True

    async def interrupted(call):
        nonlocal first
        if first:
            first = False
            raise asyncio.CancelledError
        await handler(call)

    hass.services.async_register("number", "set_value", interrupted)
    with pytest.raises(asyncio.CancelledError):
        await c.apply(GRID_CHARGE, PARAMS, lambda: True)
    assert not c._lock.locked()
    assert float(hass.states.get(CONTROLS["charge_limit"]).state) == 0
    assert float(hass.states.get(CONTROLS["discharge_limit"]).state) == 0
    assert not any(action == "set_tou_periods" for _, action, _ in calls)


async def test_dynamic_target_drift_preserves_completed_restrictions(hass):
    from custom_components.opti_akku.sma import DYNAMIC

    c, calls, handler = make_controller(hass)

    async def delayed(call):
        if call.data.get("entity_id") != CONTROLS["discharge_limit"]:
            await handler(call)

    hass.services.async_register("number", "set_value", delayed)
    with pytest.raises(PendingCommandError):
        await c.apply(DYNAMIC, PARAMS, lambda: True)
    assert c._steps[0][0] == "discharge_limit"
    hass.services.async_register("number", "set_value", handler)
    hass.states.async_set(
        CONTROLS["discharge_limit"], 0, hass.states.get(CONTROLS["discharge_limit"]).attributes
    )
    await c.apply(DYNAMIC, {**PARAMS, "charge_power_w": 1300}, lambda: True)
    assert float(hass.states.get(CONTROLS["charge_limit"]).state) == 1300
    assert (
        sum(
            data.get("entity_id") == CONTROLS["charge_limit"] and data.get("value") == 0
            for _, _, data in calls
        )
        == 1
    )


async def test_force_status_refresh_is_requested_before_retry(hass):
    c, calls, _ = make_controller(hass)

    async def ignored(call):
        calls.append((call.domain, call.service, dict(call.data)))

    hass.services.async_register("huawei_solar", "stop_forcible_charge", ignored)
    await c.apply(AUTO, PARAMS, lambda: True)
    assert sum(service == "stop_forcible_charge" for _, service, _ in calls) == 1
    assert any(
        domain == "homeassistant" and service == "update_entity" for domain, service, _ in calls
    )


async def test_steady_pause_does_not_repeat_force_stop(hass):
    c, calls, _ = make_controller(hass)
    await c.apply(PAUSE, PARAMS, lambda: True)
    calls.clear()
    await c.apply(PAUSE, PARAMS, lambda: True)
    assert calls == []


async def test_successful_cleanup_is_not_repeated_on_immediate_shutdown(hass):
    c, calls, _ = make_controller(hass)
    c.device.read_only = False
    assert await c._cleanup()
    calls.clear()
    await c.device.async_shutdown_control()
    assert calls == []


async def test_wrong_huawei_number_parameter_is_rejected(hass):
    c, calls, _ = make_controller(hass)
    er.async_get(hass).async_update_entity(
        CONTROLS["charge_limit"], translation_key="active_power_fixed_value_derating"
    )
    with pytest.raises(HuaweiControlError, match="Wrong Huawei battery parameter"):
        await c.apply(AUTO, PARAMS, lambda: True)
    assert calls == []


async def test_step_budget_yields_before_cumulative_service_latency(hass):
    c, _, handler = make_controller(hass)
    clock = 100.0

    async def slow(call):
        nonlocal clock
        await handler(call)
        clock += 6

    hass.services.async_register("number", "set_value", slow)
    with patch(
        "custom_components.opti_akku.huawei_control.time.monotonic", side_effect=lambda: clock
    ):
        with pytest.raises(PendingCommandError):
            await c.apply(GRID_CHARGE, PARAMS, lambda: clock < 130)
    assert clock == 106
    assert c._steps[0][0] == "discharge_limit"
    assert not c.last_error


async def test_grid_charge_uses_dynamic_target_not_fast_charge_preset(hass):
    c, _, _ = make_controller(hass)
    await c.apply(GRID_CHARGE, {**PARAMS, "charge_power_w": 600, "charge_setpoint_w": 3000}, lambda: True)
    assert float(hass.states.get(CONTROLS["charge_limit"]).state) == 600
    assert float(hass.states.get(CONTROLS["grid_limit"]).state) == 600
