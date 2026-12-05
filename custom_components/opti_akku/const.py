"""Constants and the user-facing data-source contract."""
from homeassistant.const import Platform

from .source_quality import DEFAULT_FORECAST_MAX_AGE

DOMAIN = "opti_akku"
NAME = "Opti Akku"
PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.NUMBER, Platform.SWITCH, Platform.SELECT, Platform.BUTTON]
MODES = ("Akku Automatisch", "Akku schnell Laden", "Akku schnell Entladen", "Akku Pause", "Akku nur Laden", "Akku Netzladen", "Akku nur Entladen", "Akku Dynamisch", "Akku 0.2C Laden")
DEFAULT_PORT = 502
DEFAULT_UNIT_ID = 3
UPDATE_SECONDS = 15
RECONCILE_SECONDS = 120
# Block watchdog: device ramp before judging, then bounded renewals per incident.
VIOLATION_SETTLE_SECONDS = 10
VIOLATION_RENEW_SECONDS = 30
VIOLATION_MAX_RENEWALS = 3
# Internal cycle failures: grace before the safety pause, error-free time
# that ends an incident, bounded pause retries and the independent watchdog.
CYCLE_FAILURE_GRACE_SECONDS = 30
CYCLE_FAILURE_CLEAR_SECONDS = 60
FAILSAFE_RETRY_SECONDS = 30
FAILSAFE_FAST_RETRIES = 3
CYCLE_WATCHDOG_INTERVAL_SECONDS = 30
CYCLE_STALL_SECONDS = 120
CONF_SOURCES = "sources"
CONF_SETTINGS = "settings"
NO_RELOAD_OPTION_KEYS = frozenset(
    # Observation-only options; a reload would stop control and write a pause.
    # The arbitrage and peak rank holds and the ambitious precharge read their option in every cycle.
    {"settings", "settings_revision", "notification_service", "arbitrage_estimate", "evcc_comparison",
     "peak_rank_control", "ambitious_precharge"}
)
# key: (canonical virtual ID, German label, expected family)
SOURCE_DEFINITIONS = {
    "house_consumption": ("sensor.opti_house_consumption_w", "Hausverbrauch", "power"),
    "pv_generation": ("sensor.opti_pv_generation_w", "PV-Erzeugung gesamt (DC)", "power"),
    "pv_power": ("sensor.opti_pv_power_w", "Hybrid-Wechselrichterleistung AC inkl. Batterie (optional überschreiben)", "power"),
    "forecast_today": ("sensor.opti_forecast_today_kwh", "PV-Prognose heute", "energy"),
    "forecast_tomorrow": ("sensor.opti_forecast_tomorrow_kwh", "PV-Prognose morgen", "energy"),
    "forecast_remaining": ("sensor.opti_forecast_remaining_today_kwh", "PV-Prognose verbleibend heute", "energy"),
    "price_current": ("sensor.opti_price_current_ct_kwh", "Aktueller Strompreis", "price"),
    "price_series": ("sensor.opti_price_series", "Preisreihe (today/tomorrow)", "price"),
    "cell_spread": ("sensor.byd_zellspreizung_ruhe", "BYD-Zellspreizung in Ruhe (optional)", "voltage_spread"),
    "cell_voltage_min": ("sensor.opti_cell_voltage_min_v", "Niedrigste Zellspannung (optional, z. B. BYD BMU)", "voltage"),
    "cell_voltage_max": ("sensor.opti_cell_voltage_max_v", "Höchste Zellspannung (optional, z. B. BYD BMU)", "voltage"),
}
EV_SOURCE_KEYS = (
    "ev1_mode", "ev1_charging", "ev1_smart_cost", "ev1_power",
    "ev2_mode", "ev2_charging", "ev2_smart_cost", "ev2_power",
)
DEFAULT_OPTIONS = {"sources": {}, "settings": {}, "price_unit": "EUR/kWh", "source_max_age": 900, "forecast_max_age": DEFAULT_FORECAST_MAX_AGE, "price_max_age": 7200, "single_writer_confirmed": False, "single_inverter": False}


def entry_store_key(entry_id: str) -> str:
    """Private store with settings and control state of one entry."""
    return f"{DOMAIN}.{entry_id}"


def entry_store_keys(entry_id: str) -> tuple[str, ...]:
    """All private stores one entry owns; removed together with the entry."""
    return (entry_store_key(entry_id), f"{entry_store_key(entry_id)}.planner_history")
