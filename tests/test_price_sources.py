"""Synthetic source-to-engine regressions for dated, continuous price intervals."""
from copy import deepcopy
from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from homeassistant.util import dt as dt_util

from custom_components.opti_akku.sources import build_inputs

BERLIN = ZoneInfo("Europe/Berlin")
PRICE = "sensor.opti_price_series"
OPTIONS = {"sources": {"price_series": "sensor.prices"}}


def dated_prices(day, *, timezone=UTC, minutes=60, price=.3, field="price"):
    start = datetime.combine(day, time(), tzinfo=timezone).astimezone(UTC)
    stop = datetime.combine(day + timedelta(days=1), time(), tzinfo=timezone).astimezone(UTC)
    result = []
    while start < stop:
        end = start + timedelta(minutes=minutes)
        result.append({"start": start.astimezone(timezone).isoformat(),
                       "end": end.astimezone(timezone).isoformat(), field: price})
        start = end
    return result


def normalize(today, now, tomorrow=None, native=None):
    # Reporting is fresh even when the price intervals belong to yesterday.
    source = SimpleNamespace(state="0.3", last_reported=now,
                             attributes={"unit_of_measurement": "EUR/kWh",
                                         "today": today, "tomorrow": tomorrow})
    return build_inputs(native or {}, OPTIONS, {"sensor.prices": source}, now)


@pytest.fixture(autouse=True)
def utc_time(hass):
    dt_util.set_default_time_zone(UTC)
    yield
    dt_util.set_default_time_zone(UTC)


@pytest.fixture
def berlin_time(utc_time):
    dt_util.set_default_time_zone(BERLIN)


@pytest.mark.parametrize("prices", [[.3] * 24, [{"price": .3}] * 24])
def test_fresh_reporting_cannot_date_numeric_or_undated_dictionary_arrays(prices):
    now = datetime(2026, 9, 13, 0, 1, tzinfo=UTC)
    states, attrs, errors = normalize(prices, now)
    assert states[PRICE] == "unavailable"
    assert PRICE not in attrs
    assert errors == {"price_series": "invalid_price_series"}


def test_previous_day_array_is_not_relabelled_after_local_midnight(berlin_time):
    day = date(2026, 9, 12)
    prices = dated_prices(day, timezone=BERLIN)
    before = datetime(2026, 9, 12, 23, 59, tzinfo=BERLIN)
    assert normalize(prices, before.astimezone(UTC))[2] == {}
    after = before + timedelta(minutes=2)
    states, attrs, errors = normalize(prices, after.astimezone(UTC))
    assert states[PRICE] == "unavailable" and PRICE not in attrs
    assert errors == {"price_series": "invalid_price_series"}


def test_previous_tomorrow_is_usable_at_one_am_without_rotated_bucket_names(berlin_time):
    day = date(2026, 9, 12)
    yesterday = dated_prices(day, timezone=BERLIN, price=.1)
    current_day = dated_prices(day + timedelta(days=1), timezone=BERLIN, price=.4)
    now = datetime(2026, 9, 13, 1, tzinfo=BERLIN).astimezone(UTC)
    states, attrs, errors = normalize(yesterday, now, current_day)
    assert not errors and states[PRICE] == 30
    assert attrs[PRICE] == {"today": [40] * 24, "tomorrow": []}


def test_same_dated_day_in_two_buckets_is_not_silently_merged(berlin_time):
    day = date(2026, 9, 13)
    rows = dated_prices(day, timezone=BERLIN)
    states, attrs, errors = normalize(rows, datetime(2026, 9, 13, 1, tzinfo=BERLIN), rows)
    assert states[PRICE] == "unavailable" and PRICE not in attrs
    assert errors == {"price_series": "invalid_price_series"}


@pytest.mark.parametrize("day,hours", [(date(2026, 3, 29), 23),
                                     (date(2026, 9, 12), 24),
                                     (date(2026, 10, 25), 25)])
@pytest.mark.parametrize("minutes", [15, 60])
@pytest.mark.parametrize("field", ["price", "total", "value"])
def test_complete_local_days_preserve_dst_positions_and_price_aliases(
    berlin_time, day, hours, minutes, field
):
    now = datetime.combine(day, time(0, 5), tzinfo=BERLIN).astimezone(UTC)
    prices = dated_prices(day, timezone=BERLIN, minutes=minutes, field=field)
    prices[0][field] = -.1
    original = deepcopy(prices)
    states, attrs, errors = normalize(prices, now)
    assert not errors and states[PRICE] == 30
    assert attrs[PRICE]["today"] == [-10] + [30] * (hours * 60 // minutes - 1)
    assert prices == original


@pytest.mark.parametrize("problem", ["naive", "gap", "overlap", "reversed",
                                    "wrong_order", "missing_end", "missing_slot",
                                    "mixed_resolution", "invalid_price", "malformed", "out_of_range", "overflow"])
def test_invalid_intervals_reject_the_whole_snapshot(problem):
    day = date(2026, 9, 12)
    prices = dated_prices(day)
    if problem == "naive":
        prices[3]["start"] = "2026-09-12T03:00:00"
    elif problem == "gap":
        prices[3]["start"] = prices[4]["start"]
    elif problem == "overlap":
        prices[3]["start"] = prices[2]["start"]
    elif problem == "reversed":
        prices[3]["start"], prices[3]["end"] = prices[3]["end"], prices[3]["start"]
    elif problem == "wrong_order":
        prices[3], prices[4] = prices[4], prices[3]
    elif problem == "missing_end":
        del prices[3]["end"]
    elif problem == "missing_slot":
        prices.pop(3)
    elif problem == "mixed_resolution":
        prices[3]["end"] = "2026-09-12T03:15:00+00:00"
    elif problem == "malformed":
        prices[3]["start"] = "not a timestamp"
    elif problem == "out_of_range":
        prices[3]["start"] = "0001-01-01T00:00:00+01:00"
    elif problem == "overflow":
        prices[3]["price"] = 1e308
    else:
        prices[3]["price"] = "unavailable"
    states, attrs, errors = normalize(prices, datetime(2026, 9, 12, 6, tzinfo=UTC))
    assert states[PRICE] == "unavailable" and PRICE not in attrs
    assert errors == {"price_series": "invalid_price_series"}


def test_tomorrow_must_be_the_next_local_day_including_dst(berlin_time):
    day = date(2026, 3, 28)
    now = datetime(2026, 3, 28, 23, 30, tzinfo=BERLIN).astimezone(UTC)
    today = dated_prices(day, timezone=BERLIN)
    tomorrow = dated_prices(day + timedelta(days=1), timezone=BERLIN)
    assert len(normalize(today, now, tomorrow)[1][PRICE]["tomorrow"]) == 23
    states, attrs, errors = normalize(today, now, today)
    assert states[PRICE] == "unavailable" and PRICE not in attrs
    assert errors == {"price_series": "invalid_price_series"}


@pytest.mark.parametrize("hour,soc,current,expected", [(19, 50, 50, "Akku nur Entladen"),
                                                      (6, 20, 10, "Akku Netzladen")])
def test_missing_plan_clears_previous_price_decision_and_recovers(berlin_time, hour, soc, current, expected):
    from tests.test_engine import StrategyEngine, measurements, solar_attrs

    engine = StrategyEngine()
    now = datetime(2026, 9, 12, hour, tzinfo=BERLIN)
    prices = dated_prices(now.date(), timezone=BERLIN, price=.1)
    for slot in prices[18:22]:
        slot["price"] = .5
    native = measurements(**{
        "sensor.opti_soc": soc,
        "sun.sun": "below_horizon", "sensor.opti_forecast_today_kwh": 0,
        "sensor.opti_forecast_tomorrow_kwh": 0,
        "sensor.opti_forecast_remaining_today_kwh": 0,
        "sensor.opti_price_current_ct_kwh": current,
    })

    def evaluate(series, previous=None):
        states, attrs, errors = normalize(series, now.astimezone(UTC), native=native)
        if previous:
            states["input_select.akkusteuerung_modus"] = previous
        attrs.update(solar_attrs(now))
        return engine.evaluate(states, attrs, now), errors

    valid, errors = evaluate(prices)
    assert not errors
    assert valid.mode == expected
    invalid, errors = evaluate([.1] * 18 + [.5] * 4 + [.1] * 2, valid.mode)
    assert errors == {"price_series": "invalid_price_series"}
    assert invalid.states["sensor.opti_price_level"] == "unavailable"
    assert invalid.states["sensor.opti_peak_reserve_soc"] == "unavailable"
    assert invalid.states["binary_sensor.opti_peak_reserve_aktiv"] == "off"
    assert invalid.mode not in ("Akku nur Entladen", "Akku schnell Entladen", "Akku Netzladen")
    assert invalid.reason != valid.reason
    recovered, errors = evaluate(prices, invalid.mode)
    assert not errors and recovered.mode == valid.mode
    assert recovered.reason == valid.reason


@pytest.mark.parametrize("overrides,mode", [
    ({"input_boolean.akku_opti_automatik": "off"}, "Akku Pause"),
    ({"sensor.opti_soc": "unavailable"}, "Akku Pause"),
    ({"sensor.opti_soc": 5}, "Akku nur Laden"),
    ({"sensor.opti_soc": 96}, "Akku nur Entladen"),
])
def test_invalid_price_plan_preserves_independent_core_and_soc_guards(berlin_time, overrides, mode):
    from tests.test_engine import StrategyEngine, measurements, solar_attrs

    now = datetime(2026, 9, 12, 19, tzinfo=BERLIN)
    native = measurements(**{"input_select.akkusteuerung_modus": "Akku nur Entladen", **overrides})
    states, attrs, errors = normalize([.3] * 24, now.astimezone(UTC), native=native)
    attrs.update(solar_attrs(now))
    result = StrategyEngine().evaluate(states, attrs, now)
    assert errors == {"price_series": "invalid_price_series"}
    assert result.mode == mode


def epex_data(*days, timezone=BERLIN, minutes=60, price=.3):
    """Flat ``data`` list as published by the EPEX Spot integration (HACS)."""
    return [{"start_time": item["start"], "end_time": item["end"], "price_per_kwh": item["price"]}
            for day in days for item in dated_prices(day, timezone=timezone, minutes=minutes, price=price)]


def normalize_epex(data, now):
    source = SimpleNamespace(state="0.3", last_reported=now,
                             attributes={"unit_of_measurement": "€/kWh", "data": data})
    return build_inputs({}, OPTIONS, {"sensor.prices": source}, now)


@pytest.mark.parametrize("minutes", [60, 15])
def test_epex_spot_data_list_maps_to_today_and_tomorrow(berlin_time, minutes):
    day = date(2026, 12, 5)
    data = (epex_data(day - timedelta(days=1), minutes=minutes, price=.1)
            + epex_data(day, minutes=minutes, price=.2)
            + epex_data(day + timedelta(days=1), minutes=minutes, price=.4))
    now = datetime(2026, 12, 5, 14, tzinfo=BERLIN).astimezone(UTC)
    states, attrs, errors = normalize_epex(data, now)
    slots = 24 * 60 // minutes
    assert not errors and states[PRICE] == 30
    assert attrs[PRICE] == {"today": [20] * slots, "tomorrow": [40] * slots}


def test_epex_spot_data_without_tomorrow_and_partial_later_day(berlin_time):
    day = date(2026, 12, 5)
    later = epex_data(day + timedelta(days=2))[:6]
    now = datetime(2026, 12, 5, 9, tzinfo=BERLIN).astimezone(UTC)
    states, attrs, errors = normalize_epex(epex_data(day) + later, now)
    assert not errors
    assert attrs[PRICE] == {"today": [30] * 24, "tomorrow": []}


def test_epex_spot_dst_day_keeps_23_hours(berlin_time):
    day = date(2027, 3, 28)
    now = datetime(2027, 3, 28, 12, tzinfo=BERLIN).astimezone(UTC)
    states, attrs, errors = normalize_epex(epex_data(day), now)
    assert not errors and len(attrs[PRICE]["today"]) == 23


@pytest.mark.parametrize("problem", ["gap", "partial_tomorrow", "missing_today", "no_end", "bad_price", "not_list"])
def test_epex_spot_invalid_data_rejects_the_plan(berlin_time, problem):
    day = date(2026, 12, 5)
    now = datetime(2026, 12, 5, 14, tzinfo=BERLIN).astimezone(UTC)
    data = epex_data(day, day + timedelta(days=1))
    if problem == "gap":
        del data[5]
    elif problem == "partial_tomorrow":
        data = data[:-3]
    elif problem == "missing_today":
        data = data[24:]
    elif problem == "no_end":
        del data[3]["end_time"]
    elif problem == "bad_price":
        data[7]["price_per_kwh"] = "unknown"
    else:
        data = "nope"
    states, attrs, errors = normalize_epex(data, now)
    assert states[PRICE] == "unavailable" and PRICE not in attrs
    assert errors == {"price_series": "invalid_price_series"}


def test_today_bucket_wins_over_data_attribute(berlin_time):
    day = date(2026, 12, 5)
    now = datetime(2026, 12, 5, 14, tzinfo=BERLIN).astimezone(UTC)
    source = SimpleNamespace(state="0.3", last_reported=now, attributes={
        "unit_of_measurement": "EUR/kWh", "today": dated_prices(day, timezone=BERLIN, price=.5),
        "data": epex_data(day, price=.1)})
    _, attrs, errors = build_inputs({}, OPTIONS, {"sensor.prices": source}, now)
    assert not errors and attrs[PRICE]["today"] == [50] * 24


def test_epex_spot_autumn_dst_keeps_both_repeated_hours(berlin_time):
    day = date(2026, 10, 25)
    data = epex_data(day)
    data[2]["price_per_kwh"], data[3]["price_per_kwh"] = 0.1, 0.5
    now = datetime(2026, 10, 25, 12, tzinfo=BERLIN).astimezone(UTC)
    _, attrs, errors = normalize_epex(data, now)
    assert not errors and len(attrs[PRICE]["today"]) == 25
    assert attrs[PRICE]["today"][2:4] == [10, 50]


def test_epex_spot_dst_day_as_tomorrow(berlin_time):
    day = date(2027, 3, 27)
    now = datetime(2027, 3, 27, 15, tzinfo=BERLIN).astimezone(UTC)
    _, attrs, errors = normalize_epex(epex_data(day, day + timedelta(days=1), minutes=15), now)
    assert not errors and len(attrs[PRICE]["tomorrow"]) == 92


def test_epex_spot_previous_list_after_midnight_without_new_day(berlin_time):
    day = date(2026, 12, 5)
    now = datetime(2026, 12, 6, 0, 5, tzinfo=BERLIN).astimezone(UTC)
    states, attrs, errors = normalize_epex(epex_data(day), now)
    assert states[PRICE] == "unavailable" and PRICE not in attrs
    assert errors == {"price_series": "invalid_price_series"}


@pytest.mark.parametrize("problem", ["empty", "swapped", "mixed_resolution", "naive", "unreadable", "overflow"])
def test_epex_spot_more_invalid_data_rejects_the_plan(berlin_time, problem):
    day = date(2026, 12, 5)
    now = datetime(2026, 12, 5, 14, tzinfo=BERLIN).astimezone(UTC)
    data = epex_data(day)
    if problem == "empty":
        data = []
    elif problem == "swapped":
        data[4], data[5] = data[5], data[4]
    elif problem == "mixed_resolution":
        data = data[:12] + epex_data(day, minutes=15)[48:]
    elif problem == "naive":
        data[0]["start_time"] = "2026-12-05T00:00:00"
    elif problem == "unreadable":
        data[0]["start_time"] = "gestern"
    else:
        data.append({"start_time": "9999-12-31T23:59:59+00:00", "end_time": "9999-12-31T23:59:59+00:00",
                     "price_per_kwh": 0.3})
    states, attrs, errors = normalize_epex(data, now)
    assert states[PRICE] == "unavailable" and PRICE not in attrs
    assert errors == {"price_series": "invalid_price_series"}


def test_explicit_none_buckets_use_complete_tomorrow_from_data(berlin_time):
    day = date(2026, 12, 5)
    now = datetime(2026, 12, 5, 14, tzinfo=BERLIN).astimezone(UTC)
    source = SimpleNamespace(state="0.3", last_reported=now, attributes={
        "unit_of_measurement": "€/kWh", "today": None, "tomorrow": None,
        "data": epex_data(day, price=.2) + epex_data(day + timedelta(days=1), price=.4)})
    _, attrs, errors = build_inputs({}, OPTIONS, {"sensor.prices": source}, now)
    assert not errors and attrs[PRICE] == {"today": [20] * 24, "tomorrow": [40] * 24}
