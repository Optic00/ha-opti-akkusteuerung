"""An SMA pause that could not be confirmed is kept, reported and caught up."""

from unittest.mock import AsyncMock

import pytest

from custom_components.opti_akku.coordinator import OptiCoordinator
from custom_components.opti_akku.device import StaleCommandError
from custom_components.opti_akku.engine import StrategyEngine
from tests.test_coordinator import coordinator, device, entry  # noqa: F401

FAST_CHARGE = "Akku schnell Laden"
PAUSE = "Akku Pause"


def modes(c):
    return [call.args[0] for call in c.device.async_apply.await_args_list]


async def cycles(c, count):
    for _ in range(count):
        data = await c._async_update_data()
    return data


async def controlling(c):
    """Active forced charging, as a user would have set it."""
    await cycles(c, 1)
    await c.async_set_setting("input_boolean.akku_opti_automatik", True)
    await c.async_set_write_enabled(True)
    await c.async_set_mode(FAST_CHARGE)
    await cycles(c, 2)
    assert modes(c)[-1] == FAST_CHARGE
    c.device.async_apply.reset_mock()


async def test_offline_disable_is_reported_and_caught_up(coordinator):  # noqa: F811
    await controlling(coordinator)
    assert coordinator.data["pause_pending"] is False  # Active control is no incident.
    coordinator.device.async_read.side_effect = OSError("offline")
    await cycles(coordinator, 1)
    coordinator.device.async_apply.reset_mock()
    await coordinator.async_set_write_enabled(False)
    assert modes(coordinator) == []
    assert coordinator._stored_data()["pause_pending"] is True
    assert (await cycles(coordinator, 1))["pause_pending"] is True

    coordinator.device.async_read.side_effect = None
    data = await cycles(coordinator, 4)
    assert modes(coordinator) == [PAUSE]  # Once, not every cycle.
    assert data["pause_pending"] is False
    assert data["write_enabled"] is False
    assert coordinator._stored_data()["pause_pending"] is False


async def test_failed_disable_pause_is_retried_after_two_minutes(coordinator):  # noqa: F811
    await controlling(coordinator)
    coordinator.device.async_apply.side_effect = OSError("timeout")
    await coordinator.async_set_write_enabled(False)
    data = await cycles(coordinator, 3)
    assert modes(coordinator) == [PAUSE]
    assert data["pause_pending"] is True
    assert data["last_error"].startswith("Pause beim Abschalten nicht bestätigt: OSError")

    coordinator.device.async_apply.side_effect = None
    coordinator._pause_retry_at -= 120
    data = await cycles(coordinator, 1)
    assert modes(coordinator) == [PAUSE, PAUSE]
    assert data["pause_pending"] is False
    assert data["last_error"] is None


async def test_catch_up_waits_until_the_inverter_accepts_writes(coordinator):  # noqa: F811
    await controlling(coordinator)
    coordinator.device.async_read.side_effect = OSError("offline")
    await cycles(coordinator, 1)
    await coordinator.async_set_write_enabled(False)
    coordinator.device.async_apply.reset_mock()
    coordinator.device.async_read.side_effect = None
    coordinator.device.async_read.return_value["sensor.opti_inverter_status"] = 303
    assert (await cycles(coordinator, 3))["pause_pending"] is True
    assert modes(coordinator) == []
    coordinator.device.async_read.return_value["sensor.opti_inverter_status"] = 235
    assert (await cycles(coordinator, 3))["pause_pending"] is False
    assert modes(coordinator) == [PAUSE]


async def test_enabling_during_the_catch_up_keeps_the_new_debt(coordinator):  # noqa: F811
    await controlling(coordinator)
    for outcome in (None, StaleCommandError("superseded")):
        coordinator.write_enabled = False
        coordinator._owe_pause()

        async def apply(*_args, outcome=outcome):
            coordinator.write_enabled = True
            if outcome:
                raise outcome

        coordinator.device.async_apply.side_effect = apply
        await coordinator._async_finish_pause()
        assert coordinator._pause_pending
        assert coordinator._last_error is None


async def test_enabling_again_drops_no_control_and_needs_no_pause(coordinator):  # noqa: F811
    await controlling(coordinator)
    coordinator.device.async_apply.side_effect = OSError("timeout")
    await coordinator.async_set_write_enabled(False)
    coordinator.device.async_apply.side_effect = None
    await coordinator.async_set_write_enabled(True)
    coordinator.device.async_apply.reset_mock()
    data = await cycles(coordinator, 2)
    assert PAUSE not in modes(coordinator)
    assert data["pause_pending"] is False


async def restored(hass, entry, stored):  # noqa: F811
    result = OptiCoordinator(hass, entry, device(), await hass.async_add_executor_job(StrategyEngine))
    result._store.async_load = AsyncMock(return_value=stored)
    result._store.async_save = AsyncMock()
    await result.async_restore()
    return result


@pytest.mark.parametrize("host", ["127.0.0.1", "192.0.2.9"])
async def test_debt_survives_a_restart_and_a_new_address(hass, entry, host):  # noqa: F811
    hass.config_entries.async_update_entry(entry, data={**entry.data, "serial_number": "123456789"})
    c = await restored(hass, entry, {
        "write_enabled": False, "pause_pending": True, "pause_binding": [host, 15020, 3, "123456789"]})
    assert (await cycles(c, 3))["pause_pending"] is False
    assert modes(c) == [PAUSE]
    await c.async_stop()


async def test_debt_of_a_replaced_inverter_is_named_but_never_blocks(hass, entry):  # noqa: F811
    hass.config_entries.async_update_entry(entry, data={**entry.data, "serial_number": "123456789"})
    c = await restored(hass, entry, {
        "write_enabled": False, "pause_pending": True, "pause_binding": ["192.0.2.9", 502, 3, "987654321"]})
    assert "anderen Wechselrichter" in c._last_error
    await cycles(c, 3)
    assert modes(c) == []
    await c.async_set_write_enabled(True)
    assert c.write_enabled
    await c.async_stop()


async def test_unconfirmed_single_writer_blocks_the_catch_up(hass, entry):  # noqa: F811
    hass.config_entries.async_update_entry(entry, options={**entry.options, "single_writer_confirmed": False})
    c = await restored(hass, entry, {"write_enabled": False, "pause_pending": True,
                                     "pause_binding": ["127.0.0.1", 15020, 3, None]})
    assert (await cycles(c, 3))["pause_pending"] is True
    assert modes(c) == []
    await c.async_stop()


async def test_offline_stop_keeps_the_debt_for_the_next_start(coordinator):  # noqa: F811
    await controlling(coordinator)
    coordinator.device.async_read.side_effect = OSError("offline")
    await cycles(coordinator, 1)
    await coordinator.async_stop()
    assert coordinator.pause_unconfirmed
    assert coordinator._stored_data()["pause_pending"] is True
