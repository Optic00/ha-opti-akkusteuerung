"""HA-native onboarding, source validation, and cancellation semantics."""
from unittest.mock import AsyncMock, patch
import pytest
from probatio import to_field_list
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util
from datetime import timedelta
from types import SimpleNamespace
from pytest_homeassistant_custom_component.common import MockConfigEntry
from custom_components.opti_akku.const import DOMAIN
from tests.test_price_sources import dated_prices

CONNECTION = {"host": "192.0.2.10", "port": 502, "unit_id": 3, "profile": "sma_stp_se", "shadow_mode": False}
PROBE = {"inverter_status": 235, "model": "STP10.0-3SE-40", "serial_number": "1234567890"}
pytestmark = pytest.mark.usefixtures("enable_custom_integrations")


async def configure_options(hass, flow_id, user_input):
    """Navigate the real submenu before submitting an existing feature test."""
    section = user_input.get("next_step_id")
    parents = {
        **dict.fromkeys(("ev_preparation", "demand", "arbitrage", "peak_rank", "ambitious_precharge",
                          "notifications"), "features"),
        **dict.fromkeys(("connection", "observation", "evcc_comparison", "advanced"), "maintenance"),
    }
    if section in parents and hass.config_entries.options.async_get(flow_id)["step_id"] == "init":
        await hass.config_entries.options.async_configure(flow_id, {"next_step_id": parents[section]})
    return await hass.config_entries.options.async_configure(flow_id, user_input)


def form_values(result, overrides=None):
    """Act like the frontend: submit displayed defaults and suggestions."""
    values = {}
    for marker in result["data_schema"].schema:
        if callable(marker.default):
            value = marker.default()
            import voluptuous as vol
            if value is not vol.UNDEFINED:
                values[marker.schema] = value
        if marker.description and "suggested_value" in marker.description:
            values[marker.schema] = marker.description["suggested_value"]
    values.update(overrides or {})
    return values


async def finish_wizard(hass, result, overrides=None):
    overrides = overrides or {}
    for _ in range(10):
        if result["type"] == FlowResultType.CREATE_ENTRY:
            return result
        assert not result.get("errors"), result
        values = form_values(result, overrides.get(result["step_id"], {}))
        result = await hass.config_entries.flow.async_configure(result["flow_id"], values)
    raise AssertionError("Wizard did not finish")


async def begin(hass, connection=None):
    return await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER}, data=connection or CONNECTION)


async def test_complete_wizard_seeds_settings_and_never_arms(hass):
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)), patch("custom_components.opti_akku.async_setup_entry", AsyncMock(return_value=True)):
        result = await finish_wizard(hass, await begin(hass), {"sources": {"single_inverter": True, "plant_meter_confirmed": True}, "battery": {"minsoc": 7, "maxsoc": 90}, "finish": {"single_writer_confirmed": True}})
    assert result["options"]["settings"]["input_number.minsoc"] == 7
    assert result["options"]["settings"]["input_number.maxsoc"] == 90
    assert result["options"]["settings"]["input_boolean.akku_opti_automatik"] is False
    assert result["options"]["single_writer_confirmed"] is True
    assert result["result"].unique_id == "sma_stp_se:1234567890"


AC_LIMIT = "input_number.akkusteuerung_wr_ac_ueberschuss_grenze"


async def test_battery_step_suggests_ac_limit_without_applying_it(hass):
    """The detected model only feeds the hint; the limit stays off until chosen."""
    probe = {**PROBE, "model_id": 19051}
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=probe)), patch("custom_components.opti_akku.async_setup_entry", AsyncMock(return_value=True)):
        result = await begin(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], form_values(result, {"single_inverter": True, "plant_meter_confirmed": True}))
        assert result["step_id"] == "battery"
        assert result["description_placeholders"] == {"ac_limit_suggestion": "9500 W (STP10.0-3SE-40, 10000 W AC)"}
        marker = next(m for m in result["data_schema"].schema if m == "akkusteuerung_wr_ac_ueberschuss_grenze")
        assert "suggested_value" not in (marker.description or {})
        assert form_values(result)["akkusteuerung_wr_ac_ueberschuss_grenze"] == 0
        result = await finish_wizard(hass, result, {"finish": {"single_writer_confirmed": True}})
    assert result["options"]["settings"][AC_LIMIT] == 0


async def test_battery_step_without_model_shows_no_suggestion(hass):
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)):
        result = await begin(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], form_values(result, {"single_inverter": True, "plant_meter_confirmed": True}))
    assert result["step_id"] == "battery"
    assert result["description_placeholders"] == {"ac_limit_suggestion": "—"}


async def test_options_battery_step_keeps_existing_ac_limit(hass):
    """Existing entries see the model hint but keep their stored limit."""
    from custom_components.opti_akku.config_flow import DEFINITIONS
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, options={"single_inverter": True})
    entry.add_to_hass(hass)
    settings = {key: definition["default"] for key, definition in DEFINITIONS.items()}
    settings[AC_LIMIT] = 7000
    entry.runtime_data = SimpleNamespace(settings=settings, _settings_revision=None,
                                         _identity={"model_id": 19048})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "battery"})
    assert result["description_placeholders"] == {"ac_limit_suggestion": "4500 W (STP5.0-3SE-40, 5000 W AC)"}
    values = form_values(result)
    assert values["akkusteuerung_wr_ac_ueberschuss_grenze"] == 7000
    result = await hass.config_entries.options.async_configure(result["flow_id"], values)
    assert result["type"] == FlowResultType.MENU
    assert result["step_id"] == "init"


async def test_manual_setpoints_accept_single_watt_steps(hass):
    """Manual charge/discharge setpoints can be set in single-watt steps (#147)."""
    from custom_components.opti_akku.config_flow import DEFINITIONS
    from custom_components.opti_akku.coordinator import validate_setting
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, options={"single_inverter": True})
    entry.add_to_hass(hass)
    settings = {key: definition["default"] for key, definition in DEFINITIONS.items()}
    entry.runtime_data = SimpleNamespace(settings=settings, _settings_revision=None, _identity={})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass, result["flow_id"], {"next_step_id": "advanced"})
    selectors = {marker.schema: selector for marker, selector in result["data_schema"].schema.items()}
    for name in ("akkusteuerung_ladestaerke_soll", "akkusteuerung_entladestaerke_soll"):
        assert selectors[name].config["step"] == 1
        assert validate_setting(f"input_number.{name}", 1234, settings) == 1234


async def test_huawei_battery_step_has_no_model_suggestion(hass):
    from custom_components.opti_akku.config_flow import OptiAkkuOptionsFlow
    entry = MockConfigEntry(domain=DOMAIN, data={"backend": "huawei_solar", "huawei_device_id": "d"})
    flow = OptiAkkuOptionsFlow(entry)
    flow._model_id = 19051
    assert flow._ac_limit_placeholders() == {"ac_limit_suggestion": "—"}


async def test_shadow_default_and_no_writer_field(hass):
    connection = {k: v for k, v in CONNECTION.items() if k != "shadow_mode"}
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)), patch("custom_components.opti_akku.async_setup_entry", AsyncMock(return_value=True)):
        result = await finish_wizard(hass, await begin(hass, connection), {"sources": {"single_inverter": True, "plant_meter_confirmed": True}})
    assert result["data"]["shadow_mode"] is True
    assert result["options"]["single_writer_confirmed"] is False
    assert result["result"].unique_id.startswith("shadow:")


async def test_config_flow_cannot_connect(hass):
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(side_effect=OSError("offline"))):
        result = await begin(hass)
    assert result["errors"] == {"base": "cannot_connect"}


async def test_initial_unsupported_device_preserves_connection_for_retry(hass):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"backend": "sma_modbus"}
    )
    submitted = {
        "host": " inverter.local ",
        "port": 1502,
        "unit_id": 7,
        "profile": "sma_stp_se",
        "shadow_mode": True,
        "migrate_legacy": False,
    }
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value={})):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], submitted)

    assert result["step_id"] == "sma_connection"
    assert result["errors"] == {"base": "unsupported_device"}
    assert form_values(result) == {**submitted, "host": "inverter.local"}

    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], form_values(result)
        )
    assert result["step_id"] == "sources"


async def test_serial_alias_is_duplicate(hass):
    MockConfigEntry(domain=DOMAIN, unique_id="sma_stp_se:1234567890", data=CONNECTION).add_to_hass(hass)
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)):
        result = await begin(hass, {**CONNECTION, "host": "alias"})
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize("state,unit,error", [("300", "kWh", "unsupported_unit"), ("unavailable", "W", "invalid_value"), ("-4", "W", "negative_value")])
async def test_source_validation(hass, state, unit, error):
    hass.states.async_set("sensor.house", state, {"unit_of_measurement": unit})
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)):
        result = await begin(hass)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {
            "house_consumption": "sensor.house", "single_inverter": False,
            "plant_mode": "external",
        })
    assert result["errors"]["house_consumption"] == error


async def test_missing_house_and_stale_source(hass):
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)):
        result = await begin(hass)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {
            "single_inverter": False, "plant_mode": "external",
        })
        assert result["errors"]["house_consumption"] == "house_required"
        hass.states.async_set("sensor.house", "500", {"unit_of_measurement": "W"})
        with patch("custom_components.opti_akku.config_flow.dt_util.utcnow", return_value=dt_util.utcnow()+timedelta(hours=1)):
            result = await hass.config_entries.flow.async_configure(result["flow_id"], {
                "house_consumption": "sensor.house", "single_inverter": False,
                "plant_mode": "external",
            })
    assert result["errors"]["house_consumption"] == "missing_or_stale"


async def test_price_unit_mismatch_and_incomplete_ev(hass):
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, options={"sources": {}, "single_inverter": True})
    entry.add_to_hass(hass)
    hass.states.async_set("sensor.price", "30", {"unit_of_measurement": "ct/kWh", "today":
        dated_prices(dt_util.now().date(), timezone=dt_util.DEFAULT_TIME_ZONE, price=30)})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == FlowResultType.MENU
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "tariff"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result, {"price_current": "sensor.price", "price_series": "sensor.price", "price_unit": "EUR/kWh"}))
    assert result["errors"]["price_current"] == "price_unit_mismatch"
    hass.config_entries.options.async_abort(result["flow_id"])
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "features"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "ev"})
    hass.states.async_set("sensor.ev_power", "1000", {"unit_of_measurement": "W"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result, {"ev1_power": "sensor.ev_power"}))
    assert result["errors"]["base"] == "ev_pair_required"


async def test_ev_source_cannot_be_removed_while_demand_subtraction_is_enabled(hass):
    sources = {
        "ev1_mode": "select.ev_mode", "ev1_charging": "binary_sensor.ev_charging",
        "ev1_power": "sensor.ev_power",
    }
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, options={
        "sources": sources, "single_inverter": True,
        "demand_forecast": {"enabled": True, "house_includes_ev": True},
    })
    entry.add_to_hass(hass)
    hass.states.async_set("select.ev_mode", "smart")
    hass.states.async_set("binary_sensor.ev_charging", "off")
    hass.states.async_set("sensor.ev_power", 0, {"unit_of_measurement": "W"})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "features"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "ev"}
    )
    values = form_values(result)
    values.pop("ev1_power")
    result = await hass.config_entries.options.async_configure(result["flow_id"], values)
    assert result["errors"]["base"] == "demand_ev_power"


def test_smart_cost_uses_binary_sensor_selector():
    from custom_components.opti_akku.config_flow import _sources_schema

    schema = _sources_schema({"sources": {}}, "ev")
    validators = {marker.schema: validator for marker, validator in schema.schema.items()}
    assert validators["ev1_smart_cost"].config["domain"] == ["binary_sensor"]
    assert validators["ev2_smart_cost"].config["domain"] == ["binary_sensor"]


@pytest.mark.parametrize("include_smart_cost", [False, True])
@pytest.mark.parametrize("mode", ["pv", "smart"])
async def test_ev_pair_accepts_optional_smart_cost(hass, include_smart_cost, mode):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=CONNECTION,
        options={"sources": {}, "single_inverter": True},
    )
    entry.add_to_hass(hass)
    hass.states.async_set("select.ev_mode", mode)
    hass.states.async_set("binary_sensor.ev_charging", "on")
    hass.states.async_set("binary_sensor.ev_smart_cost", "on")
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "features"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "ev"}
    )
    values = {
        "ev1_mode": "select.ev_mode",
        "ev1_charging": "binary_sensor.ev_charging",
    }
    if include_smart_cost:
        values["ev1_smart_cost"] = "binary_sensor.ev_smart_cost"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result, values)
    )
    assert result["type"] == FlowResultType.MENU
    assert not result.get("errors")


async def test_smart_cost_without_ev_pair_is_rejected(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=CONNECTION,
        options={"sources": {}, "single_inverter": True},
    )
    entry.add_to_hass(hass)
    hass.states.async_set("binary_sensor.ev_smart_cost", "on")
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "features"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "ev"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result, {
            "ev1_smart_cost": "binary_sensor.ev_smart_cost",
        })
    )
    assert result["errors"]["base"] == "ev_pair_required"


async def test_options_clear_source_and_cancel_preserves_entry(hass):
    entry = MockConfigEntry(domain=DOMAIN, data={**CONNECTION, "shadow_mode": True}, options={"sources": {"pv_power": "sensor.pv"}, "single_inverter": True, "settings": {"input_number.minsoc": 8}})
    entry.add_to_hass(hass)
    original = dict(entry.options)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "sources"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"single_inverter": True})
    assert entry.options == original
    hass.config_entries.options.async_abort(result["flow_id"])
    assert entry.options == original
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "sources"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"single_inverter": True})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
    assert "single_writer_confirmed" not in {k.schema for k in result["data_schema"].schema}
    result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result))
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options["sources"] == {}
    assert entry.data["shadow_mode"] is True
    assert entry.options["settings"]["input_number.minsoc"] == 8


async def test_connection_change_never_carries_writer_permission(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="sma_stp_se:1234567890", data={**CONNECTION, "serial_number": "1234567890"}, options={"single_writer_confirmed": True, "sources": {}})
    entry.add_to_hass(hass)
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value={**PROBE, "serial_number": "new"})):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await configure_options(hass, result["flow_id"], {"next_step_id": "connection"})
        connection = {k:v for k,v in CONNECTION.items() if k != "shadow_mode"}
        result = await hass.config_entries.options.async_configure(result["flow_id"], connection)
        assert entry.data["serial_number"] == "1234567890"
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
        result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result, {"single_writer_confirmed": True}))
    assert entry.data["serial_number"] == "new"
    assert entry.options["single_writer_confirmed"] is False


async def test_ordered_limits_remain_editable_as_one_transaction(hass):
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, options={"sources": {}})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "battery"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result, {"minsoc": 96, "maxsoc": 97}))
    assert result["type"] == FlowResultType.MENU
    assert not entry.options.get("settings")

@pytest.mark.parametrize("unit,selected,expected", [(None, "EUR/kWh", "unsupported_unit"), ("EUR/MWh", "EUR/kWh", "unsupported_unit"),
    ("€/kWh", "EUR/kWh", None), ("Cent/kWh", "ct/kWh", None), ("cents/kWh", "ct/kWh", None), ("Ct/kWh", "ct/kWh", None), ("cent/kWh", "ct/kWh", None),
    ("€/kWh", "ct/kWh", "price_unit_mismatch")])
async def test_tariff_unit_whitelist(hass, unit, selected, expected):
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, options={"sources": {}, "single_inverter": True})
    entry.add_to_hass(hass)
    hass.states.async_set("sensor.price", "30", {"unit_of_measurement": unit, "today":
        dated_prices(dt_util.now().date(), timezone=dt_util.DEFAULT_TIME_ZONE, price=30)})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "tariff"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result,
        {"price_current": "sensor.price", "price_series": "sensor.price", "price_unit": selected}))
    if expected:
        assert result["errors"]["price_current"] == expected
    else:
        assert result["type"] == FlowResultType.MENU


async def test_reverted_draft_does_not_store_a_settings_patch(hass):
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, options={"sources": {}})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    for maxsoc in (90, 95):
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "battery"})
        result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result, {"maxsoc": maxsoc}))
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
    await hass.config_entries.options.async_configure(result["flow_id"], form_values(result))
    assert not entry.options["settings"]
    assert not entry.options.get("settings_revision")

@pytest.mark.parametrize("cancel_pending", [False, True])
async def test_offline_pending_patch_survives_another_options_save(hass, cancel_pending):
    from homeassistant.helpers.storage import Store

    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, options={"sources": {},
        "settings": {"input_number.minsoc": 7}, "settings_revision": "pending"})
    entry.add_to_hass(hass)
    await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}", private=True).async_save({
        "settings": {"input_number.minsoc": 10, "input_number.maxsoc": 95}, "settings_revision": "applied"})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "battery"})
    changes = {"minsoc": 10} if cancel_pending else {"maxsoc": 90}
    result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result, changes))
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
    await hass.config_entries.options.async_configure(result["flow_id"], form_values(result))
    expected = {} if cancel_pending else {"input_number.minsoc": 7, "input_number.maxsoc": 90}
    assert entry.options["settings"] == expected


async def test_concurrent_options_save_rejects_stale_draft(hass):
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, options={"sources": {}})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "battery"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result, {"maxsoc": 90}))
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
    hass.config_entries.async_update_entry(entry, options={"sources": {}, "price_unit": "ct/kWh"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result))
    assert result["errors"]["base"] == "configuration_changed"
    assert entry.options["price_unit"] == "ct/kWh"
    assert "settings" not in entry.options


async def test_pending_patch_ignores_removed_setting_keys(hass):
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, options={"sources": {},
        "settings": {"input_number.removed_setting": 99, "input_number.minsoc": 7}, "settings_revision": "pending"})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == FlowResultType.MENU
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result))
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options["settings"] == {"input_number.minsoc": 7}


async def test_unselected_features_leave_balancing_off_and_drop_suggestion(hass):
    hass.states.async_set("sensor.byd_zellspreizung_ruhe", "2", {"unit_of_measurement": "mV"})
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)), patch("custom_components.opti_akku.async_setup_entry", AsyncMock(return_value=True)):
        result = await finish_wizard(hass, await begin(hass), {"sources": {"single_inverter": True, "plant_meter_confirmed": True}})
    assert result["options"]["settings"]["input_number.opti_balancing_intervall_tage"] == 0
    assert result["options"]["settings"]["input_boolean.opti_ev_akku_pause"] is False
    assert "cell_spread" not in result["options"]["sources"]
    assert "cell_voltage_min" not in result["options"]["sources"]
    assert result["options"]["settings"]["input_number.opti_zellspannung_reserve_v"] == 0


async def test_options_menu_groups_optional_features(hass):
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION)
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert "features" in result["menu_options"]
    assert "ev" not in result["menu_options"]
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "features"})
    assert result["menu_options"] == ["ev", "ev_preparation", "balancing", "demand", "arbitrage", "peak_rank",
                                      "ambitious_precharge", "notifications", "init"]
    hass.config_entries.options.async_abort(result["flow_id"])
    assert not entry.options


async def test_final_save_rechecks_ev_after_concurrent_switch_change(hass):
    from types import SimpleNamespace
    from custom_components.opti_akku.config_flow import DEFINITIONS
    sources = {"ev1_mode": "select.ev_mode", "ev1_charging": "binary_sensor.ev_charging"}
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, options={"sources": sources})
    entry.add_to_hass(hass)
    settings = {key: definition["default"] for key, definition in DEFINITIONS.items()}
    entry.runtime_data = SimpleNamespace(settings=settings, _settings_revision=None)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "features"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "ev"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"opti_ev_akku_pause": False})
    settings["input_boolean.opti_ev_akku_pause"] = True
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "init"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result))
    assert result["errors"]["base"] == "ev_pair_required"
    assert entry.options["sources"] == sources


@pytest.mark.parametrize("section", ["sources", "battery", "tariff", "forecast", "notifications", "advanced", "finish"])
async def test_options_sections_open_through_http(hass, hass_client, section):
    """Exercise the frontend boundary, including selectors without a unit."""
    from homeassistant.setup import async_setup_component

    assert await async_setup_component(hass, "config", {})
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, unique_id="synthetic-http",
                            options={"single_inverter": True})
    entry.add_to_hass(hass)
    client = await hass_client()
    response = await client.post("/api/config/config_entries/options/flow",
                                 json={"handler": entry.entry_id})
    assert response.status == 200
    flow = await response.json()
    parent = {"notifications": "features", "advanced": "maintenance"}.get(section)
    if parent:
        response = await client.post(f"/api/config/config_entries/options/flow/{flow['flow_id']}",
                                     json={"next_step_id": parent})
        assert response.status == 200, await response.text()
    response = await client.post(f"/api/config/config_entries/options/flow/{flow['flow_id']}",
                                 json={"next_step_id": section})
    assert response.status == 200, await response.text()
    form = await response.json()
    assert form["step_id"] == section
    assert form["type"] == "form"
    if section == "advanced":
        scarcity = next(field for field in form["data_schema"]
                        if field["name"] == "akkusteuerung_ueberschuss_veto_knappheit_faktor")
        assert "unit_of_measurement" not in scarcity["selector"]["number"]


async def test_tibber_options_confirm_home_and_currency_before_save(hass):
    """Selecting a provider never arms writes or commits an unfinished draft."""
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, unique_id="tibber-flow",
                            options={"sources": {"price_current": "sensor.old_price", "price_series": "sensor.old_series"}})
    entry.add_to_hass(hass)
    original = dict(entry.options)
    from types import SimpleNamespace
    with patch("custom_components.opti_akku.tibber_prices.async_fetch_prices", AsyncMock(return_value={"Test home": SimpleNamespace(entry_id="tibber-account")})):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "tariff"})
        result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result, {"price_provider": "tibber"}))
        assert result["step_id"] == "tibber"
        assert dict(entry.options) == original
        result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result))
        assert result["errors"] == {"tibber_eur_confirmed": "tibber_eur_required"}
        result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result, {"tibber_eur_confirmed": True}))
        assert result["type"] == FlowResultType.MENU
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
        assert "Tibber: Test home" in result["description_placeholders"]["price"]
        result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result))
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options["price_provider"] == "tibber"
    assert entry.options["price_unit"] == "EUR/kWh"
    assert entry.options["tibber_home"] == "Test home"
    assert entry.options["tibber_entry_id"] == "tibber-account"
    assert entry.options["tibber_eur_confirmed"] is True
    assert not entry.options["single_writer_confirmed"]
    assert not entry.options["sources"]


async def test_tibber_flow_fetch_failure_preserves_entry(hass):
    from custom_components.opti_akku.tibber_prices import TibberPriceError

    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, unique_id="tibber-flow-failed", options={})
    entry.add_to_hass(hass)
    with patch("custom_components.opti_akku.tibber_prices.async_fetch_prices", AsyncMock(side_effect=TibberPriceError("tibber_timeout"))):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "tariff"})
        result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result, {"price_provider": "tibber"}))
    assert result["step_id"] == "tibber"
    assert result["errors"] == {"base": "tibber_unavailable"}
    assert not entry.options


async def test_notification_selection_stays_draft_and_validates_service(hass):
    async def push(call):
        pass
    hass.services.async_register("notify", "test_phone", push)
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, options={"single_inverter": True})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass, result["flow_id"], {"next_step_id": "notifications"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"notification_service": "notify.test_phone"})
    assert result["type"] == FlowResultType.MENU
    assert "notification_service" not in entry.options
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
    with patch("custom_components.opti_akku.async_setup_entry", AsyncMock(return_value=True)):
        result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result))
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options["notification_service"] == "notify.test_phone"


async def test_notification_home_assistant_option_is_optional_and_clears_push(hass):
    async def push(call):
        pass

    hass.services.async_register("notify", "test_phone", push)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=CONNECTION,
        options={
            "single_inverter": True,
            "notification_service": "notify.test_phone",
        },
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(
        hass, result["flow_id"], {"next_step_id": "notifications"}
    )

    fields = to_field_list(
        result["data_schema"], custom_serializer=cv.custom_serializer
    )
    assert len(fields) == 1
    assert fields[0]["name"] == "notification_service"
    assert fields[0]["required"] is False
    assert fields[0]["optional"] is True
    assert fields[0]["description"]["suggested_value"] == "notify.test_phone"
    assert "default" not in fields[0]
    assert {option["value"] for option in fields[0]["selector"]["select"]["options"]} >= {"", "notify.test_phone"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {}
    )
    assert result["type"] == FlowResultType.MENU
    assert entry.options["notification_service"] == "notify.test_phone"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "finish"}
    )
    with patch("custom_components.opti_akku.async_setup_entry", AsyncMock(return_value=True)):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], form_values(result)
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options["notification_service"] == ""


async def test_fresh_guided_notifications_accepts_home_assistant_default(hass):
    with patch(
        "custom_components.opti_akku.config_flow._probe",
        AsyncMock(return_value=PROBE),
    ):
        result = await begin(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            form_values(
                result,
                {"strategy_enabled": False, "single_inverter": False},
            ),
        )
    assert result["step_id"] == "battery"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], form_values(result)
    )
    assert result["step_id"] == "notifications"

    fields = to_field_list(
        result["data_schema"], custom_serializer=cv.custom_serializer
    )
    assert len(fields) == 1
    assert fields[0]["name"] == "notification_service"
    assert fields[0]["required"] is False
    assert fields[0]["optional"] is True
    assert "default" not in fields[0]
    assert "description" not in fields[0]
    assert any(
        option["value"] == ""
        for option in fields[0]["selector"]["select"]["options"]
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {}
    )
    assert result["step_id"] == "finish"


@pytest.mark.parametrize("mode,additional,excluded,error_field", [
    ("balance", [], ["sensor.negative_load"], "excluded_load_sources"),
    ("external", ["sensor.extra_ac"], [], "additional_ac_sources"),
])
async def test_plant_wizard_rejects_invalid_lists(hass, mode, additional, excluded, error_field):
    hass.states.async_set("sensor.house", "1000", {"unit_of_measurement": "W"})
    hass.states.async_set("sensor.extra_ac", "500", {"unit_of_measurement": "W"})
    hass.states.async_set("sensor.negative_load", "-100", {"unit_of_measurement": "W"})
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)):
        result = await begin(hass)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], form_values(result, {
            "plant_mode": mode, "plant_meter_confirmed": True, "forecast_min_load_w": 0,
            "house_consumption": "sensor.house", "additional_ac_sources": additional,
            "excluded_load_sources": excluded}))
        assert result["step_id"] == "sources"
        assert error_field in result["errors"]


async def test_two_inverter_wizard_without_house_helper(hass):
    hass.states.async_set("sensor.extra_ac", "500", {"unit_of_measurement": "W"})
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)), patch("custom_components.opti_akku.async_setup_entry", AsyncMock(return_value=True)):
        result = await finish_wizard(hass, await begin(hass), {"sources": {
            "plant_mode": "balance", "plant_meter_confirmed": True, "forecast_min_load_w": 150,
            "additional_ac_sources": ["sensor.extra_ac"]}})
    assert result["options"]["plant_mode"] == "balance"
    assert not result["options"]["sources"].get("house_consumption")


async def test_event_based_idle_exclusion_can_be_configured_with_old_zero(hass):
    hass.states.async_set("sensor.wallbox", "0", {"unit_of_measurement": "W"})
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)):
        result = await begin(hass)
        values = form_values(result, {
            "plant_mode": "balance", "plant_meter_confirmed": True,
            "excluded_load_sources": ["sensor.wallbox"],
        })
        with patch("custom_components.opti_akku.config_flow.dt_util.utcnow",
                   return_value=dt_util.utcnow() + timedelta(days=7)):
            rejected = await hass.config_entries.flow.async_configure(result["flow_id"], values)
            assert rejected["errors"]["excluded_load_sources"] == "missing_or_stale"
            values["event_based_excluded_sources"] = ["sensor.wallbox"]
            accepted = await hass.config_entries.flow.async_configure(result["flow_id"], values)
        assert accepted["step_id"] == "battery"
        with patch("custom_components.opti_akku.async_setup_entry", AsyncMock(return_value=True)):
            saved = await finish_wizard(hass, accepted)
        assert saved["options"]["event_based_excluded_sources"] == ["sensor.wallbox"]


@pytest.mark.parametrize("mode", ["legacy", "balance"])
@pytest.mark.parametrize("enabled", [False, True])
async def test_idle_exclusion_wizard_rejects_source_not_excluded(hass, mode, enabled):
    hass.states.async_set("sensor.wallbox", "0", {"unit_of_measurement": "W"})
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)):
        result = await begin(hass)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], form_values(result, {
            "plant_mode": mode, "plant_meter_confirmed": True, "strategy_enabled": enabled,
            "event_based_excluded_sources": ["sensor.wallbox"],
        }))
    assert result["errors"]["event_based_excluded_sources"] == "plant_sources_invalid"


async def test_initial_form_selects_backend_before_connection(hass):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["step_id"] == "user"
    assert {marker.schema for marker in result["data_schema"].schema} == {"backend"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"backend": "sma_modbus"}
    )
    assert result["step_id"] == "sma_connection"


async def test_fresh_sma_defaults_to_confirmed_plant_balance(hass):
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)):
        result = await begin(hass)
        defaults = form_values(result)
        assert defaults["plant_mode"] == "balance"
        assert defaults["plant_meter_confirmed"] is False
        result = await hass.config_entries.flow.async_configure(result["flow_id"], defaults)
    assert result["step_id"] == "sources"
    assert result["errors"]["plant_meter_confirmed"] == "plant_confirmation_required"


async def test_legacy_import_and_existing_entry_keep_legacy_plant_mode(hass):
    connection = {**CONNECTION, "migrate_legacy": True}
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)):
        result = await begin(hass, connection)
        assert result["step_id"] == "migration_review"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"accept": True, "adjust_mapping": False}
        )
    assert result["step_id"] == "sources"
    assert form_values(result)["plant_mode"] == "legacy"
    hass.config_entries.flow.async_abort(result["flow_id"])

    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, options={"sources": {}})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "sources"}
    )
    assert form_values(result)["plant_mode"] == "legacy"


async def test_huawei_wizard_binds_registry_device_and_forces_shadow(hass):
    from tests.test_huawei import SOURCES, make_backend

    _, entry, inverter, _ = make_backend(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"backend": "huawei_solar"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"huawei_device_id": inverter.id}
    )
    assert result["step_id"] == "huawei_sources"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**SOURCES, "grid_positive": "export"}
    )
    assert result["step_id"] == "sources"
    with patch("custom_components.opti_akku.async_setup_entry", AsyncMock(return_value=True)):
        result = await finish_wizard(
            hass, result, {"sources": {"strategy_enabled": False}}
        )
    assert result["data"] == {
        "backend": "huawei_solar",
        "huawei_entry_id": entry.entry_id,
        "huawei_device_id": inverter.id,
        "huawei_sources": SOURCES,
        "grid_positive": "export",
        "profile": "huawei_solar",
        "shadow_mode": True,
        "serial_number": "INV123",
    }
    assert result["result"].unique_id == f"shadow:huawei_solar:{inverter.id}"
    assert result["options"]["strategy_enabled"] is False


async def test_disabled_strategy_skips_strategy_source_requirements(hass):
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)):
        result = await begin(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], form_values(result, {
                "strategy_enabled": False, "single_inverter": False
            })
        )
    assert result["step_id"] == "battery"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], form_values(result))
    assert result["step_id"] == "notifications"


@pytest.mark.parametrize("initial_strategy", [True, False])
async def test_active_writer_blocks_strategy_change_at_final_save(hass, initial_strategy):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=CONNECTION,
        options={"sources": {}, "single_inverter": True, "strategy_enabled": initial_strategy},
    )
    entry.add_to_hass(hass)
    entry.runtime_data = SimpleNamespace(settings={}, _settings_revision=None, write_enabled=True)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "sources"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result, {"strategy_enabled": not initial_strategy})
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "finish"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result)
    )
    assert result["errors"] == {"base": "stop_writes_before_strategy_change"}
    assert entry.options["strategy_enabled"] is initial_strategy


async def test_huawei_options_reconnect_keeps_shadow_immutable(hass):
    from tests.test_huawei import SOURCES, make_backend

    _, huawei_entry, inverter, _ = make_backend(hass)
    data = {
        "backend": "huawei_solar", "huawei_entry_id": huawei_entry.entry_id,
        "huawei_device_id": inverter.id, "huawei_sources": SOURCES,
        "grid_positive": "export", "profile": "huawei_solar",
        "shadow_mode": True, "serial_number": "INV123",
    }
    entry = MockConfigEntry(domain=DOMAIN, data=data,
        unique_id=f"shadow:huawei_solar:{inverter.id}", options={"sources": {}})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass,
        result["flow_id"], {"next_step_id": "connection"}
    )
    assert "shadow_mode" not in {marker.schema for marker in result["data_schema"].schema}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result, {"grid_power_w": SOURCES["pv_power_w"]})
    )
    assert result["errors"] == {"base": "huawei_device_unavailable"}
    # The Huawei form has its own step so labels and errors resolve in the options flow.
    assert result["step_id"] == "huawei_connection"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result)
    )
    assert result["type"] == FlowResultType.MENU
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "finish"}
    )
    with patch("custom_components.opti_akku.async_setup_entry", AsyncMock(return_value=True)):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], form_values(result)
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.data["shadow_mode"] is True
    assert "host" not in entry.data


def test_huawei_connection_options_step_is_translated():
    """Every field and error of the Huawei options form has a label in each translation."""
    import json
    from pathlib import Path

    from custom_components.opti_akku.config_flow import HUAWEI_OPTIONAL_ROLES, HUAWEI_REQUIRED_ROLES

    root = Path(__file__).resolve().parents[1] / "custom_components" / "opti_akku"
    fields = {"huawei_device_id", *HUAWEI_REQUIRED_ROLES, *HUAWEI_OPTIONAL_ROLES, "grid_positive"}
    errors = {"huawei_device_unavailable", "huawei_required_data", "huawei_temperature_required", "already_configured"}
    for path in (root / "strings.json", *sorted((root / "translations").glob("*.json"))):
        options = json.loads(path.read_text(encoding="utf-8"))["options"]
        step = options["step"]["huawei_connection"]
        assert step["title"] and step["description"], path.name
        assert fields <= set(step["data"]), f"{path.name}: {fields - set(step['data'])}"
        assert errors <= set(options["error"]), f"{path.name}: {errors - set(options['error'])}"


async def test_huawei_duplicate_role_entity_returns_form_error(hass):
    from tests.test_huawei import SOURCES, make_backend

    _, _, inverter, _ = make_backend(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"backend": "huawei_solar"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"huawei_device_id": inverter.id}
    )
    duplicate = {**SOURCES, "grid_power_w": SOURCES["pv_power_w"]}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**duplicate, "grid_positive": "export"}
    )
    assert result["step_id"] == "huawei_sources"
    assert result["errors"] == {"base": "huawei_device_unavailable"}


async def test_final_save_revalidates_sources_that_disappeared(hass):
    hass.states.async_set("sensor.house", 500, {"unit_of_measurement": "W"})
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION,
        options={"sources": {"house_consumption": "sensor.house"},
                 "single_inverter": False, "strategy_enabled": True})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "sources"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result)
    )
    hass.states.async_remove("sensor.house")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "finish"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result)
    )
    assert result["errors"] == {"base": "sources_changed"}
    assert entry.options["sources"] == {"house_consumption": "sensor.house"}


async def test_options_change_during_final_validation_is_not_overwritten(hass):
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION,
        options={"sources": {}, "single_inverter": True})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "finish"}
    )

    async def concurrent_change(_settings):
        hass.config_entries.async_update_entry(entry,
            options={"sources": {}, "single_inverter": True, "concurrent": True})
        return True

    with patch(
        "custom_components.opti_akku.config_flow.WizardSections._validate_final_sources",
        AsyncMock(side_effect=concurrent_change),
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], form_values(result)
        )
    assert result["errors"] == {"base": "configuration_changed"}
    assert entry.options["concurrent"] is True


@pytest.mark.parametrize("initial_strategy", [True, False])
async def test_writer_enabled_during_final_validation_blocks_strategy_change(hass, initial_strategy):
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION,
        options={"sources": {}, "single_inverter": True, "strategy_enabled": initial_strategy})
    entry.add_to_hass(hass)
    runtime = SimpleNamespace(settings={}, _settings_revision=None, write_enabled=False)
    entry.runtime_data = runtime
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "sources"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result, {"strategy_enabled": not initial_strategy})
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "finish"}
    )

    async def enable_writer(_settings):
        runtime.write_enabled = True
        return True

    with patch(
        "custom_components.opti_akku.config_flow.WizardSections._validate_final_sources",
        AsyncMock(side_effect=enable_writer),
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], form_values(result)
        )
    assert result["errors"] == {"base": "stop_writes_before_strategy_change"}
    assert entry.options["strategy_enabled"] is initial_strategy


async def test_source_removed_during_tibber_fetch_fails_final_validation(hass):
    hass.states.async_set("sensor.house", 500, {"unit_of_measurement": "W"})
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, options={
        "sources": {"house_consumption": "sensor.house"}, "single_inverter": False,
        "strategy_enabled": True, "price_provider": "tibber", "tibber_home": "Home",
        "tibber_entry_id": "account", "tibber_eur_confirmed": True,
    })
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "finish"}
    )

    async def fetch_then_remove(_hass):
        hass.states.async_remove("sensor.house")
        return {"Home": SimpleNamespace(entry_id="account")}

    with patch("custom_components.opti_akku.tibber_prices.async_fetch_prices",
               AsyncMock(side_effect=fetch_then_remove)):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], form_values(result)
        )
    assert result["errors"] == {"base": "sources_changed"}
    assert entry.options["sources"] == {"house_consumption": "sensor.house"}


async def test_fresh_balance_drops_legacy_suggestions_and_rejects_ac_override(hass):
    from custom_components.opti_akku.const import SOURCE_DEFINITIONS
    for role in ("house_consumption", "pv_power"):
        hass.states.async_set(SOURCE_DEFINITIONS[role][0], 100, {"unit_of_measurement": "W"})
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)):
        result = await begin(hass)
        values = form_values(result)
        assert not values.get("house_consumption")
        assert not values.get("pv_power")
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], form_values(result, {
                "plant_meter_confirmed": True,
                "pv_power": SOURCE_DEFINITIONS["pv_power"][0],
            })
        )
    assert result["errors"]["pv_power"] == "plant_sources_invalid"


async def test_huawei_standard_wizard_maps_controls_without_writes(hass):
    from tests.test_huawei_control import CONTROLS, make_controller
    from tests.test_huawei import SOURCES
    controller, calls, _ = make_controller(hass)
    device = controller.device
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"backend": "huawei_solar"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"huawei_device_id": device.device_id, "shadow_mode": False})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**SOURCES, "grid_positive": "export"})
    assert result["step_id"] == "huawei_controls"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**CONTROLS, "huawei_grid_surplus": True})
    assert result["step_id"] == "sources"
    with patch("custom_components.opti_akku.async_setup_entry", AsyncMock(return_value=True)):
        result = await finish_wizard(hass, result, {"sources": {"strategy_enabled": False}})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"]["huawei_controls"] == CONTROLS
    assert result["data"]["huawei_grid_surplus"] is True
    assert result["data"]["shadow_mode"] is False
    assert result["result"].unique_id == f"huawei_solar:{device.device_id}"
    assert calls == []


async def test_huawei_control_mapping_rejects_duplicate_actuator(hass):
    from tests.test_huawei_control import CONTROLS, make_controller
    from tests.test_huawei import SOURCES
    c, calls, _ = make_controller(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"backend": "huawei_solar"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"huawei_device_id": c.device.device_id, "shadow_mode": False})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**SOURCES, "grid_positive": "export"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**CONTROLS, "mode": CONTROLS["excess_pv"]})
    assert result["errors"] == {"base": "huawei_write_access_missing"}
    assert calls == []


@pytest.mark.parametrize("charging_source", [None, "binary_sensor.ev_charging"])
async def test_demand_ev_scope_requires_configured_charging_source(hass, charging_source):
    sources = {"ev1_power": "sensor.ev_power"}
    if charging_source:
        sources["ev1_charging"] = charging_source
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION,
                            options={"single_inverter": True, "sources": sources})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass, result["flow_id"], {"next_step_id": "demand"})
    result = await hass.config_entries.options.async_configure(result["flow_id"],
        {"enabled": True, "dhw_cycle_kwh": 0, "house_includes_ev": True})
    if charging_source:
        assert result["type"] == FlowResultType.MENU
    else:
        assert result["errors"]["base"] == "demand_ev_power"


async def test_demand_options_are_separate_and_default_off(hass):
    entry = MockConfigEntry(domain='opti_akku', title='Test',
                            data={'host': '127.0.0.1', 'port': 502, 'unit_id': 3},
                            options={'single_inverter': True, 'sources': {}})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert 'features' in result['menu_options']
    assert 'demand' not in result['menu_options']
    result = await configure_options(hass, result['flow_id'], {'next_step_id': 'demand'})
    schema = result['data_schema'].schema
    enabled = next(k for k in schema if k.schema == 'enabled')
    assert enabled.default() is False
    active_profile = next(k for k in schema if k.schema == 'use_for_peak_reserve')
    assert active_profile.default() is False
    ev_scope = next(k for k in schema if k.schema == 'house_includes_ev')
    assert ev_scope.default() is False
    before = dict(entry.options)
    result = await hass.config_entries.options.async_configure(result['flow_id'],
                                                              {'enabled': True, 'dhw_cycle_kwh': 0})
    # Merely visiting/editing the draft cannot change strategy or stored options.
    assert result['type'] == 'menu'
    assert dict(entry.options) == before
    result = await configure_options(hass, result['flow_id'], {'next_step_id': 'demand'})
    result = await hass.config_entries.options.async_configure(result['flow_id'],
        {'enabled': True, 'dhw_cycle_kwh': 0, 'house_includes_ev': True})
    assert result['errors']['base'] == 'demand_ev_power'
    result = await hass.config_entries.options.async_configure(result['flow_id'],
        {'enabled': True, 'dhw_cycle_kwh': 0, 'water_temperature': 'sensor.missing'})
    assert result['errors']['water_temperature'] == 'missing_or_stale'
    assert result['errors']['base'] == 'demand_water_pair'
    from homeassistant.helpers import entity_registry as er
    registry = er.async_get(hass)
    heat = registry.async_get_or_create('sensor', 'powercalc', 'synthetic_heat')
    hass.states.async_set(heat.entity_id, '20', {'unit_of_measurement': 'W'})
    result = await hass.config_entries.options.async_configure(result['flow_id'],
        {'enabled': True, 'dhw_cycle_kwh': 0, 'heat_power': heat.entity_id})
    assert result['errors']['heat_power'] == 'demand_heat_meter'
    result = await hass.config_entries.options.async_configure(result['flow_id'],
        {'enabled': True, 'dhw_cycle_kwh': 0, 'use_for_peak_reserve': True})
    assert dict(entry.options) == before
    result = await hass.config_entries.options.async_configure(result['flow_id'], {'next_step_id': 'finish'})
    result = await hass.config_entries.options.async_configure(result['flow_id'], {})
    assert result['type'] == 'create_entry'
    assert entry.options['demand_forecast']['enabled'] is True
    assert entry.options['demand_forecast']['use_for_peak_reserve'] is True
    assert entry.options['single_inverter'] is True
    assert entry.options['sources'] == {}


async def test_arbitrage_estimate_requires_explicit_assumptions_and_stays_optional(hass):
    entry = MockConfigEntry(
        domain="opti_akku",
        title="Test",
        data={"host": "127.0.0.1", "port": 502, "unit_id": 3},
        options={"single_inverter": True, "sources": {}},
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert "arbitrage" not in result["menu_options"]
    result = await configure_options(hass,
        result["flow_id"], {"next_step_id": "arbitrage"}
    )
    enabled = next(k for k in result["data_schema"].schema if k.schema == "enabled")
    assert enabled.default() is False
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"enabled": True}
    )
    assert set(result["errors"]) == {
        "battery_price_eur",
        "degradation_percent",
        "cycles",
        "usable_capacity_kwh",
        "charge_efficiency_percent",
        "discharge_efficiency_percent",
        "margin_ct",
    }
    shown = result["data_schema"].schema
    enabled = next(k for k in shown if k.schema == "enabled")
    assert enabled.default() is True
    configured = {
        "enabled": True,
        "hold_enabled": False,
        "battery_price_eur": 5000,
        "degradation_percent": 20,
        "cycles": 5000,
        "usable_capacity_kwh": 10,
        "charge_efficiency_percent": 90,
        "discharge_efficiency_percent": 90,
        "margin_ct": 2,
    }
    result = await hass.config_entries.options.async_configure(result["flow_id"], configured)
    assert result["type"] == "menu"
    assert "arbitrage_estimate" not in entry.options
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "finish"}
    )
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] == "create_entry"
    assert entry.options["arbitrage_estimate"] == configured

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass,
        result["flow_id"], {"next_step_id": "arbitrage"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"enabled": False}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "finish"}
    )
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] == "create_entry"
    assert "arbitrage_estimate" not in entry.options


async def test_peak_rank_control_is_optional_and_off_by_default(hass):
    from custom_components.opti_akku.config_flow import SHADOW_COPY_OPTIONS
    from custom_components.opti_akku.const import NO_RELOAD_OPTION_KEYS

    # Read in every cycle like the arbitrage hold; a change needs no reload.
    assert "peak_rank_control" in NO_RELOAD_OPTION_KEYS
    assert "peak_rank_control" in SHADOW_COPY_OPTIONS
    entry = MockConfigEntry(domain="opti_akku", title="Test", data={"host": "127.0.0.1", "port": 502, "unit_id": 3},
                            options={"single_inverter": True, "sources": {}})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass, result["flow_id"], {"next_step_id": "peak_rank"})
    assert result["step_id"] == "peak_rank"
    assert [marker.schema for marker in result["data_schema"].schema] == ["enabled"]
    assert form_values(result) == {"enabled": False}
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"enabled": True})
    assert result["type"] == "menu"
    result = await configure_options(hass, result["flow_id"], {"next_step_id": "peak_rank"})
    assert form_values(result) == {"enabled": True}
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"enabled": True})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] == "create_entry"
    assert entry.options["peak_rank_control"] == {"enabled": True}

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass, result["flow_id"], {"next_step_id": "peak_rank"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"enabled": False})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] == "create_entry"
    assert "peak_rank_control" not in entry.options


def test_peak_rank_control_texts_exist_in_every_language():
    import json
    from pathlib import Path

    base = Path(__file__).parents[1] / "custom_components" / "opti_akku"
    for path in (base / "strings.json", base / "translations" / "de.json", base / "translations" / "en.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["options"]["step"]["features"]["menu_options"]["peak_rank"]
        for flow in ("config", "options"):
            step = data[flow]["step"]["peak_rank"]
            assert step["title"] and step["data"]["enabled"]
            assert ("experimentell" if path.name == "de.json" else "experimental") in step["description"].lower()


async def test_ambitious_precharge_needs_the_own_risk_checkbox(hass):
    from custom_components.opti_akku.config_flow import SHADOW_COPY_OPTIONS
    from custom_components.opti_akku.const import NO_RELOAD_OPTION_KEYS

    assert "ambitious_precharge" in NO_RELOAD_OPTION_KEYS
    assert "ambitious_precharge" in SHADOW_COPY_OPTIONS
    entry = MockConfigEntry(domain="opti_akku", title="Test", data={"host": "127.0.0.1", "port": 502, "unit_id": 3},
                            options={"single_inverter": True, "sources": {}})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass, result["flow_id"], {"next_step_id": "ambitious_precharge"})
    assert result["step_id"] == "ambitious_precharge"
    assert form_values(result) == {"enabled": False, "risk_accepted": False, "quantile": "p10",
                                   "min_gain_ct": 2.0}
    off = {"enabled": True, "risk_accepted": False, "quantile": "p50", "min_gain_ct": 3}
    result = await hass.config_entries.options.async_configure(result["flow_id"], off)
    assert result["type"] == "form"
    assert result["errors"] == {"base": "ambitious_precharge_risk"}
    # The rejected input stays in the form.
    assert form_values(result)["quantile"] == "p50"
    # Without a PV time series (#262) the dialog warns once, a second submit saves anyway.
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**off, "risk_accepted": True})
    assert result["type"] == "form"
    assert result["errors"] == {"base": "ambitious_precharge_no_pv_timeline"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**off, "risk_accepted": True})
    assert result["type"] == "menu"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] == "create_entry"
    assert entry.options["ambitious_precharge"] == {"enabled": True, "risk_accepted": True,
                                                    "quantile": "p50", "min_gain_ct": 3.0}

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass, result["flow_id"], {"next_step_id": "ambitious_precharge"})
    assert form_values(result)["risk_accepted"] is True
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"enabled": False, "risk_accepted": True, "quantile": "p10", "min_gain_ct": 2})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert "ambitious_precharge" not in entry.options


async def test_ambitious_precharge_does_not_warn_with_a_pv_time_series(hass):
    from datetime import timedelta

    from homeassistant.util import dt as dt_util

    start = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - timedelta(hours=12)
    rows = [{"period_start": (start + timedelta(minutes=30 * i)).isoformat(), "pv_estimate10": 0.2,
             "pv_estimate": 0.5} for i in range(96)]
    hass.states.async_set("sensor.solcast_today", "3.1", {"detailedForecast": rows})
    entry = MockConfigEntry(domain="opti_akku", title="Test", data={"host": "127.0.0.1", "port": 502, "unit_id": 3},
                            options={"single_inverter": True,
                                     "sources": {"forecast_today": "sensor.solcast_today"}})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass, result["flow_id"], {"next_step_id": "ambitious_precharge"})
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"enabled": True, "risk_accepted": True, "quantile": "p10", "min_gain_ct": 2})
    assert result["type"] == "menu"


async def test_ambitious_precharge_hint_uses_the_forecast_fetch_time(hass):
    from datetime import timedelta

    from homeassistant.util import dt as dt_util

    # The sensor was just rewritten, but the last fetch is 13 h old: at
    # runtime the forecast is stale, so the dialog warns (#264 review).
    start = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - timedelta(hours=12)
    rows = [{"period_start": (start + timedelta(minutes=30 * i)).isoformat(), "pv_estimate10": 0.2,
             "pv_estimate": 0.5} for i in range(96)]
    hass.states.async_set("sensor.solcast_today", "3.1", {"detailedForecast": rows})
    hass.states.async_set("sensor.solcast_polled", (dt_util.utcnow() - timedelta(hours=13)).isoformat())
    entry = MockConfigEntry(domain="opti_akku", title="Test", data={"host": "127.0.0.1", "port": 502, "unit_id": 3},
                            options={"single_inverter": True,
                                     "sources": {"forecast_today": "sensor.solcast_today"},
                                     "forecast_polled_source": "sensor.solcast_polled"})
    entry.add_to_hass(hass)
    enabled = {"enabled": True, "risk_accepted": True, "quantile": "p10", "min_gain_ct": 2}
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass, result["flow_id"], {"next_step_id": "ambitious_precharge"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], enabled)
    assert result["errors"] == {"base": "ambitious_precharge_no_pv_timeline"}
    # With a recent fetch the same forecast is ready.
    hass.states.async_set("sensor.solcast_polled", (dt_util.utcnow() - timedelta(hours=1)).isoformat())
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass, result["flow_id"], {"next_step_id": "ambitious_precharge"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], enabled)
    assert result["type"] == "menu"


async def test_ambitious_precharge_pv_hint_never_breaks_the_dialog(hass):
    from unittest.mock import patch as mock_patch

    entry = MockConfigEntry(domain="opti_akku", title="Test", data={"host": "127.0.0.1", "port": 502, "unit_id": 3},
                            options={"single_inverter": True, "sources": {},
                                     "demand_forecast": {"enabled": True, "sources": "broken"}})
    entry.add_to_hass(hass)
    enabled = {"enabled": True, "risk_accepted": True, "quantile": "p10", "min_gain_ct": 2}
    # Broken demand sources count as none: the dialog warns.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass, result["flow_id"], {"next_step_id": "ambitious_precharge"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], enabled)
    assert result["errors"] == {"base": "ambitious_precharge_no_pv_timeline"}
    # An unexpected error in the check is only a missing hint, never a crash.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass, result["flow_id"], {"next_step_id": "ambitious_precharge"})
    with mock_patch("custom_components.opti_akku.config_flow.pv_timeline", side_effect=RuntimeError):
        result = await hass.config_entries.options.async_configure(result["flow_id"], enabled)
    assert result["errors"] == {"base": "ambitious_precharge_no_pv_timeline"}


def test_ambitious_precharge_texts_exist_in_every_language():
    import json
    from pathlib import Path

    base = Path(__file__).parents[1] / "custom_components" / "opti_akku"
    for path in (base / "strings.json", base / "translations" / "de.json", base / "translations" / "en.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["options"]["step"]["features"]["menu_options"]["ambitious_precharge"]
        assert set(data["selector"]["pv_quantile"]["options"]) == {"p10", "p50"}
        for flow in ("config", "options"):
            step = data[flow]["step"]["ambitious_precharge"]
            assert set(step["data"]) == {"enabled", "risk_accepted", "quantile", "min_gain_ct"}
            assert set(step["data_description"]) == set(step["data"])
            assert data[flow]["error"]["ambitious_precharge_risk"]
            assert "detailedForecast" in data[flow]["error"]["ambitious_precharge_no_pv_timeline"]
            assert ("eigenes risiko" if path.name == "de.json" else "own risk") in step["description"].lower()


async def test_active_arbitrage_hold_requires_demand_forecast_and_is_saved(hass):
    assumptions = {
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
    entry = MockConfigEntry(
        domain="opti_akku",
        title="Test",
        data={"host": "127.0.0.1", "port": 502, "unit_id": 3},
        options={"single_inverter": True, "sources": {}},
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass,
        result["flow_id"], {"next_step_id": "arbitrage"}
    )
    blocked = await hass.config_entries.options.async_configure(
        result["flow_id"], assumptions
    )
    assert blocked["errors"]["base"] == "arbitrage_hold_requires_demand"

    entry = MockConfigEntry(
        domain="opti_akku",
        title="Test with demand",
        data={"host": "127.0.0.2", "port": 502, "unit_id": 3},
        options={
            "single_inverter": True,
            "sources": {},
            "demand_forecast": {"enabled": True, "sources": {}},
        },
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass,
        result["flow_id"], {"next_step_id": "arbitrage"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], assumptions
    )
    assert result["type"] == "menu"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "finish"}
    )
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] == "create_entry"
    assert entry.options["arbitrage_estimate"] == assumptions


async def test_observation_options_never_replace_controller_sources(hass):
    entry = MockConfigEntry(
        domain="opti_akku",
        title="Test",
        data={"host": "127.0.0.1", "port": 502, "unit_id": 3},
        options={"single_inverter": True, "sources": {}},
    )
    entry.add_to_hass(hass)
    hass.states.async_set("sensor.gross", "800", {"unit_of_measurement": "W"})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass,
        result["flow_id"], {"next_step_id": "observation"}
    )
    enabled = next(k for k in result["data_schema"].schema if k.schema == "enabled")
    assert enabled.default() is False
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "enabled": True,
            "meter_confirmed": True,
            "legacy_floor_w": 150,
            "gross_house": "sensor.gross",
            "watch_sources": ["sensor.missing"],
        },
    )
    assert result["errors"]["base"] == "observation_sources"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "enabled": True,
            "meter_confirmed": True,
            "legacy_floor_w": 150,
            "gross_house": "sensor.gross",
        },
    )
    assert not entry.options.get("source_observation")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "finish"}
    )
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] == "create_entry"
    assert entry.options["source_observation"]["enabled"] is True
    assert entry.options["sources"] == {}
    assert entry.options["single_inverter"] is True


async def test_ev_preparation_is_opt_in_and_needs_soc_and_charging(hass):
    entry=MockConfigEntry(domain='opti_akku',title='Test',data={'host':'127.0.0.1','port':502,'unit_id':3},options={'sources':{}})
    entry.add_to_hass(hass)
    result=await hass.config_entries.options.async_init(entry.entry_id)
    result=await configure_options(hass, result['flow_id'],{'next_step_id':'ev_preparation'})
    enabled=next(k for k in result['data_schema'].schema if k.schema=='enabled')
    assert enabled.default() is False
    result=await hass.config_entries.options.async_configure(result['flow_id'],{'enabled':True,'vehicle_threshold':40,'house_target':80})
    assert result['errors']=={'vehicle_soc':'missing_or_stale','charging':'missing_or_stale'}
    hass.states.async_set('sensor.car','20',{'unit_of_measurement':'%'})
    hass.states.async_set('binary_sensor.charging','off')
    result=await hass.config_entries.options.async_configure(result['flow_id'],{'enabled':True,'vehicle_soc':'sensor.car','charging':'binary_sensor.charging','vehicle_threshold':40,'house_target':80})
    assert not entry.options.get('ev_preparation')
    result=await hass.config_entries.options.async_configure(result['flow_id'],{'next_step_id':'finish'})
    result=await hass.config_entries.options.async_configure(result['flow_id'],{})
    assert result['type']=='create_entry'
    assert entry.options['ev_preparation']['enabled'] is True
    assert entry.options['sources']=={}


@pytest.mark.parametrize(
    ("value", "attributes"),
    [
        ("not-a-time", {"has_time": True}),
        ("2026-09-19", {"has_time": False}),
    ],
)
async def test_ev_departure_must_be_a_usable_time_source(hass, value, attributes):
    entry = MockConfigEntry(
        domain="opti_akku",
        title="Test",
        data={"host": "127.0.0.1", "port": 502, "unit_id": 3},
        options={"sources": {}},
    )
    entry.add_to_hass(hass)
    hass.states.async_set("sensor.car", "20", {"unit_of_measurement": "%"})
    hass.states.async_set("binary_sensor.charging", "off")
    hass.states.async_set("input_datetime.departure", value, attributes)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass,
        result["flow_id"], {"next_step_id": "ev_preparation"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "enabled": True,
            "vehicle_soc": "sensor.car",
            "charging": "binary_sensor.charging",
            "departure": "input_datetime.departure",
            "vehicle_threshold": 40,
            "house_target": 80,
            "vehicle_target_soc": 80,
            "vehicle_capacity_kwh": 60,
            "charge_power_kw": 11,
            "vehicle_charge_efficiency_percent": 90,
        },
    )
    assert result["errors"]["departure"] == "ev_deadline_value"


async def test_ev_departure_requires_explicit_capacity_power_and_efficiency(hass):
    entry = MockConfigEntry(
        domain="opti_akku",
        title="Test",
        data={"host": "127.0.0.1", "port": 502, "unit_id": 3},
        options={"sources": {}},
    )
    entry.add_to_hass(hass)
    hass.states.async_set("sensor.car", "20", {"unit_of_measurement": "%"})
    hass.states.async_set("binary_sensor.charging", "off")
    hass.states.async_set(
        "input_datetime.departure",
        (dt_util.utcnow() + timedelta(hours=4)).isoformat(),
        {"has_time": True},
    )
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass,
        result["flow_id"], {"next_step_id": "ev_preparation"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "enabled": True,
            "vehicle_soc": "sensor.car",
            "charging": "binary_sensor.charging",
            "departure": "input_datetime.departure",
            "vehicle_threshold": 40,
            "house_target": 80,
            "vehicle_target_soc": 80,
        },
    )
    assert result["errors"] == {
        "vehicle_capacity_kwh": "ev_deadline_value",
        "charge_power_kw": "ev_deadline_value",
        "vehicle_charge_efficiency_percent": "ev_deadline_value",
    }


@pytest.mark.parametrize(
    ("missing_source", "expected_error"),
    [("departure", "ev_deadline_value"), ("vehicle_soc", "missing_or_stale")],
)
@pytest.mark.parametrize("enabled", [False, True])
async def test_ev_preparation_can_be_disabled_with_unavailable_sources(
    hass, missing_source, expected_error, enabled
):
    ev_options = {
        "enabled": True,
        "vehicle_soc": "sensor.car",
        "charging": "binary_sensor.charging",
        "departure": "input_datetime.departure",
        "vehicle_threshold": 40,
        "house_target": 80,
        "vehicle_target_soc": 80,
        "vehicle_capacity_kwh": 60,
        "charge_power_kw": 11,
        "vehicle_charge_efficiency_percent": 90,
    }
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=CONNECTION,
        options={
            "sources": {},
            "single_inverter": True,
            "ev_preparation": ev_options,
        },
    )
    entry.add_to_hass(hass)
    if missing_source != "vehicle_soc":
        hass.states.async_set("sensor.car", 20, {"unit_of_measurement": "%"})
    hass.states.async_set("binary_sensor.charging", "off")
    if missing_source == "departure":
        hass.states.async_set("input_datetime.departure", "unavailable", {"has_time": True})
    else:
        hass.states.async_set(
            "input_datetime.departure",
            (dt_util.utcnow() + timedelta(hours=4)).isoformat(),
            {"has_time": True},
        )

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass,
        result["flow_id"], {"next_step_id": "ev_preparation"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result, {"enabled": enabled})
    )

    if enabled:
        assert result["errors"][missing_source] == expected_error
        return
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "finish"}
    )
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options["ev_preparation"] == {**ev_options, "enabled": False}


async def huawei_source_form(hass, *, shadow=True, temperature=True):
    from tests.test_huawei import SOURCES, make_backend
    _, _, device, _ = make_backend(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"backend": "huawei_solar"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"huawei_device_id": device.id, "shadow_mode": shadow})
    sources = dict(SOURCES)
    if not temperature:
        sources.pop("battery_temp")
    return await hass.config_entries.flow.async_configure(result["flow_id"], {**sources, "grid_positive": "export"})


async def test_huawei_standard_requires_temperature_before_control_mapping(hass):
    from homeassistant.data_entry_flow import InvalidData
    with pytest.raises(InvalidData):
        await huawei_source_form(hass, shadow=False, temperature=False)


async def test_huawei_shadow_without_temperature_requires_telemetry_only(hass):
    result = await huawei_source_form(hass, temperature=False)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], form_values(result))
    assert result["errors"] == {"base": "huawei_temperature_required"}
    with patch("custom_components.opti_akku.async_setup_entry", AsyncMock(return_value=True)):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], form_values(result, {"strategy_enabled": False}))
        result = await finish_wizard(hass, result)
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["options"]["strategy_enabled"] is False


@pytest.mark.parametrize("max_age", [900, 0])
async def test_huawei_strategy_requires_external_house_and_completes_shadow_wizard(hass, max_age):
    result = await huawei_source_form(hass)
    assert "single_inverter" not in {m.schema for m in result["data_schema"].schema}
    from homeassistant.data_entry_flow import InvalidData
    with pytest.raises(InvalidData):
        await hass.config_entries.flow.async_configure(result["flow_id"], form_values(result, {"single_inverter": True}))
    result = await hass.config_entries.flow.async_configure(result["flow_id"], form_values(result))
    assert result["errors"].get("house_consumption") == "house_required"
    with pytest.raises(InvalidData):
        await hass.config_entries.flow.async_configure(result["flow_id"], form_values(result, {"plant_mode": "balance", "plant_meter_confirmed": True}))
    hass.states.async_set("sensor.actual_house", "600", {"unit_of_measurement": "W"})
    with patch("custom_components.opti_akku.async_setup_entry", AsyncMock(return_value=True)):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], form_values(result, {"plant_mode": "external", "house_consumption": "sensor.actual_house", "source_max_age": max_age}))
        result = await finish_wizard(hass, result)
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["options"]["strategy_enabled"] is True
    assert result["options"]["single_inverter"] is False
    assert result["options"]["sources"]["house_consumption"] == "sensor.actual_house"
    assert result["options"]["source_max_age"] == max_age


async def test_huawei_temperature_loss_before_finish_rejected(hass):
    from tests.test_huawei import SOURCES
    result = await huawei_source_form(hass)
    hass.states.async_set("sensor.actual_house", "600", {"unit_of_measurement": "W"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], form_values(result, {"house_consumption": "sensor.actual_house"}))
    for _ in range(10):
        if result["step_id"] == "finish":
            break
        assert not result.get("errors")
        result = await hass.config_entries.flow.async_configure(result["flow_id"], form_values(result))
    assert result["step_id"] == "finish"
    hass.states.async_set(SOURCES["battery_temp"], "unavailable")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], form_values(result))
    assert result["errors"] == {"base": "huawei_temperature_required"}


async def test_huawei_standard_strategy_wizard_completes_without_writes(hass):
    from tests.test_huawei_control import CONTROLS, make_controller
    from tests.test_huawei import SOURCES
    controller, calls, _ = make_controller(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"backend": "huawei_solar"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"huawei_device_id": controller.device.device_id, "shadow_mode": False})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**SOURCES, "grid_positive": "export"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], CONTROLS)
    hass.states.async_set("sensor.actual_house", "600", {"unit_of_measurement": "W"})
    with patch("custom_components.opti_akku.async_setup_entry", AsyncMock(return_value=True)):
        result = await finish_wizard(hass, result, {"sources": {"house_consumption": "sensor.actual_house", "plant_mode": "external"}})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["options"]["strategy_enabled"] is True
    assert result["data"]["shadow_mode"] is False
    assert calls == []


async def test_huawei_existing_single_inverter_needs_explicit_source_correction(hass):
    from tests.test_huawei import SOURCES, make_backend
    _, provider, inverter, _ = make_backend(hass)
    entry = MockConfigEntry(domain=DOMAIN, data={"backend": "huawei_solar", "huawei_entry_id": provider.entry_id,
        "huawei_device_id": inverter.id, "huawei_sources": SOURCES, "grid_positive": "export",
        "profile": "huawei_solar", "shadow_mode": True, "serial_number": "INV123"},
        options={"sources": {}, "single_inverter": True, "strategy_enabled": True})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result))
    assert result["errors"] == {"base": "huawei_house_source_required"}
    assert entry.options["single_inverter"] is True
    # Cancel invalid draft; reopen the relevant section and correct explicitly.
    hass.config_entries.options.async_abort(result["flow_id"])
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "sources"})
    hass.states.async_set("sensor.actual_house", "600", {"unit_of_measurement": "W"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result, {"house_consumption": "sensor.actual_house"}))
    assert result["type"] == FlowResultType.MENU
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result))
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options["single_inverter"] is False


async def test_huawei_shadow_temperature_can_be_added_without_restarting_wizard(hass):
    from tests.test_huawei import SOURCES
    result = await huawei_source_form(hass, temperature=False)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], form_values(result))
    assert result["errors"] == {"base": "huawei_temperature_required"}
    assert "huawei_battery_temp" in {m.schema for m in result["data_schema"].schema}
    hass.states.async_set("sensor.actual_house", "600", {"unit_of_measurement": "W"})
    with patch("custom_components.opti_akku.async_setup_entry", AsyncMock(return_value=True)):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], form_values(result, {"huawei_battery_temp": SOURCES["battery_temp"], "house_consumption": "sensor.actual_house"}))
        result = await finish_wizard(hass, result)
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"]["huawei_sources"]["battery_temp"] == SOURCES["battery_temp"]
    assert result["options"]["strategy_enabled"] is True


async def test_unchanged_sma_connection_preserves_single_writer_confirmation(hass):
    data = {**CONNECTION, "backend": "sma_modbus", "serial_number": PROBE["serial_number"]}
    entry = MockConfigEntry(domain=DOMAIN, unique_id="sma_stp_se:1234567890", data=data,
        options={"single_writer_confirmed": True, "single_inverter": True, "sources": {}})
    entry.add_to_hass(hass)
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await configure_options(hass, result["flow_id"], {"next_step_id": "connection"})
        result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result))
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
        result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result))
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options["single_writer_confirmed"] is True
    assert entry.data == data


async def test_failed_sma_reconnect_keeps_entry_and_retry_values(hass):
    data = {**CONNECTION, "backend": "sma_modbus", "serial_number": PROBE["serial_number"]}
    options = {"single_writer_confirmed": True, "single_inverter": True, "sources": {}}
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="sma_stp_se:1234567890",
        data=data,
        options=options,
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass,
        result["flow_id"], {"next_step_id": "connection"}
    )
    submitted = {
        "host": " replacement.local ",
        "port": 2502,
        "unit_id": 4,
        "profile": "sma_stp_se",
    }
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value={})):
        result = await hass.config_entries.options.async_configure(result["flow_id"], submitted)

    assert result["step_id"] == "connection"
    assert result["errors"] == {"base": "unsupported_device"}
    assert form_values(result) == {**submitted, "host": "replacement.local"}
    assert dict(entry.data) == data
    assert dict(entry.options) == options

    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], form_values(result)
        )
    assert result["type"] == FlowResultType.MENU
    assert dict(entry.data) == data
    assert dict(entry.options) == options


async def test_runtime_limit_change_during_options_flow_is_not_overwritten(hass):
    from custom_components.opti_akku.config_flow import DEFINITIONS

    options = {"single_inverter": True, "sources": {}}
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, options=options)
    entry.add_to_hass(hass)
    runtime_settings = {key: definition["default"] for key, definition in DEFINITIONS.items()}
    entry.runtime_data = SimpleNamespace(settings=runtime_settings, write_enabled=False)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "battery"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result, {"maxsoc": 90})
    )
    runtime_settings["input_number.minsoc"] = 96
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "finish"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result)
    )

    assert result["step_id"] == "finish"
    assert result["errors"] == {"base": "invalid_limits"}
    assert dict(entry.options) == options


async def test_sma_without_serial_uses_stable_connection_identity(hass):
    probe = {key: value for key, value in PROBE.items() if key != "serial_number"}
    with patch(
        "custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=probe)
    ), patch("custom_components.opti_akku.async_setup_entry", AsyncMock(return_value=True)):
        result = await finish_wizard(
            hass,
            await begin(hass),
            {"sources": {"single_inverter": True, "plant_meter_confirmed": True}},
        )
    assert result["result"].unique_id == "192.0.2.10:502:3"


async def test_missing_huawei_device_stays_on_connection_step(hass):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"backend": "huawei_solar"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"huawei_device_id": "missing-device"}
    )
    assert result["step_id"] == "huawei_device"
    assert result["errors"] == {"base": "huawei_device_unavailable"}


async def test_saved_tibber_provider_hides_manual_price_sources(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=CONNECTION,
        options={
            "sources": {},
            "single_inverter": True,
            "price_provider": "tibber",
            "price_max_age": 7200,
        },
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "tariff"}
    )
    assert not {
        "price_current",
        "price_series",
        "price_unit",
    } & {marker.schema for marker in result["data_schema"].schema}
    hass.config_entries.options.async_abort(result["flow_id"])
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass,
        result["flow_id"], {"next_step_id": "advanced"}
    )
    assert form_values(result)["price_max_age"] == 7200


async def test_forecast_age_defaults_to_twelve_hours_but_stored_values_are_kept(hass):
    """Issue #103: new entries get 43200 s; existing entries keep their saved limit."""
    from custom_components.opti_akku.const import DEFAULT_OPTIONS
    assert DEFAULT_OPTIONS["forecast_max_age"] == 43200
    for stored, shown in ((None, 43200), (21600, 21600)):
        options = {"sources": {}, "single_inverter": True}
        if stored is not None:
            options["forecast_max_age"] = stored
        entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, options=options)
        entry.add_to_hass(hass)
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await configure_options(hass, result["flow_id"], {"next_step_id": "advanced"})
        assert form_values(result)["forecast_max_age"] == shown
        hass.config_entries.options.async_abort(result["flow_id"])


async def test_related_source_sets_and_limits_report_section_errors(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=CONNECTION,
        options={"sources": {}, "single_inverter": True},
    )
    entry.add_to_hass(hass)
    hass.states.async_set("sensor.price", "0.2", {"unit_of_measurement": "EUR/kWh"})
    hass.states.async_set("sensor.forecast", "10", {"unit_of_measurement": "kWh"})

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "tariff"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result, {"price_current": "sensor.price"})
    )
    assert result["errors"]["base"] == "price_pair_required"
    hass.config_entries.options.async_abort(result["flow_id"])

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "forecast"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result, {"forecast_today": "sensor.forecast"})
    )
    assert result["errors"]["base"] == "forecast_set_required"
    hass.config_entries.options.async_abort(result["flow_id"])

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "battery"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result, {"minsoc": 96, "maxsoc": 95})
    )
    assert result["errors"]["base"] == "invalid_limits"


@pytest.mark.parametrize(
    ("value", "unit", "error"),
    [("unknown", "W", "invalid_value"), (-1, "W", "negative_value"), (1, "A", "unsupported_unit")],
)
async def test_ev_power_source_reports_precise_validation_error(hass, value, unit, error):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=CONNECTION,
        options={"sources": {}, "single_inverter": True},
    )
    entry.add_to_hass(hass)
    hass.states.async_set("sensor.ev_power", value, {"unit_of_measurement": unit})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "features"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "ev"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result, {"ev1_power": "sensor.ev_power"})
    )
    assert result["errors"]["ev1_power"] == error


async def test_failed_and_duplicate_sma_reconnect_preserve_entry(hass):
    data = {**CONNECTION, "backend": "sma_modbus", "serial_number": PROBE["serial_number"]}
    options = {"single_writer_confirmed": True, "single_inverter": True, "sources": {}}
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="sma_stp_se:1234567890",
        data=data,
        options=options,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass,
        result["flow_id"], {"next_step_id": "connection"}
    )
    with patch(
        "custom_components.opti_akku.config_flow._probe", AsyncMock(side_effect=OSError)
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], form_values(result)
        )
    assert result["errors"] == {"base": "cannot_connect"}
    assert dict(entry.data) == data and dict(entry.options) == options
    hass.config_entries.options.async_abort(result["flow_id"])

    MockConfigEntry(
        domain=DOMAIN,
        unique_id="sma_stp_se:other-device",
        data={**CONNECTION, "host": "other"},
    ).add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass,
        result["flow_id"], {"next_step_id": "connection"}
    )
    with patch(
        "custom_components.opti_akku.config_flow._probe",
        AsyncMock(return_value={**PROBE, "serial_number": "other-device"}),
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], form_values(result, {"host": "other"})
        )
    assert result["errors"] == {"base": "already_configured"}
    assert dict(entry.data) == data and dict(entry.options) == options


@pytest.mark.parametrize("failure", ["fetch", "binding"])
async def test_final_save_rechecks_tibber_account_binding(hass, failure):
    from custom_components.opti_akku.tibber_prices import TibberPriceError

    options = {
        "sources": {},
        "single_inverter": True,
        "price_provider": "tibber",
        "tibber_home": "Home",
        "tibber_entry_id": "account",
        "tibber_eur_confirmed": True,
    }
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, options=options)
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "finish"}
    )
    fetch = (
        AsyncMock(side_effect=TibberPriceError("tibber_fetch_failed"))
        if failure == "fetch"
        else AsyncMock(return_value={"Home": SimpleNamespace(entry_id="replacement")})
    )
    with patch("custom_components.opti_akku.tibber_prices.async_fetch_prices", fetch):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], form_values(result)
        )
    assert result["errors"] == {"base": "sources_changed"}
    assert dict(entry.options) == options


async def test_unavailable_notification_target_is_visible_but_cannot_be_saved(hass):
    options = {
        "sources": {},
        "single_inverter": True,
        "notification_service": "notify.removed_phone",
    }
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, options=options)
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass,
        result["flow_id"], {"next_step_id": "notifications"}
    )
    assert form_values(result)["notification_service"] == "notify.removed_phone"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result)
    )
    assert result["errors"] == {"base": "notification_service_unavailable"}
    assert dict(entry.options) == options


async def test_observation_rejects_duplicate_and_missing_sources(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=CONNECTION,
        options={"sources": {}, "single_inverter": True},
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass,
        result["flow_id"], {"next_step_id": "observation"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        form_values(result, {"watch_sources": ["sensor.same", "sensor.same"]}),
    )
    assert result["errors"] == {"base": "observation_sources"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result, {"watch_sources": ["sensor.missing"]})
    )
    assert result["errors"] == {"base": "observation_sources"}


@pytest.mark.parametrize(
    ("kind", "error"),
    [
        ("missing", "missing_or_stale"),
        ("unit", "ev_soc_unit"),
        ("self", "self_reference"),
    ],
)
async def test_ev_preparation_source_errors_are_field_specific(hass, kind, error):
    from homeassistant.helpers import entity_registry as er

    entry = MockConfigEntry(
        domain=DOMAIN,
        data=CONNECTION,
        options={"sources": {}, "single_inverter": True},
    )
    entry.add_to_hass(hass)
    entity_id = "sensor.vehicle"
    if kind == "unit":
        hass.states.async_set(entity_id, 20, {"unit_of_measurement": "kWh"})
    elif kind == "self":
        entity = er.async_get(hass).async_get_or_create("sensor", DOMAIN, "vehicle")
        entity_id = entity.entity_id
        hass.states.async_set(entity_id, 20, {"unit_of_measurement": "%"})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass,
        result["flow_id"], {"next_step_id": "ev_preparation"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        form_values(
            result,
            {
                "enabled": True,
                "vehicle_soc": entity_id,
                "charging": "binary_sensor.missing",
            },
        ),
    )
    assert result["errors"]["vehicle_soc"] == error


async def test_source_sections_reject_self_reference_and_overlapping_plant_roles(hass):
    from homeassistant.helpers import entity_registry as er

    own = er.async_get(hass).async_get_or_create("sensor", DOMAIN, "own-source")
    hass.states.async_set(own.entity_id, 500, {"unit_of_measurement": "W"})
    hass.states.async_set("sensor.shared", 500, {"unit_of_measurement": "W"})
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=CONNECTION,
        options={"sources": {}, "single_inverter": True},
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "sources"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        form_values(
            result,
            {
                "plant_mode": "balance",
                "plant_meter_confirmed": True,
                "additional_ac_sources": ["sensor.shared"],
                "excluded_load_sources": ["sensor.shared"],
            },
        ),
    )
    assert result["errors"]["base"] == "plant_duplicate_source"
    hass.config_entries.options.async_abort(result["flow_id"])

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "forecast"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        form_values(
            result,
            {
                "forecast_today": own.entity_id,
                "forecast_tomorrow": own.entity_id,
                "forecast_remaining": own.entity_id,
            },
        ),
    )
    assert result["errors"]["forecast_today"] == "self_reference"


async def test_ev_pause_setting_requires_a_complete_charger_pair(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=CONNECTION,
        options={"sources": {}, "single_inverter": True},
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "features"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "ev"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result, {"opti_ev_akku_pause": True})
    )
    assert result["errors"] == {"base": "ev_pair_required"}


async def test_huawei_maxsoc_must_fit_configured_cutoff_control(hass):
    data = {
        "backend": "huawei_solar",
        "huawei_entry_id": "provider",
        "huawei_device_id": "device",
        "huawei_sources": {},
        "huawei_controls": {"cutoff_soc": "number.cutoff"},
        "grid_positive": "export",
        "profile": "huawei_solar",
        "shadow_mode": False,
    }
    hass.states.async_set("number.cutoff", 50, {"min": 20, "max": 80})
    entry = MockConfigEntry(
        domain=DOMAIN, data=data, options={"sources": {}, "single_inverter": False}
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "battery"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result, {"maxsoc": 90})
    )
    assert result["errors"] == {"maxsoc": "huawei_cutoff_soc_unsupported"}


@pytest.mark.parametrize("self_reference", [False, True])
async def test_demand_heat_source_cannot_be_house_total_or_opti_entity(
    hass, self_reference
):
    from homeassistant.helpers import entity_registry as er

    if self_reference:
        heat = er.async_get(hass).async_get_or_create("sensor", DOMAIN, "heat")
        heat_entity = heat.entity_id
        house = "sensor.house"
    else:
        heat_entity = house = "sensor.house"
    hass.states.async_set(heat_entity, 500, {"unit_of_measurement": "W"})
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=CONNECTION,
        options={
            "sources": {"house_consumption": house},
            "single_inverter": False,
        },
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass,
        result["flow_id"], {"next_step_id": "demand"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result, {"enabled": True, "heat_power": heat_entity})
    )
    assert result["errors"]["heat_power"] == (
        "self_reference" if self_reference else "demand_heat_meter"
    )


async def test_guided_features_can_open_ev_and_options_can_open_balancing(hass):
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)):
        result = await begin(hass)
        for expected in ("sources", "battery", "tariff", "forecast"):
            assert result["step_id"] == expected
            values = form_values(result)
            if expected == "sources":
                values.update(single_inverter=True, plant_meter_confirmed=True)
            result = await hass.config_entries.flow.async_configure(result["flow_id"], values)
        assert result["step_id"] == "features"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"configure_ev": True, "configure_balancing": False}
        )
    assert result["step_id"] == "ev"

    entry = MockConfigEntry(
        domain=DOMAIN,
        data=CONNECTION,
        options={"sources": {}, "single_inverter": True},
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "features"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "balancing"}
    )
    assert result["step_id"] == "balancing"


async def test_temporary_charge_override_only_offered_after_initial_setup(hass):
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)):
        result = await begin(hass)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], form_values(result, {
            "plant_mode": "balance", "plant_meter_confirmed": True,
        }))
        assert result["step_id"] == "battery"
        assert "opti_manuelle_ladegrenze" not in {m.schema for m in result["data_schema"].schema}
        hass.config_entries.flow.async_abort(result["flow_id"])
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, options={"sources": {}, "single_inverter": True})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "battery"})
    assert "opti_manuelle_ladegrenze" in {m.schema for m in result["data_schema"].schema}
    hass.config_entries.options.async_abort(result["flow_id"])


async def test_reporting_policy_is_reachable_before_validating_stale_sources(hass):
    hass.states.async_set('sensor.old_house','700',{'unit_of_measurement':'W'})
    with patch('custom_components.opti_akku.config_flow._probe',AsyncMock(return_value=PROBE)):
        result=await begin(hass)
        values=form_values(result,{'house_consumption':'sensor.old_house','source_max_age':0,'plant_mode':'external','forecast_min_load_w':0})
        with patch('custom_components.opti_akku.config_flow.dt_util.utcnow',return_value=dt_util.utcnow()+timedelta(hours=3)):
            result=await hass.config_entries.flow.async_configure(result['flow_id'], values)
        assert result['step_id']=='battery' and not result['errors'], result
        with patch('custom_components.opti_akku.async_setup_entry',AsyncMock(return_value=True)):
            saved=await finish_wizard(hass,result)
        assert saved['options']['source_max_age']==0


def test_huawei_temperature_keeps_age_gate_with_power_availability_policy(hass):
    from custom_components.opti_akku.config_flow import WizardSections
    wizard=WizardSections()
    wizard.hass=hass
    hass.states.async_set('sensor.temp','25',{'unit_of_measurement':'°C'})
    conn={'huawei_sources':{'battery_temp':'sensor.temp'}}
    assert wizard._huawei_temperature_valid(conn, {'source_max_age':0})
    with patch('custom_components.opti_akku.config_flow.dt_util.utcnow',return_value=dt_util.utcnow()+timedelta(seconds=901)):
        assert not wizard._huawei_temperature_valid(conn, {'source_max_age':0})


@pytest.mark.parametrize("value", [0.001, 0.4, 0.999])
def test_fractional_source_age_cannot_enable_availability_only(value):
    import voluptuous as vol
    from custom_components.opti_akku.config_flow import _sources_schema

    schema = _sources_schema({}, "sources")
    validator = next(v for k, v in schema.schema.items() if k.schema == "source_max_age")
    with pytest.raises(vol.Invalid):
        validator(value)
    assert validator(0) == 0
    assert validator(900) == 900


async def test_options_overview_and_maintenance_preserve_a_single_draft(hass):
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION)
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["menu_options"] == ["sources", "battery", "tariff", "forecast", "features", "maintenance", "finish"]
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "maintenance"})
    assert result["menu_options"] == ["connection", "observation", "evcc_comparison", "advanced", "init"]
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "init"})
    assert result["step_id"] == "init"
    assert not entry.options


@pytest.mark.parametrize("value,expected", [(60.0, 60), (60.5, 60), (7200.0, 7200)])
def test_tibber_age_keeps_integer_conversion(value, expected):
    import voluptuous as vol
    from custom_components.opti_akku.config_flow import _sources_schema

    schema = _sources_schema({"price_provider": "tibber"}, "advanced")
    validator = next(v for k, v in schema.schema.items() if k.schema == "price_max_age")
    result = validator(value)
    assert type(result) is int and result == expected
    with pytest.raises(vol.Invalid):
        validator(59)


async def test_source_age_zero_survives_save_and_reopen(hass):
    """Issue #103: 0 is a valid choice, not a missing value replaced by 900."""
    entry = MockConfigEntry(domain=DOMAIN, data={**CONNECTION, "shadow_mode": True},
                            options={"sources": {"pv_power": "sensor.pv"}, "single_inverter": True})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "sources"})
    assert form_values(result)["source_max_age"] == 900
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"single_inverter": True, "source_max_age": 0})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "sources"})
    assert form_values(result)["source_max_age"] == 0
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"single_inverter": True, "source_max_age": 0})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result))
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options["source_max_age"] == 0
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "sources"})
    assert form_values(result)["source_max_age"] == 0


async def test_house_age_limit_is_optional_and_can_be_cleared(hass):
    """A smoothed house source gets its own limit; an empty field inherits source_max_age."""
    entry = MockConfigEntry(domain=DOMAIN, data={**CONNECTION, "shadow_mode": True},
                            options={"sources": {"pv_power": "sensor.pv"}, "single_inverter": True})
    entry.add_to_hass(hass)

    async def save(values):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "sources"})
        shown = form_values(result)
        result = await hass.config_entries.options.async_configure(result["flow_id"], values)
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
        result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result))
        assert result["type"] == FlowResultType.CREATE_ENTRY
        return shown

    assert "house_consumption_max_age" not in await save({"single_inverter": True, "house_consumption_max_age": 3600})
    assert entry.options["house_consumption_max_age"] == 3600
    assert (await save({"single_inverter": True}))["house_consumption_max_age"] == 3600
    assert "house_consumption_max_age" not in entry.options


def test_house_age_limit_schema_accepts_zero_and_rejects_fractions():
    import voluptuous as vol
    from custom_components.opti_akku.config_flow import _sources_schema
    schema = _sources_schema({}, "sources")
    validator = next(v for k, v in schema.schema.items() if k.schema == "house_consumption_max_age")
    assert validator(0) == 0 and validator(3600.0) == 3600
    with pytest.raises(vol.Invalid):
        validator(0.5)


async def test_evcc_comparison_options_validate_entity_and_address(hass):
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION)
    entry.add_to_hass(hass)
    hass.states.async_set("sensor.evcc_battery_soc", "84", {"suggestion": {"action": "normal"}})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass, result["flow_id"], {"next_step_id": "evcc_comparison"})
    assert result["step_id"] == "evcc_comparison"
    for url in ("ftp://evcc.local", "http://user:secret@evcc.local", "http://evcc.local/?x=1",
                "http://evcc.local/#top", "http://", "http://[::1"):
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"url": url})
        assert result["errors"] == {"url": "evcc_url"}, url
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"suggestion_entity": "sensor.missing"})
    assert result["errors"] == {"suggestion_entity": "missing_or_unavailable"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"suggestion_entity": "sensor.evcc_battery_soc", "url": " http://192.0.2.20:7070/ "})
    assert result["step_id"] == "init"
    flow = hass.config_entries.options._progress[result["flow_id"]]
    assert flow._draft["evcc_comparison"] == {
        "suggestion_entity": "sensor.evcc_battery_soc", "url": "http://192.0.2.20:7070"}
    result = await configure_options(hass, result["flow_id"], {"next_step_id": "evcc_comparison"})
    suggested = {marker.schema: marker.description["suggested_value"] for marker in result["data_schema"].schema}
    assert suggested == {"suggestion_entity": "sensor.evcc_battery_soc", "url": "http://192.0.2.20:7070"}
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert flow._draft["evcc_comparison"] == {}


SBS_PROBE = {"profile": "sma_sbs", "inverter_status": 235, "model": "SMA Sunny Boy Storage (Gerätetyp 9357)",
             "model_id": 9357, "serial_number": "3012345678"}


@pytest.mark.parametrize("profile", ["sma_sbs", "sma_sunny_island"])
async def test_sbs_profile_always_creates_a_shadow_entry(hass, profile):
    """#170, #194: the read-only profiles have no control path, a disabled shadow toggle is overridden."""
    probe = AsyncMock(return_value={**SBS_PROBE, "profile": profile})
    with patch("custom_components.opti_akku.config_flow._probe", probe), patch("custom_components.opti_akku.async_setup_entry", AsyncMock(return_value=True)):
        result = await finish_wizard(hass, await begin(hass, {**CONNECTION, "profile": profile, "shadow_mode": False}),
                                     {"sources": {"single_inverter": True, "plant_meter_confirmed": True}})
    assert probe.await_args.args[1]["profile"] == profile
    assert result["data"]["profile"] == profile
    assert result["data"]["shadow_mode"] is True
    assert result["options"]["single_writer_confirmed"] is False
    assert result["result"].unique_id == f"shadow:{profile}:3012345678"


@pytest.mark.parametrize("profile", ["sma_sbs", "sma_sunny_island"])
async def test_sbs_profile_cannot_replace_an_active_connection(hass, profile):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="sma_stp_se:1234567890", data={**CONNECTION, "serial_number": "1234567890"}, options={"sources": {}})
    entry.add_to_hass(hass)
    probe = AsyncMock(return_value=SBS_PROBE)
    with patch("custom_components.opti_akku.config_flow._probe", probe):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await configure_options(hass, result["flow_id"], {"next_step_id": "connection"})
        connection = {k: v for k, v in CONNECTION.items() if k != "shadow_mode"}
        result = await hass.config_entries.options.async_configure(result["flow_id"], {**connection, "profile": profile})
    assert result["errors"] == {"base": "unsupported_device"}
    probe.assert_not_awaited()
    assert entry.data["profile"] == "sma_stp_se"


async def test_probe_uses_the_read_only_sbs_device_for_the_sbs_profile(hass):
    from contextlib import asynccontextmanager
    from custom_components.opti_akku import config_flow

    @asynccontextmanager
    async def temporary_unit(*_args):
        yield object()

    with patch.object(config_flow, "async_get_temporary_unit", temporary_unit), \
            patch.object(config_flow.SbsDevice, "__init__", return_value=None), \
            patch.object(config_flow.SbsDevice, "async_probe", AsyncMock(return_value=SBS_PROBE)) as sbs_probe, \
            patch.object(config_flow.SmaDevice, "async_probe", AsyncMock()) as stp_probe:
        assert await config_flow._probe(hass, {**CONNECTION, "profile": "sma_sbs"}) == SBS_PROBE
    sbs_probe.assert_awaited_once()
    stp_probe.assert_not_awaited()


async def test_probe_uses_the_read_only_device_for_the_sunny_island_profile(hass):
    from contextlib import asynccontextmanager
    from custom_components.opti_akku import config_flow
    from custom_components.opti_akku.sunny_island import SunnyIslandDevice

    @asynccontextmanager
    async def temporary_unit(*_args):
        yield object()

    with patch.object(config_flow, "async_get_temporary_unit", temporary_unit), \
            patch.object(SunnyIslandDevice, "__init__", return_value=None), \
            patch.object(SunnyIslandDevice, "async_probe", AsyncMock(return_value=SBS_PROBE)) as si_probe, \
            patch.object(config_flow.SmaDevice, "async_probe", AsyncMock()) as stp_probe:
        assert await config_flow._probe(hass, {**CONNECTION, "profile": "sma_sunny_island"}) == SBS_PROBE
    si_probe.assert_awaited_once()
    stp_probe.assert_not_awaited()


@pytest.mark.parametrize("enabled", [False, True])
async def test_balancing_hold_before_peak_option_defaults_off_and_persists(hass, enabled):
    """Die Option steht neben der Haltezeit und bleibt nach dem Speichern erhalten."""
    from custom_components.opti_akku.config_flow import DEFINITIONS

    key = "input_boolean.opti_balancing_halten_vor_peak"
    assert DEFINITIONS[key]["default"] is False
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION)
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    flow_id = result["flow_id"]
    result = await hass.config_entries.options.async_configure(flow_id, {"next_step_id": "features"})
    result = await hass.config_entries.options.async_configure(flow_id, {"next_step_id": "balancing"})
    fields = [marker.schema for marker in result["data_schema"].schema]
    assert fields.index("opti_balancing_halten_vor_peak") == fields.index("opti_balancing_haltezeit_h") + 1
    assert form_values(result)["opti_balancing_halten_vor_peak"] is False
    await hass.config_entries.options.async_configure(
        flow_id, form_values(result, {"opti_balancing_halten_vor_peak": enabled})
    )
    result = await hass.config_entries.options.async_configure(flow_id, {"next_step_id": "balancing"})
    assert form_values(result)["opti_balancing_halten_vor_peak"] is enabled
    await hass.config_entries.options.async_configure(flow_id, form_values(result))
    await hass.config_entries.options.async_configure(flow_id, {"next_step_id": "init"})
    result = await hass.config_entries.options.async_configure(flow_id, {"next_step_id": "finish"})
    result = await hass.config_entries.options.async_configure(flow_id, form_values(result))
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options.get("settings", {}).get(key, False) is enabled

    result = await hass.config_entries.options.async_init(entry.entry_id)
    flow_id = result["flow_id"]
    await hass.config_entries.options.async_configure(flow_id, {"next_step_id": "features"})
    result = await hass.config_entries.options.async_configure(flow_id, {"next_step_id": "balancing"})
    assert form_values(result)["opti_balancing_halten_vor_peak"] is enabled
    hass.config_entries.options.async_abort(flow_id)


OCTOPUS_GO = [{"start": "00:00:00", "end": "05:00:00", "price": 21.74},
              {"start": "05:00:00", "end": "00:00:00", "price": 31.74}]


async def test_wizard_sets_up_fixed_price_windows(hass):
    """#204: the third price source is available during first setup."""
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)), patch("custom_components.opti_akku.async_setup_entry", AsyncMock(return_value=True)):
        result = await finish_wizard(hass, await begin(hass), {
            "sources": {"single_inverter": True, "plant_meter_confirmed": True},
            "tariff": {"price_provider": "fixed_windows"},
            "price_windows": {"price_windows": OCTOPUS_GO},
            "finish": {"single_writer_confirmed": True},
        })
    assert result["options"]["price_provider"] == "fixed_windows"
    assert result["options"]["price_windows"] == [
        {"start": "00:00", "end": "05:00", "price": 21.74},
        {"start": "05:00", "end": "00:00", "price": 31.74},
    ]
    assert "price_current" not in result["options"]["sources"]


async def test_fixed_windows_options_reject_gap_and_overlap_before_save(hass):
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, unique_id="fixed-windows-flow",
                            options={"sources": {"price_current": "sensor.old_price", "price_series": "sensor.old_series"},
                                     "single_inverter": True})
    entry.add_to_hass(hass)
    original = dict(entry.options)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "tariff"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result, {"price_provider": "fixed_windows"}))
    assert result["step_id"] == "price_windows"
    form = to_field_list(result["data_schema"], custom_serializer=cv.custom_serializer)
    assert form[0]["selector"]["object"]["multiple"] is True
    assert set(form[0]["selector"]["object"]["fields"]) == {"start", "end", "price"}
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"price_windows": OCTOPUS_GO[:1]})
    assert result["errors"] == {"base": "price_windows_gap"}
    overlap = [OCTOPUS_GO[0], {**OCTOPUS_GO[1], "start": "04:00:00"}]
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"price_windows": overlap})
    assert result["errors"] == {"base": "price_windows_overlap"}
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"price_windows": []})
    assert result["errors"] == {"base": "price_windows_invalid"}
    assert dict(entry.options) == original
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"price_windows": OCTOPUS_GO})
    assert result["type"] == FlowResultType.MENU
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
    assert result["description_placeholders"]["price"] == "00:00–05:00 21.74 ct/kWh, 05:00–00:00 31.74 ct/kWh"
    result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result))
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options["price_provider"] == "fixed_windows"
    assert entry.options["price_windows"][0] == {"start": "00:00", "end": "05:00", "price": 21.74}
    assert not entry.options["sources"]


async def test_saved_fixed_windows_are_prefilled_and_hide_price_entities(hass):
    windows = [{"start": "00:00", "end": "05:00", "price": 21.74},
               {"start": "05:00", "end": "00:00", "price": 31.74}]
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, unique_id="fixed-windows-saved",
                            options={"sources": {}, "single_inverter": True,
                                     "price_provider": "fixed_windows", "price_windows": windows})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "tariff"})
    assert not {"price_current", "price_series", "price_unit"} & {marker.schema for marker in result["data_schema"].schema}
    result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result))
    assert result["step_id"] == "price_windows"
    assert form_values(result)["price_windows"] == windows
    # Changing a price later is an ordinary options change and reloads the entry.
    changed = [windows[0], {**windows[1], "price": 33.0}]
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"price_windows": changed})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result))
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options["price_windows"][1]["price"] == 33.0
    from custom_components.opti_akku.const import NO_RELOAD_OPTION_KEYS
    assert "price_windows" not in NO_RELOAD_OPTION_KEYS


async def test_final_save_rejects_corrupt_fixed_windows(hass):
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, unique_id="fixed-windows-corrupt",
                            options={"sources": {}, "single_inverter": True,
                                     "price_provider": "fixed_windows",
                                     "price_windows": [{"start": "00:00", "end": "05:00", "price": 20}]})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result))
    assert result["errors"] == {"base": "sources_changed"}


CURVE = [{"soc": 85, "power_w": 4000}, {"soc": 93, "power_w": 3000},
         {"soc": 99, "power_w": 250}, {"soc": 100, "power_w": 70}]


async def test_wizard_stores_an_optional_charge_curve(hass):
    """#205: the curve is part of 'Akku und Leistungsgrenzen' during first setup."""
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)), patch("custom_components.opti_akku.async_setup_entry", AsyncMock(return_value=True)):
        result = await finish_wizard(hass, await begin(hass), {
            "sources": {"single_inverter": True, "plant_meter_confirmed": True},
            "battery": {"charge_curve": [{"soc": 99.0, "power_w": 250.0}, {"soc": 85.0, "power_w": 4000.0}]},
            "finish": {"single_writer_confirmed": True},
        })
    assert result["options"]["charge_curve"] == [{"soc": 85, "power_w": 4000}, {"soc": 99, "power_w": 250}]


async def test_wizard_without_charge_curve_stores_nothing(hass):
    with patch("custom_components.opti_akku.config_flow._probe", AsyncMock(return_value=PROBE)), patch("custom_components.opti_akku.async_setup_entry", AsyncMock(return_value=True)):
        result = await finish_wizard(hass, await begin(hass), {
            "sources": {"single_inverter": True, "plant_meter_confirmed": True},
            "finish": {"single_writer_confirmed": True},
        })
    assert "charge_curve" not in result["options"]


@pytest.mark.parametrize("curve, code", [
    ([{"soc": 85, "power_w": 3000}, {"soc": 93, "power_w": 4000}], "charge_curve_rising"),
    ([{"soc": 85, "power_w": 3000}, {"soc": 85, "power_w": 2000}], "charge_curve_duplicate"),
    ([{"soc": s, "power_w": 100} for s in (10, 20, 30, 40, 50, 60)], "charge_curve_too_many"),
    ([{"soc": 85.5, "power_w": 100}], "charge_curve_soc"),
    ([{"soc": 85, "power_w": 70.5}], "charge_curve_power"),
])
async def test_options_reject_invalid_charge_curve_without_saving(hass, curve, code):
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, unique_id="charge-curve-invalid",
                            options={"single_inverter": True, "sources": {}})
    entry.add_to_hass(hass)
    original = dict(entry.options)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "battery"})
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result, {"charge_curve": curve}))
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "battery"
    assert result["errors"] == {"charge_curve": code}
    assert dict(entry.options) == original
    hass.config_entries.options.async_abort(result["flow_id"])


async def test_options_edit_prefill_and_clear_the_charge_curve(hass):
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, unique_id="charge-curve-edit",
                            options={"single_inverter": True, "sources": {}})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "battery"})
    form = to_field_list(result["data_schema"], custom_serializer=cv.custom_serializer)
    field = next(item for item in form if item["name"] == "charge_curve")
    assert field["optional"] is True
    assert field["selector"]["object"]["multiple"] is True
    assert set(field["selector"]["object"]["fields"]) == {"soc", "power_w"}
    assert "charge_curve" not in form_values(result)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result, {"charge_curve": list(reversed(CURVE))}))
    assert result["type"] == FlowResultType.MENU
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result))
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options["charge_curve"] == CURVE

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "battery"})
    values = form_values(result)
    assert values["charge_curve"] == CURVE
    values.pop("charge_curve")  # The frontend omits an emptied optional list.
    result = await hass.config_entries.options.async_configure(result["flow_id"], values)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], form_values(result))
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert "charge_curve" not in entry.options


@pytest.mark.parametrize("item", [{"soc": 101, "power_w": 100}, {"soc": 85, "power_w": -5},
                                  {"soc": 85, "power_w": 10001}])
async def test_charge_curve_selector_rejects_out_of_range_values(hass, item):
    from homeassistant.data_entry_flow import InvalidData

    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, unique_id="charge-curve-range",
                            options={"single_inverter": True, "sources": {}})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "battery"})
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"], form_values(result, {"charge_curve": [item]}))
    assert "charge_curve" not in entry.options
    hass.config_entries.options.async_abort(result["flow_id"])


def test_charge_curve_is_copied_to_shadow_entries():
    from custom_components.opti_akku.config_flow import SHADOW_COPY_OPTIONS
    assert "charge_curve" in SHADOW_COPY_OPTIONS


async def test_planned_hot_water_start_requires_meter_and_is_saved(hass):
    entry = MockConfigEntry(domain="opti_akku", title="Test",
                            data={"host": "127.0.0.1", "port": 502, "unit_id": 3},
                            options={"single_inverter": True, "sources": {}})
    entry.add_to_hass(hass)
    hass.states.async_set("sensor.dhw_start", "2026-09-14T15:00:00+00:00",
                          {"device_class": "timestamp"})
    hass.states.async_set("sensor.heat", "20", {"unit_of_measurement": "W"})
    hass.states.async_set("binary_sensor.dhw", "off")
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await configure_options(hass, result["flow_id"], {"next_step_id": "demand"})
    schema = result["data_schema"].schema
    minutes = next(k for k in schema if k.schema == "dhw_run_minutes")
    assert minutes.default() == 75
    result = await hass.config_entries.options.async_configure(result["flow_id"], {
        "enabled": True, "dhw_cycle_kwh": 1.2, "dhw_planned_start": "sensor.dhw_start"})
    assert result["errors"]["dhw_planned_start"] == "demand_dhw_plan"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {
        "enabled": True, "dhw_cycle_kwh": 1.2, "dhw_planned_start": "sensor.missing",
        "heat_power": "sensor.heat", "dhw_active": "binary_sensor.dhw"})
    assert result["errors"]["dhw_planned_start"] == "missing_or_stale"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {
        "enabled": True, "dhw_cycle_kwh": 1.2, "dhw_planned_start": "sensor.dhw_start",
        "dhw_run_minutes": 60, "heat_power": "sensor.heat", "dhw_active": "binary_sensor.dhw"})
    assert result["type"] == "menu"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "finish"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    cfg = entry.options["demand_forecast"]
    assert cfg["dhw_planned_start"] == "sensor.dhw_start"
    assert cfg["dhw_run_minutes"] == 60
    assert "dhw_planned_start" not in cfg["sources"]


async def test_forecast_fetch_time_source_is_validated_and_kept(hass):
    """Optional last forecast fetch (#264): a timestamp or nothing."""
    entry = MockConfigEntry(domain=DOMAIN, data=CONNECTION, options={"sources": {}, "single_inverter": True})
    entry.add_to_hass(hass)
    hass.states.async_set("sensor.polled_text", "gestern")
    hass.states.async_set("sensor.polled", "2026-12-06T09:00:00+00:00", {"device_class": "timestamp"})

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "forecast"})
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result, {"forecast_polled_source": "sensor.polled_text"}))
    assert result["errors"]["forecast_polled_source"] == "invalid_timestamp"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_values(result, {"forecast_polled_source": "sensor.polled"}))
    assert not result.get("errors")
    flow = hass.config_entries.options._progress[result["flow_id"]]
    assert flow._draft["forecast_polled_source"] == "sensor.polled"
    hass.config_entries.options.async_abort(result["flow_id"])
