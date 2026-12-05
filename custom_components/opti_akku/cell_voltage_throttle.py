"""Optional charge ceiling from the highest cell voltage.

The SoC-based steps (sensor.opti_charge_power_w and the charge curve, #205)
assume that the SoC shows how close the battery is to full. Near the upper
knee of LFP cells this is unreliable: the BMS can report 79 % while the
highest cell already approaches its overvoltage limit, and recalibrates the
SoC to 100 % only when that cell reaches it. This module adds a ceiling from
the measured highest cell voltage instead.

Three stages from a configurable start voltage (``START_SETTING``):

* from the start voltage: 10 % of the capacity per hour (0.10 C),
* from start + 50 mV: 5 % (0.05 C),
* from start + 100 mV: 2 % (0.02 C).

A stage applies as soon as one reading reaches it. Lowering the charge power
also lowers the cell voltage, so releasing at a voltage would make the
ceiling oscillate. A reached stage therefore holds until the battery has
really discharged: the SoC is RELEASE_SOC_POINTS or more below the highest
SoC seen since the stage was reached. The hold is stored with the other
latches and survives a restart: after the ceiling has pulled the cell below
the start voltage, a fresh reading alone would release full power again.
A stage increase also makes a running write stale (``stricter``).

Fail-safe: without a configured source or with start voltage 0 nothing
changes. With a configured source that is missing, stale (older than 180 s,
see sources.py) or implausible, the strictest stage applies from
FAILSAFE_SOC upwards, or when the SoC is unknown as well.

The ceiling only lowers values, in every mode, like the charge curve.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import math

SOURCE_KEY = "cell_voltage_max"
STATE = "sensor.opti_cell_voltage_max_v"
START_SETTING = "input_number.opti_zellspannung_drossel_v"
# Allowed start voltages besides 0 (off). The top stage must stay below the
# typical LFP cell overvoltage limit of 3.65 V.
MIN_START_V = 3.35
MAX_START_V = 3.50
# (offset above the start voltage in V, share of the capacity per hour)
STAGES: tuple[tuple[float, float], ...] = ((0.0, 0.10), (0.05, 0.05), (0.10, 0.02))
RELEASE_SOC_POINTS = 2.0
FAILSAFE_SOC = 60.0
# Readings outside this range are not a single LFP cell (0 from a BMU that
# lost its battery, mV reported as V, pack voltage).
PLAUSIBLE_V = (2.0, 4.0)


@dataclass(frozen=True)
class ThrottleHold:
    """Highest reached stage (1-based) and the highest SoC seen since."""

    stage: int
    peak_soc: float | None


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:  # an int beyond float range from a damaged store
        return None
    return number if math.isfinite(number) else None


def plausible_cell(value: object) -> float | None:
    """The cell voltage in V when it is a believable single-cell reading."""
    number = _finite(value)
    if number is None or not PLAUSIBLE_V[0] <= number <= PLAUSIBLE_V[1]:
        return None
    return number


def start_valid(value: float) -> bool:
    """0 = off, otherwise MIN_START_V to MAX_START_V."""
    return value == 0 or MIN_START_V <= round(value, 3) <= MAX_START_V


def measured_stage(cell: float, start: float) -> int:
    """Number of stages the reading reaches (0 to 3), compared in mV."""
    reading = round(cell * 1000)
    return sum(1 for offset, _share in STAGES if reading >= round((start + offset) * 1000))


def snapshot(hold: ThrottleHold | None) -> dict[str, object] | None:
    """Stored form of the hold."""
    return None if hold is None else {"stage": hold.stage, "peak_soc": hold.peak_soc}


def restore(data: object) -> ThrottleHold | None:
    """The stored hold, or None when it is missing or not plausible."""
    if not isinstance(data, dict):
        return None
    stage = data.get("stage")
    if isinstance(stage, bool) or not isinstance(stage, int) or not 1 <= stage <= len(STAGES):
        return None
    peak = _finite(data.get("peak_soc"))
    if peak is not None and not 0 <= peak <= 100:
        peak = None
    return ThrottleHold(stage, peak)


CHARGE_KEYS = ("charge_power_w", "charge_setpoint_w", "max_charge_w", "min_charge_w")


def stricter(fresh: tuple[float, str] | None, params: Mapping[str, object]) -> bool:
    """True when a fresh ceiling is below the charge power a command carries.

    Compares with the effective charge parameters, not with the earlier
    ceiling: a pause, discharge or small charge command already below the
    new ceiling stays valid.
    """
    if fresh is None:
        return False
    carried = [value for key in CHARGE_KEYS if (value := _finite(params.get(key))) is not None]
    return bool(carried) and fresh[0] < max(carried)


def advance(hold: ThrottleHold | None, *, configured: bool, start: float,
            cell: object, soc: object) -> ThrottleHold | None:
    """Advance the hold once per control cycle."""
    if not configured or start <= 0:
        return None
    level = _finite(soc)
    if hold is not None and level is not None:
        peak = level if hold.peak_soc is None else max(hold.peak_soc, level)
        hold = None if level <= peak - RELEASE_SOC_POINTS else ThrottleHold(hold.stage, peak)
    reading = plausible_cell(cell)
    reached = measured_stage(reading, start) if reading is not None else 0
    stage = max(hold.stage if hold is not None else 0, reached)
    if stage == 0:
        return None
    seen = [value for value in (hold.peak_soc if hold is not None else None, level) if value is not None]
    return ThrottleHold(stage, max(seen) if seen else None)


def ceiling(hold: ThrottleHold | None, *, configured: bool, start: float, cell: object,
            soc: object, capacity_kwh: object) -> tuple[float, str] | None:
    """Charge ceiling in W and a stable note, or None when nothing limits.

    The note carries no measured value: it lands in recorded attributes and
    must not change with every reading (#129).
    """
    if not configured or start <= 0:
        return None
    stage = hold.stage if hold is not None else 0
    note = None
    if plausible_cell(cell) is None:
        level = _finite(soc)
        if level is None or level >= FAILSAFE_SOC:
            stage = len(STAGES)
            note = (f"Höchste Zellspannung fehlt: Zellspannungs-Drossel ab {FAILSAFE_SOC:g} % SoC "
                    f"auf {STAGES[-1][1] * 100:g} % der Kapazität")
    if stage == 0:
        return None
    offset, share = STAGES[stage - 1]
    capacity = _finite(capacity_kwh)
    watts = float(round(max(capacity or 0.0, 0.0) * 1000 * share))
    if note is None:
        volts = f"{start + offset:.2f}".replace(".", ",")
        note = (f"Zellspannungs-Drossel Stufe {stage} (ab {volts} V): "
                f"{share * 100:g} % der Kapazität bis zum Entladen")
    return watts, note
