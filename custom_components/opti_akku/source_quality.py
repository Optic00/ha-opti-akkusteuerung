"""Reporting-age policy shared by external HA measurements and diagnostics."""

from datetime import UTC, datetime
import math
from typing import Any

# Solcast free plans refresh four times a day (#103); one cycle may be
# almost twelve hours old before the next fetch lands.
DEFAULT_FORECAST_MAX_AGE = 43200


def measurement_max_age(value: Any, *, event_based: bool = False) -> float:
    """Convert a stored option, never an effective limit; zero opts event-based HA measurements in.

    Persisted infinity is invalid. Only this conversion may produce an
    unlimited effective limit; native battery inputs stay bounded.
    """
    if isinstance(value, bool):
        return -math.inf
    try:
        age = float(value)
    except (TypeError, ValueError, OverflowError):
        return -math.inf
    if not math.isfinite(age) or age < 0:
        return -math.inf
    return (math.inf if event_based else 900.0) if age == 0 else age


def reported_at(state: Any) -> Any:
    """Last report of a state; an unchanged value re-reported by its source is still fresh.

    HA keeps ``last_updated`` when a source writes an identical state and
    attributes (e.g. a refetched, unchanged Solcast forecast) but advances
    ``last_reported``. Every age check of external sources uses this.
    """
    return getattr(state, "last_reported", None) or getattr(state, "last_updated", None)


def reported_recently(state: Any, now: datetime, max_age: float) -> bool:
    """An old report is not proof of failure for event-based HA sources."""
    reported = reported_at(state)
    if not isinstance(reported, datetime) or reported.utcoffset() is None:
        return False
    try:
        age = (now - reported).total_seconds()
    except (TypeError, ValueError, OverflowError):
        return False
    return -60 <= age <= max_age


def house_consumption_max_age(options: Any) -> float:
    """Smoothed house sources may stay unchanged longer; unset inherits the general limit."""
    value = options.get("house_consumption_max_age")
    if value is None:
        value = options.get("source_max_age", 900)
    return measurement_max_age(value, event_based=True)


# Fetch time of a forecast that failed to parse: older than any max age, so
# every forecast age check fails closed instead of trusting the entity report.
_NEVER_POLLED = datetime(1970, 1, 1, tzinfo=UTC)


def forecast_polled_at(state: Any) -> datetime | None:
    """Fetch time from an optional "last forecast fetch" entity (#264).

    Accepts a timestamp sensor (ISO string with offset, e.g. Solcast
    ``api_last_polled``) or an ``input_datetime`` with date and time (its
    ``timestamp`` attribute). ``None`` when the state is missing or unusable.
    """
    if state is None or getattr(state, "state", None) in (None, "", "unknown", "unavailable"):
        return None
    attributes = getattr(state, "attributes", {}) or {}
    if attributes.get("has_date") is True and attributes.get("has_time") is True:
        stamp = attributes.get("timestamp")
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or not math.isfinite(stamp):
            return None
        try:
            return datetime.fromtimestamp(stamp, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    try:
        value = datetime.fromisoformat(str(state.state))
    except ValueError:
        return None
    return value.astimezone(UTC) if value.utcoffset() is not None else None


class _PolledState:
    """A forecast state whose report time is capped by the fetch time."""

    __slots__ = ("_state", "last_reported")

    def __init__(self, state: Any, polled: datetime | None) -> None:
        self._state = state
        reported = reported_at(state)
        polled = polled or _NEVER_POLLED
        self.last_reported = (min(reported, polled) if isinstance(reported, datetime)
                              and reported.utcoffset() is not None else polled)

    @property
    def last_updated(self) -> Any:
        return self.last_reported

    def __getattr__(self, name: str) -> Any:
        return getattr(self._state, name)


class ForecastPollStates:
    """``hass.states`` view: forecast entities age with their last fetch (#264).

    Home Assistant refreshes ``last_reported`` whenever a forecast integration
    rewrites its sensors, also from a cached, hours-old fetch (Solcast at the
    date change). With a configured fetch-time entity every forecast entity
    reports at most as recently as that fetch; a missing or invalid fetch time
    makes the forecast stale (fail closed). Other entities pass through.
    """

    def __init__(self, states: Any, forecast_entities: Any, polled_entity: str | None) -> None:
        self._states = states
        self._forecast = frozenset(entity for entity in forecast_entities if isinstance(entity, str) and entity)
        self._polled_entity = polled_entity or None

    def get(self, entity_id: str) -> Any:
        state = self._states.get(entity_id)
        if state is None or self._polled_entity is None or entity_id not in self._forecast:
            return state
        return _PolledState(state, forecast_polled_at(self._states.get(self._polled_entity)))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._states, name)
