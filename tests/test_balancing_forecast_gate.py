"""Forecast-Gate des Balancing-Watchdogs: PV-Vollladung nur bei erreichbarem Vollstand."""
from __future__ import annotations

import datetime as dt

import pytest

from tests.test_engine import (
    DAYS, DONE_AT, DONE_VALID, NOW, POWER, SOC, StrategyEngine, evaluate, measurements,
    solar_attrs,
)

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


CONFIGURED = "input_boolean.opti_forecast_konfiguriert"


@pytest.mark.parametrize("bad", ["unavailable", "unknown"])
def test_failed_configured_forecast_keeps_the_gate_closed(bad):
    """A configured forecast that fails must not bring back the all-day hold."""
    result = evaluate(states=due(**{CONFIGURED: "on", REMAINING: bad}))

    assert result.states[WATCHDOG] == "aus"
    assert result.attributes[WATCHDOG]["pv_gate"] == "Prognose ausgefallen, zu"
    assert result.decision_id != "balancing_pv"
    assert result.states["sensor.opti_strategie_vorschau"] == result.mode


def test_missing_sunset_keeps_a_configured_gate_closed():
    attrs = solar_attrs()
    attrs["sun.sun"] = {k: v for k, v in attrs["sun.sun"].items() if k != "next_setting"}
    # 6 kWh would open the gate with a known sunset (see the 80 % test).
    result = evaluate(states=due(**{CONFIGURED: "on", REMAINING: 20}), attributes=attrs)

    assert result.states[WATCHDOG] == "aus"
    assert result.decision_id != "balancing_pv"


def test_failed_forecast_bridges_a_gate_opened_today():
    engine = StrategyEngine()
    opened = evaluate(engine, due(**{CONFIGURED: "on", REMAINING: 20}))
    assert opened.states[WATCHDOG] == "pv"

    later = evaluate(engine, due(**{CONFIGURED: "on", REMAINING: "unavailable"}),
                     now=NOW + dt.timedelta(minutes=1))
    assert later.states[WATCHDOG] == "pv"
    assert later.attributes[WATCHDOG]["pv_gate"] == "Prognose ausgefallen, offen"
    assert later.attributes[WATCHDOG]["grund"].endswith("Prognose ausgefallen)")
    assert later.decision_id == "balancing_pv"

    # The bridge ends with the day: next morning the failed forecast keeps the gate closed.
    next_day = NOW + dt.timedelta(days=1)
    tomorrow = evaluate(engine, due(**{CONFIGURED: "on", REMAINING: "unavailable"}),
                        attributes=solar_attrs(next_day), now=next_day)
    assert tomorrow.states[WATCHDOG] == "aus"
    assert tomorrow.decision_id != "balancing_pv"


def test_configured_forecast_with_valid_data_still_opens():
    result = evaluate(states=due(**{CONFIGURED: "on", REMAINING: 20}))

    assert (result.decision_id, result.mode) == ("balancing_pv", "Akku nur Laden")


@pytest.mark.parametrize(("days", "overdue"), [(9, False), (10, True), (30, True)])
def test_overdue_cycle_holds_without_a_sunny_day(days, overdue):
    """After interval + grace (7 + 3 days) the dark-day gate no longer postpones balancing."""
    for configured in ("on", "off"):
        result = evaluate(states=due(**{DAYS: days, REMAINING: 2, CONFIGURED: configured}))
        assert result.states[WATCHDOG] == ("pv" if overdue else "aus")
        assert result.attributes[WATCHDOG]["pv_gate"] == ("ueberfaellig" if overdue else "zu")
        assert (result.decision_id == "balancing_pv") is overdue
        assert result.states["sensor.opti_strategie_vorschau"] == result.mode


def test_full_battery_needs_no_surplus():
    result = evaluate(states=due(**{SOC: 100, REMAINING: 0}))

    assert result.states[WATCHDOG] == "pv"


# 6,4 kWh Rest - 2,4 kWh Last = 4,0 kWh, exakt 80 % von 5 kWh.
@pytest.mark.parametrize(("remaining", "held"), [(6.9, True), (6.4, True), (5.9, False)])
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
        # Allgemeines Negativpreis-Laden aus, damit der Balancing-Zweig entscheidet.
        "input_boolean.opti_prognose_netzladen": "off",
        "input_boolean.opti_balancing_netzladen": "on",
        "input_number.opti_einspeiseverguetung_ct": 8,
        "sensor.opti_price_current_ct_kwh": -1,
    })
    result = evaluate(states=states)

    assert result.states[WATCHDOG] == "netz"
    assert result.attributes[WATCHDOG]["grund"].startswith("Gratis-Netz")
    assert result.decision_id == "balancing_grid"
    assert result.mode == "Akku Netzladen"


def test_closed_gate_never_charges_from_grid_without_balancing_grid_switch():
    states = due(**{
        REMAINING: 2,
        "input_boolean.opti_prognose_netzladen": "off",
        "input_boolean.opti_balancing_netzladen": "off",
        "input_number.opti_einspeiseverguetung_ct": 8,
        "sensor.opti_price_current_ct_kwh": -1,
    })
    result = evaluate(states=states)

    assert result.states[WATCHDOG] == "aus"
    assert result.attributes[WATCHDOG]["grund"].startswith("Netz-Balancing gesperrt")
    assert result.decision_id != "balancing_grid"
    assert result.mode != "Akku Netzladen"


def test_running_done_confirmation_is_not_aborted_by_closing_forecast():
    # SoC 99 % liegt ueber dem Done-SoC 98,5 %: die 30-Minuten-Bestaetigung laeuft.
    engine = StrategyEngine()
    states = due(**{SOC: 99, "input_number.opti_balancing_done_soc": 98.5, REMAINING: 20})
    assert evaluate(engine, states).states[WATCHDOG] == "pv"

    later = evaluate(engine, {**states, REMAINING: 0}, now=NOW + dt.timedelta(minutes=1))
    assert later.states[WATCHDOG] == "pv"
    assert later.attributes[WATCHDOG]["pv_gate"] == "halten (Abschluss laeuft)"
    assert later.decision_id == "balancing_pv"


def test_fallback_pv_without_forecast_does_not_unlock_hysteresis():
    engine = StrategyEngine()
    assert evaluate(engine, due(**{REMAINING: "unavailable"})).states[WATCHDOG] == "pv"

    later = evaluate(engine, due(**{REMAINING: 6.9}), now=NOW + dt.timedelta(minutes=1))
    assert later.states[WATCHDOG] == "aus"
    assert later.attributes[WATCHDOG]["pv_gate"] == "zu"


def test_gate_opened_yesterday_does_not_unlock_hysteresis_today():
    engine = StrategyEngine()
    first = evaluate(engine, due(**{REMAINING: 20}))
    assert first.states[WATCHDOG] == "pv"
    assert first.attributes[WATCHDOG]["pv_gate_tag"] == NOW.date().isoformat()

    tomorrow = NOW + dt.timedelta(days=1)
    result = evaluate(engine, due(**{REMAINING: 6.9}), now=tomorrow)
    assert result.states[WATCHDOG] == "aus"


def test_gate_attribute_reports_night():
    result = evaluate(states=due(**{"sun.sun": "below_horizon"}))

    assert result.attributes[WATCHDOG]["pv_gate"] == "nacht"
    assert result.attributes[WATCHDOG]["pv_gate_tag"] is None


def test_hysteresis_boundary_needs_float_tolerance():
    # 1,75 kWh bis voll (SoC 82,5 %), Ueberschuss 3,8 - 2,4 = 1,4 kWh = 80 %;
    # 1.75 * 0.8 ergibt in Gleitkomma 1.4000000000000001.
    engine = StrategyEngine()
    assert evaluate(engine, due(**{SOC: 82.5, REMAINING: 20})).states[WATCHDOG] == "pv"

    later = evaluate(engine, due(**{SOC: 82.5, REMAINING: 3.8}), now=NOW + dt.timedelta(minutes=1))
    assert later.attributes[WATCHDOG]["bedarf_bis_voll_kwh"] == 1.75
    assert later.states[WATCHDOG] == "pv"


def test_completed_balancing_does_not_keep_holding_on_dark_day():
    # Abschluss heute bestaetigt, Zellspreizung haelt faellig (Cooldown 0).
    states = due(**{
        SOC: 98, DAYS: 0, REMAINING: 0,
        "input_number.opti_balancing_done_soc": 97,
        "sensor.byd_zellspreizung_ruhe": 20,
        "input_number.opti_balancing_spreizungs_schwelle": 10,
        "input_number.opti_balancing_bedarf_cooldown_tage": 0,
        DONE_VALID: "on",
        DONE_AT: (NOW - dt.timedelta(minutes=30)).isoformat(),
    })
    result = evaluate(states=states)

    assert result.attributes[WATCHDOG]["faellig_grund"] == "spreizung"
    assert result.states[WATCHDOG] == "aus"
    assert result.attributes[WATCHDOG]["pv_gate"] == "abgeschlossen"
    assert result.decision_id != "balancing_pv"


def test_short_forecast_outage_keeps_todays_hysteresis():
    engine = StrategyEngine()
    assert evaluate(engine, due(**{REMAINING: 20})).states[WATCHDOG] == "pv"

    outage = evaluate(engine, due(**{REMAINING: "unknown"}), now=NOW + dt.timedelta(minutes=1))
    assert outage.states[WATCHDOG] == "pv"
    assert outage.attributes[WATCHDOG]["pv_gate_tag"] == NOW.date().isoformat()

    back = evaluate(engine, due(**{REMAINING: 6.9}), now=NOW + dt.timedelta(minutes=2))
    assert back.states[WATCHDOG] == "pv"


def test_gate_day_is_only_recorded_for_due_balancing():
    result = evaluate(states=due(**{DAYS: 0, REMAINING: 20}))

    assert result.states[WATCHDOG] == "aus"
    assert result.attributes[WATCHDOG]["pv_gate"] == "nicht faellig"
    assert result.attributes[WATCHDOG]["pv_gate_tag"] is None


SPREAD_DUE = {
    "sensor.byd_zellspreizung_ruhe": 20,
    "input_number.opti_balancing_spreizungs_schwelle": 10,
    "input_number.opti_balancing_bedarf_cooldown_tage": 0,
}


def test_overnight_completion_blocks_pv_hold_through_end_of_hold_day():
    # Abschluss 23:50 Uhr am Vortag, 6 h Haltezeit: Sperre bis Ende des Folgetags.
    done_at = (NOW - dt.timedelta(days=1)).replace(hour=23, minute=50)
    states = due(**{
        SOC: 99, DAYS: 0, REMAINING: 0, **SPREAD_DUE,
        "input_number.opti_balancing_done_soc": 98.5,
        "input_number.opti_balancing_haltezeit_h": 6,
        DONE_VALID: "on", DONE_AT: done_at.isoformat(),
    })
    result = evaluate(states=states)

    assert result.states[WATCHDOG] == "aus"
    assert result.attributes[WATCHDOG]["pv_gate"] == "abgeschlossen"
    assert result.decision_id != "balancing_pv"


def test_completion_at_full_soc_does_not_reopen_gate_with_zero_need():
    states = due(**{
        SOC: 100, DAYS: 0, REMAINING: 0, **SPREAD_DUE,
        "input_number.opti_balancing_done_soc": 100,
        DONE_VALID: "on", DONE_AT: (NOW - dt.timedelta(minutes=5)).isoformat(),
    })
    result = evaluate(states=states)

    assert result.attributes[WATCHDOG]["bedarf_bis_voll_kwh"] == 0
    assert result.states[WATCHDOG] == "aus"
    assert result.decision_id != "balancing_pv"


def test_completion_on_an_earlier_day_does_not_block_new_cycle():
    states = due(**{
        REMAINING: 20,
        DONE_VALID: "on", DONE_AT: (NOW - dt.timedelta(days=8)).isoformat(),
    })
    result = evaluate(states=states)

    assert result.states[WATCHDOG] == "pv"
    assert result.attributes[WATCHDOG]["pv_gate"] == "offen"


def test_completion_lockout_does_not_fall_through_to_grid_charging():
    states = due(**{
        SOC: 98, DAYS: 0, REMAINING: 20, **SPREAD_DUE,
        "input_number.opti_balancing_done_soc": 97,
        "input_number.opti_balancing_haltezeit_h": 4,
        "input_boolean.opti_prognose_netzladen": "off",
        "input_boolean.opti_balancing_netzladen": "on",
        "input_number.opti_einspeiseverguetung_ct": 8,
        "sensor.opti_price_current_ct_kwh": 5,
        DONE_VALID: "on", DONE_AT: (NOW - dt.timedelta(minutes=30)).isoformat(),
    })
    # Gueltige flache Preisreihe: Preisniveau NORMAL, damit das Haltefenster greift.
    attributes = solar_attrs()
    attributes["sensor.opti_price_series"] = {"today": [5] * 24, "tomorrow": [5] * 24}
    result = evaluate(states=states, attributes=attributes)

    assert result.states[WATCHDOG] == "aus"
    assert result.attributes[WATCHDOG]["grund"].startswith("Abschluss bestaetigt")
    assert result.decision_id == "balancing_hold"
    assert result.mode == "Akku nur Laden"
    assert float(result.states[POWER]) == 200


def test_completion_lockout_reason_wins_over_blocked_grid_hint():
    states = due(**{
        SOC: 98, DAYS: 0, REMAINING: 0, **SPREAD_DUE,
        "input_number.opti_balancing_done_soc": 97,
        "input_boolean.opti_balancing_netzladen": "off",
        "input_number.opti_einspeiseverguetung_ct": 8,
        "sensor.opti_price_current_ct_kwh": 5,
        DONE_VALID: "on", DONE_AT: (NOW - dt.timedelta(minutes=30)).isoformat(),
    })
    result = evaluate(states=states)

    assert result.attributes[WATCHDOG]["grund"].startswith("Abschluss bestaetigt")
    assert result.attributes[WATCHDOG]["pv_gate"] == "abgeschlossen"


def test_future_completion_timestamp_does_not_lock_out():
    states = due(**{
        REMAINING: 20,
        "input_number.opti_balancing_haltezeit_h": 4,
        DONE_VALID: "on", DONE_AT: (NOW + dt.timedelta(days=7)).isoformat(),
    })
    result = evaluate(states=states)

    assert result.states[WATCHDOG] == "pv"
    assert result.attributes[WATCHDOG]["pv_gate"] == "offen"
