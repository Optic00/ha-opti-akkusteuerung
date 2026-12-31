"""HA lifecycle and coordinator safety with real strategy and a fake device."""

import asyncio
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import json
import math
from threading import Event
import time
from unittest.mock import AsyncMock, Mock, patch

import pytest
from tests.translated import raises_translated
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from modbus_connection import ModbusError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.opti_akku.coordinator import OptiCoordinator, _percent, validate_setting
from custom_components.opti_akku.engine import StrategyEngine
from custom_components.opti_akku.device import PV_SURPLUS_ONLY
from custom_components.opti_akku.shadow import ShadowRecorder


def device():
    obj = AsyncMock()
    obj.command_execution_basis = "modbus_write_sequence"
    obj.setpoint_readback_capability = "not_supported"
    obj.setpoint_readback_limitation = "bms_and_setpoints_not_read_back"
    obj.async_probe.return_value = {"inverter_status": 235, "model": "STP10.0-3SE-40", "serial_number": "123456789"}
    obj.async_read.return_value = {
        "sensor.opti_soc": 60, "sensor.opti_battery_capacity_kwh": 12.8,
        "sensor.opti_battery_temp": 22, "sensor.opti_battery_power_w": 0,
        "sensor.opti_inverter_status": 235, "sensor.opti_house_balance_w": 800,
        "sensor.opti_pv_power_w": 2500, "sensor.opti_pv_generation_w": 2600,
        "sensor.opti_grid_export_w": 1700, "sensor.opti_grid_import_w": 0,
    }
    obj.last_write = None
    return obj


@pytest.fixture
def entry(hass):
    result = MockConfigEntry(domain="opti_akku", title="Opti Test",
        data={"host": "127.0.0.1", "port": 15020, "unit_id": 3, "profile": "sma_stp_se"},
        options={"single_writer_confirmed": True, "single_inverter": True, "sources": {}})
    result.add_to_hass(hass)
    return result


@pytest.fixture
async def coordinator(hass, entry):
    engine = await hass.async_add_executor_job(StrategyEngine)
    result = OptiCoordinator(hass, entry, device(), engine)
    await result.async_restore()
    yield result
    await result.async_stop()


async def test_default_is_observation_only(coordinator):
    data = await coordinator._async_update_data()
    assert data["mode"] == "Akku Pause"
    assert not data["write_enabled"]
    coordinator.device.async_apply.assert_not_awaited()
    assert data["states"]["sensor.opti_soc"] == "60"
    assert data["command_evidence"]["status"] == "observation"
    assert data["command_evidence"]["physical_effect"] == "not_verified"
    assert data["command_evidence"]["battery_power_observed_at"] is not None
    assert data["command_evidence"]["observed_after_execution"] is None


async def test_command_evidence_has_no_timestamp_without_fresh_power(coordinator):
    coordinator.device.async_read.side_effect = RuntimeError("offline")
    data = await coordinator._async_update_data()
    assert data["command_evidence"]["observed_battery_power_w"] is None
    assert data["command_evidence"]["battery_power_observed_at"] is None
    assert data["command_evidence"]["observed_after_execution"] is None


def _availability_logs(caplog):
    return [r.getMessage() for r in caplog.records
            if r.name == "custom_components.opti_akku.coordinator" and "inverter is" in r.getMessage()]


async def test_unavailable_and_recovery_are_logged_once(coordinator, caplog):
    caplog.set_level("INFO", logger="custom_components.opti_akku.coordinator")
    await coordinator._async_update_data()
    assert _availability_logs(caplog) == []

    coordinator.device.async_read.side_effect = ModbusError("offline")
    await coordinator._async_update_data()
    await coordinator._async_update_data()
    logs = _availability_logs(caplog)
    assert logs == ["Opti Test: inverter is unavailable (transport: ModbusError)"]
    assert all(r.levelname == "INFO" for r in caplog.records if "inverter is" in r.getMessage())

    coordinator.device.async_read.side_effect = None
    await coordinator._async_update_data()
    await coordinator._async_update_data()
    assert _availability_logs(caplog)[1:] == ["Opti Test: inverter is reachable again"]


async def test_unavailable_at_first_read_is_logged_without_recovery_noise(coordinator, caplog):
    caplog.set_level("INFO", logger="custom_components.opti_akku.coordinator")
    coordinator.device.async_read.return_value["sensor.opti_inverter_status"] = None
    await coordinator._async_update_data()
    assert _availability_logs(caplog) == ["Opti Test: inverter is unavailable (no valid inverter status)"]


async def test_adapter_read_error_logs_role_without_raw_text(coordinator, caplog):
    """SMA/SBS keep str(err) in last_read_errors; host and port must stay out of INFO."""
    caplog.set_level("INFO", logger="custom_components.opti_akku.coordinator")
    coordinator.device.last_read_errors = {"transport": "Connection to 192.0.2.10:502 failed"}
    await coordinator._async_update_data()
    assert _availability_logs(caplog) == ["Opti Test: inverter is unavailable (read failed: transport)"]
    assert "192.0.2.10" not in caplog.text


async def test_transport_error_is_named_without_side_errors(coordinator, caplog):
    caplog.set_level("INFO", logger="custom_components.opti_akku.coordinator")
    coordinator.device.last_read_errors = {"battery_temp": "timeout", "transport": "reset"}
    await coordinator._async_update_data()
    assert _availability_logs(caplog) == ["Opti Test: inverter is unavailable (read failed: transport)"]


async def test_huawei_validation_error_has_its_own_reason(coordinator, caplog):
    from custom_components.opti_akku.huawei import HuaweiConfigurationError

    caplog.set_level("INFO", logger="custom_components.opti_akku.coordinator")
    coordinator.device.async_read.side_effect = HuaweiConfigurationError("entry unloaded")
    await coordinator._async_update_data()
    assert _availability_logs(caplog) == ["Opti Test: inverter is unavailable (Huawei validation failed)"]


async def test_readable_night_standby_is_not_logged_as_unavailable(coordinator, caplog):
    caplog.set_level("INFO", logger="custom_components.opti_akku.coordinator")
    coordinator.device.last_read_errors = {}
    await coordinator._async_update_data()
    coordinator.device.async_read.return_value["sensor.opti_inverter_status"] = 16777213
    await coordinator._async_update_data()
    assert _availability_logs(caplog) == []


async def test_identity_change_is_logged_with_its_reason(coordinator, entry, hass, caplog):
    caplog.set_level("INFO", logger="custom_components.opti_akku.coordinator")
    hass.config_entries.async_update_entry(entry, data={**entry.data, "serial_number": "999999999"})
    await coordinator._async_update_data()
    assert _availability_logs(caplog) == ["Opti Test: inverter is unavailable (device_identity_changed)"]


async def test_unhealthy_huawei_backend_is_named_as_reason(coordinator, entry, hass, caplog):
    caplog.set_level("INFO", logger="custom_components.opti_akku.coordinator")
    hass.config_entries.async_update_entry(entry, data={**entry.data, "backend": "huawei_solar"})
    coordinator.device.async_probe.return_value = {
        **coordinator.device.async_probe.return_value, "backend_health": False}
    coordinator.device.last_read_errors = {"optional_role": "missing_or_stale"}
    await coordinator._async_update_data()
    assert _availability_logs(caplog) == ["Opti Test: inverter is unavailable (Huawei backend not healthy)"]


async def test_huawei_cached_entity_read_does_not_claim_measurement_time(
    coordinator, entry, hass
):
    coordinator.device.last_read_errors = {}
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "backend": "huawei_solar"}
    )
    data = await coordinator._async_update_data()
    assert data["command_evidence"]["observed_battery_power_w"] == 0
    assert data["command_evidence"]["battery_power_observed_at"] is None
    assert data["command_evidence"]["observed_after_execution"] is None


async def test_write_activation_and_master_off_pause(coordinator):
    coordinator.write_enabled = True
    data = await coordinator._async_update_data()
    assert data["mode"] == "Akku Pause"
    assert coordinator.device.async_apply.await_args.args[0] == "Akku Pause"
    assert data["command_evidence"]["status"] == "completed"
    assert data["command_evidence"]["setpoint_readback"] == "not_supported"


@pytest.mark.parametrize("mode", ["Akku nur Laden", "Akku Dynamisch", "Akku Netzladen"])
async def test_manual_modes_use_protected_explicit_charge_limit(coordinator, mode):
    coordinator.settings.update({
        "input_boolean.akku_opti_automatik": True,
        "input_boolean.opti_manuelle_ladegrenze": True,
        "input_number.akkusteuerung_max_ladestaerke": 4000,
    })
    coordinator.manual_mode = mode
    coordinator.write_enabled = True
    await coordinator._async_update_data()
    args = coordinator.device.async_apply.await_args.args
    assert args[0] == mode
    assert args[1]["charge_power_w"] == 4000
    coordinator.settings["input_boolean.akku_opti_automatik"] = False
    assert (await coordinator._async_update_data())["mode"] == "Akku Pause"


async def test_routine_save_reaches_the_real_store_at_least_once_a_minute(coordinator, hass):
    """Re-arming a 60 s delay every 15 s cycle would postpone the write forever."""
    clock = [1000.0]
    with patch("custom_components.opti_akku.coordinator.time.monotonic", side_effect=lambda: clock[0]), \
            patch.object(coordinator._store, "_async_write_data", AsyncMock()) as write:
        for _ in range(40):  # 600 s of 15 s cycles
            await coordinator._async_update_data()
            await hass.async_block_till_done()
            clock[0] += 15
    assert write.await_count >= 10


async def test_latch_transitions_are_persisted_immediately(coordinator):
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.settings["input_number.minsoc"] = 10
    with patch.object(coordinator._store, "async_delay_save") as delayed:
        await coordinator._async_update_data()
        delayed.reset_mock()
        coordinator.device.async_read.return_value["sensor.opti_soc"] = 9
        data = await coordinator._async_update_data()
        assert data["states"]["binary_sensor.opti_minsoc_schutz_aktiv"] == "on"
        assert delayed.call_args.args[1] == 0
        delayed.reset_mock()
        coordinator.device.async_read.return_value["sensor.opti_soc"] = 11
        await coordinator._async_update_data()
        assert not any(call.args[1] == 0 for call in delayed.call_args_list)
        # A disabled strategy drops the latch states; that is no transition and
        # must not force a write on every cycle.
        delayed.reset_mock()
        coordinator.strategy_enabled = False
        for _ in range(3):
            data = await coordinator._async_update_data()
            assert data["states"].get("binary_sensor.opti_minsoc_schutz_aktiv") not in ("on", "off")
        assert not any(call.args[1] == 0 for call in delayed.call_args_list)


async def test_horizon_origin_change_is_persisted_immediately(coordinator, freezer):
    """Restore reads an_quelle back as previous state (#155); its change must not wait a minute."""
    # Ausserhalb des Winter-Tors (#257), sonst heisst die Herkunft "winter".
    freezer.move_to("2026-10-22T01:45:00+00:00")
    horizon = "binary_sensor.opti_peak_horizont_lang"
    with patch.object(coordinator._store, "async_delay_save") as delayed:
        data = await coordinator._async_update_data()  # no forecast source: score missing
        assert data["states"][horizon] == "on"
        assert data["attributes"][horizon]["an_quelle"] == "score_fehlt"
        delayed.reset_mock()
        await coordinator._async_update_data()
        assert not any(call.args[1] == 0 for call in delayed.call_args_list)
        # Same on state, different origin in the last saved snapshot -> immediate write.
        coordinator._engine_snapshot["attributes"][horizon]["an_quelle"] = "score"
        delayed.reset_mock()
        await coordinator._async_update_data()
        assert any(call.args[1] == 0 for call in delayed.call_args_list)


async def test_minsoc_origin_change_is_persisted_immediately(coordinator):
    """Restore reads the cell/SoC origin back as previous state; a change must not wait a minute."""
    latch = "binary_sensor.opti_minsoc_schutz_aktiv"
    with patch.object(coordinator._store, "async_delay_save") as delayed:
        await coordinator._async_update_data()
        delayed.reset_mock()
        await coordinator._async_update_data()
        assert not any(call.args[1] == 0 for call in delayed.call_args_list)
        for name, value in (("zell_aktiv", True), ("soc_aktiv", True), ("reserve_v", 3.0), ("ausloeser", "beide")):
            coordinator._engine_snapshot["attributes"].setdefault(latch, {})[name] = value
            delayed.reset_mock()
            await coordinator._async_update_data()
            assert any(call.args[1] == 0 for call in delayed.call_args_list), name


async def test_minsoc_latch_survives_a_crash_right_after_it_latched(hass, entry):
    """Saved off, SoC 10 -> on, recovery to 11, crash: restore at 11 must stay on until 13."""
    before = OptiCoordinator(hass, entry, device(), StrategyEngine())
    await before.async_restore()
    saved = {}

    def capture(data_func, delay):
        if delay == 0:
            saved.clear()
            saved.update(deepcopy(data_func()))

    try:
        before.settings["input_boolean.akku_opti_automatik"] = True
        before.settings["input_number.minsoc"] = 10
        before.device.async_read.return_value["sensor.opti_soc"] = 60
        await before._async_update_data()
        saved.update(deepcopy(before._stored_data()))
        assert saved["engine"]["states"]["binary_sensor.opti_minsoc_schutz_aktiv"] == "off"
        with patch.object(before._store, "async_delay_save", side_effect=capture):
            before.device.async_read.return_value["sensor.opti_soc"] = 10
            assert (await before._async_update_data())["states"]["binary_sensor.opti_minsoc_schutz_aktiv"] == "on"
            before.device.async_read.return_value["sensor.opti_soc"] = 11
            assert (await before._async_update_data())["states"]["binary_sensor.opti_minsoc_schutz_aktiv"] == "on"
    finally:
        await before.async_stop()
    inverter = device()
    inverter.async_read.return_value["sensor.opti_soc"] = 11
    after = OptiCoordinator(hass, entry, inverter, StrategyEngine())
    with patch.object(after._store, "async_load", AsyncMock(return_value=saved)):
        await after.async_restore()
    try:
        after.settings["input_boolean.akku_opti_automatik"] = True
        after.settings["input_number.minsoc"] = 10
        data = await after._async_update_data()
        assert data["states"]["binary_sensor.opti_minsoc_schutz_aktiv"] == "on"
        assert data["mode"] == "Akku nur Laden"
    finally:
        await after.async_stop()


@pytest.mark.parametrize("status,stalled", [(4242, "off"), (9999, "on")])
async def test_write_watchdog_pauses_only_in_a_documented_night_standby(coordinator, hass, monkeypatch, status, stalled):
    from custom_components.opti_akku import alerts
    monkeypatch.setattr(alerts, "SMA_STANDBY_STATUS_CODES", frozenset({4242}))
    hass.states.async_set("sun.sun", "below_horizon", {"next_rising": "2026-07-27T05:45:00+02:00",
                                                        "next_setting": "2026-07-27T21:00:00+02:00"})
    coordinator.write_enabled = True
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.settings["input_number.minsoc"] = 10
    coordinator.device.async_read.return_value["sensor.opti_soc"] = 8
    coordinator.device.async_read.return_value["sensor.opti_inverter_status"] = status
    coordinator.device.async_read.return_value["sensor.opti_pv_generation_w"] = 0
    coordinator.device.async_read.return_value["sensor.opti_battery_power_w"] = 0
    clock = [100.0]
    with patch("custom_components.opti_akku.coordinator.time.monotonic", side_effect=lambda: clock[0]):
        first = await coordinator._async_update_data()
        assert first["connection_status"]["status"] == "not_ready"
        for _ in range(20):
            clock[0] += 15
            data = await coordinator._async_update_data()
    assert data["states"]["binary_sensor.opti_write_stalled"] == stalled
    assert ("write" in coordinator.alerts._active) == (stalled == "on")
    assert (data["connection_status"].get("standby") == "night_empty") == (stalled == "off")
    coordinator.device.async_apply.assert_not_awaited()


@pytest.mark.parametrize("mode, stalled", [("Akku Netzladen", "on"), ("Akku nur Laden", "off")])
async def test_write_watchdog_stays_armed_when_grid_charging_is_requested_in_a_night_standby(coordinator, hass, mode, stalled):
    """An idle device with the standby code is a failure while the strategy wants grid charging."""
    from custom_components.opti_akku.engine import Evaluation
    hass.states.async_set("sun.sun", "below_horizon", {"next_rising": "2026-07-27T05:45:00+02:00",
                                                        "next_setting": "2026-07-27T21:00:00+02:00"})
    coordinator.write_enabled = True
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.settings["input_number.minsoc"] = 10
    reading = coordinator.device.async_read.return_value
    reading.update({"sensor.opti_soc": 8, "sensor.opti_inverter_status": 16777213,
                    "sensor.opti_pv_generation_w": 0, "sensor.opti_battery_power_w": 0})

    def requested(states, attributes, now):
        return Evaluation(dict(states), dict(attributes), mode, "Testmodus", {}, decision_id="test")

    clock = [100.0]
    with patch.object(coordinator.engine, "evaluate", side_effect=requested), \
            patch("custom_components.opti_akku.coordinator.time.monotonic", side_effect=lambda: clock[0]):
        first = await coordinator._async_update_data()
        assert first["mode"] == mode and first["connection_status"]["status"] == "not_ready"
        for _ in range(20):
            clock[0] += 15
            data = await coordinator._async_update_data()
    assert data["states"]["binary_sensor.opti_write_stalled"] == stalled
    assert ("write" in coordinator.alerts._active) == (stalled == "on")
    assert (data["connection_status"].get("standby") == "night_empty") == (stalled == "off")
    coordinator.device.async_apply.assert_not_awaited()


async def test_manual_charge_override_is_temporary_even_with_stored_options(coordinator, hass):
    key = "input_boolean.opti_manuelle_ladegrenze"
    await coordinator.async_apply_settings({key: True}, "temporary")
    assert coordinator.settings[key] is True
    snapshot = coordinator._stored_data()
    hass.config_entries.async_update_entry(coordinator.entry, options={
        **coordinator.entry.options, "settings": {key: True}, "settings_revision": "newer",
    })
    with patch.object(coordinator._store, "async_load", AsyncMock(return_value=snapshot)):
        await coordinator.async_restore()
    assert coordinator.settings[key] is False
    await coordinator._async_update_data()
    assert coordinator.settings[key] is False


async def test_command_evidence_only_marks_next_read_after_execution(coordinator):
    async def apply(*_args):
        coordinator.device.last_write = dt_util.utcnow() - timedelta(minutes=1)

    coordinator.write_enabled = True
    coordinator.device.async_apply.side_effect = apply

    first = await coordinator._async_update_data()
    second = await coordinator._async_update_data()

    assert first["command_evidence"]["observed_after_execution"] is False
    assert second["command_evidence"]["observed_after_execution"] is True


async def test_cleanup_write_is_after_same_update_observation(coordinator):
    from custom_components.opti_akku.device import StaleCommandError

    async def apply(*_args):
        coordinator.device.last_write = dt_util.utcnow() - timedelta(minutes=1)
        raise StaleCommandError("decision changed")

    coordinator.write_enabled = True
    coordinator.device.async_apply.side_effect = apply

    result = await coordinator._async_update_data()

    assert result["command_result_this_update"] == "superseded"
    assert result["command_evidence"]["observed_after_execution"] is False


async def test_source_failure_stops_manual_discharge(coordinator):
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.manual_mode = "Akku schnell Entladen"
    coordinator.write_enabled = True
    coordinator.device.async_read.return_value["sensor.opti_soc"] = None
    data = await coordinator._async_update_data()
    assert data["mode"] == "Akku Pause"
    assert coordinator.device.async_apply.await_args.args[0] == "Akku Pause"


async def test_min_soc_applies_to_manual_mode(coordinator):
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.manual_mode = "Akku schnell Entladen"
    coordinator.device.async_read.return_value["sensor.opti_soc"] = 5
    data = await coordinator._async_update_data()
    assert data["mode"] == "Akku Pause"


@pytest.mark.parametrize("requested,protected", [
    ("Akku nur Entladen", "Akku Pause"),
    ("Akku schnell Entladen", "Akku Pause"),
    ("Akku Dynamisch", "Akku nur Laden"),
    ("Akku Automatisch", "Akku nur Laden"),
    ("Akku Netzladen", "Akku Netzladen"),
])
@pytest.mark.parametrize("reserve,voltage,held", [
    (3.0, 2.99, True),
    (3.0, 3.30, False),
    (0, 2.99, False),
])
async def test_manual_modes_obey_cell_reserve_hold(
    coordinator, hass, entry, requested, protected, reserve, voltage, held
):
    hass.config_entries.async_update_entry(entry, options={
        **entry.options, "sources": {"cell_voltage_min": "sensor.cell_min"}})
    coordinator.settings.update({
        "input_boolean.akku_opti_automatik": True,
        "input_number.opti_zellspannung_reserve_v": reserve,
    })
    coordinator.manual_mode = requested
    coordinator.write_enabled = True
    hass.states.async_set("sensor.cell_min", str(voltage), {"unit_of_measurement": "V"})
    now = dt_util.utcnow()
    with patch("custom_components.opti_akku.coordinator.dt_util.utcnow", return_value=now):
        await coordinator._async_update_data()
    with patch("custom_components.opti_akku.coordinator.dt_util.utcnow",
               return_value=now + timedelta(seconds=61)):
        data = await coordinator._async_update_data()
    latch = "binary_sensor.opti_minsoc_schutz_aktiv"
    assert data["states"][latch] == ("on" if held else "off")
    assert data["attributes"][latch]["zell_aktiv"] is held
    expected = protected if held else requested
    assert data["mode"] == expected
    assert coordinator.device.async_apply.await_args.args[0] == expected
    # Voltage relaxation does not release the latch before reserve + 0.20 V.
    if held:
        hass.states.async_set("sensor.cell_min", "3.10", {"unit_of_measurement": "V"})
        with patch("custom_components.opti_akku.coordinator.dt_util.utcnow",
                   return_value=now + timedelta(seconds=62)):
            data = await coordinator._async_update_data()
        assert data["mode"] == protected
        hass.states.async_set("sensor.cell_min", "3.20", {"unit_of_measurement": "V"})
        with patch("custom_components.opti_akku.coordinator.dt_util.utcnow",
                   return_value=now + timedelta(seconds=63)):
            data = await coordinator._async_update_data()
        assert data["states"][latch] == "off"
        assert data["mode"] == requested


@pytest.mark.parametrize("requested,protected", [
    ("Akku schnell Entladen", "Akku Pause"),
    ("Akku nur Entladen", "Akku Pause"),
    ("Akku Automatisch", "Akku nur Laden"),
])
@pytest.mark.parametrize("reserve", [0, 3.0])
async def test_manual_cell_reserve_without_strategy_debounce_and_release(
    coordinator, hass, entry, requested, protected, reserve
):
    hass.config_entries.async_update_entry(entry, options={
        **entry.options, "strategy_enabled": False,
        "sources": {"cell_voltage_min": "sensor.cell_min"}})
    coordinator.strategy_enabled = False
    coordinator.settings.update({
        "input_boolean.akku_opti_automatik": True,
        "input_number.opti_zellspannung_reserve_v": reserve,
    })
    coordinator.manual_mode = requested
    coordinator.write_enabled = True
    now = dt_util.utcnow()
    # Rounding to 3 decimals makes this equal to the reserve.
    hass.states.async_set("sensor.cell_min", "3.0004", {"unit_of_measurement": "V"})
    with patch.object(coordinator.engine, "evaluate", side_effect=AssertionError("Strategy must not run")):
        for seconds, voltage, blocked in [
            (0, None, False), (59, None, False), (60, None, True),
            (61, "3.1994", True), (62, "3.1996", False),
        ]:
            if voltage is not None:
                hass.states.async_set("sensor.cell_min", voltage, {"unit_of_measurement": "V"})
            with patch("custom_components.opti_akku.coordinator.dt_util.utcnow",
                       return_value=now + timedelta(seconds=seconds)):
                data = await coordinator._async_update_data()
            expected = protected if blocked and reserve else requested
            assert data["mode"] == expected
            assert coordinator.device.async_apply.await_args.args[0] == expected


@pytest.mark.parametrize("source", [None, "unavailable", "invalid", "nan", "stale"])
@pytest.mark.parametrize("latched", [False, True])
async def test_manual_cell_reserve_without_strategy_missing_source(
    coordinator, hass, entry, source, latched
):
    hass.config_entries.async_update_entry(entry, options={
        **entry.options, "sources": {"cell_voltage_min": "sensor.cell_min"}})
    coordinator.strategy_enabled = False
    coordinator.settings.update({
        "input_boolean.akku_opti_automatik": True,
        "input_number.opti_zellspannung_reserve_v": 3.0,
    })
    coordinator.manual_mode = "Akku schnell Entladen"
    now = dt_util.utcnow()
    hass.states.async_set("sensor.cell_min", "2.99", {"unit_of_measurement": "V"})
    if latched:
        for seconds in (0, 60):
            with patch("custom_components.opti_akku.coordinator.dt_util.utcnow",
                       return_value=now + timedelta(seconds=seconds)):
                await coordinator._async_update_data()
    if source is None:
        hass.states.async_remove("sensor.cell_min")
    elif source != "stale":
        hass.states.async_set("sensor.cell_min", source, {"unit_of_measurement": "V"})
    for seconds in (241, 302):
        with patch("custom_components.opti_akku.coordinator.dt_util.utcnow",
                   return_value=now + timedelta(seconds=seconds)):
            data = await coordinator._async_update_data()
        assert data["states"]["sensor.opti_cell_voltage_min_v"] == "unavailable"
        assert data["mode"] == ("Akku Pause" if latched else "Akku schnell Entladen")
    # Disabling the reserve clears an established hold even without a source.
    coordinator.settings["input_number.opti_zellspannung_reserve_v"] = 0
    with patch("custom_components.opti_akku.coordinator.dt_util.utcnow",
               return_value=now + timedelta(seconds=303)):
        data = await coordinator._async_update_data()
    assert not coordinator._manual_cell_latched
    assert data["mode"] == "Akku schnell Entladen"


async def test_manual_cell_reserve_without_strategy_interrupted_debounce(coordinator):
    coordinator.settings["input_number.opti_zellspannung_reserve_v"] = 3.0
    now = dt_util.utcnow()
    for seconds, voltage in [(0, 2.99), (59, "unavailable"), (60, 2.99), (119, 2.99)]:
        coordinator._add_manual_cell_safety({"sensor.opti_cell_voltage_min_v": voltage},
                                          now + timedelta(seconds=seconds))
        assert not coordinator._manual_cell_latched
    coordinator._add_manual_cell_safety({"sensor.opti_cell_voltage_min_v": 2.99},
                                      now + timedelta(seconds=120))
    assert coordinator._manual_cell_latched


@pytest.mark.parametrize("reserve,voltage,held", [
    (3.1, "unavailable", True), (2.9, "unavailable", False),
    (2.9, 2.95, False), (2.9, 2.8, True),
])
async def test_manual_cell_reserve_setting_change_matches_engine_hold(coordinator, reserve, voltage, held):
    coordinator.settings["input_number.opti_zellspannung_reserve_v"] = 3.0
    now = dt_util.utcnow()
    for seconds in (0, 60):
        coordinator._add_manual_cell_safety({"sensor.opti_cell_voltage_min_v": 2.8},
                                          now + timedelta(seconds=seconds))
    assert coordinator._manual_cell_latched
    coordinator.settings["input_number.opti_zellspannung_reserve_v"] = reserve
    coordinator._add_manual_cell_safety({"sensor.opti_cell_voltage_min_v": voltage},
                                      now + timedelta(seconds=61))
    assert coordinator._manual_cell_latched is held


async def test_manual_cell_and_soc_holds_release_independently(coordinator):
    coordinator.strategy_enabled = False
    coordinator.settings.update({
        "input_boolean.akku_opti_automatik": True,
        "input_number.opti_zellspannung_reserve_v": 3.0,
    })
    coordinator.manual_mode = "Akku Automatisch"
    now = dt_util.utcnow()
    for seconds, cell, soc, cell_hold, soc_hold in [
        (0, 2.99, 1, False, True), (60, 2.99, 1, True, True),
        (61, 3.2, 1, False, True), (62, 2.99, 60, False, False),
        (122, 2.99, 60, True, False),
    ]:
        coordinator.device.async_read.return_value.update({
            "sensor.opti_soc": soc, "sensor.opti_cell_voltage_min_v": cell})
        with patch("custom_components.opti_akku.coordinator.dt_util.utcnow",
                   return_value=now + timedelta(seconds=seconds)):
            data = await coordinator._async_update_data()
        assert coordinator._manual_cell_latched is cell_hold
        assert coordinator._manual_discharge_blocked is soc_hold
        assert data["mode"] == ("Akku nur Laden" if cell_hold or soc_hold else "Akku Automatisch")


async def test_manual_cell_pending_debounce_rearms_after_restore(coordinator, hass, entry):
    coordinator.settings["input_number.opti_zellspannung_reserve_v"] = 3.0
    now = dt_util.utcnow()
    coordinator._add_manual_cell_safety({"sensor.opti_cell_voltage_min_v": 2.99}, now)
    snapshot = deepcopy(coordinator._stored_data())
    restored = OptiCoordinator(hass, entry, device(), StrategyEngine())
    try:
        with patch.object(restored._store, "async_load", AsyncMock(return_value=snapshot)):
            await restored.async_restore()
        for seconds in (61, 120):
            restored._add_manual_cell_safety({"sensor.opti_cell_voltage_min_v": 2.99},
                                             now + timedelta(seconds=seconds))
            assert not restored._manual_cell_latched
        restored._add_manual_cell_safety({"sensor.opti_cell_voltage_min_v": 2.99},
                                         now + timedelta(seconds=121))
        assert restored._manual_cell_latched
    finally:
        await restored.async_stop()


async def test_manual_cell_reserve_hold_is_persisted_immediately_and_restored(coordinator, hass, entry):
    coordinator.strategy_enabled = False
    coordinator.settings["input_number.opti_zellspannung_reserve_v"] = 3.0
    hass.config_entries.async_update_entry(entry, options={
        **entry.options, "strategy_enabled": False,
        "sources": {"cell_voltage_min": "sensor.cell_min"}})
    now = dt_util.utcnow()
    hass.states.async_set("sensor.cell_min", "2.99", {"unit_of_measurement": "V"})
    with patch("custom_components.opti_akku.coordinator.dt_util.utcnow", return_value=now):
        await coordinator._async_update_data()
    with patch.object(coordinator._store, "async_delay_save") as save, \
            patch("custom_components.opti_akku.coordinator.dt_util.utcnow",
                  return_value=now + timedelta(seconds=60)):
        await coordinator._async_update_data()
    assert save.call_args.args[1] == 0
    snapshot = deepcopy(save.call_args.args[0]())
    assert snapshot["manual_cell_latched"] is True
    hass.states.async_set("sensor.cell_min", "unavailable")
    restored = OptiCoordinator(hass, entry, device(), StrategyEngine())
    try:
        with patch.object(restored._store, "async_load", AsyncMock(return_value=snapshot)):
            await restored.async_restore()
        restored.settings["input_boolean.akku_opti_automatik"] = True
        restored.manual_mode = "Akku schnell Entladen"
        data = await restored._async_update_data()
        assert data["mode"] == "Akku Pause"
        assert restored._manual_cell_latched
        assert restored._manual_discharge_blocked is False
    finally:
        await restored.async_stop()


@pytest.mark.parametrize("state,origin,blocked", [
    ("on", None, True), ("on", "unexpected", True), ("on", "aus", True),
    ("on", "zellspannung", True), ("on", "beide", True), ("on", "soc", False),
    ("off", None, False), ("unavailable", "soc", True), ("unknown", None, True),
    (None, None, True),
])
@pytest.mark.parametrize("reserve", [0, 3.0])
async def test_manual_cell_reserve_unknown_engine_latch_fails_closed(
    coordinator, state, origin, blocked, reserve
):
    states = (await coordinator._async_update_data())["states"]
    coordinator.settings.update({
        "input_boolean.akku_opti_automatik": True,
        "input_number.opti_zellspannung_reserve_v": reserve,
    })
    coordinator.manual_mode = "Akku schnell Entladen"
    latch = "binary_sensor.opti_minsoc_schutz_aktiv"
    states[latch] = state
    attributes = {latch: {"ausloeser": origin}} if origin is not None else {}
    expected = "Akku Pause" if blocked and reserve else "Akku schnell Entladen"
    assert coordinator._safe_mode(coordinator.manual_mode, states, attributes)[0] == expected


async def test_automatic_minsoc_latch_survives_coordinator_restore(hass, entry):
    before = OptiCoordinator(hass, entry, device(), StrategyEngine())
    await before.async_restore()
    try:
        before.settings["input_boolean.akku_opti_automatik"] = True
        before.settings["input_number.minsoc"] = 10
        before.device.async_read.return_value["sensor.opti_soc"] = 9
        data = await before._async_update_data()
        assert data["states"]["binary_sensor.opti_minsoc_schutz_aktiv"] == "on"
        await before._store.async_save(before._stored_data())
    finally:
        await before.async_stop()
    inverter = device()
    inverter.async_read.return_value["sensor.opti_soc"] = 11
    after = OptiCoordinator(hass, entry, inverter, StrategyEngine())
    await after.async_restore()
    try:
        assert after.data is None
        assert after.manual_mode is None
        data = await after._async_update_data()
        assert data["states"]["binary_sensor.opti_minsoc_schutz_aktiv"] == "on"
        assert data["engine_requested_mode"] == "Akku nur Laden"
        assert data["decision_id"] == "minimum_soc"
    finally:
        await after.async_stop()

    fresh = OptiCoordinator(hass, entry, inverter, StrategyEngine())
    try:
        fresh.settings["input_boolean.akku_opti_automatik"] = True
        fresh.settings["input_number.minsoc"] = 10
        data = await fresh._async_update_data()
        assert data["states"]["binary_sensor.opti_minsoc_schutz_aktiv"] == "off"
        assert data["decision_id"] != "minimum_soc"
    finally:
        await fresh.async_stop()


async def test_master_off_also_blocks_manual_mode(coordinator):
    coordinator.manual_mode = "Akku schnell Laden"
    coordinator.write_enabled = True
    data = await coordinator._async_update_data()
    assert data["mode"] == "Akku Pause"
    assert data["reason"] == "Steuerung deaktiviert"


@pytest.mark.parametrize("mode", ["Akku Automatisch", "Akku Dynamisch"])
@pytest.mark.parametrize("soc_values,blocked", [
    ([95, 94.9, 95, 93, 92], "Akku nur Entladen"),
    ([10, 10.1, 10, 12, 13], "Akku nur Laden"),
])
async def test_manual_soc_hysteresis(coordinator, mode, soc_values, blocked):
    coordinator.manual_mode = mode
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    for index, soc in enumerate(soc_values):
        coordinator.device.async_read.return_value["sensor.opti_soc"] = soc
        data = await coordinator._async_update_data()
        assert data["mode"] == (mode if index == len(soc_values) - 1 else blocked)


@pytest.mark.parametrize("mode", ["Akku schnell Laden", "Akku 0.2C Laden", "Akku Automatisch"])
async def test_hot_manual_presets_use_computed_charge_ceiling(coordinator, mode):
    from custom_components.opti_akku.sma import SmaDevice

    coordinator.manual_mode = mode
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.write_enabled = True
    coordinator.device.async_read.return_value["sensor.opti_battery_temp"] = 45
    data = await coordinator._async_update_data()
    params = coordinator.device.async_apply.await_args.args[1]
    ceiling = float(data["states"]["sensor.opti_charge_power_w"])
    assert 0 < ceiling < 2000
    assert params["max_charge_w"] == ceiling
    assert params["charge_setpoint_w"] <= ceiling
    driver = SmaDevice(Mock())
    driver._model_id = 19051
    encoded = driver._parameters(mode, params)
    assert encoded["power_02c_w"] <= ceiling


async def test_read_disconnect_does_not_reuse_telemetry(coordinator):
    await coordinator._async_update_data()
    coordinator.write_enabled = True
    coordinator.device.async_read.side_effect = TimeoutError
    data = await coordinator._async_update_data()
    assert data["states"]["sensor.opti_soc"] == "unavailable"
    assert data["mode"] == "Akku Pause"
    assert not data["online"]
    coordinator.device.async_apply.assert_not_awaited()


async def test_write_requires_explicit_single_writer_confirmation(coordinator, hass, entry):
    await coordinator._async_update_data()
    hass.config_entries.async_update_entry(entry, options={"single_writer_confirmed": False})
    with pytest.raises(HomeAssistantError):
        await coordinator.async_set_write_enabled(True)
    assert not coordinator.write_enabled


async def test_ordered_limits_reject_invalid_settings(coordinator):
    with pytest.raises(HomeAssistantError):
        validate_setting("input_number.minsoc", 99, coordinator.settings)
    with pytest.raises(HomeAssistantError):
        validate_setting("input_number.maxsoc", float("nan"), coordinator.settings)


async def test_actual_ha_entry_and_entities(hass, entry):
    inverter = device()
    with patch("custom_components.opti_akku.async_get_unit"), patch("custom_components.opti_akku.SmaDevice", return_value=inverter):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        entities = [s for s in hass.states.async_all() if s.entity_id.startswith(("sensor.opti", "number.opti", "switch.opti", "select.opti"))]
        assert {s.domain for s in entities} >= {"sensor", "switch", "select"}
        # Only the manual SoC limits are enabled by default for new installations.
        registry = er.async_get(hass)
        numbers = {s.entity_id for s in entities if s.domain == "number"}
        assert numbers == {
            registry.async_get_entity_id("number", "opti_akku", f"{entry.entry_id}_{key}")
            for key in ("input_number.minsoc", "input_number.maxsoc")
        }
        assert not any(s.domain in ("input_boolean", "input_number", "input_select", "automation") for s in hass.states.async_all())
        inverter.async_apply.assert_not_awaited()
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_ha_reload_restores_settings_and_ids_without_forced_mode(hass, entry):
    inverter = device()
    with patch("custom_components.opti_akku.async_get_unit"), patch("custom_components.opti_akku.SmaDevice", return_value=inverter):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        before = entry.runtime_data
        entities_before = {state.entity_id for state in hass.states.async_all()}
        await before.async_set_setting("input_number.maxsoc", 91)
        await before.async_set_setting("input_boolean.akku_opti_automatik", True)
        await before.async_set_mode("Akku schnell Entladen")
        await before.async_set_write_enabled(True)
        before._manual_charge_blocked = True
        before._manual_discharge_blocked = True
        inverter.async_apply.reset_mock()

        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        after = entry.runtime_data
        assert after is not before
        assert before._stopped
        assert after.settings["input_number.maxsoc"] == 91
        assert after.settings["input_boolean.akku_opti_automatik"] is True
        assert after.write_enabled is True
        assert after.manual_mode is None
        # Manual SoC blocks belong to one session and are not restored.
        assert after._manual_charge_blocked is False
        assert after._manual_discharge_blocked is False
        assert {state.entity_id for state in hass.states.async_all()} == entities_before
        assert inverter.async_apply.await_args_list[0].args[0] == "Akku Pause"
        assert all(call.args[0] != "Akku schnell Entladen" for call in inverter.async_apply.await_args_list)
        assert hass.data["opti_akku_serial_owners"]["123456789"] == entry.entry_id
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def _enable_disabled_entity_and_wait_for_reload(hass, entry):
    from homeassistant.helpers import entity_registry as er
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    registry = er.async_get(hass)
    disabled = next(item for item in er.async_entries_for_config_entry(registry, entry.entry_id)
                    if item.disabled_by is er.RegistryEntryDisabler.INTEGRATION)
    registry.async_update_entity(disabled.entity_id, disabled_by=None)
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_enabling_entity_reload_keeps_manual_mode_without_strategy(hass, entry):
    """#183: enabling a disabled-by-default entity must not end manual control."""
    hass.config_entries.async_update_entry(entry, options={**entry.options, "strategy_enabled": False})
    inverter = device()
    with patch("custom_components.opti_akku.async_get_unit"), patch("custom_components.opti_akku.SmaDevice", return_value=inverter):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        before = entry.runtime_data
        await before.async_set_setting("input_boolean.akku_opti_automatik", True)
        await before.async_set_mode("Akku nur Laden")
        await before.async_set_write_enabled(True)
        await before.async_set_setting("input_boolean.opti_manuelle_ladegrenze", True)
        assert inverter.async_apply.await_args_list[-1].args[0] == "Akku nur Laden"
        inverter.async_apply.reset_mock()

        await _enable_disabled_entity_and_wait_for_reload(hass, entry)
        after = entry.runtime_data
        assert after is not before
        assert after.manual_mode == "Akku nur Laden"
        assert after.write_enabled is True
        assert after.settings["input_boolean.opti_manuelle_ladegrenze"] is True
        assert after._write_restore_blocked is None
        await after.async_refresh()
        assert inverter.async_apply.await_args_list[-1].args[0] == "Akku nur Laden"
        assert "opti_akku_reload_handover" not in hass.data or entry.entry_id not in hass.data["opti_akku_reload_handover"]
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_enabling_entity_reload_with_changed_sources_drops_manual_mode(hass, entry):
    hass.config_entries.async_update_entry(entry, options={**entry.options, "strategy_enabled": False})
    inverter = device()
    with patch("custom_components.opti_akku.async_get_unit"), patch("custom_components.opti_akku.SmaDevice", return_value=inverter):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        before = entry.runtime_data
        await before.async_set_mode("Akku nur Laden")
        await before.async_set_write_enabled(True)
        from homeassistant.helpers import entity_registry as er
        registry = er.async_get(hass)
        disabled = next(item for item in er.async_entries_for_config_entry(registry, entry.entry_id)
                        if item.disabled_by is er.RegistryEntryDisabler.INTEGRATION)
        registry.async_update_entity(disabled.entity_id, disabled_by=None)
        await hass.async_block_till_done()
        # A source change reloads immediately; it must not inherit manual control.
        hass.config_entries.async_update_entry(entry, options={**entry.options, "sources": {"price": "sensor.other_price"}})
        await hass.async_block_till_done(wait_background_tasks=True)
        after = entry.runtime_data
        assert after is not before
        assert after.manual_mode is None
        assert after.write_enabled is False
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def _manual_entry_with_enabled_entity(hass, entry, inverter):
    from homeassistant.helpers import entity_registry as er

    hass.config_entries.async_update_entry(entry, options={**entry.options, "strategy_enabled": False})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    before = entry.runtime_data
    await before.async_set_setting("input_boolean.akku_opti_automatik", True)
    await before.async_set_mode("Akku schnell Entladen")
    await before.async_set_write_enabled(True)
    registry = er.async_get(hass)
    disabled = next(item for item in er.async_entries_for_config_entry(registry, entry.entry_id)
                    if item.disabled_by is er.RegistryEntryDisabler.INTEGRATION)
    registry.async_update_entity(disabled.entity_id, disabled_by=None)
    await hass.async_block_till_done()
    assert before.entity_enable_noted
    return before


async def test_stale_entity_enable_does_not_keep_manual_mode(hass, entry):
    inverter = device()
    with patch("custom_components.opti_akku.async_get_unit"), patch("custom_components.opti_akku.SmaDevice", return_value=inverter):
        before = await _manual_entry_with_enabled_entity(hass, entry, inverter)
        before._entity_enabled_at -= 120
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.runtime_data.manual_mode is None
        assert entry.runtime_data.write_enabled is False
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


def _phased_device(shutdown_error=None):
    class Phased:
        PHASED = True
        supported_modes = ("Akku Pause", "Akku nur Laden")
        supports_control_release = False
    dev = Phased()
    dev.async_probe = AsyncMock(return_value={"serial_number": "123456789", "inverter_status": 235})
    dev.async_read = device().async_read
    dev.async_apply = AsyncMock()
    dev.async_shutdown_control = AsyncMock(side_effect=shutdown_error)
    return dev


@pytest.mark.parametrize(("shutdown_error", "kept"), [(None, True), (OSError("bus"), False)])
async def test_phased_pause_debt_decides_reload_handover(hass, entry, shutdown_error, kept):
    """A real open Huawei pause debt blocks the handover; a cleared one allows it."""
    from homeassistant.helpers import entity_registry as er

    hass.config_entries.async_update_entry(entry, options={**entry.options, "strategy_enabled": False})
    dev = _phased_device()
    with patch("custom_components.opti_akku.async_get_unit"), patch("custom_components.opti_akku.SmaDevice", return_value=dev):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        before = entry.runtime_data
        await before.async_set_mode("Akku nur Laden")
        await before.async_set_write_enabled(True)
        assert before._pause_pending
        registry = er.async_get(hass)
        disabled = next(item for item in er.async_entries_for_config_entry(registry, entry.entry_id)
                        if item.disabled_by is er.RegistryEntryDisabler.INTEGRATION)
        registry.async_update_entity(disabled.entity_id, disabled_by=None)
        await hass.async_block_till_done()
        dev.async_shutdown_control.side_effect = shutdown_error
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        dev.async_shutdown_control.assert_awaited()
        assert (entry.runtime_data.manual_mode == "Akku nur Laden") is kept
        dev.async_shutdown_control.side_effect = None
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_write_disable_lost_in_store_is_not_restored_by_handover(hass, entry):
    """Live state at unload wins over a store whose write disable never landed."""
    engine = await hass.async_add_executor_job(StrategyEngine)
    old = OptiCoordinator(hass, entry, device(), engine)
    await old.async_restore()
    old.write_enabled = True
    await old._store.async_save(old._stored_data())
    new = OptiCoordinator(hass, entry, device(), engine)
    handover = {"at": time.monotonic(), "manual_mode": "Akku nur Laden", "write_enabled": False,
                "manual_charge_limit": False, "connection": dict(new.connection_config),
                "sources": dict(new.source_options)}
    await new.async_restore(handover)
    assert new.manual_mode == "Akku nur Laden"
    assert new.write_enabled is False
    await old.async_stop()
    await new.async_stop()


async def test_reload_handover_keeps_charge_limit_in_strategy_mode(hass, entry):
    engine = await hass.async_add_executor_job(StrategyEngine)
    new = OptiCoordinator(hass, entry, device(), engine)
    handover = {"at": time.monotonic(), "manual_mode": None, "write_enabled": True,
                "manual_charge_limit": True, "connection": dict(new.connection_config),
                "sources": dict(new.source_options)}
    await new.async_restore(handover)
    assert new.manual_mode is None
    assert new.settings["input_boolean.opti_manuelle_ladegrenze"] is True
    await new.async_stop()


async def test_failed_sma_unload_pause_blocks_reload_handover(hass, entry):
    inverter = device()
    with patch("custom_components.opti_akku.async_get_unit"), patch("custom_components.opti_akku.SmaDevice", return_value=inverter):
        await _manual_entry_with_enabled_entity(hass, entry, inverter)

        async def apply(mode, *_args):
            if mode == "Akku Pause":
                raise OSError("bus")
        inverter.async_apply.side_effect = apply
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.runtime_data.manual_mode is None
        assert entry.runtime_data.write_enabled is False
        inverter.async_apply.side_effect = None
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_offline_unload_without_pause_blocks_reload_handover(hass, entry):
    inverter = device()
    with patch("custom_components.opti_akku.async_get_unit"), patch("custom_components.opti_akku.SmaDevice", return_value=inverter):
        before = await _manual_entry_with_enabled_entity(hass, entry, inverter)
        before._online = False
        inverter.async_apply.reset_mock()
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        # The offline unload could not pause; the reloaded entry catches up.
        assert before._stored_data()["pause_pending"] is True
        assert [call.args[0] for call in inverter.async_apply.await_args_list] == ["Akku Pause"]
        assert entry.runtime_data._stored_data()["pause_pending"] is False
        assert entry.runtime_data.manual_mode is None
        assert entry.runtime_data.write_enabled is False
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_reload_handover_only_for_setup_in_the_same_reload_task(hass, entry):
    """Disabled during unload and re-enabled later: a separate setup task."""
    inverter = device()
    with patch("custom_components.opti_akku.async_get_unit"), patch("custom_components.opti_akku.SmaDevice", return_value=inverter):
        await _manual_entry_with_enabled_entity(hass, entry, inverter)
        assert await hass.async_create_task(hass.config_entries.async_unload(entry.entry_id))
        assert entry.entry_id in hass.data["opti_akku_reload_handover"]
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.runtime_data.manual_mode is None
        assert entry.entry_id not in hass.data["opti_akku_reload_handover"]
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_entity_enable_tracking_ignores_disable_and_follows_ha_timer(hass, entry):
    from homeassistant.helpers import entity_registry as er

    inverter = device()
    with patch("custom_components.opti_akku.async_get_unit"), patch("custom_components.opti_akku.SmaDevice", return_value=inverter):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        coordinator = entry.runtime_data
        registry = er.async_get(hass)
        own = next(item for item in er.async_entries_for_config_entry(registry, entry.entry_id)
                   if item.disabled_by is None)
        registry.async_update_entity(own.entity_id, disabled_by=er.RegistryEntryDisabler.USER)
        await hass.async_block_till_done()
        assert not coordinator.entity_enable_noted
        other = MockConfigEntry(domain="other_domain")
        other.add_to_hass(hass)
        foreign = registry.async_get_or_create("sensor", "other_domain", "x", config_entry=other,
                                               disabled_by=er.RegistryEntryDisabler.USER)
        registry.async_update_entity(foreign.entity_id, disabled_by=None)
        await hass.async_block_till_done()
        # A foreign enable alone is not ours ...
        assert not coordinator.entity_enable_noted
        registry.async_update_entity(own.entity_id, disabled_by=None)
        await hass.async_block_till_done()
        coordinator._entity_enabled_at -= 80
        registry.async_update_entity(foreign.entity_id, disabled_by=er.RegistryEntryDisabler.USER)
        registry.async_update_entity(foreign.entity_id, disabled_by=None)
        await hass.async_block_till_done()
        # ... but it re-arms HA's shared reload timer, so it extends ours.
        assert time.monotonic() - coordinator._entity_enabled_at < 5
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_removed_entry_drops_reload_handover(hass, entry):
    from custom_components.opti_akku import async_remove_entry

    hass.data["opti_akku_reload_handover"] = {entry.entry_id: {"at": time.monotonic()}}
    await async_remove_entry(hass, entry)
    assert entry.entry_id not in hass.data["opti_akku_reload_handover"]


async def test_removed_entry_deletes_its_private_stores(hass, hass_storage, entry, coordinator):
    from custom_components.opti_akku import async_remove_entry
    from custom_components.opti_akku.const import entry_store_keys

    # The removal list must match what the coordinator really writes.
    assert {coordinator._store.key, coordinator._history_store.key} == set(entry_store_keys(entry.entry_id))
    other = "opti_akku.other_entry"
    for key in (*entry_store_keys(entry.entry_id), other):
        hass_storage[key] = {"version": 1, "minor_version": 1, "key": key, "data": {"settings": {}}}
    await async_remove_entry(hass, entry)
    await hass.async_block_till_done()
    assert not set(entry_store_keys(entry.entry_id)) & hass_storage.keys()
    assert other in hass_storage



async def test_scheduled_history_save_writes_after_delay(hass, hass_storage, coordinator):
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    from custom_components.opti_akku.coordinator import HISTORY_SAVE_DELAY

    coordinator._schedule_history_save()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=HISTORY_SAVE_DELAY + 1))
    await hass.async_block_till_done()
    assert coordinator._history_store.key in hass_storage
    assert coordinator._history_save_unsub is None


async def test_stop_flushes_scheduled_history_save(hass, hass_storage, coordinator):
    coordinator._schedule_history_save()
    await coordinator.async_stop()
    await hass.async_block_till_done()
    assert coordinator._history_store.key in hass_storage  # nothing lost on reload
    assert coordinator._history_save_unsub is None



async def test_stop_waits_for_history_write_in_progress(hass, coordinator):
    started, release, done = asyncio.Event(), asyncio.Event(), []

    async def slow_save(data):
        started.set()
        await release.wait()
        done.append(data)

    with patch.object(coordinator._history_store, "async_save", side_effect=slow_save):
        coordinator._async_history_save_due(None)  # as when the timer fires
        await asyncio.wait_for(started.wait(), 1)
        stop = hass.async_create_task(coordinator.async_stop())
        with pytest.raises(TimeoutError):  # removal cannot start while the write runs
            await asyncio.wait_for(asyncio.shield(stop), 0.5)
        release.set()
        await asyncio.wait_for(stop, 5)
    assert done

async def test_history_save_cannot_recreate_store_of_entry_removed_after_failed_setup(
    hass, hass_storage, entry, coordinator
):
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    from custom_components.opti_akku import async_remove_entry
    from custom_components.opti_akku.coordinator import HISTORY_SAVE_DELAY

    key = coordinator._history_store.key
    # First refresh scheduled a save, then setup failed: HA runs the
    # on_unload callbacks but never calls async_stop.
    coordinator._schedule_history_save()
    await entry._async_process_on_unload(hass)
    await async_remove_entry(hass, entry)
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=HISTORY_SAVE_DELAY + 1))
    await hass.async_block_till_done()
    assert key not in hass_storage

async def test_unload_after_failed_setup_waits_for_history_write_in_progress(hass, entry, coordinator):
    started, release, done = asyncio.Event(), asyncio.Event(), []

    async def slow_save(data):
        started.set()
        await release.wait()
        done.append(data)

    with patch.object(coordinator._history_store, "async_save", side_effect=slow_save):
        coordinator._async_history_save_due(None)
        await asyncio.wait_for(started.wait(), 1)
        # Setup failed: HA processes on_unload without async_stop and must
        # wait for the running write before async_remove_entry can run.
        unload = hass.async_create_task(entry._async_process_on_unload(hass))
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(unload), 0.5)
        release.set()
        await asyncio.wait_for(unload, 5)
    assert done
    assert coordinator._history_save_task is None


@pytest.mark.parametrize("pending_timer", [False, True])
async def test_stop_does_not_wait_forever_for_hanging_history_write(hass, coordinator, pending_timer):
    started = asyncio.Event()

    async def hanging_save(data):
        started.set()
        await asyncio.Event().wait()

    with patch.object(coordinator._history_store, "async_save", side_effect=hanging_save), \
            patch("custom_components.opti_akku.coordinator.HISTORY_SAVE_STOP_TIMEOUT", 0.05):
        if pending_timer:  # async_stop starts the write itself
            coordinator._schedule_history_save()
        else:
            coordinator._async_history_save_due(None)
            await asyncio.wait_for(started.wait(), 1)
        await asyncio.wait_for(coordinator.async_stop(), 5)
        assert started.is_set()
        coordinator._history_save_task.cancel()
        await hass.async_block_till_done()


async def test_reload_handover_not_left_for_retry_after_failed_setup(hass, entry):
    hass.data["opti_akku_reload_handover"] = {entry.entry_id: {"at": time.monotonic(), "manual_mode": "Akku schnell Entladen"}}
    with patch("custom_components.opti_akku.StrategyEngine", side_effect=RuntimeError("boom")):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.entry_id not in hass.data["opti_akku_reload_handover"]


async def test_every_entity_of_a_default_setup_has_a_translated_name(hass, entry):
    inverter = device()
    with patch("custom_components.opti_akku.async_get_unit"), patch("custom_components.opti_akku.SmaDevice", return_value=inverter):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        untranslated = [
            item.entity_id for item in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
            if not item.translation_key
        ]
        assert not untranslated, untranslated
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_plain_reload_without_strategy_still_drops_manual_mode(hass, entry):
    hass.config_entries.async_update_entry(entry, options={**entry.options, "strategy_enabled": False})
    inverter = device()
    with patch("custom_components.opti_akku.async_get_unit"), patch("custom_components.opti_akku.SmaDevice", return_value=inverter):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        before = entry.runtime_data
        await before.async_set_mode("Akku nur Laden")
        await before.async_set_write_enabled(True)
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        after = entry.runtime_data
        assert after.manual_mode is None
        assert after.write_enabled is False
        assert after._write_restore_blocked == "strategy_disabled"
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_normal_ha_stop_pauses_once(coordinator, hass):
    coordinator.write_enabled = True
    await coordinator._async_update_data()
    coordinator.device.async_apply.reset_mock()
    await hass.async_stop()
    await hass.async_block_till_done()
    coordinator.device.async_apply.assert_awaited_once()
    assert coordinator.device.async_apply.await_args.args[0] == "Akku Pause"
    await coordinator.async_stop()
    coordinator.device.async_apply.assert_awaited_once()


async def test_reprobe_missing_expected_identity_blocks_writes(coordinator, hass, entry):
    hass.config_entries.async_update_entry(entry, data={**entry.data, "serial_number": "123456789"})
    await coordinator._async_update_data()
    coordinator.write_enabled = True
    coordinator.device.async_probe.return_value["serial_number"] = None
    data = await coordinator._async_update_data()
    assert data["online"] is False
    coordinator.device.async_apply.assert_not_awaited()


async def test_same_serial_cannot_have_second_controller(coordinator, hass):
    await coordinator._async_update_data()
    second = MockConfigEntry(domain="opti_akku", data={"host": "inverter.local", "port": 502, "unit_id": 3})
    second.add_to_hass(hass)
    second_coordinator = OptiCoordinator(hass, second, device(), StrategyEngine())
    try:
        data = await second_coordinator._async_update_data()
        assert not data["online"]
        assert hass.data["opti_akku_serial_owners"]["123456789"] == coordinator.entry.entry_id
    finally:
        await second_coordinator.async_stop()
    assert hass.data["opti_akku_serial_owners"]["123456789"] == coordinator.entry.entry_id


async def test_manual_ev_blocks_discharge_but_preserves_charging(coordinator):
    await coordinator._async_update_data()
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.settings["input_boolean.opti_ev_akku_pause"] = True
    states = {**coordinator.device.async_read.return_value,
              "sensor.opti_house_consumption_w": 800,
              "binary_sensor.opti_ev_schnellladung": "on"}
    coordinator.manual_mode = "Akku schnell Entladen"
    assert coordinator._safe_mode(coordinator.manual_mode, states)[0] == "Akku nur Laden"
    coordinator.manual_mode = "Akku Netzladen"
    assert coordinator._safe_mode(coordinator.manual_mode, states)[0] == "Akku Netzladen"


@pytest.mark.parametrize("requested,temperature,soc,ev,expected", [
    ("Akku Automatisch", 22, 10, False, "Akku nur Laden"),
    ("Akku Dynamisch", 22, 10, False, "Akku nur Laden"),
    ("Akku Automatisch", 22, 95, False, "Akku nur Entladen"),
    ("Akku Dynamisch", 22, 95, False, "Akku nur Entladen"),
    ("Akku Automatisch", 0, 60, False, "Akku nur Entladen"),
    ("Akku Dynamisch", 0, 60, False, "Akku nur Entladen"),
    ("Akku Automatisch", 0, 10, False, "Akku Pause"),
    ("Akku Dynamisch", 50, 10, False, "Akku Pause"),
    ("Akku Automatisch", 22, 95, True, "Akku Pause"),
    ("Akku Dynamisch", 0, 60, True, "Akku Pause"),
    ("Akku schnell Entladen", 22, 95, True, "Akku Pause"),
    ("Akku nur Entladen", 0, 60, True, "Akku Pause"),
    ("Akku Dynamisch", 22, 60, True, "Akku nur Laden"),
    ("Akku nur Laden", 0, 60, False, "Akku Pause"),
    ("Akku schnell Laden", 4.9, 60, False, "Akku Pause"),
    ("Akku Netzladen", 50, 60, False, "Akku Pause"),
    ("Akku 0.2C Laden", 50, 60, False, "Akku Pause"),
    ("Akku nur Laden", 5, 60, False, "Akku nur Laden"),
    ("Akku schnell Laden", 49.9, 60, False, "Akku schnell Laden"),
    ("Akku nur Entladen", 0, 60, False, "Akku nur Entladen"),
    ("Akku Pause", 22, 60, True, "Akku Pause"),
])
@pytest.mark.parametrize("override", [False, True])
async def test_manual_direction_limits_combine_before_writing(
    coordinator, requested, temperature, soc, ev, expected, override
):
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.settings["input_boolean.opti_manuelle_ladegrenze"] = override
    coordinator.settings["input_boolean.opti_ev_akku_pause"] = ev
    coordinator.manual_mode = requested
    coordinator.write_enabled = True
    coordinator.device.async_read.return_value.update({
        "sensor.opti_battery_temp": temperature,
        "sensor.opti_soc": soc,
    })
    # Keep the genuine engine/temperature calculation. Only the external EV
    # latch is supplied directly so these cases do not depend on its delay.
    original = coordinator.engine.evaluate

    def evaluate(*args, **kwargs):
        result = original(*args, **kwargs)
        result.states["binary_sensor.opti_ev_schnellladung"] = "on" if ev else "off"
        return result

    with patch.object(coordinator.engine, "evaluate", side_effect=evaluate):
        data = await coordinator._async_update_data()
    assert data["mode"] == expected
    assert coordinator.device.async_apply.await_args.args[0] == expected
    if expected != requested:
        assert data["reason"] != "Manuelle Auswahl"


async def test_manual_temperature_policy_does_not_change_strategy_derating(coordinator):
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.device.async_read.return_value["sensor.opti_battery_temp"] = 0
    data = await coordinator._async_update_data()
    assert float(data["states"]["sensor.opti_charge_power_w"]) > 0
    assert "manuell" not in data["reason"].lower()


async def test_normal_power_updates_do_not_starve_write_sequence(coordinator, hass, entry):
    hass.config_entries.async_update_entry(entry, options={**entry.options, "sources": {"house_consumption": "sensor.house"}})
    hass.states.async_set("sensor.house", "800", {"unit_of_measurement": "W"})
    coordinator.async_listen_sources()
    coordinator.write_enabled = True
    # The coordinator catches exceptions raised by the device; record the
    # observations and assert outside the write sequence.
    observed = []

    async def apply(mode, params, current):
        observed.append(("start", current()))
        for watts in ("810", "820", "830"):
            hass.states.async_set("sensor.house", watts, {"unit_of_measurement": "W"})
            await asyncio.sleep(0)
            observed.append((watts, current()))
        hass.states.async_set("sensor.house", "unavailable", {"unit_of_measurement": "W"})
        await asyncio.sleep(0)
        observed.append(("unavailable", current()))

    coordinator.device.async_apply.side_effect = apply
    await coordinator._async_update_data()
    coordinator.device.async_apply.side_effect = None
    coordinator.write_enabled = False
    await coordinator.async_stop()
    coordinator._unsubscribe()  # HA entry callbacks can run after the explicit stop.
    # Fresh power samples must not cancel every write; data loss must.
    assert observed == [("start", True), ("810", True), ("820", True), ("830", True), ("unavailable", False)]


async def test_cell_voltage_updates_do_not_starve_write_sequence(coordinator, hass, entry):
    hass.config_entries.async_update_entry(entry, options={**entry.options, "sources": {"cell_voltage_min": "sensor.cell_min"}})
    hass.states.async_set("sensor.cell_min", "3.31", {"unit_of_measurement": "V"})
    coordinator.async_listen_sources()
    coordinator.write_enabled = True
    # The coordinator catches exceptions raised by the device; record the
    # observations and assert outside the write sequence.
    observed = []

    async def apply(mode, params, current):
        observed.append(("start", current()))
        for volt in ("3.30", "3.29", "3.31"):
            hass.states.async_set("sensor.cell_min", volt, {"unit_of_measurement": "V"})
            await asyncio.sleep(0)
            observed.append((volt, current()))
        hass.states.async_set("sensor.cell_min", "unavailable", {"unit_of_measurement": "V"})
        await asyncio.sleep(0)
        observed.append(("unavailable", current()))

    coordinator.device.async_apply.side_effect = apply
    await coordinator._async_update_data()
    coordinator.device.async_apply.side_effect = None
    coordinator.write_enabled = False
    await coordinator.async_stop()
    coordinator._unsubscribe()
    assert observed == [("start", True), ("3.30", True), ("3.29", True), ("3.31", True), ("unavailable", False)]


async def test_ev_state_age_does_not_invalidate_pending_command(coordinator, hass, entry):
    hass.config_entries.async_update_entry(entry, options={**entry.options, "source_max_age": 1,
        "sources": {"ev1_mode": "select.car", "ev1_charging": "binary_sensor.car"}})
    hass.states.async_set("select.car", "pv")
    hass.states.async_set("binary_sensor.car", "off")
    coordinator.write_enabled = True
    observed = []

    async def apply(mode, params, current):
        observed.append(current())
        later = dt_util.utcnow() + timedelta(seconds=2)
        with patch("custom_components.opti_akku.coordinator.dt_util.utcnow", return_value=later):
            observed.append(current())

    coordinator.device.async_apply.side_effect = apply
    await coordinator._async_update_data()
    coordinator.device.async_apply.side_effect = None
    coordinator.write_enabled = False
    assert observed == [True, True]

async def test_wizard_settings_seed_once_and_entity_changes_survive(coordinator, hass, entry):
    hass.config_entries.async_update_entry(entry, options={**entry.options,
        "settings_revision": "wizard-1", "settings": {"input_number.maxsoc": 89}})
    await coordinator.async_restore()
    assert coordinator.settings["input_number.maxsoc"] == 89
    await coordinator.async_set_setting("input_number.maxsoc", 92)
    await coordinator.async_restore()
    assert coordinator.settings["input_number.maxsoc"] == 92


async def test_invalid_stored_value_preserves_other_settings_and_disarms(coordinator):
    await coordinator._store.async_save({"settings": {"input_number.minsoc": "bad",
        "input_number.maxsoc": 91, "input_number.opti_forecast_optimismus": 40},
        "write_enabled": True, "writer_binding": coordinator._writer_binding})
    await coordinator.async_restore()
    assert coordinator.settings["input_number.maxsoc"] == 91
    assert coordinator.settings["input_number.opti_forecast_optimismus"] == 40
    assert coordinator.settings["input_number.minsoc"] == 10
    assert coordinator.write_enabled is False
    assert "minsoc" in coordinator._last_error


@pytest.mark.parametrize("binding", [None, ["other", 502, 3, "other-serial"]])
async def test_write_permission_is_bound_to_saved_device(coordinator, binding):
    await coordinator._store.async_save({"write_enabled": True, "writer_binding": binding})
    await coordinator.async_restore()
    assert coordinator.write_enabled is False


@pytest.mark.parametrize("cleanup_failed", [False, True])
async def test_superseded_command_only_alarms_if_cleanup_failed(coordinator, cleanup_failed):
    from custom_components.opti_akku.sma import StaleCommandError
    coordinator.write_enabled = True
    coordinator._last_apply = time.monotonic()
    confirmed = coordinator._last_apply
    err = StaleCommandError("newer prices")
    err.cleanup_failed = cleanup_failed
    coordinator.device.async_apply.side_effect = err
    result = await coordinator._async_update_data()
    assert bool(result["last_error"]) == cleanup_failed
    assert ("write" in coordinator.alerts._active) == cleanup_failed
    assert coordinator._last_apply == confirmed
    assert coordinator._last_signature is None


async def test_notification_choice_does_not_reload_writer(hass, entry, coordinator):
    from custom_components.opti_akku import _async_options_updated
    entry.runtime_data = coordinator
    hass.config_entries.async_update_entry(entry, options={**entry.options, "notification_service": "notify.phone"})
    with patch.object(hass.config_entries, "async_reload", AsyncMock()) as reload:
        await _async_options_updated(hass, entry)
    reload.assert_not_awaited()
    coordinator.device.async_apply.assert_not_awaited()


async def test_arbitrage_options_do_not_reload_or_pause_writer(
    hass, entry, coordinator
):
    from custom_components.opti_akku import _async_options_updated

    entry.runtime_data = coordinator
    coordinator.write_enabled = True
    hass.config_entries.async_update_entry(
        entry,
        options={
            **entry.options,
            "arbitrage_estimate": {
                "enabled": True,
                "battery_price_eur": 5000,
                "degradation_percent": 20,
                "cycles": 5000,
                "usable_capacity_kwh": 10,
                "charge_efficiency_percent": 90,
                "discharge_efficiency_percent": 90,
                "margin_ct": 2,
            },
        },
    )

    with patch.object(hass.config_entries, "async_reload", AsyncMock()) as reload:
        await _async_options_updated(hass, entry)

    reload.assert_not_awaited()
    coordinator.device.async_apply.assert_not_awaited()


async def test_startup_does_not_claim_240_seconds_of_stall(coordinator):
    coordinator.write_enabled = True
    coordinator.device.async_read.side_effect = OSError("offline")
    result = await coordinator._async_update_data()
    assert result["states"]["binary_sensor.opti_write_stalled"] == "off"
    coordinator._write_monitor_since -= 241
    result = await coordinator._async_update_data()
    assert result["states"]["binary_sensor.opti_write_stalled"] == "on"


async def test_reconcile_uses_monotonic_time_across_utc_rollback(coordinator):
    from custom_components.opti_akku.const import RECONCILE_SECONDS

    clock = [100.0]
    coordinator.write_enabled = True
    with patch("custom_components.opti_akku.coordinator.time.monotonic",
               side_effect=lambda: clock[0]):
        await coordinator._async_update_data()
        coordinator.device.async_apply.reset_mock()
        clock[0] += RECONCILE_SECONDS
        rolled_back = dt_util.utcnow() - timedelta(hours=1)
        with patch("custom_components.opti_akku.coordinator.dt_util.utcnow",
                   return_value=rolled_back):
            await coordinator._async_update_data()
    coordinator.device.async_apply.assert_awaited_once()


async def test_write_stall_uses_monotonic_time_across_utc_rollback(coordinator):
    clock = [100.0]
    coordinator.write_enabled = True
    with patch("custom_components.opti_akku.coordinator.time.monotonic",
               side_effect=lambda: clock[0]):
        await coordinator._async_update_data()
        clock[0] += 241
        coordinator.device.async_read.side_effect = OSError("offline")
        with patch("custom_components.opti_akku.coordinator.dt_util.utcnow",
                   return_value=dt_util.utcnow() - timedelta(hours=1)):
            result = await coordinator._async_update_data()
    assert result["states"]["binary_sensor.opti_write_stalled"] == "on"


async def test_block_violation_uses_monotonic_time_across_utc_rollback(coordinator):
    clock = [100.0]
    coordinator.write_enabled = True
    coordinator.device.async_read.return_value["sensor.opti_battery_power_w"] = -500
    with patch("custom_components.opti_akku.coordinator.time.monotonic",
               side_effect=lambda: clock[0]):
        await coordinator._async_update_data()
        clock[0] += 11
        await coordinator._async_update_data()
        clock[0] += 30
        with patch("custom_components.opti_akku.coordinator.dt_util.utcnow",
                   return_value=dt_util.utcnow() - timedelta(hours=1)):
            result = await coordinator._async_update_data()
    assert result["states"]["binary_sensor.opti_block_violation"] == "on"


async def test_block_violation_renewals_are_bounded_per_incident(coordinator):
    """A device that ignores the block gets three renewals, then only the alarm (#40)."""
    clock = [100.0]
    coordinator.write_enabled = True
    coordinator.device.async_read.return_value["sensor.opti_battery_power_w"] = -500
    with patch("custom_components.opti_akku.coordinator.time.monotonic",
               side_effect=lambda: clock[0]):
        result = await coordinator._async_update_data()
        mode = coordinator._last_signature[0]
        while clock[0] < 400:
            clock[0] += 15
            result = await coordinator._async_update_data()
    calls = coordinator.device.async_apply.await_args_list
    assert all(call.args[0] == mode for call in calls)
    # Initial write, three renewals (145, 175, 205), one regular renewal at 325.
    assert len(calls) == 5
    assert result["states"]["binary_sensor.opti_block_violation"] == "on"
    assert "trotz 3 Erneuerungen" in result["last_error"]


async def test_pending_renewal_keeps_open_block_incident_and_budget(coordinator):
    """A phased renewal must neither clear the alarm nor reset the renewal budget."""
    from custom_components.opti_akku.device import PendingCommandError

    clock = [100.0]
    coordinator.write_enabled = True
    coordinator.device.async_read.return_value["sensor.opti_battery_power_w"] = -500
    with patch("custom_components.opti_akku.coordinator.time.monotonic",
               side_effect=lambda: clock[0]):
        await coordinator._async_update_data()
        for _ in range(3):
            clock[0] += 15
            result = await coordinator._async_update_data()
        assert result["states"]["binary_sensor.opti_block_violation"] == "on"
        coordinator.device.async_apply.side_effect = PendingCommandError("pending")
        states = []
        while clock[0] < 400:
            clock[0] += 15
            result = await coordinator._async_update_data()
            states.append(result["states"]["binary_sensor.opti_block_violation"])
        assert coordinator._violation_renewals == 2
        coordinator.device.async_apply.side_effect = None
        while clock[0] < 600:
            clock[0] += 15
            result = await coordinator._async_update_data()
            states.append(result["states"]["binary_sensor.opti_block_violation"])
        assert coordinator._violation_renewals == 3
        assert "trotz 3 Erneuerungen" in result["last_error"]
        coordinator.device.async_read.return_value["sensor.opti_battery_power_w"] = 0
        clock[0] += 15
        cleared = await coordinator._async_update_data()
    assert set(states) == {"on"}
    assert cleared["states"]["binary_sensor.opti_block_violation"] == "off"


async def test_block_violation_requires_confirmed_command(coordinator):
    """Without a confirmed write of the current mode, power says nothing about it."""
    clock = [100.0]
    coordinator.write_enabled = True
    coordinator.device.async_read.return_value["sensor.opti_battery_power_w"] = -500
    with patch("custom_components.opti_akku.coordinator.time.monotonic",
               side_effect=lambda: clock[0]):
        await coordinator._async_update_data()
        coordinator.device.async_apply.side_effect = OSError("write failed")
        clock[0] += 125
        await coordinator._async_update_data()
        for _ in range(4):
            clock[0] += 15
            result = await coordinator._async_update_data()
    assert result["states"]["binary_sensor.opti_block_violation"] == "off"


async def test_write_read_guard_uses_monotonic_elapsed_time(coordinator):
    clock = [100.0]
    accepted = []

    async def delayed_apply(_mode, _params, current):
        clock[0] += 31
        accepted.append(current())

    coordinator.write_enabled = True
    coordinator.device.async_apply.side_effect = delayed_apply
    with patch("custom_components.opti_akku.coordinator.time.monotonic",
               side_effect=lambda: clock[0]), patch(
                   "custom_components.opti_akku.coordinator.dt_util.utcnow",
                   return_value=dt_util.utcnow() - timedelta(hours=1)):
        await coordinator._async_update_data()
    assert accepted == [False]


async def test_plant_balance_feeds_one_profile_and_keeps_inverter_ac(coordinator, hass):
    options = {**coordinator.entry.options, "plant_mode": "balance", "plant_meter_confirmed": True,
               "additional_ac_sources": ["sensor.second_ac"], "excluded_load_sources": ["sensor.ev_load"],
               "forecast_min_load_w": 150}
    hass.config_entries.async_update_entry(coordinator.entry, options=options)
    hass.states.async_set("sensor.second_ac", "1", {"unit_of_measurement": "kW"})
    hass.states.async_set("sensor.ev_load", "500", {"unit_of_measurement": "W"})
    data = await coordinator._async_update_data()
    assert float(data["states"]["sensor.opti_house_raw_w"]) == 1800
    assert float(data["states"]["sensor.opti_house_consumption_w"]) == 1800
    assert float(data["states"]["sensor.opti_house_consumption_60min_w"]) == 1300
    assert float(data["states"]["sensor.opti_pv_power_w"]) == 2500
    assert "sensor.opti_house_consumption_60min_w" not in coordinator.engine.snapshot()["samples"]
    assert data["load_profile"]["warming_up"] is True
    hass.states.async_set("sensor.second_ac", "unavailable", {"unit_of_measurement": "kW"})
    data = await coordinator._async_update_data()
    assert data["states"]["sensor.opti_house_consumption_w"] == "unavailable"
    assert data["states"]["sensor.opti_house_consumption_60min_w"] == "unavailable"
    assert data["source_errors"]["plant:sensor.second_ac"] == "invalid_value"


async def test_score_ev_opt_in_uses_cleaned_load_without_changing_real_house(coordinator, hass):
    options = {**coordinator.entry.options,
               "sources": {"ev1_power": "sensor.ev", "ev1_charging": "binary_sensor.ev"},
               "demand_forecast": {"house_includes_ev": True}}
    hass.config_entries.async_update_entry(coordinator.entry, options=options)
    hass.states.async_set("sensor.ev", "500", {"unit_of_measurement": "W"})
    hass.states.async_set("binary_sensor.ev", "on")
    data = await coordinator._async_update_data()
    assert float(data["states"]["sensor.opti_house_consumption_w"]) == 800
    assert float(data["states"]["sensor.opti_house_consumption_60min_w"]) == 800
    assert float(data["states"]["sensor.opti_forecast_house_60min_w"]) == 300
    hass.states.async_set("sensor.ev", "unavailable", {"unit_of_measurement": "W"})
    invalid = await coordinator._async_update_data()
    assert invalid["states"]["sensor.opti_forecast_house_60min_w"] == "unavailable"
    assert len(coordinator.engine.snapshot()["samples"]["sensor.opti_forecast_house_60min_w"]) == 1
    assert invalid["reserve_plan"]["score_load_error"] == "ev_power"


async def test_ev_power_ahead_of_house_load_marks_the_score_and_holds_the_horizon(
    coordinator, hass, freezer
):
    """Charge start (#155): wallbox power arrives before the house load contains it."""
    # Ausserhalb des Winter-Tors (#257), sonst ist der Horizont immer lang.
    freezer.move_to("2026-10-22T01:45:00+00:00")
    options = {**coordinator.entry.options,
               "sources": {"ev1_power": "sensor.ev", "ev1_charging": "binary_sensor.ev",
                           "forecast_today": "sensor.pv_today", "forecast_tomorrow": "sensor.pv_tomorrow"},
               "demand_forecast": {"house_includes_ev": True}}
    hass.config_entries.async_update_entry(coordinator.entry, options=options)
    rising = (dt_util.now() + timedelta(hours=3)).isoformat()
    hass.states.async_set("sun.sun", "below_horizon", {"next_rising": rising, "next_setting": rising})
    for entity in ("sensor.pv_today", "sensor.pv_tomorrow"):
        hass.states.async_set(entity, "50", {"unit_of_measurement": "kWh"})
    hass.states.async_set("sensor.ev", "0", {"unit_of_measurement": "W"})
    hass.states.async_set("binary_sensor.ev", "off")
    horizon, sunny = "binary_sensor.opti_peak_horizont_lang", "sensor.opti_forecast_score_sonnentag"
    data = await coordinator._async_update_data()
    assert data["states"][sunny] == "10"
    assert data["states"][horizon] == "off"
    hass.states.async_set("binary_sensor.ev", "on")
    hass.states.async_set("sensor.ev", "9600", {"unit_of_measurement": "W"})
    start = await coordinator._async_update_data()
    assert start["reserve_plan"]["score_load_error"] == "ev_power"
    assert start["attributes"][sunny]["load_source"] == "raw_60min_ev_fallback"
    assert start["states"][horizon] == "off"
    assert "EV-bereinigte Last fehlt" in start["attributes"][horizon]["branch"]


async def test_nonlegacy_ev_gap_holds_horizon_until_clean_daily_mean_recovers(coordinator, hass):
    """A missing EV subtraction must not turn an EV-heavy night into a long horizon."""
    options = {**coordinator.entry.options, "plant_mode": "balance", "plant_meter_confirmed": True,
               "forecast_min_load_w": 0,
               "sources": {"ev1_power": "sensor.ev", "ev1_charging": "binary_sensor.ev",
                           "forecast_today": "sensor.pv_today", "forecast_tomorrow": "sensor.pv_tomorrow"},
               "demand_forecast": {"house_includes_ev": True}}
    hass.config_entries.async_update_entry(coordinator.entry, options=options)
    # Balance mode derives the house load from AC power and grid flow.
    coordinator.device.async_read.return_value["sensor.opti_pv_power_w"] = 11700
    hass.states.async_set("sun.sun", "below_horizon", {
        "next_rising": "2026-10-22T07:50:00+02:00",
        "next_setting": "2026-10-22T18:20:00+02:00",
    })
    now = datetime(2026, 10, 22, 1, 45, tzinfo=UTC)
    # The real coordinator and engine collect enough minute samples for a valid
    # 24-hour mean; no private engine buckets or attributes are injected.
    for minute in range(721):
        observed_at = now - timedelta(minutes=720 - minute)
        with patch("custom_components.opti_akku.coordinator.dt_util.utcnow",
                   return_value=observed_at):
            hass.states.async_set("binary_sensor.ev", "on",
                                  timestamp=observed_at.timestamp())
            if minute % 10 == 0:
                hass.states.async_set("sensor.ev", "9500", {"unit_of_measurement": "W"},
                                      timestamp=observed_at.timestamp())
                for entity in ("sensor.pv_today", "sensor.pv_tomorrow"):
                    hass.states.async_set(entity, "9.6", {"unit_of_measurement": "kWh"},
                                          timestamp=observed_at.timestamp())
            data = await coordinator._async_update_data()

    horizon = "binary_sensor.opti_peak_horizont_lang"
    sunny = "sensor.opti_forecast_score_sonnentag"
    daily = "sensor.opti_forecast_house_24h_w"
    assert data["attributes"][daily]["coverage_ok"] is True
    assert float(data["states"][daily]) == pytest.approx(500, abs=1)
    assert data["attributes"][sunny]["load_source"] == "tagesmittel_24h"
    assert (data["states"][sunny], data["states"][horizon]) == ("8", "off")
    assert data["attributes"][horizon]["an_quelle"] == "score"

    hass.states.async_set("sensor.ev", "unavailable", {"unit_of_measurement": "W"},
                          timestamp=(now + timedelta(minutes=1)).timestamp())
    with patch("custom_components.opti_akku.coordinator.dt_util.utcnow",
               return_value=now + timedelta(minutes=1)):
        gap = await coordinator._async_update_data()
    assert gap["reserve_plan"]["score_load_error"] == "ev_power"
    assert gap["states"][sunny] == "0"
    assert gap["states"][horizon] == "off"
    assert gap["attributes"][horizon]["an_quelle"] == "score"
    assert gap["attributes"][sunny]["load_source"] == "raw_60min_ev_fallback"
    assert "EV-bereinigte Last fehlt (raw_60min_ev_fallback)" in gap["attributes"][horizon]["branch"]

    hass.states.async_set("sensor.ev", "9500", {"unit_of_measurement": "W"},
                          timestamp=(now + timedelta(minutes=2)).timestamp())
    with patch("custom_components.opti_akku.coordinator.dt_util.utcnow",
               return_value=now + timedelta(minutes=2)):
        recovered = await coordinator._async_update_data()
    assert recovered["attributes"][sunny]["load_source"] == "tagesmittel_24h"
    assert float(recovered["attributes"][sunny]["tagesmittel_24h_w"]) == pytest.approx(500, abs=1)
    assert (recovered["states"][sunny], recovered["states"][horizon]) == ("8", "off")
    assert recovered["attributes"][horizon]["an_quelle"] == "score"

    hass.states.async_set("sensor.pv_today", "1.0", {"unit_of_measurement": "kWh"},
                          timestamp=(now + timedelta(minutes=3)).timestamp())
    with patch("custom_components.opti_akku.coordinator.dt_util.utcnow",
               return_value=now + timedelta(minutes=3)):
        lower_forecast = await coordinator._async_update_data()
    assert lower_forecast["attributes"][sunny]["load_source"] == "tagesmittel_24h"
    assert (lower_forecast["states"][sunny], lower_forecast["states"][horizon]) == ("1", "on")


async def test_nonlegacy_score_subtracts_only_ev_not_already_excluded(coordinator, hass):
    options = {**coordinator.entry.options, "plant_mode": "balance", "plant_meter_confirmed": True,
               "additional_ac_sources": ["sensor.second_ac"],
               "excluded_load_sources": ["sensor.ev1", "sensor.other"],
               "forecast_min_load_w": 1600,
               "sources": {"ev1_power": "sensor.ev1", "ev1_charging": "binary_sensor.ev1",
                           "ev2_power": "sensor.ev2", "ev2_charging": "binary_sensor.ev2"},
               "demand_forecast": {"house_includes_ev": True}}
    hass.config_entries.async_update_entry(coordinator.entry, options=options)
    for entity, value in (("sensor.second_ac", 2000), ("sensor.ev1", 500),
                          ("sensor.ev2", 600), ("sensor.other", 200)):
        hass.states.async_set(entity, str(value), {"unit_of_measurement": "W"})
    for entity in ("binary_sensor.ev1", "binary_sensor.ev2"):
        hass.states.async_set(entity, "on")
    data = await coordinator._async_update_data()
    assert float(data["states"]["sensor.opti_house_consumption_w"]) == 2800
    assert float(data["states"]["sensor.opti_base_load_raw_w"]) == 2100
    assert float(data["states"]["sensor.opti_forecast_house_instant_w"]) == 1500
    assert float(data["states"]["sensor.opti_forecast_house_60min_w"]) == 1600
    assert float(data["states"]["sensor.opti_house_consumption_60min_w"]) == 2100
    changed = {**options, "sources": {**options["sources"],
                                      "ev2_charging": "binary_sensor.ev2_new"}}
    hass.config_entries.async_update_entry(coordinator.entry, options=changed)
    hass.states.async_set("binary_sensor.ev2_new", "on")
    await coordinator._async_update_data()
    assert len(coordinator._score_load_profile.snapshot()["samples"]) == 1
    hass.states.async_set("sensor.ev2", "unavailable", {"unit_of_measurement": "W"})
    invalid = await coordinator._async_update_data()
    assert invalid["states"]["sensor.opti_forecast_house_60min_w"] == "unavailable"
    assert invalid["states"]["sensor.opti_house_consumption_60min_w"] != "unavailable"


async def test_score_history_is_dropped_after_ev_binding_change(coordinator, hass):
    options = {**coordinator.entry.options,
               "sources": {"ev1_power": "sensor.ev", "ev1_charging": "binary_sensor.ev"},
               "demand_forecast": {"house_includes_ev": True}}
    hass.config_entries.async_update_entry(coordinator.entry, options=options)
    hass.states.async_set("sensor.ev", "500", {"unit_of_measurement": "W"})
    hass.states.async_set("binary_sensor.ev", "on")
    await coordinator._async_update_data()
    saved = coordinator._stored_data()
    assert saved["engine"]["samples"]["sensor.opti_forecast_house_60min_w"]
    changed = {**options, "sources": {**options["sources"],
                                      "ev1_charging": "binary_sensor.changed_ev"}}
    hass.config_entries.async_update_entry(coordinator.entry, options=changed)
    restored = OptiCoordinator(hass, coordinator.entry, device(),
                               await hass.async_add_executor_job(StrategyEngine))
    try:
        restored._store.async_load = AsyncMock(return_value=saved)
        await restored.async_restore()
        samples = restored.engine.snapshot()["samples"]
        assert "sensor.opti_forecast_house_60min_w" not in samples
        assert samples["sensor.opti_house_consumption_60min_w"]
    finally:
        await restored.async_stop()


async def test_nonlegacy_ev_score_is_weighted_across_irregular_updates(coordinator, hass):
    options = {**coordinator.entry.options, "plant_mode": "balance", "plant_meter_confirmed": True,
               "additional_ac_sources": ["sensor.second_ac"],
               "forecast_min_load_w": 0,
               "sources": {"ev1_power": "sensor.ev", "ev1_charging": "binary_sensor.ev"},
               "demand_forecast": {"house_includes_ev": True}}
    hass.config_entries.async_update_entry(coordinator.entry, options=options)
    start = dt_util.utcnow()
    for offset in (0, 60, 61, 62, 63, 64):
        with patch("custom_components.opti_akku.coordinator.dt_util.utcnow",
                   return_value=start + timedelta(seconds=offset)):
            hass.states.async_set("binary_sensor.ev", "off")
            hass.states.async_set("sensor.second_ac", "3200" if offset >= 61 else "0",
                                  {"unit_of_measurement": "W"})
            data = await coordinator._async_update_data()
    assert data["states"]["sensor.opti_forecast_house_instant_w"] != "unavailable", data["source_errors"]
    assert float(data["states"]["sensor.opti_forecast_house_instant_w"]) == 4000
    assert 950 <= float(data["states"]["sensor.opti_forecast_house_60min_w"]) <= 1050
    assert len(coordinator._score_load_profile.snapshot()["samples"]) == 6


async def test_plant_source_invalidated_during_write_cancels_guard(coordinator, hass):
    hass.config_entries.async_update_entry(coordinator.entry, options={**coordinator.entry.options,
        "plant_mode": "balance", "plant_meter_confirmed": True, "forecast_min_load_w": 0,
        "additional_ac_sources": ["sensor.second_ac"]})
    hass.states.async_set("sensor.second_ac", 500, {"unit_of_measurement": "W"})
    coordinator.write_enabled = True
    observed = []

    async def apply(mode, params, current):
        observed.append(current())
        hass.states.async_set("sensor.second_ac", "unavailable", {"unit_of_measurement": "W"})
        observed.append(current())

    coordinator.device.async_apply.side_effect = apply
    await coordinator._async_update_data()
    coordinator.device.async_apply.side_effect = None
    coordinator.device.async_apply.assert_awaited_once()
    assert observed == [True, False]


async def test_idle_excluded_source_keeps_balance_but_outage_still_cancels_write(coordinator, hass):
    hass.config_entries.async_update_entry(coordinator.entry, options={**coordinator.entry.options,
        "plant_mode": "balance", "plant_meter_confirmed": True, "forecast_min_load_w": 0,
        "excluded_load_sources": ["sensor.ev_load"],
        "event_based_excluded_sources": ["sensor.ev_load"]})
    hass.states.async_set("sensor.ev_load", "0", {"unit_of_measurement": "W"})
    now = dt_util.utcnow() + timedelta(days=7)
    coordinator.write_enabled = True
    observed = []

    async def apply(mode, params, current):
        observed.append(current())
        hass.states.async_set("sensor.ev_load", "unavailable", {"unit_of_measurement": "W"})
        observed.append(current())

    coordinator.device.async_apply.side_effect = apply
    with patch("custom_components.opti_akku.coordinator.dt_util.utcnow", return_value=now):
        data = await coordinator._async_update_data()
    coordinator.device.async_apply.side_effect = None
    coordinator.device.async_apply.assert_awaited_once()
    assert observed == [True, False]
    assert float(data["states"]["sensor.opti_house_raw_w"]) == 800
    assert data["attributes"]["sensor.opti_house_raw_w"]["stale_zero_sources"] == ["sensor.ev_load"]


async def test_disabled_strategy_observes_without_engine_or_provider(hass, entry):
    hass.config_entries.async_update_entry(entry, options={"strategy_enabled": False, "sources": {},
        "single_writer_confirmed": True, "price_provider": "tibber"})
    engine = await hass.async_add_executor_job(StrategyEngine)
    coordinator = OptiCoordinator(hass, entry, device(), engine)
    await coordinator.async_restore()
    try:
        with patch.object(engine, "evaluate", side_effect=AssertionError("Strategy must not run")):
            data = await coordinator._async_update_data()
        assert data["mode"] == "Beobachtung"
        assert not data["source_errors"]
        assert coordinator._price_task is None
        coordinator.device.async_apply.assert_not_awaited()
        with pytest.raises(HomeAssistantError):
            await coordinator.async_set_write_enabled(True)
    finally:
        await coordinator.async_stop()


async def test_manual_adapter_without_strategy_needs_no_house_and_keeps_soc_guard(hass, entry):
    hass.config_entries.async_update_entry(entry, options={"strategy_enabled": False, "sources": {},
        "single_writer_confirmed": True})
    engine = await hass.async_add_executor_job(StrategyEngine)
    coordinator = OptiCoordinator(hass, entry, device(), engine)
    await coordinator.async_restore()
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    try:
        await coordinator.async_set_mode("Akku schnell Entladen")
        await coordinator.async_set_write_enabled(True)
        assert coordinator.device.async_apply.await_args.args[0] == "Akku schnell Entladen"
        coordinator.device.async_read.return_value["sensor.opti_soc"] = 1
        data = await coordinator._async_update_data()
        assert data["mode"] == "Akku Pause"
        assert coordinator.device.async_apply.await_args.args[0] == "Akku Pause"
        assert "Akku Dynamisch" not in coordinator.supported_modes
        await coordinator.async_set_mode("Beobachtung")
        coordinator.device.async_apply.reset_mock()
        await coordinator._async_update_data()
        coordinator.device.async_apply.assert_not_awaited()
        assert not coordinator.write_enabled
    finally:
        await coordinator.async_stop()


async def test_manual_without_strategy_preserves_ev_lock_and_release_delay(hass, entry):
    hass.config_entries.async_update_entry(entry, options={"strategy_enabled": False, "single_writer_confirmed": True,
        "sources": {"ev1_mode": "select.ev", "ev1_charging": "binary_sensor.ev"}})
    hass.states.async_set("select.ev", "now")
    hass.states.async_set("binary_sensor.ev", "on")
    engine = await hass.async_add_executor_job(StrategyEngine)
    coordinator = OptiCoordinator(hass, entry, device(), engine)
    await coordinator.async_restore()
    coordinator.settings.update({"input_boolean.akku_opti_automatik": True, "input_boolean.opti_ev_akku_pause": True})
    try:
        coordinator.manual_mode = "Akku schnell Entladen"
        data = await coordinator._async_update_data()
        assert data["mode"] != "Akku schnell Entladen"
        assert data["states"]["binary_sensor.opti_ev_schnellladung"] == "on"
        hass.states.async_set("binary_sensor.ev", "unavailable")
        data = await coordinator._async_update_data()
        assert data["states"]["binary_sensor.opti_ev_schnellladung"] == "on"
        now = dt_util.utcnow()
        states = {"binary_sensor.opti_ev_lp1_schnell": "off", "binary_sensor.opti_ev_lp2_schnell": "off"}
        coordinator._add_manual_ev_safety(states, now)
        coordinator._add_manual_ev_safety(states, now + timedelta(seconds=299))
        assert states["binary_sensor.opti_ev_schnellladung"] == "on"
        coordinator._add_manual_ev_safety(states, now + timedelta(seconds=300))
        assert states["binary_sensor.opti_ev_schnellladung"] == "off"
    finally:
        await coordinator.async_stop()


@pytest.mark.parametrize("broken", [
    {"binary_sensor.ev_smart_cost": "unavailable"},
    {"select.ev": "unavailable"},
    {"binary_sensor.ev": "unknown"},
])
async def test_manual_with_strategy_locks_discharge_on_missing_ev_source(coordinator, hass, broken):
    """Documented: manual discharge stays locked while a configured EV source is missing."""
    for entity, value in {"select.ev": "smart", "binary_sensor.ev": "on",
                          "binary_sensor.ev_smart_cost": "off"}.items():
        hass.states.async_set(entity, value)
    hass.states.async_set("sensor.house", "800", {"unit_of_measurement": "W"})
    hass.config_entries.async_update_entry(coordinator.entry, options={**coordinator.entry.options, "sources": {
        "ev1_mode": "select.ev", "ev1_charging": "binary_sensor.ev",
        "ev1_smart_cost": "binary_sensor.ev_smart_cost", "house_consumption": "sensor.house"}})
    coordinator.settings.update({"input_boolean.akku_opti_automatik": True,
                                 "input_boolean.opti_ev_akku_pause": True})
    assert coordinator.strategy_enabled
    coordinator.manual_mode = "Akku schnell Entladen"
    # PV charging without active smart cost does not lock.
    assert (await coordinator._async_update_data())["mode"] == "Akku schnell Entladen"

    healthy = {entity: hass.states.get(entity).state for entity in broken}
    for entity, value in broken.items():
        hass.states.async_set(entity, value)
    with patch.object(coordinator, "_schedule_routine_save") as save:
        data = await coordinator._async_update_data()
    assert save.call_args.kwargs["force"] is True  # a crash must not lose the lock
    assert data["mode"] == "Akku nur Laden"
    assert data["reason"] == "EV-Ladung sperrt die Entladung des Hausakkus"
    # The automatic rule is unchanged: missing data alone starts no lock there.
    assert data["states"]["binary_sensor.opti_ev_schnellladung"] == "off"
    coordinator.manual_mode = None
    assert "EV" not in (await coordinator._async_update_data())["reason"]

    # Released only after five minutes of valid data.
    coordinator.manual_mode = "Akku schnell Entladen"
    for entity, value in healthy.items():
        hass.states.async_set(entity, value)
    assert (await coordinator._async_update_data())["mode"] == "Akku nur Laden"
    coordinator._manual_ev_clear_since -= timedelta(seconds=300)
    assert (await coordinator._async_update_data())["mode"] == "Akku schnell Entladen"


async def test_manual_with_strategy_ignores_ev_lock_without_ev_source(coordinator, hass):
    hass.states.async_set("sensor.house", "800", {"unit_of_measurement": "W"})
    hass.config_entries.async_update_entry(coordinator.entry, options={
        **coordinator.entry.options, "sources": {"house_consumption": "sensor.house"}})
    coordinator.settings.update({"input_boolean.akku_opti_automatik": True,
                                 "input_boolean.opti_ev_akku_pause": True})
    coordinator.manual_mode = "Akku schnell Entladen"
    # Nor does a lock restored from observation mode or a removed source.
    coordinator._manual_ev_latched = True
    assert (await coordinator._async_update_data())["mode"] == "Akku schnell Entladen"
    assert not coordinator._manual_ev_latched
    # A half configured charge point is no usable source, so it locks.
    hass.config_entries.async_update_entry(coordinator.entry, options={
        **coordinator.entry.options,
        "sources": {"house_consumption": "sensor.house", "ev1_charging": "binary_sensor.ev"}})
    assert (await coordinator._async_update_data())["mode"] == "Akku nur Laden"


async def test_invalid_plant_options_are_diagnosed_without_profile_exception(coordinator, hass):
    hass.config_entries.async_update_entry(coordinator.entry, options={**coordinator.entry.options,
        "plant_mode": "balance", "plant_meter_confirmed": True, "forecast_min_load_w": 5001})
    data = await coordinator._async_update_data()
    assert data["source_errors"]["plant:forecast_min_load_w"] == "invalid_value"
    assert data["mode"] == "Akku Pause"
    assert data["load_profile"]["valid"] is False


async def test_manual_write_permission_is_not_restored_as_strategy_permission(hass, entry):
    hass.config_entries.async_update_entry(entry, options={**entry.options, "strategy_enabled": False})
    engine = await hass.async_add_executor_job(StrategyEngine)
    old = OptiCoordinator(hass, entry, device(), engine)
    await old.async_restore()
    old.write_enabled = True
    saved = old._stored_data()
    assert saved["strategy_enabled"] is False
    old.write_enabled = False
    await old.async_stop()
    hass.config_entries.async_update_entry(entry, options={**entry.options, "strategy_enabled": True})
    new = OptiCoordinator(hass, entry, device(), await hass.async_add_executor_job(StrategyEngine))
    await new._store.async_save(saved)
    try:
        await new.async_restore()
        assert new.manual_mode is None
        assert new.write_enabled is False
        await new._async_update_data()
        new.device.async_apply.assert_not_awaited()
    finally:
        await new.async_stop()


async def test_reason_sensor_exposes_decision_id_without_wattage(coordinator, entry):
    from custom_components.opti_akku.sensor import OptiAkkuDiagnosticSensor
    coordinator.async_set_updated_data(await coordinator._async_update_data())
    entry.runtime_data = coordinator
    sensor = OptiAkkuDiagnosticSensor(entry, "reason")
    assert sensor.native_value == coordinator.data["reason"]
    assert sensor.extra_state_attributes == {
        "decision_id": coordinator.data["decision_id"],
        "engine_mode": coordinator.data["engine_requested_mode"],
        "charge_power_limits": [],
    }


async def test_unproven_control_release_is_visible(coordinator, entry):
    from custom_components.opti_akku.sensor import OptiAkkuDiagnosticSensor
    coordinator.device.supports_control_release = False
    data = await coordinator._async_update_data()
    coordinator.async_set_updated_data(data)
    entry.runtime_data = coordinator
    sensor = OptiAkkuDiagnosticSensor(entry, "control_release")
    assert sensor.native_value == "not_supported"
    assert "not_confirmed" in sensor.options
    coordinator.device.supports_control_release = True
    coordinator.async_set_updated_data(await coordinator._async_update_data())
    assert sensor.native_value == "not_confirmed"


async def test_connection_status_records_only_raw_inverter_status(coordinator, entry):
    """Night readiness incidents need the raw device code in history (#103)."""
    from homeassistant.const import MATCH_ALL
    from custom_components.opti_akku.sensor import async_setup_entry

    coordinator.async_set_updated_data(await coordinator._async_update_data())
    entry.runtime_data = coordinator
    added = []
    await async_setup_entry(coordinator.hass, entry, lambda entities: added.extend(entities))
    sensor = next(entity for entity in added if getattr(entity, "_data_key", None) == "connection_status")

    assert sensor.native_value == "ready"
    assert sensor.extra_state_attributes["inverter_status"] == 235
    assert "inverter_status" not in sensor._unrecorded_attributes
    assert MATCH_ALL not in sensor._unrecorded_attributes
    assert {"write_ready", "elapsed_seconds", "good_reads"} <= sensor._unrecorded_attributes


async def test_command_evidence_sensor_is_additive_and_unrecorded(coordinator, entry):
    from homeassistant.const import MATCH_ALL
    from custom_components.opti_akku.sensor import (
        OptiAkkuDiagnosticSensor,
        OptiAkkuReportSensor,
    )

    coordinator.write_enabled = True
    coordinator.async_set_updated_data(await coordinator._async_update_data())
    entry.runtime_data = coordinator
    evidence = OptiAkkuReportSensor(entry, "command_evidence")
    confirmation = OptiAkkuDiagnosticSensor(entry, "command_confirmation")
    last_write = OptiAkkuDiagnosticSensor(entry, "last_write")

    assert evidence.unique_id == f"{entry.entry_id}_diagnostic_command_evidence"
    assert evidence.native_value == "completed"
    assert evidence.extra_state_attributes["setpoint_readback"] == "not_supported"
    assert evidence._unrecorded_attributes == frozenset({MATCH_ALL})
    assert confirmation.unique_id == f"{entry.entry_id}_diagnostic_command_confirmation"
    assert last_write.unique_id == f"{entry.entry_id}_diagnostic_last_write"


async def test_last_write_values_sensor_exposes_compact_state_and_evidence(coordinator, entry):
    from custom_components.opti_akku.sensor import OptiAkkuReportSensor

    coordinator.device.last_write_values = {
        "summary": "40151=803, 40793=0",
        "status": "completed",
        "requested_mode": "Akku Pause",
        "written_at": "2026-09-21T12:00:00+00:00",
        "register_writes": [
            {"address": 40151, "value": 803},
            {"address": 40793, "value": 0},
        ],
        "device_effect": "not_verified",
    }
    coordinator.async_set_updated_data(await coordinator._async_update_data())
    entry.runtime_data = coordinator
    sensor = OptiAkkuReportSensor(entry, "last_write_values")

    assert sensor.native_value == "40151=803, 40793=0"
    assert sensor.extra_state_attributes == {
        "status": "completed",
        "requested_mode": "Akku Pause",
        "written_at": "2026-09-21T12:00:00+00:00",
        "register_writes": [
            {"address": 40151, "value": 803},
            {"address": 40793, "value": 0},
        ],
        "device_effect": "not_verified",
    }


async def test_arbitrage_sensor_is_display_only(coordinator, entry, hass):
    from custom_components.opti_akku.sensor import OptiAkkuArbitrageSensor

    hass.states.async_set(
        "sensor.test_price", "0.10", {"unit_of_measurement": "EUR/kWh"}
    )
    hass.config_entries.async_update_entry(
        entry,
        options={
            **entry.options,
            "price_unit": "EUR/kWh",
            "sources": {
                **entry.options.get("sources", {}),
                "price_current": "sensor.test_price",
            },
        },
    )
    baseline = await coordinator._async_update_data()
    hass.config_entries.async_update_entry(
        entry,
        options={
            **entry.options,
            "arbitrage_estimate": {
                "enabled": True,
                "battery_price_eur": 5000,
                "degradation_percent": 20,
                "cycles": 5000,
                "usable_capacity_kwh": 10,
                "charge_efficiency_percent": 90,
                "discharge_efficiency_percent": 90,
                "margin_ct": 2,
            },
        },
    )
    data = await coordinator._async_update_data()
    coordinator.async_set_updated_data(data)
    entry.runtime_data = coordinator
    sensor = OptiAkkuArbitrageSensor(entry, "arbitrage_estimate")

    assert data["mode"] == baseline["mode"]
    assert data["reason"] == baseline["reason"]
    coordinator.device.async_apply.assert_not_awaited()
    assert data["arbitrage_estimate"]["status"] == "ready"
    assert sensor.native_value == pytest.approx(6.79, abs=0.001)
    assert sensor.native_unit_of_measurement == "ct/kWh"
    assert sensor.extra_state_attributes["informational_only"] is True
    assert sensor.extra_state_attributes["controls_battery"] is False

    hass.states.async_set(
        "sensor.test_price", "unavailable", {"unit_of_measurement": "EUR/kWh"}
    )
    missing = await coordinator._async_update_data()
    assert missing["arbitrage_estimate"]["status"] == "price_missing"

    coordinator.strategy_enabled = False
    disabled = await coordinator._async_update_data()
    assert disabled["arbitrage_estimate"]["status"] == "strategy_disabled"

    coordinator.async_set_updated_data({})
    assert sensor.native_value is None
    assert sensor.extra_state_attributes is None


@pytest.mark.parametrize(
    ("demand_status", "expected_profile_ready"),
    [("learning", False), ("ready", True)],
)
async def test_arbitrage_receives_passive_terminal_value_context(
    coordinator, entry, hass, demand_status, expected_profile_ready
):
    forecast_slots = [{
        "start": "2026-09-18T08:00:00+00:00",
        "end": "2026-09-18T08:30:00+00:00",
        "load_w": 1000,
        "pv_p10_w": 0,
    }]
    hass.config_entries.async_update_entry(
        entry,
        options={
            **entry.options,
            "demand_forecast": {"enabled": True, "sources": {}},
        },
    )
    with (
        patch.object(
            coordinator._demand_forecast,
            "update",
            return_value={
                "status": demand_status,
                "forecast_slots": forecast_slots,
                "pv_cover_from": "2026-09-18T08:30:00+00:00",
                "profile_ready": True,
            },
        ),
        patch(
            "custom_components.opti_akku.coordinator.build_arbitrage_estimate",
            return_value={"status": "not_configured", "controls_battery": False},
        ) as build,
    ):
        data = await coordinator._async_update_data()

    context = build.call_args.kwargs["terminal_context"]
    assert context["forecast_slots"] == forecast_slots
    assert context["profile_ready"] is expected_profile_ready
    assert context["battery_capacity_kwh"] == 12.8
    assert context["current_soc"] == 60
    assert data["arbitrage_estimate"]["controls_battery"] is False
    coordinator.device.async_apply.assert_not_awaited()


async def test_arbitrage_observation_failure_cannot_fail_update(
    coordinator, entry
):
    with patch(
        "custom_components.opti_akku.coordinator.build_arbitrage_estimate",
        side_effect=RuntimeError("display failed"),
    ):
        data = await coordinator._async_update_data()

    assert data["arbitrage_estimate"] == {
        "status": "error", "informational_only": True, "controls_battery": False
    }
    assert data["online"] is True
    coordinator.device.async_apply.assert_not_awaited()


def active_hold_options():
    return {
        "enabled": True,
        "hold_enabled": True,
        "battery_price_eur": 5000,
        "degradation_percent": 20,
        "cycles": 5000,
        "usable_capacity_kwh": 10,
        "charge_efficiency_percent": 90,
        "discharge_efficiency_percent": 90,
        "margin_ct": 2,
    }


def active_hold_report(now):
    return {
        "status": "ready",
        "hold_enabled": True,
        "terminal_value_status": "ready",
        "terminal_value_issued_at": now.isoformat(),
        "terminal_value_current_soc": 60,
        "terminal_value_battery_capacity_kwh": 12.8,
        "terminal_value_minimum_soc": 10,
        "terminal_value_maximum_soc": 95,
        "terminal_value_current_marginal_ct_kwh": 30,
        "throughput_cost_ct_kwh": 1,
        "battery_price_eur": 5000,
        "degradation_percent": 20,
        "cycles": 5000,
        "usable_capacity_kwh": 10,
        "charge_efficiency": 0.9,
        "discharge_efficiency": 0.9,
        "margin_ct": 2,
    }


def active_hold_evaluation(price=10):
    from custom_components.opti_akku.engine import Evaluation

    return Evaluation(
        {
            "sensor.opti_soc": 60,
            "sensor.opti_house_consumption_w": 800,
            "sensor.opti_battery_capacity_kwh": 12.8,
            "sensor.opti_battery_power_w": 0,
            "sensor.opti_battery_temp": 22,
            "sensor.opti_charge_power_w": 2000,
            "sensor.opti_price_current_ct_kwh": price,
            "input_number.minsoc": 10,
            "input_number.maxsoc": 95,
        },
        {},
        "Akku nur Entladen",
        "Peak-Leiter L2",
        {},
        decision_id="peak_l2",
    )


async def test_active_hold_never_inherits_force_charge_or_discharge_minima(
    coordinator, hass
):
    hass.config_entries.async_update_entry(
        coordinator.entry,
        data={**coordinator.entry.data, "backend": "sma_modbus"},
    )
    hass.config_entries.async_update_entry(
        coordinator.entry,
        options={
            **coordinator.entry.options,
            "arbitrage_estimate": active_hold_options(),
            "demand_forecast": {"enabled": True, "sources": {}},
        },
    )
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.settings["input_number.akkusteuerung_min_ladestaerke"] = 500
    coordinator.settings["input_number.akkusteuerung_min_entladestaerke"] = 500
    coordinator.write_enabled = True
    coordinator.async_set_updated_data(
        {
            "arbitrage_estimate": active_hold_report(dt_util.utcnow()),
            "engine_requested_mode": "Akku nur Entladen",
        }
    )
    with patch.object(
        coordinator.engine, "evaluate", return_value=active_hold_evaluation()
    ):
        data = await coordinator._async_update_data()

    assert data["mode"] == "Akku nur Laden"
    assert data["arbitrage_estimate"]["hold_status"] == "holding"
    params = coordinator.device.async_apply.await_args.args[1]
    assert params["min_charge_w"] == 0
    assert params.get(PV_SURPLUS_ONLY) == 1  # #283: no Huawei grid charge
    assert params["min_discharge_w"] == 0


async def test_safety_pause_reports_priority_over_active_hold(coordinator, hass):
    hass.config_entries.async_update_entry(
        coordinator.entry,
        options={
            **coordinator.entry.options,
            "arbitrage_estimate": active_hold_options(),
            "demand_forecast": {"enabled": True, "sources": {}},
        },
    )
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.write_enabled = True
    report = active_hold_report(dt_util.utcnow())
    coordinator.async_set_updated_data(
        {"arbitrage_estimate": report}
    )
    evaluation = active_hold_evaluation()
    evaluation.states["sensor.opti_battery_temp"] = 60

    with patch.object(coordinator.engine, "evaluate", return_value=evaluation):
        data = await coordinator._async_update_data()

    assert data["decision_id"] == "arbitrage_hold"
    assert data["mode"] == "Akku Pause"
    assert data["arbitrage_estimate"]["hold_status"] == "higher_priority"
    assert data["arbitrage_estimate"]["hold_would_control_battery"] is True
    assert data["arbitrage_estimate"]["hold_controls_battery"] is False
    assert data["arbitrage_estimate"]["controls_battery"] is False
    coordinator.device.async_apply.assert_awaited_once()
    assert coordinator.device.async_apply.await_args.args[0] == "Akku Pause"

    coordinator.async_set_updated_data(
        {
            **data,
            "arbitrage_estimate": {
                **report,
                "hold_status": data["arbitrage_estimate"]["hold_status"],
            },
        }
    )
    coordinator.device.async_apply.reset_mock()
    with patch.object(
        coordinator.engine,
        "evaluate",
        return_value=active_hold_evaluation(price=29),
    ):
        resumed = await coordinator._async_update_data()

    assert resumed["mode"] == "Akku nur Entladen"
    assert resumed["arbitrage_estimate"]["hold_status"] == "release"
    assert resumed["arbitrage_estimate"]["hold_would_control_battery"] is False
    coordinator.device.async_apply.assert_awaited_once()
    assert coordinator.device.async_apply.await_args.args[0] == "Akku nur Entladen"


async def test_active_hold_at_max_soc_pauses_and_releases_to_engine_mode(coordinator, hass):
    hass.config_entries.async_update_entry(
        coordinator.entry,
        options={
            **coordinator.entry.options,
            "arbitrage_estimate": active_hold_options(),
            "demand_forecast": {"enabled": True, "sources": {}},
        },
    )
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.write_enabled = True
    coordinator.async_set_updated_data(
        {"arbitrage_estimate": {**active_hold_report(dt_util.utcnow()), "terminal_value_current_soc": 95}}
    )
    full = active_hold_evaluation()
    full.states["sensor.opti_soc"] = 95
    with patch.object(coordinator.engine, "evaluate", return_value=full):
        data = await coordinator._async_update_data()
    assert (data["mode"], data["decision_id"]) == ("Akku Pause", "arbitrage_hold")
    assert data["arbitrage_estimate"]["hold_status"] == "holding"
    assert coordinator.device.async_apply.await_args.args[0] == "Akku Pause"

    # The engine continues from its own L2 mode, not from the hold's pause.
    coordinator.async_set_updated_data(data)
    with patch.object(coordinator.engine, "evaluate",
                      return_value=active_hold_evaluation(price=40)) as evaluate:
        await coordinator._async_update_data()
    assert evaluate.call_args.args[0]["input_select.akkusteuerung_modus"] == "Akku nur Entladen"


async def test_active_hold_failure_retains_engine_decision(coordinator, hass):
    hass.config_entries.async_update_entry(
        coordinator.entry,
        options={
            **coordinator.entry.options,
            "arbitrage_estimate": active_hold_options(),
            "demand_forecast": {"enabled": True, "sources": {}},
        },
    )
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    with (
        patch.object(
            coordinator.engine, "evaluate", return_value=active_hold_evaluation()
        ),
        patch(
            "custom_components.opti_akku.coordinator.apply_discharge_hold",
            side_effect=RuntimeError("synthetic"),
        ),
    ):
        data = await coordinator._async_update_data()

    assert data["mode"] == "Akku nur Entladen"
    assert data["arbitrage_estimate"]["hold_status"] == "error"


@pytest.mark.parametrize(
    ("previous_decision", "previous_mode", "hold_status", "expected_previous_mode"),
    [
        ("arbitrage_hold", "Akku nur Laden", "holding", "Akku nur Entladen"),
        # At Max SoC the hold itself pauses.
        ("arbitrage_hold", "Akku Pause", "holding", "Akku nur Entladen"),
        # A safety pause in the same cycle stays visible.
        ("arbitrage_hold", "Akku Pause", "higher_priority", "Akku Pause"),
        ("ev_prepare", "Akku nur Laden", "higher_priority", "Akku nur Laden"),
    ],
)
async def test_only_active_hold_hides_policy_mode_from_engine_feedback(
    coordinator, previous_decision, previous_mode, hold_status, expected_previous_mode
):
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.async_set_updated_data(
        {
            "mode": previous_mode,
            "decision_id": previous_decision,
            "engine_base_mode": "Akku nur Entladen",
            "engine_requested_mode": previous_mode,
            "arbitrage_estimate": {"hold_status": hold_status},
        }
    )
    with patch.object(
        coordinator.engine,
        "evaluate",
        return_value=active_hold_evaluation(price=40),
    ) as evaluate:
        await coordinator._async_update_data()

    assert (
        evaluate.call_args.args[0]["input_select.akkusteuerung_modus"]
        == expected_previous_mode
    )


async def test_active_hold_is_blocked_for_huawei_backend(coordinator, hass):
    hass.config_entries.async_update_entry(
        coordinator.entry,
        data={**coordinator.entry.data, "backend": "huawei_solar"},
    )
    hass.config_entries.async_update_entry(
        coordinator.entry,
        options={
            **coordinator.entry.options,
            "arbitrage_estimate": active_hold_options(),
            "demand_forecast": {"enabled": True, "sources": {}},
        },
    )
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.async_set_updated_data(
        {
            "arbitrage_estimate": active_hold_report(dt_util.utcnow()),
            "mode": "Akku nur Entladen",
            "decision_id": "peak_l2",
        }
    )
    with (
        patch.object(
            coordinator.engine,
            "evaluate",
            return_value=active_hold_evaluation(),
        ),
        patch(
            "custom_components.opti_akku.coordinator.apply_discharge_hold"
        ) as apply_hold,
        patch.object(
            coordinator,
            "_safe_mode",
            side_effect=lambda requested, _states, _attributes: (requested, None),
        ),
    ):
        data = await coordinator._async_update_data()

    apply_hold.assert_not_called()
    assert data["mode"] == "Akku nur Entladen"
    assert data["arbitrage_estimate"]["hold_status"] == "backend_not_supported"
    assert data["arbitrage_estimate"]["hold_controls_battery"] is False
    assert data["arbitrage_estimate"]["controls_battery"] is False


async def test_ev_preparation_reports_priority_over_active_hold(coordinator, hass):
    hass.config_entries.async_update_entry(
        coordinator.entry,
        options={
            **coordinator.entry.options,
            "arbitrage_estimate": active_hold_options(),
            "demand_forecast": {"enabled": True, "sources": {}},
            "ev_preparation": {
                "enabled": True,
                "vehicle_soc": "sensor.car",
                "charging": "binary_sensor.car_charging",
            },
        },
    )
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.async_set_updated_data(
        {"arbitrage_estimate": active_hold_report(dt_util.utcnow())}
    )
    hass.states.async_set("sensor.car", "20", {"unit_of_measurement": "%"})
    hass.states.async_set("binary_sensor.car_charging", "off")
    with (
        patch.object(
            coordinator.engine,
            "evaluate",
            return_value=active_hold_evaluation(),
        ),
        patch.object(
            coordinator._ev_preparation,
            "update",
            return_value={
                "status": "ready",
                "ready": True,
                "target_soc": 80,
                "surplus_before_battery_w": 700,
            },
        ),
    ):
        data = await coordinator._async_update_data()

    assert data["decision_id"] == "ev_preparation"
    assert data["engine_requested_mode"] == "Akku nur Laden"
    assert data["engine_base_mode"] == "Akku nur Entladen"
    assert data["arbitrage_estimate"]["hold_status"] == "higher_priority"
    assert data["arbitrage_estimate"]["hold_controls_battery"] is False


async def test_active_hold_write_guard_detects_entity_price_change(
    coordinator, hass
):
    hass.states.async_set(
        "sensor.hold_price", "0.10", {"unit_of_measurement": "EUR/kWh"}
    )
    hass.config_entries.async_update_entry(
        coordinator.entry,
        options={
            **coordinator.entry.options,
            "price_unit": "EUR/kWh",
            "sources": {"price_current": "sensor.hold_price"},
            "arbitrage_estimate": active_hold_options(),
            "demand_forecast": {"enabled": True, "sources": {}},
        },
    )
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.write_enabled = True
    coordinator.async_set_updated_data(
        {
            "arbitrage_estimate": active_hold_report(dt_util.utcnow()),
            "engine_requested_mode": "Akku nur Entladen",
        }
    )
    checked = []

    async def apply(_mode, _params, current):
        checked.append(current())
        hass.states.async_set(
            "sensor.hold_price", "0.40", {"unit_of_measurement": "EUR/kWh"}
        )
        checked.append(current())

    coordinator.device.async_apply.side_effect = apply
    with patch.object(
        coordinator.engine, "evaluate", return_value=active_hold_evaluation()
    ):
        await coordinator._async_update_data()

    assert checked == [True, False]


async def test_active_hold_write_guard_also_invalidates_released_discharge(
    coordinator, hass
):
    hass.states.async_set(
        "sensor.hold_price", "0.40", {"unit_of_measurement": "EUR/kWh"}
    )
    hass.config_entries.async_update_entry(
        coordinator.entry,
        options={
            **coordinator.entry.options,
            "price_unit": "EUR/kWh",
            "sources": {"price_current": "sensor.hold_price"},
            "arbitrage_estimate": active_hold_options(),
            "demand_forecast": {"enabled": True, "sources": {}},
        },
    )
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.write_enabled = True
    coordinator.async_set_updated_data(
        {
            "arbitrage_estimate": active_hold_report(dt_util.utcnow()),
            "engine_requested_mode": "Akku nur Entladen",
        }
    )
    checked = []

    async def apply(_mode, _params, current):
        checked.append(current())
        hass.states.async_set(
            "sensor.hold_price", "0.10", {"unit_of_measurement": "EUR/kWh"}
        )
        checked.append(current())

    coordinator.device.async_apply.side_effect = apply
    with patch.object(
        coordinator.engine,
        "evaluate",
        return_value=active_hold_evaluation(price=40),
    ):
        data = await coordinator._async_update_data()

    assert data["mode"] == "Akku nur Entladen"
    assert data["arbitrage_estimate"]["hold_status"] == "release"
    assert checked == [True, False]


async def test_backward_clock_keeps_coordinator_safety_evaluation(coordinator, hass):
    hass.config_entries.async_update_entry(coordinator.entry, options={**coordinator.entry.options,
        "plant_mode": "balance", "plant_meter_confirmed": True, "forecast_min_load_w": 0})
    coordinator.write_enabled = True
    coordinator.device.async_read.return_value["sensor.opti_grid_export_w"] = 0
    await coordinator._async_update_data()
    coordinator.device.async_apply.reset_mock()
    # A Pause signature ignores charge power (no register effect), so force a
    # new command to prove the backward clock still reaches the write path.
    coordinator._last_signature = None
    coordinator.device.async_read.return_value["sensor.opti_soc"] = 1
    with patch("custom_components.opti_akku.coordinator.dt_util.utcnow", return_value=dt_util.utcnow() - timedelta(minutes=2)):
        data = await coordinator._async_update_data()
    assert data["mode"] == "Akku Pause"
    assert data["load_profile"]["warming_up"] is True
    assert data["load_profile"]["coverage_seconds"] == 0
    coordinator.device.async_apply.assert_awaited_once()
    assert coordinator.device.async_apply.await_args.args[0] == "Akku Pause"


async def test_pending_huawei_phase_does_not_refresh_confirmation_timestamp(coordinator):
    from custom_components.opti_akku.device import PendingCommandError
    coordinator.write_enabled = True
    coordinator.device.async_apply.side_effect = PendingCommandError("pending")
    result = await coordinator._async_update_data()
    assert result["command_confirmation"] == "pending"
    assert result["command_evidence"]["status"] == "pending"
    assert coordinator._last_apply is None
    assert coordinator._last_signature is None
    coordinator.device.async_apply.side_effect = None
    result = await coordinator._async_update_data()
    assert result["command_confirmation"] == "idle_or_confirmed"
    assert result["command_evidence"]["status"] == "completed"
    assert coordinator._last_apply is not None


async def test_huawei_writer_binding_changes_when_actuators_change(hass, entry):
    hass.config_entries.async_update_entry(entry, data={**entry.data, "backend": "huawei_solar", "huawei_entry_id": "provider",
                  "huawei_device_id": "inverter", "huawei_controls": {"mode": "select.old"}})
    engine = await hass.async_add_executor_job(StrategyEngine)
    old = OptiCoordinator(hass, entry, device(), engine)
    snapshot = {"write_enabled": True, "writer_binding": old._writer_binding, "strategy_enabled": True}
    hass.config_entries.async_update_entry(entry, data={**entry.data, "huawei_controls": {"mode": "select.new"}})
    new = OptiCoordinator(hass, entry, device(), engine)
    new._store.async_load = AsyncMock(return_value=snapshot)
    await new.async_restore()
    assert not new.write_enabled
    await old.async_stop()
    await new.async_stop()


async def test_offline_disable_persists_owed_huawei_pause_and_reconnect_finishes(hass, entry):
    class Phased:
        PHASED = True
        supported_modes = ("Akku Pause",)
        supports_control_release = False
    dev = Phased()
    dev.async_probe = AsyncMock(return_value={"serial_number": "123456789", "inverter_status": 235})
    dev.async_read = device().async_read
    dev.async_apply = AsyncMock()
    dev.async_shutdown_control = AsyncMock()
    engine = await hass.async_add_executor_job(StrategyEngine)
    c = OptiCoordinator(hass, entry, dev, engine)
    await c.async_restore()
    c.write_enabled = True
    c._pause_pending = True
    c._pause_binding = c._writer_binding
    c._online = False
    # Keep the disable-time refresh offline; no command is sent yet.
    dev.async_probe.side_effect = RuntimeError("offline")
    await c.async_set_write_enabled(False)
    assert c._stored_data()["pause_pending"]
    dev.async_shutdown_control.assert_not_awaited()
    dev.async_probe.side_effect = None
    await c._async_update_data()
    dev.async_shutdown_control.assert_awaited_once()
    assert not c._stored_data()["pause_pending"]
    assert not c.write_enabled
    await c.async_stop()


async def _huawei_coordinator(hass, entry):
    hass.config_entries.async_update_entry(entry, data={
        **entry.data, "backend": "huawei_solar", "shadow_mode": False})
    dev = _phased_device()
    dev.supported_modes = ("Akku Pause", "Akku schnell Entladen")
    dev.async_probe.return_value = {**dev.async_probe.return_value, "backend_health": True}
    dev.last_read_errors = {}
    dev.last_write = None
    engine = await hass.async_add_executor_job(StrategyEngine)
    c = OptiCoordinator(hass, entry, dev, engine)
    await c.async_restore()
    c.settings["input_boolean.akku_opti_automatik"] = True
    c.manual_mode = "Akku schnell Entladen"
    c.write_enabled = c._pause_pending = True
    c._pause_binding = c._writer_binding
    await c._async_update_data()
    dev.async_apply.reset_mock()
    return c, dev


async def test_huawei_missing_measurement_still_writes_the_safety_pause(hass, entry):
    """One missing required value makes decisions unsafe, but the actuators still work."""
    c, dev = await _huawei_coordinator(hass, entry)
    try:
        dev.last_read_errors = {"grid_power_w": "missing_or_stale"}
        data = await c._async_update_data()
        assert data["online"] is False and data["mode"] == "Akku Pause"
        dev.async_apply.assert_awaited_once()
        assert dev.async_apply.await_args.args[0] == "Akku Pause"
        assert data["command_result_this_update"] == "confirmed"
        assert data["command_evidence"]["status"] == "completed"
        # Confirmed: not repeated every cycle.
        await c._async_update_data()
        dev.async_apply.assert_awaited_once()
        # Only the pause passes; without a validated backend nothing is sent.
        assert not c._write_ready({"write_ready": False}, "Akku schnell Entladen")
        c._last_signature = c._last_apply = None
        dev.async_probe.return_value = {**dev.async_probe.return_value, "backend_health": False}
        await c._async_update_data()
        dev.async_apply.assert_awaited_once()
    finally:
        await c.async_stop()


async def test_huawei_missing_measurement_still_allows_the_failsafe_pause(hass, entry):
    c, dev = await _huawei_coordinator(hass, entry)
    try:
        dev.last_read_errors = {"soc": "missing_or_stale"}
        await c._async_update_data()
        connection = {"write_ready": False}
        assert not c._online and c._failsafe_pause_possible(connection)
        c._huawei_healthy = False
        assert not c._failsafe_pause_possible(connection)
    finally:
        await c.async_stop()


async def test_huawei_missing_measurement_still_pauses_on_write_disable(hass, entry):
    c, dev = await _huawei_coordinator(hass, entry)
    try:
        dev.last_read_errors = {"soc": "missing_or_stale"}
        await c._async_update_data()
        await c.async_set_write_enabled(False)
        dev.async_shutdown_control.assert_awaited_once()
        assert not c._pause_pending
    finally:
        await c.async_stop()


async def test_huawei_missing_measurement_still_finishes_an_owed_pause(hass, entry):
    c, dev = await _huawei_coordinator(hass, entry)
    try:
        dev.async_probe.side_effect = RuntimeError("offline")
        await c._async_update_data()
        await c.async_set_write_enabled(False)
        dev.async_shutdown_control.assert_not_awaited()
        assert c._pause_pending
        dev.async_probe.side_effect = None
        dev.last_read_errors = {"soc": "missing_or_stale"}
        await c._async_update_data()
        dev.async_shutdown_control.assert_awaited_once()
        assert not c._pause_pending
    finally:
        await c.async_stop()


async def test_huawei_missing_measurement_still_pauses_on_unload(hass, entry):
    c, dev = await _huawei_coordinator(hass, entry)
    dev.last_read_errors = {"soc": "missing_or_stale"}
    await c._async_update_data()
    await c.async_stop()
    dev.async_shutdown_control.assert_awaited_once()
    assert not c.pause_unconfirmed


async def test_disabling_writes_waits_for_persisted_off_state(coordinator):
    coordinator.write_enabled = True
    coordinator._online = False
    coordinator.device.async_probe.side_effect = RuntimeError("offline")
    entered = asyncio.Event()
    release = asyncio.Event()
    saved = []

    async def save(snapshot):
        saved.append(snapshot)
        entered.set()
        await release.wait()

    coordinator._store.async_save = AsyncMock(side_effect=save)
    task = asyncio.create_task(coordinator.async_set_write_enabled(False))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert not task.done()
        assert saved[0]["write_enabled"] is False
    finally:
        release.set()
    await asyncio.wait_for(task, 5)
    assert coordinator.write_enabled is False


async def test_owed_pause_is_not_redirected_to_a_new_binding(hass, entry):
    class Phased:
        PHASED = True
        supported_modes = ("Akku Pause",)
    dev = Phased()
    dev.async_shutdown_control = AsyncMock()
    engine = await hass.async_add_executor_job(StrategyEngine)
    c = OptiCoordinator(hass, entry, dev, engine)
    c._store.async_load = AsyncMock(return_value={"pause_pending": True, "pause_binding": ["other"], "writer_binding": ["other"]})
    await c.async_restore()
    assert c._pause_pending
    assert c._stored_data()["pause_binding"] == ["other"]
    with raises_translated(HomeAssistantError, "pause_other_binding"):
        await c.async_set_write_enabled(True)
    await c._async_finish_pause()
    dev.async_shutdown_control.assert_not_awaited()
    await c.async_stop()


async def test_restored_huawei_writer_records_new_pause_before_any_command(hass, entry):
    class Phased:
        PHASED = True
        supported_modes = ("Akku Pause",)
    engine = await hass.async_add_executor_job(StrategyEngine)
    c = OptiCoordinator(hass, entry, Phased(), engine)
    c._store.async_load = AsyncMock(return_value={"write_enabled": True, "writer_binding": c._writer_binding,
                                                "pause_pending": False, "strategy_enabled": True})
    c._store.async_save = AsyncMock()
    await c.async_restore()
    assert c.write_enabled and c._pause_pending
    saved = c._store.async_save.call_args.args[0]
    assert saved["pause_pending"] is True and saved["pause_binding"] == c._writer_binding
    c.write_enabled = False
    await c.async_stop()


async def test_shadow_restore_preserves_debt_without_hardware_calls(hass, entry):
    class Phased:
        PHASED = True
        supported_modes = ()
    hass.config_entries.async_update_entry(entry, data={**entry.data, "shadow_mode": True})
    engine = await hass.async_add_executor_job(StrategyEngine)
    c = OptiCoordinator(hass, entry, Phased(), engine)
    c._store.async_load = AsyncMock(return_value={"pause_pending": True, "pause_binding": ["old"]})
    await c.async_restore()
    assert not c.write_enabled
    assert c._stored_data()["pause_pending"] is True
    assert c._stored_data()["pause_binding"] == ["old"]
    await c.async_stop()


async def test_operating_report_failure_is_isolated_from_control(coordinator):
    coordinator.write_enabled = True
    with patch.object(coordinator._operating_report, 'observe', side_effect=ValueError('broken report')):
        data = await coordinator._async_update_data()
    coordinator.device.async_apply.assert_awaited_once()
    assert data['operating_report']['status'] == 'error'
    assert data['command_result_this_update'] == 'confirmed'
    assert data['command_evidence']['physical_effect'] == 'not_verified'


async def test_shadow_profile_comparison_isolated_across_ready_error_and_disabled(coordinator):
    coordinator.shadow_mode = True
    coordinator.hass.config_entries.async_update_entry(
        coordinator.entry,
        options={
            **coordinator.entry.options,
            "demand_forecast": {"enabled": True, "use_for_peak_reserve": True},
        },
    )
    coordinator.settings["input_number.opti_peak_verbrauch_kw"] = 0.8
    demand_report = {
        "status": "ready", "observation_only": True, "context": "summer",
        "recent_coverage_seconds": 1800,
    }
    outcomes = [
        {"status": "ready", "observation_only": True, "blocks": {}},
        ValueError("comparison failed"),
        {"status": "disabled", "observation_only": True, "blocks": {}},
    ]
    active = []
    snapshots = []
    fixed_now = dt_util.utcnow()
    timezone = dt_util.DEFAULT_TIME_ZONE
    coordinator._demand_forecast.fingerprint = json.dumps(
        [coordinator._load_source_fingerprint, {}, str(timezone)], sort_keys=True
    )
    local = fixed_now.astimezone(timezone)
    for days in range(1, 22):
        day = (local - timedelta(days=days)).date()
        for hour in range(24):
            coordinator._demand_forecast.cells[
                f"{day.isoformat()}|{hour}|unknown"
            ] = [800 * 3600, 0, 0, 3600]
    coordinator._engine_snapshot = {
        **coordinator._engine_snapshot,
        "attributes": {"sensor.opti_target_soc": {"level": 2}},
    }
    comparison_builder = Mock(side_effect=outcomes)
    with (
        patch.object(coordinator._demand_forecast, "update", return_value=demand_report),
        patch("custom_components.opti_akku.coordinator.build_strategy_comparison",
              comparison_builder),
        patch("custom_components.opti_akku.coordinator.dt_util.utcnow", return_value=fixed_now),
    ):
        for expected in ("ready", "error", "disabled"):
            data = await coordinator._async_update_data()
            assert data["demand_forecast"]["status"] == "ready"
            comparison = data["demand_forecast"]["strategy_comparison"]
            assert comparison == {"status": expected, "observation_only": True, **(
                {"blocks": {}} if expected != "error" else {})}
            active.append({
                key: deepcopy(data[key])
                for key in ("states", "attributes", "mode", "reason", "source_errors")
            })
            snapshots.append(deepcopy(coordinator._engine_snapshot))
    assert comparison_builder.call_args_list[0].args[-1] == 2
    assert active[0] == active[1] == active[2]
    assert active[0]["states"]["sensor.opti_peak_load_profile"] == "profile"
    assert snapshots[0] == snapshots[1] == snapshots[2]
    coordinator.device.async_apply.assert_not_awaited()


async def test_active_profile_comparison_requires_enabled_demand(coordinator):
    with patch(
        "custom_components.opti_akku.coordinator.build_strategy_comparison"
    ) as comparison_builder:
        data = await coordinator._async_update_data()

    comparison_builder.assert_not_called()
    assert "strategy_comparison" not in data["demand_forecast"]

    coordinator.hass.config_entries.async_update_entry(
        coordinator.entry,
        options={
            **coordinator.entry.options,
            "demand_forecast": {"enabled": True},
        },
    )
    comparison_builder.reset_mock()
    comparison_builder.return_value = {
        "status": "ready",
        "observation_only": True,
        "blocks": {},
    }
    with patch(
        "custom_components.opti_akku.coordinator.build_strategy_comparison",
        comparison_builder,
    ):
        data = await coordinator._async_update_data()

    comparison_builder.assert_called_once()
    assert data["demand_forecast"]["strategy_comparison"] == {
        "status": "ready",
        "observation_only": True,
        "blocks": {},
    }
    assert data["states"]["sensor.opti_forecast_remaining_load_profile_kwh"] == "unavailable"
    assert data["attributes"]["sensor.opti_forecast_remaining_load_profile_kwh"] == {
        "status": "disabled",
        "reason": "active_profile_disabled",
    }


@pytest.mark.parametrize(
    ("profile", "expected_state"),
    [
        (
            {
                "status": "ready",
                "reason": "complete_online_profile",
                "profile_energy_kwh": 3.25,
                "window_hours": 5,
            },
            3.25,
        ),
        (
            {
                "status": "learning",
                "reason": "recent_profile_warming_up",
                "profile_energy_kwh": 3.25,
            },
            "unavailable",
        ),
    ],
)
async def test_only_ready_remaining_day_profile_reaches_engine(
    coordinator, profile, expected_state
):
    coordinator.hass.config_entries.async_update_entry(
        coordinator.entry,
        options={
            **coordinator.entry.options,
            "demand_forecast": {"enabled": True, "use_for_peak_reserve": True},
        },
    )
    demand_report = {
        "status": "ready",
        "observation_only": True,
        "context": "unknown",
        "recent_coverage_seconds": 1800,
    }
    original = coordinator.engine.evaluate
    evaluated_states = []

    def capture(states, attributes, now):
        evaluated_states.append((deepcopy(states), deepcopy(attributes)))
        return original(states, attributes, now)

    with (
        patch.object(coordinator._demand_forecast, "update", return_value=demand_report),
        patch(
            "custom_components.opti_akku.coordinator.remaining_day_profile",
            return_value=(profile, None),
        ),
        patch.object(coordinator.engine, "evaluate", side_effect=capture),
    ):
        result = await coordinator._async_update_data()

    assert evaluated_states[0][0]["sensor.opti_forecast_remaining_load_profile_kwh"] == expected_state
    assert evaluated_states[0][1]["sensor.opti_forecast_remaining_load_profile_kwh"] == profile
    assert result["states"]["sensor.opti_forecast_remaining_load_profile_kwh"] == str(expected_state)


async def test_active_profile_failure_falls_back_without_blocking_write(coordinator):
    coordinator.hass.config_entries.async_update_entry(
        coordinator.entry,
        options={
            **coordinator.entry.options,
            "demand_forecast": {"enabled": True, "use_for_peak_reserve": True},
        },
    )
    coordinator.write_enabled = True
    with patch(
        "custom_components.opti_akku.coordinator.remaining_day_profile",
        side_effect=ValueError("broken profile"),
    ):
        result = await coordinator._async_update_data()
    assert result["states"]["sensor.opti_forecast_remaining_load_profile_kwh"] == "unavailable"
    assert result["attributes"]["sensor.opti_forecast_remaining_load_profile_kwh"] == {
        "status": "error",
        "reason": "profile_error",
    }
    coordinator.device.async_apply.assert_awaited_once()


async def test_malformed_demand_sources_fail_back_without_blocking_update(coordinator):
    coordinator.hass.config_entries.async_update_entry(
        coordinator.entry,
        options={
            **coordinator.entry.options,
            "demand_forecast": {
                "enabled": True,
                "use_for_peak_reserve": True,
                "sources": ["invalid"],
            },
        },
    )

    result = await coordinator._async_update_data()

    assert result["states"]["sensor.opti_forecast_remaining_load_profile_kwh"] == "unavailable"
    assert result["demand_forecast"]["status"] == "error"


@pytest.mark.parametrize("shadow_mode", [False, True])
async def test_real_profile_comparison_stays_passive_across_two_updates(
    coordinator, shadow_mode
):
    coordinator.shadow_mode = shadow_mode
    coordinator.write_enabled = not shadow_mode
    coordinator.hass.config_entries.async_update_entry(
        coordinator.entry,
        options={
            **coordinator.entry.options,
            "demand_forecast": {"enabled": True, "use_for_peak_reserve": True},
        },
    )
    fixed_now = datetime(2026, 9, 16, 10, tzinfo=UTC)
    timezone = dt_util.DEFAULT_TIME_ZONE
    local = fixed_now.astimezone(timezone)
    coordinator._demand_forecast.fingerprint = json.dumps(
        [coordinator._load_source_fingerprint, {}, str(timezone)], sort_keys=True
    )
    for days in range(1, 22):
        day = (local - timedelta(days=days)).date()
        for hour in range(24):
            coordinator._demand_forecast.cells[
                f"{day.isoformat()}|{hour}|unknown"
            ] = [800 * 3600, 0, 0, 3600]
    coordinator._demand_forecast.previous = (
        fixed_now - timedelta(seconds=30), 800.0, 0.0, 0.0, "unknown"
    )
    coordinator._demand_forecast.recent.observe(
        800, fixed_now - timedelta(seconds=30), coordinator._load_source_fingerprint
    )
    demand_report = {
        "status": "ready", "observation_only": True, "context": "unknown",
        "recent_coverage_seconds": 1800, "extra_base_load_w": 0,
        "temperature_context": {}, "dhw_extra_kwh": 0,
        "heating_active": False, "dhw_active": False,
    }
    model_snapshot = deepcopy(coordinator._demand_forecast.snapshot())
    previous = deepcopy(coordinator._demand_forecast.previous)
    recent = deepcopy(coordinator._demand_forecast.recent)
    active = []
    engine_snapshots = []
    with (
        patch.object(coordinator._demand_forecast, "update", return_value=demand_report),
        patch("custom_components.opti_akku.coordinator.dt_util.utcnow", return_value=fixed_now),
    ):
        for _ in range(2):
            data = await coordinator._async_update_data()
            assert data["demand_forecast"]["strategy_comparison"]["observation_only"] is True
            active.append({
                key: deepcopy(data[key])
                for key in ("states", "attributes", "mode", "reason", "source_errors")
            })
            engine_snapshots.append(deepcopy(coordinator._engine_snapshot))

    assert active[0] == active[1]
    assert active[0]["states"]["sensor.opti_peak_load_profile"] == "profile"
    assert engine_snapshots[0] == engine_snapshots[1]
    assert coordinator._demand_forecast.snapshot() == model_snapshot
    assert coordinator._demand_forecast.previous == previous
    assert coordinator._demand_forecast.recent._fingerprint == recent._fingerprint
    assert coordinator._demand_forecast.recent._samples == recent._samples
    if shadow_mode:
        coordinator.device.async_apply.assert_not_awaited()
    else:
        coordinator.device.async_apply.assert_awaited()


async def test_active_profile_comparison_failure_isolated_from_write(coordinator):
    coordinator.hass.config_entries.async_update_entry(
        coordinator.entry,
        options={
            **coordinator.entry.options,
            "demand_forecast": {"enabled": True},
        },
    )
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.manual_mode = "Akku schnell Entladen"
    coordinator.write_enabled = True

    with patch(
        "custom_components.opti_akku.coordinator.build_strategy_comparison",
        side_effect=ValueError("comparison failed"),
    ):
        result = await coordinator._async_update_data()

    assert result["mode"] == "Akku schnell Entladen"
    assert result["write_enabled"] is True
    assert result["demand_forecast"]["strategy_comparison"] == {
        "status": "error",
        "observation_only": True,
    }
    assert coordinator.device.async_apply.await_args.args[0] == "Akku schnell Entladen"


@pytest.mark.parametrize(
    ("error", "expected"),
    [(RuntimeError("refused"), "failed"), (None, "superseded")],
)
async def test_new_failure_or_supersession_invalidates_current_command_evidence(
    coordinator, error, expected
):
    from custom_components.opti_akku.device import StaleCommandError

    coordinator.write_enabled = True
    first = await coordinator._async_update_data()
    assert first["command_evidence"]["status"] == "completed"
    coordinator._last_apply = None
    coordinator.device.async_apply.side_effect = error or StaleCommandError("changed")
    result = await coordinator._async_update_data()
    assert result["command_evidence"]["status"] == expected
    assert result["command_evidence"]["setpoint_readback"] == "not_assessed"
    assert result["command_evidence"]["physical_effect"] == "not_verified"


async def test_report_exposes_failed_attempt_and_observation(coordinator):
    data = await coordinator._async_update_data()
    assert data['operating_report']['last_control']['command_result_this_update'] == 'not_attempted'
    coordinator.write_enabled = True
    coordinator.device.async_apply.side_effect = RuntimeError('device refused')
    data = await coordinator._async_update_data()
    assert data['operating_report']['write_failures'] == 1
    assert data['command_result_this_update'] == 'failed'
    assert coordinator._stored_data()['operating_report']['write_failures'] == 1


async def test_report_sensors_expose_attributes_without_dict_count(coordinator, entry):
    from custom_components.opti_akku.sensor import OptiAkkuDiagnosticSensor
    entry.runtime_data = coordinator
    coordinator.async_set_updated_data(await coordinator._async_update_data())
    report = OptiAkkuDiagnosticSensor(entry, 'operating_report')
    plan = OptiAkkuDiagnosticSensor(entry, 'reserve_plan')
    assert report.native_value in report.options
    assert 'totals' in report.extra_state_attributes
    assert plan.native_value in plan.options
    assert 'planned_reserve_soc' in plan.extra_state_attributes
    assert plan.entity_category is None


async def test_report_restore_and_source_change_start_new_report(hass, coordinator, entry):
    await coordinator._async_update_data()
    saved = coordinator._stored_data()
    restored = OptiCoordinator(hass, entry, device(), coordinator.engine)
    try:
        with patch.object(restored._store, 'async_load', return_value=saved):
            await restored.async_restore()
        assert restored._operating_report.snapshot()['restarts'] == 1
        saved['load_source_fingerprint'] = 'different plant'
        fresh = OptiCoordinator(hass, entry, device(), coordinator.engine)
        try:
            with patch.object(fresh._store, 'async_load', return_value=saved):
                await fresh.async_restore()
            assert fresh._operating_report.snapshot()['started_at'] is None
        finally:
            await fresh.async_stop()
    finally:
        await restored.async_stop()


async def test_plan_enum_and_recorder_exclusion_in_ha(hass, coordinator, entry):
    import logging
    from homeassistant.helpers.entity_component import EntityComponent
    from custom_components.opti_akku.sensor import OptiAkkuReportSensor
    entry.runtime_data = coordinator
    coordinator.async_set_updated_data({'reserve_plan': {'status': 'no_valid_plan'}})
    entity = OptiAkkuReportSensor(entry, 'reserve_plan')
    entity.entity_id = 'sensor.test_reserve_plan'
    entity._attr_device_info = None  # Standalone test platform; no device registration.
    component = EntityComponent(logging.getLogger(__name__), 'sensor', hass)
    await component.async_add_entities([entity])
    try:
        state = hass.states.get(entity.entity_id)
        assert state.state == 'no_valid_plan'
        assert '*' in entity._state_info['unrecorded_attributes']
    finally:
        await entity.async_remove()


@pytest.mark.parametrize('confirmed', [False, True])
async def test_report_preserves_pending_phase_semantics(coordinator, confirmed):
    from custom_components.opti_akku.device import PendingCommandError
    coordinator.write_enabled = True
    pending = PendingCommandError('phase')
    pending.confirmed = confirmed
    coordinator.device.async_apply.side_effect = pending
    data = await coordinator._async_update_data()
    expected = 'safe_phase_confirmed' if confirmed else 'pending'
    assert data['operating_report']['last_control']['command_result_this_update'] == expected
    assert data['operating_report']['write_failures'] == 0


@pytest.mark.parametrize('failure', [False, True])
async def test_demand_observation_cannot_change_actuator_command(coordinator, failure):
    """New comparison, including its failure, is downstream of the same write."""
    coordinator.hass.config_entries.async_update_entry(
        coordinator.entry,
        options={
            **coordinator.entry.options,
            "demand_forecast": {"enabled": True},
        },
    )
    coordinator.settings['input_boolean.akku_opti_automatik'] = True
    coordinator.manual_mode = 'Akku schnell Entladen'
    coordinator.write_enabled = True
    baseline = await coordinator._async_update_data()
    baseline_call = coordinator.device.async_apply.await_args
    coordinator.device.async_apply.reset_mock()
    coordinator._last_apply = None
    comparison = {'status': 'ready', 'suggested_reserve_soc': 5, 'observation_only': True}
    profile_comparison = {
        'status': 'ready', 'observation_only': True, 'blocks': {}
    }
    with (
        patch.object(coordinator._demand_forecast, 'update',
                     side_effect=RuntimeError('synthetic') if failure else None,
                     return_value=comparison),
        patch('custom_components.opti_akku.coordinator.build_strategy_comparison',
              return_value=profile_comparison) as comparison_builder,
    ):
        result = await coordinator._async_update_data()
    assert result['mode'] == baseline['mode'] == 'Akku schnell Entladen'
    assert result['source_errors'] == baseline['source_errors']
    assert result['write_enabled'] is True
    assert coordinator.device.async_apply.await_args.args[:2] == baseline_call.args[:2]
    assert result['demand_forecast']['status'] == ('error' if failure else 'ready')
    assert result['demand_forecast']['strategy_comparison'] == profile_comparison
    comparison_builder.assert_called_once()


async def test_history_import_is_observer_only_and_idempotent(coordinator, hass, entry):
    from datetime import datetime, UTC

    options = {
        **entry.options,
        "demand_forecast": {"enabled": True, "history_house": "sensor.history"},
    }
    hass.config_entries.async_update_entry(entry, options=options)
    coordinator.write_enabled = True
    coordinator.data = await coordinator._async_update_data()
    before_calls = coordinator.device.async_apply.await_count
    previous = coordinator._demand_forecast.previous
    recent = coordinator._demand_forecast.recent
    accuracy = coordinator._demand_forecast.accuracy
    at = (dt_util.utcnow() - timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
    rows = {at.isoformat(): {"house_w": 500}}
    recorder = Mock()
    recorder.async_add_executor_job = AsyncMock(return_value=rows)
    with patch("homeassistant.components.recorder.get_instance", return_value=recorder):
        await coordinator.async_import_demand_history()
        await coordinator.async_import_demand_history()
    assert len(coordinator._demand_forecast.history.rows) == 1
    assert coordinator._demand_forecast.previous == previous
    assert coordinator._demand_forecast.recent is recent
    assert coordinator._demand_forecast.accuracy is accuracy
    assert coordinator.device.async_apply.await_count == before_calls
    assert coordinator.write_enabled
    assert not coordinator._history_import_running
    args = recorder.async_add_executor_job.call_args.args[0].args
    assert args[-1].astimezone(dt_util.DEFAULT_TIME_ZONE).hour == 0
    assert args[-1] <= datetime.combine(
        dt_util.now().date(), datetime.min.time(), dt_util.DEFAULT_TIME_ZONE
    ).astimezone(UTC)


async def test_history_import_passes_explicit_ev_sources_to_recorder(coordinator, hass, entry):
    hass.config_entries.async_update_entry(entry, options={
        **entry.options,
        "sources": {**entry.options.get("sources", {}), "ev1_power": "sensor.ev"},
        "demand_forecast": {
            "enabled": True, "history_house": "sensor.history", "house_includes_ev": True,
        },
    })
    at = (dt_util.utcnow() - timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
    recorder = Mock()
    recorder.async_add_executor_job = AsyncMock(return_value={at.isoformat(): {"house_w": 400}})
    with patch("homeassistant.components.recorder.get_instance", return_value=recorder):
        await coordinator.async_import_demand_history()
    sources = recorder.async_add_executor_job.call_args.args[0].args[1]
    assert sources["house"] == "sensor.history"
    assert sources["ev1"] == "sensor.ev"


async def test_history_import_save_failure_rolls_back(coordinator, hass, entry):
    hass.config_entries.async_update_entry(
        entry,
        options={
            **entry.options,
            "demand_forecast": {"enabled": True, "history_house": "sensor.history"},
        },
    )
    previous = coordinator._demand_forecast.history
    at = (dt_util.utcnow() - timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
    recorder = Mock()
    recorder.async_add_executor_job = AsyncMock(return_value={at.isoformat(): {"house_w": 500}})
    with (
        patch("homeassistant.components.recorder.get_instance", return_value=recorder),
        patch.object(coordinator._store, "async_save", side_effect=OSError),
    ):
        with pytest.raises(HomeAssistantError):
            await coordinator.async_import_demand_history()
    assert coordinator._demand_forecast.history is previous
    assert not coordinator._history_import_running


async def test_history_import_rejects_configuration_change_during_read(coordinator, hass, entry):
    hass.config_entries.async_update_entry(
        entry,
        options={
            **entry.options,
            "demand_forecast": {"enabled": True, "history_house": "sensor.history"},
        },
    )

    async def changed(_):
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, "demand_forecast": {"enabled": False}}
        )
        return {}

    recorder = Mock()
    recorder.async_add_executor_job = AsyncMock(side_effect=changed)
    with patch("homeassistant.components.recorder.get_instance", return_value=recorder):
        with pytest.raises(HomeAssistantError):
            await coordinator.async_import_demand_history()
    assert not coordinator._demand_forecast.history.rows


async def test_sma_reconnect_gate_does_not_replay_old_command(coordinator):
    coordinator.write_enabled = True
    await coordinator._async_update_data()
    coordinator.device.async_apply.reset_mock()
    coordinator.device.async_probe.side_effect = OSError("temporary")
    offline = await coordinator._async_update_data()
    assert offline["connection_status"]["status"] == "offline"
    assert offline["connection_status"]["inverter_status"] is None
    coordinator.device.async_probe.side_effect = None
    coordinator.device.async_read.return_value["sensor.opti_inverter_status"] = 16777213
    waiting = await coordinator._async_update_data()
    assert waiting["command_confirmation"] == "waiting_ready"
    assert waiting["connection_status"]["status"] == "not_ready"
    assert waiting["connection_status"]["inverter_status"] == 16777213
    coordinator.device.async_apply.assert_not_awaited()
    coordinator.device.async_read.return_value["sensor.opti_inverter_status"] = 235
    first = await coordinator._async_update_data()
    assert first["connection_status"]["status"] == "recovering"
    coordinator.device.async_apply.assert_not_awaited()
    second = await coordinator._async_update_data()
    assert second["connection_status"]["status"] == "ready"
    assert second["connection_status"]["inverter_status"] == 235
    coordinator.device.async_apply.assert_awaited_once()
    assert second["operating_report"]["write_failures"] == 0


async def test_source_observation_failure_cannot_block_control(coordinator):
    coordinator.write_enabled = True
    with patch.object(
        coordinator._source_observation, "update", side_effect=RuntimeError("synthetic")
    ):
        result = await coordinator._async_update_data()
    assert result["source_observation"]["status"] == "error"
    coordinator.device.async_apply.assert_awaited_once()


async def test_peak_profile_error_falls_back_without_blocking_control(coordinator):
    coordinator.write_enabled = True
    with patch("custom_components.opti_akku.coordinator.peak_load_profile", side_effect=ValueError("broken profile")):
        data = await coordinator._async_update_data()
    assert data["attributes"]["sensor.opti_peak_load_profile"]["status"] == "fallback"
    assert data["attributes"]["sensor.opti_peak_load_profile"]["hours"] == {}
    coordinator.device.async_apply.assert_awaited()


async def test_ev_preparation_caps_pv_charge_and_never_sets_force_minima(coordinator,hass):
    hass.config_entries.async_update_entry(coordinator.entry,options={**coordinator.entry.options,'ev_preparation':{'enabled':True,'vehicle_soc':'sensor.car','charging':'binary_sensor.car_charging'}})
    coordinator.settings['input_boolean.akku_opti_automatik']=True
    coordinator.settings['input_number.akkusteuerung_min_ladestaerke']=500
    coordinator.settings['input_number.akkusteuerung_min_entladestaerke']=500
    coordinator.write_enabled=True
    hass.states.async_set('sensor.car','20',{'unit_of_measurement':'%'})
    hass.states.async_set('binary_sensor.car_charging','off')
    from custom_components.opti_akku.engine import Evaluation
    result=Evaluation({'sensor.opti_soc':'60','sensor.opti_house_consumption_w':'800','sensor.opti_battery_capacity_kwh':'12.8','sensor.opti_battery_power_w':'0','sensor.opti_battery_temp':'22','sensor.opti_charge_power_w':'2000'}, {},'Akku nur Entladen','ueber Ziel-SoC',{}, decision_id='above_target')
    with patch.object(coordinator.engine,'evaluate',return_value=result), patch.object(coordinator._ev_preparation,'update',return_value={'status':'ready','ready':True,'target_soc':80,'surplus_before_battery_w':700}):
        data=await coordinator._async_update_data()
    assert data['mode']=='Akku nur Laden'
    params=coordinator.device.async_apply.await_args.args[1]
    assert params['charge_power_w']==700
    assert params['min_charge_w']==0
    assert params.get(PV_SURPLUS_ONLY)==1  # #283: no Huawei grid charge
    assert params['min_discharge_w']==0
    assert data['reason_details']=={'decision_id':'ev_preparation','engine_mode':'Akku nur Laden',
                                    'charge_power_limits':['Auto-Vorbereitung: nur PV-Überschuss vor dem Akku']}


async def test_ev_priority_preserves_pv_charge_power_without_grid_minimum(coordinator, hass):
    hass.config_entries.async_update_entry(
        coordinator.entry,
        options={**coordinator.entry.options, "ev_preparation": {
            "enabled": True, "vehicle_soc": "sensor.car", "charging": "binary_sensor.car_charging",
        }},
    )
    hass.states.async_set("binary_sensor.car_charging", "on")
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.settings["input_number.akkusteuerung_min_ladestaerke"] = 500
    coordinator.write_enabled = True
    result = replace(active_hold_evaluation(), mode="Akku Dynamisch", decision_id="below_target")
    with patch.object(coordinator.engine, "evaluate", return_value=result):
        data = await coordinator._async_update_data()

    assert data["decision_id"] == "ev_priority"
    mode, params, _ = coordinator.device.async_apply.await_args.args
    assert mode == "Akku nur Laden"
    assert params["min_charge_w"] == 0
    assert params.get(PV_SURPLUS_ONLY) == 1  # #283: no Huawei grid charge
    assert params["charge_power_w"] == result.states["sensor.opti_charge_power_w"] > 0


@pytest.mark.parametrize("soc,charging,expected", [(21, "off", True), (40, "off", False), (45, "off", False), ("unavailable", "off", False), (21, "on", False), (21, "unavailable", False)])
async def test_ev_write_guard_ignores_only_irrelevant_soc_changes(coordinator, hass, soc, charging, expected):
    hass.config_entries.async_update_entry(coordinator.entry, options={**coordinator.entry.options,
        "ev_preparation": {"enabled": True, "vehicle_soc": "sensor.car", "charging": "binary_sensor.car_charging"}})
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.write_enabled = True
    hass.states.async_set("sensor.car", "20", {"unit_of_measurement": "%"})
    hass.states.async_set("binary_sensor.car_charging", "off")
    checked = []

    async def apply(mode, params, current):
        checked.append(current())
        hass.states.async_set("sensor.car", str(soc), {"unit_of_measurement": "%"})
        hass.states.async_set("binary_sensor.car_charging", charging)
        checked.append(current())

    coordinator.device.async_apply.side_effect = apply
    await coordinator._async_update_data()
    coordinator.device.async_apply.side_effect = None
    assert checked == [True, expected]


async def test_observation_selector_uses_valid_translation_key_without_changing_engine_mode(coordinator, entry):
    from custom_components.opti_akku.select import OptiAkkuModeSelect

    entry.runtime_data = coordinator
    coordinator.strategy_enabled = False
    entity = OptiAkkuModeSelect(entry)
    assert entity.current_option == "observation"
    assert entity.options[0] == "observation"
    await entity.async_select_option("observation")
    assert coordinator.manual_mode is None
    assert coordinator.write_enabled is False
    assert entity.current_option == "observation"


async def test_duplicate_endpoint_is_permanent_setup_error_not_automatic_retry(hass, entry):
    from custom_components.opti_akku import async_setup_entry
    from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady

    hass.data["opti_akku_writers"] = {("127.0.0.1", 15020, 3): "existing-controller"}
    with pytest.raises(ConfigEntryError) as error:
        await async_setup_entry(hass, entry)
    assert not isinstance(error.value, ConfigEntryNotReady)
    assert hass.data["opti_akku_writers"][("127.0.0.1", 15020, 3)] == "existing-controller"


@pytest.mark.parametrize("profile", ["sma_sbs", "sma_sunny_island"])
async def test_sbs_profile_sets_up_only_as_read_only_shadow(hass, entry, profile):
    """#170, #194: a read-only profile without shadow mode is refused; with it the device never writes."""
    from custom_components.opti_akku import async_setup_entry
    from custom_components.opti_akku.sbs import SbsDevice
    from custom_components.opti_akku.sunny_island import READ_ONLY_SMA_PROFILES
    from homeassistant.exceptions import ConfigEntryError

    hass.config_entries.async_update_entry(entry, data={**entry.data, "profile": profile, "shadow_mode": False})
    with raises_translated(ConfigEntryError, "profile_read_only"):
        await async_setup_entry(hass, entry)
    assert not hass.data.get("opti_akku_writers")
    hass.config_entries.async_update_entry(entry, data={**entry.data, "shadow_mode": True})
    with patch("custom_components.opti_akku.OptiCoordinator") as coordinator_cls:
        coordinator_cls.return_value.async_restore = AsyncMock()
        coordinator_cls.return_value.async_config_entry_first_refresh = AsyncMock()
        with patch.object(hass.config_entries, "async_forward_entry_setups", AsyncMock()):
            assert await async_setup_entry(hass, entry)
    device = coordinator_cls.call_args.args[2]
    assert isinstance(device, SbsDevice)
    assert type(device) is READ_ONLY_SMA_PROFILES[profile]
    assert device.supported_modes == ()


async def test_explicit_existing_grid_charging_preference_is_preserved(hass, entry):
    from homeassistant.helpers.storage import Store

    await Store(hass, 1, f"opti_akku.{entry.entry_id}", private=True).async_save({
        "settings": {"input_boolean.opti_prognose_netzladen": True}
    })
    coordinator = OptiCoordinator(hass, entry, device(), StrategyEngine())
    await coordinator.async_restore()
    try:
        assert coordinator.settings["input_boolean.opti_prognose_netzladen"] is True
    finally:
        await coordinator.async_stop()


async def test_switch_setting_requires_a_boolean(coordinator):
    with raises_translated(HomeAssistantError, "switch_value_invalid"):
        validate_setting(
            "input_boolean.akku_opti_automatik",
            "on",
            coordinator.settings,
        )


async def test_restore_ignores_unknown_settings_and_resets_reversed_limits(coordinator):
    await coordinator._store.async_save(
        {
            "settings": {
                "input_number.unknown_future_setting": 42,
                "input_number.minsoc": 90,
                "input_number.maxsoc": 80,
            }
        }
    )

    await coordinator.async_restore()

    assert "input_number.unknown_future_setting" not in coordinator.settings
    assert coordinator.settings["input_number.minsoc"] == 10
    assert coordinator.settings["input_number.maxsoc"] == 95
    assert "minsoc" in coordinator._last_error
    assert "maxsoc" in coordinator._last_error
    assert coordinator.write_enabled is False


async def test_device_without_serial_is_never_claimed_for_writes(coordinator, hass):
    coordinator._claim_device({"model": "unknown"})

    assert coordinator._serial_owner is None
    assert "opti_akku_serial_owners" not in hass.data


async def test_existing_home_assistant_sun_state_is_used_verbatim(coordinator, hass):
    hass.states.async_set(
        "sun.sun",
        "above_horizon",
        {"next_setting": "2026-09-15T18:00:00+02:00"},
    )
    states = {}
    attributes = {}

    coordinator._add_sun(states, attributes, dt_util.utcnow())

    assert states["sun.sun"] == "above_horizon"
    assert attributes["sun.sun"] == {
        "next_setting": "2026-09-15T18:00:00+02:00"
    }


async def test_shadow_without_demand_does_not_schedule_disabled_comparison(coordinator):
    coordinator.shadow_mode = True
    with patch("custom_components.opti_akku.coordinator.build_strategy_comparison") as compare:
        result = await coordinator._async_update_data()
    compare.assert_not_called()
    assert "strategy_comparison" not in result["demand_forecast"]
    assert "shadow_summary" in result
    coordinator.device.async_apply.assert_not_awaited()


async def test_standard_comparison_start_stop_publish_without_refresh_or_device_call(coordinator):
    coordinator._online = True
    coordinator.data = {"mode": "Akku Pause"}
    coordinator.async_refresh = AsyncMock()
    coordinator._store.async_save = AsyncMock()
    coordinator._schedule_refresh = Mock()
    coordinator._async_unsub_refresh = Mock()
    coordinator.device.reset_mock()

    await coordinator.async_start_comparison()
    assert coordinator.data["shadow_status"] == "running"
    await coordinator.async_stop_comparison()
    assert coordinator.data["shadow_status"] == "stopped"

    coordinator.async_refresh.assert_not_awaited()
    coordinator._schedule_refresh.assert_not_called()
    coordinator._async_unsub_refresh.assert_not_called()
    coordinator.device.async_apply.assert_not_awaited()
    coordinator.device.async_read.assert_not_awaited()
    coordinator.device.async_probe.assert_not_awaited()


async def test_shadow_methods_keep_standard_guard(coordinator):
    coordinator._online = True
    with raises_translated(HomeAssistantError, "shadow_requires_connection"):
        await coordinator.async_start_shadow()
    with raises_translated(HomeAssistantError, "no_shadow_entry"):
        await coordinator.async_stop_shadow()


async def test_running_standard_journal_failure_does_not_interrupt_control(coordinator):
    coordinator.write_enabled = True
    coordinator._shadow_snapshot = {"status": "running", "reference_entity": ""}
    coordinator._shadow.state = dict(coordinator._shadow_snapshot)
    coordinator.data = {"mode": "Akku Pause"}
    with patch.object(coordinator._shadow, "record", side_effect=OSError("disk full")):
        result = await coordinator._async_update_data()
        await coordinator._async_journal_idle()
    coordinator.device.async_apply.assert_awaited_once()
    assert result["command_result_this_update"] == "confirmed"
    assert coordinator.data["shadow_status"] == "error"
    assert coordinator.data["shadow_summary"]["error"] == "journal_write_failed"


async def test_standard_journal_records_during_unchanged_command_cycle(coordinator):
    await coordinator._async_update_data()
    coordinator.write_enabled = True
    coordinator._owe_pause()
    coordinator.data = {"shadow_status": "idle"}
    coordinator._store.async_save = AsyncMock()
    coordinator.async_refresh = AsyncMock()
    await coordinator.async_start_comparison()
    coordinator.device.async_apply.reset_mock()

    result = await coordinator._async_update_data()
    await coordinator._async_journal_idle()

    coordinator.device.async_apply.assert_awaited_once()
    assert result["shadow_status"] == "running"
    assert coordinator.data["shadow_status"] == "running"
    assert coordinator.data["shadow_summary"]["samples"] == 1
    assert coordinator.data["shadow_summary"]["deadline"] == coordinator._shadow_snapshot["deadline"]


async def test_standard_journal_restores_same_session_without_auto_start(coordinator, hass, entry):
    coordinator._online = True
    coordinator.data = {"shadow_status": "idle"}
    coordinator._store.async_save = AsyncMock()
    await coordinator.async_start_comparison()
    saved = coordinator._stored_data()

    restored = OptiCoordinator(
        hass, entry, device(), await hass.async_add_executor_job(StrategyEngine))
    restored._store.async_load = AsyncMock(return_value=saved)
    await restored.async_restore()

    assert restored._shadow_snapshot["status"] == "running"
    assert restored._shadow_snapshot["session_id"] == coordinator._shadow_snapshot["session_id"]
    assert restored._shadow_snapshot["deadline"] == coordinator._shadow_snapshot["deadline"]
    await restored.async_stop()


def journal_sample():
    return {
        "mode": "Akku Pause", "reason": "test", "online": True,
        "source_errors": {}, "device_errors": {}, "states": {},
        "write_enabled": False, "strategy_enabled": True, "price_status": "ready",
    }


def blocking_journal_append(recorder, row_type):
    """Real (non-Mock) append that holds its executor thread for one row type."""
    original = recorder._append
    entered = Event()
    release = Event()

    def append(row, *, exclusive=False):
        if row.get("type") == row_type:
            entered.set()
            assert release.wait(5)
        return original(row, exclusive=exclusive)

    return append, entered, release


async def journal_rows(hass, coordinator, session_id):
    path = coordinator._shadow.directory / f"{session_id}.jsonl"
    text = await hass.async_add_executor_job(path.read_text)
    return [json.loads(line) for line in text.splitlines()]


async def start_standard_journal(coordinator):
    coordinator._online = True
    coordinator.data = {"shadow_status": "idle"}
    coordinator._store.async_save = AsyncMock()
    await coordinator.async_start_comparison()
    return coordinator._shadow_snapshot["session_id"]


async def test_journal_stop_and_restart_wait_for_inflight_sample(coordinator, hass):
    first_session = await start_standard_journal(coordinator)
    append, entered, release = blocking_journal_append(coordinator._shadow, "sample")
    try:
        with patch.object(coordinator._shadow, "_append", new=append):
            assert coordinator._schedule_journal_record(journal_sample(), dt_util.utcnow())
            assert await hass.async_add_executor_job(entered.wait, 2)
            stop = asyncio.create_task(coordinator.async_stop_comparison())
            await asyncio.sleep(0.05)
            assert not stop.done()
            release.set()
            await asyncio.wait_for(stop, 5)
    finally:
        release.set()

    await coordinator.async_start_comparison()
    assert coordinator._shadow_snapshot["session_id"] != first_session
    rows = await journal_rows(hass, coordinator, first_session)
    assert [row["type"] for row in rows] == ["start", "sample", "end"]


async def test_update_does_not_await_blocked_journal_disk(coordinator, hass):
    """HA's async_refresh serializes updates; a stuck journal thread must not stall it."""
    coordinator._identity = {"serial_number": "123456789"}
    coordinator.write_enabled = True
    coordinator._owe_pause()
    await start_standard_journal(coordinator)
    append, entered, release = blocking_journal_append(coordinator._shadow, "sample")
    try:
        with patch.object(coordinator._shadow, "_append", new=append):
            await asyncio.wait_for(coordinator.async_refresh(), 5)
            assert await hass.async_add_executor_job(entered.wait, 2)
            reads = coordinator.device.async_read.await_count
            applies = coordinator.device.async_apply.await_count
            assert applies == 1
            coordinator._last_apply = time.monotonic() - 121
            await asyncio.wait_for(coordinator.async_refresh(), 5)
            await asyncio.wait_for(coordinator.async_refresh(), 5)
            assert coordinator.device.async_read.await_count == reads + 2
            assert coordinator.device.async_apply.await_count == applies + 1
            assert coordinator.last_update_success
            # Busy writer: later samples are skipped, not queued.
            assert len(coordinator._journal_jobs) == 1
            assert coordinator.data["shadow_summary"]["samples"] == 0
            release.set()
            await asyncio.wait_for(coordinator._async_journal_idle(), 5)
    finally:
        release.set()
    assert coordinator._shadow_snapshot["samples"] == 1
    assert coordinator.data["shadow_status"] == "running"
    assert coordinator.data["shadow_summary"]["samples"] == 1


async def test_journal_samples_are_frozen_and_bounded(coordinator, hass):
    session = await start_standard_journal(coordinator)
    data = {
        **journal_sample(),
        "states": {"sensor.opti_soc": 50},
        "demand_forecast": {"status": "ready", "forecast_slots": [{"load_w": 1}]},
    }
    now = dt_util.utcnow()
    with pytest.raises(TypeError):
        coordinator._journal_sample(data)["mode"] = "changed"
    append, entered, release = blocking_journal_append(coordinator._shadow, "sample")
    try:
        with patch.object(coordinator._shadow, "_append", new=append):
            first = coordinator._schedule_journal_record(data, now)
            assert first is not None
            # Mutating the live result after hand-off cannot change the row.
            data["mode"] = "Akku nur Laden"
            data["states"]["sensor.opti_soc"] = 99
            data["source_errors"]["late"] = "invalid_value"
            data["demand_forecast"]["status"] = "error"
            assert await hass.async_add_executor_job(entered.wait, 2)
            for seconds in range(15, 90, 15):
                assert coordinator._schedule_journal_record(
                    data, now + timedelta(seconds=seconds)) is None
            assert coordinator._journal_jobs == {first}
            assert len(coordinator._journal_owners) == 1
            release.set()
            await asyncio.wait_for(coordinator._async_journal_idle(), 5)
    finally:
        release.set()
    samples = [row for row in await journal_rows(hass, coordinator, session)
               if row["type"] == "sample"]
    assert len(samples) == 1
    assert samples[0]["time"] == now.isoformat()
    assert samples[0]["mode"] == "Akku Pause"
    assert samples[0]["measurements"]["soc"] == 50
    assert samples[0]["source_errors"] == {}
    assert samples[0]["demand_forecast"] == {"status": "ready"}
    assert not coordinator._journal_jobs and not coordinator._journal_owners


async def test_bounded_journal_sample_preserves_recorded_fields(coordinator, tmp_path):
    raw = {
        **journal_sample(),
        "device_errors": {"inverter": "unavailable"},
        "command_confirmation": "idle_or_confirmed",
        "states": {f"sensor.opti_{key}": index for index, key in enumerate(
            ("soc", "battery_temp", "battery_power_w", "house_consumption_w",
             "pv_generation_w", "pv_power_w", "grid_import_w", "grid_export_w",
             "charge_power_w", "target_soc", "price_current_ct_kwh"))},
        "demand_forecast": {
            "status": "ready", "profile_ready": True, "refill_covered": False,
            "strategy_comparison": {
                "status": "ready", "reason": "test", "observation_only": True,
                "blocks": {"remaining_day": {"status": "ready", "active_score": 1,
                                             "candidate_score": 2, "score_delta": 1}},
            },
        },
    }
    now = dt_util.utcnow()
    rows = []
    for name, data in (("raw", raw), ("bounded", coordinator._journal_sample(raw))):
        recorder = ShadowRecorder(tmp_path / name)
        session = recorder.start(now, {}, "", "2026.9-beta10")
        recorder.record(now, data, {}, None, ("Akku Pause",))
        path = recorder.directory / f"{session['session_id']}.jsonl"
        rows.append(json.loads(path.read_text().splitlines()[1]))
    assert rows[0] == rows[1]


async def test_journal_deadline_saves_completion_with_real_gaps(coordinator, hass):
    session = await start_standard_journal(coordinator)
    coordinator._store.async_save.reset_mock()
    start = datetime.fromisoformat(coordinator._shadow_snapshot["started_at"])
    deadline = datetime.fromisoformat(coordinator._shadow_snapshot["deadline"])
    for at in (start, start + timedelta(minutes=1), deadline):
        assert coordinator._schedule_journal_record(journal_sample(), at) is not None
        await coordinator._async_journal_idle()

    coordinator._store.async_save.assert_awaited_once()
    saved = coordinator._store.async_save.await_args.args[0]["shadow"]
    assert saved["status"] == "completed"
    assert saved["samples"] == 2
    assert saved["gaps"] == 2
    assert saved["max_gap_seconds"] == 86340
    assert saved["deadline"] == deadline.isoformat()
    assert coordinator.data["shadow_status"] == "completed"
    rows = await journal_rows(hass, coordinator, session)
    assert [row["type"] for row in rows] == ["start", "sample", "sample", "end"]


@pytest.mark.parametrize("stopping", [False, True])
async def test_journal_job_rechecks_state_before_starting_executor(coordinator, stopping):
    await start_standard_journal(coordinator)
    await coordinator._journal_lock.acquire()
    try:
        job = coordinator._schedule_journal_record(journal_sample(), dt_util.utcnow())
        assert job is not None
        await asyncio.sleep(0)
        coordinator._stopping = stopping
        coordinator._shadow.state["status"] = "stopped"
        with patch.object(coordinator._shadow, "record") as record:
            coordinator._journal_lock.release()
            await coordinator._async_journal_idle()
            record.assert_not_called()
    finally:
        coordinator._stopping = False
        if coordinator._journal_lock.locked():
            coordinator._journal_lock.release()


async def test_cancelled_journal_callers_never_mix_session_files(coordinator, hass):
    first_session = await start_standard_journal(coordinator)
    append, entered, release = blocking_journal_append(coordinator._shadow, "sample")
    try:
        with patch.object(coordinator._shadow, "_append", new=append):
            assert coordinator._schedule_journal_record(journal_sample(), dt_util.utcnow())
            assert await hass.async_add_executor_job(entered.wait, 2)
            # HA cancels background tasks on unload/stop; the running write keeps its lock.
            owners = set(coordinator._journal_owners)
            for _ in range(2):
                for owner in owners:
                    owner.cancel()
                await asyncio.sleep(0.05)
                assert not any(owner.done() for owner in owners)
            assert coordinator._journal_lock.locked()
            stop = asyncio.create_task(coordinator.async_stop_comparison())
            await asyncio.sleep(0.05)
            assert not stop.done()
            stop.cancel()
            with pytest.raises(asyncio.CancelledError):
                await stop
            # The accepted stop still owns the next turn; a duplicate is rejected, not queued.
            with raises_translated(HomeAssistantError, "comparison_stop_busy"):
                await coordinator.async_stop_comparison()
            assert coordinator._shadow_snapshot["status"] == "running"
            release.set()
            await asyncio.wait_for(coordinator._async_journal_idle(), 5)
    finally:
        release.set()

    assert coordinator._shadow_snapshot["status"] == "stopped"
    assert coordinator.data["shadow_status"] == "stopped"
    await coordinator.async_start_comparison()
    second_session = coordinator._shadow_snapshot["session_id"]
    assert second_session != first_session
    first_rows = await journal_rows(hass, coordinator, first_session)
    assert [row["type"] for row in first_rows] == ["start", "sample", "end"]
    second_rows = await journal_rows(hass, coordinator, second_session)
    assert [row["type"] for row in second_rows] == ["start"]


async def test_cancelled_journal_start_completes_once_without_blocking_control(coordinator, hass):
    coordinator._online = True
    coordinator.data = {"shadow_status": "idle"}
    coordinator._store.async_save = AsyncMock()
    append, entered, release = blocking_journal_append(coordinator._shadow, "start")
    try:
        with patch.object(coordinator._shadow, "_append", new=append):
            start = asyncio.create_task(coordinator.async_start_comparison())
            assert await hass.async_add_executor_job(entered.wait, 2)
            start.cancel()
            with pytest.raises(asyncio.CancelledError):
                await start
            assert coordinator._journal_lock.locked()
            reads = coordinator.device.async_read.await_count
            await asyncio.wait_for(coordinator.async_refresh(), 5)
            assert coordinator.device.async_read.await_count == reads + 1
            with raises_translated(HomeAssistantError, "comparison_start_busy"):
                await coordinator.async_start_comparison()
            release.set()
            await asyncio.wait_for(coordinator._async_journal_idle(), 5)
    finally:
        release.set()
    assert coordinator._shadow_snapshot["status"] == "running"
    assert coordinator.data["shadow_status"] == "running"
    coordinator._store.async_save.assert_awaited_once()
    rows = await journal_rows(hass, coordinator, coordinator._shadow_snapshot["session_id"])
    assert [row["type"] for row in rows] == ["start"]


async def test_unload_pauses_first_and_rejects_queued_journal_requests(coordinator, hass):
    coordinator.write_enabled = True
    await coordinator._async_update_data()
    session = await start_standard_journal(coordinator)
    coordinator.device.async_apply.reset_mock()
    coordinator._store.async_save.reset_mock()
    append, entered, release = blocking_journal_append(coordinator._shadow, "sample")
    try:
        with patch.object(coordinator._shadow, "_append", new=append):
            assert coordinator._schedule_journal_record(journal_sample(), dt_util.utcnow())
            assert await hass.async_add_executor_job(entered.wait, 2)
            user_stop = asyncio.create_task(coordinator.async_stop_comparison())
            await asyncio.sleep(0)
            unload = asyncio.create_task(coordinator.async_stop())
            for _ in range(200):
                if coordinator.device.async_apply.await_count:
                    break
                await asyncio.sleep(0.01)
            # The shutdown pause does not wait for the blocked journal disk.
            coordinator.device.async_apply.assert_awaited_once()
            assert coordinator.device.async_apply.await_args.args[0] == "Akku Pause"
            assert not unload.done()
            coordinator._store.async_save.assert_not_awaited()
            release.set()
            with raises_translated(HomeAssistantError, "comparison_stop_stopping"):
                await asyncio.wait_for(user_stop, 5)
            await asyncio.wait_for(unload, 5)
    finally:
        release.set()
    coordinator._store.async_save.assert_awaited_once()
    saved = coordinator._store.async_save.await_args.args[0]
    assert saved["shadow"]["status"] == "running"
    assert saved["shadow"]["samples"] == 1
    rows = await journal_rows(hass, coordinator, session)
    assert [row["type"] for row in rows] == ["start", "sample"]
    assert coordinator._schedule_journal_record(journal_sample(), dt_util.utcnow()) is None
    with pytest.raises(HomeAssistantError):
        await coordinator._async_start_journal(refresh=False)


@pytest.mark.parametrize("stale_data", [{}, {"mode": "Akku Pause", "states": {}}])
async def test_stopping_does_not_record_stale_or_empty_data(coordinator, stale_data):
    coordinator._shadow_snapshot = {"status": "running", "session_id": "a" * 32}
    coordinator._shadow.state = dict(coordinator._shadow_snapshot)
    before = coordinator._shadow.snapshot()
    coordinator._stopping = True

    with patch.object(coordinator._shadow, "record") as record:
        assert coordinator._schedule_journal_record(stale_data, dt_util.utcnow()) is None
        await coordinator._async_journal_idle()

    record.assert_not_called()
    assert coordinator._shadow.snapshot() == before
    assert coordinator._shadow_snapshot == before


@pytest.mark.parametrize(
    ("method", "shadow", "online", "stopping", "message"),
    [
        ("async_start_shadow", False, True, False, "shadow_requires_connection"),
        ("async_start_shadow", True, False, False, "shadow_requires_connection"),
        ("async_start_shadow", True, True, True, "shadow_requires_connection"),
        ("async_start_comparison", True, True, False, "comparison_requires_standard"),
        ("async_start_comparison", False, False, False, "comparison_requires_standard"),
        ("async_start_comparison", False, True, True, "comparison_requires_standard"),
        ("async_stop_shadow", False, True, False, "no_shadow_entry"),
        ("async_stop_shadow", True, True, True, "integration_stopping"),
        ("async_stop_comparison", True, True, False, "no_standard_entry"),
        ("async_stop_comparison", False, True, True, "integration_stopping"),
    ],
)
async def test_journal_method_guards(
    coordinator, method, shadow, online, stopping, message
):
    coordinator.shadow_mode = shadow
    coordinator._online = online
    coordinator._stopping = stopping
    with raises_translated(HomeAssistantError, message):
        await getattr(coordinator, method)()



@pytest.mark.parametrize(("enabled", "running", "stopping", "key", "user_error"), [
    (False, False, False, "history_import_unavailable", True),
    (True, True, False, "history_import_running", False),
    (True, False, True, "integration_stopping", False),
])
async def test_history_import_guards_separate_user_and_runtime_errors(
    hass, entry, coordinator, enabled, running, stopping, key, user_error
):
    hass.config_entries.async_update_entry(entry, options={
        **entry.options, "demand_forecast": {"enabled": enabled}})
    coordinator._history_import_running = running
    coordinator._stopping = stopping
    with raises_translated(HomeAssistantError, key) as info:
        await coordinator.async_import_demand_history()
    assert isinstance(info.value, ServiceValidationError) is user_error

@pytest.mark.parametrize("error", [ValueError("running"), OSError("disk")])
async def test_journal_start_io_errors_are_user_visible(coordinator, error):
    coordinator._store.async_save = AsyncMock()
    with patch.object(coordinator._shadow, "start", side_effect=error):
        with raises_translated(HomeAssistantError, "comparison_start_failed"):
            await coordinator._async_start_journal(refresh=False)
    coordinator._store.async_save.assert_not_awaited()


async def test_journal_stop_io_error_is_user_visible(coordinator):
    coordinator._store.async_save = AsyncMock()
    with patch.object(coordinator._shadow, "stop", side_effect=OSError("disk")):
        with raises_translated(HomeAssistantError, "comparison_stop_failed"):
            await coordinator._async_stop_journal(refresh=False)
    coordinator._store.async_save.assert_not_awaited()


async def test_journal_status_publish_without_coordinator_data_is_noop(coordinator):
    coordinator.data = None
    coordinator.async_update_listeners = Mock()
    coordinator._publish_journal_status()
    coordinator.async_update_listeners.assert_not_called()


async def test_shadow_journal_reference_and_blocked_attempt_summary(coordinator, hass):
    coordinator.shadow_mode = True
    coordinator.device.blocked_write_attempts = "invalid"
    coordinator._shadow_snapshot = {"status": "running", "reference_entity": "sensor.mode"}
    coordinator._shadow.state = dict(coordinator._shadow_snapshot)
    coordinator.data = {"mode": "Akku Pause"}
    hass.states.async_set("sensor.mode", "Akku Pause")
    data = {"mode": "Akku Pause"}
    stopped = {"status": "stopped", "session_id": "a" * 32}
    with patch.object(coordinator._shadow, "record", return_value=stopped) as record:
        assert coordinator._schedule_journal_record(data, dt_util.utcnow()) is not None
        await coordinator._async_journal_idle()
    assert record.call_args.args[3] == "Akku Pause"
    assert coordinator.data["shadow_status"] == "stopped"
    assert coordinator.data["shadow_summary"]["blocked_write_attempts"] == 0


async def test_internal_shadow_start_stop_refresh_paths(coordinator):
    coordinator.data = {"shadow_status": "idle"}
    coordinator._store.async_save = AsyncMock()
    coordinator.async_refresh = AsyncMock()

    await coordinator._async_start_journal(refresh=True)
    await coordinator._async_stop_journal(refresh=True)

    assert coordinator.async_refresh.await_count == 2


async def test_integration_stop_waits_for_journal_before_final_save(coordinator, hass):
    await start_standard_journal(coordinator)
    coordinator._store.async_save.reset_mock()
    append, entered, release = blocking_journal_append(coordinator._shadow, "sample")
    try:
        with patch.object(coordinator._shadow, "_append", new=append):
            assert coordinator._schedule_journal_record(journal_sample(), dt_util.utcnow())
            assert await hass.async_add_executor_job(entered.wait, 2)
            stop = asyncio.create_task(coordinator.async_stop())
            await asyncio.sleep(0.05)
            coordinator._store.async_save.assert_not_awaited()
            release.set()
            await asyncio.wait_for(stop, 5)
    finally:
        release.set()

    saved = coordinator._store.async_save.await_args.args[0]
    assert saved["shadow"]["status"] == "running"
    assert saved["shadow"]["samples"] == 1
    assert saved["shadow"] == coordinator._shadow_snapshot


async def test_static_metadata_is_reused_without_mutating_previous_results(coordinator):
    with patch("custom_components.opti_akku.coordinator._build_metadata",
               side_effect=AssertionError("static metadata rebuilt during update")):
        first = await coordinator._async_update_data()
        first["metadata"]["sensor.opti_soc"]["name"] = "Modified externally"
        second = await coordinator._async_update_data()
    assert second["metadata"]["sensor.opti_soc"]["name"] == "Ladezustand"
    assert second["metadata"]["sensor.opti_battery_power_w"]["device_class"] == "power"


async def test_lost_write_permission_on_restore_is_named_and_reported(coordinator):
    """A restart must not silently leave the strategy running without control."""
    await coordinator._store.async_save({"write_enabled": True, "writer_binding": ["other", 502, 3, "x"]})
    await coordinator.async_restore()
    assert coordinator.write_enabled is False
    assert coordinator._write_restore_blocked == "writer_binding_changed"
    assert "writer_binding_changed" in coordinator._last_error
    data = await coordinator._async_update_data()
    assert data["write_restore_blocked"] == "writer_binding_changed"
    assert data["control_inactive"] is (coordinator.strategy_enabled and bool(coordinator.supported_modes))


async def test_deliberately_disabled_writes_restore_without_blocker(coordinator):
    await coordinator._store.async_save({"write_enabled": False, "writer_binding": coordinator._writer_binding})
    await coordinator.async_restore()
    assert coordinator._write_restore_blocked is None


PRECHARGE_OPTIONS = {
    "enabled": True,
    "battery_price_eur": 5000,
    "degradation_percent": 20,
    "cycles": 5000,
    "usable_capacity_kwh": 10,
    "charge_efficiency_percent": 90,
    "discharge_efficiency_percent": 90,
    "margin_ct": 2,
}


async def _precharge_report(coordinator, data, now, options):
    data["states"]["binary_sensor.opti_peak_reserve_aktiv"] = "on"
    data["states"]["sensor.opti_price_current_ct_kwh"] = "5"
    data["attributes"]["sensor.opti_peak_reserve_soc"] = {"peak_preis_avg_ct": 18.0}
    coordinator.settings["input_boolean.opti_prognose_netzladen"] = True
    coordinator._update_arbitrage_report(data, now, options, {}, None)
    return data["arbitrage_estimate"]


async def test_precharge_comparison_is_attached_and_accumulates(coordinator):
    data = await coordinator._async_update_data()
    before = (data["mode"], data["reason"], data["decision_id"])
    now = dt_util.utcnow()
    options = {"arbitrage_estimate": PRECHARGE_OPTIONS}
    data["states"]["sensor.opti_price_current_ct_kwh"] = "5"
    report = await _precharge_report(coordinator, data, now, options)
    cmp1 = report["precharge_comparison"]
    assert cmp1["status"] == "ready"
    assert cmp1["compares"] == "spread_criterion_only"
    assert cmp1["verdict"] in {"both_allow", "both_block", "fixed_only", "derived_only"}
    assert cmp1["totals"]["ready_seconds"] == 0
    report = await _precharge_report(coordinator, data, now + timedelta(seconds=30), options)
    assert report["precharge_comparison"]["totals"]["ready_seconds"] == 30
    assert (data["mode"], data["reason"], data["decision_id"]) == before
    assert report["controls_battery"] is False


async def test_precharge_comparison_absent_without_configuration(coordinator):
    data = await coordinator._async_update_data()
    assert "precharge_comparison" not in data["arbitrage_estimate"]
    now = dt_util.utcnow()
    for options in ({}, {"arbitrage_estimate": {"enabled": True}}):
        report = await _precharge_report(coordinator, data, now, options)
        assert "precharge_comparison" not in report
    assert coordinator._precharge_comparison.data["ready_seconds"] == 0
    assert coordinator._precharge_comparison.data["started_at"] is None


async def test_precharge_comparison_failure_keeps_the_hold_report(coordinator):
    data = await coordinator._async_update_data()
    now = dt_util.utcnow()
    options = {"arbitrage_estimate": PRECHARGE_OPTIONS}
    await _precharge_report(coordinator, data, now, options)
    hold = {"hold_enabled": True, "hold_status": "holding", "hold_controls_battery": False}
    with patch(
        "custom_components.opti_akku.coordinator.precharge_spread_check",
        side_effect=RuntimeError("boom"),
    ):
        coordinator._update_arbitrage_report(data, now + timedelta(seconds=30), options, hold, None)
    report = data["arbitrage_estimate"]
    assert report["status"] == "ready"
    assert report["hold_status"] == "holding"
    assert report["minimum_spread_ct_kwh"] is not None
    assert report["precharge_comparison"] == {
        "status": "error", "informational_only": True, "controls_battery": False}
    report = await _precharge_report(coordinator, data, now + timedelta(seconds=60), options)
    assert report["precharge_comparison"]["totals"]["ready_seconds"] == 0


async def test_precharge_comparison_does_not_change_control(coordinator, entry, hass):
    baseline = await coordinator._async_update_data()
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "arbitrage_estimate": PRECHARGE_OPTIONS}
    )
    with_feature = await coordinator._async_update_data()
    for key in ("mode", "reason", "decision_id", "params"):
        assert with_feature.get(key) == baseline.get(key)
    coordinator.device.async_apply.assert_not_awaited()


async def test_precharge_comparison_survives_stored_data_restore(coordinator, entry, hass):
    data = await coordinator._async_update_data()
    now = dt_util.utcnow()
    options = {"arbitrage_estimate": PRECHARGE_OPTIONS}
    await _precharge_report(coordinator, data, now, options)
    await _precharge_report(coordinator, data, now + timedelta(seconds=40), options)
    snapshot = coordinator._stored_data()
    assert snapshot["precharge_comparison"]["ready_seconds"] == 40
    restored = OptiCoordinator(
        hass, entry, device(), await hass.async_add_executor_job(StrategyEngine)
    )
    with patch.object(restored._store, "async_load", AsyncMock(return_value=snapshot)):
        await restored.async_restore()
    assert restored._precharge_comparison.data["ready_seconds"] == 40
    legacy = {k: v for k, v in snapshot.items() if k != "precharge_comparison"}
    other = OptiCoordinator(
        hass, entry, device(), await hass.async_add_executor_job(StrategyEngine)
    )
    with patch.object(other._store, "async_load", AsyncMock(return_value=legacy)):
        await other.async_restore()
    assert other._precharge_comparison.data["ready_seconds"] == 0
    await restored.async_stop()
    await other.async_stop()


async def test_clipping_forecast_is_published_as_observation(coordinator, hass, entry):
    today = dt_util.now().date()
    tz = dt_util.DEFAULT_TIME_ZONE
    start = datetime(today.year, today.month, today.day, tzinfo=tz)
    detail, cursor = [], start
    while cursor.date() == today:
        detail.append({"period_start": cursor.isoformat(), "pv_estimate": 10.0,
                       "pv_estimate10": 10.0, "pv_estimate90": 10.0})
        cursor = (cursor.astimezone(UTC) + timedelta(minutes=30)).astimezone(tz)
    hass.states.async_set("sensor.solcast_today", "40", {"detailedForecast": detail})
    hass.config_entries.async_update_entry(entry, options={
        **entry.options, "sources": {"forecast_today": "sensor.solcast_today"}})
    data = await coordinator._async_update_data()
    assert data["states"]["sensor.opti_clipping_forecast_kwh"] == "unavailable"
    assert data["attributes"]["sensor.opti_clipping_forecast_kwh"]["status"] == "not_configured"

    coordinator.settings["input_number.akkusteuerung_wr_ac_ueberschuss_grenze"] = 9500
    data = await coordinator._async_update_data()
    attrs = data["attributes"]["sensor.opti_clipping_forecast_kwh"]
    assert attrs["status"] == "ready"
    assert attrs["source"] == "sensor.solcast_today"
    assert attrs["day_p50_kwh"] == len(detail) * 0.25
    assert 0 <= float(data["states"]["sensor.opti_clipping_forecast_kwh"]) <= attrs["day_p50_kwh"]
    assert data["metadata"]["sensor.opti_clipping_forecast_kwh"]["unit_of_measurement"] == "kWh"
    coordinator.device.async_apply.assert_not_awaited()


async def test_clipping_forecast_falls_back_to_demand_solcast_source(coordinator, hass, entry):
    hass.config_entries.async_update_entry(entry, options={
        **entry.options, "demand_forecast": {"enabled": True, "sources": {"pv_today": "sensor.solcast_demand"}}})
    coordinator.settings["input_number.akkusteuerung_wr_ac_ueberschuss_grenze"] = 9500
    data = await coordinator._async_update_data()
    attrs = data["attributes"]["sensor.opti_clipping_forecast_kwh"]
    assert attrs["source"] == "sensor.solcast_demand"
    assert attrs["status"] == "no_forecast"


async def test_clipping_forecast_error_never_stops_the_update(coordinator):
    with patch("custom_components.opti_akku.coordinator.clipping_forecast",
               side_effect=RuntimeError("boom")):
        data = await coordinator._async_update_data()
    assert data["states"]["sensor.opti_clipping_forecast_kwh"] == "unavailable"
    assert data["attributes"]["sensor.opti_clipping_forecast_kwh"]["status"] == "error"
    assert data["mode"] == "Akku Pause"


async def test_clipping_forecast_skips_daily_total_without_intervals(coordinator, hass, entry):
    today = dt_util.now().date()
    noon = datetime(today.year, today.month, today.day, 12, tzinfo=dt_util.DEFAULT_TIME_ZONE)
    detail = [{"period_start": noon.isoformat(), "pv_estimate": 10.0,
               "pv_estimate10": 10.0, "pv_estimate90": 10.0}]
    hass.states.async_set("sensor.daily_total", "40", {})
    hass.states.async_set("sensor.solcast_demand", "40", {"detailedForecast": detail})
    hass.config_entries.async_update_entry(entry, options={
        **entry.options, "sources": {"forecast_today": "sensor.daily_total"},
        "demand_forecast": {"enabled": True, "sources": {"pv_today": "sensor.solcast_demand"}}})
    coordinator.settings["input_number.akkusteuerung_wr_ac_ueberschuss_grenze"] = 9500
    data = await coordinator._async_update_data()
    attrs = data["attributes"]["sensor.opti_clipping_forecast_kwh"]
    assert attrs["source"] == "sensor.solcast_demand"
    assert attrs["status"] == "ready"
    assert attrs["day_p50_kwh"] == 0.25


async def test_negative_price_hold_is_published_as_observation(coordinator):
    data = await coordinator._async_update_data()
    attrs = data["attributes"]["sensor.opti_negative_price_hold"]
    assert data["states"]["sensor.opti_negative_price_hold"] == "unavailable"
    assert attrs["status"] == "data_missing" and attrs["detail"] == "price_series"
    assert attrs["controls_battery"] is False
    assert "totals" in attrs
    assert coordinator._stored_data()["negative_price_hold"]["version"] == 1
    coordinator.device.async_apply.assert_not_awaited()


async def test_negative_price_hold_error_never_stops_the_update(coordinator):
    with patch("custom_components.opti_akku.coordinator.negative_price_hold_check",
               side_effect=RuntimeError("boom")):
        data = await coordinator._async_update_data()
    assert data["states"]["sensor.opti_negative_price_hold"] == "unavailable"
    assert data["attributes"]["sensor.opti_negative_price_hold"]["status"] == "error"
    assert data["mode"] == "Akku Pause"


async def test_negative_price_hold_falls_back_to_demand_solcast_intervals(coordinator, hass, entry):
    now = dt_util.utcnow()
    start = now.replace(minute=0, second=0, microsecond=0)
    detail = [{"period_start": (start + timedelta(minutes=30 * i)).isoformat(),
               "pv_estimate": 5.0, "pv_estimate10": 4.0, "pv_estimate90": 6.0} for i in range(4)]
    hass.states.async_set("sensor.daily_total", "40", {})
    hass.states.async_set("sensor.solcast_demand", "40", {"detailedForecast": detail})
    hass.config_entries.async_update_entry(entry, options={
        **entry.options, "sources": {"forecast_today": "sensor.daily_total"},
        "demand_forecast": {"enabled": True, "sources": {"pv_today": "sensor.solcast_demand"}}})
    captured = {}

    def fake_check(**kwargs):
        captured.update(kwargs)
        return {"status": "ready", "verdict": "no_window"}

    with patch("custom_components.opti_akku.coordinator.negative_price_hold_check", side_effect=fake_check):
        data = await coordinator._async_update_data()
    assert data["attributes"]["sensor.opti_negative_price_hold"]["source"] == "sensor.solcast_demand"
    assert [watts for _, watts in captured["pv_slots"]][-1] == 4000
    assert data["states"]["sensor.opti_negative_price_hold"] == "no_window"


async def test_pv_forecast_hours_feed_the_strategy_from_the_demand_solcast_source(coordinator, hass, entry):
    """#155: the peak precharge reads P10 half hours; a daily total has none, the demand source wins."""
    now = dt_util.utcnow()
    start = now.replace(minute=0, second=0, microsecond=0)
    detail = [{"period_start": (start + timedelta(minutes=30 * i)).isoformat(),
               "pv_estimate": 5.0, "pv_estimate10": 4.0} for i in range(4)]
    hass.states.async_set("sensor.daily_total", "40", {})
    hass.states.async_set("sensor.solcast_demand", "40", {"detailedForecast": detail})
    hass.config_entries.async_update_entry(entry, options={
        **entry.options, "sources": {"forecast_today": "sensor.daily_total"},
        "demand_forecast": {"enabled": True, "sources": {"pv_today": "sensor.solcast_demand"}}})
    seen = {}
    evaluate = coordinator.engine.evaluate

    def spy(states, attributes, at):
        seen.update(state=states.get("sensor.opti_pv_forecast_hours"),
                    attributes=attributes.get("sensor.opti_pv_forecast_hours"))
        return evaluate(states, attributes, at)

    with patch.object(coordinator.engine, "evaluate", side_effect=spy):
        await coordinator._async_update_data()
    assert seen["state"] == "ready"
    assert seen["attributes"]["source"] == "sensor.solcast_demand"
    halves = [start + timedelta(minutes=30 * i) for i in range(4)]
    assert seen["attributes"]["halfhours"] == {
        str(int(half.timestamp())): 4.0 for half in halves if half + timedelta(minutes=30) > now}


async def test_pv_forecast_hours_error_credits_no_pv(coordinator):
    with patch("custom_components.opti_akku.coordinator.pv_forecast_selection",
               side_effect=RuntimeError("boom")):
        data = await coordinator._async_update_data()
    assert data["states"]["sensor.opti_pv_forecast_hours"] == "error"
    assert data["attributes"]["sensor.opti_pv_forecast_hours"] == {"status": "error", "halfhours": {}}


async def test_peak_rank_is_published_as_observation(coordinator):
    data = await coordinator._async_update_data()
    attrs = data["attributes"]["sensor.opti_peak_rank"]
    assert data["states"]["sensor.opti_peak_rank"] == "unavailable"
    assert attrs["status"] in ("not_applicable", "data_missing")
    assert attrs["controls_battery"] is False
    assert "totals" in attrs
    assert coordinator._stored_data()["peak_rank"]["version"] == 2
    coordinator.device.async_apply.assert_not_awaited()


async def test_peak_rank_receives_decision_and_settings(coordinator):
    captured = {}

    def fake_check(**kwargs):
        captured.update(kwargs)
        return {"status": "ready", "verdict": "hold", "observation_only": True,
                "controls_battery": False}

    with patch("custom_components.opti_akku.coordinator.peak_rank_check", side_effect=fake_check):
        data = await coordinator._async_update_data()
    assert data["states"]["sensor.opti_peak_rank"] == "hold"
    assert captured["decision_id"] == data["decision_id"]
    assert captured["strategy_mode"] == data["engine_requested_mode"]
    assert captured["minsoc"] == coordinator.settings["input_number.minsoc"]
    assert captured["maxsoc"] == coordinator.settings["input_number.maxsoc"]
    assert captured["spread_ct"] == coordinator.settings["input_number.opti_netzlade_spread_ct"]
    assert captured["grid_charging"] is (
        coordinator.settings["input_boolean.opti_prognose_netzladen"] is True)


@pytest.mark.parametrize("status", ["uncertain", "incomplete"])
async def test_peak_rank_uncertain_verdict_is_visible_without_counting(coordinator, status):
    now = dt_util.utcnow()
    check = {"status": status, "verdict": "uncertain", "reason": "Testursache",
             "observation_only": True, "controls_battery": False}
    data = {"states": {"sensor.opti_soc": "60",
                       "sensor.opti_battery_capacity_kwh": "12.8",
                       "sensor.opti_battery_power_w": "-2000"},
            "attributes": {}, "decision_id": "peak_l1",
            "engine_requested_mode": "Akku Dynamisch"}

    with patch("custom_components.opti_akku.coordinator.peak_rank_check",
               return_value=dict(check)):
        coordinator._update_peak_rank(data, now)
        coordinator._update_peak_rank(data, now + timedelta(seconds=60))

    attrs = data["attributes"]["sensor.opti_peak_rank"]
    assert data["states"]["sensor.opti_peak_rank"] == "uncertain"
    assert (attrs["status"], attrs["verdict"], attrs["reason"]) == (
        status, "uncertain", "Testursache")
    assert attrs["controls_battery"] is False
    totals = attrs["totals"]
    for key in ("ready_seconds", "peak_seconds", "hold_seconds", "agree_seconds",
                "discharged_while_hold_kwh", "discharged_while_agree_kwh"):
        assert totals[key] == 0
        assert coordinator._stored_data()["peak_rank"][key] == 0


@pytest.mark.parametrize("decision_id", ["peak_l1", "peak_l2"])
@pytest.mark.parametrize("real_check", [False, True])
async def test_peak_rank_verdict_never_changes_the_command(coordinator, decision_id, real_check):
    from custom_components.opti_akku.engine import Evaluation
    from custom_components.opti_akku.peak_rank import peak_rank_check

    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.settings["input_number.minsoc"] = 5
    coordinator.write_enabled = True

    def evaluate(*args, **kwargs):
        return Evaluation(
            {**active_hold_evaluation().states, "sensor.opti_soc": 23}, {}, "Akku Dynamisch",
            "Peak-Leiter", {}, decision_id=decision_id,
        )

    def fake_check(**kwargs):
        if real_check:
            now = datetime(2026, 10, 18, 17, tzinfo=dt_util.DEFAULT_TIME_ZONE)
            today = [30.0] * 96
            today[67:76] = [44.0] * 9
            today[72] = 44.7
            today[76:] = [42.0] * 20
            tomorrow = [42.0] * 30 + [51.0] * 5 + [30.0] * 61
            tomorrow[31] = 53.0
            return peak_rank_check(**{
                **kwargs, "now": now,
                "price_series": {"today": today, "tomorrow": tomorrow},
                "horizon_end": (now + timedelta(days=1)).replace(hour=11, minute=1).isoformat(),
                "load_hours": {str(int((now + timedelta(days=1)).replace(hour=hour).timestamp())): 1600
                               for hour in (7, 8)},
                "fallback_load_kw": 0.8, "peak_reserve_active": True,
            })
        return {"status": "ready", "verdict": "hold", "rank_discharges": False,
                "observation_only": True, "controls_battery": False}

    with patch.object(coordinator.engine, "evaluate", side_effect=evaluate):
        with patch.object(coordinator, "_update_peak_rank"):
            baseline = await coordinator._async_update_data()
        coordinator.device.async_apply.assert_awaited_once()
        baseline_command = coordinator.device.async_apply.await_args.args[:2]
        assert "sensor.opti_peak_rank" not in baseline["states"]
        assert baseline["mode"] == baseline_command[0] == "Akku Dynamisch"
        assert baseline["decision_id"] == decision_id

        coordinator.device.async_apply.reset_mock()
        coordinator._last_apply = None  # Require a fresh write for the same command.
        with patch("custom_components.opti_akku.coordinator.peak_rank_check", side_effect=fake_check):
            data = await coordinator._async_update_data()

    assert data["states"]["sensor.opti_peak_rank"] == "hold"
    if real_check:
        assert data["attributes"]["sensor.opti_peak_rank"]["reason"].startswith("Halten:")
    assert data["decision_id"] == data["reason_details"]["decision_id"] == decision_id
    assert data["mode"] == baseline["mode"]
    coordinator.device.async_apply.assert_awaited_once()
    assert coordinator.device.async_apply.await_args.args[:2] == baseline_command
    assert coordinator._stored_data()["peak_rank"]["assumptions"][-1] == (
        coordinator.settings["input_number.opti_peak_verbrauch_kw"])


async def test_peak_rank_error_never_stops_the_update(coordinator):
    with patch("custom_components.opti_akku.coordinator.peak_rank_check",
               side_effect=RuntimeError("boom")):
        data = await coordinator._async_update_data()
    assert data["states"]["sensor.opti_peak_rank"] == "unavailable"
    assert data["attributes"]["sensor.opti_peak_rank"]["status"] == "error"
    assert data["mode"] == "Akku Pause"


PEAK_HOLD_CHECK = {
    "status": "ready", "verdict": "hold", "rank_discharges": False,
    "current_slot_start": "2026-10-18T15:00:00+00:00", "current_price_ct": 63.8,
    "threshold_price_ct": 72.0, "reason": "Halten: Test", "observation_only": True,
    "controls_battery": False,
}
PEAK_HOLD_REASON = "Peak-Rangfolge (halten für Slots ab 72.0 ct, jetzt 63.8 ct)"


def peak_evaluation(mode="Akku Dynamisch", decision_id="peak_l1", **states):
    from custom_components.opti_akku.engine import Evaluation

    return Evaluation(
        {**active_hold_evaluation().states, "sensor.opti_soc": 23, **states}, {}, mode,
        "Peak-Leiter", {}, decision_id=decision_id,
    )


def set_peak_rank_control(coordinator, hass, enabled=True):
    options = {key: value for key, value in coordinator.entry.options.items()
               if key != "peak_rank_control"}
    if enabled:
        options["peak_rank_control"] = {"enabled": True}
    hass.config_entries.async_update_entry(coordinator.entry, options=options)
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.settings["input_number.minsoc"] = 5
    coordinator.settings["input_number.akkusteuerung_min_ladestaerke"] = 500
    coordinator.settings["input_number.akkusteuerung_min_entladestaerke"] = 500
    coordinator.write_enabled = True


async def run_peak_cycle(coordinator, evaluation, check=PEAK_HOLD_CHECK, **check_patch):
    coordinator.device.async_apply.reset_mock()
    coordinator._last_apply = None  # Require a fresh write for every cycle.
    calls = []

    def fake_check(**kwargs):
        calls.append(kwargs)
        return dict(check)

    side_effect = check_patch.get("side_effect", fake_check)
    with (
        patch.object(coordinator.engine, "evaluate", return_value=evaluation),
        patch("custom_components.opti_akku.coordinator.peak_rank_check", side_effect=side_effect),
    ):
        data = await coordinator._async_update_data()
    return data, calls


@pytest.mark.parametrize("decision_id", ["peak_l1", "peak_l2"])
@pytest.mark.parametrize("mode,held_mode", [
    ("Akku Dynamisch", "Akku nur Laden"),
    ("Akku nur Entladen", "Akku Pause"),
])
async def test_peak_rank_control_blocks_the_l1_l2_discharge(coordinator, hass, decision_id, mode, held_mode):
    set_peak_rank_control(coordinator, hass)
    data, calls = await run_peak_cycle(coordinator, peak_evaluation(mode, decision_id))

    # One check per cycle, before the write and with the strategy decision.
    assert len(calls) == 1
    assert (calls[0]["decision_id"], calls[0]["strategy_mode"]) == (decision_id, mode)
    coordinator.device.async_apply.assert_awaited_once()
    command, params = coordinator.device.async_apply.await_args.args[:2]
    assert command == data["mode"] == held_mode
    assert params["min_charge_w"] == 0 and params["min_discharge_w"] == 0
    assert params.get(PV_SURPLUS_ONLY) == 1  # #283: no Huawei grid charge
    assert data["decision_id"] == data["reason_details"]["decision_id"] == "peak_rank_hold"
    assert data["reason"] == PEAK_HOLD_REASON
    assert data["engine_base_mode"] == mode
    assert data["engine_requested_mode"] == held_mode
    attrs = data["attributes"]["sensor.opti_peak_rank"]
    assert data["states"]["sensor.opti_peak_rank"] == "hold"
    assert (attrs["control_enabled"], attrs["control_status"], attrs["controls_battery"],
            attrs["observation_only"]) == (True, "holding", True, False)
    assert attrs["totals"]["blocked_seconds"] == 0


@pytest.mark.parametrize("check", [
    {**PEAK_HOLD_CHECK, "verdict": "discharge", "rank_discharges": True},
    {"status": "uncertain", "verdict": "uncertain"},
    {"status": "incomplete", "verdict": "uncertain"},
    {"status": "data_missing", "detail": "price_series"},
    {"status": "not_applicable", "detail": "peak_reserve_inactive"},
    {"status": "error"},
    {**PEAK_HOLD_CHECK, "status": "uncertain"},
])
async def test_peak_rank_control_keeps_the_strategy_for_other_results(coordinator, hass, check):
    set_peak_rank_control(coordinator, hass)
    data, _calls = await run_peak_cycle(coordinator, peak_evaluation(), check)
    assert coordinator.device.async_apply.await_args.args[0] == data["mode"] == "Akku Dynamisch"
    assert data["decision_id"] == "peak_l1"
    assert data["reason"] == "Peak-Leiter"
    attrs = data["attributes"]["sensor.opti_peak_rank"]
    assert attrs.get("controls_battery") is False
    assert attrs["control_status"] in ("released", "error")


async def test_peak_rank_without_option_never_blocks(coordinator, hass):
    set_peak_rank_control(coordinator, hass, enabled=False)
    data, calls = await run_peak_cycle(coordinator, peak_evaluation())
    assert len(calls) == 1
    assert coordinator.device.async_apply.await_args.args[0] == data["mode"] == "Akku Dynamisch"
    assert data["decision_id"] == "peak_l1"
    attrs = data["attributes"]["sensor.opti_peak_rank"]
    assert data["states"]["sensor.opti_peak_rank"] == "hold"
    assert attrs["observation_only"] is True and attrs["controls_battery"] is False
    assert "control_enabled" not in attrs and "control_status" not in attrs


@pytest.mark.parametrize("target", ["peak_rank_check", "apply_peak_rank_hold"])
async def test_peak_rank_control_error_keeps_the_strategy(coordinator, hass, target):
    set_peak_rank_control(coordinator, hass)
    evaluation = peak_evaluation()
    coordinator.device.async_apply.reset_mock()
    with (
        patch.object(coordinator.engine, "evaluate", return_value=evaluation),
        patch(f"custom_components.opti_akku.coordinator.{target}",
              side_effect=RuntimeError("boom")),
    ):
        data = await coordinator._async_update_data()
    coordinator.device.async_apply.assert_awaited_once()
    assert coordinator.device.async_apply.await_args.args[0] == data["mode"] == "Akku Dynamisch"
    assert data["decision_id"] == "peak_l1"
    attrs = data["attributes"]["sensor.opti_peak_rank"]
    assert (attrs["controls_battery"], attrs["control_status"]) == (False, "error")
    if target == "peak_rank_check":
        assert data["states"]["sensor.opti_peak_rank"] == "unavailable"
        assert attrs["status"] == "error"
    assert coordinator._peak_rank_latch is None


@pytest.mark.parametrize("decision_id,mode", [
    ("minimum_soc", "Akku Pause"),
    ("maximum_soc", "Akku nur Entladen"),
    ("battery_full", "Akku nur Entladen"),
    ("balancing_hold", "Akku nur Entladen"),
    ("ev_lock", "Akku nur Entladen"),
    ("peak_l3", "Akku nur Entladen"),
    ("extreme_peak_hold", "Akku nur Entladen"),
    ("default", "Akku Dynamisch"),
])
async def test_peak_rank_control_leaves_other_decisions_alone(coordinator, hass, decision_id, mode):
    set_peak_rank_control(coordinator, hass, enabled=False)
    baseline, _calls = await run_peak_cycle(coordinator, peak_evaluation(mode, decision_id))
    baseline_command = coordinator.device.async_apply.await_args.args[:2]
    set_peak_rank_control(coordinator, hass)
    data, _calls = await run_peak_cycle(coordinator, peak_evaluation(mode, decision_id))
    assert coordinator.device.async_apply.await_args.args[:2] == baseline_command
    assert (data["mode"], data["decision_id"], data["reason"]) == (
        baseline["mode"], decision_id, baseline["reason"])
    assert data["attributes"]["sensor.opti_peak_rank"]["control_status"] == "not_applicable"


@pytest.mark.parametrize("manual", ["Akku nur Entladen", "Akku schnell Entladen", "Akku Dynamisch"])
async def test_manual_mode_takes_precedence_over_peak_rank_control(coordinator, hass, manual):
    set_peak_rank_control(coordinator, hass, enabled=False)
    coordinator.manual_mode = manual
    baseline, _calls = await run_peak_cycle(coordinator, peak_evaluation(**{"sensor.opti_soc": 60}))
    baseline_command = coordinator.device.async_apply.await_args.args[:2]
    set_peak_rank_control(coordinator, hass)
    data, _calls = await run_peak_cycle(coordinator, peak_evaluation(**{"sensor.opti_soc": 60}))
    assert coordinator.device.async_apply.await_args.args[:2] == baseline_command
    assert data["mode"] == baseline["mode"] == manual
    assert data["decision_id"] == "peak_l1"
    attrs = data["attributes"]["sensor.opti_peak_rank"]
    assert (attrs["control_status"], attrs["controls_battery"]) == ("not_applicable", False)


async def test_charge_cap_keeps_charging_blocked_under_peak_rank_hold(coordinator, hass):
    """L1/L2 at the charge cap pick 'nur Entladen'; the hold must not open charging."""
    set_peak_rank_control(coordinator, hass)
    evaluation = peak_evaluation("Akku nur Entladen", **{
        "sensor.opti_soc": 95, "binary_sensor.opti_ladedeckel_aktiv": "on"})
    data, _calls = await run_peak_cycle(coordinator, evaluation)
    assert coordinator.device.async_apply.await_args.args[0] == data["mode"] == "Akku Pause"
    assert data["decision_id"] == "peak_rank_hold"


async def test_safety_pause_takes_precedence_over_peak_rank_hold(coordinator, hass):
    set_peak_rank_control(coordinator, hass)
    data, _calls = await run_peak_cycle(
        coordinator, peak_evaluation(**{"sensor.opti_battery_temp": 60}))
    assert coordinator.device.async_apply.await_args.args[0] == data["mode"] == "Akku Pause"
    assert data["reason"] != PEAK_HOLD_REASON
    attrs = data["attributes"]["sensor.opti_peak_rank"]
    assert (attrs["control_status"], attrs["controls_battery"]) == ("higher_priority", False)


async def test_safety_pause_with_the_same_mode_takes_precedence_over_peak_rank_hold(coordinator, hass):
    """'nur Entladen' becomes 'Akku Pause' anyway; the safety reason still wins."""
    set_peak_rank_control(coordinator, hass)
    evaluation = peak_evaluation("Akku nur Entladen", **{"sensor.opti_battery_temp": 60})
    data, _calls = await run_peak_cycle(coordinator, evaluation)
    assert coordinator._peak_rank._previous is not None
    coordinator._peak_rank._previous = (
        coordinator._peak_rank._previous[0] - timedelta(seconds=30), *coordinator._peak_rank._previous[1:])
    data, _calls = await run_peak_cycle(coordinator, evaluation)
    assert data["mode"] == "Akku Pause" and data["reason"] != PEAK_HOLD_REASON
    attrs = data["attributes"]["sensor.opti_peak_rank"]
    assert (attrs["control_status"], attrs["controls_battery"]) == ("higher_priority", False)
    assert attrs["totals"]["blocked_seconds"] == 0


async def test_failed_write_of_the_hold_controls_nothing(coordinator, hass):
    set_peak_rank_control(coordinator, hass)
    coordinator.device.async_apply.side_effect = RuntimeError("bus")
    data, _calls = await run_peak_cycle(coordinator, peak_evaluation())
    coordinator._peak_rank._previous = (
        coordinator._peak_rank._previous[0] - timedelta(seconds=30), *coordinator._peak_rank._previous[1:])
    data, _calls = await run_peak_cycle(coordinator, peak_evaluation())
    assert data["command_result_this_update"] == "failed"
    assert data["mode"] == "Akku nur Laden"
    attrs = data["attributes"]["sensor.opti_peak_rank"]
    assert (attrs["control_status"], attrs["controls_battery"]) == ("holding", False)
    assert attrs["totals"]["blocked_seconds"] == 0
    # Once the device confirms the hold mode, it controls the battery.
    coordinator.device.async_apply.side_effect = None
    data, _calls = await run_peak_cycle(coordinator, peak_evaluation())
    assert data["attributes"]["sensor.opti_peak_rank"]["controls_battery"] is True


async def test_peak_rank_hold_without_write_permission_controls_nothing(coordinator, hass):
    set_peak_rank_control(coordinator, hass)
    coordinator.write_enabled = False
    data, _calls = await run_peak_cycle(coordinator, peak_evaluation())
    coordinator.device.async_apply.assert_not_awaited()
    assert data["mode"] == "Akku nur Laden"
    attrs = data["attributes"]["sensor.opti_peak_rank"]
    assert (attrs["control_status"], attrs["controls_battery"]) == ("holding", False)


async def test_peak_rank_hold_stays_within_the_slot(coordinator, hass):
    set_peak_rank_control(coordinator, hass)
    discharge = {**PEAK_HOLD_CHECK, "verdict": "discharge", "rank_discharges": True}
    data, _calls = await run_peak_cycle(coordinator, peak_evaluation())
    assert data["mode"] == "Akku nur Laden"
    # PV charging raised the usable energy: the fresh verdict flips within the slot.
    data, _calls = await run_peak_cycle(coordinator, peak_evaluation(), discharge)
    assert coordinator.device.async_apply.await_args.args[0] == data["mode"] == "Akku nur Laden"
    assert data["reason"] == PEAK_HOLD_REASON
    attrs = data["attributes"]["sensor.opti_peak_rank"]
    assert (attrs["verdict"], attrs["control_status"], attrs["controls_battery"]) == (
        "discharge", "latched", True)
    # The next price slot releases the hold.
    next_slot = {**discharge, "current_slot_start": "2026-10-18T15:15:00+00:00"}
    data, _calls = await run_peak_cycle(coordinator, peak_evaluation(), next_slot)
    assert coordinator.device.async_apply.await_args.args[0] == data["mode"] == "Akku Dynamisch"
    assert data["attributes"]["sensor.opti_peak_rank"]["control_status"] == "released"


@pytest.mark.parametrize("change", ["decision", "option", "manual"])
async def test_peak_rank_hold_latch_ends_with_the_decision(coordinator, hass, change):
    set_peak_rank_control(coordinator, hass)
    discharge = {**PEAK_HOLD_CHECK, "verdict": "discharge", "rank_discharges": True}
    await run_peak_cycle(coordinator, peak_evaluation())
    assert coordinator._peak_rank_latch is not None
    if change == "decision":
        await run_peak_cycle(coordinator, peak_evaluation(decision_id="balancing_hold"), discharge)
    elif change == "option":
        set_peak_rank_control(coordinator, hass, enabled=False)
        await run_peak_cycle(coordinator, peak_evaluation(), discharge)
    else:
        coordinator.manual_mode = "Akku nur Laden"
        await run_peak_cycle(coordinator, peak_evaluation(), discharge)
        coordinator.manual_mode = None
    assert coordinator._peak_rank_latch is None
    set_peak_rank_control(coordinator, hass)
    data, _calls = await run_peak_cycle(coordinator, peak_evaluation(), discharge)
    assert data["mode"] == "Akku Dynamisch" and data["decision_id"] == "peak_l1"


async def test_peak_rank_hold_counts_blocked_time(coordinator, hass):
    set_peak_rank_control(coordinator, hass)
    await run_peak_cycle(coordinator, peak_evaluation())
    first = coordinator._peak_rank.data["last_observation"]
    coordinator._peak_rank._previous = (
        datetime.fromisoformat(first) - timedelta(seconds=30), *coordinator._peak_rank._previous[1:])
    data, _calls = await run_peak_cycle(coordinator, peak_evaluation())
    totals = data["attributes"]["sensor.opti_peak_rank"]["totals"]
    assert totals["blocked_seconds"] > 0
    assert coordinator._stored_data()["peak_rank"]["blocked_seconds"] == pytest.approx(
        totals["blocked_seconds"], abs=1e-3)


async def test_peak_rank_hold_hides_its_mode_from_engine_feedback(coordinator):
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    for held in ("Akku nur Laden", "Akku Pause"):
        coordinator.async_set_updated_data(
            {"mode": held, "decision_id": "peak_rank_hold", "engine_base_mode": "Akku Dynamisch"})
        with patch.object(coordinator.engine, "evaluate", return_value=peak_evaluation()) as evaluate:
            await coordinator._async_update_data()
        assert evaluate.call_args.args[0]["input_select.akkusteuerung_modus"] == "Akku Dynamisch"


REFILL_DEMAND = {
    "status": "ready", "suggested_reserve_soc": 40.0, "refill_profile_ready": True,
    "refill_covered": True, "refill_coverage_percent": 95.0, "pv_cover_from": "x",
}


def _refill_data(soc="45"):
    return {
        "demand_forecast": dict(REFILL_DEMAND),
        "reserve_plan": {"planned_reserve_soc": 50.0, "hold_threshold_soc": 55.0},
        "states": {
            "binary_sensor.opti_peak_reserve_aktiv": "on",
            "sensor.opti_soc": soc,
            "sensor.opti_battery_capacity_kwh": "10",
        },
    }


def _enable_demand(coordinator):
    coordinator.hass.config_entries.async_update_entry(
        coordinator.entry,
        options={**coordinator.entry.options, "demand_forecast": {"enabled": True}},
    )


async def test_refill_comparison_attached_with_demand_forecast(coordinator):
    _enable_demand(coordinator)
    data = await coordinator._async_update_data()
    attached = data["demand_forecast"]["refill_reserve_comparison"]
    assert attached["controls_battery"] is False
    # The fixture has no active peak reserve; the attached report says so explicitly.
    assert attached["status"] == "not_applicable"
    assert attached["totals"]["ready_seconds"] == 0
    # Direct call with prepared data accumulates time-weighted totals.
    now = dt_util.utcnow()
    prepared = _refill_data()
    coordinator._update_refill_comparison(prepared, now)
    first = prepared["demand_forecast"]["refill_reserve_comparison"]
    assert first["status"] == "ready"
    assert first["verdict"] == "peak_only"
    assert first["totals"]["ready_seconds"] == 0
    prepared = _refill_data()
    coordinator._update_refill_comparison(prepared, now + timedelta(seconds=30))
    totals = prepared["demand_forecast"]["refill_reserve_comparison"]["totals"]
    assert totals["peak_only_seconds"] == 30
    # The source report keys stay untouched.
    for key, value in REFILL_DEMAND.items():
        assert prepared["demand_forecast"][key] == value


async def test_refill_comparison_disabled_time_does_not_count(coordinator):
    now = dt_util.utcnow()
    coordinator._update_refill_comparison(_refill_data(), now)
    await coordinator._async_update_data()  # demand forecast disabled in the fixture
    prepared = _refill_data()
    coordinator._update_refill_comparison(prepared, now + timedelta(seconds=30))
    assert prepared["demand_forecast"]["refill_reserve_comparison"]["totals"]["ready_seconds"] == 0


async def test_refill_comparison_absent_without_demand_forecast(coordinator):
    data = await coordinator._async_update_data()
    assert "refill_reserve_comparison" not in data["demand_forecast"]
    assert coordinator._refill_comparison.data["started_at"] is None


async def test_refill_comparison_failure_is_isolated_and_interrupts(coordinator):
    now = dt_util.utcnow()
    coordinator._update_refill_comparison(_refill_data(), now)
    prepared = _refill_data()
    before = dict(prepared["demand_forecast"])
    with patch(
        "custom_components.opti_akku.coordinator.refill_reserve_check",
        side_effect=RuntimeError("boom"),
    ):
        coordinator._update_refill_comparison(prepared, now + timedelta(seconds=30))
    report = prepared["demand_forecast"]
    assert report["refill_reserve_comparison"] == {
        "status": "error", "informational_only": True, "controls_battery": False}
    assert {k: v for k, v in report.items() if k != "refill_reserve_comparison"} == before
    later = _refill_data()
    coordinator._update_refill_comparison(later, now + timedelta(seconds=60))
    assert later["demand_forecast"]["refill_reserve_comparison"]["totals"]["ready_seconds"] == 0


async def test_refill_comparison_exception_does_not_break_update(coordinator):
    _enable_demand(coordinator)
    with patch(
        "custom_components.opti_akku.coordinator.refill_reserve_check",
        side_effect=RuntimeError("boom"),
    ):
        data = await coordinator._async_update_data()
    assert data["demand_forecast"]["refill_reserve_comparison"]["status"] == "error"
    assert data["mode"]


async def test_refill_comparison_does_not_change_control(coordinator):
    baseline = await coordinator._async_update_data()
    _enable_demand(coordinator)
    with_feature = await coordinator._async_update_data()
    for key in ("mode", "reason", "decision_id", "params"):
        assert with_feature.get(key) == baseline.get(key)
    plan_keys = ("status", "planned_reserve_soc", "hold_threshold_soc")
    assert ({k: with_feature["reserve_plan"].get(k) for k in plan_keys}
            == {k: baseline["reserve_plan"].get(k) for k in plan_keys})
    coordinator.device.async_apply.assert_not_awaited()


async def test_refill_comparison_survives_stored_data_restore(coordinator, entry, hass):
    now = dt_util.utcnow()
    coordinator._update_refill_comparison(_refill_data(), now)
    coordinator._update_refill_comparison(_refill_data(), now + timedelta(seconds=40))
    snapshot = coordinator._stored_data()
    assert snapshot["refill_reserve_comparison"]["ready_seconds"] == 40
    restored = OptiCoordinator(
        hass, entry, device(), await hass.async_add_executor_job(StrategyEngine)
    )
    with patch.object(restored._store, "async_load", AsyncMock(return_value=snapshot)):
        await restored.async_restore()
    assert restored._refill_comparison.data["ready_seconds"] == 40
    legacy = {k: v for k, v in snapshot.items() if k != "refill_reserve_comparison"}
    other = OptiCoordinator(
        hass, entry, device(), await hass.async_add_executor_job(StrategyEngine)
    )
    with patch.object(other._store, "async_load", AsyncMock(return_value=legacy)):
        await other.async_restore()
    assert other._refill_comparison.data["ready_seconds"] == 0
    await restored.async_stop()
    await other.async_stop()


@pytest.mark.parametrize("decision_id, mode, expected", [
    ("peak_l1", "Akku Dynamisch", 0),
    ("peak_l2", "Akku Dynamisch", 0),
    ("unknown", "Akku Dynamisch", 0),
    ("below_target", "Akku Dynamisch", 500),
])
async def test_daytime_peak_dynamic_never_forces_grid_charging(
    coordinator, hass, decision_id, mode, expected
):
    from custom_components.opti_akku.engine import Evaluation

    hass.config_entries.async_update_entry(
        coordinator.entry, data={**coordinator.entry.data, "backend": "sma_modbus"})
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.settings["input_number.akkusteuerung_min_ladestaerke"] = 500
    coordinator.write_enabled = True
    evaluation = Evaluation(
        {**active_hold_evaluation().states, "sensor.opti_soc": 53},
        {}, mode, "Peak-Leiter", {}, decision_id=decision_id)
    with patch.object(coordinator.engine, "evaluate", return_value=evaluation):
        data = await coordinator._async_update_data()
    assert data["mode"] == mode
    params = coordinator.device.async_apply.await_args.args[1]
    assert params["min_charge_w"] == expected


def enable_plan_shadow(hass, entry):
    from homeassistant.helpers import entity_registry as er
    er.async_get(hass).async_get_or_create(
        "sensor", "opti_akku", f"{entry.entry_id}_sensor.opti_plan_shadow", config_entry=entry)


async def test_plan_shadow_is_published_as_observation(coordinator, hass, entry):
    enable_plan_shadow(hass, entry)
    data = await coordinator._async_update_data()
    attrs = data["attributes"]["sensor.opti_plan_shadow"]
    assert data["states"]["sensor.opti_plan_shadow"] == "unknown"
    assert attrs["status"] == "data_missing" and attrs["controls_battery"] is False
    assert "totals" in attrs and attrs["forecast_history"]["entries"] == 0
    assert coordinator._stored_data()["planner_shadow"]["version"] == 1
    coordinator.device.async_apply.assert_not_awaited()


async def test_plan_shadow_disabled_entity_computes_and_records_nothing(coordinator, hass, entry):
    with patch("custom_components.opti_akku.coordinator.PlannerShadow.evaluate") as evaluate, \
            patch.object(coordinator._planner_history, "record") as record:
        data = await coordinator._async_update_data()
    attrs = data["attributes"]["sensor.opti_plan_shadow"]
    assert data["states"]["sensor.opti_plan_shadow"] == "unknown"
    assert attrs["status"] == "disabled" and attrs["detail"] == "entity_disabled"
    evaluate.assert_not_called()
    record.assert_not_called()


async def test_plan_shadow_history_always_records_without_the_entity(coordinator, hass, entry):
    hass.config_entries.async_update_entry(entry, options={**entry.options, "planner": {"history_always": True}})
    with patch("custom_components.opti_akku.coordinator.PlannerShadow.evaluate") as evaluate, \
            patch.object(coordinator._planner_history, "record", return_value=False) as record:
        data = await coordinator._async_update_data()
    assert data["attributes"]["sensor.opti_plan_shadow"]["status"] == "disabled"
    evaluate.assert_not_called()
    record.assert_called_once()


async def test_plan_shadow_runs_the_solver_in_the_executor(coordinator, hass, entry):
    enable_plan_shadow(hass, entry)
    calls = []
    original = hass.async_add_executor_job

    def spy(func, *args):
        calls.append(getattr(func, "__name__", str(func)))
        return original(func, *args)

    with patch.object(hass, "async_add_executor_job", side_effect=spy):
        await coordinator._async_update_data()
    assert "evaluate" in calls


async def test_history_store_failure_never_blocks_restore(hass, entry):
    engine = await hass.async_add_executor_job(StrategyEngine)
    result = OptiCoordinator(hass, entry, device(), engine)
    with patch.object(result._history_store, "async_load", side_effect=RuntimeError("disk")):
        await result.async_restore()
    assert result._planner_history.entries == [] and result._planner_history.error == "RuntimeError"
    await result.async_stop()


async def test_plan_shadow_receives_the_ladder_mode_and_settings(coordinator, hass, entry):
    enable_plan_shadow(hass, entry)
    captured = {}

    def fake_evaluate(self, now, timezone, inputs):
        captured["inputs"] = inputs
        return {"status": "ready", "verdict": "Akku Netzladen", "deviation": "planner_grid_charge",
                "observation_only": True, "controls_battery": False}

    with patch("custom_components.opti_akku.coordinator.PlannerShadow.evaluate", fake_evaluate):
        data = await coordinator._async_update_data()
    assert data["states"]["sensor.opti_plan_shadow"] == "Akku Netzladen"
    inputs = captured["inputs"]
    assert inputs.ladder_mode == data["mode"] == "Akku Pause"
    assert inputs.minsoc == coordinator.settings["input_number.minsoc"]
    assert inputs.max_charge_w == coordinator.settings["input_number.akkusteuerung_max_ladestaerke"]
    assert inputs.grid_charging is (coordinator.settings["input_boolean.opti_prognose_netzladen"] is True)
    assert inputs.quantile == "p10" and inputs.load_source in ("house_consumption_60min", "fixed_setting")
    assert inputs.pv_status == "no_forecast"


async def test_plan_shadow_error_never_stops_the_update(coordinator, hass, entry):
    enable_plan_shadow(hass, entry)
    with patch("custom_components.opti_akku.coordinator.PlannerShadow.evaluate",
               side_effect=RuntimeError("boom")):
        data = await coordinator._async_update_data()
    assert data["states"]["sensor.opti_plan_shadow"] == "unknown"
    assert data["attributes"]["sensor.opti_plan_shadow"]["status"] == "error"
    assert data["mode"] == "Akku Pause"


@pytest.mark.parametrize("options,expected", [({}, 43200), ({"forecast_max_age": 21600}, 21600)])
async def test_forecast_age_option_reaches_planner_negative_hold_and_clipping(coordinator, hass, entry, options, expected):
    """Issue #103: one configured limit, no fixed 6 h or 12 h checks left behind."""
    from custom_components.opti_akku.clipping import clipping_forecast
    from custom_components.opti_akku.demand import pv_intervals
    from custom_components.opti_akku.planner_shadow import pv_forecast_hourly
    enable_plan_shadow(hass, entry)
    now = dt_util.utcnow()
    start = now.replace(minute=0, second=0, microsecond=0)
    detail = [{"period_start": (start + timedelta(minutes=30 * i)).isoformat(),
               "pv_estimate": 2.0, "pv_estimate10": 1.0, "pv_estimate90": 3.0} for i in range(6)]
    hass.states.async_set("sensor.solcast_today", "40", {"detailedForecast": detail})
    hass.config_entries.async_update_entry(entry, options={
        **entry.options, **options, "sources": {"forecast_today": "sensor.solcast_today"}})
    coordinator.settings["input_number.akkusteuerung_wr_ac_ueberschuss_grenze"] = 9500
    with patch("custom_components.opti_akku.coordinator.pv_forecast_hourly", wraps=pv_forecast_hourly) as hourly, \
            patch("custom_components.opti_akku.coordinator.pv_intervals", wraps=pv_intervals) as intervals, \
            patch("custom_components.opti_akku.coordinator.clipping_forecast", wraps=clipping_forecast) as clipping:
        data = await coordinator._async_update_data()
    assert data["attributes"]["sensor.opti_clipping_forecast_kwh"]["status"] == "ready"
    assert data["attributes"]["sensor.opti_plan_shadow"].get("detail") != "pv_forecast_stale"
    assert hourly.call_args.kwargs["max_age"] == expected
    assert intervals.call_args.kwargs["max_age"] == expected
    assert clipping.call_args.kwargs["max_age"] == expected


async def test_plan_shadow_records_hourly_forecast_history_in_its_own_store(coordinator, hass, entry):
    enable_plan_shadow(hass, entry)
    now = dt_util.utcnow()
    start = now.replace(minute=0, second=0, microsecond=0)
    detail = [{"period_start": (start + timedelta(minutes=30 * i)).isoformat(),
               "pv_estimate": 2.0, "pv_estimate10": 1.0, "pv_estimate90": 3.0} for i in range(6)]
    hass.states.async_set("sensor.solcast_demand", "40", {"detailedForecast": detail})
    hass.config_entries.async_update_entry(entry, options={
        **entry.options, "demand_forecast": {"enabled": True, "sources": {"pv_today": "sensor.solcast_demand"}}})
    with patch.object(coordinator, "_schedule_history_save") as schedule:
        data = await coordinator._async_update_data()
        assert schedule.call_count == 1
        await coordinator._async_update_data()
        assert schedule.call_count == 1  # one snapshot per hour
    history = data["attributes"]["sensor.opti_plan_shadow"]["forecast_history"]
    assert history["entries"] == 1
    saved = coordinator._planner_history.snapshot()
    assert saved["entries"][0]["pv"]["p10"] == "1000,1000,1000" and saved["entries"][0]["pv"]["p50"] == "2000,2000,2000"
    assert "planner_history" not in coordinator._stored_data()


def test_expected_load_hours_strips_the_profile_margin_only():
    from custom_components.opti_akku.coordinator import _expected_load_hours
    profile = {"hours": {"1": 1200.0, "2": 800.0, "3": "x"}, "margin_percent": 20,
               "methods": {"1": "measured_profile", "2": "fixed_setting"}}
    assert _expected_load_hours(profile) == {"1": 1000.0, "2": 800.0}
    assert _expected_load_hours({"status": "disabled", "hours": {}}) == {}
    assert _expected_load_hours(None) == {}


EVCC_KEY = "sensor.opti_evcc_comparison"


def enable_evcc_comparison(hass, entry, **cfg):
    from homeassistant.helpers import entity_registry as er
    er.async_get(hass).async_get_or_create("sensor", "opti_akku", f"{entry.entry_id}_{EVCC_KEY}", config_entry=entry)
    hass.config_entries.async_update_entry(entry, options={**entry.options, "evcc_comparison": cfg})


def evcc_evopt(now):
    start = now.replace(minute=now.minute - now.minute % 15, second=0, microsecond=0)
    return {
        "updated": now.isoformat(),
        "req": {"time_series": {"dt": [900, 900]}, "batteries": [{"s_min": 1000, "s_max": 9000}]},
        "res": {"status": "Optimal", "batteries": [{"charging_power": [500, 0], "discharging_power": [0, 0]}],
                "grid_import": [600, 0], "grid_export": [0, 0]},
        "details": {"timestamp": [start.isoformat(), (start + timedelta(minutes=15)).isoformat()],
                    "batteryDetails": [{"type": "battery", "name": "byd"}]},
    }


async def test_evcc_comparison_is_off_until_configured_and_enabled(coordinator, hass, entry):
    data = await coordinator._async_update_data()
    assert data["states"][EVCC_KEY] == "unknown"
    assert data["attributes"][EVCC_KEY]["status"] == "not_configured"
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "evcc_comparison": {"url": "http://evcc.local:7070"}})
    with patch("custom_components.opti_akku.coordinator.fetch_evopt", AsyncMock()) as fetch:
        data = await coordinator._async_update_data()
    attrs = data["attributes"][EVCC_KEY]
    assert attrs["status"] == "disabled" and attrs["controls_battery"] is False
    assert coordinator._evcc_task is None
    fetch.assert_not_called()


async def test_evcc_suggestion_is_compared_with_the_ladder_mode(coordinator, hass, entry):
    enable_evcc_comparison(hass, entry, suggestion_entity="sensor.evcc_battery_soc")
    hass.states.async_set("sensor.evcc_battery_soc", "84", {"suggestion": {"action": "normal"}})
    await coordinator._async_update_data()
    data = await coordinator._async_update_data()
    attrs = data["attributes"][EVCC_KEY]
    assert data["mode"] == "Akku Pause"
    assert data["states"][EVCC_KEY] == "evcc_discharge"
    assert attrs["source"] == "suggestion" and attrs["plan"] == {"status": "not_configured"}
    assert attrs["totals"]["started_at"] is not None
    assert coordinator._stored_data()["evcc_comparison"]["version"] == 1
    coordinator.device.async_apply.assert_not_awaited()


async def test_evcc_plan_is_read_in_the_background_and_derived(coordinator, hass, entry):
    enable_evcc_comparison(hass, entry, url="http://evcc.local:7070")
    payload = json.dumps(evcc_evopt(dt_util.utcnow())).encode()
    with patch("custom_components.opti_akku.coordinator.fetch_evopt", AsyncMock(return_value=payload)) as fetch:
        data = await coordinator._async_update_data()
        assert data["attributes"][EVCC_KEY]["status"] == "no_evcc_data"
        await coordinator._evcc_task
        data = await coordinator._async_update_data()
    attrs = data["attributes"][EVCC_KEY]
    assert fetch.await_count == 1 and fetch.await_args.args[1] == "http://evcc.local:7070"
    assert attrs["source"] == "evopt" and attrs["evcc_action"] == "charge"
    assert data["states"][EVCC_KEY] == "evcc_grid_charge"
    assert attrs["suggestion"] == {"status": "not_configured"}


async def test_evcc_fetch_error_drops_the_plan_and_waits_for_the_interval(coordinator, hass, entry):
    enable_evcc_comparison(hass, entry, url="http://evcc.local:7070")
    with patch("custom_components.opti_akku.coordinator.fetch_evopt", AsyncMock(return_value=b"{")) as fetch:
        await coordinator._async_update_data()
        await coordinator._evcc_task
        data = await coordinator._async_update_data()
    assert data["attributes"][EVCC_KEY]["plan"]["error"] == "JSONDecodeError"
    coordinator._evcc_evopt, coordinator._evcc_fetch_error = evcc_evopt(dt_util.utcnow()), None
    coordinator._evcc_next_fetch = None
    with patch("custom_components.opti_akku.coordinator.fetch_evopt", AsyncMock(side_effect=OSError)) as fetch:
        await coordinator._async_update_data()
        await coordinator._evcc_task
        data = await coordinator._async_update_data()
    assert data["attributes"][EVCC_KEY]["plan"] == {"status": "fetch_error", "error": "OSError"}
    assert coordinator._evcc_evopt is None and fetch.await_count == 1


async def test_evcc_comparison_error_never_stops_the_update(coordinator, hass, entry):
    enable_evcc_comparison(hass, entry, suggestion_entity="sensor.evcc_battery_soc")
    with patch("custom_components.opti_akku.coordinator.evcc_check", side_effect=RuntimeError("boom")):
        data = await coordinator._async_update_data()
    assert data["states"][EVCC_KEY] == "unknown"
    assert data["attributes"][EVCC_KEY]["status"] == "error"
    assert data["mode"] == "Akku Pause"


async def test_stop_cancels_a_running_evcc_read(coordinator, hass, entry):
    enable_evcc_comparison(hass, entry, url="http://evcc.local:7070")
    blocked = asyncio.Event()

    async def wait(*args):
        await blocked.wait()

    with patch("custom_components.opti_akku.coordinator.fetch_evopt", wait):
        await coordinator._async_update_data()
        task = coordinator._evcc_task
        await asyncio.sleep(0)
        await coordinator.async_stop()
    assert task.cancelled()


async def test_setting_up_the_evcc_comparison_keeps_control_running(hass, entry):
    """The sensor is enabled from the start, so the opt-in is a reload-free option, not an entity activation."""
    from homeassistant.config_entries import RELOAD_AFTER_UPDATE_DELAY
    from homeassistant.helpers import entity_registry as er
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    inverter = device()
    with patch("custom_components.opti_akku.async_get_unit"), patch("custom_components.opti_akku.SmaDevice", return_value=inverter):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        before = entry.runtime_data
        registry = er.async_get(hass)
        entity_id = registry.async_get_entity_id("sensor", "opti_akku", f"{entry.entry_id}_{EVCC_KEY}")
        assert entity_id and registry.async_get(entity_id).disabled_by is None
        await before.async_set_setting("input_boolean.akku_opti_automatik", True)
        await before.async_set_mode("Akku schnell Entladen")
        await before.async_set_write_enabled(True)
        inverter.async_apply.reset_mock()

        hass.states.async_set("sensor.evcc_battery_soc", "84", {"suggestion": {"action": "normal"}})
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, "evcc_comparison": {"suggestion_entity": "sensor.evcc_battery_soc"}})
        await hass.async_block_till_done()
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1))
        await hass.async_block_till_done()

        assert entry.runtime_data is before and not before._stopped
        assert before.manual_mode == "Akku schnell Entladen" and before.write_enabled is True
        assert all(call.args[0] != "Akku Pause" for call in inverter.async_apply.await_args_list)
        await before.async_refresh()
        assert before.data["attributes"][EVCC_KEY]["status"] != "disabled"
        assert hass.states.get(entity_id) is not None

@pytest.mark.parametrize("value,valid", [(0, True), (2.9, True), (3.0, True), (3.1, True),
                                        (0.5, False), (2.89, False), (3.11, False), (3.3, False), (-1, False)])
def test_cell_voltage_reserve_is_off_or_within_safe_range(value, valid):
    from homeassistant.exceptions import HomeAssistantError
    key = "input_number.opti_zellspannung_reserve_v"
    current = {"input_number.minsoc": 10, "input_number.maxsoc": 95,
               "input_number.akkusteuerung_min_ladestaerke": 100, "input_number.akkusteuerung_max_ladestaerke": 200,
               "input_number.akkusteuerung_min_entladestaerke": 100, "input_number.akkusteuerung_max_entladestaerke": 200,
               "input_number.akkusteuerung_ueberschuss_veto_aus_grenze": 1, "input_number.akkusteuerung_ueberschuss_veto_grenze": 2}
    if valid:
        assert validate_setting(key, value, current) == value
    else:
        with pytest.raises(HomeAssistantError):
            validate_setting(key, value, current)


@pytest.mark.parametrize("reason", [
    "Balancing-Watchdog (Haltefenster)",
    "Balancing-Watchdog (Haltefenster, Vorrang vor Peak-Leiter)",
])
@pytest.mark.parametrize("manual_mode, decision_id, expected", [
    (None, "balancing_hold", 0),
    ("Akku nur Laden", "balancing_hold", 500),
    (None, "below_target", 500),
])
async def test_balancing_hold_never_forces_minimum_grid_charge(
    coordinator, hass, manual_mode, decision_id, expected, reason
):
    from custom_components.opti_akku.engine import Evaluation

    hass.config_entries.async_update_entry(
        coordinator.entry, data={**coordinator.entry.data, "backend": "sma_modbus"})
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.settings["input_boolean.opti_balancing_halten_vor_peak"] = True
    coordinator.settings["input_number.akkusteuerung_min_ladestaerke"] = 500
    coordinator.manual_mode = manual_mode
    coordinator.write_enabled = True
    evaluation = Evaluation(
        {**active_hold_evaluation().states, "sensor.opti_soc": 92},
        {}, "Akku nur Laden", reason, {}, decision_id=decision_id)
    with patch.object(coordinator.engine, "evaluate", return_value=evaluation):
        data = await coordinator._async_update_data()
    assert data["mode"] == "Akku nur Laden"
    params = coordinator.device.async_apply.await_args.args[1]
    assert params["min_charge_w"] == expected
    note = "Balancing-Haltefenster: kein Mindestladen aus dem Netz"
    assert (note in data["reason_details"]["charge_power_limits"]) == (expected == 0)


@pytest.mark.parametrize("manual_mode, decision_id, engine_mode, pv_only, no_minimum", [
    (None, "peak_l1", "Akku Dynamisch", True, True),
    (None, "peak_l2", "Akku Dynamisch", True, True),
    (None, "unknown", "Akku Dynamisch", True, True),
    # A template error can hide the balancing hold window (#286 review).
    (None, "unknown", "Akku nur Laden", True, True),
    (None, "balancing_pv", "Akku Dynamisch", True, True),
    # PV balancing in 'nur Laden' keeps the documented SMA minimum (#286 review).
    (None, "balancing_pv", "Akku nur Laden", True, False),
    (None, "balancing_hold", "Akku nur Laden", True, True),
    # Holds before a peak and the EV lock (decision 21.12.2026): flag only.
    (None, "peak_l3", "Akku nur Laden", True, False),
    (None, "extreme_peak_hold", "Akku nur Laden", True, False),
    (None, "ev_lock", "Akku nur Laden", True, False),
    (None, "peak_l4", "Akku nur Laden", False, False),
    (None, "below_target", "Akku Dynamisch", False, False),
    (None, "below_target", "Akku nur Laden", False, False),
    ("Akku Dynamisch", "peak_l1", "Akku Dynamisch", False, False),
    ("Akku nur Laden", "unknown", "Akku nur Laden", False, False),
])
async def test_pv_surplus_only_decisions_flag_the_command(
    coordinator, hass, manual_mode, decision_id, engine_mode, pv_only, no_minimum
):
    """#283: decisions that only charge from PV surplus say so to the device.

    Huawei uses the flag to keep grid charging in self-consumption off.
    """
    from custom_components.opti_akku.engine import Evaluation

    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.settings["input_number.akkusteuerung_min_ladestaerke"] = 500
    coordinator.manual_mode = manual_mode
    coordinator.write_enabled = True
    evaluation = Evaluation(
        {**active_hold_evaluation().states, "sensor.opti_soc": 60},
        {}, engine_mode, "Test", {}, decision_id=decision_id)
    with patch.object(coordinator.engine, "evaluate", return_value=evaluation):
        data = await coordinator._async_update_data()
    assert data["mode"] == engine_mode
    params = coordinator.device.async_apply.await_args.args[1]
    assert (params.get(PV_SURPLUS_ONLY) == 1) is pv_only
    assert (params["min_charge_w"] == 0) is no_minimum


@pytest.mark.parametrize("requested, pv_only", [
    ("Akku schnell Entladen", True), ("Akku nur Entladen", True), ("Akku Dynamisch", False)])
async def test_ev_lock_safety_conversion_flags_pv_only(coordinator, hass, requested, pv_only):
    """#283: a discharge request the EV lock turns into 'nur Laden' never grid charges."""
    from custom_components.opti_akku.engine import Evaluation

    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.settings["input_boolean.opti_ev_akku_pause"] = True
    coordinator.manual_mode = requested
    coordinator.write_enabled = True
    evaluation = Evaluation(
        {**active_hold_evaluation().states, "sensor.opti_soc": 60,
         "binary_sensor.opti_ev_schnellladung": "on"},
        {}, "Akku Dynamisch", "Test", {}, decision_id="below_target")
    with patch.object(coordinator.engine, "evaluate", return_value=evaluation):
        data = await coordinator._async_update_data()
    assert data["mode"] == "Akku nur Laden"
    params = coordinator.device.async_apply.await_args.args[1]
    assert (params.get(PV_SURPLUS_ONLY) == 1) is pv_only


async def _real_sma(hass, entry):
    from custom_components.opti_akku.sma import SmaDevice

    async def no_time(seconds):
        await asyncio.sleep(0)

    clock = [1000.0]
    unit = SmaUnit()
    device = SmaDevice(unit, sleep=no_time, monotonic=lambda: clock[0])
    applied = []
    original = device.async_apply

    async def spy(mode, params, current):
        applied.append((mode, params["charge_power_w"]))
        await original(mode, params, current)

    device.async_apply = spy
    engine = await hass.async_add_executor_job(StrategyEngine)
    c = OptiCoordinator(hass, entry, device, engine)
    await c.async_restore()
    await c._async_update_data()
    await c._async_update_data()
    return c, unit, clock, applied


async def test_pause_is_not_rewritten_for_parameters_without_register_effect(hass, entry):
    """Charge power following the surplus has no effect in Pause (C7)."""
    c, _, _, applied = await _real_sma(hass, entry)
    try:
        c.write_enabled = True
        base = c._parameters({})
        values = iter([1000, 1800, 2600, 3400])
        with patch.object(c, "_parameters", side_effect=lambda states: {**base, "charge_power_w": next(values)}):
            for _ in range(4):
                data = await c._async_update_data()
                assert data["mode"] == "Akku Pause"
        assert applied == [("Akku Pause", 1000)]
    finally:
        await c.async_stop()


async def test_dynamic_rewrites_only_for_effective_register_changes(hass, entry):
    c, unit, clock, applied = await _real_sma(hass, entry)
    try:
        c.settings["input_boolean.akku_opti_automatik"] = True
        c.manual_mode = "Akku Dynamisch"
        c.write_enabled = True
        base = {**c._parameters({}), "min_charge_w": 0}
        values = iter([1000, 1100, 1010, 1020, 1100, 1100])
        with patch.object(c, "_parameters", side_effect=lambda states: {**base, "charge_power_w": next(values)}):
            await c._async_update_data()   # settling: window capped at 500 W
            await c._async_update_data()   # 1100 W is still capped: no rewrite
            clock[0] += 330                # settling ends: a new command by itself
            for _ in range(4):
                await c._async_update_data()
        # The real value is written; quantization only decides whether to write.
        assert applied == [("Akku Dynamisch", 1000), ("Akku Dynamisch", 1010), ("Akku Dynamisch", 1100)]
        assert (40795, 1100) in unit.writes
    finally:
        await c.async_stop()


async def test_huawei_signature_keeps_every_parameter(coordinator, hass, entry):
    hass.config_entries.async_update_entry(entry, data={**entry.data, "backend": "huawei_solar"})
    coordinator.device.last_read_errors = {}
    coordinator.device.async_probe.return_value = {
        **coordinator.device.async_probe.return_value, "backend_health": True}
    coordinator.write_enabled = True
    base = coordinator._parameters({})
    values = iter([1000, 1010])
    with patch.object(coordinator, "_parameters",
                      side_effect=lambda states: {**base, "charge_power_w": next(values)}):
        for _ in range(2):
            await coordinator._async_update_data()
    assert coordinator.device.async_apply.await_count == 2


async def test_write_stall_counts_from_reactivation_after_a_long_disable(coordinator):
    """An old successful write must not trip the stall report at once (C12)."""
    clock = [10000.0]
    with patch("custom_components.opti_akku.coordinator.time.monotonic", side_effect=lambda: clock[0]):
        coordinator.write_enabled = True
        await coordinator._async_update_data()
        assert coordinator._last_apply == 10000.0
        coordinator.write_enabled = False
        await coordinator._async_update_data()
        clock[0] += 3600
        coordinator.write_enabled = True
        coordinator.device.async_apply.side_effect = OSError("bus")
        data = await coordinator._async_update_data()
        assert data["states"]["binary_sensor.opti_write_stalled"] == "off"
        clock[0] += 200
        data = await coordinator._async_update_data()
        assert data["states"]["binary_sensor.opti_write_stalled"] == "off"
        clock[0] += 60
        data = await coordinator._async_update_data()
        assert data["states"]["binary_sensor.opti_write_stalled"] == "on"


@pytest.mark.parametrize("message", [
    "Ungültige gespeicherte Einstellungen zurückgesetzt: input_number.minsoc",
    "Schreibfreigabe nach Neustart nicht wiederhergestellt: writer_binding_changed",
    "Einstellungen nicht übernommen: Grenzwerte oder benötigte Quellen sind nicht mehr gültig. Bitte erneut konfigurieren.",
])
async def test_confirmed_write_keeps_restore_and_settings_warnings(coordinator, message):
    """Only write-related errors are cleared by a confirmed write (C13)."""
    coordinator._last_error = message
    coordinator.write_enabled = True
    data = await coordinator._async_update_data()
    coordinator.device.async_apply.assert_awaited()
    assert data["last_error"] == message


@pytest.mark.parametrize("failure", [OSError("bus"), "read"])
async def test_confirmed_write_clears_write_and_read_errors(coordinator, failure):
    coordinator.write_enabled = True
    if failure == "read":
        coordinator.device.async_read.side_effect = OSError("lost")
        await coordinator._async_update_data()
        coordinator.device.async_read.side_effect = None
        # Two good reads pass the reconnect gate before the next write.
        await coordinator._async_update_data()
    else:
        coordinator.device.async_apply.side_effect = failure
        await coordinator._async_update_data()
        coordinator.device.async_apply.side_effect = None
        coordinator._last_apply = None
    assert coordinator._last_error
    data = await coordinator._async_update_data()
    assert data["command_result_this_update"] == "confirmed"
    assert data["last_error"] is None


async def test_single_serial_read_error_keeps_real_sma_driver_online(hass, entry):
    """Identity is checked every cycle; one ModbusError on 30057 is retried."""
    from custom_components.opti_akku.sma import SmaDevice

    hass.config_entries.async_update_entry(entry, data={**entry.data, "serial_number": "123456789"})
    unit = SmaUnit()
    engine = await hass.async_add_executor_job(StrategyEngine)
    c = OptiCoordinator(hass, entry, SmaDevice(unit, sleep=AsyncMock()), engine)
    await c.async_restore()
    try:
        await c._async_update_data()
        await c._async_update_data()
        c.write_enabled = True
        unit.fail_once = {30057}
        unit.reads.clear()
        data = await c._async_update_data()
        assert unit.failed == [30057]
        assert unit.reads.count(30057) == 2
        assert data["online"] is True
        assert data["identity"]["serial_number"] == "123456789"
        assert data["command_result_this_update"] == "confirmed"
        assert unit.writes
    finally:
        await c.async_stop()


class SmaUnit:
    """Minimal raw unit for the real SMA driver in coordinator tests."""

    connected = True

    def __init__(self):
        self.values = {30051: 8009, 30053: 19051, 30057: 123456789, 33003: 235,
                       30845: 60, 30849: 220, 40187: 12800, 31393: 0, 31395: 0,
                       30775: 3000, 30865: 0, 30867: 2200, 30773: 1600, 30961: 1600}
        self.fail_once = set()
        self.writes = []
        self.reads = []
        self.failed = []

    def set_message_spacing(self, value):
        pass

    async def read_holding_registers(self, address, count):
        self.reads.append(address)
        if address in self.fail_once:
            self.failed.append(address)
            self.fail_once.discard(address)
            raise ModbusError("busy")
        value = self.values[address]
        return [value >> 16, value & 0xFFFF]

    async def write_registers(self, address, values):
        self.writes.append((address, (values[0] << 16) | values[1]))


async def test_superseded_command_keeps_an_earlier_write_error(coordinator):
    """Only a confirmed write clears a write error, never a superseded one."""
    from custom_components.opti_akku.device import StaleCommandError

    coordinator.write_enabled = True
    coordinator.device.async_apply.side_effect = OSError("bus")
    await coordinator._async_update_data()
    assert coordinator._last_error == "Schreibvorgang nicht bestätigt: OSError"
    coordinator.device.async_apply.side_effect = StaleCommandError("changed")
    data = await coordinator._async_update_data()
    assert data["command_result_this_update"] == "superseded"
    assert data["last_error"] == "Schreibvorgang nicht bestätigt: OSError"


# C2: an exception in the control cycle body yields a degraded data set, a
# safety pause after 30 s of failures, an alert and a lock-free watchdog.

from custom_components.opti_akku.const import MODES  # noqa: E402
from custom_components.opti_akku.device import PendingCommandError  # noqa: E402


class FailClock:
    """Shared monotonic and UTC clock, advanced in 15 s control steps."""

    def __init__(self):
        self.t = 1000.0
        self.base = dt_util.utcnow()

    def mono(self):
        return self.t

    def utc(self):
        return self.base + timedelta(seconds=self.t - 1000.0)


@contextmanager
def _failure_harness(coordinator, mode="Akku Dynamisch"):
    clock = FailClock()
    control = {"fail": False, "error": RuntimeError("synthetic")}
    original = coordinator.engine.evaluate

    def evaluate(*args, **kwargs):
        if control["fail"]:
            raise control["error"]
        return replace(original(*args, **kwargs), mode=mode)

    writes = []

    async def apply(mode_written, params, current):
        writes.append((clock.t, mode_written))
        error = control.get("apply_error")
        if error is not None and mode_written == "Akku Pause":
            raise error

    coordinator.device.async_apply.side_effect = apply
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    with patch("custom_components.opti_akku.coordinator.time.monotonic", side_effect=clock.mono), \
            patch("custom_components.opti_akku.coordinator.dt_util.utcnow", side_effect=clock.utc), \
            patch.object(coordinator.engine, "evaluate", side_effect=evaluate):
        yield clock, control, writes
    coordinator.device.async_apply.side_effect = None


async def _cycle(coordinator, clock, fail=None, control=None, step=15):
    if fail is not None:
        control["fail"] = fail
    data = await coordinator._async_update_data()
    coordinator.data = data  # As DataUpdateCoordinator does after a refresh.
    clock.t += step
    return data


async def _confirmed(coordinator, clock, control, writes):
    coordinator.write_enabled = True
    data = await _cycle(coordinator, clock, False, control)
    assert writes and writes[-1][1] == data["mode"]
    return data["mode"]


async def test_single_cycle_failure_neither_writes_nor_alarms(coordinator):
    with _failure_harness(coordinator) as (clock, control, writes):
        mode = await _confirmed(coordinator, clock, control, writes)
        assert mode == "Akku Dynamisch"
        writes.clear()
        data = await _cycle(coordinator, clock, True, control)
        assert writes == []
        assert data["decision_id"] == "internal_error"
        assert data["internal_error"]["active"] is False
        assert data["internal_error"]["pause"] == "waiting"
        assert data["reason"] == "Interner Fehler (RuntimeError): Bewertung ausgefallen, letzter Befehl gilt weiter"
        assert "internal" not in coordinator.alerts._active
        assert coordinator._last_error == "Interner Fehler: RuntimeError"
        for _ in range(5):
            data = await _cycle(coordinator, clock, False, control)
        assert coordinator._cycle_fail_first is None and coordinator._failsafe_active is False
        assert coordinator._last_error is None
        data = await _cycle(coordinator, clock, False, control)
        assert data["mode"] == "Akku Dynamisch"
        assert data["internal_error"] is None
        assert all(written == "Akku Dynamisch" for _, written in writes)


async def test_persistent_failure_writes_one_safety_pause_and_alarms(coordinator):
    with _failure_harness(coordinator) as (clock, control, writes):
        await _confirmed(coordinator, clock, control, writes)
        writes.clear()
        first = clock.t
        for _ in range(3):
            data = await _cycle(coordinator, clock, True, control)
        assert writes == [(first + 30, "Akku Pause")]
        assert data["mode"] == "Akku Pause"
        assert data["decision_id"] == "internal_error"
        assert data["internal_error"]["active"] is True
        assert data["internal_error"]["pause"] == "confirmed"
        assert data["command_result_this_update"] == "confirmed"
        assert data["reason"] == "Interner Fehler (RuntimeError): Sicherheits-Pause geschrieben"
        assert "internal" in coordinator.alerts._active
        assert coordinator._applied_mode == "Akku Pause"


async def test_persistent_failure_renews_pause_at_most_every_120_seconds(coordinator):
    with _failure_harness(coordinator) as (clock, control, writes):
        await _confirmed(coordinator, clock, control, writes)
        writes.clear()
        for _ in range(42):  # a bit over 10 minutes
            await _cycle(coordinator, clock, True, control)
        times = [at for at, written in writes]
        assert {written for _, written in writes} == {"Akku Pause"}
        assert len(times) >= 4
        assert all(later - earlier >= 120 for earlier, later in zip(times, times[1:], strict=False))


async def test_failed_safety_pause_retries_bounded_and_reports_write_alarm(coordinator):
    with _failure_harness(coordinator) as (clock, control, writes):
        await _confirmed(coordinator, clock, control, writes)
        writes.clear()
        control["apply_error"] = TimeoutError()
        first = clock.t
        stalled_at = None
        results = []
        for _ in range(30):
            data = await _cycle(coordinator, clock, True, control)
            results.append((clock.t - 15, data["internal_error"]["pause"]))
            if stalled_at is None and data["states"]["binary_sensor.opti_write_stalled"] == "on":
                stalled_at = clock.t - 15
        times = [at - first for at, _ in writes]
        assert times[:5] == [30, 60, 90, 120, 240]
        gaps = [later - earlier for earlier, later in zip(times, times[1:], strict=False)]
        assert gaps[:3] == [30, 30, 30]
        assert all(gap >= 120 for gap in gaps[3:])
        assert {pause for at, pause in results if at - first in times} == {"failed"}
        assert coordinator._last_error.startswith("Schreibvorgang nicht bestätigt")
        assert "write" in coordinator.alerts._active
        assert "internal" in coordinator.alerts._active
        # The last confirmed write was the Dynamic command just before `first`.
        assert stalled_at is not None and stalled_at - (first - 15) > 240


async def test_manual_mode_is_paused_by_failsafe_and_resumed_afterwards(coordinator):
    with _failure_harness(coordinator) as (clock, control, writes):
        await coordinator.async_set_mode("Akku schnell Laden")
        mode = await _confirmed(coordinator, clock, control, writes)
        assert mode == "Akku schnell Laden"
        writes.clear()
        for _ in range(3):
            data = await _cycle(coordinator, clock, True, control)
        assert writes == [(clock.t - 15, "Akku Pause")]
        assert coordinator.manual_mode == "Akku schnell Laden"
        assert data["manual_mode"] == "Akku schnell Laden"
        for _ in range(6):
            data = await _cycle(coordinator, clock, False, control)
        assert data["mode"] == "Akku schnell Laden"
        assert writes[-1][1] == "Akku schnell Laden"


async def test_failsafe_without_write_permission_only_alarms(coordinator):
    with _failure_harness(coordinator) as (clock, control, writes):
        await _cycle(coordinator, clock, False, control)
        for _ in range(4):
            data = await _cycle(coordinator, clock, True, control)
        assert writes == []
        assert data["internal_error"]["pause"] == "not_required"
        assert data["reason"] == "Interner Fehler (RuntimeError): keine Schreibfreigabe, kein Eingriff"
        assert "internal" in coordinator.alerts._active


async def test_failsafe_offline_waits_for_ready_device(coordinator):
    with _failure_harness(coordinator) as (clock, control, writes):
        await _confirmed(coordinator, clock, control, writes)
        writes.clear()
        coordinator.device.async_probe.side_effect = OSError("offline")
        results = []
        for _ in range(18):
            data = await _cycle(coordinator, clock, True, control)
            results.append(data)
        assert writes == []
        assert {data["internal_error"]["pause"] for data in results[2:]} == {"not_possible"}
        assert "connection" in coordinator.alerts._active
        assert results[-1]["states"]["binary_sensor.opti_write_stalled"] == "on"
        coordinator.device.async_probe.side_effect = None
        ready = []
        for _ in range(3):
            data = await _cycle(coordinator, clock, True, control)
            ready.append(data["connection_status"]["write_ready"])
        assert ready.count(True) >= 1
        first_ready = ready.index(True)
        assert len(writes) == 1 and writes[0] == (clock.t - 15 * (3 - first_ready), "Akku Pause")


async def test_observation_failure_keeps_observation_without_writes(hass, entry):
    hass.config_entries.async_update_entry(entry, options={**entry.options, "strategy_enabled": False})
    c = OptiCoordinator(hass, entry, device(), await hass.async_add_executor_job(StrategyEngine))
    await c.async_restore()
    try:
        assert (await c._async_update_data())["mode"] == "Beobachtung"
        c.write_enabled = True  # Guard check only; the UI refuses this combination.
        with patch("custom_components.opti_akku.coordinator.build_inputs", side_effect=RuntimeError("x")), \
                patch.object(c, "_cycle_fail_first", time.monotonic() - 60):
            data = await c._async_update_data()
        assert data["mode"] == "Beobachtung"
        assert data["internal_error"]["active"] is True
        assert data["internal_error"]["pause"] == "not_required"
        c.device.async_apply.assert_not_awaited()
    finally:
        c.write_enabled = False
        await c.async_stop()


async def test_failure_while_stopping_never_writes_from_error_path(coordinator):
    with _failure_harness(coordinator) as (clock, control, writes):
        await _confirmed(coordinator, clock, control, writes)
        writes.clear()
        await _cycle(coordinator, clock, True, control)
        await _cycle(coordinator, clock, True, control)
        original = coordinator.engine.evaluate.side_effect

        def stop_and_fail(*args, **kwargs):
            coordinator._stopping = True
            raise RuntimeError("synthetic")

        coordinator.engine.evaluate.side_effect = stop_and_fail
        data = await _cycle(coordinator, clock)
        coordinator.engine.evaluate.side_effect = original
        assert writes == []
        assert data["internal_error"]["pause"] == "not_required"
        coordinator._stopping = False
        coordinator.write_enabled = False


async def test_holding_phase_keeps_pause_until_60_seconds_without_failure(coordinator):
    with _failure_harness(coordinator) as (clock, control, writes):
        await _confirmed(coordinator, clock, control, writes)
        writes.clear()
        for _ in range(3):
            await _cycle(coordinator, clock, True, control)
        last_failure = clock.t - 15
        data = await _cycle(coordinator, clock, False, control)
        assert data["mode"] == "Akku Pause"
        assert data["reason"] == "Interner Fehler: Pause bis 60 s fehlerfrei"
        assert data["internal_error"]["active"] is True
        while clock.t <= last_failure + 60:
            data = await _cycle(coordinator, clock, False, control)
            assert data["mode"] == "Akku Pause"
        assert {written for _, written in writes} == {"Akku Pause"}
        assert coordinator._failsafe_active is False and coordinator._cycle_fail_first is None
        data = await _cycle(coordinator, clock, False, control)
        assert data["mode"] == "Akku Dynamisch"
        assert writes[-1][1] == "Akku Dynamisch"


async def test_alternating_failures_reach_failsafe_and_only_pause_is_written(coordinator):
    with _failure_harness(coordinator) as (clock, control, writes):
        await _confirmed(coordinator, clock, control, writes)
        writes.clear()
        first = clock.t
        for index in range(40):
            await _cycle(coordinator, clock, index % 2 == 0, control)
        assert coordinator._failsafe_active is True
        assert writes and writes[0] == (first + 30, "Akku Pause")
        assert {written for _, written in writes} == {"Akku Pause"}


def _sma_signed(coordinator, pause_signature_error=None):
    """Fake device with the SMA rule that a pause signature ignores parameters."""

    class SignedDevice(AsyncMock):
        def command_signature(self, mode, params):
            if mode == "Akku Pause" and pause_signature_error is not None:
                raise pause_signature_error
            return (mode,) if mode == "Akku Pause" else (mode, *sorted(params.items()))

    signed = SignedDevice()
    template = coordinator.device
    for name in ("command_execution_basis", "setpoint_readback_capability", "setpoint_readback_limitation"):
        setattr(signed, name, getattr(template, name))
    signed.async_probe.return_value = template.async_probe.return_value
    signed.async_read.return_value = template.async_read.return_value
    signed.last_write = None
    signed.supported_modes = tuple(MODES)
    coordinator.device = signed


async def test_failure_after_write_block_holds_pause_with_bounded_writes(coordinator):
    _sma_signed(coordinator)
    with _failure_harness(coordinator) as (clock, control, writes), \
            patch("custom_components.opti_akku.coordinator.build_command_evidence",
                  side_effect=RuntimeError("report")):
        coordinator.write_enabled = True
        first = clock.t
        for _ in range(42):
            await _cycle(coordinator, clock, False, control)
        before = [(at, written) for at, written in writes if at < first + 30]
        after = [(at, written) for at, written in writes if at >= first + 30]
        assert before == [(first, "Akku Dynamisch")]
        assert after[0] == (first + 30, "Akku Pause")
        assert {written for _, written in after} == {"Akku Pause"}
        times = [at for at, _ in after]
        assert all(later - earlier >= 120 for earlier, later in zip(times, times[1:], strict=False))


async def test_settling_cap_ending_during_the_write_forces_a_fresh_write(coordinator):
    """PR 294 review: the registers follow the write time, not the decision time."""
    cap = {"active": True}

    class SettlingDevice(AsyncMock):
        def command_signature(self, mode, params):
            return (mode, "capped" if cap["active"] else "full")

    _sma_signed(coordinator)
    signed = SettlingDevice()
    signed.configure_mock(**{name: getattr(coordinator.device, name) for name in (
        "command_execution_basis", "setpoint_readback_capability", "setpoint_readback_limitation",
        "async_probe", "async_read", "last_write", "supported_modes")})
    coordinator.device = signed
    with _failure_harness(coordinator) as (clock, control, writes):
        coordinator.write_enabled = True
        await _cycle(coordinator, clock, False, control)
        assert len(writes) == 1
        await _cycle(coordinator, clock, False, control)
        assert len(writes) == 1  # unchanged: no early rewrite

        original = signed.async_apply.side_effect

        async def cap_ends(mode, params, current):
            cap["active"] = False
            return await original(mode, params, current)

        # Force the next write; the cap ends between decision and write.
        coordinator._last_signature = None
        signed.async_apply.side_effect = cap_ends
        await _cycle(coordinator, clock, False, control)
        assert len(writes) == 2
        # The limit drops right away: the command looks like the one decided
        # before the write, but the registers still hold the uncapped values.
        signed.async_apply.side_effect = original
        cap["active"] = True
        await _cycle(coordinator, clock, False, control)
        assert len(writes) == 3
        await _cycle(coordinator, clock, False, control)
        assert len(writes) == 3


async def test_first_refresh_failure_still_sets_up_with_degraded_data(hass, entry):
    inverter = device()
    with patch("custom_components.opti_akku.async_get_unit"), \
            patch("custom_components.opti_akku.SmaDevice", return_value=inverter), \
            patch("custom_components.opti_akku.engine.StrategyEngine.evaluate",
                  side_effect=RuntimeError("synthetic")):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        coordinator = entry.runtime_data
        assert coordinator.data["decision_id"] == "internal_error"
        registry = er.async_get(hass)
        assert registry.async_get_entity_id("sensor", "opti_akku", f"{entry.entry_id}_diagnostic_connection_status")
        assert coordinator._unsubscribe_watchdog is not None
        inverter.async_apply.assert_not_awaited()
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert coordinator._unsubscribe_watchdog is None


@pytest.mark.parametrize("confirmed", [False, True])
async def test_phased_pending_pause_is_continued_without_counting_failures(coordinator, confirmed):
    class PhasedDevice(AsyncMock):
        PHASED = True

    phased = PhasedDevice()
    template = coordinator.device
    for name in ("command_execution_basis", "setpoint_readback_capability", "setpoint_readback_limitation"):
        setattr(phased, name, getattr(template, name))
    phased.async_probe.return_value = template.async_probe.return_value
    phased.async_read.return_value = template.async_read.return_value
    phased.last_write = None
    phased.supported_modes = ("Akku Pause", "Akku Dynamisch", "Akku nur Laden", "Akku nur Entladen")
    coordinator.device = phased
    with _failure_harness(coordinator) as (clock, control, writes):
        await _confirmed(coordinator, clock, control, writes)
        writes.clear()
        error = PendingCommandError("phase")
        error.confirmed = confirmed
        control["apply_error"] = error
        for _ in range(5):
            data = await _cycle(coordinator, clock, True, control)
        assert [at for at, _ in writes] == [1045, 1060, 1075]
        assert coordinator._failsafe_failed_attempts == 0
        assert data["internal_error"]["pause"] == "pending"
        assert coordinator._command_pending is True
        assert (coordinator._last_apply == 1075) is confirmed
        # A successful cycle in the holding phase reports the open phase.
        data = await _cycle(coordinator, clock, False, control)
        assert data["mode"] == "Akku Pause"
        assert data["internal_error"]["pause"] == "pending"
        control["apply_error"] = None
    coordinator.write_enabled = False


async def test_superseded_safety_pause_is_not_counted_as_failure(coordinator):
    from custom_components.opti_akku.device import StaleCommandError

    with _failure_harness(coordinator) as (clock, control, writes):
        await _confirmed(coordinator, clock, control, writes)
        writes.clear()
        control["apply_error"] = StaleCommandError("superseded")
        for _ in range(4):
            data = await _cycle(coordinator, clock, True, control)
        assert [at for at, _ in writes] == [1045, 1060]
        assert coordinator._failsafe_failed_attempts == 0
        assert data["internal_error"]["pause"] == "waiting"
        assert data["command_result_this_update"] == "superseded"
        assert coordinator._applied_mode is None
        coordinator.write_enabled = False
        data = await _cycle(coordinator, clock, True, control)
        assert data["internal_error"]["pause"] == "not_required"
        control["apply_error"] = None


async def test_failed_write_in_holding_phase_is_reported(coordinator):
    with _failure_harness(coordinator) as (clock, control, writes):
        await _confirmed(coordinator, clock, control, writes)
        for _ in range(3):
            await _cycle(coordinator, clock, True, control)
        coordinator._last_signature = None  # Force the holding phase to write.
        control["apply_error"] = TimeoutError()
        data = await _cycle(coordinator, clock, False, control)
        assert data["mode"] == "Akku Pause"
        assert data["internal_error"]["pause"] == "failed"
        coordinator.device.async_probe.side_effect = OSError("offline")
        data = await _cycle(coordinator, clock, False, control)
        assert data["internal_error"]["pause"] == "waiting"
        coordinator.device.async_probe.side_effect = None
        control["apply_error"] = None


async def test_failsafe_pause_falls_back_to_empty_parameters(coordinator):
    with _failure_harness(coordinator) as (clock, control, writes):
        await _confirmed(coordinator, clock, control, writes)
        expected = coordinator._parameters({})
        real = coordinator._parameters

        def parameters(states):
            if states:
                raise ValueError("old states")
            return real(states)

        coordinator.device.async_apply.reset_mock()
        with patch.object(coordinator, "_parameters", side_effect=parameters):
            for _ in range(3):
                await _cycle(coordinator, clock, True, control)
        pause_calls = [call for call in coordinator.device.async_apply.await_args_list
                       if call.args[0] == "Akku Pause"]
        assert len(pause_calls) == 1
        assert pause_calls[0].args[1] == expected


async def test_broken_alerting_does_not_fail_update(coordinator, caplog):
    with patch.object(coordinator.alerts, "update", side_effect=RuntimeError("alerts")):
        first = await coordinator._async_update_data()
        second = await coordinator._async_update_data()
    assert first["mode"] and second["mode"]
    records = [r for r in caplog.records if "alerts step failed" in r.getMessage()]
    assert len(records) == 1


async def test_degraded_data_is_valid_for_every_entity(hass, entry, caplog):
    inverter = device()
    with patch("custom_components.opti_akku.async_get_unit"), \
            patch("custom_components.opti_akku.SmaDevice", return_value=inverter):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        coordinator = entry.runtime_data
        with patch.object(coordinator.engine, "evaluate", side_effect=RuntimeError("synthetic")):
            caplog.clear()
            await coordinator.async_refresh()
            await hass.async_block_till_done()
        assert coordinator.data["decision_id"] == "internal_error"
        assert not [r for r in caplog.records
                    if r.levelname in ("ERROR", "CRITICAL") and "control cycle failed" not in r.getMessage()]
        registry = er.async_get(hass)
        for item in er.async_entries_for_config_entry(registry, entry.entry_id):
            state = hass.states.get(item.entity_id)
            if state is None:
                continue
            options = state.attributes.get("options")
            if options is not None:
                assert state.state in (*options, "unknown", "unavailable"), item.entity_id
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_evcc_options_change_without_reload_and_drop_the_old_plan(hass, entry, coordinator):
    from custom_components.opti_akku import _async_options_updated

    entry.runtime_data = coordinator
    coordinator.write_enabled = True
    enable_evcc_comparison(hass, entry, url="http://evcc.local:7070")
    with patch.object(hass.config_entries, "async_reload", AsyncMock()) as reload:
        await _async_options_updated(hass, entry)
    reload.assert_not_awaited()
    coordinator.device.async_apply.assert_not_awaited()

    blocked = asyncio.Event()

    async def slow(*args):
        await blocked.wait()
        return json.dumps(evcc_evopt(dt_util.utcnow())).encode()

    with patch("custom_components.opti_akku.coordinator.fetch_evopt", slow):
        await coordinator._async_update_data()
        old = coordinator._evcc_task
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, "evcc_comparison": {"url": "http://evcc2.local:7070"}})
        await coordinator._async_update_data()
        await asyncio.sleep(0)
    assert old.cancelled() and coordinator._evcc_url == "http://evcc2.local:7070"
    assert coordinator._evcc_evopt is None and coordinator._evcc_task is not old


async def test_evcc_result_for_an_old_address_is_discarded(coordinator):
    coordinator._evcc_url = "http://new.local"
    payload = json.dumps(evcc_evopt(dt_util.utcnow())).encode()
    with patch("custom_components.opti_akku.coordinator.fetch_evopt", AsyncMock(return_value=payload)):
        await coordinator._async_fetch_evcc("http://old.local")
    assert coordinator._evcc_evopt is None and coordinator._evcc_fetch_error is None


async def test_switching_the_evcc_comparison_off_drops_plan_and_running_read(coordinator, hass, entry):
    enable_evcc_comparison(hass, entry, url="http://evcc.local:7070")
    blocked = asyncio.Event()

    async def slow(*args):
        await blocked.wait()

    with patch("custom_components.opti_akku.coordinator.fetch_evopt", slow):
        await coordinator._async_update_data()
        running = coordinator._evcc_task
        hass.config_entries.async_update_entry(entry, options={**entry.options, "evcc_comparison": {}})
        data = await coordinator._async_update_data()
        await asyncio.sleep(0)
    assert data["attributes"][EVCC_KEY]["status"] == "not_configured"
    assert running.cancelled() and coordinator._evcc_url is None and coordinator._evcc_next_fetch is None

async def test_cycle_watchdog_reports_stalled_cycle_without_writing(coordinator):
    coordinator.data = await coordinator._async_update_data()
    coordinator.write_enabled = True
    coordinator.device.async_apply.reset_mock()
    before = coordinator.data
    now = time.monotonic()
    coordinator._cycle_finished_at = None
    coordinator._async_cycle_watchdog()  # Neither started nor any finished cycle.
    assert coordinator.data is before
    coordinator._cycle_finished_at = now - 119
    coordinator._async_cycle_watchdog()
    assert coordinator.data is before
    coordinator._stopping = True
    coordinator._cycle_finished_at = now - 121
    coordinator._async_cycle_watchdog()
    assert coordinator.data is before
    coordinator._stopping = False
    coordinator._async_cycle_watchdog()
    assert coordinator.data["internal_error"]["error_type"] == "cycle_stalled"
    assert coordinator.data["last_error"] == "Interner Fehler: Steuerzyklus ohne Abschluss"
    assert "internal" in coordinator.alerts._active
    coordinator.device.async_apply.assert_not_awaited()
    assert before.get("internal_error") is None
    coordinator.write_enabled = False


async def test_cycle_watchdog_timer_is_removed_on_stop(coordinator):
    coordinator.async_start_watchdog()
    coordinator.async_start_watchdog()
    assert coordinator._unsubscribe_watchdog is not None
    await coordinator.async_stop()
    assert coordinator._unsubscribe_watchdog is None


async def test_cancellation_from_cycle_body_is_not_swallowed(coordinator):
    with patch.object(coordinator, "_async_cycle_body", AsyncMock(side_effect=asyncio.CancelledError)):
        with pytest.raises(asyncio.CancelledError):
            await coordinator._async_update_data()
    assert coordinator._cycle_fail_first is None


async def test_unbuildable_degraded_data_raises_update_failed(coordinator):
    from homeassistant.helpers.update_coordinator import UpdateFailed

    with patch.object(coordinator.engine, "evaluate", side_effect=RuntimeError("x")), \
            patch.object(coordinator, "_write_stalled", side_effect=ValueError("broken")):
        with pytest.raises(UpdateFailed):
            await coordinator._async_update_data()


# Review follow-ups for C2: the write decision follows the current control
# state, and holding phase and error path share one throttle per incident.


async def test_failsafe_decision_ignores_stale_observation_display(coordinator):
    with _failure_harness(coordinator) as (clock, control, writes), \
            patch("custom_components.opti_akku.coordinator.build_command_evidence",
                  side_effect=RuntimeError("report")):
        coordinator.data = {"mode": "Beobachtung", "states": {}}
        coordinator.manual_mode = "Akku schnell Laden"
        coordinator.write_enabled = True
        first = clock.t
        for _ in range(3):
            data = await _cycle(coordinator, clock, False, control)
        assert writes == [(first, "Akku schnell Laden"), (first + 30, "Akku Pause")]
        assert data["mode"] == "Akku Pause"
        assert data["internal_error"]["pause"] == "confirmed"


async def test_holding_phase_and_error_path_share_pause_throttle(coordinator):
    with _failure_harness(coordinator) as (clock, control, writes), \
            patch("custom_components.opti_akku.coordinator.build_command_evidence",
                  side_effect=RuntimeError("report")):
        coordinator.write_enabled = True
        control["apply_error"] = TimeoutError()
        first = clock.t
        for _ in range(30):
            await _cycle(coordinator, clock, False, control)
        pauses = [at - first for at, written in writes if written == "Akku Pause"]
        assert pauses[:5] == [30, 60, 90, 120, 240]
        gaps = [later - earlier for earlier, later in zip(pauses, pauses[1:], strict=False)]
        assert all(gap >= 120 for gap in gaps[3:])
        assert coordinator._failsafe_failed_attempts >= 4


async def test_open_phase_continues_despite_earlier_failed_pause_attempts(coordinator):
    class PhasedDevice(AsyncMock):
        PHASED = True

    phased = PhasedDevice()
    template = coordinator.device
    for name in ("command_execution_basis", "setpoint_readback_capability", "setpoint_readback_limitation"):
        setattr(phased, name, getattr(template, name))
    phased.async_probe.return_value = template.async_probe.return_value
    phased.async_read.return_value = template.async_read.return_value
    phased.last_write = None
    phased.supported_modes = ("Akku Pause", "Akku Dynamisch", "Akku nur Laden", "Akku nur Entladen")
    coordinator.device = phased
    with _failure_harness(coordinator) as (clock, control, writes):
        await _confirmed(coordinator, clock, control, writes)
        writes.clear()
        control["apply_error"] = TimeoutError()
        while coordinator._failsafe_failed_attempts < 4:
            await _cycle(coordinator, clock, True, control)
        control["apply_error"] = PendingCommandError("phase")
        resumed = clock.t + 120 - 15  # The fourth failure throttles for 120 s.
        while clock.t <= resumed + 15:
            await _cycle(coordinator, clock, True, control)
        attempts = [at for at, _ in writes]
        assert attempts[-2:] == [resumed, resumed + 15]
        control["apply_error"] = None
    coordinator.write_enabled = False


async def test_failing_pause_signature_keeps_confirmed_pause(coordinator):
    _sma_signed(coordinator, pause_signature_error=RuntimeError("signature"))
    with _failure_harness(coordinator) as (clock, control, writes):
        await _confirmed(coordinator, clock, control, writes)
        writes.clear()
        first = clock.t
        for _ in range(4):
            data = await _cycle(coordinator, clock, True, control)
        assert writes == [(first + 30, "Akku Pause")]
        assert coordinator._applied_mode == "Akku Pause"
        assert data["internal_error"]["pause"] == "confirmed"
        assert "internal" in coordinator.alerts._active


@pytest.mark.parametrize("was_enabled", [False, True])
async def test_enabling_writes_during_incident_retries_pause_at_once(coordinator, was_enabled):
    with _failure_harness(coordinator) as (clock, control, writes):
        await _confirmed(coordinator, clock, control, writes)
        control["apply_error"] = TimeoutError()
        while coordinator._failsafe_failed_attempts < 4:
            await _cycle(coordinator, clock, True, control)
        writes.clear()
        coordinator.write_enabled = was_enabled
        with patch.object(coordinator, "async_refresh", AsyncMock()):
            await coordinator.async_set_write_enabled(True)
        await _cycle(coordinator, clock, True, control)
        # Only the off -> on transition resets the incident throttle.
        assert [written for _, written in writes] == ([] if was_enabled else ["Akku Pause"])
        control["apply_error"] = None
    coordinator.write_enabled = False

# C11: manual SoC blocks belong to one manual session; the reason names the
# limit and the release threshold; min/max SoC are enabled for new entries.


async def _manual_cycle(coordinator, soc):
    coordinator.device.async_read.return_value["sensor.opti_soc"] = soc
    return await coordinator._async_update_data()


async def test_charge_block_is_reset_when_returning_to_strategy(coordinator):
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    await coordinator.async_set_mode("Akku schnell Laden")
    data = await _manual_cycle(coordinator, 95)
    assert data["mode"] == "Akku Pause"
    assert coordinator._manual_charge_blocked is True
    await coordinator.async_set_mode("Strategie")
    assert coordinator._manual_charge_blocked is False
    coordinator.device.async_read.return_value["sensor.opti_soc"] = 93
    await coordinator.async_set_mode("Akku schnell Laden")
    data = await coordinator._async_update_data()
    assert data["mode"] == "Akku schnell Laden"
    assert data["reason"] == "Manuelle Auswahl"


async def test_same_manual_mode_selected_again_keeps_charge_block(coordinator):
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    await coordinator.async_set_mode("Akku schnell Laden")
    await _manual_cycle(coordinator, 95)
    coordinator.device.async_read.return_value["sensor.opti_soc"] = 93
    await coordinator.async_set_mode("Akku schnell Laden")
    data = await coordinator._async_update_data()
    assert coordinator._manual_charge_blocked is True
    assert data["mode"] == "Akku Pause"


async def test_switching_between_manual_modes_resets_charge_block(coordinator):
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    await coordinator.async_set_mode("Akku schnell Laden")
    await _manual_cycle(coordinator, 95)
    coordinator.device.async_read.return_value["sensor.opti_soc"] = 93
    await coordinator.async_set_mode("Akku 0.2C Laden")
    assert coordinator._manual_charge_blocked is False
    data = await coordinator._async_update_data()
    assert data["mode"] == "Akku 0.2C Laden"


async def test_observation_selection_resets_soc_blocks(hass, entry):
    hass.config_entries.async_update_entry(entry, options={**entry.options, "strategy_enabled": False})
    c = OptiCoordinator(hass, entry, device(), await hass.async_add_executor_job(StrategyEngine))
    await c.async_restore()
    try:
        c.settings["input_boolean.akku_opti_automatik"] = True
        await c.async_set_mode("Akku schnell Laden")
        await _manual_cycle(c, 95)
        assert c._manual_charge_blocked is True
        await c.async_set_mode("Beobachtung")
        assert c.manual_mode is None
        assert c._manual_charge_blocked is False
    finally:
        await c.async_stop()


async def test_raised_max_soc_releases_charge_block(coordinator):
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    await coordinator.async_set_mode("Akku schnell Laden")
    await _manual_cycle(coordinator, 95)
    coordinator.device.async_read.return_value["sensor.opti_soc"] = 96
    await coordinator.async_set_setting("input_number.maxsoc", 97)
    data = await coordinator._async_update_data()
    assert data["mode"] == "Akku schnell Laden"
    assert coordinator._manual_charge_blocked is False


async def test_unchanged_max_soc_or_other_setting_keeps_charge_block(coordinator):
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    await coordinator.async_set_mode("Akku schnell Laden")
    await _manual_cycle(coordinator, 95)
    coordinator.device.async_read.return_value["sensor.opti_soc"] = 93
    await coordinator.async_set_setting("input_number.maxsoc", 95)
    assert coordinator._manual_charge_blocked is True
    await coordinator.async_set_setting("input_number.ladepreis", 0.31)
    assert coordinator._manual_charge_blocked is True
    assert coordinator.data["mode"] == "Akku Pause"


@pytest.mark.parametrize("changed", [True, False])
async def test_apply_settings_resets_charge_block_only_on_changed_limits(coordinator, changed):
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    await coordinator.async_set_mode("Akku schnell Laden")
    await _manual_cycle(coordinator, 95)
    coordinator.device.async_read.return_value["sensor.opti_soc"] = 96
    settings = {"input_number.maxsoc": 97 if changed else 95, "input_number.minsoc": 10,
                "input_number.ladepreis": 0.31}
    # Check the reset itself; the refresh inside then derives the flag anew.
    with patch.object(coordinator, "async_refresh", AsyncMock()):
        await coordinator.async_apply_settings(settings, "wizard-1")
    assert coordinator._manual_charge_blocked is (not changed)


async def test_discharge_block_mirrors_strategy_return_and_lowered_min_soc(coordinator):
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    await coordinator.async_set_mode("Akku schnell Entladen")
    data = await _manual_cycle(coordinator, 10)
    assert data["mode"] == "Akku Pause"
    assert coordinator._manual_discharge_blocked is True
    await coordinator.async_set_mode("Strategie")
    assert coordinator._manual_discharge_blocked is False
    coordinator.device.async_read.return_value["sensor.opti_soc"] = 12
    await coordinator.async_set_mode("Akku schnell Entladen")
    data = await coordinator._async_update_data()
    assert data["mode"] == "Akku schnell Entladen"
    # Mirror of a raised Max-SoC: block at 10, lower Min-SoC to 8 at SoC 9.
    data = await _manual_cycle(coordinator, 10)
    assert coordinator._manual_discharge_blocked is True
    coordinator.device.async_read.return_value["sensor.opti_soc"] = 9
    await coordinator.async_set_setting("input_number.minsoc", 8)
    data = await coordinator._async_update_data()
    assert data["mode"] == "Akku schnell Entladen"


async def test_restore_ignores_stored_soc_blocks_and_does_not_store_them(hass, entry):
    c = OptiCoordinator(hass, entry, device(), await hass.async_add_executor_job(StrategyEngine))
    stored = {"manual_charge_blocked": True, "manual_discharge_blocked": True}
    try:
        with patch.object(c._store, "async_load", AsyncMock(return_value=stored)):
            await c.async_restore()
        assert c._manual_charge_blocked is False
        assert c._manual_discharge_blocked is False
        data = c._stored_data()
        assert "manual_charge_blocked" not in data
        assert "manual_discharge_blocked" not in data
    finally:
        await c.async_stop()


@pytest.mark.parametrize("minimum,soc,requested,expected", [
    (10, 95, "Akku schnell Laden", "Max-SoC 95 % sperrt Ladung (frei ab 92 %)"),
    (10, 10, "Akku schnell Entladen", "Min-SoC 10 % sperrt Entladung (frei ab 13 %)"),
    (91, 95, "Akku schnell Laden", "Max-SoC 95 % sperrt Ladung (frei ab 93 %)"),
    # Release 93.502 % is shown rounded up, never as an earlier release.
    (92.004, 92, "Akku schnell Entladen", "Min-SoC 92 % sperrt Entladung (frei ab 93.51 %)"),
])
async def test_soc_block_reason_names_limit_and_release(coordinator, minimum, soc, requested, expected):
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.settings["input_number.minsoc"] = minimum
    await coordinator.async_set_mode(requested)
    data = await _manual_cycle(coordinator, soc)
    assert data["mode"] == "Akku Pause"
    assert data["reason"] == expected
    # The reason does not follow the SoC inside the hysteresis band.
    if requested == "Akku schnell Laden":
        assert (await _manual_cycle(coordinator, soc - 1))["reason"] == expected


@pytest.mark.parametrize("value,rounding,expected", [
    (95.004, math.ceil, "95.01"), (96.996, math.floor, "96.99"), (13.1, math.ceil, "13.1"),
    (95, math.ceil, "95"), (99.999, round, "100"), (1.23457e-05, round, "0"),
])
def test_percent_rounds_release_thresholds_conservatively(value, rounding, expected):
    assert _percent(value, rounding) == expected


@pytest.mark.parametrize("minimum,maximum", [(100, 100), (99.5, 99.5), (99.999, 99.999), (1.23457e-05, 1.23457e-05), (94.5, 99.5), (0.5, 99.5)])
async def test_all_manual_block_reasons_fit_a_state(coordinator, minimum, maximum):
    coordinator._online = True
    coordinator.manual_mode = "Akku Dynamisch"
    coordinator.settings.update({
        "input_boolean.akku_opti_automatik": True,
        "input_number.minsoc": minimum, "input_number.maxsoc": maximum,
        "input_number.opti_zellspannung_reserve_v": 3.0,
        "input_boolean.opti_ev_akku_pause": True,
    })
    coordinator._manual_charge_blocked = coordinator._manual_discharge_blocked = True
    states = {"sensor.opti_soc": maximum, "sensor.opti_battery_capacity_kwh": 12.8,
              "sensor.opti_house_consumption_w": 500, "sensor.opti_battery_power_w": 0,
              "sensor.opti_battery_temp": 52, "binary_sensor.opti_ev_schnellladung": "on"}
    mode, reason = coordinator._safe_mode("Akku Dynamisch", states, {})
    assert mode == "Akku Pause"
    # Both SoC blocks can only hold together when Min equals Max.
    assert reason.count(";") == (4 if minimum == maximum else 3)
    assert len(reason) <= 255


async def test_manual_limits_detail_only_in_manual_mode(coordinator):
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    data = await _manual_cycle(coordinator, 95)
    assert "manual_limits" not in data["reason_details"]
    await coordinator.async_set_mode("Akku schnell Laden")
    data = await _manual_cycle(coordinator, 95)
    assert data["reason_details"]["manual_limits"] == {
        "minsoc": 10.0, "maxsoc": 95.0, "hysteresis": 3.0,
        "charge_blocked": True, "discharge_blocked": False,
    }


async def _setup_with_registry(hass, entry, prepare=None):
    registry = er.async_get(hass)
    if prepare is not None:
        prepare(registry)
    inverter = device()
    with patch("custom_components.opti_akku.async_get_unit"), \
            patch("custom_components.opti_akku.SmaDevice", return_value=inverter):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return registry, inverter


def _number_entry(registry, entry, key):
    entity_id = registry.async_get_entity_id("number", "opti_akku", f"{entry.entry_id}_input_number.{key}")
    return registry.async_get(entity_id)


async def test_new_installation_enables_only_min_and_max_soc_numbers(hass, entry):
    registry, _inverter = await _setup_with_registry(hass, entry)
    try:
        assert _number_entry(registry, entry, "minsoc").disabled_by is None
        assert _number_entry(registry, entry, "maxsoc").disabled_by is None
        assert _number_entry(registry, entry, "ladepreis").disabled_by is er.RegistryEntryDisabler.INTEGRATION
    finally:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.parametrize("disabler", [er.RegistryEntryDisabler.INTEGRATION, er.RegistryEntryDisabler.USER])
async def test_existing_disabled_max_soc_entry_is_not_enabled_or_reloaded(hass, entry, disabler):
    def prepare(registry):
        registry.async_get_or_create(
            "number", "opti_akku", f"{entry.entry_id}_input_number.maxsoc",
            config_entry=entry, disabled_by=disabler,
        )

    with patch.object(hass.config_entries, "async_schedule_reload") as scheduled:
        registry, _inverter = await _setup_with_registry(hass, entry, prepare)
        try:
            assert _number_entry(registry, entry, "maxsoc").disabled_by is disabler
            scheduled.assert_not_called()
        finally:
            assert await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()

# C14: a renewal of the confirmed mode is not cancelled by pure information
# updates (forecasts, price series, cell spread, Tibber cache). Hard causes
# still cancel at once.

SOFT_UNITS = {
    "forecast_today": ("5.1", "5.0", "kWh"),
    "forecast_tomorrow": ("5.1", "5.0", "kWh"),
    "forecast_remaining": ("5.1", "5.0", "kWh"),
    "price_series": ("0.30", "0.31", "series"),
    "cell_spread": ("0.010", "0.012", "V"),
}


def _price_series_attributes(price):
    from tests.test_price_sources import dated_prices

    today = dt_util.now().date()
    return {"unit_of_measurement": "EUR/kWh",
            "today": dated_prices(today, timezone=dt_util.DEFAULT_TIME_ZONE, price=price),
            "tomorrow": dated_prices(today + timedelta(days=1), timezone=dt_util.DEFAULT_TIME_ZONE, price=price)}


def _set_source(hass, entity_id, state, unit):
    # A valid price series has a numeric state and dated intervals; an update
    # changes both the state and the interval prices.
    attributes = (_price_series_attributes(float(state)) if unit == "series"
                  else {"unit_of_measurement": unit} if unit else {})
    hass.states.async_set(entity_id, state, attributes)


async def _confirm_first_command(coordinator, hass, entry, sources, initial):
    hass.config_entries.async_update_entry(entry, options={**entry.options, "sources": sources})
    for entity_id, (state, unit) in initial.items():
        _set_source(hass, entity_id, state, unit)
    coordinator.async_listen_sources()
    coordinator.write_enabled = True
    data = await coordinator._async_update_data()
    assert data["command_result_this_update"] == "confirmed"
    assert coordinator._applied_mode is not None
    # Every configured source is valid; otherwise the guard proves nothing.
    assert not set(sources) & set(data["source_errors"]), data["source_errors"]
    # Make the next cycle due with the same mode: a renewal.
    coordinator._last_signature = None
    return coordinator._applied_mode


async def _observe_renewal(coordinator, change):
    observed = []

    async def apply(mode, params, current):
        observed.append(("mode", mode))
        observed.append(current())
        await change()
        await asyncio.sleep(0)
        observed.append(current())

    coordinator.device.async_apply.side_effect = apply
    data = await coordinator._async_update_data()
    coordinator.device.async_apply.side_effect = None
    return observed, data


async def _release_renewal_test(coordinator):
    coordinator.write_enabled = False
    await coordinator.async_stop()
    coordinator._unsubscribe()


async def test_renewal_finishes_when_forecast_changes_during_write(coordinator, hass, entry):
    mode = await _confirm_first_command(
        coordinator, hass, entry, {"forecast_remaining": "sensor.fc"}, {"sensor.fc": ("5.1", "kWh")}
    )

    async def change():
        _set_source(hass, "sensor.fc", "5.0", "kWh")

    observed, data = await _observe_renewal(coordinator, change)
    signature = coordinator._last_signature
    applied = coordinator._applied_mode
    await _release_renewal_test(coordinator)
    assert observed == [("mode", mode), True, True]
    assert data["command_result_this_update"] == "confirmed"
    assert applied == mode
    assert signature is not None


@pytest.mark.parametrize("previous", [None, "other"])
async def test_mode_change_is_cancelled_when_forecast_changes_during_write(coordinator, hass, entry, previous):
    mode = await _confirm_first_command(
        coordinator, hass, entry, {"forecast_remaining": "sensor.fc"}, {"sensor.fc": ("5.1", "kWh")}
    )
    other = "Akku Dynamisch" if mode != "Akku Dynamisch" else "Akku Pause"
    coordinator._applied_mode = None if previous is None else other

    async def change():
        _set_source(hass, "sensor.fc", "5.0", "kWh")

    observed, data = await _observe_renewal(coordinator, change)
    await _release_renewal_test(coordinator)
    assert observed == [("mode", mode), True, False]


async def test_renewal_is_cancelled_when_forecast_becomes_unavailable(coordinator, hass, entry):
    await _confirm_first_command(
        coordinator, hass, entry, {"forecast_remaining": "sensor.fc"}, {"sensor.fc": ("5.1", "kWh")}
    )
    revision = coordinator._revision

    async def change():
        _set_source(hass, "sensor.fc", "unavailable", "kWh")

    observed, _data = await _observe_renewal(coordinator, change)
    hard = coordinator._revision - revision
    await _release_renewal_test(coordinator)
    assert observed[1:] == [True, False]
    assert hard >= 1


async def test_renewal_is_cancelled_when_current_price_changes(coordinator, hass, entry):
    await _confirm_first_command(
        coordinator, hass, entry, {"price_current": "sensor.price"}, {"sensor.price": ("0.25", "EUR/kWh")}
    )

    async def change():
        _set_source(hass, "sensor.price", "0.26", "EUR/kWh")

    observed, _data = await _observe_renewal(coordinator, change)
    await _release_renewal_test(coordinator)
    assert observed[1:] == [True, False]


async def test_renewal_is_cancelled_when_entity_is_current_price_and_series(coordinator, hass, entry):
    await _confirm_first_command(
        coordinator, hass, entry,
        {"price_current": "sensor.price", "price_series": "sensor.price"},
        {"sensor.price": ("0.25", "series")},
    )

    async def change():
        _set_source(hass, "sensor.price", "0.26", "series")

    observed, _data = await _observe_renewal(coordinator, change)
    await _release_renewal_test(coordinator)
    assert observed[1:] == [True, False]


@pytest.mark.parametrize("key", sorted(SOFT_UNITS))
async def test_renewal_ignores_valid_update_of_every_soft_source(coordinator, hass, entry, key):
    before, after, unit = SOFT_UNITS[key]
    await _confirm_first_command(coordinator, hass, entry, {key: "sensor.soft"}, {"sensor.soft": (before, unit)})
    revision, soft = coordinator._revision, coordinator._soft_revision

    async def change():
        _set_source(hass, "sensor.soft", after, unit)

    observed, data = await _observe_renewal(coordinator, change)
    counters = (coordinator._revision - revision, coordinator._soft_revision - soft)
    await _release_renewal_test(coordinator)
    assert key not in data["source_errors"]
    assert observed[1:] == [True, True]
    assert data["command_result_this_update"] == "confirmed"
    assert counters[0] == 0 and counters[1] >= 1


async def test_renewal_ignores_price_series_and_cell_spread_together(coordinator, hass, entry):
    await _confirm_first_command(
        coordinator, hass, entry,
        {"price_series": "sensor.series", "cell_spread": "sensor.spread"},
        {"sensor.series": ("0.30", "series"), "sensor.spread": ("0.010", "V")},
    )

    async def change():
        _set_source(hass, "sensor.series", "0.31", "series")
        _set_source(hass, "sensor.spread", "0.012", "V")

    observed, data = await _observe_renewal(coordinator, change)
    await _release_renewal_test(coordinator)
    assert observed[1:] == [True, True]
    assert data["command_result_this_update"] == "confirmed"


async def test_soft_and_hard_change_together_cancel_renewal(coordinator, hass, entry):
    await _confirm_first_command(
        coordinator, hass, entry,
        {"forecast_remaining": "sensor.fc", "price_current": "sensor.price"},
        {"sensor.fc": ("5.1", "kWh"), "sensor.price": ("0.25", "EUR/kWh")},
    )

    async def change():
        _set_source(hass, "sensor.fc", "5.0", "kWh")
        _set_source(hass, "sensor.price", "0.26", "EUR/kWh")

    observed, _data = await _observe_renewal(coordinator, change)
    await _release_renewal_test(coordinator)
    assert observed[1:] == [True, False]


@pytest.mark.parametrize("cause", ["mode", "write_off", "stop", "options"])
async def test_renewal_is_cancelled_by_operator_causes(coordinator, hass, entry, cause):
    await _confirm_first_command(
        coordinator, hass, entry, {"forecast_remaining": "sensor.fc"}, {"sensor.fc": ("5.1", "kWh")}
    )
    tasks = []

    async def change():
        if cause == "mode":
            tasks.append(asyncio.create_task(coordinator.async_set_mode("Akku Pause")))
        elif cause == "write_off":
            coordinator.write_enabled = False
        elif cause == "stop":
            coordinator._stopping = True
        else:
            hass.config_entries.async_update_entry(
                entry, options={**entry.options, "notification_service": "notify.other"}
            )

    observed, _data = await _observe_renewal(coordinator, change)
    for task in tasks:
        await task
    coordinator._stopping = False
    await _release_renewal_test(coordinator)
    assert observed[1:] == [True, False]


async def test_valid_forecast_change_raises_soft_counter_and_invalid_one_hard_counter(coordinator, hass, entry):
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "sources": {"forecast_remaining": "sensor.fc"}}
    )
    _set_source(hass, "sensor.fc", "5.1", "kWh")
    coordinator.async_listen_sources()
    revision, soft = coordinator._revision, coordinator._soft_revision
    _set_source(hass, "sensor.fc", "5.0", "kWh")
    await hass.async_block_till_done()
    valid = (coordinator._revision - revision, coordinator._soft_revision - soft)
    for state in ("unavailable", "unknown", "invalid"):
        _set_source(hass, "sensor.fc", state, "kWh")
        await hass.async_block_till_done()
    invalid = (coordinator._revision - revision, coordinator._soft_revision - soft)
    await _release_renewal_test(coordinator)
    assert valid == (0, 1)
    assert invalid == (3, 1)


async def test_soft_change_during_cycle_suppresses_helper_updates(coordinator, hass, entry):
    key = "input_number.ladepreis"
    original = coordinator.engine.evaluate
    bump = {"soft": True}

    def evaluate(*args, **kwargs):
        result = replace(original(*args, **kwargs), helper_updates={key: 0.31})
        if bump["soft"]:
            coordinator._soft_revision += 1
        return result

    before = coordinator.settings[key]
    with patch.object(coordinator.engine, "evaluate", side_effect=evaluate):
        await coordinator._async_update_data()
        suppressed = coordinator.settings[key]
        bump["soft"] = False
        await coordinator._async_update_data()
        taken = coordinator.settings[key]
    assert before != 0.31
    assert suppressed == before
    assert taken == 0.31


async def test_phased_device_renewal_is_cancelled_by_forecast_change(coordinator, hass, entry):
    class PhasedDevice(AsyncMock):
        PHASED = True

    phased = PhasedDevice()
    template = coordinator.device
    for name in ("command_execution_basis", "setpoint_readback_capability", "setpoint_readback_limitation"):
        setattr(phased, name, getattr(template, name))
    phased.async_probe.return_value = template.async_probe.return_value
    phased.async_read.return_value = template.async_read.return_value
    phased.last_write = None
    phased.supported_modes = ("Akku Pause", "Akku Dynamisch", "Akku nur Laden", "Akku nur Entladen")
    coordinator.device = phased
    await _confirm_first_command(
        coordinator, hass, entry, {"forecast_remaining": "sensor.fc"}, {"sensor.fc": ("5.1", "kWh")}
    )

    async def change():
        _set_source(hass, "sensor.fc", "5.0", "kWh")

    observed, _data = await _observe_renewal(coordinator, change)
    await _release_renewal_test(coordinator)
    assert observed[1:] == [True, False]

BATTERY_MODEL_OPTIONS = {
    "enabled": True,
    "battery_price_eur": 6000,
    "degradation_percent": 20,
    "cycles": 6000,
    "usable_capacity_kwh": 12.8,
    "charge_efficiency_percent": 95,
    "discharge_efficiency_percent": 95,
    "margin_ct": 1,
}


@pytest.mark.parametrize(
    ("arbitrage", "expected"),
    [
        (None, "default"),
        (BATTERY_MODEL_OPTIONS, "configured"),
        ({**BATTERY_MODEL_OPTIONS, "cycles": 0}, "invalid"),
    ],
)
async def test_battery_model_is_published_each_cycle(coordinator, hass, entry, arbitrage, expected):
    options = {key: value for key, value in entry.options.items() if key != "arbitrage_estimate"}
    if arbitrage is not None:
        options["arbitrage_estimate"] = arbitrage
    hass.config_entries.async_update_entry(entry, options=options)
    data = await coordinator._async_update_data()
    assert data["states"]["sensor.opti_battery_model"] == expected
    attrs = data["attributes"]["sensor.opti_battery_model"]
    assert attrs["source"] == expected
    assert attrs["discharge_efficiency"] == (0.95 if expected == "configured" else 0.9)
    assert coordinator._metadata["sensor.opti_battery_model"]["name"].startswith("Akkumodell")
    if expected == "invalid":
        assert data["arbitrage_estimate"]["status"] == "invalid"
        assert data["last_error"] is None


async def test_plan_shadow_gets_the_battery_model_unless_wear_is_set(coordinator, hass, entry):
    enable_plan_shadow(hass, entry)
    captured = []

    def fake_evaluate(self, now, timezone, inputs):
        captured.append(inputs)
        return {"status": "data_missing", "observation_only": True, "controls_battery": False}

    with patch("custom_components.opti_akku.coordinator.PlannerShadow.evaluate", fake_evaluate):
        await coordinator._async_update_data()
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, "arbitrage_estimate": BATTERY_MODEL_OPTIONS})
        await coordinator._async_update_data()
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, "planner": {"wear_ct_kwh": 5}})
        await coordinator._async_update_data()
    default, configured, explicit = captured
    assert (default.eta_charge, default.eta_discharge) == (0.9, 0.9)
    assert default.wear_ct_kwh == pytest.approx(3.0 / 0.9)
    assert (configured.eta_charge, configured.eta_discharge) == (0.95, 0.95)
    assert configured.wear_ct_kwh == pytest.approx(2 * 0.78125 / 0.95)
    assert explicit.wear_ct_kwh == 5


async def test_peak_rank_assumptions_include_the_model_discharge_efficiency(coordinator, hass, entry):
    await coordinator._async_update_data()
    assert coordinator._stored_data()["peak_rank"]["assumptions"][0] == 0.9
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "arbitrage_estimate": BATTERY_MODEL_OPTIONS})
    await coordinator._async_update_data()
    assert coordinator._stored_data()["peak_rank"]["assumptions"][0] == 0.95


async def test_peak_rank_totals_survive_a_restart_with_the_model_assumption(coordinator, hass, entry):
    from custom_components.opti_akku.peak_rank import PeakRankShadow

    await coordinator._async_update_data()
    saved = coordinator._stored_data()["peak_rank"]
    restored = PeakRankShadow()
    restored.restore(saved)
    assert restored.data["assumptions"] == saved["assumptions"]


async def test_negative_price_hold_assumptions_include_the_model_charge_efficiency(coordinator, hass, entry):
    await coordinator._async_update_data()
    assert coordinator._stored_data()["negative_price_hold"]["assumptions"][0] == 0.9
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "arbitrage_estimate": BATTERY_MODEL_OPTIONS})
    await coordinator._async_update_data()
    assert coordinator._stored_data()["negative_price_hold"]["assumptions"][0] == 0.95


async def test_reserve_plan_reports_precharge_economics_with_the_cycle_model(coordinator, hass, entry):
    data = await coordinator._async_update_data()
    assert data["reserve_plan"]["precharge"]["model_source"] == "default"
    assert data["reserve_plan"]["precharge"]["compares"] == "economic_criterion_only"
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "arbitrage_estimate": {**BATTERY_MODEL_OPTIONS, "cycles": 0}})
    data = await coordinator._async_update_data()
    assert data["reserve_plan"]["precharge"]["model_source"] == "invalid"


@pytest.mark.parametrize(("arbitrage", "expected"), [
    (None, [0.9, 0.9, 1.5, 0.0, True]),
    (BATTERY_MODEL_OPTIONS, [0.95, 0.95, 0.78125, 1.0, True]),
    ({**BATTERY_MODEL_OPTIONS, "cycles": 0}, [0.9, 0.9, 1.5, 0.0, False]),
])
async def test_peak_rank_assumptions_cover_the_precharge_economics(coordinator, hass, entry, arbitrage, expected):
    options = {key: value for key, value in entry.options.items() if key != "arbitrage_estimate"}
    if arbitrage is not None:
        options["arbitrage_estimate"] = arbitrage
    hass.config_entries.async_update_entry(entry, options=options)
    await coordinator._async_update_data()
    assumptions = coordinator._stored_data()["peak_rank"]["assumptions"]
    assert assumptions[:5] == expected  # exact: unchanged defaults must not reset
    assert assumptions[4] is expected[4]


async def test_reload_handover_keeps_manual_soc_blocks_of_the_session(hass, entry):
    """A handed-over manual session keeps its SoC hysteresis; without one it restarts."""
    engine = await hass.async_add_executor_job(StrategyEngine)
    old = OptiCoordinator(hass, entry, device(), engine)
    await old.async_restore()
    old.manual_mode = "Akku nur Laden"
    old._manual_charge_blocked = True
    handover = {**old.reload_handover(), "at": time.monotonic()}
    assert handover["manual_charge_blocked"] is True
    new = OptiCoordinator(hass, entry, device(), engine)
    await new.async_restore(handover)
    assert new.manual_mode == "Akku nur Laden"
    assert new._manual_charge_blocked is True
    assert new._manual_discharge_blocked is False
    strategy = OptiCoordinator(hass, entry, device(), engine)
    await strategy.async_restore({**handover, "manual_mode": None})
    assert strategy._manual_charge_blocked is False
    await old.async_stop()
    await new.async_stop()
    await strategy.async_stop()


async def test_reload_handover_drops_soc_blocks_when_limits_changed(hass, entry):
    """Changed minsoc/maxsoc end the hysteresis, as a change while running does."""
    engine = await hass.async_add_executor_job(StrategyEngine)
    old = OptiCoordinator(hass, entry, device(), engine)
    await old.async_restore()
    old.manual_mode = "Akku nur Laden"
    old._manual_charge_blocked = True
    old._manual_discharge_blocked = True
    handover = {**old.reload_handover(), "at": time.monotonic()}
    new = OptiCoordinator(hass, entry, device(), engine)
    await new.async_restore({**handover, "maxsoc": handover["maxsoc"] - 2})
    assert new.manual_mode == "Akku nur Laden"
    assert new._manual_charge_blocked is False and new._manual_discharge_blocked is False
    legacy = OptiCoordinator(hass, entry, device(), engine)
    await legacy.async_restore({k: v for k, v in handover.items() if k not in ("minsoc", "maxsoc")})
    assert legacy._manual_charge_blocked is False
    await old.async_stop()
    await new.async_stop()
    await legacy.async_stop()


@pytest.mark.parametrize("feature", [
    {"peak_rank_control": {"enabled": True}},
    {"arbitrage_estimate": {"enabled": True, "hold_enabled": True}},
])
async def test_price_guard_accepts_the_unchanged_price_of_the_real_engine(coordinator, hass, entry, feature):
    """The engine returns the price as text, the fresh inputs as a number.

    Comparing them raw rejected every write as soon as the peak rank control
    or the discharge protection was switched on (write stall, 11.11.2026).
    """
    hass.states.async_set("sensor.test_price", "0.704", {"unit_of_measurement": "EUR/kWh"})
    hass.config_entries.async_update_entry(entry, options={
        **entry.options, "price_unit": "EUR/kWh", **feature,
        "sources": {**entry.options.get("sources", {}), "price_current": "sensor.test_price"}})
    coordinator.write_enabled = True
    observed = []

    async def apply(mode, params, current):
        observed.append(current())
        hass.states.async_set("sensor.test_price", "0.72", {"unit_of_measurement": "EUR/kWh"})
        observed.append(current())

    coordinator.device.async_apply.side_effect = apply
    await coordinator._async_update_data()
    coordinator.device.async_apply.side_effect = None
    coordinator.device.async_apply.assert_awaited_once()
    assert observed == [True, False]


def standby_evaluation(mode="Akku Dynamisch", soc=3):
    from custom_components.opti_akku.engine import Evaluation

    return Evaluation(
        {**active_hold_evaluation().states, "sensor.opti_soc": soc, "input_number.minsoc": 0,
         "sun.sun": "below_horizon"},
        {}, mode, "ueber Ziel-SoC", {}, decision_id="above_target",
    )


STANDBY_PLAN = {"status": "planned", "at": "2026-11-15T01:00:00+00:00", "kind": "grid_precharge"}


async def run_standby_cycle(coordinator, evaluation, plan=STANDBY_PLAN):
    coordinator.device.async_apply.reset_mock()
    coordinator._last_apply = None
    with (
        patch.object(coordinator.engine, "evaluate", return_value=evaluation),
        patch("custom_components.opti_akku.coordinator.next_grid_charge", return_value=dict(plan)),
    ):
        return await coordinator._async_update_data()


async def test_standby_reserve_holds_the_battery_until_planned_grid_charge(coordinator, hass):
    """#222: an STP SE must not run empty and fall asleep before a planned grid charge."""
    set_peak_rank_control(coordinator, hass, enabled=False)
    coordinator.settings["input_number.minsoc"] = 0
    assert coordinator.settings["input_number.opti_standby_reserve_soc"] == 3
    data = await run_standby_cycle(coordinator, standby_evaluation())
    command, params = coordinator.device.async_apply.await_args.args[:2]
    assert command == data["mode"] == "Akku nur Laden"
    # A discharge lock, never a grid import.
    assert params["min_charge_w"] == 0 and params["min_discharge_w"] == 0
    assert params.get(PV_SURPLUS_ONLY) == 1  # #283: no Huawei grid charge
    assert data["decision_id"] == "standby_reserve"
    assert data["reason"].startswith("Standby-Reserve (3 %, Netzladen ab ")
    assert data["engine_base_mode"] == "Akku Dynamisch"
    assert data["standby_reserve"]["status"] == "holding"
    assert data["standby_reserve"]["controls_battery"] is True


async def test_standby_reserve_without_plan_or_with_zero_setting_keeps_strategy(coordinator, hass):
    set_peak_rank_control(coordinator, hass, enabled=False)
    coordinator.settings["input_number.minsoc"] = 0
    data = await run_standby_cycle(coordinator, standby_evaluation(), {"status": "none"})
    assert coordinator.device.async_apply.await_args.args[0] == data["mode"] == "Akku Dynamisch"
    assert data["standby_reserve"]["status"] == "no_grid_charge_planned"
    coordinator.settings["input_number.opti_standby_reserve_soc"] = 0
    data = await run_standby_cycle(coordinator, standby_evaluation())
    assert data["mode"] == "Akku Dynamisch"
    assert data["standby_reserve"]["status"] == "disabled"


async def test_standby_reserve_recharges_a_drained_battery_despite_minsoc(coordinator, hass):
    """#291: below the reserve a short grid charge keeps the inverter awake."""
    from custom_components.opti_akku.engine import Evaluation

    set_peak_rank_control(coordinator, hass, enabled=False)
    coordinator.settings["input_number.minsoc"] = 10

    def drained(soc, power=3000):
        base = standby_evaluation("Akku nur Laden", soc=soc)
        return Evaluation({**base.states, "input_number.minsoc": 10, "sensor.opti_price_level": "NORMAL",
                           "sensor.opti_charge_power_w": power}, {}, "Akku nur Laden",
                          "MinSOC-Schutz", {}, decision_id="minimum_soc")

    # Without a confirmed command the band above the reserve does not apply (#291 review).
    coordinator.write_enabled = False
    await run_standby_cycle(coordinator, drained(2))
    assert coordinator._standby_charging is False
    coordinator.write_enabled = True
    data = await run_standby_cycle(coordinator, drained(4))
    assert data["mode"] == "Akku nur Laden"

    for soc in (2, 4):  # Starts below the reserve and continues above it.
        data = await run_standby_cycle(coordinator, drained(soc))
        assert coordinator.device.async_apply.await_args.args[0] == data["mode"] == "Akku Netzladen"
        assert data["decision_id"] == "standby_charge"
        assert data["standby_reserve"]["status"] == "charging"
        assert data["standby_reserve"]["controls_battery"] is True
        assert data["engine_base_mode"] == "Akku nur Laden"
    # The strategy's grid charge hysteresis must not see the maintenance charge.
    coordinator.data = data
    evaluated = drained(5)
    with (
        patch.object(coordinator.engine, "evaluate", return_value=evaluated) as evaluate,
        patch("custom_components.opti_akku.coordinator.next_grid_charge", return_value=dict(STANDBY_PLAN)),
    ):
        data = await coordinator._async_update_data()
    assert evaluate.call_args.args[0]["input_select.akkusteuerung_modus"] == "Akku nur Laden"
    assert (data["mode"], data["decision_id"]) == ("Akku nur Laden", "minimum_soc")
    assert coordinator._standby_charging is False
    # A jump past the target ends the charge as well; a protective decision too.
    data = await run_standby_cycle(coordinator, drained(2))
    assert coordinator._standby_charging is True
    data = await run_standby_cycle(coordinator, drained(9))
    assert data["mode"] == "Akku nur Laden"
    await run_standby_cycle(coordinator, drained(2))
    lock = drained(4)
    lock = Evaluation(lock.states, {}, "Akku nur Laden", "Balancing", {}, decision_id="balancing_hold")
    data = await run_standby_cycle(coordinator, lock)
    assert data["decision_id"] == "balancing_hold" and coordinator._standby_charging is False


async def test_standby_charge_band_follows_the_command_in_effect(coordinator, hass):
    """#291 review: write stop, 0 W, a failed write and an unchanged command."""
    from custom_components.opti_akku.engine import Evaluation

    set_peak_rank_control(coordinator, hass, enabled=False)
    coordinator.settings["input_number.minsoc"] = 10

    def drained(soc, power=3000):
        base = standby_evaluation("Akku nur Laden", soc=soc)
        return Evaluation({**base.states, "input_number.minsoc": 10, "sensor.opti_price_level": "NORMAL",
                           "sensor.opti_charge_power_w": power}, {}, "Akku nur Laden",
                          "MinSOC-Schutz", {}, decision_id="minimum_soc")

    await run_standby_cycle(coordinator, drained(2))
    assert coordinator._standby_charging is True
    # Writing stopped and resumed: the command is no longer in effect.
    coordinator.write_enabled = False
    await run_standby_cycle(coordinator, drained(2))
    assert coordinator._standby_charging is False
    coordinator.write_enabled = True
    # A confirmed command of 0 W charges nothing.
    await run_standby_cycle(coordinator, drained(2, power=0))
    assert coordinator._standby_charging is False
    # A failed write ends it.
    await run_standby_cycle(coordinator, drained(2))
    assert coordinator._standby_charging is True
    coordinator.device.async_apply.side_effect = RuntimeError
    await run_standby_cycle(coordinator, drained(2))
    assert coordinator._standby_charging is False
    coordinator.device.async_apply.side_effect = None
    # Confirmed earlier and unchanged: nothing is written, the charge still counts.
    await run_standby_cycle(coordinator, drained(2))
    coordinator._standby_charging = False
    coordinator.device.async_apply.reset_mock()
    with (
        patch.object(coordinator.engine, "evaluate", return_value=drained(2)),
        patch("custom_components.opti_akku.coordinator.next_grid_charge", return_value=dict(STANDBY_PLAN)),
    ):
        await coordinator._async_update_data()
    coordinator.device.async_apply.assert_not_awaited()
    assert coordinator._standby_charging is True
    # Briefly not ready: nothing is written, so the last verdict stays either way.
    not_ready = {"status": "not_ready", "write_ready": False, "elapsed_seconds": 0.0, "good_reads": 0}
    for charging in (True, False):
        coordinator._standby_charging = charging
        coordinator._applied_mode = "Akku Netzladen"
        with patch.object(coordinator._recovery, "update", return_value=dict(not_ready)):
            await run_standby_cycle(coordinator, drained(2, power=2500 if charging else 3000))
        assert coordinator._standby_charging is charging


async def test_standby_reserve_passes_the_fixed_tariff_known_from_midnight(coordinator, hass):
    from types import SimpleNamespace

    now = dt_util.utcnow()
    series = {"today": [1.0] * 24, "tomorrow": [2.0] * 24}
    result = SimpleNamespace(attributes={"sensor.opti_price_series": series})
    assert coordinator._standby_price_series(result, now) is series
    hass.config_entries.async_update_entry(coordinator.entry, options={
        **coordinator.entry.options, "price_provider": "fixed_windows",
        "price_windows": [{"start": "00:00", "end": "06:00", "price": 20.0},
                          {"start": "06:00", "end": "00:00", "price": 30.0}]})
    extended = coordinator._standby_price_series(result, now)
    assert {key: extended[key] for key in series} == series
    assert set(extended["day_after_tomorrow"]) == {20.0, 30.0}


async def test_standby_charge_ignores_a_pv_peak_release(coordinator, hass):
    """#291 review: the released PV charge power must not be drawn from the grid."""
    from custom_components.opti_akku.engine import Evaluation

    set_peak_rank_control(coordinator, hass, enabled=False)
    coordinator.settings["input_number.akkusteuerung_max_ladestaerke"] = 5000
    base = standby_evaluation("Akku nur Laden", soc=2)
    released = Evaluation({**base.states, "sensor.opti_price_level": "NORMAL", "input_number.minsoc": 10, "sensor.opti_battery_capacity_kwh": 10,
                           "sensor.opti_battery_temp": 20, "sensor.opti_forecast_score": 1,
                           "sensor.opti_charge_power_w": 5000}, {}, "Akku nur Laden",
                          "MinSOC-Schutz", {}, decision_id="minimum_soc")
    await run_standby_cycle(coordinator, released)
    command, params = coordinator.device.async_apply.await_args.args[:2]
    assert command == "Akku Netzladen" and params["charge_power_w"] == 4000


async def test_price_change_during_the_write_supersedes_a_standby_charge(coordinator, hass, entry):
    """#291 review: the maintenance charge waits by price level, so a new price needs a new decision."""
    from dataclasses import replace

    set_peak_rank_control(coordinator, hass, enabled=False)
    hass.config_entries.async_update_entry(entry, options={
        **entry.options, "price_unit": "EUR/kWh", "sources": {**entry.options.get("sources", {}), "price_current": "sensor.price"}})
    unit = {"unit_of_measurement": "EUR/kWh"}
    hass.states.async_set("sensor.price", "0.20", unit)
    source = standby_evaluation(soc=2)
    source = replace(source, states={**source.states, "sensor.opti_price_level": "NORMAL",
                                     "sensor.opti_price_current_ct_kwh": "20", "sensor.opti_charge_power_w": 3000})
    observed = []

    async def apply(mode, params, current):
        observed.append((mode, current()))
        hass.states.async_set("sensor.price", "0.45", unit)
        await asyncio.sleep(0)
        observed.append((mode, current()))

    coordinator.device.async_apply.side_effect = apply
    await run_standby_cycle(coordinator, source)
    coordinator.device.async_apply.side_effect = None
    assert observed == [("Akku Netzladen", True), ("Akku Netzladen", False)]


async def test_standby_reserve_failure_keeps_the_strategy_decision(coordinator, hass):
    set_peak_rank_control(coordinator, hass, enabled=False)
    coordinator.settings["input_number.minsoc"] = 0
    coordinator.device.async_apply.reset_mock()
    coordinator._last_apply = None
    with (
        patch.object(coordinator.engine, "evaluate", return_value=standby_evaluation()),
        patch("custom_components.opti_akku.coordinator.next_grid_charge", side_effect=RuntimeError),
    ):
        data = await coordinator._async_update_data()
    assert data["mode"] == "Akku Dynamisch"
    assert data["standby_reserve"] == {"status": "error", "controls_battery": False}


AMBITIOUS_OPTION = {"enabled": True, "risk_accepted": True, "quantile": "p10", "min_gain_ct": 2.0}
AMBITIOUS_PLAN = {"status": "active", "active": True, "action": "charge", "target_soc": 70.0,
                  "charge_price_ct": 20.0, "first_at": "2026-11-15T01:00:00+00:00",
                  "sunrise": "2026-11-15T06:40:00+00:00", "slots": ["2026-11-15T01:00:00+00:00"],
                  "expected_grid_kwh": 2.0}


def set_ambitious_precharge(coordinator, hass, option=AMBITIOUS_OPTION):
    set_peak_rank_control(coordinator, hass, enabled=False)
    options = {key: value for key, value in coordinator.entry.options.items() if key != "ambitious_precharge"}
    if option is not None:
        options["ambitious_precharge"] = dict(option)
    hass.config_entries.async_update_entry(coordinator.entry, options=options)
    coordinator.settings["input_boolean.opti_prognose_netzladen"] = True
    coordinator.settings["input_number.opti_standby_reserve_soc"] = 0


@pytest.mark.parametrize("maximum,balancing,expected", [
    (95, "off", "Akku nur Laden"), (90, "off", "Akku Pause"), (90, "on", "Akku nur Laden"),
])
async def test_ambitious_hold_keeps_max_soc(coordinator, hass, maximum, balancing, expected):
    set_ambitious_precharge(coordinator, hass)
    coordinator.settings["input_number.maxsoc"] = maximum
    evaluation = standby_evaluation(soc=90)
    evaluation.states["binary_sensor.opti_balancing_haltefenster_aktiv"] = balancing
    coordinator.device.async_read.return_value = {
        **coordinator.device.async_read.return_value, "sensor.opti_soc": 90}
    data, _ = await run_ambitious_cycle(
        coordinator, evaluation, {**AMBITIOUS_PLAN, "action": "hold", "target_soc": 90.0})
    assert data["decision_id"] == "ambitious_precharge"
    assert data["mode"] == expected


async def run_ambitious_cycle(coordinator, evaluation, plan=AMBITIOUS_PLAN, price_ok=True, **patches):
    coordinator.device.async_apply.reset_mock()
    coordinator._last_apply = None
    target = "custom_components.opti_akku.ambitious_precharge.plan"
    with (
        patch.object(coordinator.engine, "evaluate", return_value=evaluation),
        # The fixture has no price series; the price check has its own tests.
        patch("custom_components.opti_akku.ambitious_precharge.current_price_ok", return_value=price_ok),
        patch(target, **patches) if patches else patch(target, return_value=dict(plan)) as planned,
    ):
        data = await coordinator._async_update_data()
    return data, planned


async def test_ambitious_precharge_charges_from_the_grid_at_night(coordinator, hass):
    """#222: with the option and the risk checkbox the night window charges for the whole day."""
    set_ambitious_precharge(coordinator, hass)
    data, planned = await run_ambitious_cycle(coordinator, standby_evaluation(soc=30))
    assert coordinator.device.async_apply.await_args.args[0] == data["mode"] == "Akku Netzladen"
    assert data["decision_id"] == "ambitious_precharge"
    assert data["reason"] == "Ehrgeiziges Vorladen (bis 70 %, Ø 20 ct)"
    assert data["ambitious_precharge"]["controls_battery"] is True
    assert data["ambitious_precharge"]["quantile"] == "p10"
    assert coordinator._ambitious_charging is True
    kwargs = planned.call_args.kwargs
    assert kwargs["quantile"] == "p10" and kwargs["min_gain_ct"] == 2.0
    assert kwargs["charging"] is False
    # The coordinator fixture has no Solcast time series; the plan learns why (#262).
    assert kwargs["pv_hours"] == {}
    assert kwargs["pv_source_status"] == "not_configured"
    # The next cycle continues up to the target, without the start band.
    _data, planned = await run_ambitious_cycle(coordinator, standby_evaluation(soc=30))
    assert planned.call_args.kwargs["charging"] is True


async def test_ambitious_precharge_never_charges_against_the_current_price(coordinator, hass):
    """#263 review: series and current price from different sensors must agree before charging."""
    set_ambitious_precharge(coordinator, hass)
    data, _planned = await run_ambitious_cycle(coordinator, standby_evaluation(soc=30), price_ok=False)
    assert data["mode"] != "Akku Netzladen"
    assert data["decision_id"] != "ambitious_precharge"
    assert data["ambitious_precharge"]["status"] == "price_mismatch"
    assert data["ambitious_precharge"]["controls_battery"] is False
    assert coordinator._ambitious_charging is False


async def test_ambitious_precharge_hold_and_standby_window(coordinator, hass):
    set_ambitious_precharge(coordinator, hass)
    coordinator.settings["input_number.minsoc"] = 0
    coordinator.settings["input_number.opti_standby_reserve_soc"] = 3
    hold = {**AMBITIOUS_PLAN, "action": "hold"}
    data, _planned = await run_ambitious_cycle(coordinator, standby_evaluation(soc=60), hold)
    assert data["mode"] == "Akku nur Laden"
    assert data["decision_id"] == "ambitious_precharge"
    # Holding never pulls grid power through a minimum charge power.
    command, params = coordinator.device.async_apply.await_args.args[:2]
    assert command == "Akku nur Laden"
    assert params["min_charge_w"] == 0 and params["min_discharge_w"] == 0
    assert params.get(PV_SURPLUS_ONLY) == 1  # #283: no Huawei grid charge
    # The engine continues from its own mode, not from the hold.
    assert data["engine_base_mode"] == "Akku Dynamisch"
    assert coordinator._ambitious_charging is False
    # A planned window keeps an STP SE awake via the standby reserve.
    planned_only = {**AMBITIOUS_PLAN, "status": "planned", "active": False, "action": None}
    with patch("custom_components.opti_akku.coordinator.next_grid_charge", return_value={"status": "none"}):
        data, _planned = await run_ambitious_cycle(coordinator, standby_evaluation(soc=3), planned_only)
    assert data["decision_id"] == "standby_reserve"
    assert data["standby_reserve"]["grid_charge"]["kind"] == "ambitious_precharge"
    # #264: a pure hold plan without grid energy keeps no inverter awake.
    hold_only = {**planned_only, "expected_grid_kwh": 0.0}
    with patch("custom_components.opti_akku.coordinator.next_grid_charge", return_value={"status": "none"}):
        data, _planned = await run_ambitious_cycle(coordinator, standby_evaluation(soc=3), hold_only)
    assert data["decision_id"] != "standby_reserve"


@pytest.mark.parametrize(("decision", "taken_over", "min_charge"), [
    ("reserve_winter", True, 0), ("extreme_peak_hold", True, 0), ("minimum_soc", False, 500)])
async def test_ambitious_hold_on_unchanged_charge_only_zeroes_the_minimum(
        coordinator, hass, decision, taken_over, min_charge):
    """#264: a hold on a base 'Akku nur Laden' must not pull grid power via min_charge_w.

    The MinSOC floor keeps its decision and its own minimum charge power.
    """
    from custom_components.opti_akku.engine import Evaluation

    set_ambitious_precharge(coordinator, hass)
    coordinator.settings["input_number.akkusteuerung_min_ladestaerke"] = 500
    base = standby_evaluation("Akku nur Laden", soc=60)
    evaluation = Evaluation(base.states, {}, "Akku nur Laden", "Basis", {}, decision_id=decision)
    hold = {**AMBITIOUS_PLAN, "action": "hold"}
    data, _planned = await run_ambitious_cycle(coordinator, evaluation, hold)
    command, params = coordinator.device.async_apply.await_args.args[:2]
    assert command == "Akku nur Laden"
    assert data["decision_id"] == ("ambitious_precharge" if taken_over else decision)
    assert params["min_charge_w"] == min_charge


async def test_ambitious_precharge_yields_to_protective_decisions(coordinator, hass):
    from custom_components.opti_akku.engine import Evaluation

    set_ambitious_precharge(coordinator, hass)
    base = standby_evaluation(soc=30)
    balancing = Evaluation(base.states, {}, "Akku Netzladen", "Balancing", {}, decision_id="balancing_grid")
    data, _planned = await run_ambitious_cycle(coordinator, balancing)
    assert data["decision_id"] == "balancing_grid"
    assert data["ambitious_precharge"]["status"] == "higher_priority"
    assert data["ambitious_precharge"]["controls_battery"] is False
    coordinator.manual_mode = "Akku Pause"
    data, _planned = await run_ambitious_cycle(coordinator, standby_evaluation(soc=30))
    assert data["ambitious_precharge"]["controls_battery"] is False
    coordinator.manual_mode = None


@pytest.mark.parametrize(("option", "grid", "status"), [
    (None, True, "disabled"),
    ({**AMBITIOUS_OPTION, "risk_accepted": False}, True, "disabled"),
    (AMBITIOUS_OPTION, False, "grid_charging_off"),
])
async def test_ambitious_precharge_off_keeps_the_strategy(coordinator, hass, option, grid, status):
    set_ambitious_precharge(coordinator, hass, option)
    coordinator.settings["input_boolean.opti_prognose_netzladen"] = grid
    data, planned = await run_ambitious_cycle(coordinator, standby_evaluation(soc=30))
    assert data["mode"] == "Akku Dynamisch"
    assert data["ambitious_precharge"] == {"status": status, "controls_battery": False}
    planned.assert_not_called()


async def test_ambitious_precharge_failure_keeps_the_strategy(coordinator, hass):
    set_ambitious_precharge(coordinator, hass)
    data, _planned = await run_ambitious_cycle(coordinator, standby_evaluation(soc=30), side_effect=RuntimeError)
    assert data["mode"] == "Akku Dynamisch"
    assert data["ambitious_precharge"] == {"status": "error", "controls_battery": False}
    assert coordinator._ambitious_charging is False


async def test_ambitious_precharge_reads_the_pv_forecast_and_power_limits(coordinator, hass):
    """The plan gets the PV forecast, the discharge limit and the strategy charge power."""
    from custom_components.opti_akku import ambitious_precharge as ap

    set_ambitious_precharge(coordinator, hass)
    hass.config_entries.async_update_entry(coordinator.entry, options={
        **coordinator.entry.options, "charge_curve": [{"soc": 50, "power_w": 800}],
        "sources": {**coordinator.entry.options.get("sources", {}), "forecast_today": "sensor.pv_today"}})
    hass.states.async_set("sensor.pv_today", "5", {})
    coordinator.settings["input_number.akkusteuerung_max_entladestaerke"] = 2500
    # The selected quantile must cover the current hour (#262).
    hour = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
    hours = {hour: (1.0, 2.0), hour + timedelta(hours=1): (1.0, 2.0)}
    coordinator.device.async_apply.reset_mock()
    coordinator._last_apply = None
    with (
        patch.object(coordinator.engine, "evaluate", return_value=standby_evaluation(soc=30)),
        patch("custom_components.opti_akku.ambitious_precharge.pv_forecast_hourly", return_value=("ready", hours)),
        patch("custom_components.opti_akku.ambitious_precharge.plan", wraps=ap.plan) as planned,
    ):
        data = await coordinator._async_update_data()
    kwargs = planned.call_args.kwargs
    assert kwargs["pv_hours"] == hours
    assert kwargs["pv_source_status"] == "ready"
    assert kwargs["max_discharge_w"] == 2500
    power = kwargs["charge_power"]
    assert power(80) <= 800 < power(20)
    assert data["mode"] == "Akku Dynamisch"
    assert data["ambitious_precharge"]["controls_battery"] is False


async def test_ambitious_precharge_without_forecast_or_with_invalid_curve(coordinator, hass):
    from custom_components.opti_akku import ambitious_precharge as ap

    set_ambitious_precharge(coordinator, hass)
    hass.config_entries.async_update_entry(coordinator.entry, options={
        **coordinator.entry.options, "charge_curve": "broken",
        "sources": {**coordinator.entry.options.get("sources", {}), "forecast_today": "sensor.pv_today"}})
    with (
        patch.object(coordinator.engine, "evaluate", return_value=standby_evaluation(soc=30)),
        patch("custom_components.opti_akku.ambitious_precharge.pv_forecast_hourly", return_value=("stale", {})),
        patch("custom_components.opti_akku.ambitious_precharge.plan", wraps=ap.plan) as planned,
    ):
        await coordinator._async_update_data()
    kwargs = planned.call_args.kwargs
    assert kwargs["pv_hours"] == {}
    # The reason reaches the plan; its mapping into the report is tested in test_ambitious_precharge.
    assert kwargs["pv_source_status"] == "stale"
    # An unreadable charge curve blocks charging, as in the command path.
    assert kwargs["charge_power"](20) == 0.0


@pytest.mark.parametrize(("configured", "expected"), [(True, "on"), (False, "off")])
async def test_balancing_gate_knows_whether_a_forecast_is_configured(coordinator, hass, entry, configured, expected):
    """#266: only a configured forecast closes the PV gate when it fails."""
    sources = {k: v for k, v in entry.options.get("sources", {}).items() if k != "forecast_remaining"}
    if configured:
        hass.states.async_set("sensor.remaining_today", "unavailable", {})
        sources["forecast_remaining"] = "sensor.remaining_today"
    hass.config_entries.async_update_entry(entry, options={**entry.options, "sources": sources})
    seen = {}
    evaluate = coordinator.engine.evaluate

    def spy(states, attributes, at):
        seen["flag"] = states.get("input_boolean.opti_forecast_konfiguriert")
        return evaluate(states, attributes, at)

    with patch.object(coordinator.engine, "evaluate", side_effect=spy):
        await coordinator._async_update_data()
    assert seen["flag"] == expected


def _solcast_detail_today():
    today = dt_util.now().date()
    tz = dt_util.DEFAULT_TIME_ZONE
    start = datetime(today.year, today.month, today.day, tzinfo=tz)
    detail, cursor = [], start
    while cursor.date() == today:
        detail.append({"period_start": cursor.isoformat(), "pv_estimate": 1.0,
                       "pv_estimate10": 1.0, "pv_estimate90": 1.0})
        cursor = (cursor.astimezone(UTC) + timedelta(minutes=30)).astimezone(tz)
    return detail


@pytest.mark.parametrize("polled_after", ["unavailable", "stale"])
async def test_demand_pv_forecast_going_stale_during_write_cancels_it(coordinator, hass, entry, polled_after):
    # The PV credit may come from the demand profile's Solcast source alone.
    # When its fetch time fails or turns old during the write, the command
    # built on the fresh forecast is superseded (#264 review).
    hass.states.async_set("sensor.solcast_demand", "12", {"detailedForecast": _solcast_detail_today()})
    hass.states.async_set("sensor.solcast_polled", (dt_util.utcnow() - timedelta(hours=1)).isoformat())
    hass.config_entries.async_update_entry(entry, options={
        **entry.options,
        "demand_forecast": {"enabled": True, "sources": {"pv_today": "sensor.solcast_demand"}},
        "forecast_polled_source": "sensor.solcast_polled"})
    # A charging command; a pause never rests on the forecast.
    from custom_components.opti_akku.engine import Evaluation

    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    charging = Evaluation({"sensor.opti_soc": "60", "sensor.opti_house_consumption_w": "800",
                           "sensor.opti_battery_capacity_kwh": "12.8", "sensor.opti_battery_power_w": "0",
                           "sensor.opti_battery_temp": "22", "sensor.opti_charge_power_w": "2000"},
                          {}, "Akku nur Laden", "PV laden", {}, decision_id="pv_charge")
    with patch.object(coordinator.engine, "evaluate", return_value=charging):
        mode = await _confirm_first_command(
            coordinator, hass, entry, {"cell_spread": "sensor.cs"}, {"sensor.cs": ("0.010", "V")}
        )
    revision = coordinator._revision

    async def change():
        value = ("unavailable" if polled_after == "unavailable"
                 else (dt_util.utcnow() - timedelta(hours=13)).isoformat())
        hass.states.async_set("sensor.solcast_polled", value)

    with patch.object(coordinator.engine, "evaluate", return_value=charging):
        observed, _data = await _observe_renewal(coordinator, change)
    await _release_renewal_test(coordinator)
    assert mode == "Akku nur Laden"
    assert observed == [("mode", mode), True, False]
    if polled_after == "unavailable":
        assert coordinator._revision > revision


def _charging_evaluation(decision_id="pv_charge", mode="Akku nur Laden"):
    from custom_components.opti_akku.engine import Evaluation

    return Evaluation({"sensor.opti_soc": "60", "sensor.opti_house_consumption_w": "800",
                       "sensor.opti_battery_capacity_kwh": "12.8", "sensor.opti_battery_power_w": "0",
                       "sensor.opti_battery_temp": "22", "sensor.opti_charge_power_w": "2000"},
                      {}, mode, "Test", {}, decision_id=decision_id)


@pytest.mark.parametrize("stale", [False, True])
async def test_ambitious_hourly_forecast_going_stale_supersedes_its_command(coordinator, hass, entry, stale):
    # The ambitious precharge may plan on Solcast's detailedHourly alone; the
    # write guard re-checks that time series, not the half-hour P10 path.
    from custom_components.opti_akku import ambitious_precharge

    start = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
    hourly = [{"period_start": (start + timedelta(hours=i)).isoformat(), "pv_estimate10": 0.5,
               "pv_estimate": 1.0} for i in range(48)]
    hass.states.async_set("sensor.solcast_demand", "8", {"detailedHourly": hourly})
    hass.states.async_set("sensor.solcast_polled", (dt_util.utcnow() - timedelta(hours=1)).isoformat())
    hass.config_entries.async_update_entry(entry, options={
        **entry.options,
        "demand_forecast": {"enabled": True, "sources": {"pv_today": "sensor.solcast_demand"}},
        "forecast_polled_source": "sensor.solcast_polled",
        "ambitious_precharge": {"enabled": True, "risk_accepted": True, "quantile": "p50",
                                "min_gain_ct": 2.0}})
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    coordinator.settings["input_boolean.opti_prognose_netzladen"] = True
    charging = _charging_evaluation(ambitious_precharge.DECISION)
    with patch.object(coordinator.engine, "evaluate", return_value=charging):
        mode = await _confirm_first_command(
            coordinator, hass, entry, {"cell_spread": "sensor.cs"}, {"sensor.cs": ("0.010", "V")}
        )
    assert coordinator._ambitious_pv_index == 1

    async def change():
        if stale:
            hass.states.async_set("sensor.solcast_polled",
                                  (dt_util.utcnow() - timedelta(hours=13)).isoformat())

    with patch.object(coordinator.engine, "evaluate", return_value=charging):
        observed, _data = await _observe_renewal(coordinator, change)
    await _release_renewal_test(coordinator)
    assert mode == "Akku nur Laden"
    assert observed == [("mode", mode), True, not stale]


def _halfhour_rows(first, count, start):
    return [{"period_start": (start + timedelta(minutes=30 * i)).isoformat(), "pv_estimate10": 1.0,
             "pv_estimate": 1.0} for i in range(first, first + count)]


@pytest.mark.parametrize("shared_today", [False, True])
async def test_switch_to_another_pv_source_during_write_supersedes_it(coordinator, hass, entry, shared_today):
    # The strategy used the demand profile's longer P10 series. When it fails
    # mid-write, the shorter main forecast is "ready" too, but the command was
    # not computed with it (#264 review R3/R4). With a shared today sensor only
    # the pair index tells the two apart.
    demand = ({"pv_today": "sensor.solcast_main", "pv_tomorrow": "sensor.solcast_demand"} if shared_today
              else {"pv_today": "sensor.solcast_demand"})
    start = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    hass.states.async_set("sensor.solcast_main", "3",
                          {"detailedForecast": _halfhour_rows(0, 6, start), "unit_of_measurement": "kWh"})
    hass.states.async_set("sensor.solcast_demand", "12",
                          {"detailedForecast": _halfhour_rows(6 if shared_today else 0, 90, start)})
    hass.config_entries.async_update_entry(entry, options={
        **entry.options, "demand_forecast": {"enabled": True, "sources": demand}})
    coordinator.settings["input_boolean.akku_opti_automatik"] = True
    charging = _charging_evaluation()
    with patch.object(coordinator.engine, "evaluate", return_value=charging):
        mode = await _confirm_first_command(
            coordinator, hass, entry, {"forecast_today": "sensor.solcast_main"}, {}
        )
    # The demand pair won (index 1), whatever the time of day.
    assert coordinator._pv_pair(entry.options, demand, dt_util.utcnow()) == 1

    async def change():
        hass.states.async_set("sensor.solcast_demand", "unavailable")

    with patch.object(coordinator.engine, "evaluate", return_value=charging):
        observed, _data = await _observe_renewal(coordinator, change)
    await _release_renewal_test(coordinator)
    assert coordinator._pv_pair(entry.options, demand, dt_util.utcnow()) == 0
    assert observed == [("mode", mode), True, False]


async def test_pause_is_not_superseded_by_a_stale_pv_forecast(coordinator, hass, entry):
    # A pause never rests on the PV forecast (#264 review R2).
    hass.states.async_set("sensor.solcast_demand", "12", {"detailedForecast": _solcast_detail_today()})
    hass.states.async_set("sensor.solcast_polled", (dt_util.utcnow() - timedelta(hours=1)).isoformat())
    hass.config_entries.async_update_entry(entry, options={
        **entry.options,
        "demand_forecast": {"enabled": True, "sources": {"pv_today": "sensor.solcast_demand"}},
        "forecast_polled_source": "sensor.solcast_polled"})
    mode = await _confirm_first_command(
        coordinator, hass, entry, {"cell_spread": "sensor.cs"}, {"sensor.cs": ("0.010", "V")}
    )
    assert mode == "Akku Pause"

    async def change():
        hass.states.async_set("sensor.solcast_polled", (dt_util.utcnow() - timedelta(hours=13)).isoformat())

    observed, _data = await _observe_renewal(coordinator, change)
    await _release_renewal_test(coordinator)
    assert observed == [("mode", mode), True, True]


async def test_attribute_only_update_of_fetch_time_is_no_new_information(coordinator, hass, entry):
    polled = (dt_util.utcnow() - timedelta(hours=1)).isoformat()
    hass.states.async_set("sensor.solcast_polled", polled)
    hass.config_entries.async_update_entry(entry, options={
        **entry.options, "sources": {"cell_spread": "sensor.cs"},
        "forecast_polled_source": "sensor.solcast_polled"})
    hass.states.async_set("sensor.cs", "0.010", {"unit_of_measurement": "V"})
    coordinator.async_listen_sources()
    try:
        revision, soft = coordinator._revision, coordinator._soft_revision
        hass.states.async_set("sensor.solcast_polled", polled, {"friendly_name": "neu"})
        await hass.async_block_till_done()
        assert (coordinator._revision, coordinator._soft_revision) == (revision, soft)
        hass.states.async_set("sensor.solcast_polled", dt_util.utcnow().isoformat(), {"friendly_name": "neu"})
        await hass.async_block_till_done()
        assert (coordinator._revision, coordinator._soft_revision) == (revision, soft + 1)
        hass.states.async_set("sensor.solcast_polled", "unavailable")
        await hass.async_block_till_done()
        assert coordinator._revision == revision + 1
    finally:
        await _release_renewal_test(coordinator)


async def test_pv_guard_fails_closed(coordinator, entry):
    from types import SimpleNamespace

    from custom_components.opti_akku import ambitious_precharge

    now = dt_util.utcnow()
    ambitious = SimpleNamespace(decision_id=ambitious_precharge.DECISION, attributes={})
    # The option went away or no source pair was recorded: not current.
    assert not coordinator._pv_inputs_still_ready(ambitious, dict(entry.options), {}, now, None, 0)
    with patch("custom_components.opti_akku.coordinator.pv_forecast_pair", side_effect=RuntimeError):
        other = SimpleNamespace(decision_id="other", attributes={})
        assert not coordinator._pv_inputs_still_ready(other, dict(entry.options), {}, now, 0, None)


async def test_pv_guard_covers_a_standby_charge_for_the_ambitious_window(coordinator, entry):
    """#291 review: that window rests on the ambitious plan's time series."""
    from types import SimpleNamespace

    from custom_components.opti_akku import ambitious_precharge

    now = dt_util.utcnow()
    charge = SimpleNamespace(decision_id="standby_charge", attributes={})
    options = {**entry.options, "ambitious_precharge": dict(AMBITIOUS_OPTION)}

    def ready(status, index):
        with patch.object(coordinator, "_ambitious_pv_timeline", return_value=(status, {}, index)):
            return coordinator._pv_inputs_still_ready(charge, options, {}, now, None, 0)

    coordinator._standby_window_kind = ambitious_precharge.DECISION
    assert ready("ready", 0)
    assert not ready("stale", None)
    assert not ready("ready", 1)
    # A window from prices alone needs no PV forecast.
    coordinator._standby_window_kind = "grid_precharge"
    assert ready("stale", None)
