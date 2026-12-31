"""Bounded, independent health notifications; never control the inverter."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from datetime import timedelta

from homeassistant.components import persistent_notification
from homeassistant.core import callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .sources import finite
from .standby_reserve import grid_charge_blocked

_LOGGER = logging.getLogger(__name__)
PRICE_STARTUP_GRACE_SECONDS = 360
PRICE_SOURCE_KEYS = {"price_current", "price_series"}
# Long enough for a deliberate short toggle, short enough to catch a night.
CONTROL_INACTIVE_SECONDS = 900
STALE_SOURCE_ALERT_SECONDS = 180
MAX_SOURCE_DETAILS = 5
# A grid charge request must meet the standby this long before the repair
# issue opens; the readiness gate may need a cycle after the device woke.
GRID_CHARGE_STANDBY_SECONDS = 120
GRID_CHARGE_STANDBY_ISSUE = "grid_charge_standby"
MESSAGES = {
    "storage": ("Zustand nicht gespeichert. Eine eingeschaltete Steuerung wartet; eine ausgeschaltete Schreibfreigabe kann nach einem Neustart wieder an sein. Opti Akku versucht es weiter. Speicherplatz und Home-Assistant-Protokoll prüfen.", "State not saved. Enabled control is on hold; write access that was switched off may be on again after a restart. Opti Akku keeps trying. Check disk space and the Home Assistant log."),
    "pause": ("Pause nicht bestätigt. Der letzte Steuerbefehl kann am Gerät weiterwirken; automatische Nachholung nur bei unverändertem Gerät und bestätigtem Einzelzugriff.", "Pause is unconfirmed. The last control command may remain active on the device; automatic retry requires the unchanged device and confirmed single-writer access."),
    "connection": ("Wechselrichter nicht erreichbar oder noch nicht betriebsbereit. Gerätebereitschaft und Verbindung prüfen: bei SMA die Modbus-Einstellungen, bei Huawei die Huawei-Solar-Integration.", "Inverter offline or not yet ready. Check device readiness and connection: Modbus settings for SMA, or the Huawei Solar integration for Huawei."),
    "block": ("Lade-/Entladesperre wird verletzt", "Charge/discharge restriction violated"),
    "write": ("Schreibvorgang fehlgeschlagen oder seit über 240 Sekunden nicht bestätigt", "Write failed or not confirmed for more than 240 seconds"),
    "sources": ("Benötigte Eingangsdaten fehlen oder sind ungültig. Am Opti-Akku-Gerät Quellenfehler prüfen, dann den betroffenen Sensor und seine Zuordnung unter Konfigurieren kontrollieren.", "Input data is missing or invalid. Check Source errors on the Opti Akku device, then the affected sensor and its mapping under Configure."),
    "control": ("Strategie aktiv, aber Schreibfreigabe aus: Opti Akku steuert den Akku nicht. Bei einem absichtlich lesenden 24-Stunden-Vergleich ist das erwartet; die Strategie dafür eingeschaltet lassen. Andernfalls die Schreibfreigabe prüfen.", "Strategy active but writes disabled: Opti Akku is not controlling the battery. This is expected during an intentional read-only 24-hour comparison; keep the strategy enabled for that comparison. Otherwise, check write permission."),
    "internal": ("Interner Fehler im Steuerzyklus: Opti Akku kann nicht bewerten. Bei Schreibfreigabe wird Akku Pause geschrieben und gehalten, bis der Fehler 60 Sekunden lang nicht mehr auftritt. Home-Assistant-Protokoll prüfen und den Fehler melden.", "Internal error in the control cycle: Opti Akku cannot evaluate. With write permission, Akku Pause is written and held until the error has not occurred for 60 seconds. Check the Home Assistant log and report the error."),
    "prices": ("Tibber-Preisabruf fehlgeschlagen; Cache gilt nur bis zu seiner ursprünglichen Ablaufzeit", "Tibber price fetch failed; cached prices keep their original expiry"),
}


# Raw Operation.RunStt codes (register 33003) that are documented as a normal
# night standby with an empty battery. Documented codes for 33003 are only
# 235 = grid-parallel operation, 1463 = backup, 1469 = shutting down,
# 2119 = derating and 16777213 = information not available
# (ha-modbus-akku-adapter/docs/modbus-register-referenz.md:57). An STP SE with
# an empty battery and no PV at night reports 16777213 in 33003 (read directly
# from the inverter by the reporter of #103; 235 in normal operation). Only
# that confirmed code counts, and only under the night/empty-battery conditions
# checked below; any other code keeps raising the connection alert.
SMA_STANDBY_STATUS_CODES: frozenset[int] = frozenset({16777213})
# Largest PV or battery power (W) still consistent with an idle inverter.
STANDBY_IDLE_W = 50.0
# Only these effective modes expect nothing from an empty battery at night; an
# idle device under any other mode (grid charging, manual presets) or an
# unknown/missing mode is a failure, never a standby (fail closed).
STANDBY_IDLE_MODES = frozenset({"Akku Dynamisch", "Akku nur Laden", "Akku nur Entladen", "Akku Pause", "Beobachtung"})


def night_standby(data) -> bool:
    """SMA hybrid inverters report not_ready at night with an empty battery (#103).

    The device is reachable, its raw status is a documented standby code, the
    sun is down and the SoC sits at or under MinSOC (or inside its exit band
    via the latch). That is a normal standby, not an incident; writes stay
    blocked by the readiness gate regardless.
    """
    connection = data.get("connection_status", {})
    if not isinstance(connection, Mapping) or connection.get("status") != "not_ready":
        return False
    if connection.get("inverter_status") not in SMA_STANDBY_STATUS_CODES:
        return False
    if data.get("mode") not in STANDBY_IDLE_MODES:
        return False
    states = data.get("states", {})
    if not data.get("online", False) or not isinstance(states, Mapping) or states.get("sun.sun") != "below_horizon":
        return False
    # 16777213 only means "no information"; demand telemetry that fits an idle
    # device (no PV, no battery flow) so a fault with the same code and any
    # activity still alerts. Missing telemetry fails closed.
    pv, battery = finite(states.get("sensor.opti_pv_generation_w")), finite(states.get("sensor.opti_battery_power_w"))
    if pv is None or battery is None or pv > STANDBY_IDLE_W or abs(battery) > STANDBY_IDLE_W:
        return False
    if states.get("binary_sensor.opti_minsoc_schutz_aktiv") == "on":
        return True
    soc, minsoc = finite(states.get("sensor.opti_soc")), finite(states.get("input_number.minsoc"))
    return soc is not None and minsoc is not None and soc <= minsoc


class HealthAlerts:
    """One notification per incident, recovery debounce and bounded push delivery."""

    def __init__(self, hass, entry):
        self.hass, self.entry = hass, entry
        self._since = {}
        self._clear_since = {}
        self._active = set()
        self._last_push = {}
        self._task = None
        self._stopped = False
        self._pending = None
        self.delivery_error = None
        self._initial_sync = True
        self._started_at = None
        self._prices_ready = False
        self._service = entry.options.get("notification_service", "")
        self._active_source_details = ""
        self._source_details_updated_at = None
        self._source_nonstale_since = None
        self._grid_blocked_since = None
        # A persistent issue from before a restart or reload stays open until
        # grid charging is confirmed again, the user dismisses it, or the
        # entry is removed.
        self._grid_issue_open = ir.async_get(hass).async_get_issue(DOMAIN, self._grid_issue_id) is not None

    @property
    def _grid_issue_id(self):
        return f"{GRID_CHARGE_STANDBY_ISSUE}_{self.entry.entry_id}"

    def _update_grid_charge_issue(self, data, now):
        """Repair issue when planned grid charging meets the night standby (#222).

        The connection alert stays generic and clears in the morning; this
        issue names the lost grid charge and the setting that prevents it, and
        stays until grid charging is confirmed again or the user dismisses it.
        """
        if data.get("write_enabled") and grid_charge_blocked(data, SMA_STANDBY_STATUS_CODES):
            if self._grid_blocked_since is None:
                self._grid_blocked_since = now
            if (not self._grid_issue_open
                    and (now - self._grid_blocked_since).total_seconds() >= GRID_CHARGE_STANDBY_SECONDS):
                report = data.get("standby_reserve")
                reserve = finite(report.get("reserve_soc")) if isinstance(report, Mapping) else None
                ir.async_create_issue(
                    self.hass, DOMAIN, self._grid_issue_id, is_fixable=False, is_persistent=True,
                    severity=ir.IssueSeverity.WARNING, translation_key=GRID_CHARGE_STANDBY_ISSUE,
                    learn_more_url="https://github.com/Optic00/ha-opti-akkusteuerung/issues/222",
                    translation_placeholders={
                        "entry": self.entry.title,
                        "time": dt_util.as_local(self._grid_blocked_since).strftime("%H:%M"),
                        "reserve": f"{reserve:g}" if reserve is not None else "?",
                    })
                self._grid_issue_open = True
            return
        self._grid_blocked_since = None
        connection = data.get("connection_status")
        # Only a grid charge command the device confirmed proves it works again.
        if (self._grid_issue_open and data.get("mode") == "Akku Netzladen"
                and isinstance(connection, Mapping) and connection.get("status") == "ready"
                and data.get("command_result_this_update") == "confirmed"):
            ir.async_delete_issue(self.hass, DOMAIN, self._grid_issue_id)
            self._grid_issue_open = False

    def _text(self, key):
        return MESSAGES[key][0 if self.hass.config.language == "de" else 1]

    def _source_details(self, errors):
        """Identify failing configured entities without adding measurements to alerts."""
        if not isinstance(errors, Mapping):
            return ""
        sources = self.entry.options.get("sources", {})
        if not isinstance(sources, Mapping):
            sources = {}
        details = []
        for raw_key in sorted(key for key in errors if isinstance(key, str)):
            key = raw_key.removeprefix("plant:")
            entity_id = sources.get(key)
            label = f"{key}: {entity_id}" if isinstance(entity_id, str) and entity_id else key
            reason = errors[raw_key]
            if isinstance(reason, str) and reason:
                label += f" ({reason})"
            details.append(label.replace("\n", " ").replace("\r", " "))
        visible = ", ".join(details[:MAX_SOURCE_DETAILS])
        remaining = len(details) - MAX_SOURCE_DETAILS
        if remaining > 0:
            visible += f" (+{remaining} {'weitere' if self.hass.config.language == 'de' else 'more'})"
        return visible

    def _message(self, key):
        message = self._text(key)
        if key == "sources" and self._active_source_details:
            label = "Betroffen" if self.hass.config.language == "de" else "Affected"
            message += f" {label}: {self._active_source_details}."
        return message

    @callback
    def update(self, data):
        if self._stopped:
            return
        service = self.entry.options.get("notification_service", "")
        if service != self._service:
            self.delivery_error = None
            self._service = service
        now = dt_util.utcnow()
        if self._started_at is None:
            self._started_at = now
        if data.get("price_last_success") is not None:
            self._prices_ready = True
        raw_source_errors = data.get("source_errors", {})
        source_errors = raw_source_errors if isinstance(raw_source_errors, Mapping) else {}
        startup_grace = (self.entry.options.get("price_provider") == "tibber"
            and not self._prices_ready
            and (now - self._started_at).total_seconds() < PRICE_STARTUP_GRACE_SECONDS)
        data["price_status"] = ("loading" if startup_grace else "error") if (
            data.get("price_provider_error") or PRICE_SOURCE_KEYS.intersection(source_errors)
            or (self.entry.options.get("price_provider") == "tibber" and not self._prices_ready)
        ) else "ready"
        if data.get("strategy_enabled") is False:
            data["price_status"] = "not_used"
        if self.entry.data.get("shadow_mode"):
            return
        self._update_grid_charge_issue(data, now)
        states = data.get("states", {})
        writing = data.get("write_enabled", False)
        recovering = data.get("connection_status", {}).get("status") in ("offline", "recovering", "not_ready")
        standby = night_standby(data)
        if standby:
            # Informational only: the raw inverter_status stays beside it for the history.
            data["connection_status"] = {**data["connection_status"], "standby": "night_empty"}
        elif grid_charge_blocked(data, SMA_STANDBY_STATUS_CODES):
            data["connection_status"] = {**data["connection_status"], "standby": "grid_charge_blocked"}
        night_pv_only = (
            set(source_errors) == {"pv_generation"}
            and states.get("sun.sun") == "below_horizon"
        )
        debounce_errors = {
            key: reason for key, reason in source_errors.items()
            if not (startup_grace and key in PRICE_SOURCE_KEYS)
            and not (states.get("sun.sun") == "below_horizon" and key == "pv_generation")
        }
        problems = {
            "pause": data.get("pause_pending") is True,
            "storage": data.get("state_unsaved") is True,
            "connection": not data.get("online", False) or (recovering and not standby),
            "block": writing and states.get("binary_sensor.opti_block_violation") == "on",
            "write": writing and (
                states.get("binary_sensor.opti_write_stalled") == "on"
                or (str(data.get("last_error", "")).startswith("Schreibvorgang nicht bestätigt")
                    and not (recovering and "InverterNotReadyError" in str(data.get("last_error", "")) ))
            ),
            "sources": bool(source_errors) and not night_pv_only,
            "prices": bool(data.get("price_provider_error")),
            "control": data.get("control_inactive") is True,
            "internal": isinstance(data.get("internal_error"), Mapping)
            and data["internal_error"].get("active") is True,
        }
        changed = False
        new = []
        for key, problem in problems.items():
            if problem:
                if (key == "sources" and key not in self._active
                        and key in self._clear_since
                        and (now - self._clear_since[key]).total_seconds() >= 60):
                    self._since.pop(key, None)
                    self._source_nonstale_since = None
                self._clear_since.pop(key, None)
                if key == "sources" and key not in self._active:
                    if any(reason != "missing_or_stale" for reason in debounce_errors.values()):
                        if self._source_nonstale_since is None:
                            self._source_nonstale_since = now
                    else:
                        self._source_nonstale_since = None
                self._since.setdefault(key, now)
                # Keep the incident onset: at six minutes the existing 60s
                # debounce is already satisfied, not started afresh.
                price_only = key == "prices" or (key == "sources"
                    and set(source_errors) <= PRICE_SOURCE_KEYS)
                if startup_grace and price_only:
                    continue
                # The internal-error grace period lives in the coordinator.
                delay = 0 if key in ("block", "write", "pause", "storage", "internal") else CONTROL_INACTIVE_SECONDS if key == "control" else 60
                # A rounded sensor may briefly exceed its age limit while
                # upstream data is healthy. The source error sensor stays live.
                if key == "sources":
                    due = (now - self._since[key]).total_seconds() >= STALE_SOURCE_ALERT_SECONDS
                    if self._source_nonstale_since is not None:
                        due |= (now - self._source_nonstale_since).total_seconds() >= 60
                else:
                    due = (now - self._since[key]).total_seconds() >= delay
                if key not in self._active and due:
                    self._active.add(key)
                    new.append(key)
                    changed = True
            else:
                if key == "sources" and key not in self._active and key in self._since:
                    self._clear_since.setdefault(key, now)
                    if (now - self._clear_since[key]).total_seconds() >= 60:
                        self._since.pop(key, None)
                        self._source_nonstale_since = None
                        self._clear_since.pop(key, None)
                else:
                    self._since.pop(key, None)
                    if key == "sources":
                        self._source_nonstale_since = None
                if key in self._active:
                    self._clear_since.setdefault(key, now)
                    if (now - self._clear_since[key]).total_seconds() >= 60:
                        self._active.remove(key)
                        changed = True
        if self._initial_sync and not any(problems.values()):
            changed = True
            self._initial_sync = False
        if "sources" in self._active:
            visible_errors = source_errors
            if startup_grace and isinstance(visible_errors, Mapping):
                visible_errors = {
                    key: value for key, value in visible_errors.items() if key not in PRICE_SOURCE_KEYS
                }
            details = self._source_details(visible_errors)
            if (details and details != self._active_source_details
                    and (self._source_details_updated_at is None
                         or (now - self._source_details_updated_at).total_seconds() >= 60)):
                self._active_source_details = details
                self._source_details_updated_at = now
                changed = True
        else:
            self._active_source_details = ""
            self._source_details_updated_at = None
        if not changed:
            return
        self._initial_sync = False
        notification_id = f"opti_akku_health_{self.entry.entry_id}"
        if self._active:
            message = "\n".join(f"- {self._message(key)}" for key in sorted(self._active))
            persistent_notification.async_create(self.hass, message, title=self.entry.title,
                                                 notification_id=notification_id)
        else:
            persistent_notification.async_dismiss(self.hass, notification_id)
        due = [key for key in new if key not in self._last_push or now - self._last_push[key] >= timedelta(minutes=5)]
        if due:
            for key in due:
                self._last_push[key] = now
            self._queue("\n".join(self._message(key) for key in sorted(self._active)))

    @callback
    def _queue(self, message):
        if not self.entry.options.get("notification_service"):
            return
        self._pending = message
        if self._task is None or self._task.done():
            self._task = self.entry.async_create_background_task(self.hass, self._deliver_pending(),
                                                                 "Opti health notification", eager_start=False)

    async def _deliver_pending(self):
        while self._pending is not None and not self._stopped:
            message, self._pending = self._pending, None
            await self._deliver(message)

    async def _deliver(self, message):
        service = self.entry.options.get("notification_service", "")
        if not service:
            self.delivery_error = None
            return
        # Only explicit notify services, never arbitrary HA actions.
        domain, _, name = service.partition(".")
        if domain != "notify" or not name or name in ("send_message", "persistent_notification"):
            self.delivery_error = "invalid_notification_service"
            return
        try:
            async with asyncio.timeout(10):
                await self.hass.services.async_call("notify", name,
                    {"title": self.entry.title, "message": message}, blocking=True)
        except Exception as err:
            if service == self.entry.options.get("notification_service", ""):
                self.delivery_error = "notification_delivery_failed"
            _LOGGER.warning("Opti notification delivery failed: %s", type(err).__name__)
        else:
            if service == self.entry.options.get("notification_service", ""):
                self.delivery_error = None

    async def async_test(self):
        message = ("Testmeldung: Die Opti-Akku-Alarmierung ist erreichbar. Dies ist kein Gerätefehler."
                   if self.hass.config.language == "de" else
                   "Test: Opti Akku notifications are reachable. This is not a device fault.")
        persistent_notification.async_create(self.hass, message, title=self.entry.title,
                                             notification_id=f"opti_akku_test_{self.entry.entry_id}")
        await self._deliver(message)
        if self.delivery_error:
            from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
            from .errors import translated
            # A non-notify action is a configuration mistake, a failed call is not.
            cls = (ServiceValidationError if self.delivery_error == "invalid_notification_service"
                   else HomeAssistantError)
            raise translated(cls, self.delivery_error)

    async def async_stop(self):
        self._stopped = True
        persistent_notification.async_dismiss(self.hass, f"opti_akku_health_{self.entry.entry_id}")
        persistent_notification.async_dismiss(self.hass, f"opti_akku_test_{self.entry.entry_id}")
        self._pending = None
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
