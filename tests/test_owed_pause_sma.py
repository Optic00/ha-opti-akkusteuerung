"""An SMA pause that could not be confirmed is kept, reported and caught up."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util.file import WriteError

from custom_components.opti_akku.coordinator import OptiCoordinator
from custom_components.opti_akku.device import StaleCommandError
from custom_components.opti_akku.engine import StrategyEngine
from tests.test_coordinator import _huawei_coordinator, coordinator, device, entry, raises_translated  # noqa: F401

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
            coordinator._owe_pause()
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
                                     "pause_binding": ["127.0.0.1", 15020, 3, "123456789"]})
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


async def test_debt_without_a_configured_serial_follows_the_inverter_read(hass, entry):  # noqa: F811
    """Nothing configured: the owed pause waits for its device, not for its address."""
    stored = {"write_enabled": False, "pause_pending": True,
              "pause_binding": ["127.0.0.1", 15020, 3, "987654321"]}
    c = await restored(hass, entry, stored)
    assert (await cycles(c, 3))["pause_pending"] is True
    assert modes(c) == []
    c.device.async_probe.return_value = {**c.device.async_probe.return_value, "serial_number": "987654321"}
    assert (await cycles(c, 1))["pause_pending"] is False
    assert modes(c) == [PAUSE]
    await c.async_stop()


async def test_debt_names_the_serial_read_from_the_device(coordinator):  # noqa: F811
    assert coordinator.entry.data.get("serial_number") is None
    await controlling(coordinator)
    assert coordinator._stored_data()["pause_binding"][3] == "123456789"


async def test_debt_of_an_unknown_device_is_neither_written_nor_dropped(hass, entry):  # noqa: F811
    hass.config_entries.async_update_entry(entry, data={**entry.data, "serial_number": "123456789"})
    c = await restored(hass, entry, {"write_enabled": False, "pause_pending": True,
                                     "pause_binding": ["127.0.0.1", 15020, 3, None]})
    assert (await cycles(c, 3))["pause_pending"] is True
    assert modes(c) == []
    await c.async_set_write_enabled(True)  # Never locks the user out.
    await c.async_set_write_enabled(False)
    assert not c._pause_pending
    await c.async_stop()


async def test_restored_control_names_its_device_before_the_first_command(hass, entry):  # noqa: F811
    c = await restored(hass, entry, {"write_enabled": True, "writer_binding": ["127.0.0.1", 15020, 3, None]})
    assert c.write_enabled
    saved, write = [], c._store.async_save

    async def save(data):
        saved.append((data["pause_binding"][3], len(modes(c))))
        await write(data)

    c._store.async_save = save
    await cycles(c, 1)
    assert saved[0] == ("123456789", 0)
    await c.async_stop()


@pytest.mark.parametrize("change", ["serial", "single_writer", "none"])
async def test_catch_up_rechecks_device_and_permission_before_writing(hass, coordinator, change):  # noqa: F811
    await controlling(coordinator)
    coordinator.write_enabled = False
    allowed = []

    async def apply(_mode, _params, is_current):
        if change == "serial":
            coordinator._identity = {**coordinator._identity, "serial_number": "987654321"}
        elif change == "single_writer":
            hass.config_entries.async_update_entry(
                coordinator.entry, options={**coordinator.entry.options, "single_writer_confirmed": False})
        allowed.append(is_current())
        if not allowed[-1]:
            raise StaleCommandError("superseded")

    coordinator.device.async_apply.side_effect = apply
    await coordinator._async_finish_pause(catch_up=True)
    assert allowed == [change == "none"]
    assert coordinator._pause_pending is (change != "none")


async def test_unload_waits_for_a_running_disable_pause(coordinator):  # noqa: F811
    await controlling(coordinator)
    entered, release = asyncio.Event(), asyncio.Event()

    async def apply(*_args):
        entered.set()
        await release.wait()

    coordinator.device.async_apply.side_effect = apply
    disabling = asyncio.create_task(coordinator.async_set_write_enabled(False))
    await asyncio.wait_for(entered.wait(), 2)
    stopping = asyncio.create_task(coordinator.async_stop())
    await asyncio.sleep(0.05)
    assert not coordinator._device_released
    release.set()
    await asyncio.wait_for(asyncio.gather(disabling, stopping), 5)
    assert coordinator._device_released
    assert not coordinator._pause_pending
    assert modes(coordinator) == [PAUSE]


async def test_no_command_before_the_debt_is_saved(coordinator):  # noqa: F811
    await cycles(coordinator, 2)
    await coordinator.async_set_setting("input_boolean.akku_opti_automatik", True)
    await coordinator.async_set_mode(FAST_CHARGE)
    entered, release, saved = asyncio.Event(), asyncio.Event(), []
    write = coordinator._store.async_save

    async def save(data):
        saved.append(data)
        entered.set()
        await release.wait()
        await write(data)

    coordinator._store.async_save = save
    enabling = asyncio.create_task(coordinator.async_set_write_enabled(True))
    await asyncio.wait_for(entered.wait(), 2)
    data = await cycles(coordinator, 2)
    assert modes(coordinator) == []
    assert data["pause_pending"] is False
    assert saved[0]["pause_pending"] is True
    release.set()
    await asyncio.wait_for(enabling, 5)
    assert coordinator.write_enabled
    assert modes(coordinator)[-1] == FAST_CHARGE


async def test_disable_during_the_enable_save_wins(coordinator):  # noqa: F811
    await cycles(coordinator, 2)
    entered, release = asyncio.Event(), asyncio.Event()

    async def save(_data):
        entered.set()
        await release.wait()

    coordinator._store.async_save = save
    enabling = asyncio.create_task(coordinator.async_set_write_enabled(True))
    await asyncio.wait_for(entered.wait(), 2)
    disabling = asyncio.create_task(coordinator.async_set_write_enabled(False))
    await asyncio.sleep(0)
    release.set()
    await asyncio.wait_for(asyncio.gather(enabling, disabling), 5)
    assert not coordinator.write_enabled
    assert coordinator._stored_data()["pause_pending"] is False
    assert modes(coordinator) == []


async def test_pause_reads_the_serial_number_again_before_writing(coordinator):  # noqa: F811
    """The inverter was replaced after the last cycle."""
    await controlling(coordinator)
    coordinator.device.async_probe.return_value = {
        **coordinator.device.async_probe.return_value, "serial_number": "987654321"}
    await coordinator.async_set_write_enabled(False)
    assert modes(coordinator) == []
    assert coordinator._stored_data()["pause_pending"] is True


async def test_active_control_never_moves_to_a_replacement(coordinator):  # noqa: F811
    assert coordinator.entry.data.get("serial_number") is None
    await controlling(coordinator)
    coordinator.device.async_probe.return_value = {
        **coordinator.device.async_probe.return_value, "serial_number": "987654321"}
    data = await cycles(coordinator, 3)
    assert modes(coordinator) == []
    assert data["identity_mismatch"] is True
    assert coordinator._stored_data()["pause_binding"][3] == "123456789"
    # Switching permission off and on again accepts the replacement.
    await coordinator.async_set_write_enabled(False)
    await cycles(coordinator, 2)
    assert modes(coordinator) == []
    await coordinator.async_set_write_enabled(True)
    assert coordinator._stored_data()["pause_binding"][3] == "987654321"
    assert modes(coordinator)[-1] == FAST_CHARGE


async def failing_write(_data):
    raise WriteError("disk full")


async def test_enable_is_refused_when_the_debt_cannot_be_saved(coordinator):  # noqa: F811
    await cycles(coordinator, 2)
    with patch.object(coordinator._store, "_async_write_data", new=failing_write):
        with raises_translated(HomeAssistantError, "state_not_saved"):
            await coordinator.async_set_write_enabled(True)
    await cycles(coordinator, 2)
    assert not coordinator.write_enabled
    assert modes(coordinator) == []


@pytest.mark.parametrize("failure", ["cancelled", "disk"])
async def test_failed_save_of_a_restored_debt_is_repeated_before_any_command(hass, entry, failure):  # noqa: F811
    c = await restored(hass, entry, {"write_enabled": True, "writer_binding": ["127.0.0.1", 15020, 3, None]})
    if failure == "cancelled":
        with patch.object(c._store, "async_save", side_effect=asyncio.CancelledError):
            with pytest.raises(asyncio.CancelledError):
                await c._async_update_data()
    else:
        with patch.object(c._store, "_async_write_data", new=failing_write):
            await cycles(c, 1)
    assert modes(c) == []
    assert c._pause_serial() is None
    await cycles(c, 1)
    assert c._pause_serial() == "123456789"
    await c.async_stop()


async def test_device_change_during_the_enable_save_is_refused(coordinator):  # noqa: F811
    await cycles(coordinator, 2)
    write = coordinator._store.async_save

    async def save(data):
        await write(data)
        coordinator._identity = {**coordinator._identity, "serial_number": "987654321"}

    with patch.object(coordinator._store, "async_save", new=save):
        with raises_translated(HomeAssistantError, "device_identity_changed"):
            await coordinator.async_set_write_enabled(True)
    assert not coordinator.write_enabled


async def test_late_disable_does_not_reopen_a_confirmed_unload_pause(coordinator):  # noqa: F811
    await controlling(coordinator)
    await coordinator.async_stop()
    assert not coordinator.pause_unconfirmed
    await coordinator.async_set_write_enabled(False)
    assert not coordinator.pause_unconfirmed
    assert modes(coordinator) == [PAUSE]


async def test_huawei_enable_and_stop_during_a_running_pause(coordinator):  # noqa: F811
    await cycles(coordinator, 2)
    type(coordinator.device).PHASED = True  # Mocks have a class of their own.
    coordinator.write_enabled = True
    coordinator._owe_pause()
    entered, release = asyncio.Event(), asyncio.Event()

    async def shutdown():
        entered.set()
        await release.wait()

    coordinator.device.async_shutdown_control = AsyncMock(side_effect=shutdown)
    disabling = asyncio.create_task(coordinator.async_set_write_enabled(False))
    await asyncio.wait_for(entered.wait(), 2)
    enabling = asyncio.create_task(coordinator.async_set_write_enabled(True))
    while not coordinator.write_enabled:
        await asyncio.sleep(0.01)
    stopping = asyncio.create_task(coordinator.async_stop())
    release.set()
    await asyncio.wait_for(asyncio.gather(disabling, enabling, stopping, return_exceptions=True), 5)
    assert coordinator._device_released
    # The new session got its own pause; the older one did not settle its debt.
    assert coordinator.device.async_shutdown_control.await_count == 2


async def test_permission_stays_with_its_inverter_across_a_clean_restart(hass, entry):  # noqa: F811
    """The pause was confirmed on stop, so only the permission names the device."""
    first = OptiCoordinator(hass, entry, device(), await hass.async_add_executor_job(StrategyEngine))
    await first.async_restore()
    await controlling(first)
    await first.async_stop()
    assert not first._pause_pending

    second = OptiCoordinator(hass, entry, device(), await hass.async_add_executor_job(StrategyEngine))
    second.device.async_probe.return_value = {
        **second.device.async_probe.return_value, "serial_number": "987654321"}
    await second.async_restore()
    assert second.write_enabled
    data = await cycles(second, 3)
    assert modes(second) == []
    assert data["identity_mismatch"] is True
    second.device.async_probe.return_value["serial_number"] = "123456789"
    await cycles(second, 3)
    assert modes(second)
    await second.async_stop()


@pytest.mark.parametrize("phased", [False, True])
async def test_restored_control_waits_until_its_debt_is_saved(hass, entry, phased):  # noqa: F811
    hass.config_entries.async_update_entry(entry, data={**entry.data, "serial_number": "123456789"})
    c = OptiCoordinator(hass, entry, device(), await hass.async_add_executor_job(StrategyEngine))
    type(c.device).PHASED = phased  # Mocks have a class of their own.
    c._store.async_load = AsyncMock(return_value={"write_enabled": True, "writer_binding": c._writer_binding})
    with patch.object(c._store, "_async_write_data", new=failing_write):
        await c.async_restore()
        data = await cycles(c, 2)
        # Switching on again is no way around the failed save.
        with raises_translated(HomeAssistantError, "control_waits_for_save"):
            await c.async_set_write_enabled(True)
    assert data["state_unsaved"] is True
    assert modes(c) == []
    assert data["last_error"].startswith("Zustand nicht gespeichert")
    data = await cycles(c, 1)
    assert modes(c)
    assert data["last_error"] is None
    await c.async_stop()


async def test_old_matching_state_does_not_hide_a_failed_write(coordinator):  # noqa: F811
    await cycles(coordinator, 2)
    coordinator._owe_pause()
    await coordinator._store.async_save(coordinator._stored_data())
    with patch.object(coordinator._store, "_async_write_data", new=failing_write):
        assert not await coordinator._async_save_debt(coordinator._pause_binding)
    assert await coordinator._async_save_debt(coordinator._pause_binding)


async def test_replaced_inverter_is_released_for_another_entry(coordinator, hass):  # noqa: F811
    await cycles(coordinator, 1)
    coordinator.device.async_probe.return_value = {
        **coordinator.device.async_probe.return_value, "serial_number": "987654321"}
    await cycles(coordinator, 1)
    assert hass.data["opti_akku_serial_owners"] == {"987654321": coordinator.entry.entry_id}


async def test_unreadable_serial_number_is_named_as_such(coordinator):  # noqa: F811
    await controlling(coordinator)
    coordinator.device.async_probe.return_value = {
        **coordinator.device.async_probe.return_value, "serial_number": None}
    with patch.object(coordinator, "async_refresh", new=AsyncMock()):
        await coordinator.async_set_write_enabled(False)
    assert modes(coordinator) == []
    assert "Seriennummer nicht lesbar" in coordinator._last_error
    assert coordinator._pause_pending


async def test_unsaved_disable_is_reported_and_repeated(coordinator):  # noqa: F811
    """Otherwise a restart would silently bring write access back."""
    await controlling(coordinator)
    with patch.object(coordinator._store, "_async_write_data", new=failing_write):
        await coordinator.async_set_write_enabled(False)
        assert (await cycles(coordinator, 1))["state_unsaved"] is True
    assert (await cycles(coordinator, 2))["state_unsaved"] is False
    stored = await Store(coordinator.hass, 1, coordinator._store.key, private=True).async_load()
    assert stored["write_enabled"] is False


async def test_huawei_sends_not_even_a_pause_before_the_debt_is_saved(hass, entry):  # noqa: F811
    c, dev = await _huawei_coordinator(hass, entry)
    try:
        c._debt_saved = False
        c._last_signature = c._last_apply = c._applied_mode = None
        dev.last_read_errors = {"grid_power_w": "missing_or_stale"}
        with patch.object(c._store, "_async_write_data", new=failing_write):
            assert (await c._async_update_data())["state_unsaved"] is True
            assert not c._failsafe_pause_possible({"write_ready": True})
        dev.async_apply.assert_not_awaited()
        await c._async_update_data()
        assert [call.args[0] for call in dev.async_apply.await_args_list] == [PAUSE]
    finally:
        await c.async_stop()


async def test_disable_names_a_debt_restored_without_a_serial(hass, entry):  # noqa: F811
    c = await restored(hass, entry, {"write_enabled": True, "writer_binding": ["127.0.0.1", 15020, 3, None]})
    with patch.object(c, "_async_record_debt", new=AsyncMock(return_value=False)):
        await cycles(c, 1)
        assert c._pause_serial() is None
        await c.async_set_write_enabled(False)
    assert modes(c) == [PAUSE]
    assert not c._pause_pending
    await c.async_stop()


async def test_unreadable_store_counts_as_unsaved(coordinator):  # noqa: F811
    coordinator._owe_pause()
    with patch.object(Store, "async_load", side_effect=HomeAssistantError("unreadable")):
        assert not await coordinator._async_save_debt(coordinator._pause_binding)
    assert await coordinator._async_save_debt(coordinator._pause_binding)


async def test_unreadable_configured_serial_is_no_replacement(hass, entry):  # noqa: F811
    hass.config_entries.async_update_entry(entry, data={**entry.data, "serial_number": "123456789"})
    c = await restored(hass, entry, {})
    c.device.async_probe.return_value = {**c.device.async_probe.return_value, "serial_number": None}
    data = await cycles(c, 1)
    assert data["online"] is False
    assert data["identity_mismatch"] is False
    await c.async_stop()
