"""Fälliges PV-Balancing in der Preisspitze (#277).

Die Peak-Leiter gibt bei Watchdog 'pv' PV-Laden über maxsoc frei, sonst deckelt
sie den Akku unter dem Abschluss-SoC. Der Watchdog selbst hält in teuren Slots
nicht gegen Netzbezug, außer die Done-SoC-Bestätigung läuft, eine EV-Sperre
oder die Extrempreis-Reserve greift. Vorschau und Strategie bleiben parallel.
"""
from __future__ import annotations

import pytest

from tests.test_engine_parity import BASE, NOW, StrategyEngine, load_resources

WATCHDOG = "sensor.opti_balancing_watchdog"


@pytest.fixture
def decision_engine():
    """Nur die Vorschau ableiten, der echte Strategiebaum läuft vollständig."""
    resource = load_resources()
    preview = next(
        definition for block in resource["template_blocks"]
        for definition in block.get("sensor", [])
        if definition["unique_id"] == "opti_strategie_vorschau"
    )
    resource["template_blocks"] = [{"sensor": [preview]}]
    resource["statistics"] = []
    resource["balancing_automations"] = []
    return StrategyEngine(resource)


def day_states(**overrides):
    return {**BASE, "input_boolean.akku_opti_automatik": "on",
            "input_boolean.opti_prognose_netzladen": "off",
            "sun.sun": "above_horizon", "input_number.opti_balancing_done_soc": "100",
            **overrides}


def peak_attrs():
    return {"sensor.opti_peak_reserve_soc": {"reserve_ve_soc": 30, "reserve_schutz_soc": 30}}


def check(result, decision, mode):
    assert result.decision_id == decision
    assert result.mode == mode
    assert result.states["sensor.opti_strategie_vorschau"] == mode
    assert result.states["sensor.opti_engine_diagnostics"] == "ok"


@pytest.mark.parametrize("level,decision", [("VERY_EXPENSIVE", "peak_l1"), ("EXPENSIVE", "peak_l2")])
@pytest.mark.parametrize("soc", ["94", "95", "97", "99"])
def test_peak_ladder_charges_pv_beyond_maxsoc_while_balancing_is_due(
        decision_engine, level, decision, soc):
    states = day_states(**{WATCHDOG: "pv", "sensor.opti_soc": soc,
                           "sensor.opti_price_level": level,
                           "binary_sensor.opti_peak_reserve_aktiv": "on",
                           "sensor.opti_peak_reserve_soc": "30"})
    result = decision_engine.evaluate(states, peak_attrs(), NOW)
    check(result, decision, "Akku Dynamisch")
    assert "PV-Laden frei" in result.reason


@pytest.mark.parametrize("level,decision", [("VERY_EXPENSIVE", "peak_l1"), ("EXPENSIVE", "peak_l2")])
def test_peak_ladder_keeps_maxsoc_cap_without_due_balancing(decision_engine, level, decision):
    states = day_states(**{"sensor.opti_soc": "95", "sensor.opti_price_level": level,
                           "binary_sensor.opti_peak_reserve_aktiv": "on",
                           "sensor.opti_peak_reserve_soc": "30"})
    result = decision_engine.evaluate(states, peak_attrs(), NOW)
    check(result, decision, "Akku nur Entladen")
    assert "PV-Laden frei" not in result.reason


@pytest.mark.parametrize("level", ["EXPENSIVE", "VERY_EXPENSIVE"])
@pytest.mark.parametrize("soc", ["0", "60", "95", "99"])
def test_due_watchdog_does_not_hold_against_expensive_grid(decision_engine, level, soc):
    states = day_states(**{WATCHDOG: "pv", "sensor.opti_soc": soc,
                           "sensor.opti_price_level": level})
    result = decision_engine.evaluate(states, {}, NOW)
    expected = "Akku nur Laden" if soc == "0" else "Akku Dynamisch"
    # SoC 0 liegt unter MinSOC: der Schutzzweig gewinnt vor dem Watchdog.
    if soc == "0":
        assert result.decision_id == "minimum_soc"
        return
    check(result, "balancing_pv", expected)
    assert result.reason == "Balancing-Watchdog (PV-Vollladung, Entladen frei im teuren Slot)"


@pytest.mark.parametrize("level", ["VERY_CHEAP", "CHEAP", "NORMAL", "unknown", "unavailable"])
def test_due_watchdog_still_holds_outside_expensive_slots(decision_engine, level):
    states = day_states(**{WATCHDOG: "pv", "sensor.opti_soc": "80",
                           "sensor.opti_price_level": level})
    result = decision_engine.evaluate(states, {}, NOW)
    check(result, "balancing_pv", "Akku nur Laden")
    assert result.reason == "Balancing-Watchdog (PV-Vollladung)"


@pytest.mark.parametrize("done,soc", [("100", "100"), ("98", "99"), ("98", "100")])
def test_done_soc_confirmation_keeps_holding_in_expensive_slot(decision_engine, done, soc):
    states = day_states(**{WATCHDOG: "pv", "sensor.opti_soc": soc,
                           "input_number.opti_balancing_done_soc": done,
                           "sensor.opti_price_level": "VERY_EXPENSIVE"})
    result = decision_engine.evaluate(states, {}, NOW)
    check(result, "balancing_pv", "Akku nur Laden")


def test_done_soc_reached_exactly_below_100_still_releases(decision_engine):
    # Ziel ist SoC > done (unter 100 %); genau am Wert läuft die Bestätigung noch nicht.
    states = day_states(**{WATCHDOG: "pv", "sensor.opti_soc": "98",
                           "input_number.opti_balancing_done_soc": "98",
                           "sensor.opti_price_level": "EXPENSIVE"})
    result = decision_engine.evaluate(states, {}, NOW)
    check(result, "balancing_pv", "Akku Dynamisch")


@pytest.mark.parametrize("changes", [
    {"input_boolean.opti_ev_akku_pause": "on", "binary_sensor.opti_ev_schnellladung": "on"},
    {"binary_sensor.opti_extreme_price_hold": "on"},
])
def test_ev_lock_and_extreme_reserve_keep_watchdog_hold(decision_engine, changes):
    states = day_states(**{WATCHDOG: "pv", "sensor.opti_soc": "80",
                           "sensor.opti_price_level": "VERY_EXPENSIVE", **changes})
    result = decision_engine.evaluate(states, {}, NOW)
    check(result, "balancing_pv", "Akku nur Laden")


@pytest.mark.parametrize("level", ["VERY_EXPENSIVE", "EXPENSIVE"])
@pytest.mark.parametrize("done,soc", [("100", "100"), ("98", "99")])
def test_peak_ladder_leaves_done_soc_confirmation_to_watchdog(decision_engine, level, done, soc):
    # Codex-Review PR 278: L1/L2 dürfen die laufende Bestätigung nicht durch Entladen abbrechen.
    states = day_states(**{WATCHDOG: "pv", "sensor.opti_soc": soc,
                           "input_number.opti_balancing_done_soc": done,
                           "sensor.opti_price_level": level,
                           "binary_sensor.opti_peak_reserve_aktiv": "on",
                           "sensor.opti_peak_reserve_soc": "30"})
    result = decision_engine.evaluate(states, peak_attrs(), NOW)
    check(result, "balancing_pv", "Akku nur Laden")


@pytest.mark.parametrize("level", ["VERY_EXPENSIVE", "EXPENSIVE"])
def test_peak_ladder_without_due_balancing_ignores_done_soc(decision_engine, level):
    states = day_states(**{"sensor.opti_soc": "100", "sensor.opti_price_level": level,
                           "binary_sensor.opti_peak_reserve_aktiv": "on",
                           "sensor.opti_peak_reserve_soc": "30"})
    result = decision_engine.evaluate(states, peak_attrs(), NOW)
    assert result.decision_id in ("peak_l1", "peak_l2")
    assert result.mode == result.states["sensor.opti_strategie_vorschau"]


@pytest.mark.parametrize("reserve", ["on", "unknown", "unavailable"])
@pytest.mark.parametrize("soc", ["20", "30"])
def test_watchdog_keeps_reserved_peak_energy_in_expensive_slot(decision_engine, reserve, soc):
    # Codex-Review PR 278: SoC in der VE-Reserve, L2 greift nicht -> nicht entladen.
    states = day_states(**{WATCHDOG: "pv", "sensor.opti_soc": soc,
                           "sensor.opti_price_level": "EXPENSIVE",
                           "binary_sensor.opti_peak_reserve_aktiv": reserve,
                           "sensor.opti_peak_reserve_soc": "30"})
    result = decision_engine.evaluate(states, peak_attrs(), NOW)
    check(result, "balancing_pv", "Akku nur Laden")
    assert result.reason == "Balancing-Watchdog (PV-Vollladung)"


@pytest.mark.parametrize("level,peak", [("VERY_EXPENSIVE", "on"), ("EXPENSIVE", "on"),
                                        ("VERY_EXPENSIVE", "off"), ("EXPENSIVE", "off")])
@pytest.mark.parametrize("mode,expected", [("Akku nur Laden", "Akku nur Laden"),
                                           ("Akku Dynamisch", "Akku Dynamisch")])
def test_done_soc_hold_band_against_flapping(decision_engine, level, peak, mode, expected):
    # Codex-Re-Review PR 278: knapp unter dem Done-SoC hält eine laufende Bestätigung
    # 1 Punkt Band, statt sofort wieder zu entladen.
    states = day_states(**{WATCHDOG: "pv", "sensor.opti_soc": "99",
                           "input_select.akkusteuerung_modus": mode,
                           "sensor.opti_price_level": level,
                           "binary_sensor.opti_peak_reserve_aktiv": peak,
                           "sensor.opti_peak_reserve_soc": "30"})
    result = decision_engine.evaluate(states, peak_attrs(), NOW)
    assert result.mode == expected
    assert result.states["sensor.opti_strategie_vorschau"] == expected
    if expected == "Akku nur Laden":
        assert result.decision_id == "balancing_pv"


def test_done_soc_hold_band_ends_one_point_below(decision_engine):
    states = day_states(**{WATCHDOG: "pv", "sensor.opti_soc": "98",
                           "input_select.akkusteuerung_modus": "Akku nur Laden",
                           "sensor.opti_price_level": "VERY_EXPENSIVE"})
    result = decision_engine.evaluate(states, {}, NOW)
    check(result, "balancing_pv", "Akku Dynamisch")
