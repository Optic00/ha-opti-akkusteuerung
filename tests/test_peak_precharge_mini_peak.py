"""Eine knappe Mini-Spitze darf das Peak-Ladefenster nicht beenden (Issue #276).

Replay 02./03.12.2026: Um 20:45 (52,24 ct) startete Peak-Vorladen, weil der
21:00-Slot (54,6 ct) als Perzentil-Peak das Ladefenster schloss. Das Nachttief
um 03:00 (44,23 ct) vor der eigentlichen Morgenspitze blieb unsichtbar.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

import pytest

from tests.battery_model_fixture import model_attributes, model_states


_SPEC = importlib.util.spec_from_file_location(
    "opti_precharge_mini_peak_engine",
    Path(__file__).parents[1] / "custom_components/opti_akku/engine.py",
)
_MODULE = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _MODULE
_SPEC.loader.exec_module(_MODULE)
TZ = ZoneInfo("Europe/Berlin")


def _hours(*values: float) -> list[float]:
    return [v for v in values for _ in range(4)]


def _prices(mini_peak: float = 54.6) -> tuple[list[float], list[float]]:
    today = (
        _hours(*([38.0] * 6), *([42.0] * 11), *([60.0] * 3))  # 00-20 Uhr
        + [50.0, 50.0, 50.0, 52.24]  # 20 Uhr, 20:45 laufender Slot
        + [mini_peak, 51.6, 49.3, 47.0]  # 21 Uhr: Mini-Spitze
        + [49.4, 48.5, 47.5, 46.5, 46.0, 45.5, 45.0, 44.7]  # 22-23 Uhr
    )
    tomorrow = (
        [46.9, 46.5, 46.0, 45.8] * 3  # 00-02 Uhr
        + [44.23, 44.5, 44.8, 45.0]  # 03 Uhr: Nachttief
        + [45.2, 45.5, 46.0, 46.5] * 2  # 04-05 Uhr
        + [45.3, 53.9, 59.1, 64.0]  # 06 Uhr
        + [69.9, 85.9, 93.0, 106.7]  # 07 Uhr
        + _hours(*([110.0] * 9), 135.8, *([120.0] * 4))  # 08-21 Uhr
        + _hours(52.0, 50.0)  # 22-23 Uhr
    )
    assert len(today) == 96 and len(tomorrow) == 96
    return today, tomorrow


def evaluate(
    now: dt.datetime, *, soc: float = 94, mode: str = "Akku Dynamisch", mini_peak: float = 54.6
):
    today, tomorrow = _prices(mini_peak)
    if now.date() == dt.date(2026, 12, 3):
        today, tomorrow = tomorrow, None
    slot = (now.hour * 60 + now.minute) // 15
    current = today[slot]
    resource = _MODULE.load_resources()
    keep = {"opti_peak_reserve_soc", "opti_strategie_vorschau"}
    resource["template_blocks"] = [
        block
        for block in resource["template_blocks"]
        if any(sensor.get("unique_id") in keep for sensor in block.get("sensor", []))
    ]
    for block in resource["template_blocks"]:
        block["sensor"] = [s for s in block.get("sensor", []) if s.get("unique_id") in keep]
    resource["statistics"] = []
    resource["balancing_automations"] = []
    series = {"today": today}
    if tomorrow is not None:
        series["tomorrow"] = tomorrow
    values = {
        "input_boolean.akku_opti_automatik": "on",
        "input_boolean.opti_prognose_netzladen": "on",
        "sensor.opti_soc": soc,
        "sensor.opti_battery_capacity_kwh": 12.8,
        "sensor.opti_price_current_ct_kwh": current,
        "sensor.opti_forecast_score": 0,
        "sensor.opti_forecast_score_tomorrow": 0,
        "sensor.opti_price_level": "NORMAL",
        "binary_sensor.opti_peak_reserve_aktiv": "on",
        "binary_sensor.opti_peak_horizont_lang": "on",
        "input_number.minsoc": 5,
        "input_number.maxsoc": 100,
        "input_number.opti_peak_verbrauch_kw": 0.8,
        "input_number.opti_peak_min_aufschlag_ct": 10,
        "input_number.opti_netzlade_spread_ct": 10,
        "input_select.akkusteuerung_modus": mode,
        "sun.sun": "below_horizon",
        **model_states(),
    }
    result = _MODULE.StrategyEngine(resource).evaluate(
        values, {"sensor.opti_price_series": series, **model_attributes()}, now
    )
    assert result.states["sensor.opti_engine_diagnostics"] == "ok"
    return result


def test_mini_peak_does_not_close_window_before_night_low():
    result = evaluate(dt.datetime(2026, 12, 2, 20, 50, tzinfo=TZ))
    attrs = result.attributes["sensor.opti_peak_reserve_soc"]
    assert attrs["min_preis_vor_peak_ct"] == 44.23
    assert result.decision_id != "peak_precharge"
    assert result.mode != "Akku Netzladen"


def test_night_low_still_precharges_for_morning_peak():
    result = evaluate(dt.datetime(2026, 12, 3, 3, 5, tzinfo=TZ))
    attrs = result.attributes["sensor.opti_peak_reserve_soc"]
    assert attrs["min_preis_vor_peak_ct"] == 44.23
    assert result.decision_id == "peak_precharge"
    assert result.mode == "Akku Netzladen"


def test_forward_peak_still_closes_window():
    """Lohnt Vorladen fuer die Spitze gegen das Tief davor (vorwaerts), endet
    das Fenster dort weiterhin wie bisher."""
    result = evaluate(dt.datetime(2026, 12, 2, 20, 50, tzinfo=TZ), mini_peak=80.0)
    attrs = result.attributes["sensor.opti_peak_reserve_soc"]
    assert attrs["min_preis_vor_peak_ct"] == 52.24


@pytest.mark.parametrize("minute", [15, 30])
def test_window_stays_closed_through_late_evening(minute):
    result = evaluate(dt.datetime(2026, 12, 2, 21, minute, tzinfo=TZ))
    assert result.decision_id != "peak_precharge"
