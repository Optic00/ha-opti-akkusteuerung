"""Forecast-Gate des Balancing-Watchdogs: PV-Vollladung nur bei erreichbarem Vollstand."""
from __future__ import annotations

import datetime as dt

import pytest

from tests.test_engine import DAYS, NOW, SOC, StrategyEngine, evaluate, measurements

WATCHDOG = "sensor.opti_balancing_watchdog"
REMAINING = "sensor.opti_forecast_remaining_today_kwh"


def due(**overrides):
    # Kapazitaet 10 kWh, SoC 50 %: 5 kWh bis voll. Hauslast 400 W bis
    # Sonnenuntergang 18 Uhr (6 h ab NOW) = 2,4 kWh.
    return measurements(**{
        DAYS: 7,
        "input_number.opti_balancing_intervall_tage": 7,
        "input_number.opti_balancing_karenz_tage": 3,
        **overrides,
    })


def test_dark_day_does_not_hold_battery_for_unreachable_full_charge():
    result = evaluate(states=due(**{REMAINING: 2}))
    attrs = result.attributes[WATCHDOG]

    assert result.states[WATCHDOG] == "aus"
    assert attrs["pv_gate"] == "zu"
    assert attrs["grund"].startswith("warte auf PV-Tag")
    assert result.decision_id != "balancing_pv"
    assert not result.reason.startswith("Balancing-Watchdog")


def test_sunny_day_keeps_pv_full_charge():
    result = evaluate(states=due(**{REMAINING: 20}))

    assert result.states[WATCHDOG] == "pv"
    assert result.attributes[WATCHDOG]["pv_gate"] == "offen"
    assert result.decision_id == "balancing_pv"
    assert result.mode == "Akku nur Laden"
    assert result.reason.startswith("Balancing-Watchdog (PV-Vollladung)")


@pytest.mark.parametrize("bad", ["unavailable", "unknown"])
def test_missing_forecast_keeps_previous_ungated_behaviour(bad):
    result = evaluate(states=due(**{REMAINING: bad}))

    assert result.states[WATCHDOG] == "pv"
    assert result.attributes[WATCHDOG]["pv_gate"] == "keine Prognose"
    assert result.decision_id == "balancing_pv"


def test_full_battery_needs_no_surplus():
    result = evaluate(states=due(**{SOC: 100, REMAINING: 0}))

    assert result.states[WATCHDOG] == "pv"


@pytest.mark.parametrize(("remaining", "held"), [(6.9, True), (5.9, False)])
def test_open_gate_holds_down_to_eighty_percent_of_need(remaining, held):
    engine = StrategyEngine()
    assert evaluate(engine, due(**{REMAINING: 20})).states[WATCHDOG] == "pv"

    later = evaluate(engine, due(**{REMAINING: remaining}), now=NOW + dt.timedelta(minutes=1))
    attrs = later.attributes[WATCHDOG]
    assert attrs["pv_ueberschuss_kwh"] < attrs["bedarf_bis_voll_kwh"]
    assert later.states[WATCHDOG] == ("pv" if held else "aus")

    fresh = evaluate(states=due(**{REMAINING: remaining}), now=NOW + dt.timedelta(minutes=1))
    assert fresh.states[WATCHDOG] == "aus"


def test_closed_gate_uses_free_grid_window_during_the_day_when_allowed():
    states = due(**{
        REMAINING: 2,
        "input_boolean.opti_balancing_netzladen": "on",
        "input_number.opti_einspeiseverguetung_ct": 8,
        "sensor.opti_price_current_ct_kwh": -1,
    })
    result = evaluate(states=states)

    assert result.states[WATCHDOG] == "netz"
    assert result.attributes[WATCHDOG]["grund"].startswith("Gratis-Netz")


def test_closed_gate_never_charges_from_grid_without_balancing_grid_switch():
    states = due(**{
        REMAINING: 2,
        "input_boolean.opti_balancing_netzladen": "off",
        "input_number.opti_einspeiseverguetung_ct": 8,
        "sensor.opti_price_current_ct_kwh": -1,
    })
    result = evaluate(states=states)

    assert result.states[WATCHDOG] == "aus"
    assert result.attributes[WATCHDOG]["grund"].startswith("Netz-Balancing gesperrt")
