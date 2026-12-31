"""Standby reserve before a planned grid charge (issue #222)."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.opti_akku.alerts import SMA_STANDBY_STATUS_CODES
from custom_components.opti_akku.battery_model import BatteryModel
from custom_components.opti_akku.engine import Evaluation
from custom_components.opti_akku.fixed_prices import fixed_price_plan
from custom_components.opti_akku.standby_reserve import (
    STANDBY_CHARGE_DECISION,
    STANDBY_RESERVE_DECISION,
    apply_standby_reserve,
    grid_charge_blocked,
    next_grid_charge,
)

TZ = ZoneInfo("Europe/Berlin")
# Lossless and free: the precharge condition reduces to window, spread and peaks.
NEUTRAL = BatteryModel(1.0, 1.0, 0.0, 0.0, "configured")


def local(day, hour, minute=0):
    return datetime(2026, 11, day, hour, minute, tzinfo=TZ).astimezone(UTC)


def day_prices(default, *ranges):
    """96 quarter-hour prices; ranges are ((h, m), (h, m), price), end exclusive."""
    values = [default] * 96
    for (h1, m1), (h2, m2), price in ranges:
        for index in range((h1 * 60 + m1) // 15, (h2 * 60 + m2) // 15):
            values[index] = price
    return values


def series(cheap_from=(2, 0), cheap_to=(4, 0), peak_from=(7, 0), peak_to=(9, 0)):
    """Evening 32 ct, a cheap window at 22 ct and a 45 ct morning peak."""
    today = day_prices(32.0, ((17, 0), (20, 0), 40.0))
    tomorrow = day_prices(32.0, (peak_from, peak_to, 45.0), (cheap_from, cheap_to, 22.0))
    return {"today": today, "tomorrow": tomorrow}


def window(**overrides):
    args = dict(now=local(14, 23, 5), timezone=TZ, price_series=series(),
                horizon_end=local(15, 10, 0).isoformat(), sunrise=local(15, 7, 40).isoformat(),
                grid_charging=True, peak_reserve_active=True, surcharge_ct=5, spread_ct=10,
                feed_in_ct=7, maxsoc=95, battery_model=NEUTRAL)
    args.update(overrides)
    return next_grid_charge(**args)


def test_cheap_night_window_before_sunrise_is_planned():
    result = window()
    assert result["status"] == "planned"
    assert result["kind"] == "grid_precharge"
    assert result["at"] == local(15, 2, 0).isoformat()
    assert result["sunrise"] == local(15, 7, 40).isoformat()


def test_window_after_sunrise_is_not_planned():
    # The cheap slot lies after sunrise: PV wakes the inverter before that.
    # Without the cheap slot the strategy would charge right away, so the
    # same prices with that slot before sunrise are planned.
    late = series(cheap_from=(7, 45), cheap_to=(8, 15), peak_from=(8, 30), peak_to=(10, 0))
    result = window(price_series=late, horizon_end=local(15, 11, 0).isoformat())
    assert result["status"] == "none"
    assert window(price_series=late, horizon_end=local(15, 11, 0).isoformat(),
                  sunrise=local(15, 8, 0).isoformat())["status"] == "planned"


def test_too_small_spread_plans_no_window():
    assert window(spread_ct=30)["status"] == "none"


def test_uneconomic_window_with_default_model_is_not_planned():
    # 45 ct does not pay for 22 ct grid energy plus losses, wear and margin
    # under a strict model; the strategy would not precharge either.
    strict = BatteryModel(0.9, 0.9, 30.0, 10.0, "configured")
    assert window(battery_model=strict)["status"] == "none"


@pytest.mark.parametrize("overrides,status", [
    ({"grid_charging": False}, "grid_charging_off"),
    ({"peak_reserve_active": False}, "none"),
    ({"sunrise": None}, "data_missing"),
    ({"horizon_end": "kaputt"}, "data_missing"),
    ({"price_series": {}}, "data_missing"),
    ({"surcharge_ct": None}, "data_missing"),
])
def test_missing_preconditions_plan_nothing(overrides, status):
    assert window(**overrides)["status"] == status


@pytest.mark.parametrize("peak_reserve_active", [True, False])
def test_price_below_feed_in_before_sunrise_needs_no_peak(peak_reserve_active):
    """First grid branch of decisions.yaml: independent of peaks, also after the last one."""
    prices = {"today": day_prices(32.0), "tomorrow": day_prices(32.0, ((5, 0), (5, 30), 6.0))}
    result = window(price_series=prices, peak_reserve_active=peak_reserve_active, surcharge_ct=None)
    assert (result["status"], result["kind"]) == ("planned", "grid_below_feed_in")
    assert result["at"] == local(15, 5, 0).isoformat()
    # The same slot after sunrise: PV wakes the inverter first.
    assert window(price_series=prices, peak_reserve_active=peak_reserve_active,
                  sunrise=local(15, 4, 50).isoformat())["status"] == "none"


def test_price_below_feed_in_waits_for_the_cheaper_slot_after_sunrise():
    """#287: 1 ct at 05:00 is no charging window while -2 ct follows after sunrise."""
    # Flat cheap night: no peak in between, the window reaches the lower price.
    flat = {"today": day_prices(2.5), "tomorrow": day_prices(2.5, ((5, 0), (5, 30), 1.0), ((9, 0), (9, 30), -2.0))}
    assert window(price_series=flat)["status"] == "none"
    # Within the entry band of 0.5 ct the earlier slot is already the window.
    near = {"today": day_prices(2.5), "tomorrow": day_prices(2.5, ((5, 0), (5, 30), 1.0), ((9, 0), (9, 30), 0.6))}
    assert window(price_series=near)["at"] == local(15, 5, 0).isoformat()
    # A peak in between that pays off against 1 ct ends the window: 05:00 counts.
    peak = {"today": day_prices(32.0), "tomorrow": day_prices(32.0, ((5, 0), (5, 30), 1.0), ((9, 0), (9, 30), -2.0))}
    assert window(price_series=peak)["at"] == local(15, 5, 0).isoformat()
    # Beyond the horizon the strategy does not see the lower price either.
    assert window(price_series=flat, horizon_end=local(15, 8, 30).isoformat())["at"] == local(15, 5, 0).isoformat()


@pytest.mark.parametrize("peak_reserve_active", [True, False])
def test_feed_in_window_of_tomorrow_ignores_todays_prices(peak_reserve_active):
    """#291 review: after midnight today's prices leave the percentiles; the plan must not flip."""
    today = day_prices(0.0, ((23, 0), (24, 0), 8.0))
    tomorrow = day_prices(8.0, ((5, 0), (6, 0), 4.0), ((9, 0), (10, 0), -2.0), ((10, 0), (18, 0), 3.0))
    args = {"feed_in_ct": 5, "surcharge_ct": 5, "peak_reserve_active": peak_reserve_active,
            "horizon_end": local(16, 0, 0).isoformat()}
    before = window(price_series={"today": today, "tomorrow": tomorrow}, **args)
    after = window(price_series={"today": tomorrow, "tomorrow": []}, now=local(15, 0, 5), **args)
    assert before["status"] == after["status"] == "none"


@pytest.mark.parametrize("hour", [4, 5, 7])
def test_slots_blocked_by_the_price_level_are_not_planned(hour):
    """#291 review: at EXPENSIVE the strategy never precharges, even before a higher peak."""
    prices = day_prices(8.0, ((4, 0), (9, 0), 22.0), ((9, 0), (10, 0), 45.0), ((10, 0), (11, 0), 22.0))
    result = window(price_series={"today": prices, "tomorrow": []}, now=local(15, hour),
                    horizon_end=local(15, 11, 0).isoformat(), feed_in_ct=0)
    assert result["status"] == "none"


def tariff_window(tariff, at, *, known=True, horizon_end=None, **overrides):
    """Verdict for a fixed tariff as the coordinator asks for it; long horizon by default."""
    midnight = at.replace(hour=0, minute=0) + timedelta(days=1)
    prices = fixed_price_plan(tariff, at)[1]
    if known:
        prices["day_after_tomorrow"] = fixed_price_plan(tariff, midnight)[1]["tomorrow"]
    now = at.astimezone(UTC)
    rising = at.replace(hour=7, minute=40) + timedelta(days=1 if at.hour > 12 else 0)
    return window(now=now, price_series=prices, sunrise=rising.isoformat(),
                  horizon_end=(horizon_end or now + timedelta(hours=36)).isoformat(), **overrides)


def tariff_of(*starts):
    return [{"start": start, "end": starts[(i + 1) % len(starts)][0], "price": price}
            for i, (start, price) in enumerate(starts)]


@pytest.mark.parametrize(("cheap_end", "evening", "status"), [
    ("23:00", datetime(2026, 10, 23, 23, 5, tzinfo=TZ), "planned"),
    ("22:45", datetime(2026, 3, 27, 23, 5, tzinfo=TZ), "none"),
])
@pytest.mark.parametrize("known", [True, False])
async def test_fixed_tariff_plan_does_not_flip_at_midnight_before_a_clock_change(
        hass, cheap_end, evening, status, known):
    """#291 review: a fixed tariff knows the 25 or 23 hour day right after midnight."""
    await hass.config.async_set_time_zone("Europe/Berlin")
    tariff = tariff_of((cheap_end, 45.0), ("03:00", 22.0), ("08:00", 45.0), ("11:00", 8.0))
    end = evening + timedelta(hours=12)
    assert (tariff_window(tariff, evening, known=known, horizon_end=end)["status"] == status) is known
    after = evening.replace(hour=0) + timedelta(days=1)
    assert tariff_window(tariff, after, horizon_end=end)["status"] == status


async def test_fixed_tariff_plan_sees_the_peaks_of_the_day_after_tomorrow(hass):
    """#291 review: the 36 h horizon reaches into that day, so its peaks count for tomorrow's slots."""
    await hass.config.async_set_time_zone("Europe/Berlin")
    tariff = tariff_of(("00:00", 25.0), ("03:00", 22.0), ("08:00", 25.0), ("10:00", 45.0), ("11:00", 8.0),
                       ("23:00", 45.0))
    evening = datetime(2026, 10, 23, 23, 5, tzinfo=TZ)
    assert tariff_window(tariff, evening)["status"] == "none"
    for hour in (0, 3):
        assert tariff_window(tariff, evening.replace(day=24, hour=hour))["status"] == "none"


async def test_slot_starting_at_the_end_of_the_moving_horizon_counts(hass):
    """#291 review: at 00:00:01 the 36 h horizon already includes the slot from 12:00."""
    await hass.config.async_set_time_zone("Europe/Berlin")
    tariff = tariff_of(("00:00", 20.0), ("01:00", 29.0), ("10:00", 42.0), ("11:00", 29.0), ("15:00", 8.0),
                       ("23:00", 29.0))
    evening = datetime(2026, 11, 14, 23, 5, tzinfo=TZ)
    assert tariff_window(tariff, evening)["status"] == "none"
    assert tariff_window(tariff, datetime(2026, 11, 15, 0, 0, 1, tzinfo=TZ))["status"] == "none"


def test_today_does_not_know_the_day_after_tomorrow_yet():
    prices = {"today": day_prices(32.0), "tomorrow": day_prices(32.0)}
    end = (local(14, 23, 5) + timedelta(hours=36)).isoformat()
    late = {**prices, "day_after_tomorrow": day_prices(32.0, ((7, 0), (9, 0), 60.0))}
    assert window(price_series=prices, horizon_end=end)["status"] == "none"
    # From midnight on the peak is known: the first slot of tomorrow counts, not the current one.
    assert window(price_series=late, horizon_end=end)["at"] == local(15, 0, 0).isoformat()


PLANNED = {"status": "planned", "at": local(15, 2, 0).isoformat(), "kind": "grid_precharge"}


def evaluation(mode="Akku Dynamisch", soc=3, minsoc=0, sun="below_horizon", decision_id="above_target", maxsoc=95):
    return Evaluation(
        {"sensor.opti_strategie_vorschau": mode, "sensor.opti_soc": soc,
         "input_number.minsoc": minsoc, "input_number.maxsoc": maxsoc, "sun.sun": sun,
         "sensor.opti_price_level": "NORMAL"},
        {"sensor.opti_strategie_vorschau": {"grund": "ueber Ziel-SoC"}},
        mode, "ueber Ziel-SoC", {}, decision_id=decision_id)


def apply(result=None, *, reserve=3, backend="sma", plan=PLANNED, latched=False, eligible=True, charging=False):
    return apply_standby_reserve(result or evaluation(), reserve_soc=reserve, backend=backend,
                                 window=plan, latched=latched, eligible=eligible, timezone=TZ, charging=charging)


@pytest.mark.parametrize("mode", ["Akku Dynamisch", "Akku nur Entladen", "Akku Automatisch"])
def test_reserve_blocks_discharge_when_grid_charge_is_planned(mode):
    held, report, latched = apply(evaluation(mode))
    assert held.mode == "Akku nur Laden"
    assert held.decision_id == STANDBY_RESERVE_DECISION
    assert held.reason == "Standby-Reserve (3 %, Netzladen ab 02:00 geplant)"
    assert held.states["sensor.opti_strategie_vorschau"] == "Akku nur Laden"
    assert held.attributes["sensor.opti_strategie_vorschau"]["grund"] == held.reason
    assert (report["status"], report["controls_battery"], latched) == ("holding", True, True)
    assert report["grid_charge"] == PLANNED


def test_reserve_releases_two_points_above_once_latched():
    assert apply(evaluation(soc=4))[1]["status"] == "armed"
    assert apply(evaluation(soc=5), latched=True)[1]["status"] == "holding"
    held, report, latched = apply(evaluation(soc=6), latched=True)
    assert (held.mode, report["status"], latched) == ("Akku Dynamisch", "armed", False)


@pytest.mark.parametrize("mode", ["Akku nur Laden", "Akku Pause", "Akku Netzladen"])
def test_non_discharging_modes_stay_and_keep_the_latch(mode):
    source = evaluation(mode)
    held, report, latched = apply(source)
    assert held is source
    assert (report["status"], report["controls_battery"], latched) == ("not_discharging", False, True)


@pytest.mark.parametrize("kwargs,source,status", [
    ({"reserve": 0}, None, "disabled"),
    ({"reserve": None}, None, "disabled"),
    ({"backend": "huawei_solar"}, None, "backend_not_supported"),
    ({"eligible": False}, None, "manual_or_strategy_disabled"),
    ({}, evaluation(sun="above_horizon"), "daylight"),
    ({"plan": {"status": "none"}}, None, "no_grid_charge_planned"),
    ({}, evaluation(minsoc=3), "minsoc_covers"),
    ({}, evaluation(minsoc=10, soc=10), "minsoc_covers"),
    ({}, evaluation(soc="unavailable"), "data_missing"),
])
def test_reserve_releases_without_all_preconditions(kwargs, source, status):
    source = source or evaluation()
    held, report, latched = apply(source, latched=True, **kwargs)
    assert held is source
    assert (report["status"], report["controls_battery"], latched) == (status, False, False)


@pytest.mark.parametrize("minsoc", [0, 3, 10])
@pytest.mark.parametrize("soc", [0, 2])
def test_below_the_reserve_a_maintenance_charge_starts(minsoc, soc):
    """#291: MinSOC is a discharge lock only; self-discharge still empties the battery."""
    source = evaluation("Akku nur Laden", soc=soc, minsoc=minsoc, decision_id="minimum_soc")
    held, report, latched = apply(source)
    assert (held.mode, held.decision_id) == ("Akku Netzladen", STANDBY_CHARGE_DECISION)
    assert held.reason == "Standby-Reserve: Erhaltungsladung bis 5 % (Netzladen ab 02:00 geplant)"
    assert held.states["sensor.opti_strategie_vorschau"] == "Akku Netzladen"
    assert (report["status"], report["target_soc"], report["controls_battery"], latched) == (
        "charging", 5, True, True)


def test_maintenance_charge_runs_to_the_release_band_and_does_not_restart_there():
    source = evaluation("Akku nur Laden", soc=4, minsoc=10, decision_id="minimum_soc")
    assert apply(source, charging=True)[0].decision_id == STANDBY_CHARGE_DECISION
    assert apply(source)[1]["status"] == "minsoc_covers"
    done = evaluation("Akku nur Laden", soc=5, minsoc=10, decision_id="minimum_soc")
    assert apply(done, charging=True)[0] is done
    # With a lower MinSOC the discharge lock takes over at the target.
    held, report, _latched = apply(evaluation(soc=5), latched=True, charging=True)
    assert (held.mode, report["status"]) == ("Akku nur Laden", "holding")


def test_maintenance_charge_never_exceeds_maxsoc():
    source = evaluation(soc=3, minsoc=0, maxsoc=4)
    assert apply(source, charging=True)[1]["target_soc"] == 4
    full = evaluation("Akku nur Laden", soc=2, minsoc=1, maxsoc=2, decision_id="minimum_soc")
    assert apply(full)[0] is full


def with_states(source, **states):
    return replace(source, states={**source.states, **{f"{key.replace('__', '.')}": v for key, v in states.items()}})


@pytest.mark.parametrize("extra", [
    {"sensor__opti_price_level": "EXPENSIVE"}, {"sensor__opti_price_level": "VERY_EXPENSIVE"},
    {"sensor__opti_price_level": "unknown"}, {"binary_sensor__opti_ev_schnellladung": "on"}])
@pytest.mark.parametrize(("mode", "minsoc", "decision"), [
    ("Akku nur Laden", 10, "minimum_soc"), ("Akku nur Entladen", 0, "peak_l1"), ("Akku nur Laden", 0, "ev_lock"),
    ("Akku Pause", 0, "peak_rank_hold")])
def test_maintenance_charge_waits_for_peaks_and_ev_until_almost_empty(extra, mode, minsoc, decision):
    """At SoC <= MinSOC the strategy reports minimum_soc in a peak too, so the states decide."""
    def run(soc, **kwargs):
        return apply(with_states(evaluation(mode, soc=soc, minsoc=minsoc, decision_id=decision), **extra), **kwargs)

    held, report, _latched = run(2)
    assert held.mode in ("Akku nur Laden", "Akku Pause") and held.decision_id != STANDBY_CHARGE_DECISION
    assert report["status"] == ("holding" if mode == "Akku nur Entladen" else "charge_waiting")
    assert run(1)[0].decision_id == STANDBY_CHARGE_DECISION
    # A started charge ends within minutes and is not interrupted.
    assert run(2, charging=True)[0].decision_id == STANDBY_CHARGE_DECISION


def test_no_waiting_status_when_the_charge_could_not_start_anyway():
    source = with_states(evaluation("Akku nur Laden", soc=10, minsoc=10, maxsoc=10, decision_id="minimum_soc"),
                         sensor__opti_price_level="EXPENSIVE")
    held, report, _latched = apply(source, reserve=12)
    assert held is source and report["status"] == "not_discharging"


def test_missing_current_price_still_charges_when_almost_empty():
    """#291 review: the strategy then reports price_unavailable instead of a price branch."""
    def run(soc):
        source = evaluation(soc=soc, decision_id="price_unavailable")
        return apply(with_states(source, sensor__opti_price_level="unavailable"))[0]

    assert run(2).decision_id == STANDBY_RESERVE_DECISION
    assert run(1).decision_id == STANDBY_CHARGE_DECISION


def test_grid_charge_of_the_strategy_is_not_reported_as_below_reserve():
    source = evaluation("Akku Netzladen", soc=2, minsoc=10, decision_id="peak_precharge")
    held, report, _latched = apply(source)
    assert held is source and report["status"] == "grid_charging"


@pytest.mark.parametrize("decision", ["balancing_hold", "ev_priority", "unknown"])
def test_maintenance_charge_yields_to_protective_decisions(decision):
    source = evaluation("Akku nur Laden", soc=2, minsoc=10, decision_id=decision)
    held, report, _latched = apply(source, charging=True)
    assert held is source
    assert (report["status"], report["controls_battery"]) == ("below_reserve", False)
    # Waiting is reported only for a decision the charge may replace.
    assert apply(with_states(source, sensor__opti_price_level="EXPENSIVE"))[1]["status"] == "below_reserve"
    # A discharging decision at a lower MinSOC is still blocked.
    assert apply(evaluation("Akku nur Entladen", soc=2, decision_id=decision))[0].mode == "Akku nur Laden"


def test_maintenance_charge_needs_every_precondition():
    source = evaluation("Akku nur Laden", soc=2, minsoc=10, decision_id="minimum_soc")
    day = evaluation("Akku nur Laden", soc=2, minsoc=10, sun="above_horizon", decision_id="minimum_soc")
    for kwargs in ({"plan": {"status": "none"}}, {"reserve": 0}, {"backend": "huawei_solar"}, {"eligible": False}):
        assert apply(source, charging=True, **kwargs)[0] is source
    assert apply(day, charging=True)[0] is day
    # Pause and a running grid charge of the strategy stay untouched.
    for mode in ("Akku Pause", "Akku Netzladen"):
        other = evaluation(mode, soc=2, decision_id="minimum_soc")
        assert apply(other)[0] is other


def blocked_data(**overrides):
    data = {"online": True, "mode": "Akku Netzladen",
            "connection_status": {"status": "not_ready", "inverter_status": 16777213},
            "states": {"sun.sun": "below_horizon", "sensor.opti_pv_generation_w": 0,
                       "sensor.opti_battery_power_w": 0, "sensor.opti_soc": 0,
                       "input_number.minsoc": 0},
            "standby_reserve": {"reserve_soc": 3.0}}
    data.update(overrides)
    return data


def test_grid_charge_blocked_needs_standby_code_night_and_grid_request():
    assert grid_charge_blocked(blocked_data(), SMA_STANDBY_STATUS_CODES)
    night = blocked_data()["states"]
    # Up to the reserve plus its release band counts as empty.
    assert grid_charge_blocked(blocked_data(states={**night, "sensor.opti_soc": 5}), SMA_STANDBY_STATUS_CODES)
    for overrides in (
        # A safety rule replaced the grid charge wish (e.g. Pause): not this incident.
        {"mode": "Akku Pause"},
        {"states": {**night, "sensor.opti_soc": 6}},
        {"states": {**night, "sensor.opti_pv_generation_w": 120}},
        {"states": {**night, "sensor.opti_battery_power_w": -300}},
        {"states": {**night, "sensor.opti_battery_power_w": "unavailable"}},
        {"states": {**night, "input_number.minsoc": None}},
        {"online": False},
        {"connection_status": {"status": "ready", "inverter_status": 235}},
        {"connection_status": {"status": "not_ready", "inverter_status": 4242}},
        {"states": {**night, "sun.sun": "above_horizon"}},
        {"states": None},
        {"connection_status": None},
    ):
        assert not grid_charge_blocked(blocked_data(**overrides), SMA_STANDBY_STATUS_CODES)


@pytest.fixture
async def alerts(hass):
    from homeassistant.components import persistent_notification
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.opti_akku.alerts import HealthAlerts

    await hass.config.async_set_time_zone("Europe/Berlin")
    await persistent_notification.async_setup(hass, {})
    entry = MockConfigEntry(domain="opti_akku", title="Opti Test", data={}, options={})
    entry.add_to_hass(hass)
    obj = HealthAlerts(hass, entry)
    yield obj
    await obj.async_stop()


def health(**overrides):
    defaults = {"write_enabled": True, "mode": "Akku Netzladen",
                "standby_reserve": {"status": "disabled", "reserve_soc": 0.0}}
    return blocked_data(**{**defaults, **overrides})


def at(seconds):
    from datetime import timedelta
    from unittest.mock import patch

    return patch("custom_components.opti_akku.alerts.dt_util.utcnow",
                 return_value=local(15, 2, 0) + timedelta(seconds=seconds))


async def test_blocked_grid_charge_opens_a_repair_issue_until_it_works_again(hass, alerts):
    from homeassistant.helpers import issue_registry as ir

    registry = ir.async_get(hass)
    issue_id = f"grid_charge_standby_{alerts.entry.entry_id}"
    with at(0):
        data = health()
        alerts.update(data)
    assert data["connection_status"]["standby"] == "grid_charge_blocked"
    with at(119):
        alerts.update(health())
    assert registry.async_get_issue("opti_akku", issue_id) is None
    with at(120):
        alerts.update(health())
    issue = registry.async_get_issue("opti_akku", issue_id)
    assert issue is not None
    assert issue.translation_key == "grid_charge_standby"
    assert issue.severity == ir.IssueSeverity.WARNING
    assert issue.is_persistent is True
    assert issue.translation_placeholders == {"entry": "Opti Test", "time": "02:00", "reserve": "0"}
    # Morning: the standby ended without grid charging; the issue stays visible.
    with at(6 * 3600):
        alerts.update(health(mode="Akku Dynamisch",
                             connection_status={"status": "ready", "inverter_status": 235},
                             states={"sun.sun": "above_horizon"}))
    assert registry.async_get_issue("opti_akku", issue_id) is not None
    # A ready device alone, or a failed grid charge command, proves nothing.
    for result in ("not_attempted", "failed", "superseded"):
        with at(20 * 3600):
            alerts.update(health(connection_status={"status": "ready", "inverter_status": 235},
                                 command_result_this_update=result,
                                 command_confirmation="idle_or_confirmed"))
        assert registry.async_get_issue("opti_akku", issue_id) is not None
    # A restart or reload keeps the issue and its lifecycle.
    from custom_components.opti_akku.alerts import HealthAlerts

    await alerts.async_stop()
    assert registry.async_get_issue("opti_akku", issue_id) is not None
    alerts = HealthAlerts(hass, alerts.entry)
    # A confirmed grid charge closes it.
    with at(24 * 3600):
        alerts.update(health(connection_status={"status": "ready", "inverter_status": 235},
                             command_result_this_update="confirmed"))
    assert registry.async_get_issue("opti_akku", issue_id) is None


async def test_no_repair_issue_without_write_permission_or_for_short_blips(hass, alerts):
    from homeassistant.helpers import issue_registry as ir

    registry = ir.async_get(hass)
    issue_id = f"grid_charge_standby_{alerts.entry.entry_id}"
    for seconds in (0, 300):
        with at(seconds):
            alerts.update(health(write_enabled=False))
    assert registry.async_get_issue("opti_akku", issue_id) is None
    with at(400):
        alerts.update(health())
    with at(450):
        alerts.update(health(connection_status={"status": "ready", "inverter_status": 235}))
    with at(600):
        alerts.update(health())
    assert registry.async_get_issue("opti_akku", issue_id) is None


async def test_removing_the_entry_removes_the_repair_issue(hass, alerts):
    from homeassistant.helpers import issue_registry as ir

    for seconds in (0, 120):
        with at(seconds):
            alerts.update(health(standby_reserve={"reserve_soc": 3.0}))
    issue_id = f"grid_charge_standby_{alerts.entry.entry_id}"
    registry = ir.async_get(hass)
    assert registry.async_get_issue("opti_akku", issue_id).translation_placeholders["reserve"] == "3"
    await alerts.async_stop()
    assert registry.async_get_issue("opti_akku", issue_id) is not None
    from custom_components.opti_akku import async_remove_entry

    await async_remove_entry(hass, alerts.entry)
    assert registry.async_get_issue("opti_akku", issue_id) is None
