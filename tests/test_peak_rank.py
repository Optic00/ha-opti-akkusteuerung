"""Shadow price-rank allocation for the peak ladder (L1/L2)."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.opti_akku.battery_model import BatteryModel
from custom_components.opti_akku.engine import StrategyEngine
from custom_components.opti_akku.engine import Evaluation
from custom_components.opti_akku.peak_rank import (
    HOLD_DECISION,
    PeakRankShadow,
    _grid_charge_possible,
    apply_peak_rank_hold,
    peak_rank_check,
)

TZ = ZoneInfo("Europe/Berlin")
# Lossless and free: the economic precharge condition reduces to price <= average,
# so these cases keep testing window, spread and SoC only. The economic mirror has
# its own tests with the default model.
NEUTRAL = BatteryModel(1.0, 1.0, 0.0, 0.0, "configured")
DEFAULT = BatteryModel.default()


def local(day, hour, minute=0):
    return datetime(2026, 10, day, hour, minute, tzinfo=TZ).astimezone(UTC)


def day_prices(default, *ranges):
    """96 quarter-hour prices; ranges are ((h, m), (h, m), price), end exclusive."""
    values = [default] * 96
    for (h1, m1), (h2, m2), price in ranges:
        for index in range((h1 * 60 + m1) // 15, (h2 * 60 + m2) // 15):
            values[index] = price
    return values


def series(night=42.0):
    """Evening peak 16:45-19:00 at 44 ct (18:00 at 44.7), morning peak 07:30-08:45 at 51-53 ct."""
    today = day_prices(30.0, ((16, 45), (19, 0), 44.0), ((18, 0), (18, 15), 44.7),
                       ((19, 0), (24, 0), night))
    tomorrow = day_prices(30.0, ((0, 0), (7, 30), night), ((7, 30), (8, 45), 51.0),
                          ((7, 45), (8, 0), 53.0))
    return {"today": today, "tomorrow": tomorrow}


# Learned morning load including the 20 % profile margin.
MORNING_LOAD = {str(int(local(19, hour).timestamp())): 1600.0 for hour in (7, 8)}


def check(**overrides):
    args = dict(now=local(18, 17, 0), timezone=TZ, price_series=series(),
                horizon_end=local(19, 11, 1).isoformat(), load_hours=MORNING_LOAD,
                fallback_load_kw=0.8, surcharge_ct=5, soc=23, capacity_kwh=12.8, minsoc=5,
                decision_id="peak_l1", peak_reserve_active=True, grid_charging=True,
                spread_ct=10, feed_in_ct=7, score=1, discharge_efficiency=0.9,
                battery_model=NEUTRAL)
    args.update(overrides)
    return peak_rank_check(**args)


def test_evening_peak_holds_for_more_expensive_morning_peak():
    result = check()
    assert result["status"] == "ready"
    assert result["verdict"] == "hold"
    assert result["rank_discharges"] is False
    # 2.07 kWh usable: 2.0 kWh morning peak, the rest serves the 44.7 ct slot.
    assert result["usable_kwh"] == 2.074
    assert result["threshold_price_ct"] == 44.7
    assert result["current_price_ct"] == 44.0
    assert result["refill_kind"] == "pv_horizon"
    assert result["refill_at"] == local(19, 11, 1).isoformat()
    assert result["covers_all"] is False
    assert result["reason"].startswith("Halten:")
    assert result["observation_only"] is True and result["controls_battery"] is False


def test_highest_evening_slot_is_still_served():
    result = check(now=local(18, 18, 0))
    assert result["verdict"] == "discharge"
    assert result["current_price_ct"] == 44.7


def test_enough_energy_for_both_peaks_discharges():
    # Night at 33 ct stays below the 35 ct peak filter; without grid charging
    # only the evening and the morning peak draw on the battery.
    result = check(soc=60, price_series=series(night=33.0), grid_charging=False)
    assert result["verdict"] == "discharge"
    assert result["covers_all"] is True
    assert result["reason"].startswith("Entladen:")


@pytest.mark.parametrize("soc,usable,covers_all", [
    pytest.param(10, 0.45, False, id="exact_exhaustion"),
    pytest.param(5, 0, False, id="zero_usable"),
    pytest.param(15, 0.9, True, id="exact_coverage"),
])
def test_coverage_uses_total_demand(soc, usable, covers_all):
    prices = {"today": day_prices(30, ((17, 30), (17, 45), 53),
                                  ((17, 45), (18, 0), 51))}
    result = check(now=local(18, 17, 30), horizon_end=local(18, 18).isoformat(),
                   price_series=prices, load_hours={}, fallback_load_kw=1.8,
                   capacity_kwh=10, soc=soc, grid_charging=False)
    assert result["status"] == "ready"
    assert result["peak_slots"] == 2
    assert result["usable_kwh"] == pytest.approx(usable)
    assert result["demand_kwh"] == pytest.approx(0.9)
    assert result["covers_all"] is covers_all
    assert ("reichen für alle 2 Peak-Slots" in result["reason"]) is covers_all


def test_cheap_refill_without_future_soc_is_uncertain():
    result = check(price_series=series(night=30.0))
    assert result["status"] == result["verdict"] == "uncertain"
    assert result["possible_refill_kind"] == "grid_precharge"
    assert result["possible_refill_at"] == local(18, 19, 0).isoformat()
    assert result["detail"] == "future_charge_conditions"
    assert result["reason"].startswith("Unsicher:")
    for key in ("refill_at", "refill_kind", "covers_all", "rank_discharges"):
        assert key not in result


def test_cheap_night_without_grid_charging_is_no_refill():
    result = check(price_series=series(night=30.0), grid_charging=False)
    assert result["verdict"] == "hold"
    assert result["refill_kind"] == "pv_horizon"


def test_refill_needs_the_full_spread_to_the_peak_average():
    # From 19:00 the peak average is 51.4 ct (4 x 51, 1 x 53), the night 30 ct.
    assert check(price_series=series(night=30.0), spread_ct=21)["possible_refill_kind"] == "grid_precharge"
    assert check(price_series=series(night=30.0), spread_ct=22)["refill_kind"] == "pv_horizon"


def test_night_peak_slots_are_no_precharge_refill():
    # At 42 ct the night counts as peak itself. Like the template
    # (aktueller_slot_peak blocks peak precharging, issue #276), a peak slot is
    # no grid refill however small the spread is.
    for spread_ct in (10, 7, 6.5):
        assert check(spread_ct=spread_ct)["refill_kind"] == "pv_horizon"


@pytest.mark.parametrize(
    ("spread_ct", "feed_in_ct", "kind"),
    [(100, 7, "grid_below_feed_in"), (10, 0, "grid_precharge")],
)
@pytest.mark.parametrize("minute", [0, 15])
def test_refill_window_uses_only_remaining_slots_after_an_earlier_peak(spread_ct, feed_in_ct, kind, minute):
    # The 17:00 peak stays in the hourly average after it expires, while
    # the remaining charge window has its lowest price at 17:30.
    prices = series()
    prices["today"][69] = 5.0  # 17:15
    prices["today"][70] = 3.0  # 17:30
    result = check(now=local(18, 17, minute), price_series=prices,
                   spread_ct=spread_ct, feed_in_ct=feed_in_ct)
    assert result["status"] == result["verdict"] == "uncertain"
    assert (result["possible_refill_kind"], result["possible_refill_at"]) == (
        kind, local(18, 17, 30).isoformat())


@pytest.mark.parametrize(
    ("spread_ct", "feed_in_ct", "kind"),
    [(100, 7, "grid_below_feed_in"), (10, 0, "grid_precharge")],
)
def test_refill_window_ignores_expired_cheaper_slot(spread_ct, feed_in_ct, kind):
    # At 17:15 the 17:00 slot has ended. The remaining 5 ct slots form the
    # entry window before the 17:45 peak despite the earlier 3 ct price.
    prices = series()
    prices["today"][68] = 3.0  # 17:00
    prices["today"][69] = 5.0  # 17:15
    prices["today"][70] = 5.0  # 17:30
    result = check(price_series=prices, spread_ct=spread_ct, feed_in_ct=feed_in_ct)
    assert result["status"] == result["verdict"] == "uncertain"
    assert (result["possible_refill_kind"], result["possible_refill_at"]) == (
        kind, local(18, 17, 15).isoformat())


def test_later_slot_counts_only_up_to_the_horizon():
    # The 18:00 peak lasts one minute before the horizon: 0.0133 kWh, so most
    # of the 0.15 kWh still serves the current slot.
    result = check(soc=6.3, horizon_end=local(18, 18, 1).isoformat(), load_hours={}, surcharge_ct=0)
    assert result["usable_kwh"] == 0.15
    # 17:00 to 17:45 at 44 ct plus one minute of the 44.7 ct slot.
    assert result["peak_slots"] == 5
    assert result["demand_kwh"] == pytest.approx(4 * 0.2 + 0.8 / 60, abs=1e-3)
    assert result["verdict"] == "discharge"


def test_refill_in_the_last_peak_slot_does_not_count():
    today = day_prices(30.0, ((17, 0), (17, 15), 100.0), ((17, 30), (17, 45), 44.0),
                       ((17, 45), (18, 0), 50.0))
    result = check(now=local(18, 17, 30), price_series={"today": today, "tomorrow": []},
                   horizon_end=local(18, 18, 0).isoformat(), load_hours={}, soc=6.3)
    # The 50 ct slot is a peak itself; the template blocks precharging there
    # (aktueller_slot_peak), so it is no possible refill (issue #276).
    assert "possible_refill_kind" not in result
    assert result["verdict"] == "hold"


def test_window_starts_at_the_local_full_hour():
    kolkata = ZoneInfo("Asia/Kolkata")
    now = datetime(2026, 10, 18, 17, 45, tzinfo=kolkata).astimezone(UTC)
    today = day_prices(44.0, ((17, 0), (17, 30), 30.0), ((17, 45), (18, 0), 44.0),
                       ((18, 0), (18, 15), 46.0))
    result = check(now=now, timezone=kolkata, price_series={"today": today, "tomorrow": []},
                   horizon_end=datetime(2026, 10, 18, 19, 0, tzinfo=kolkata).isoformat(),
                   load_hours={}, soc=6.3, grid_charging=False)
    # Window low 30 ct from 17:00 keeps the 46 ct slot a peak, which outranks now.
    assert result["peak_slots"] > 1
    assert result["verdict"] == "hold"


@pytest.mark.parametrize("score", [1, 4, None])
def test_price_below_feed_in_needs_future_soc_and_score(score):
    # Auch ein heutiger Score >= 3 belegt den Score im künftigen Slot nicht.
    result = check(price_series=series(night=5.0), spread_ct=100, score=score)
    assert result["status"] == result["verdict"] == "uncertain"
    assert result["possible_refill_kind"] == "grid_below_feed_in"


def test_small_morning_reserve_does_not_invent_a_refill():
    # 0,2 kWh / 0,9 / 12,8 kWh + MinSOC = 6,7 % Reserve. Die echte
    # Strategie startet erst unter 3,7 %, also nicht bei SoC >= MinSOC.
    prices = {"today": day_prices(30, ((17, 0), (17, 15), 44)),
              "tomorrow": day_prices(30, ((7, 30), (7, 45), 53))}
    args = dict(price_series=prices, soc=6.3, load_hours={})
    assert check(**args, grid_charging=False)["verdict"] == "hold"
    result = check(**args)
    assert result["status"] == result["verdict"] == "uncertain"
    assert result["detail"] == "future_charge_conditions"
    assert "SoC" in result["reason"]
    assert "covers_all" not in result


@pytest.mark.parametrize("tomorrow", [None, [], series()["tomorrow"][:32]])
def test_missing_or_partial_tomorrow_is_incomplete(tomorrow):
    prices = series()
    if tomorrow is None:
        del prices["tomorrow"]
    else:
        prices["tomorrow"] = tomorrow
    result = check(price_series=prices)
    assert result["status"] == "incomplete"
    assert result["verdict"] == "uncertain"
    assert result["detail"] == "price_coverage"
    assert result["price_coverage_end"] == local(19, 0).isoformat()
    assert result["horizon_end"] == local(19, 11, 1).isoformat()
    assert "covers_all" not in result and "rank_discharges" not in result


def test_coverage_exactly_to_boundary_is_sufficient():
    prices = {"today": series()["today"]}
    args = dict(price_series=prices, grid_charging=False)
    complete = check(**args, horizon_end=local(19, 0).isoformat())
    assert complete["status"] == "ready"
    assert complete["refill_at"] == local(19, 0).isoformat()
    incomplete = check(**args, horizon_end=local(19, 0, 1).isoformat())
    assert incomplete["status"] == "incomplete"


def test_early_possible_refill_does_not_hide_missing_horizon_prices():
    # Auch der Peak-Durchschnitt eines frühen Ladefensters braucht den Horizont.
    prices = {"today": series(night=5)["today"]}
    result = check(price_series=prices)
    assert result["status"] == "incomplete"
    assert "refill_at" not in result


@pytest.fixture(scope="module")
def strategy():
    return StrategyEngine()


@pytest.mark.parametrize("kind,overrides,expected", [
    ("grid_precharge", {}, True),
    ("grid_precharge", {"soc": 3.7}, False),
    ("grid_precharge", {"soc": 5}, False),
    ("grid_precharge", {"soc": 5, "charging": True}, True),
    ("grid_precharge", {"soc": 6.7, "charging": True}, False),
    ("grid_precharge", {"average": 39.99}, False),
    ("grid_precharge", {"price": 30.5, "average": 40.5}, True),
    ("grid_precharge", {"price": 30.51, "average": 40.51}, False),
    ("grid_precharge", {"price": 31.5, "average": 41.5, "charging": True}, True),
    ("grid_precharge", {"price": 31.51, "average": 41.51, "charging": True}, False),
    ("grid_below_feed_in", {"soc": 91.9}, True),
    ("grid_below_feed_in", {"soc": 92}, False),
    ("grid_below_feed_in", {"soc": 94.9, "charging": True}, True),
    ("grid_below_feed_in", {"soc": 95, "charging": True}, False),
    ("grid_below_feed_in", {"score": 3}, False),
    ("grid_below_feed_in", {"feed_in": 30}, False),
    ("grid_below_feed_in", {"price": 30.51}, False),
    ("grid_below_feed_in", {"price": 31.5, "charging": True}, True),
    ("grid_below_feed_in", {"price": 31.51, "charging": True}, False),
])
def test_charge_entry_and_hysteresis_match_actual_strategy(strategy, kind, overrides, expected):
    args = dict(price=30, minimum=30, average=40, spread=10, feed_in=7,
                soc=3.6, reserve_soc=6.7, maxsoc=95, score=1, charging=False, model=NEUTRAL)
    if kind == "grid_below_feed_in":
        args.update(feed_in=35, average=30)
    args.update(overrides)
    assert_parity(strategy, kind, args, expected)


def assert_parity(strategy, kind, args, expected):
    model_state, model_attrs = args["model"].engine_state()
    strategy._states = {
        "sensor.opti_battery_model": model_state,
        "input_boolean.opti_prognose_netzladen": "on",
        "binary_sensor.opti_peak_reserve_aktiv": "on",
        "input_select.akkusteuerung_modus": "Akku Netzladen" if args["charging"] else "Akku nur Laden",
        "sensor.opti_price_current_ct_kwh": str(args["price"]),
        "sensor.opti_soc": str(args["soc"]),
        "sensor.opti_peak_reserve_soc": str(args["reserve_soc"]),
        "sensor.opti_forecast_score": str(args["score"]),
        "input_number.maxsoc": str(args["maxsoc"]),
        "input_number.opti_netzlade_spread_ct": str(args["spread"]),
        "input_number.opti_einspeiseverguetung_ct": str(args["feed_in"]),
    }
    # peak_rank mirrors the template with its own unweighted average.
    strategy._attributes = {"sensor.opti_peak_reserve_soc": {
        "min_preis_vor_peak_ct": args["minimum"], "peak_preis_avg_ct": args["average"],
        "peak_preis_kuenftig_ct": args["average"]}, "sensor.opti_battery_model": model_attrs}
    decision = "peak_precharge" if kind == "grid_precharge" else "negative_price"
    branches = strategy.resources["strategy"]["actions"][0]["choose"]
    branch = next(b for b in branches if b["sequence"][0].get("decision_id") == decision)
    assert strategy._all_conditions(branch["conditions"]) is expected
    assert (_grid_charge_possible(**args) == kind) is expected


@pytest.mark.parametrize("overrides,expected", [
    ({"price": 30, "average": 40.38}, True),  # p_min(30) = 40.3704
    ({"price": 30, "average": 40.37}, False),
    ({"price": 30, "average": 39.38, "spread": 9, "charging": True}, True),  # hold band 1 ct
    ({"price": 30, "average": 39.37, "spread": 9, "charging": True}, False),
    ({"price": 30, "average": 39.38, "spread": 9}, False),
    ({"price": 38, "minimum": 38, "average": 49.0}, False),  # pattern W2: p_min(38) = 50.247
    ({"price": 27, "minimum": 27, "average": 37.5}, True),
    ({"price": 27, "minimum": 27, "average": 51.67, "model": BatteryModel.from_options(
        {"enabled": True, "cycles": 0})}, False),  # invalid model blocks
])
def test_economic_precharge_matches_actual_strategy(strategy, overrides, expected):
    args = dict(price=30, minimum=30, average=40.38, spread=10, feed_in=7,
                soc=3.6, reserve_soc=6.7, maxsoc=95, score=1, charging=False, model=DEFAULT)
    args.update(overrides)
    assert_parity(strategy, "grid_precharge", args, expected)


def test_economic_refill_keeps_covered_profiles_and_drops_pattern_w2():
    # Night 30 ct, peak average from 19:00 51.4 ct >= p_min(30) = 40.37: unchanged.
    result = check(price_series=series(night=30.0), battery_model=DEFAULT)
    assert result["possible_refill_kind"] == "grid_precharge"
    # Pattern W2: 38 ct valley before a 49 ct peak, spread 11 ct, p_min(38) = 50.25.
    today = day_prices(38.0, ((17, 0), (20, 0), 49.0))
    tomorrow = day_prices(38.0)
    w2 = dict(now=local(18, 13, 5), price_series={"today": today, "tomorrow": tomorrow},
              horizon_end=local(18, 21, 0).isoformat(), load_hours={}, soc=6.3)
    assert check(**w2, battery_model=NEUTRAL)["possible_refill_kind"] == "grid_precharge"
    result = check(**w2, battery_model=DEFAULT)
    assert "possible_refill_kind" not in result


def test_other_decision_reports_rank_without_peak_verdict():
    result = check(decision_id="reserve_winter")
    assert result["verdict"] == "not_peak"
    assert result["strategy_decision"] is None
    assert result["rank_discharges"] is False


def test_l2_is_judged_like_l1():
    assert check(decision_id="peak_l2")["verdict"] == "hold"


def test_daytime_dynamic_mode_keeps_the_verdict_and_reports_the_mode():
    result = check(strategy_mode="Akku Dynamisch")
    assert (result["verdict"], result["strategy_mode"]) == ("hold", "Akku Dynamisch")
    assert check(decision_id="reserve_winter", strategy_mode="Akku nur Laden")["strategy_mode"] is None


def test_no_usable_energy_holds():
    result = check(soc=5)
    assert result["verdict"] == "hold"
    assert result["threshold_price_ct"] is None


@pytest.mark.parametrize("overrides,status,detail", [
    ({"peak_reserve_active": False}, "not_applicable", "peak_reserve_inactive"),
    ({"price_series": {"today": [], "tomorrow": []}}, "data_missing", "price_series"),
    ({"horizon_end": None}, "data_missing", "horizon"),
    ({"horizon_end": "2026-10-18T17:00:00"}, "data_missing", "horizon"),
    ({"soc": None}, "data_missing", "soc"),
    ({"soc": 101}, "data_missing", "battery"),
    ({"capacity_kwh": 0}, "data_missing", "battery"),
    ({"fallback_load_kw": 0}, "data_missing", "battery"),
    ({"horizon_end": local(18, 16).isoformat()}, "not_applicable", "no_horizon"),
])
def test_unusable_inputs(overrides, status, detail):
    result = check(**overrides)
    assert (result["status"], result["detail"]) == (status, detail)
    assert result["controls_battery"] is False


def test_invalid_profile_values_fall_back_to_fixed_load():
    bad = {key: -5 for key in MORNING_LOAD}
    # 0.8 kW for the morning peak needs only 1.0 kWh, the evening is served.
    result = check(load_hours=bad)
    assert result["verdict"] == "discharge"
    # Same demand as without any profile, not a zero load.
    assert result["demand_kwh"] == check(load_hours={})["demand_kwh"] > check(fallback_load_kw=0.4, load_hours={})["demand_kwh"]


SETTINGS = [5, 10, 5, 7, True, 0.8]
# Default model: discharge and charge efficiency, throughput cost, margin, valid.
MODEL_ASSUMPTIONS = [0.9, 0.9, 1.5, 0.0, True]
ASSUMPTIONS = [*MODEL_ASSUMPTIONS, *SETTINGS]


def test_shadow_counts_hold_time_and_discharged_energy():
    shadow = PeakRankShadow()
    start = local(18, 17, 0)
    hold = check()
    agree = check(soc=60)
    shadow.observe(start, hold, ASSUMPTIONS, -2000)
    shadow.observe(start + timedelta(seconds=60), agree, ASSUMPTIONS, -1000)
    totals = shadow.observe(start + timedelta(seconds=120), {"status": "ready", "verdict": "not_peak"},
                            ASSUMPTIONS, 0)
    assert totals["peak_seconds"] == 120
    assert totals["hold_seconds"] == 60
    assert totals["agree_seconds"] == 60
    assert totals["discharged_while_hold_kwh"] == pytest.approx(2000 * 60 / 3600 / 1000, abs=1e-3)
    assert totals["discharged_while_agree_kwh"] == pytest.approx(1000 * 60 / 3600 / 1000, abs=1e-3)
    assert totals["hold_percent"] == 50
    totals = shadow.observe(start + timedelta(seconds=180), hold, ASSUMPTIONS, 0)
    assert totals["ready_seconds"] == 180 and totals["peak_seconds"] == 120


def test_shadow_skips_gaps_and_restarts_on_new_assumptions():
    shadow = PeakRankShadow()
    start = local(18, 17, 0)
    shadow.observe(start, check(), ASSUMPTIONS, -2000)
    totals = shadow.observe(start + timedelta(seconds=200), check(), ASSUMPTIONS, -2000)
    assert totals["ready_seconds"] == 0
    shadow.observe(start + timedelta(seconds=260), check(), ASSUMPTIONS, -2000)
    assert shadow.data["hold_seconds"] == 60
    totals = shadow.observe(start + timedelta(seconds=320), check(), [5, 12, 5, 7, True, 0.8], -2000)
    assert totals["ready_seconds"] == 0 and totals["started_at"] == (start + timedelta(seconds=320)).isoformat()


def test_shadow_restore_round_trip_and_rejects_inconsistent_data():
    shadow = PeakRankShadow()
    start = local(18, 17, 0)
    shadow.observe(start, check(), ASSUMPTIONS, -2000)
    shadow.observe(start + timedelta(seconds=60), check(), ASSUMPTIONS, -2000)
    saved = shadow.snapshot()
    restored = PeakRankShadow()
    restored.restore(saved)
    assert restored.data == saved
    for broken in ({**saved, "hold_seconds": -1}, {**saved, "peak_seconds": 999},
                   {**saved, "version": 1}, {**saved, "version": 3},
                   {**saved, "assumptions": [1, 2]},
                   {**saved, "started_at": "2026-10-18T17:00:00"}, None):
        restored.restore(broken)
        assert restored.data["ready_seconds"] == 0


@pytest.mark.parametrize("uncertain", [
    check(price_series=series(night=30)),
    check(price_series={"today": series()["today"]}),
])
def test_uncertain_intervals_never_enter_persistent_totals(uncertain):
    shadow = PeakRankShadow()
    start = local(18, 17)
    for seconds in (0, 60, 120):
        shadow.observe(start + timedelta(seconds=seconds), uncertain, ASSUMPTIONS, -2000)
    saved = shadow.snapshot()
    restored = PeakRankShadow()
    restored.restore(saved)
    assert restored.snapshot() == saved
    for key in ("ready_seconds", "peak_seconds", "agree_seconds", "hold_seconds",
                "discharged_while_agree_kwh", "discharged_while_hold_kwh"):
        assert saved[key] == 0
    # Auch beim Wechsel zurück zu einem gültigen Urteil zählt das unsichere Intervall nicht.
    totals = shadow.observe(start + timedelta(seconds=180), check(), ASSUMPTIONS, -2000)
    assert totals["ready_seconds"] == totals["peak_seconds"] == 0
    totals = shadow.observe(start + timedelta(seconds=240), check(), ASSUMPTIONS, -2000)
    assert totals["hold_seconds"] == 60


def test_usable_energy_follows_the_model_discharge_efficiency():
    base = check()
    better = check(discharge_efficiency=0.95)
    # 12.8 kWh * (23 - 5) % = 2.304 kWh stored
    assert base["usable_kwh"] == pytest.approx(round(2.304 * 0.9, 3))
    assert better["usable_kwh"] == pytest.approx(round(2.304 * 0.95, 3))
    assert better["usable_kwh"] / base["usable_kwh"] == pytest.approx(0.95 / 0.9, abs=1e-3)


def test_restore_migrates_snapshots_without_the_model_efficiency():
    """Before the battery model the totals had six assumptions and assumed 0.9."""
    shadow = PeakRankShadow()
    start = local(18, 17, 0)
    shadow.observe(start, check(), ASSUMPTIONS, -2000)
    shadow.observe(start + timedelta(seconds=60), check(), ASSUMPTIONS, -2000)
    saved = shadow.snapshot()
    assert saved["hold_seconds"] == 60
    legacy = {**saved, "assumptions": SETTINGS}
    restored = PeakRankShadow()
    restored.restore(legacy)
    assert restored.data["assumptions"] == ASSUMPTIONS
    assert restored.data["hold_seconds"] == 60
    # Unchanged defaults keep the totals; a real change restarts them.
    totals = restored.observe(start + timedelta(seconds=120), check(), ASSUMPTIONS, -2000)
    assert totals["hold_seconds"] == 60
    totals = restored.observe(start + timedelta(seconds=180), check(), [0.95, *ASSUMPTIONS[1:]], -2000)
    assert totals["hold_seconds"] == 0


def test_restore_migrates_snapshots_with_only_the_discharge_efficiency():
    shadow = PeakRankShadow()
    start = local(18, 17, 0)
    shadow.observe(start, check(), ASSUMPTIONS, -2000)
    shadow.observe(start + timedelta(seconds=60), check(), ASSUMPTIONS, -2000)
    restored = PeakRankShadow()
    restored.restore({**shadow.snapshot(), "assumptions": [0.9, *SETTINGS]})
    assert restored.data["assumptions"] == ASSUMPTIONS
    assert restored.data["hold_seconds"] == 60


def test_restore_counts_missing_blocked_time_as_zero():
    """Snapshots before the optional hold have no blocked_seconds."""
    shadow = PeakRankShadow()
    start = local(18, 17, 0)
    shadow.observe(start, check(), ASSUMPTIONS, -2000)
    shadow.observe(start + timedelta(seconds=60), check(), ASSUMPTIONS, -2000)
    saved = {key: value for key, value in shadow.snapshot().items() if key != "blocked_seconds"}
    restored = PeakRankShadow()
    restored.restore(saved)
    assert restored.data["hold_seconds"] == 60 and restored.data["blocked_seconds"] == 0
    restored.restore({**saved, "blocked_seconds": -1})
    assert restored.data["hold_seconds"] == 0


def test_shadow_counts_blocked_time_separately():
    shadow = PeakRankShadow()
    start = local(18, 17, 0)
    blocked = {**check(), "controls_battery": True}
    shadow.observe(start, blocked, ASSUMPTIONS, 0)
    shadow.observe(start + timedelta(seconds=60), check(), ASSUMPTIONS, 0)
    totals = shadow.observe(start + timedelta(seconds=120), check(), ASSUMPTIONS, 0)
    assert totals["blocked_seconds"] == 60
    assert totals["hold_seconds"] == 120
    saved = shadow.snapshot()
    restored = PeakRankShadow()
    restored.restore(saved)
    assert restored.data["blocked_seconds"] == 60


def evaluation(mode="Akku Dynamisch", decision_id="peak_l1"):
    return Evaluation({"sensor.opti_strategie_vorschau": mode, "sensor.opti_soc": 23},
                      {"sensor.opti_strategie_vorschau": {"grund": "Peak-Leiter"}},
                      mode, "Peak-Leiter", {}, decision_id=decision_id)


@pytest.mark.parametrize("mode,held_mode", [
    ("Akku Dynamisch", "Akku nur Laden"),
    # L1/L2 block charging with "nur Entladen" (charge cap, night): never charge there.
    ("Akku nur Entladen", "Akku Pause"),
])
@pytest.mark.parametrize("decision_id", ["peak_l1", "peak_l2"])
def test_clear_hold_blocks_the_discharge(mode, held_mode, decision_id):
    result = check(decision_id=decision_id)
    assert (result["status"], result["verdict"]) == ("ready", "hold")
    source = evaluation(mode, decision_id)
    held, status, latch = apply_peak_rank_hold(source, result, None, eligible=True)
    assert status == "holding"
    assert held.mode == held_mode
    assert held.decision_id == HOLD_DECISION
    assert held.reason == "Peak-Rangfolge (halten für Slots ab 44.7 ct, jetzt 44.0 ct)"
    assert held.states["sensor.opti_strategie_vorschau"] == held_mode
    assert held.attributes["sensor.opti_strategie_vorschau"]["grund"] == held.reason
    assert latch == ((decision_id, local(18, 17, 0).isoformat()), held.reason)
    # The strategy result itself stays untouched.
    assert (source.mode, source.decision_id) == (mode, decision_id)
    assert source.states["sensor.opti_strategie_vorschau"] == mode


def test_hold_without_usable_energy_names_it():
    result = check(soc=5)
    held, status, _latch = apply_peak_rank_hold(evaluation(), result, None, eligible=True)
    assert status == "holding" and result["threshold_price_ct"] is None
    assert held.reason == "Peak-Rangfolge (halten: kein nutzbarer Inhalt über MinSOC, jetzt 44.0 ct)"


@pytest.mark.parametrize("other", [
    check(soc=60),  # discharge
    check(price_series=series(night=30)),  # uncertain
    check(price_series={"today": series()["today"]}),  # incomplete
    check(soc=None),  # data_missing
    check(peak_reserve_active=False),  # not_applicable
    {"status": "error"},
    {"status": "ready"},
    {"status": "ready", "verdict": "not_peak"},
    None,
    "hold",
])
def test_every_other_result_keeps_the_strategy_decision(other):
    source = evaluation()
    latch = (("peak_l1", local(18, 17, 0).isoformat()), "alt")
    if isinstance(other, dict) and other.get("verdict") == "discharge":
        latch = (("peak_l1", "other slot"), "alt")
    held, status, new_latch = apply_peak_rank_hold(source, other, latch, eligible=True)
    assert held is source
    assert status == "released"
    assert new_latch is None


@pytest.mark.parametrize("eligible,mode,decision_id", [
    (False, "Akku Dynamisch", "peak_l1"),  # manual mode or strategy off
    (True, "Akku nur Laden", "peak_l1"),  # nothing to block
    (True, "Akku Pause", "peak_l2"),
    *((True, "Akku nur Entladen", decision) for decision in (
        "minimum_soc", "balancing_hold", "arbitrage_hold", "ev_preparation", "above_target",
        "default", "peak_precharge", "unknown", HOLD_DECISION)),
])
def test_hold_applies_only_to_l1_l2_discharge(eligible, mode, decision_id):
    source = evaluation(mode, decision_id)
    latch = ((decision_id, local(18, 17, 0).isoformat()), "alt")
    held, status, new_latch = apply_peak_rank_hold(source, check(), latch, eligible=eligible)
    assert held is source
    assert status == "not_applicable"
    assert new_latch is None


def test_set_hold_stays_until_slot_or_decision_changes():
    first = check()
    _held, _status, latch = apply_peak_rank_hold(evaluation(), first, None, eligible=True)
    # PV charging raised the usable energy within the slot: fresh verdict discharge.
    later = check(now=local(18, 17, 10), soc=60)
    assert (later["verdict"], later["current_slot_start"]) == ("discharge", first["current_slot_start"])
    held, status, latch = apply_peak_rank_hold(evaluation(), later, latch, eligible=True)
    assert status == "latched"
    assert held.mode == "Akku nur Laden" and held.decision_id == HOLD_DECISION
    assert held.reason == "Peak-Rangfolge (halten für Slots ab 44.7 ct, jetzt 44.0 ct)"
    # The engine changes from L1 to L2 in the same slot: the fresh check decides.
    held, status, released = apply_peak_rank_hold(evaluation(decision_id="peak_l2"), later, latch,
                                                  eligible=True)
    assert (held.decision_id, status, released) == ("peak_l2", "released", None)
    # Next price slot: the fresh check decides.
    next_slot = check(now=local(18, 17, 15), soc=60)
    assert next_slot["current_slot_start"] != first["current_slot_start"]
    held, status, released = apply_peak_rank_hold(evaluation(), next_slot, latch, eligible=True)
    assert (held.decision_id, status, released) == ("peak_l1", "released", None)
    # Without a remembered state the fresh discharge verdict decides (fail-open).
    held, status, _latch = apply_peak_rank_hold(evaluation(), later, None, eligible=True)
    assert (held.decision_id, status) == ("peak_l1", "released")


def test_uncertain_result_releases_a_set_hold():
    _held, _status, latch = apply_peak_rank_hold(evaluation(), check(), None, eligible=True)
    uncertain = check(now=local(18, 17, 10), price_series=series(night=30))
    held, status, latch = apply_peak_rank_hold(evaluation(), uncertain, latch, eligible=True)
    assert (held.decision_id, status, latch) == ("peak_l1", "released", None)


def _stored_series():
    """Today 20 ct 08-12 h, current 34 ct 18 h, 36 ct 19 h; tomorrow 60 ct from 11 h.

    The 36-ct slot is no percentile peak (tomorrow is pricier) and cannot be
    bought ahead (forward low 34 ct), but beats the 20-ct low before it: a
    stored economic slot (issue #231).
    """
    today = day_prices(30.0, ((0, 0), (8, 0), 40.0), ((8, 0), (12, 0), 20.0),
                       ((18, 0), (19, 0), 34.0), ((19, 0), (20, 0), 36.0))
    tomorrow = day_prices(30.0, ((11, 0), (24, 0), 60.0))
    return {"today": today, "tomorrow": tomorrow}


@pytest.mark.parametrize(("hold_spread", "verdict"), [(3, "discharge"), (1, "hold")])
def test_stored_slots_compete_only_above_the_hold_spread(hold_spread, verdict):
    # Codex re-review: below the hold spread the reserve template does not hold
    # stored energy for the 36-ct slot, so the rank check must not either.
    result = check(now=local(18, 18, 0), price_series=_stored_series(), soc=10,
                   load_hours=None, battery_model=DEFAULT, hold_spread_ct=hold_spread,
                   horizon_end=local(19, 11, 0).isoformat())
    assert result["status"] == "ready"
    assert result["verdict"] == verdict


def test_mini_peak_does_not_end_refill_window_issue_276():
    """Wie das Template: Die knappe 21:00-Spitze (54,6 ct) beendet das
    Ladefenster nicht, und im Peak-Slot selbst wird nicht vorgeladen. Das erste
    mögliche Nachladen liegt im Nachttief statt um 20:45 (52,24 ct)."""
    from tests.test_peak_precharge_mini_peak import _prices

    today, tomorrow = _prices()
    result = check(
        now=datetime(2026, 12, 2, 20, 35, tzinfo=TZ),
        price_series={"today": today, "tomorrow": tomorrow},
        horizon_end=datetime(2026, 12, 3, 23, 0, tzinfo=TZ).isoformat(),
        load_hours={}, surcharge_ct=10, soc=94, maxsoc=100, battery_model=DEFAULT,
    )
    assert (result["possible_refill_kind"], result["possible_refill_at"]) == (
        "grid_precharge", datetime(2026, 12, 2, 23, 45, tzinfo=TZ).astimezone(UTC).isoformat())


def test_peak_slot_never_counts_as_precharge_refill():
    args = dict(price=30, minimum=None, average=60, spread=10, feed_in=7, soc=None,
                reserve_soc=None, maxsoc=95, score=None, model=NEUTRAL)
    assert _grid_charge_possible(**args) == "grid_precharge"
    assert _grid_charge_possible(**args, peak_slot=True) is None
    assert _grid_charge_possible(**{**args, "feed_in": 35}, peak_slot=True) == "grid_below_feed_in"


def _own_slot_prices():
    return day_prices(50.0, ((4, 45), (5, 0), 0.0), ((5, 0), (5, 15), 30.0),
                      ((5, 15), (5, 30), 60.0), ((5, 30), (5, 45), 20.0), ((18, 0), (20, 0), 80.0))


def test_refill_classifies_the_candidate_from_its_own_slot():
    # From 04:46 the 30-ct slot beats the 0-ct slot before it and counts as
    # peak. Evaluated at 05:00 the template no longer sees 0 ct: 30 ct is no
    # peak, the window ends at the 60-ct slot, and it precharges at 05:00
    # (Codex review PR 285, round 2).
    result = check(now=local(18, 4, 46), price_series={"today": _own_slot_prices(), "tomorrow": []},
                   horizon_end=local(18, 21, 0).isoformat(), load_hours={}, surcharge_ct=10,
                   soc=50, battery_model=DEFAULT)
    assert (result["possible_refill_kind"], result["possible_refill_at"]) == (
        "grid_precharge", local(18, 5, 0).isoformat())


def test_template_precharges_in_the_own_slot_case():
    from tests.battery_model_fixture import model_attributes, model_states

    engine = StrategyEngine()
    values = {
        "input_boolean.akku_opti_automatik": "on",
        "input_boolean.opti_prognose_netzladen": "on",
        "sensor.opti_soc": 50,
        "sensor.opti_battery_capacity_kwh": 12.8,
        "sensor.opti_price_current_ct_kwh": 30.0,
        "sensor.opti_forecast_score": 0,
        "sensor.opti_forecast_score_tomorrow": 0,
        "sensor.opti_price_level": "NORMAL",
        "binary_sensor.opti_peak_reserve_aktiv": "on",
        "binary_sensor.opti_peak_horizont_lang": "on",
        "input_number.minsoc": 5,
        "input_number.maxsoc": 95,
        "input_number.opti_peak_verbrauch_kw": 0.8,
        "input_number.opti_peak_min_aufschlag_ct": 10,
        "input_number.opti_netzlade_spread_ct": 10,
        "input_select.akkusteuerung_modus": "Akku Dynamisch",
        "sun.sun": "below_horizon",
        **model_states(),
    }
    result = engine.evaluate(
        values, {"sensor.opti_price_series": {"today": _own_slot_prices()}, **model_attributes()},
        datetime(2026, 10, 18, 5, 5, tzinfo=TZ))
    attrs = result.attributes["sensor.opti_peak_reserve_soc"]
    assert attrs["aktueller_slot_peak"] is False
    assert attrs["min_preis_vor_peak_ct"] == 30.0
    assert result.decision_id == "peak_precharge"


def _replay_r3_prices():
    today = day_prices(35.0, ((4, 45), (5, 0), 0.0), ((5, 0), (5, 15), 30.0),
                       ((5, 15), (5, 30), 55.0), ((5, 30), (5, 45), 20.0))
    return {"today": today, "tomorrow": [35.0] * 96}


def test_refill_rejects_candidate_below_future_peak_economic_floor():
    # Codex review PR 285, round 3: at 05:00 the template stays in peak_l4
    # (future peak price 35.14 < 40.37 ct) and precharges only at 05:30.
    result = check(now=local(18, 4, 46), price_series=_replay_r3_prices(),
                   horizon_end=local(19, 17, 0).isoformat(), load_hours={}, surcharge_ct=10,
                   soc=10, battery_model=DEFAULT)
    assert (result["possible_refill_kind"], result["possible_refill_at"]) == (
        "grid_precharge", local(18, 5, 30).isoformat())


def _two_peak_prices():
    # 32 ct base, peaks at 39 ct (17:45) and 50 ct (18:00), in different hours.
    return {"today": day_prices(32.0, ((17, 45), (18, 0), 39.0), ((18, 0), (18, 15), 50.0)),
            "tomorrow": []}


def test_refill_economics_weight_peaks_with_the_load_profile():
    # Codex review round 4: 6 kW at 39 ct and 0.8 kW at 50 ct give 40.29 ct,
    # below the 40.37-ct floor for 30 ct; duration alone would give 44.5 ct.
    prices = _two_peak_prices()
    prices["today"][64:68] = [30.0] * 4  # 16:00-17:00 window at 30 ct
    load = {str(int(local(18, 17).timestamp())): 6000.0}
    args = dict(now=local(18, 15, 50), price_series=prices, horizon_end=local(18, 18, 15).isoformat(),
                surcharge_ct=5, spread_ct=5, soc=10, battery_model=DEFAULT, feed_in_ct=0)
    unweighted = check(load_hours={}, **args)
    weighted = check(load_hours=load, **args)
    assert unweighted.get("possible_refill_at") == local(18, 16, 0).isoformat()
    assert "possible_refill_kind" not in weighted


def test_refill_economics_stop_at_the_horizon_end():
    # Horizon ends one minute into the 50-ct peak: it counts for one minute,
    # so the mean is 39.69 ct, below the 40.37-ct floor for 30 ct.
    prices = _two_peak_prices()
    prices["today"][64:68] = [30.0] * 4
    result = check(now=local(18, 15, 50), price_series=prices, horizon_end=local(18, 18, 1).isoformat(),
                   load_hours={}, surcharge_ct=5, spread_ct=5, soc=10, battery_model=DEFAULT,
                   feed_in_ct=0)
    assert "possible_refill_kind" not in result


def test_refill_without_future_peak_is_no_precharge():
    from custom_components.opti_akku.peak_rank import _refill

    start = local(18, 17)
    slots = [(start + timedelta(minutes=15 * i), start + timedelta(minutes=15 * (i + 1)), p)
             for i, p in enumerate([80.0, 80.0, 20.0, 20.0])]
    # From 17:30 both 80-ct peaks have ended; the template has no future peak
    # price and does not precharge.
    assert _refill(slots, {0, 1}, 2, local(18, 18, 0), TZ, grid=True, spread=10, feed_in=0,
                   maxsoc=95, surcharge=10, charging=False, model=DEFAULT) is None
