"""Schattenwert Nachladetal vor der naechsten VE-Spitze (Issue #276, Fall 2).

Replay 03.12.2026: Nach dem Ende der VE-Spitze um 19:45 hielt der Wintermodus
den Akku bei 10 % fuer die Morgenspitze am 04.12., obwohl ab 23:45 ein Tal um
49-51 ct kam, in dem ohnehin bis 100 % vorgeladen wurde. Der Schattenwert
zeigt, dass Entladen jetzt lohnen wuerde. Er steuert nichts.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

from tests.battery_model_fixture import model_attributes, model_states


_SPEC = importlib.util.spec_from_file_location(
    "opti_refill_valley_engine",
    Path(__file__).parents[1] / "custom_components/opti_akku/engine.py",
)
_MODULE = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _MODULE
_SPEC.loader.exec_module(_MODULE)
TZ = ZoneInfo("Europe/Berlin")
NOW = dt.datetime(2026, 12, 3, 20, 15, tzinfo=TZ)
KEEP = {"opti_peak_reserve_soc"}


def _hours(*values: float) -> list[float]:
    return [v for v in values for _ in range(4)]


def _prices(valley: float = 50.0) -> tuple[list[float], list[float]]:
    today = (
        _hours(45.0, 45.0, 44.5, 44.2, 45.0, 46.0, 55.0)  # 00-07 Uhr
        + _hours(*([110.0] * 12))  # 07-19 Uhr VE-Spitze
        + [110.0, 105.0, 100.0, 96.08]  # 19 Uhr
        + [92.0, 88.9, 85.0, 82.0]  # 20 Uhr, 20:15 laufender Slot
        + _hours(valley + 25, valley + 18)  # 21-22 Uhr
        + [valley + 12, valley + 8, valley + 5, valley]  # 23 Uhr, Tal ab 23:45
    )
    tomorrow = (
        _hours(*([valley] * 3), valley - 1, valley, valley + 1)  # 00-05 Uhr Tal
        + _hours(valley + 12)  # 06 Uhr
        + _hours(*([104.0] * 5))  # 07-11 Uhr VE-Spitze
        + _hours(*([80.0] * 12))  # 12-23 Uhr
    )
    assert len(today) == 96 and len(tomorrow) == 96
    return today, tomorrow


def evaluate(*, valley: float = 50.0, max_charge_w: float = 5000):
    today, tomorrow = _prices(valley)
    resource = _MODULE.load_resources()
    resource["template_blocks"] = [
        block
        for block in resource["template_blocks"]
        if any(sensor.get("unique_id") in KEEP for sensor in block.get("sensor", []))
    ]
    for block in resource["template_blocks"]:
        block["sensor"] = [s for s in block.get("sensor", []) if s.get("unique_id") in KEEP]
    resource["statistics"] = []
    resource["balancing_automations"] = []
    values = {
        "sensor.opti_soc": 10,
        "sensor.opti_battery_capacity_kwh": 12.8,
        "sensor.opti_price_current_ct_kwh": today[81],
        "sensor.opti_price_level": "EXPENSIVE",
        "binary_sensor.opti_peak_horizont_lang": "on",
        "input_number.minsoc": 5,
        "input_number.maxsoc": 100,
        "input_number.opti_peak_verbrauch_kw": 1.0,
        "input_number.opti_peak_min_aufschlag_ct": 10,
        "input_number.opti_netzlade_spread_ct": 10,
        "input_number.akkusteuerung_max_ladestaerke": max_charge_w,
        "input_select.akkusteuerung_modus": "Akku nur Laden",
        "sun.sun": "below_horizon",
        **model_states(),
    }
    result = _MODULE.StrategyEngine(resource).evaluate(
        values,
        {"sensor.opti_price_series": {"today": today, "tomorrow": tomorrow}, **model_attributes()},
        NOW,
    )
    return result.attributes["sensor.opti_peak_reserve_soc"]


def test_valley_before_morning_peak_marks_discharge_as_worthwhile():
    attrs = evaluate()
    assert attrs["nachlade_tal_preis_ct"] == 49.0
    assert attrs["nachlade_tal_beginn"].startswith("2026-12-04T03:00:00+01:00")
    assert attrs["nachlade_tal_reicht"] is True
    assert attrs["tal_entladen_schatten"] is True


def test_valley_too_expensive_keeps_holding():
    # Bei 72-ct-Tal liegt um 21 Uhr eine teurere Spitze (97 ct) davor; das
    # erreichbare Tief (82 ct) lohnt gegen 88,9 ct nicht und reicht nicht.
    attrs = evaluate(valley=72.0)
    assert attrs["tal_entladen_schatten"] is False


def test_unknown_charge_power_stays_conservative():
    attrs = evaluate(max_charge_w=0)
    assert attrs["nachlade_tal_reicht"] is None
    assert attrs["tal_entladen_schatten"] is False


def test_short_valley_with_low_charge_power_does_not_reach_reserve():
    attrs = evaluate(max_charge_w=100)
    assert attrs["nachlade_tal_reicht"] is False
    assert attrs["tal_entladen_schatten"] is False
