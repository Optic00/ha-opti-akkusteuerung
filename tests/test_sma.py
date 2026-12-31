"""Wire-intent regression tests; no Home Assistant or hardware needed.

The fake implements the exact raw Unit API verified against 4.10.0. These tests
prove encoding, sequence, and cancellation behavior, not inverter enforcement.
"""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
import sys
from types import ModuleType

import pytest
from modbus_connection import ModbusError

# Load only the transport module, deliberately avoiding HA setup side effects.
_SOURCE = Path(__file__).resolve().parents[1] / "custom_components/opti_akku/sma.py"
# A private namespace resolves the pure shared contract without importing HA's
# integration entrypoint. The same relative import is used in production.
_package = ModuleType("opti_driver_under_test")
_package.__path__ = [str(_SOURCE.parent)]
sys.modules[_package.__name__] = _package
_spec = importlib.util.spec_from_file_location("opti_driver_under_test.sma", _SOURCE)
sma = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sma)

PARAMETERS = {
    "charge_power_w": 3000,
    "charge_setpoint_w": 2000,
    "discharge_setpoint_w": 2500,
    "min_charge_w": 200,
    "max_charge_w": 10000,
    "min_discharge_w": 100,
    "max_discharge_w": 8000,
    "capacity_wh": 12800,
}


@pytest.mark.parametrize("mode", sma.MODES)
async def test_read_only_driver_blocks_every_mode_and_direct_write(device, mode):
    _, unit, _ = device
    adapter = sma.SmaDevice(unit, read_only=True)
    await adapter.async_probe()
    with pytest.raises(PermissionError):
        await adapter.async_apply(mode, PARAMETERS, lambda: True)
    with pytest.raises(PermissionError):
        await adapter._write(40151, 803)
    assert adapter.blocked_write_attempts == 2
    assert not unit.writes


class Clock:
    def __init__(self):
        self.now = 1000.0
        self.delays = []
        self.on_sleep = None

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.delays.append(seconds)
        self.now += seconds
        if self.on_sleep:
            await self.on_sleep(seconds)
        await asyncio.sleep(0)


class FakeUnit:
    def __init__(self):
        self.values = {
            30051: 8009,
            30053: 19051,
            30057: 3012345678,
            33003: 235,
            30845: 54,
            30849: 237,
            40187: 12800,
            31393: 2000,
            31395: 0,
            30775: 3200,
            30865: 0,
            30867: 1000,
            30773: 3000,
            30961: 2400,
        }
        self.reads = []
        self.writes = []
        self.on_write = None
        self.fail_reads = set()
        self.fail_once = set()
        self.fail_once_error = ModbusError
        self.fail_write_number = None
        self.fail_all_writes = False
        self.spacing = None

    def set_message_spacing(self, value):
        self.spacing = value

    async def read_holding_registers(self, address, count):
        self.reads.append((address, count))
        if address in self.fail_reads:
            raise ModbusError("injected read failure")
        if address in self.fail_once:
            self.fail_once.discard(address)
            raise self.fail_once_error("injected single read failure")
        raw = self.values[address]
        if isinstance(raw, list):
            return raw
        raw &= 0xFFFFFFFF
        return [raw >> 16, raw & 0xFFFF]

    async def write_registers(self, address, values):
        self.writes.append((address, values))
        if self.fail_all_writes or len(self.writes) == self.fail_write_number:
            raise ModbusError("injected write failure")
        if self.on_write:
            await self.on_write(address, values)


@pytest.fixture
def device():
    unit, clock = FakeUnit(), Clock()
    adapter = sma.SmaDevice(unit, monotonic=clock, sleep=clock.sleep)
    # Most sequence tests model a device with a known clear 40149. The unknown
    # state of a real new driver instance is covered by fresh_device below.
    adapter._setpoint_unknown = False
    return adapter, unit, clock


@pytest.fixture
def fresh_device():
    """A new driver instance (setup, reload, restart): 40149 is unknown."""
    unit, clock = FakeUnit(), Clock()
    return sma.SmaDevice(unit, monotonic=clock, sleep=clock.sleep), unit, clock


def raw_writes(unit):
    return [(address, sma.decode_s32(value)) for address, value in unit.writes]


def last_bms(unit):
    result = {}
    for address, value in raw_writes(unit):
        if address in (40793, 40795, 40797, 40799, 40801, 41259, 40236):
            result[address] = value
    return result


@pytest.mark.parametrize("power", [0, 1, 3000, 10000, 65536, 2147483647])
def test_s32_exact_signed_encoding(power):
    assert sma.decode_s32(sma.encode_s32(-power)) == -power
    assert sma.decode_s32(sma.encode_s32(power)) == power
    if power == 3000:
        assert sma.encode_s32(-power) == [65535, 62536]
    if power == 0:
        assert sma.encode_s32(-power) == [0, 0]


@pytest.mark.parametrize("words", [[], [1], [1, 2, 3], [65536, 0], [-1, 0], [0, True]])
def test_invalid_register_words(words):
    with pytest.raises(sma.InvalidDataError):
        sma.decode_u32(words)


async def test_probe_is_readonly_and_verifies_model(device):
    adapter, unit, _ = device
    result = await adapter.async_probe()
    assert result == {
        "inverter_status": 235,
        "device_class": 8009,
        "model_id": 19051,
        "model": "STP10.0-3SE-40",
        "max_power_w": 10000,
        "serial_number": "3012345678",
    }
    assert unit.reads == [(30051, 2), (30053, 2), (33003, 2), (30057, 2)]
    assert unit.writes == []
    assert unit.spacing == 0.06


@pytest.mark.parametrize("address,value", [(30051, 8001), (30053, 12345)])
async def test_probe_rejects_wrong_hardware(device, address, value):
    adapter, unit, _ = device
    unit.values[address] = value
    with pytest.raises(sma.UnsupportedDeviceError):
        await adapter.async_probe()
    assert unit.writes == []


async def test_read_signed_values_and_derived_values(device):
    adapter, unit, _ = device
    unit.values[30849] = -35
    unit.values[31393] = 0
    unit.values[31395] = 1200
    values = await adapter.async_read()
    assert values["sensor.opti_battery_temp"] == -3.5
    assert values["sensor.opti_battery_power_w"] == -1200
    assert values["sensor.opti_battery_capacity_kwh"] == 12.8
    assert values["sensor.opti_pv_power_w"] == 3200
    assert values["sensor.opti_pv_generation_w"] == 5400
    assert values["sensor.opti_house_balance_w"] == 2200
    assert "sensor.opti_house_consumption_w" not in values
    assert not unit.writes


@pytest.mark.parametrize(
    "address,value,key",
    [
        (30845, 0xFFFFFFFF, "soc"),
        (30845, 101, "soc"),
        (30849, 0x80000000, "battery_temp"),
        (30865, 0x80000000, "grid_import_w"),
        (30865, -1, "grid_import_w"),
        (40187, 0, "battery_capacity_kwh"),
    ],
)
async def test_invalid_readings_stay_unavailable(device, address, value, key):
    adapter, unit, _ = device
    unit.values[address] = value
    values = await adapter.async_read()
    assert values[f"sensor.opti_{key}"] is None
    assert f"sensor.opti_{key}" in adapter.last_read_errors
    if key == "grid_import_w":
        assert values["sensor.opti_house_balance_w"] is None
    assert not unit.writes


async def test_partial_read_failure_invalidates_dependent_values(device):
    adapter, unit, _ = device
    unit.fail_reads = {31393, 30961}
    values = await adapter.async_read()
    assert values["sensor.opti_battery_power_w"] is None
    assert values["sensor.opti_pv_generation_w"] is None
    assert values["sensor.opti_soc"] == 54


@pytest.mark.parametrize(
    "mode,power",
    [
        (sma.FAST_CHARGE, -2000),
        (sma.GRID_CHARGE, -3000),
        (sma.FAST_DISCHARGE, 2500),
        (sma.CHARGE_02C, -2560),
    ],
)
async def test_all_four_command_modes(device, mode, power):
    adapter, unit, clock = device
    await adapter.async_apply(mode, PARAMETERS, lambda: True)
    writes = raw_writes(unit)
    assert writes[:7] == [
        (40151, 803),
        (40793, 0),
        (40795, 10000),
        (40797, 0),
        (40799, 8000),
        (40801, 0),
        (41259, 1438),
    ]
    assert writes[-2:] == [(40151, 802), (40149, power)]
    assert 2 in clock.delays
    assert adapter.last_write is not None and adapter.last_mode == mode
    assert adapter.last_error is None


async def test_automatic_preserves_reset_sequence(fresh_device):
    adapter, unit, _ = fresh_device
    # A new driver cannot know 40149: the first Automatic clears it once
    # under its own 802 (restart/reload case), later renewals keep 802 -> 803.
    await adapter.async_apply(sma.AUTO, {}, lambda: True)
    assert raw_writes(unit)[-3:] == [(40151, 802), (40149, 0), (40151, 803)]
    unit.writes.clear()
    await adapter.async_apply(sma.AUTO, {}, lambda: True)
    assert raw_writes(unit)[-2:] == [(40151, 802), (40151, 803)]
    assert not any(address == 40149 for address, _ in unit.writes)


@pytest.mark.parametrize(
    "mode,windows,opmod,address",
    [
        (sma.PAUSE, (0, 0, 0, 0), 303, 41259),
        (sma.ONLY_CHARGE, (200, 3000, 0, 0), 2289, 41259),
        (sma.ONLY_DISCHARGE, (0, 0, 100, 8000), 2290, 41259),
        (sma.DYNAMIC, (200, 500, 100, 8000), 1438, 40236),
    ],
)
async def test_all_four_bms_modes(device, mode, windows, opmod, address):
    adapter, unit, _ = device
    await adapter.async_apply(mode, PARAMETERS, lambda: True)
    assert raw_writes(unit) == [
        (40151, 803),
        *zip((40793, 40795, 40797, 40799), windows, strict=True),
        (40801, 0),
        (address, opmod),
    ]
    assert adapter.last_mode == mode
    assert adapter.last_write_values == {
        "summary": ", ".join(f"{register}={value}" for register, value in raw_writes(unit)),
        "status": "completed",
        "requested_mode": mode,
        "written_at": adapter.last_write_values["written_at"],
        "register_writes": [
            {"address": register, "value": value} for register, value in raw_writes(unit)
        ],
        "device_effect": "not_verified",
    }


async def test_dynamic_settling_and_renewal(device):
    adapter, unit, clock = device
    await adapter.async_apply(sma.DYNAMIC, PARAMETERS, lambda: True)
    assert last_bms(unit)[40795] == 500
    unit.writes.clear()
    clock.now += 120
    await adapter.async_apply(sma.DYNAMIC, PARAMETERS, lambda: True)
    assert len(unit.writes) == 7 and last_bms(unit)[40795] == 500
    clock.now += 330
    unit.writes.clear()
    await adapter.async_apply(sma.DYNAMIC, PARAMETERS, lambda: True)
    assert len(unit.writes) == 7 and last_bms(unit)[40795] == 3000


@pytest.mark.parametrize(
    "floor,target,expected",
    [(200, 100, (0, 0)), (200, 200, (0, 200)), (0, 0, (0, 0)), (200, 3000, (200, 3000))],
)
def test_power_window_invariant(floor, target, expected):
    assert sma.power_window(target, floor) == expected
    assert sma.power_window(target, floor, locked=True) == (0, 0)


@pytest.mark.parametrize(
    "mode,key",
    [
        (sma.FAST_CHARGE, "charge_setpoint_w"),
        (sma.FAST_DISCHARGE, "discharge_setpoint_w"),
        (sma.GRID_CHARGE, "charge_power_w"),
    ],
)
async def test_manual_command_limits(device, mode, key):
    adapter, unit, _ = device
    params = PARAMETERS | {key: 123456, "max_charge_w": 5000, "max_discharge_w": 4000}
    await adapter.async_apply(mode, params, lambda: True)
    expected = 4000 if mode == sma.FAST_DISCHARGE else -5000
    assert raw_writes(unit)[-1] == (40149, expected)


async def test_model_rating_clamps_power(device):
    adapter, unit, _ = device
    unit.values[30053] = 19048
    await adapter.async_apply(sma.GRID_CHARGE, PARAMETERS | {"charge_power_w": 10000}, lambda: True)
    assert raw_writes(unit)[-1] == (40149, -5000)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), None, True, "unknown"])
async def test_invalid_parameters_cannot_write(device, bad):
    adapter, unit, _ = device
    with pytest.raises(sma.InvalidDataError):
        await adapter.async_apply(
            sma.GRID_CHARGE, PARAMETERS | {"charge_power_w": bad}, lambda: True
        )
    assert unit.writes == []


async def test_missing_capacity_and_mode_rejected(device):
    adapter, unit, _ = device
    with pytest.raises(sma.InvalidDataError):
        await adapter.async_apply(sma.CHARGE_02C, {"capacity_wh": 0}, lambda: True)
    with pytest.raises(sma.InvalidDataError):
        await adapter.async_apply("Akku Unicorn", {}, lambda: True)
    assert not unit.writes


@pytest.mark.parametrize("status", [1469, 16777213, 1463, 0xFFFFFFFF])
async def test_status_gate_blocks_all_writes(device, status):
    adapter, unit, _ = device
    unit.values[33003] = status
    with pytest.raises((sma.InverterNotReadyError, sma.InvalidDataError)):
        await adapter.async_apply(sma.PAUSE, PARAMETERS, lambda: True)
    assert unit.writes == []


@pytest.mark.parametrize("status", [235, 2119])
async def test_grid_and_derating_status_allowed(device, status):
    adapter, unit, _ = device
    unit.values[33003] = status
    await adapter.async_apply(sma.PAUSE, PARAMETERS, lambda: True)
    assert adapter.last_mode == sma.PAUSE


async def test_apply_rechecks_status_instead_of_using_old_read(device):
    adapter, unit, _ = device
    await adapter.async_read()
    unit.values[33003] = 1469
    with pytest.raises(sma.InverterNotReadyError):
        await adapter.async_apply(sma.PAUSE, PARAMETERS, lambda: True)
    assert not unit.writes


async def test_stale_before_start_has_no_side_effect(device):
    adapter, unit, _ = device
    with pytest.raises(sma.StaleCommandError):
        await adapter.async_apply(sma.FAST_CHARGE, PARAMETERS, lambda: False)
    assert unit.writes == [] and unit.reads == []


async def test_stale_during_802_delay_cleans_up_without_old_setpoint(device):
    adapter, unit, clock = device
    current = True

    async def change(seconds):
        nonlocal current
        if seconds == 2:
            current = False

    clock.on_sleep = change
    with pytest.raises(sma.StaleCommandError):
        await adapter.async_apply(sma.FAST_CHARGE, PARAMETERS, lambda: current)
    assert not any(address == 40149 for address, _ in unit.writes)
    assert raw_writes(unit)[-7:] == [
        (40151, 803),
        (40793, 0),
        (40795, 0),
        (40797, 0),
        (40799, 0),
        (40801, 0),
        (41259, 303),
    ]
    assert adapter.last_mode == sma.PAUSE


@pytest.mark.parametrize("stale_address", [40793, 40795, 40797, 40799, 40801, 41259])
async def test_stale_during_release_conservatively_locks(device, stale_address):
    adapter, unit, _ = device
    current = True

    async def change(address, values):
        nonlocal current
        if address == stale_address:
            current = False

    unit.on_write = change
    with pytest.raises(sma.StaleCommandError):
        await adapter.async_apply(sma.GRID_CHARGE, PARAMETERS, lambda: current)
    assert raw_writes(unit)[-1] == (41259, 303)
    assert all(last_bms(unit)[address] == 0 for address in (40793, 40795, 40797, 40799))
    assert not any(address == 40149 for address, _ in unit.writes)


async def test_cancel_during_delay_finishes_cleanup_before_return(device):
    adapter, unit, clock = device
    in_delay = asyncio.Event()

    async def block(seconds):
        if seconds == 2:
            in_delay.set()
            await asyncio.Event().wait()

    clock.on_sleep = block
    task = asyncio.create_task(adapter.async_apply(sma.FAST_CHARGE, PARAMETERS, lambda: True))
    await in_delay.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert raw_writes(unit)[-1] == (41259, 303)
    assert not adapter._lock.locked()
    assert not any(address == 40149 for address, _ in unit.writes)


async def test_repeated_cancellation_cannot_detach_cleanup_writer(device):
    adapter, unit, clock = device
    in_delay, cleanup_delay, release_cleanup = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def block(seconds):
        if seconds == 2:
            in_delay.set()
            await asyncio.Event().wait()
        elif len(unit.writes) >= 9:
            cleanup_delay.set()
            await release_cleanup.wait()

    clock.on_sleep = block
    task = asyncio.create_task(adapter.async_apply(sma.FAST_CHARGE, PARAMETERS, lambda: True))
    await in_delay.wait()
    task.cancel()
    await cleanup_delay.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done() and adapter._lock.locked()
    release_cleanup.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert raw_writes(unit)[-1] == (41259, 303)
    assert not adapter._lock.locked()


async def test_cancel_midflight_802_write_still_attempts_cleanup(device):
    adapter, unit, _ = device
    in_write = asyncio.Event()

    async def block(address, values):
        if address == 40151 and values == [0, 802]:
            in_write.set()
            await asyncio.Event().wait()

    unit.on_write = block
    task = asyncio.create_task(adapter.async_apply(sma.GRID_CHARGE, PARAMETERS, lambda: True))
    await in_write.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert raw_writes(unit)[-1] == (41259, 303)


@pytest.mark.parametrize("interruption", ["superseded", "cancelled"])
async def test_interrupt_midflight_setpoint_waits_for_complete_cleanup(device, interruption):
    adapter, unit, _ = device
    in_setpoint, release_setpoint = asyncio.Event(), asyncio.Event()
    in_cleanup, release_cleanup = asyncio.Event(), asyncio.Event()
    current = True

    async def block(address, values):
        if address == 40149 and sma.decode_s32(values) != 0:
            # The device may already have accepted this final setpoint even
            # when cancellation prevents its response reaching the adapter.
            in_setpoint.set()
            await release_setpoint.wait()
        elif in_setpoint.is_set() and address == 40151 and values == [0, 803]:
            in_cleanup.set()
            await release_cleanup.wait()

    unit.on_write = block
    task = asyncio.create_task(adapter.async_apply(sma.GRID_CHARGE, PARAMETERS, lambda: current))
    try:
        await asyncio.wait_for(in_setpoint.wait(), 1)
        assert raw_writes(unit)[-1] == (40149, -3000)
        if interruption == "cancelled":
            task.cancel()
            expected_error = asyncio.CancelledError
        else:
            current = False
            release_setpoint.set()
            expected_error = sma.StaleCommandError

        await asyncio.wait_for(in_cleanup.wait(), 1)
        assert not task.done() and adapter._lock.locked()
        release_cleanup.set()
        with pytest.raises(expected_error):
            await asyncio.wait_for(task, 1)
    finally:
        release_setpoint.set()
        release_cleanup.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    assert raw_writes(unit)[-7:] == [
        (40151, 803),
        (40793, 0),
        (40795, 0),
        (40797, 0),
        (40799, 0),
        (40801, 0),
        (41259, 303),
    ]
    assert adapter.last_mode == sma.PAUSE
    assert expected_error.__name__ in adapter.last_error
    assert adapter.last_write_values["status"] == (
        "failed_safe_pause" if interruption == "cancelled" else "superseded_safe_pause"
    )
    assert adapter.last_write_values["summary"].endswith("41259=303")
    assert not adapter._lock.locked()


async def test_error_in_write_cleans_up_and_surfaces_failure(device):
    adapter, unit, _ = device
    unit.fail_write_number = 3
    with pytest.raises(ModbusError):
        await adapter.async_apply(sma.DYNAMIC, PARAMETERS, lambda: True)
    assert adapter.last_mode == sma.PAUSE
    assert "ModbusError" in adapter.last_error
    assert adapter.last_write_values["status"] == "failed_safe_pause"
    assert adapter.last_write_values["summary"].endswith("41259=303")
    assert adapter.last_write_values["device_effect"] == "not_verified"


async def test_failed_first_rail_write_only_reports_acknowledged_cleanup(device):
    adapter, unit, _ = device
    adapter.last_mode = sma.FAST_CHARGE
    unit.fail_write_number = 1

    with pytest.raises(ModbusError):
        await adapter.async_apply(sma.GRID_CHARGE, PARAMETERS, lambda: True)

    assert adapter.last_write_values["status"] == "failed_safe_pause"
    assert adapter.last_write_values["summary"].startswith("40151=803")
    assert "40151=802" not in adapter.last_write_values["summary"]
    assert adapter.last_write_values["register_writes"] == [
        {"address": address, "value": value} for address, value in raw_writes(unit)[1:]
    ]


async def test_cleanup_failure_does_not_claim_safety(device):
    adapter, unit, _ = device
    unit.fail_all_writes = True
    with pytest.raises(ModbusError):
        await adapter.async_apply(sma.PAUSE, PARAMETERS, lambda: True)
    assert adapter.last_mode is None
    assert adapter.last_write is None
    assert "Cleanup failed" in adapter.last_error
    assert adapter.last_write_values is None


async def test_shadow_does_not_publish_write_values(device):
    adapter, unit, _ = device
    adapter._read_only = True
    with pytest.raises(PermissionError, match="Shadow"):
        await adapter.async_apply(sma.PAUSE, PARAMETERS, lambda: True)
    assert unit.writes == []
    assert adapter.last_write_values is None


async def test_competing_commands_are_serialized_and_latest_wins(device):
    adapter, unit, clock = device
    in_delay, release_old = asyncio.Event(), asyncio.Event()
    current = True

    async def block(seconds):
        if seconds == 2:
            in_delay.set()
            await release_old.wait()

    clock.on_sleep = block
    old = asyncio.create_task(adapter.async_apply(sma.FAST_CHARGE, PARAMETERS, lambda: current))
    await in_delay.wait()
    current = False
    new = asyncio.create_task(adapter.async_apply(sma.ONLY_DISCHARGE, PARAMETERS, lambda: True))
    await asyncio.sleep(0)
    before_release = list(unit.writes)
    await asyncio.sleep(0)
    assert unit.writes == before_release
    release_old.set()
    with pytest.raises(sma.StaleCommandError):
        await old
    await new
    assert not any(address == 40149 for address, _ in unit.writes)
    assert adapter.last_mode == sma.ONLY_DISCHARGE
    assert raw_writes(unit)[-1] == (41259, 2290)


async def test_repeat_command_never_toggles_803_before_setpoint(device):
    adapter, unit, _ = device
    await adapter.async_apply(sma.CHARGE_02C, PARAMETERS, lambda: True)
    unit.writes.clear()
    await adapter.async_apply(sma.CHARGE_02C, PARAMETERS, lambda: True)
    assert raw_writes(unit) == [(40151, 802), (40149, -2560)]


@pytest.mark.parametrize("previous", [sma.AUTO, sma.FAST_CHARGE])
async def test_automatic_refreshes_reduced_charge_limit(device, previous):
    adapter, unit, _ = device
    await adapter.async_apply(previous, PARAMETERS, lambda: True)
    unit.writes.clear()
    await adapter.async_apply(sma.AUTO, {**PARAMETERS, "max_charge_w": 1000}, lambda: True)
    writes = raw_writes(unit)
    assert (40795, 1000) in writes
    assert writes[-2:] == [(40151, 802), (40151, 803)]


async def test_command_to_lock_releases_802_before_bms(device):
    adapter, unit, _ = device
    await adapter.async_apply(sma.GRID_CHARGE, PARAMETERS, lambda: True)
    unit.writes.clear()
    await adapter.async_apply(sma.PAUSE, PARAMETERS, lambda: True)
    assert raw_writes(unit)[0] == (40151, 803)
    assert raw_writes(unit)[-1] == (41259, 303)


@pytest.mark.parametrize("previous", [sma.PAUSE, sma.DYNAMIC])
async def test_lock_to_command_releases_complete_bms_windows(device, previous):
    adapter, unit, _ = device
    await adapter.async_apply(previous, PARAMETERS, lambda: True)
    unit.writes.clear()
    await adapter.async_apply(sma.GRID_CHARGE, PARAMETERS, lambda: True)
    writes = raw_writes(unit)
    assert writes[0] == (40151, 803)
    assert writes[1:5] == [(40793, 0), (40795, 10000), (40797, 0), (40799, 8000)]
    assert writes[6] == (41259, 1438)
    assert writes[7:] == [(40151, 802), (40149, -3000)]


async def test_bms_deadline_failure_is_not_recorded_as_success(device, monkeypatch):
    adapter, unit, _ = device
    monkeypatch.setattr(sma, "BMS_TRANSACTION_SECONDS", 0.02)
    stalled = False

    async def delay_once(address, values):
        nonlocal stalled
        if address == 40795 and not stalled:
            stalled = True
            await asyncio.sleep(0.05)

    unit.on_write = delay_once
    with pytest.raises(TimeoutError):
        await adapter.async_apply(sma.DYNAMIC, PARAMETERS, lambda: True)
    assert adapter.last_mode == sma.PAUSE
    assert "TimeoutError" in adapter.last_error
    assert raw_writes(unit)[-1] == (41259, 303)


async def test_status_age_cannot_hold_gate_open(device):
    adapter, unit, clock = device

    async def age_status(seconds):
        if seconds == 2:
            clock.now += 40

    clock.on_sleep = age_status
    with pytest.raises(sma.InverterNotReadyError):
        await adapter.async_apply(sma.GRID_CHARGE, PARAMETERS, lambda: True)
    # The stale gate refuses the setpoint; cleanup re-reads and pauses safely.
    assert not any(address == 40149 for address, _ in unit.writes)
    assert raw_writes(unit)[-1] == (41259, 303)
    assert adapter.last_mode == sma.PAUSE
    assert "40149=" not in adapter.last_write_values["summary"]
    assert adapter.last_write_values["status"] == "failed_safe_pause"


async def test_cleanup_status_expiring_midway_still_completes_pause(device):
    adapter, unit, clock = device
    adapter.last_mode = sma.FAST_DISCHARGE

    async def slow_then_fail(address, values):
        if address == 40151 and sma.decode_s32(values) == 802:
            clock.now += 28
            raise ModbusError("injected slow write failure")

    unit.on_write = slow_then_fail
    with pytest.raises(ModbusError):
        await adapter.async_apply(sma.FAST_DISCHARGE, PARAMETERS, lambda: True)
    assert raw_writes(unit)[-1] == (41259, 303)
    assert adapter.last_mode == sma.PAUSE


async def test_cleanup_refuses_when_fresh_status_is_not_permitted(device):
    adapter, unit, clock = device
    adapter.last_mode = sma.FAST_DISCHARGE

    async def leave_operation(address, values):
        if address == 40151 and sma.decode_s32(values) == 802:
            unit.values[33003] = 1392  # fault, not an allowed operating status
            raise ModbusError("injected write failure")

    unit.on_write = leave_operation
    with pytest.raises(ModbusError):
        await adapter.async_apply(sma.FAST_DISCHARGE, PARAMETERS, lambda: True)
    assert raw_writes(unit) == [(40151, 802)]
    assert adapter.last_mode is None and "Cleanup failed" in adapter.last_error


async def test_longest_write_summary_fits_home_assistant_state_limit(device):
    adapter, unit, _ = device
    await adapter.async_apply(sma.GRID_CHARGE, PARAMETERS, lambda: True)

    assert len(raw_writes(unit)) == 9
    assert len(adapter.last_write_values["summary"]) <= 255


async def test_longest_failed_sequence_keeps_cleanup_and_previous_evidence(device):
    adapter, unit, _ = device
    current = True

    async def supersede_after_setpoint(address, values):
        nonlocal current
        if address == 40149:
            current = False

    unit.on_write = supersede_after_setpoint
    with pytest.raises(sma.StaleCommandError):
        await adapter.async_apply(sma.GRID_CHARGE, PARAMETERS, lambda: current)
    # Command (14 incl. the 40149 setpoint), cleanup clears it under 802, then the pause.
    assert len(raw_writes(unit)) == 17
    assert raw_writes(unit)[-8] == (40149, 0)
    evidence = adapter.last_write_values
    assert len(evidence["summary"]) <= 255
    assert evidence["status"] == "superseded_safe_pause"
    assert evidence["register_writes"][-1] == {"address": 41259, "value": 303}

    # A later total communication failure is no new acknowledgement.
    unit.fail_all_writes = True
    with pytest.raises(ModbusError):
        await adapter.async_apply(sma.PAUSE, PARAMETERS, lambda: True)
    assert adapter.last_write_values == evidence
    assert "Cleanup failed" in adapter.last_error


async def test_bms_family_not_read_back(device):
    adapter, unit, _ = device
    await adapter.async_read()
    await adapter.async_apply(sma.PAUSE, PARAMETERS, lambda: True)
    forbidden = {40149, 40151, 40236, 40793, 40795, 40797, 40799, 40801, 41259}
    assert not any(address in forbidden for address, _ in unit.reads)


async def test_actual_modbus_connection_unit_api():
    from modbus_connection.mock import MockModbusConnection

    connection = MockModbusConnection()
    unit = connection.for_unit(3)
    for address, raw in FakeUnit().values.items():
        words = [(raw >> 16) & 0xFFFF, raw & 0xFFFF]
        unit.holding.update({address: words[0], address + 1: words[1]})
    clock = Clock()
    adapter = sma.SmaDevice(unit, monotonic=clock, sleep=clock.sleep)
    assert (await adapter.async_probe())["model_id"] == 19051
    assert (await adapter.async_read())["sensor.opti_soc"] == 54
    await adapter.async_apply(sma.GRID_CHARGE, PARAMETERS, lambda: True)
    assert [unit.holding[40149], unit.holding[40150]] == [65535, 62536]
    assert adapter.last_mode == sma.GRID_CHARGE
    await connection.close()


@pytest.mark.parametrize("fail_cleanup", [False, True])
async def test_superseded_command_reports_cleanup_outcome(device, fail_cleanup):
    adapter, unit, clock = device
    current = True
    async def change(seconds):
        nonlocal current
        if seconds == 2:
            current = False
            unit.fail_all_writes = fail_cleanup
    clock.on_sleep = change
    with pytest.raises(sma.StaleCommandError) as exc:
        await adapter.async_apply(sma.FAST_CHARGE, PARAMETERS, lambda: current)
    assert exc.value.cleanup_failed is fail_cleanup
    assert adapter.last_mode == (None if fail_cleanup else sma.PAUSE)
    assert sma.StaleCommandError().cleanup_failed is False


def test_ac_surplus_suggestion_covers_model_table():
    """Every verified model gets a limit the clipped AC output can still reach."""
    assert sma.MODEL_POWER_W.keys() == sma.MODEL_NAMES.keys()
    expected = {19048: 4500, 19049: 5500, 19050: 7500, 19051: 9500}
    assert {model: sma.ac_surplus_suggestion_w(model) for model in sma.MODEL_POWER_W} == expected
    for model, power in sma.MODEL_POWER_W.items():
        # The strategy switches off 300 W below the limit; that must stay positive.
        assert 300 < sma.ac_surplus_suggestion_w(model) < power


@pytest.mark.parametrize("model", [None, 0, 19047, True, "19051"])
def test_ac_surplus_suggestion_requires_verified_model(model):
    assert sma.ac_surplus_suggestion_w(model) is None


@pytest.mark.parametrize("follow_up", [sma.GRID_CHARGE, sma.ONLY_CHARGE, sma.AUTO])
async def test_leaving_fast_discharge_clears_positive_setpoint_first(device, follow_up):
    """Issue #154 review: a stale +W in 40149 must not be active under a later 802."""
    adapter, unit, _ = device
    await adapter.async_apply(sma.FAST_DISCHARGE, PARAMETERS, lambda: True)
    unit.writes.clear()
    await adapter.async_apply(follow_up, PARAMETERS, lambda: True)
    writes = raw_writes(unit)
    assert writes[0] == (40149, 0)
    assert all(not (address == 40149 and value > 0) for address, value in writes)
    unit.writes.clear()
    await adapter.async_apply(follow_up, PARAMETERS, lambda: True)
    assert (40149, 0) not in raw_writes(unit)


@pytest.mark.parametrize("previous", [sma.GRID_CHARGE, sma.FAST_CHARGE, sma.CHARGE_02C])
@pytest.mark.parametrize("follow_up", [sma.AUTO, sma.FAST_DISCHARGE])
async def test_leaving_charge_rail_clears_negative_setpoint_first(device, previous, follow_up):
    """A stale -W in 40149 must not charge under Automatic's 802 renewal pulse."""
    adapter, unit, _ = device
    await adapter.async_apply(previous, PARAMETERS, lambda: True)
    assert adapter._charge_setpoint_armed
    unit.writes.clear()
    await adapter.async_apply(follow_up, PARAMETERS, lambda: True)
    writes = raw_writes(unit)
    assert writes[0] == (40149, 0)
    assert all(not (address == 40149 and value < 0) for address, value in writes)
    assert not adapter._charge_setpoint_armed
    unit.writes.clear()
    await adapter.async_apply(follow_up, PARAMETERS, lambda: True)
    assert (40149, 0) not in raw_writes(unit)


@pytest.mark.parametrize("follow_up", [sma.GRID_CHARGE, sma.FAST_CHARGE, sma.CHARGE_02C])
async def test_charge_rail_to_charge_rail_needs_no_clear(device, follow_up):
    adapter, unit, _ = device
    await adapter.async_apply(sma.GRID_CHARGE, PARAMETERS, lambda: True)
    unit.writes.clear()
    await adapter.async_apply(follow_up, PARAMETERS, lambda: True)
    writes = raw_writes(unit)
    assert (40149, 0) not in writes
    assert writes[-1][0] == 40149 and writes[-1][1] < 0
    assert adapter._charge_setpoint_armed


@pytest.mark.parametrize("lock", [sma.PAUSE, sma.ONLY_CHARGE, sma.DYNAMIC])
async def test_charge_setpoint_via_lock_to_automatic_never_charges(device, lock):
    """Issue #186: grid charge, a lock, then Automatic must not pulse-charge."""
    adapter, unit, _ = device
    await adapter.async_apply(sma.GRID_CHARGE, PARAMETERS, lambda: True)
    await adapter.async_apply(lock, PARAMETERS, lambda: True)
    assert adapter._charge_setpoint_armed  # inert under 803, still on the device
    unit.writes.clear()
    await adapter.async_apply(sma.AUTO, PARAMETERS, lambda: True)
    writes = raw_writes(unit)
    rail = writes.index((40151, 802))
    assert writes[rail + 1] == (40149, 0)
    assert writes[-1] == (40151, 803)
    assert not adapter._charge_setpoint_armed


def record_rail_window(adapter, unit, clock):
    """Log writes and the 802 command delay in order (the 2 s the stale value acts)."""
    events = []

    async def on_write(address, values):
        events.append((address, sma.decode_s32(values)))

    async def on_sleep(seconds):
        if seconds == sma.COMMAND_DELAY_SECONDS:
            events.append("delay")

    unit.on_write, clock.on_sleep = on_write, on_sleep
    return events


def setpoint_during_delay(events):
    """The 40149 value the device holds while each 802 command delay runs."""
    value, seen = None, []
    for event in events:
        if event == "delay":
            seen.append(value)
        elif event[0] == 40149:
            value = event[1]
    return seen


@pytest.mark.parametrize("lock", [sma.PAUSE, sma.ONLY_CHARGE, sma.ONLY_DISCHARGE, sma.DYNAMIC])
@pytest.mark.parametrize("follow_up", [sma.AUTO, sma.FAST_DISCHARGE])
async def test_negative_setpoint_never_acts_after_a_lock(device, lock, follow_up):
    """Charge -> 803 lock -> Automatic/discharge: no charge during the 2 s delay."""
    adapter, unit, clock = device
    events = record_rail_window(adapter, unit, clock)
    await adapter.async_apply(sma.FAST_CHARGE, PARAMETERS, lambda: True)
    await adapter.async_apply(lock, PARAMETERS, lambda: True)
    start = len(events)
    await adapter.async_apply(follow_up, PARAMETERS, lambda: True)
    assert setpoint_during_delay(events)[-1] == 0
    assert "delay" in events[start:]


@pytest.mark.parametrize("lock", [sma.PAUSE, sma.ONLY_CHARGE, sma.ONLY_DISCHARGE, sma.DYNAMIC])
async def test_positive_setpoint_never_acts_before_a_charge_after_a_lock(device, lock):
    adapter, unit, clock = device
    events = record_rail_window(adapter, unit, clock)
    await adapter.async_apply(sma.FAST_DISCHARGE, PARAMETERS, lambda: True)
    await adapter.async_apply(lock, PARAMETERS, lambda: True)
    start = len(events)
    await adapter.async_apply(sma.GRID_CHARGE, PARAMETERS, lambda: True)
    assert setpoint_during_delay(events)[-1] == 0
    assert "delay" in events[start:]


async def test_new_driver_neutralizes_unknown_setpoint_for_automatic(fresh_device):
    """Restart/reload: a stale -W on the device must not charge every 120 s."""
    adapter, unit, clock = fresh_device
    events = record_rail_window(adapter, unit, clock)
    for _ in range(2):
        await adapter.async_apply(sma.AUTO, PARAMETERS, lambda: True)
    assert setpoint_during_delay(events) == [0, 0]
    assert events.count((40149, 0)) == 1


@pytest.mark.parametrize(
    ("mode", "setpoint"),
    [(sma.FAST_DISCHARGE, 2500), (sma.FAST_CHARGE, -2000), (sma.GRID_CHARGE, -3000), (sma.CHARGE_02C, -2560)],
)
async def test_new_driver_neutralizes_unknown_setpoint_before_any_rail_setpoint(fresh_device, mode, setpoint):
    """Grid charge, pause, restart, then a rail command: no stale value in the 2 s."""
    adapter, unit, clock = fresh_device
    events = record_rail_window(adapter, unit, clock)
    await adapter.async_apply(mode, PARAMETERS, lambda: True)
    assert setpoint_during_delay(events) == [0]
    assert raw_writes(unit)[-1] == (40149, setpoint)
    unit.writes.clear()
    await adapter.async_apply(mode, PARAMETERS, lambda: True)
    assert raw_writes(unit) == [(40151, 802), (40149, setpoint)]


async def test_automatic_clears_armed_setpoint_under_its_own_802(device):
    """Armed after an unconfirmed rail: clear inside the 802 window, before 803."""
    adapter, unit, _ = device
    await adapter.async_apply(sma.PAUSE, PARAMETERS, lambda: True)
    assert not adapter._rail_confirmed
    adapter._charge_setpoint_armed = True
    unit.writes.clear()
    await adapter.async_apply(sma.AUTO, PARAMETERS, lambda: True)
    writes = raw_writes(unit)
    assert writes[-3:] == [(40151, 802), (40149, 0), (40151, 803)]
    assert not adapter._charge_setpoint_armed
    unit.writes.clear()
    await adapter.async_apply(sma.AUTO, PARAMETERS, lambda: True)
    assert raw_writes(unit)[-2:] == [(40151, 802), (40151, 803)]
    assert not any(address == 40149 for address, _ in unit.writes)


async def test_cleanup_after_fast_discharge_clears_setpoint_before_pause(device):
    adapter, unit, _ = device

    async def fail_after_setpoint(address, values):
        if address == 40149 and sma.decode_s32(values) > 0:
            unit.on_write = None
            raise ModbusError("injected timeout after the setpoint reached the device")

    unit.on_write = fail_after_setpoint
    with pytest.raises(ModbusError):
        await adapter.async_apply(sma.FAST_DISCHARGE, PARAMETERS, lambda: True)
    writes = raw_writes(unit)
    assert writes.index((40149, 0)) < len(writes) - 1 - writes[::-1].index((40151, 803))
    assert adapter.last_mode == sma.PAUSE


async def test_cleanup_after_charge_rail_clears_negative_setpoint_before_pause(device):
    """Sourcery #208: a failed 803 in cleanup must not leave 802 with the old charge."""
    adapter, unit, _ = device

    async def fail_after_setpoint(address, values):
        if address == 40149 and sma.decode_s32(values) < 0:
            unit.on_write = None
            raise ModbusError("injected timeout after the setpoint reached the device")

    unit.on_write = fail_after_setpoint
    with pytest.raises(ModbusError):
        await adapter.async_apply(sma.GRID_CHARGE, PARAMETERS, lambda: True)
    writes = raw_writes(unit)
    assert writes.index((40149, 0)) < len(writes) - 1 - writes[::-1].index((40151, 803))
    assert not adapter._charge_setpoint_armed
    assert adapter.last_mode == sma.PAUSE


async def test_stalled_setpoint_clear_keeps_the_full_cleanup_pause(device, monkeypatch):
    adapter, unit, _ = device
    monkeypatch.setattr(sma, "DISARM_TIMEOUT_SECONDS", 0.02)

    async def fail_then_stall(address, values):
        value = sma.decode_s32(values)
        if address == 40149 and value > 0:
            raise ModbusError("injected timeout after the setpoint reached the device")
        if address == 40149 and value == 0:
            await asyncio.sleep(0.05)

    unit.on_write = fail_then_stall
    with pytest.raises(ModbusError):
        await adapter.async_apply(sma.FAST_DISCHARGE, PARAMETERS, lambda: True)
    writes = raw_writes(unit)
    # The clear was attempted, stalled past its slice, and the pause still finished.
    assert writes.index((40149, 0)) < writes.index((41259, 303))
    assert writes[-1] == (41259, 303)
    assert adapter.last_mode == sma.PAUSE
    assert adapter._discharge_setpoint_armed


async def test_setpoint_is_never_cleared_under_803(device):
    adapter, unit, _ = device
    await adapter.async_apply(sma.PAUSE, PARAMETERS, lambda: True)
    assert raw_writes(unit)[0] == (40151, 803)
    assert not adapter._rail_confirmed
    adapter._discharge_setpoint_armed = True
    unit.writes.clear()
    await adapter.async_apply(sma.GRID_CHARGE, PARAMETERS, lambda: True)
    writes = raw_writes(unit)
    # Never under 803: the clear follows the command's own acknowledged 802,
    # so the stale +W cannot discharge during the 2 s before the charge setpoint.
    assert writes.index((40149, 0)) == writes.index((40151, 802)) + 1
    assert writes[-1][0] == 40149 and writes[-1][1] < 0
    assert not adapter._discharge_setpoint_armed


async def test_setpoint_clear_follows_the_written_rail_not_the_mode(device):
    adapter, unit, _ = device
    await adapter.async_apply(sma.AUTO, {}, lambda: True)  # ends with 803
    adapter._discharge_setpoint_armed = True
    unit.writes.clear()

    async def fail_rail(address, values):
        if address == 40151 and sma.decode_s32(values) == 802:
            raise ModbusError("injected failure, 802 not confirmed")

    unit.on_write = fail_rail
    with pytest.raises(ModbusError):
        await adapter.async_apply(sma.GRID_CHARGE, PARAMETERS, lambda: True)
    assert (40149, 0) not in raw_writes(unit)
    assert adapter._discharge_setpoint_armed


async def test_cleanup_does_not_clear_setpoint_under_803(device):
    adapter, unit, _ = device
    await adapter.async_apply(sma.ONLY_CHARGE, PARAMETERS, lambda: True)
    adapter._discharge_setpoint_armed = True
    unit.writes.clear()

    async def fail_bms(address, values):
        if address == 40795:
            raise ModbusError("injected BMS failure before 802")

    unit.on_write = fail_bms
    with pytest.raises(ModbusError):
        await adapter.async_apply(sma.GRID_CHARGE, PARAMETERS, lambda: True)
    assert (40149, 0) not in raw_writes(unit)
    assert adapter._discharge_setpoint_armed


@pytest.mark.parametrize("address", [30775, 30865, 30867, 30845, 31393])
async def test_single_register_error_is_retried_once_with_a_fresh_read(device, address):
    """One transient Modbus exception must not void the balance or SoC (C3b)."""
    adapter, unit, _ = device
    await adapter.async_probe()
    unit.reads.clear()
    unit.fail_once = {address}
    values = await adapter.async_read()
    assert values["sensor.opti_house_balance_w"] == 2200
    assert values["sensor.opti_soc"] == 54
    assert values["sensor.opti_battery_power_w"] == 2000
    assert adapter.last_read_errors == {}
    assert unit.reads.count((address, 2)) == 2


async def test_persistent_register_error_is_retried_only_once(device):
    adapter, unit, _ = device
    await adapter.async_probe()
    unit.reads.clear()
    unit.fail_reads = {30865}
    values = await adapter.async_read()
    assert values["sensor.opti_house_balance_w"] is None
    assert "sensor.opti_grid_import_w" in adapter.last_read_errors
    assert unit.reads.count((30865, 2)) == 2


async def test_short_protective_pause_does_not_restart_dynamic_settling(device):
    """A pause under 60 s keeps the running settling clock (C3c)."""
    adapter, unit, clock = device
    await adapter.async_apply(sma.DYNAMIC, PARAMETERS, lambda: True)
    clock.now += 400
    await adapter.async_apply(sma.DYNAMIC, PARAMETERS, lambda: True)
    assert last_bms(unit)[40795] == 3000
    await adapter.async_apply(sma.PAUSE, PARAMETERS, lambda: True)
    clock.now += 20
    await adapter.async_apply(sma.PAUSE, PARAMETERS, lambda: True)
    clock.now += 20
    unit.writes.clear()
    await adapter.async_apply(sma.DYNAMIC, PARAMETERS, lambda: True)
    assert last_bms(unit)[40795] == 3000


async def test_short_pause_during_settling_continues_the_original_settling(device):
    adapter, unit, clock = device
    await adapter.async_apply(sma.DYNAMIC, PARAMETERS, lambda: True)
    clock.now += 200
    await adapter.async_apply(sma.PAUSE, PARAMETERS, lambda: True)
    clock.now += 30
    await adapter.async_apply(sma.DYNAMIC, PARAMETERS, lambda: True)
    assert last_bms(unit)[40795] == 500
    clock.now += 120
    await adapter.async_apply(sma.DYNAMIC, PARAMETERS, lambda: True)
    assert last_bms(unit)[40795] == 3000


@pytest.mark.parametrize("interruption", ["long_pause", "other_mode", "cleanup"])
async def test_long_or_other_interruption_restarts_dynamic_settling(device, interruption):
    adapter, unit, clock = device
    await adapter.async_apply(sma.DYNAMIC, PARAMETERS, lambda: True)
    clock.now += 400
    await adapter.async_apply(sma.DYNAMIC, PARAMETERS, lambda: True)
    if interruption == "long_pause":
        await adapter.async_apply(sma.PAUSE, PARAMETERS, lambda: True)
        clock.now += 60
    elif interruption == "other_mode":
        await adapter.async_apply(sma.PAUSE, PARAMETERS, lambda: True)
        await adapter.async_apply(sma.ONLY_DISCHARGE, PARAMETERS, lambda: True)
        await adapter.async_apply(sma.PAUSE, PARAMETERS, lambda: True)
    else:
        unit.fail_write_number = len(unit.writes) + 2
        with pytest.raises(ModbusError):
            await adapter.async_apply(sma.PAUSE, PARAMETERS, lambda: True)
        unit.fail_write_number = None
        assert adapter.last_mode == sma.PAUSE
    clock.now += 5
    await adapter.async_apply(sma.DYNAMIC, PARAMETERS, lambda: True)
    assert last_bms(unit)[40795] == 500


@pytest.mark.parametrize("address", [30051, 30053, 30057])
async def test_single_identity_register_error_is_retried_in_the_probe(device, address):
    """One Modbus exception on the serial must not take control offline."""
    adapter, unit, _ = device
    unit.fail_once = {address}
    identity = await adapter.async_probe()
    assert identity["serial_number"] == "3012345678"
    assert identity["model_id"] == 19051
    assert unit.reads.count((address, 2)) == 2


async def test_link_dropping_errors_are_not_retried_but_count_as_transport(device):
    from modbus_connection import ModbusDesyncError

    adapter, unit, _ = device
    await adapter.async_probe()
    unit.reads.clear()
    unit.fail_once, unit.fail_once_error = {30845}, ModbusDesyncError
    values = await adapter.async_read()
    assert unit.reads.count((30845, 2)) == 1
    assert "transport" in adapter.last_read_errors
    assert values["sensor.opti_soc"] is None
    # The backend dropped the link: no further register is read this cycle.
    assert unit.reads[-1] == (30845, 2)


async def test_desync_on_an_identity_register_is_not_retried(device):
    from modbus_connection import ModbusDesyncError

    adapter, unit, _ = device
    unit.fail_once, unit.fail_once_error = {30053}, ModbusDesyncError
    with pytest.raises(ModbusDesyncError):
        await adapter.async_probe()
    assert unit.reads.count((30053, 2)) == 1


async def _probed(device):
    adapter, unit, clock = device

    async def no_time(seconds):
        await asyncio.sleep(0)

    adapter._sleep = no_time
    await adapter.async_probe()
    return adapter, unit, clock


def _windows(unit):
    bms = last_bms(unit)
    return tuple(bms[address] for address in (40793, 40795, 40797, 40799))


async def test_command_signature_ignores_parameters_without_register_effect(device):
    adapter, _, _ = await _probed(device)
    base = dict(PARAMETERS, max_soc=90)
    changed = dict(base, charge_power_w=9000, charge_setpoint_w=9000, discharge_setpoint_w=9000,
                   min_charge_w=900, max_charge_w=9000, min_discharge_w=900,
                   max_discharge_w=9000, capacity_wh=99000, max_soc=50)
    assert adapter.command_signature(sma.PAUSE, base) == adapter.command_signature(sma.PAUSE, changed)
    for mode in sma.MODES:
        if mode != sma.PAUSE:
            assert adapter.command_signature(mode, base) != adapter.command_signature(mode, changed), mode
        # Max-SoC is never written by the SMA driver.
        assert adapter.command_signature(mode, base) == adapter.command_signature(mode, dict(base, max_soc=50))
    assert (adapter.command_signature(sma.ONLY_DISCHARGE, base)
            == adapter.command_signature(sma.ONLY_DISCHARGE, dict(base, charge_power_w=10, min_charge_w=0)))
    # The model rating clamp (10 kW) applies before comparison.
    assert (adapter.command_signature(sma.FAST_CHARGE, dict(base, charge_setpoint_w=20000))
            == adapter.command_signature(sma.FAST_CHARGE, dict(base, charge_setpoint_w=30000)))


async def test_pv_surplus_only_flag_has_no_sma_register_effect(device):
    """#283: the Huawei grid charging flag changes neither SMA plan nor signature."""
    adapter, _, _ = await _probed(device)
    flagged = dict(PARAMETERS, pv_surplus_only=1.0)
    for mode in sma.MODES:
        assert adapter._parameters(mode, flagged) == adapter._parameters(mode, PARAMETERS), mode
        assert adapter.command_signature(mode, flagged) == adapter.command_signature(mode, PARAMETERS), mode


@pytest.mark.parametrize(
    "mode,key,before,after,same",
    [
        (sma.DYNAMIC, "charge_power_w", 3000, 3020, True),
        (sma.DYNAMIC, "charge_power_w", 3000, 3060, False),
        (sma.DYNAMIC, "min_discharge_w", 0, 20, False),  # zero/non-zero is exact
        (sma.ONLY_CHARGE, "charge_power_w", 210, 190, False),  # crossing the floor
        (sma.GRID_CHARGE, "charge_power_w", 3000, 3010, True),
        (sma.CHARGE_02C, "capacity_wh", 12800, 12850, True),
        (sma.CHARGE_02C, "capacity_wh", 12800, 13200, False),
    ],
)
async def test_command_signature_quantizes_power_but_keeps_window_structure(
    device, mode, key, before, after, same
):
    adapter, _, clock = await _probed(device)
    if mode == sma.DYNAMIC:
        await adapter.async_apply(sma.DYNAMIC, PARAMETERS, lambda: True)
        clock.now += sma.SETTLING_SECONDS
    first = adapter.command_signature(mode, dict(PARAMETERS, **{key: before}))
    second = adapter.command_signature(mode, dict(PARAMETERS, **{key: after}))
    assert (first == second) is same


async def test_command_signature_includes_the_active_settling_cap(device):
    """Review repro: settling cap 500 W, target 1000 W, floor 490 vs 510 W."""
    adapter, unit, clock = await _probed(device)
    await adapter.async_apply(sma.DYNAMIC, PARAMETERS, lambda: True)
    clock.now += 100
    low = dict(PARAMETERS, charge_power_w=1000, min_charge_w=490)
    high = dict(PARAMETERS, charge_power_w=1000, min_charge_w=510)
    assert adapter.command_signature(sma.DYNAMIC, low) != adapter.command_signature(sma.DYNAMIC, high)
    await adapter.async_apply(sma.DYNAMIC, low, lambda: True)
    assert _windows(unit)[:2] == (490, 500)
    # A floor above the cap is dropped; it must not close the window.
    await adapter.async_apply(sma.DYNAMIC, high, lambda: True)
    assert _windows(unit)[:2] == (0, 500)
    # The end of the settling cap is a new command by itself.
    during = adapter.command_signature(sma.DYNAMIC, low)
    clock.now += sma.SETTLING_SECONDS
    assert adapter.command_signature(sma.DYNAMIC, low) != during


@pytest.mark.parametrize("mode", [sma.ONLY_CHARGE, sma.DYNAMIC])
@pytest.mark.parametrize(
    "target,floor,expected",
    [
        (256, 200, (200, 256)),
        (256, 256, (0, 256)),
        (256, 300, (0, 256)),  # balancing taper below the configured minimum
        (0, 300, (0, 0)),  # no charge power still means a closed window
    ],
)
async def test_minimum_charge_power_never_closes_the_charge_window(
    device, mode, target, floor, expected
):
    adapter, unit, _ = await _probed(device)
    params = dict(PARAMETERS, charge_power_w=target, min_charge_w=floor)
    await adapter.async_apply(mode, params, lambda: True)
    assert _windows(unit)[:2] == expected


@pytest.mark.parametrize("mode", [sma.PAUSE, sma.ONLY_DISCHARGE])
async def test_charge_lock_stays_closed_with_a_minimum_above_the_target(device, mode):
    adapter, unit, _ = await _probed(device)
    params = dict(PARAMETERS, charge_power_w=256, min_charge_w=300)
    await adapter.async_apply(mode, params, lambda: True)
    assert _windows(unit)[:2] == (0, 0)


async def test_minimum_above_the_settling_cap_returns_after_settling(device):
    adapter, unit, clock = await _probed(device)
    params = dict(PARAMETERS, charge_power_w=3000, min_charge_w=600)
    await adapter.async_apply(sma.DYNAMIC, params, lambda: True)
    assert _windows(unit)[:2] == (0, 500)
    clock.now += sma.SETTLING_SECONDS
    await adapter.async_apply(sma.DYNAMIC, params, lambda: True)
    assert _windows(unit)[:2] == (600, 3000)


async def test_equal_signatures_mean_equal_register_structure_during_settling(device):
    adapter, unit, clock = await _probed(device)
    await adapter.async_apply(sma.DYNAMIC, PARAMETERS, lambda: True)
    clock.now += 50
    seen = {}
    for target in (0, 300, 480, 490, 500, 510, 520, 1000, 3000):
        for floor in (0, 10, 200, 470, 490, 500, 510, 530, 1000):
            params = dict(PARAMETERS, charge_power_w=target, min_charge_w=floor)
            signature = adapter.command_signature(sma.DYNAMIC, params)
            await adapter.async_apply(sma.DYNAMIC, params, lambda: True)
            windows = _windows(unit)
            structure = tuple(value > 0 for value in windows)
            if signature in seen:
                assert seen[signature][0] == structure, (params, windows, seen[signature])
                assert all(abs(a - b) < 50 for a, b in zip(seen[signature][1], windows, strict=True))
            else:
                seen[signature] = (structure, windows)
    assert clock.now - 1000 < sma.SETTLING_SECONDS  # still inside the settling phase


async def test_command_signature_of_invalid_or_unverified_input_stays_exact(device):
    adapter, _, _ = device
    # Model not verified yet: no clamp known, compare exactly.
    assert adapter.command_signature(sma.PAUSE, PARAMETERS)[0] == "exact"
    await adapter.async_probe()
    bad = dict(PARAMETERS, charge_power_w=float("nan"))
    assert adapter.command_signature(sma.DYNAMIC, bad) != adapter.command_signature(sma.DYNAMIC, PARAMETERS)
    assert adapter.command_signature(sma.DYNAMIC, bad)[0] == "exact"


@pytest.mark.parametrize("error", ["ModbusConnectionError", "ModbusDesyncError", "ModbusTimeoutError"])
async def test_link_error_on_the_serial_is_not_a_missing_serial(device, error):
    import modbus_connection

    adapter, unit, _ = device
    unit.fail_once, unit.fail_once_error = {30057}, getattr(modbus_connection, error)
    with pytest.raises(unit.fail_once_error):
        await adapter.async_probe()
    assert unit.reads.count((30057, 2)) == 1


async def test_unreadable_serial_without_link_error_still_reports_none(device):
    adapter, unit, _ = device
    unit.fail_reads = {30057}
    identity = await adapter.async_probe()
    assert identity["serial_number"] is None
    assert unit.reads.count((30057, 2)) == 2


async def test_single_status_error_is_retried_in_probe_and_write_gate(device):
    adapter, unit, _ = device
    unit.fail_once = {33003}
    identity = await adapter.async_probe()
    assert identity["inverter_status"] == 235
    unit.reads.clear()
    unit.fail_once = {33003}
    await adapter.async_apply(sma.PAUSE, PARAMETERS, lambda: True)
    assert unit.reads.count((33003, 2)) == 2
    assert last_bms(unit)[41259] == 303


async def test_status_gate_never_retries_a_link_error(device):
    from modbus_connection import ModbusDesyncError

    adapter, unit, _ = device
    await adapter.async_probe()
    unit.reads.clear()
    unit.fail_once, unit.fail_once_error = {33003}, ModbusDesyncError
    with pytest.raises(ModbusDesyncError):
        await adapter.async_apply(sma.PAUSE, PARAMETERS, lambda: True)
    assert unit.reads.count((33003, 2)) == 1
    assert not unit.writes


@pytest.mark.parametrize("mode", [sma.FAST_CHARGE, sma.FAST_DISCHARGE, sma.GRID_CHARGE, sma.CHARGE_02C])
async def test_rail_signature_follows_registers_actually_rewritten(device, mode):
    """A repeat of an active rail writes only 802 and the setpoint."""
    adapter, unit, _ = await _probed(device)
    await adapter.async_apply(mode, PARAMETERS, lambda: True)
    before = adapter.command_signature(mode, PARAMETERS)
    limits = dict(PARAMETERS, max_charge_w=9000, max_discharge_w=7000)
    assert adapter.command_signature(mode, limits) == before
    unit.writes.clear()
    await adapter.async_apply(mode, limits, lambda: True)
    assert {address for address, _ in unit.writes} <= {40151, 40149}
    # A limit that clamps the effective setpoint is still a new command.
    clamped = dict(PARAMETERS, max_charge_w=1000, max_discharge_w=1000)
    assert adapter.command_signature(mode, clamped) != before
