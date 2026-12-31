"""Huawei LUNA2000 command semantics over existing HA entities and services.

No Modbus socket and no dependency on private Huawei Solar Python internals.
A service return is not a physical-effect guarantee. TOU has no independent
readback in this API; it is always installed behind zero charge/discharge
limits before activation. Pause is a restriction, not a return to autonomous
operation. Persistent Huawei settings do not have the forced-command lease.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping
import math
import time
from typing import Any

from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

from .device import PV_SURPLUS_ONLY, DeviceError, StaleCommandError, PendingCommandError
from .sma import (
    AUTO,
    DYNAMIC,
    PAUSE,
    ONLY_CHARGE,
    ONLY_DISCHARGE,
    GRID_CHARGE,
    FAST_CHARGE,
    FAST_DISCHARGE,
    CHARGE_02C,
    MODES,
)

CONTROL_DOMAINS = {
    "mode": "select",
    "excess_pv": "select",
    "grid_charge": "switch",
    "charge_limit": "number",
    "discharge_limit": "number",
    "grid_limit": "number",
    "cutoff_soc": "number",
    "forced_status": "sensor",
}
NUMBER_KEYS = {
    "charge_limit": "storage_maximum_charging_power",
    "discharge_limit": "storage_maximum_discharging_power",
    "grid_limit": "storage_power_of_charge_from_grid",
    "cutoff_soc": "storage_grid_charge_cutoff_state_of_charge",
}
POWER_ROLES = ("charge_limit", "discharge_limit", "grid_limit")
MSC = "maximise_self_consumption"
TOU = "time_of_use_luna2000"
TOU_PERIODS = "00:00-23:59/1234567/+"
CHARGING = frozenset((GRID_CHARGE, FAST_CHARGE, CHARGE_02C))


class HuaweiControlError(DeviceError):
    """A command or its state confirmation failed."""


class HuaweiController:
    """Serialized, guarded transactions for one explicitly bound LUNA battery."""

    def __init__(
        self,
        device: Any,
        controls: dict[str, str],
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if (
            not isinstance(controls, dict)
            or set(controls) != set(CONTROL_DOMAINS)
            or any(not isinstance(v, str) or not v for v in controls.values())
            or len(set(controls.values())) != len(controls)
        ):
            raise HuaweiControlError("All Huawei actuator roles must be distinct entity IDs")
        self.device = device
        self.hass = device.hass
        self.controls = dict(controls)
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self.last_error: str | None = None
        self.last_mode: str | None = None
        self.last_write = None
        self._signature = None
        self._steps: list[tuple[str, Any]] = []
        self._pending = None
        self._touched = False
        self._expected: dict[str, Any] = {}
        self._cleanup_at: float | None = None
        self._cleanup_ok = False
        # A grid charge 'on' was sent; its readback may still be in flight.
        # Starts set: a previous controller (before a reload) may have sent
        # one, so the first 'off' needs fresh evidence (#286 review R3).
        self._grid_on_sent = True
        # Likewise for the power limits: roles with any value sent and no freshly
        # confirmed 0 W since. A shown 0 W is then no evidence (#292).
        self._power_sent = set(POWER_ROLES)

    def validate(self, *, check_states: bool = True) -> str:
        """Recheck ownership, availability, units, capabilities before every call."""
        selected = self.device._validated_device()
        if not selected.model or not selected.model.startswith("SUN2000-"):
            raise HuaweiControlError("A SUN2000 inverter with LUNA2000 controls is required")
        registry = er.async_get(self.hass)
        devices = dr.async_get(self.hass)
        battery_id = None
        for role, entity_id in self.controls.items():
            entry = registry.async_get(entity_id)
            if (
                entry is None
                or entry.platform != "huawei_solar"
                or entry.config_entry_id != self.device.entry_id
                or entry.domain != CONTROL_DOMAINS[role]
                or entry.disabled_by is not None
            ):
                raise HuaweiControlError(f"Invalid actuator binding: {role}")
            target = devices.async_get(entry.device_id) if entry.device_id else None
            if target is None or not (
                target.id == selected.id or target.via_device_id == selected.id
            ):
                raise HuaweiControlError(f"Actuator is outside selected inverter: {role}")
            if role in NUMBER_KEYS:
                if target.id != selected.id or entry.translation_key != NUMBER_KEYS[role]:
                    raise HuaweiControlError(f"Wrong Huawei battery parameter: {role}")
            if role in ("mode", "excess_pv", "forced_status", "grid_charge"):
                if target.model != "Batteries" or target.via_device_id != selected.id:
                    raise HuaweiControlError("Battery controls must belong to the Batteries child")
                if battery_id is not None and battery_id != target.id:
                    raise HuaweiControlError("Battery controls belong to different batteries")
                battery_id = target.id
            if not check_states:
                continue
            state = self._state(role)
            if role in ("charge_limit", "discharge_limit", "grid_limit", "cutoff_soc"):
                expected = "%" if role == "cutoff_soc" else "W"
                if state.attributes.get("unit_of_measurement") != expected:
                    raise HuaweiControlError(f"Unsupported actuator unit: {role}")
                self._number(state.state)
                low = self._number(state.attributes.get("min"))
                high = self._number(state.attributes.get("max"))
                if low > high or low < 0:
                    raise HuaweiControlError(f"Invalid actuator range: {role}")
                if role != "cutoff_soc" and low != 0:
                    raise HuaweiControlError("Power controls must support a true zero limit")
            elif role == "mode" and not {MSC, TOU} <= set(state.attributes.get("options", [])):
                raise HuaweiControlError("LUNA2000 TOU and self-consumption modes are required")
            elif role == "excess_pv" and not {"charge", "fed_to_grid"} <= set(
                state.attributes.get("options", [])
            ):
                raise HuaweiControlError("Required excess-PV options are missing")
            elif role == "grid_charge" and state.state not in ("on", "off"):
                raise HuaweiControlError("Grid charge switch unavailable")
        for domain, service in (
            ()
            if not check_states
            else (
                ("number", "set_value"),
                ("select", "select_option"),
                ("switch", "turn_on"),
                ("switch", "turn_off"),
                ("huawei_solar", "set_tou_periods"),
                ("huawei_solar", "forcible_discharge"),
                ("huawei_solar", "stop_forcible_charge"),
                ("homeassistant", "update_entity"),
            )
        ):
            if not self.hass.services.has_service(domain, service):
                raise HuaweiControlError(f"Required action missing: {domain}.{service}")
        assert battery_id is not None
        return battery_id

    def _state(self, role: str) -> Any:
        state = self.hass.states.get(self.controls[role])
        if state is None or state.state in ("unknown", "unavailable", ""):
            raise HuaweiControlError(f"Actuator state unavailable: {role}")
        return state

    @staticmethod
    def _number(value: Any) -> float:
        if isinstance(value, bool):
            raise HuaweiControlError("Boolean command value")
        try:
            number = float(value)
        except (ValueError, TypeError, OverflowError) as err:
            raise HuaweiControlError("Non-numeric command value") from err
        if not math.isfinite(number):
            raise HuaweiControlError("Non-finite command value")
        return number

    def _target(self, role: str, value: float) -> float:
        state = self._state(role)
        low, high = (self._number(state.attributes.get(k)) for k in ("min", "max"))
        if not low <= value <= high:
            raise HuaweiControlError(f"Requested value outside hardware bounds: {role}")
        step = self._number(state.attributes.get("step", 1))
        if step <= 0:
            raise HuaweiControlError("Invalid actuator step")
        # Power ceilings round down, never upwards beyond a strategy limit.
        return round(low + math.floor((value - low + 1e-8) / step) * step, 6)

    @staticmethod
    def _guard(current: Callable[[], bool]) -> None:
        if not current():
            raise StaleCommandError("Huawei command superseded")

    async def _call(
        self, domain: str, service: str, data: dict, current: Callable[[], bool]
    ) -> None:
        self.validate(check_states=False)
        self._guard(current)
        async with asyncio.timeout(20):
            await self.hass.services.async_call(domain, service, data, blocking=True)
        self._guard(current)

    def _matches(self, role: str, value: str | float) -> bool:
        state = self._state(role)
        return (
            abs(self._number(state.state) - value) < 0.01
            if isinstance(value, (int, float))
            else state.state.lower() == value.lower()
        )

    async def _set(self, role: str, value: str | float, current: Callable[[], bool]) -> None:
        self._guard(current)
        self.validate(check_states=False)
        if self._matches(role, value):
            return
        domain = CONTROL_DOMAINS[role]
        data = {"entity_id": self.controls[role]}
        if domain == "number":
            value = self._target(role, float(value))
            service = "set_value"
            data["value"] = value
            if role in POWER_ROLES:
                self._power_sent.add(role)
        elif domain == "select":
            service = "select_option"
            data["option"] = value
        else:
            service = "turn_on" if value == "on" else "turn_off"
            if service == "turn_on":
                self._grid_on_sent = True
        for _ in range(2):
            await self._call(domain, service, data, current)
            for _ in range(15):
                self._guard(current)
                if self._matches(role, value):
                    return
                await self._sleep(1)
            if self._matches(role, value):
                return
        raise HuaweiControlError(f"Readback did not confirm {role}")

    def _targets(self, mode: str, parameters: Mapping[str, float]) -> dict[str, float | str]:
        if mode not in MODES:
            raise HuaweiControlError("Unsupported Huawei mode")
        if mode == PAUSE:
            return {"charge_limit": 0.0, "discharge_limit": 0.0, "grid_limit": 0.0}

        def param(key: str) -> float:
            value = self._number(parameters.get(key))
            if value < 0:
                raise HuaweiControlError(f"Negative parameter: {key}")
            return value

        charge = min(
            param("max_charge_w"), self._number(self._state("charge_limit").attributes["max"])
        )
        discharge = min(
            param("max_discharge_w"), self._number(self._state("discharge_limit").attributes["max"])
        )
        # Like the SMA charge window: 'nur Laden' also follows the strategy's
        # charge power (temperature throttle, balancing taper).
        if mode in (DYNAMIC, GRID_CHARGE, ONLY_CHARGE):
            charge = min(charge, param("charge_power_w"))
        if mode == FAST_CHARGE:
            charge = min(charge, param("charge_setpoint_w"))
        if mode == CHARGE_02C:
            charge = min(charge, param("capacity_wh") * 0.2)
        if mode in (ONLY_DISCHARGE, FAST_DISCHARGE):
            charge = 0
        if mode in CHARGING or mode == ONLY_CHARGE:
            discharge = 0
        if mode == FAST_DISCHARGE:
            discharge = min(discharge, param("discharge_setpoint_w"))
        targets = {
            "charge_limit": self._target("charge_limit", charge),
            "discharge_limit": self._target("discharge_limit", discharge),
            "grid_limit": self._target(
                "grid_limit", min(charge, self._number(self._state("grid_limit").attributes["max"]))
            ),
        }
        if mode in CHARGING or self._surplus_grid_charge(mode, parameters):
            targets["cutoff_soc"] = self._target("cutoff_soc", param("max_soc"))
        return targets

    def _surplus_grid_charge(self, mode: str, parameters: Mapping[str, float]) -> bool:
        """Grid charging in self-consumption for further AC generators.

        Huawei cannot tell surplus of a further AC generator from grid power,
        so a decision that only charges from PV surplus keeps it off (#283).
        """
        return (
            self.device.grid_charge_for_surplus
            and mode in (AUTO, DYNAMIC, ONLY_CHARGE)
            and not self._number(parameters.get(PV_SURPLUS_ONLY, 0.0)) > 0
        )

    async def _restrict(
        self, targets: Iterable[tuple[str, Any]], current: Callable[[], bool]
    ) -> list[Exception]:
        """Send all restrictions first, then confirm them together.

        Waiting for one readback must not keep the others from being sent
        within the cleanup budget. After an unconfirmed 'on' or positive limit
        a shown 'off' or 0 W is no evidence: the inverter may report the
        earlier command later. Such a role is sent anyway and needs a state
        reported afterwards (#286 review, #292).
        """
        failures: list[Exception] = []
        open_targets = [
            (role, value)
            for role, value in targets
            if role == "force_stop" or self._needs_fresh(role, value) or not self._shows(role, value)
        ]
        for _ in range(2):
            sent = {}
            for role, value in open_targets:
                try:
                    sent[role] = await self._send_restriction(role, value, current)
                except Exception as err:
                    failures.append(err)
            open_targets = [item for item in open_targets if item[0] in sent]
            # Only after every restriction is out, and together: a hanging
            # refresh must not use up the budget. It is no failure by itself,
            # the regular polling may still answer.
            await asyncio.gather(
                *(self._refresh(role, current) for role, _ in open_targets), return_exceptions=True)
            for wait in range(16):
                if wait:
                    await self._sleep(1)
                self._guard(current)
                for role, value in list(open_targets):
                    try:
                        if self._confirmed(role, value, sent[role]):
                            open_targets.remove((role, value))
                    except Exception as err:
                        failures.append(err)
                        open_targets.remove((role, value))
                if not open_targets:
                    return failures
        failures.append(HuaweiControlError(
            "Restriction not confirmed: " + ", ".join(role for role, _ in open_targets)))
        return failures

    def _shows(self, role: str, value: Any) -> bool:
        try:
            return self._matches(role, value)
        except HuaweiControlError:
            return False  # Unavailable: still try to send it.

    async def _refresh(self, role: str, current: Callable[[], bool]) -> None:
        control = "forced_status" if role.startswith("force_") else role
        await self._call(
            "homeassistant", "update_entity", {"entity_id": self.controls[control]}, current)

    async def _send_restriction(self, role: str, value: Any, current: Callable[[], bool]) -> Any:
        """Send one restriction and return the baseline for its confirmation."""
        if role == "force_stop":
            await self._call("huawei_solar", "stop_forcible_charge",
                             {"device_id": self.validate(check_states=False)}, current)
        elif role == "grid_charge":
            self._grid_on_sent = True  # every sent 'off' needs its own fresh report
            await self._call("switch", "turn_off", {"entity_id": self.controls[role]}, current)
        else:
            self._power_sent.add(role)
            await self._call(
                "number", "set_value", {"entity_id": self.controls[role], "value": value}, current)
        # Baseline after the blocking command: a report from before or during
        # dispatch is no evidence; the refresh afterwards must answer (#286
        # Sourcery review).
        return dt_util.utcnow()

    async def _pause(self, current: Callable[[], bool]) -> None:
        # Try every restriction even when another fails. Never restore positive
        # limits or change mode after an unconfirmed zero restriction.
        failures = await self._restrict(
            (
                ("charge_limit", 0.0),
                ("discharge_limit", 0.0),
                ("grid_limit", 0.0),
                ("grid_charge", "off"),
                ("force_stop", {}),
            ),
            current,
        )
        # A limit confirmed early may have moved while the others were pending.
        if not failures and not self._restrictions_hold():
            raise HuaweiControlError("Huawei restriction changed during cleanup")
        if not failures:
            # Huawei may change the grid switch with the mode and HA may still
            # show the old 'off'; after a mode change confirm 'off' freshly and
            # verify every pause target together (#286 review R3, Sourcery).
            # Set before the command: it may be sent and still fail afterwards.
            if not self._matches("mode", MSC):
                self._grid_on_sent = True
            # A retry of the mode command must not follow a restriction that has
            # moved; the grid switch is checked below, it may move with the mode.
            await self._set("mode", MSC, lambda: current()
                            and all(self._matches(role, 0.0) for role in POWER_ROLES)
                            and self._matches("forced_status", "stopped"))
            failures = await self._restrict((("grid_charge", "off"),), current)
            if not failures and not self._pause_holds():
                raise HuaweiControlError("Huawei pause targets changed during cleanup")
        if failures:
            raise HuaweiControlError("Huawei pause not fully confirmed") from failures[0]

    def _pause_holds(self) -> bool:
        """All six pause targets at once (#286 review R3/R4)."""
        return self._restrictions_hold() and self._matches("mode", MSC)

    def _restrictions_hold(self) -> bool:
        return all(
            self._matches(role, value)
            for role, value in (
                ("charge_limit", 0.0),
                ("discharge_limit", 0.0),
                ("grid_limit", 0.0),
                ("grid_charge", "off"),
                ("forced_status", "stopped"),
            )
        )

    async def _cleanup(self) -> bool:
        if self._cleanup_at is not None and time.monotonic() - self._cleanup_at < 30:
            if not self._cleanup_ok:
                return False
            try:
                self.validate(check_states=False)
                if all(
                    self._matches(role, value)
                    for role, value in (
                        ("charge_limit", 0.0),
                        ("discharge_limit", 0.0),
                        ("grid_limit", 0.0),
                        ("grid_charge", "off"),
                        ("mode", MSC),
                        ("forced_status", "stopped"),
                    )
                ):
                    return True
            except HuaweiControlError:
                pass

        async def bounded():
            async with asyncio.timeout(80):
                await self._pause(lambda: True)

        task = asyncio.create_task(bounded())
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        try:
            task.result()
        except BaseException:
            self._cleanup_ok = False
        else:
            self._cleanup_ok = True
        self._cleanup_at = time.monotonic()
        return self._cleanup_ok

    def _plan(self, mode: str, targets: dict) -> list[tuple[str, Any]]:
        # Conservative transition entry. Reconciliation within a mode avoids
        # cycling both limits to zero unless a foreign mode/force is observed.
        expected_mode = TOU if mode in CHARGING else MSC
        transitioning = (
            self.last_mode != mode
            or self._state("mode").state != expected_mode
            or (mode != FAST_DISCHARGE and self._state("forced_status").state.lower() != "stopped")
            # Grid charging allowed -> blocked within one mode: close it
            # behind zero limits first, like any transition (#286 review R4).
            or (
                mode not in CHARGING
                and "cutoff_soc" not in targets
                and (self._grid_on_sent or self._state("grid_charge").state.lower() != "off")
            )
        )
        steps = []
        if transitioning:
            steps += [
                ("charge_limit", 0.0),
                ("discharge_limit", 0.0),
                ("grid_limit", 0.0),
                ("grid_charge", "off"),
                ("force_stop", {}),
                ("mode", MSC),
            ]
        if mode == PAUSE:
            if steps:
                # The mode step may change the switch (see apply()); end on it.
                return [*steps, ("grid_charge", "off")]
            return [
                ("charge_limit", 0.0),
                ("discharge_limit", 0.0),
                ("grid_limit", 0.0),
                ("grid_charge", "off"),
            ]
        for role in ("charge_limit", "discharge_limit", "grid_limit"):
            if not transitioning and self._number(self._state(role).state) > targets[role]:
                steps.append((role, targets[role]))
        if mode in CHARGING:
            if transitioning:
                steps.append(("tou", TOU_PERIODS))
            steps += [
                ("cutoff_soc", targets["cutoff_soc"]),
                ("excess_pv", "fed_to_grid"),
                ("mode", TOU),
                ("grid_charge", "on"),
            ]
        else:
            # _targets carries the cutoff exactly when grid charging is allowed.
            grid = "on" if "cutoff_soc" in targets else "off"
            steps += [("mode", MSC), ("excess_pv", "charge")]
            if grid == "on":
                steps.append(("cutoff_soc", targets["cutoff_soc"]))
            steps.append(("grid_charge", grid))
        steps += [
            (role, targets[role]) for role in ("charge_limit", "discharge_limit", "grid_limit")
        ]
        if mode == FAST_DISCHARGE:
            steps.append(
                ("force_discharge", {"power": int(targets["discharge_limit"]), "duration": 30})
                if targets["discharge_limit"] > 0
                else ("force_stop", {})
            )
        return steps

    def _needs_fresh(self, role: str, value: Any) -> bool:
        """'Off' or 0 W while an earlier 'on' or positive limit is unexplained.

        Then the same value already shown in HA is no evidence (#286 review,
        #292): the step is sent anyway and needs a state reported after it.
        """
        if role == "grid_charge":
            return value == "off" and self._grid_on_sent
        return role in self._power_sent and value == 0

    def _confirmed(self, role: str, value: Any, sent: Any) -> bool:
        if role.startswith("force_"):
            state = self._state("forced_status")
            expected = "stopped" if role == "force_stop" else "discharging"
            return state.state.lower() == expected and state.last_reported >= sent
        matches = self._matches(role, value)
        fresh = matches and self._state(role).last_reported >= sent
        if self._needs_fresh(role, value):
            if fresh and role == "grid_charge":
                self._grid_on_sent = False
            elif fresh:
                self._power_sent.discard(role)
            return fresh
        return matches

    async def _advance(self, role: str, value: Any, current: Callable[[], bool]) -> None:
        # Poll on coordinator ticks, never stretch the captured decision's
        # 30-second freshness window by sleeping for configuration readback.
        if self._pending:
            sent, at, attempts = self._pending
            if self._confirmed(role, value, sent):
                self._pending = None
                return
            if time.monotonic() - at < 15:
                raise PendingCommandError("Awaiting Huawei readback")
            if attempts >= 2:
                raise HuaweiControlError(f"Readback did not confirm {role}")
        else:
            attempts = 0
            if (
                role in CONTROL_DOMAINS
                and not self._needs_fresh(role, value)
                and self._matches(role, value)
            ):
                return
        if role in CONTROL_DOMAINS:
            domain = CONTROL_DOMAINS[role]
            data = {"entity_id": self.controls[role]}
            if domain == "number":
                value = self._target(role, float(value))
                service = "set_value"
                data["value"] = value
                if role in POWER_ROLES:
                    self._power_sent.add(role)
            elif domain == "select":
                service = "select_option"
                data["option"] = value
            else:
                service = "turn_on" if value == "on" else "turn_off"
                if service == "turn_on":
                    self._grid_on_sent = True
        else:
            domain = "huawei_solar"
            service = {
                "tou": "set_tou_periods",
                "force_stop": "stop_forcible_charge",
                "force_discharge": "forcible_discharge",
            }[role]
            data = {
                "device_id": self.validate(),
                **({"periods": value} if role == "tou" else value),
            }
        if role in ("mode", "tou"):
            # As in _pause: Huawei may change the grid switch with the mode.
            self._grid_on_sent = True
        self._touched = True
        self._cleanup_at = None
        await self._call(domain, service, data, current)
        if role == "tou":
            # API limitation, explicitly documented: no independent table readback.
            return
        # As in cleanup: only a report from after the command counts.
        sent = dt_util.utcnow()
        self._pending = (sent, time.monotonic(), attempts + 1)
        if role.startswith("force_") or self._needs_fresh(role, value):
            await self._refresh(role, current)
        if self._confirmed(role, value, sent):
            self._pending = None
            return
        raise PendingCommandError("Awaiting Huawei readback")

    def _tighten_pending(self, targets: dict) -> None:
        """Keep progress under noisy power updates, never loosen an in-flight cap."""
        old = dict(self._signature[1:])
        safe = {key: min(value, targets[key]) for key, value in old.items()}
        prior_first = self._steps[0]
        # The in-flight step of this transaction may have reported its own
        # value: that is its new confirmed bound, not a foreign change. Judge
        # it against the value it was sent with, before any tightening
        # (#286 review R4/R5).
        own_role = None
        if (
            self._pending is not None
            and prior_first[0] in safe
            # A 0 W still waiting for its fresh report is not confirmed yet.
            and not self._needs_fresh(*prior_first)
            and self._matches(prior_first[0], prior_first[1])
        ):
            own_role = prior_first[0]
            self._expected[own_role] = prior_first[1]
        self._steps = [
            (
                role,
                min(value, safe[role])
                if role in safe
                else (
                    {**value, "power": min(value["power"], int(safe["discharge_limit"]))}
                    if role == "force_discharge"
                    else value
                ),
            )
            for role, value in self._steps
        ]
        # Already enabled bounds must tighten before any remaining release.
        restrictions = []
        for role, value in safe.items():
            # A confirmed bound that drifted is a foreign change, not a new
            # target: abort to cleanup instead of rewriting it (#286 review R3).
            if (
                role != own_role
                and role in self._expected
                and not self._matches(role, self._expected[role])
            ):
                raise HuaweiControlError("Confirmed restriction changed during transaction")
            if role in self._expected and self._number(self._state(role).state) > value:
                restrictions.append((role, value))
                self._expected.pop(role, None)
        self._steps = restrictions + [("force_stop", {}) if role == "force_discharge" and value["power"] == 0 else (role, value) for role, value in self._steps]
        if self._steps[0] != prior_first:
            self._pending = None
        self._signature = (self._signature[0], *sorted(safe.items()))

    async def apply(
        self, mode: str, parameters: Mapping[str, float], current: Callable[[], bool]
    ) -> None:
        async with self._lock:
            phase_started = time.monotonic()
            try:
                self._guard(current)
                self.validate()
                targets = self._targets(mode, parameters)
                signature = (mode, *sorted(targets.items()))
                if (
                    self._steps
                    and mode == self._signature[0]
                    and signature != self._signature
                    # Grid charging on/off changes the plan, not only a limit.
                    and targets.keys() == dict(self._signature[1:]).keys()
                ):
                    self._tighten_pending(targets)
                elif self._steps and signature != self._signature:
                    if not await self._cleanup():
                        raise HuaweiControlError("Superseded command cleanup failed")
                    self._steps = []
                    self._pending = None
                    self.last_mode = None
                if not self._steps:
                    self._signature = signature
                    self._expected = {}
                    self._steps = self._plan(mode, targets)
                while self._steps:
                    self._guard(current)
                    role, value = self._steps[0]
                    for checked_role, expected in self._expected.items():
                        if (
                            checked_role != role
                            and not (role.startswith("force_") and checked_role == "forced_status")
                            and not self._matches(checked_role, expected)
                        ):
                            raise HuaweiControlError(
                                "Confirmed restriction changed during transaction"
                            )
                    await self._advance(role, value, current)
                    if role in CONTROL_DOMAINS:
                        self._expected[role] = value
                    elif role.startswith("force_"):
                        self._expected["forced_status"] = (
                            "stopped" if role == "force_stop" else "discharging"
                        )
                    # Huawei may modify the grid switch when changing TOU.
                    # A later explicit switch step re-establishes its target.
                    if role in ("tou", "mode"):
                        self._expected.pop("grid_charge", None)
                    self._steps.pop(0)
                    if self._steps and time.monotonic() - phase_started >= 5:
                        raise PendingCommandError(
                            "Continue with fresh inputs on next coordinator tick"
                        )
                self._guard(current)
                if any(not self._matches(role, value) for role, value in self._expected.items()) or (
                    mode == PAUSE and not self._pause_holds()
                ):
                    raise HuaweiControlError("Final Huawei target verification failed")
                self.last_mode = mode
                self.last_write = dt_util.utcnow()
                self.last_error = None
                self._touched = False
                if self._signature != signature:
                    pending = PendingCommandError("Conservative target confirmed; reconcile newer target next tick")
                    pending.confirmed = True
                    raise pending
            except PendingCommandError:
                raise
            except BaseException as err:
                self.last_mode = None
                clean = (
                    await self._cleanup() if self._touched or self.last_write is not None else True
                )
                self._steps = []
                self._pending = None
                self._touched = False
                self.last_error = (
                    f"{type(err).__name__}; cleanup {'confirmed' if clean else 'FAILED'}"
                )
                if isinstance(err, StaleCommandError):
                    err.cleanup_failed = not clean
                raise
