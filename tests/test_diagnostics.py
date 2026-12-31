"""Tests for privacy-bounded config-entry diagnostics."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.opti_akku.decision_log import DecisionLog
from custom_components.opti_akku.diagnostics import async_get_config_entry_diagnostics


def config_entry(hass):
    """Create a private-looking entry so the test can detect accidental leaks."""
    entry = MockConfigEntry(
        domain="opti_akku",
        title="Private inverter title",
        data={
            "host": "192.0.2.44",
            "port": 502,
            "unit_id": 3,
            "serial_number": "3012345678",
            "huawei_entry_id": "private-entry-id",
        },
        options={
            "sources": {
                "house_consumption": "sensor.private_house_meter",
                "forecast_today": "sensor.pv",
            },
            "ev_preparation": {"enabled": True, "soc_entity": "sensor.private_car_soc"},
            "price_provider": "tibber",
            "tibber_entry_id": "private-tibber-entry",
        },
    )
    return entry


async def test_diagnostics_reports_health_without_private_bindings(hass):
    entry = config_entry(hass)
    private_entity = "sensor.private_house_meter"
    log = DecisionLog()
    log.record(datetime.now(UTC), {"mode": "Akku Pause", "reason": f"Quelle {private_entity} fehlt",
                                   "online": True, "states": {"sensor.opti_soc": 12.0}})
    entry.runtime_data = SimpleNamespace(
        shadow_mode=True,
        strategy_enabled=True,
        decision_log=log,
        data={
            "online": True,
            "write_enabled": False,
            "connection_status": {"status": "ready", "write_ready": True},
            "command_result_this_update": "not_attempted",
            "command_confirmation": "idle_or_confirmed",
            "command_evidence": {
                "status": "completed",
                "execution_basis": "modbus_write_sequence",
                "setpoint_readback": "not_supported",
                "setpoint_readback_limitation": "bms_and_setpoints_not_read_back",
                "physical_effect": "not_verified",
                "block_observation": "not_assessed",
                "safe_phase_completed": False,
                "observed_battery_power_w": -1234,
                "execution_completed_at": "2026-09-15T20:00:00+00:00",
            },
            "control_release": "not_supported",
            "identity": {
                "model": "STP10.0-3SE-40",
                "model_id": 9340,
                "serial_number": "3012345678",
                "max_power_w": 10000,
            },
            "source_errors": {
                f"plant:{private_entity}": "missing_or_stale",
                "forecast_today": "invalid_value",
                private_entity: "invalid_value",
            },
            "device_errors": {"register_30845": "timeout"},
            "last_error": f"Failed source {private_entity}",
            "notification_error": "notify.mobile_app_private_phone",
            "reserve_plan": {"status": "planned", "required_soc": 47.2},
            "operating_report": {
                "status": "collecting", "totals": {"house": 99}, "write_failures": 1,
                "incidents": [{"at": "2026-11-23T01:00:00+00:00", "kind": "write_failed"},
                              {"at": "2026-11-23T02:00:00+00:00", "kind": []}],
                "last_control": {"reason": f"Quelle {private_entity}"},
                "last_peak": {"started_at": "2026-11-22T17:00:00+00:00", "plan_at_start": {"x": 1},
                              "house_energy_kwh": 4.2, "end_reason": ["x"]},
            },
            "demand_forecast": {
                "status": "ready",
                "history": [1, 2, 3],
                "strategy_comparison": {
                    "status": "learning",
                    "observation_only": True,
                    "blocks": {
                        "remaining_day": {
                            "status": "learning",
                            "reason": "historical_prior_used",
                            "profile_energy_kwh": 12.345,
                            "window_hours": 7,
                            "profile_sources": {"private-source": {"kwh": 12.345}},
                        },
                        "tomorrow": {
                            "status": "data_missing",
                            "reason": "pv_forecast_missing",
                        },
                    },
                },
            },
            "ev_preparation": {"status": "away", "vehicle": "private-car"},
            "source_observation": {"status": "warming_up", "entities": [private_entity]},
            "standby_reserve": {"status": "holding", "reserve_soc": 3.0,
                                "grid_charge": {"status": "planned", "at": "2026-11-15T01:00:00+00:00"}},
            "ambitious_precharge": {"status": "active", "action": "charge", "target_soc": 56.0,
                                    "slots": ["2026-11-15T01:00:00+00:00"], "controls_battery": True},
            "shadow_status": "recording",
            "shadow_summary": {
                "blocked_write_attempts": 2,
                "reference_entity": "select.private_legacy_mode",
            },
        },
    )
    result = await async_get_config_entry_diagnostics(hass, entry)

    assert result["configuration"] == {
        "backend": "sma",
        "shadow_mode": True,
        "strategy_enabled": True,
        "write_enabled": False,
        "plant_mode": "legacy",
        "price_provider": "tibber",
        "configured_source_roles": ["forecast_today", "house_consumption"],
        "ev_preparation_enabled": True,
    }
    assert result["device"] == {
        "model": "STP10.0-3SE-40",
        "model_id": 9340,
        "max_power_w": 10000,
    }
    assert result["health"]["source_errors"] == {
        "count": 3,
        "roles": ["forecast_today", "other", "plant"],
        "codes": {"invalid_value": 2, "missing_or_stale": 1},
    }
    assert result["health"]["standby"] is None
    assert result["health"]["internal_error"] is None
    entry.runtime_data.data["internal_error"] = {"active": True, "error_type": "RuntimeError",
                                                 "since": "2026-09-15T20:00:00+00:00", "pause": "confirmed"}
    result = await async_get_config_entry_diagnostics(hass, entry)
    assert result["health"]["internal_error"] == "RuntimeError"
    entry.runtime_data.data["connection_status"] = {"status": "not_ready", "standby": "night_empty",
                                                    "inverter_status": 303}
    result = await async_get_config_entry_diagnostics(hass, entry)
    assert result["health"]["standby"] == "night_empty"
    assert result["connection"]["status"] == "not_ready"
    assert result["features"] == {
        "demand_forecast": "ready",
        "ev_preparation": "away",
        "operating_report": "collecting",
        "reserve_plan": "planned",
        "source_observation": "warming_up",
        "standby_reserve": "holding",
        "ambitious_precharge": "active",
    }
    assert result["operating_report"] == {
        "status": "collecting", "started_at": None, "last_observation": None,
        "coverage_percent": None, "disconnects": None, "source_error_episodes": None,
        "write_failures": 1, "sampling_gaps": None, "restarts": None, "clock_changes": None,
        "incidents": [{"at": "2026-11-23T01:00:00+00:00", "kind": "write_failed"}],
        "current_peak": None,
        "last_peak": {"started_at": "2026-11-22T17:00:00+00:00", "ended_at": None,
                      "start_soc": None, "last_soc": None, "min_soc": None, "max_soc": None,
                      "end_reason": None, "control_enabled_at_start": False},
    }
    [segment] = result["decision_history"]
    assert segment["mode"] == "Akku Pause"
    assert segment["reason"] == "Quelle <entity> fehlt"
    assert result["ambitious_precharge"] == {"status": "active", "action": "charge", "target_soc": 56.0,
                                             "controls_battery": True}
    assert result["strategy_comparison"] == {
        "observation_only": True,
        "status": "learning",
        "blocks": {
            "remaining_day": {
                "status": "learning", "reason": "historical_prior_used"
            },
            "tomorrow": {
                "status": "data_missing", "reason": "pv_forecast_missing"
            },
        },
    }
    assert "kwh" not in json.dumps(result["strategy_comparison"]).lower()
    assert "private-source" not in json.dumps(result["strategy_comparison"])
    assert result["shadow"] == {"status": "recording", "blocked_write_attempts": 2}
    assert result["connection"]["command_evidence"] == {
        "status": "completed",
        "execution_basis": "modbus_write_sequence",
        "setpoint_readback": "not_supported",
        "setpoint_readback_limitation": "bms_and_setpoints_not_read_back",
        "physical_effect": "not_verified",
        "block_observation": "not_assessed",
        "safe_phase_completed": False,
    }
    assert "observed_battery_power_w" not in result["connection"]["command_evidence"]
    exported = json.dumps(result, allow_nan=False)
    for secret in (
        "192.0.2.44",
        "3012345678",
        "private-entry-id",
        "private-tibber-entry",
        private_entity,
        "sensor.private_car_soc",
        "select.private_legacy_mode",
        "notify.mobile_app_private_phone",
        "private-car",
    ):
        assert secret not in exported


async def test_diagnostics_handles_first_refresh_without_data(hass):
    entry = config_entry(hass)
    entry.runtime_data = SimpleNamespace(shadow_mode=False, strategy_enabled=False, data=None)

    result = await async_get_config_entry_diagnostics(hass, entry)

    assert result["connection"] == {
        "online": False,
        "status": None,
        "command_result": None,
        "command_confirmation": None,
        "command_evidence": {},
        "pause_pending": False,
        "state_unsaved": False,
        "control_inactive": False,
        "write_restore_blocked": None,
        "control_release": None,
    }
    assert result["health"]["source_errors"] == {"count": 0, "roles": [], "codes": {}}
    assert result["shadow"] == {"status": "not_active", "blocked_write_attempts": 0}
    assert result["comparison"] == {"status": "idle", "reference_static": False}
    assert result["strategy_comparison"] == {
        "observation_only": True, "status": None, "blocks": {}
    }


async def test_diagnostics_handles_failed_setup_without_runtime_data(hass):
    entry = config_entry(hass)

    result = await async_get_config_entry_diagnostics(hass, entry)

    assert result["configuration"]["shadow_mode"] is False
    assert result["configuration"]["strategy_enabled"] is True
    assert result["connection"]["online"] is False
    assert result["connection"]["command_evidence"] == {}
    assert result["health"]["source_errors"] == {"count": 0, "roles": [], "codes": {}}
    assert result["shadow"] == {"status": "not_active", "blocked_write_attempts": 0}


async def test_diagnostics_shows_the_sbs_register_probe_without_serial(hass):
    """#170: a tester shares raw SBS registers; the serial register never leaves."""
    entry = config_entry(hass)
    entry.runtime_data = SimpleNamespace(shadow_mode=True, strategy_enabled=True, data={
        "identity": {
            "profile": "sma_sbs", "model": "SMA Sunny Boy Storage (Gerätetyp 9357)", "model_id": 9357,
            "device_class": 8007, "inverter_status": 307, "status_register": 33001,
            "serial_number": "3012345678",
            "register_probe": [
                {"address": 30845, "evidence": "stp_se_maverick", "raw": 61},
                {"address": 31061, "evidence": "sbs25_community", "error": "modbus_error"},
                {"address": 30057, "raw": 3012345678},
                {"address": 40189, "raw": True, "host": "192.0.2.44"},
                "not a row",
            ],
        },
    })

    result = await async_get_config_entry_diagnostics(hass, entry)

    device = result["device"]
    assert (device["profile"], device["status_register"], device["device_class"]) == ("sma_sbs", 33001, 8007)
    assert device["register_probe"] == [
        {"address": 30845, "raw": 61, "evidence": "stp_se_maverick"},
        {"address": 31061, "error": "modbus_error", "evidence": "sbs25_community"},
        {"address": 40189},
    ]
    assert "3012345678" not in json.dumps(result)
    assert "192.0.2.44" not in json.dumps(result)


async def test_diagnostics_counts_fixed_price_windows_without_prices(hass):
    """#204: support sees the configured source, not the tariff itself."""
    entry = MockConfigEntry(domain="opti_akku", data={}, options={
        "price_provider": "fixed_windows",
        "price_windows": [{"start": "00:00", "end": "05:00", "price": 21.74},
                          {"start": "05:00", "end": "00:00", "price": 31.74}],
    })

    result = await async_get_config_entry_diagnostics(hass, entry)

    assert result["configuration"]["price_provider"] == "fixed_windows"
    assert result["configuration"]["price_window_count"] == 2
    assert "21.74" not in json.dumps(result)


async def test_diagnostics_summarises_the_charge_curve(hass):
    """#205: support sees whether and how the curve limits charging."""
    entry = MockConfigEntry(domain="opti_akku", data={}, options={
        "charge_curve": [{"soc": 85, "power_w": 4000}, {"soc": 100, "power_w": 70}]})
    result = await async_get_config_entry_diagnostics(hass, entry)
    assert result["configuration"]["charge_curve"] == "ab 85 % 4000 W, ab 100 % 70 W"
    without = MockConfigEntry(domain="opti_akku", data={}, options={})
    assert "charge_curve" not in (await async_get_config_entry_diagnostics(hass, without))["configuration"]


class _BrokenReport(dict):
    """A report whose incident list cannot be read."""

    def get(self, key, default=None):
        if key == "incidents":
            raise RuntimeError("broken")
        return super().get(key, default)


class _BrokenLog:
    def report(self, _now):
        raise RuntimeError("broken")


async def test_diagnostics_survive_malformed_history_and_report(hass):
    entry = config_entry(hass)
    entry.runtime_data = SimpleNamespace(
        shadow_mode=False, strategy_enabled=True, decision_log=_BrokenLog(),
        data={"operating_report": _BrokenReport()},
    )
    result = await async_get_config_entry_diagnostics(hass, entry)
    assert result["operating_report"] == {"status": "error"}
    assert result["decision_history"] == []

    entry.runtime_data.data = {"operating_report": {
        "status": 3, "started_at": "nope", "last_observation": "2026-11-23T01:00:00",
        "coverage_percent": True, "disconnects": -1,
        "current_peak": {"started_at": 7, "start_soc": "50", "last_soc": True, "min_soc": 150,
                         "max_soc": 42.26, "end_reason": "price_period_ended"},
    }}
    report = (await async_get_config_entry_diagnostics(hass, entry))["operating_report"]
    assert report["status"] is None
    assert report["started_at"] is None and report["last_observation"] is None
    assert report["coverage_percent"] is None and report["disconnects"] is None
    assert report["current_peak"]["started_at"] is None
    assert report["current_peak"]["start_soc"] is None
    assert report["current_peak"]["last_soc"] is None
    assert report["current_peak"]["min_soc"] is None
    assert report["current_peak"]["max_soc"] == 42.3
    assert report["current_peak"]["end_reason"] == "price_period_ended"
