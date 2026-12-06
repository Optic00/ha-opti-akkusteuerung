"""Optional fetch-time entity caps the age of forecast sources (#264)."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from custom_components.opti_akku.planner_shadow import pv_forecast_hourly
from custom_components.opti_akku.source_quality import (
    ForecastPollStates,
    forecast_polled_at,
    reported_recently,
)

NOW = datetime(2026, 12, 6, 10, 10, tzinfo=UTC)


def state(value, *, reported=NOW, **attributes):
    return SimpleNamespace(state=value, attributes=attributes, last_reported=reported, last_updated=reported)


def forecast(reported=NOW):
    rows = [{"period_start": (NOW.replace(minute=0) + timedelta(minutes=30 * i)).isoformat(),
             "pv_estimate10": 1.0, "pv_estimate": 2.0} for i in range(8)]
    return state("12.3", reported=reported, detailedForecast=rows, unit_of_measurement="kWh")


class States(dict):
    def get(self, entity_id, default=None):
        return super().get(entity_id, default)


def view(polled):
    states = States({"sensor.solcast_today": forecast(), "sensor.other": state("1")})
    if polled is not None:
        states["sensor.solcast_polled"] = polled
    return ForecastPollStates(states, ("sensor.solcast_today", None), "sensor.solcast_polled",
                              lambda: NOW)


def test_timestamp_sensor_and_input_datetime_are_parsed():
    assert forecast_polled_at(state("2026-12-06T09:00:00+00:00")) == NOW.replace(hour=9, minute=0)
    stamp = NOW.replace(hour=8, minute=0).timestamp()
    assert forecast_polled_at(state("2026-12-06 09:00:00", has_date=True, has_time=True,
                                    timestamp=stamp)) == NOW.replace(hour=8, minute=0)
    for bad in (None, state("unknown"), state("gestern"), state("2026-12-06T09:00:00"),
                state("x", has_date=True, has_time=True, timestamp=True)):
        assert forecast_polled_at(bad) is None


def test_fresh_report_from_cached_fetch_is_stale():
    # Solcast rewrote the sensor now, but the last fetch is 13 hours old.
    polled = state((NOW - timedelta(hours=13)).isoformat())
    states = view(polled)
    assert not reported_recently(states.get("sensor.solcast_today"), NOW, 43200)
    status, _hours = pv_forecast_hourly([states.get("sensor.solcast_today")], NOW, max_age=43200)
    assert status == "stale"


def test_recent_fetch_keeps_the_forecast_ready():
    states = view(state((NOW - timedelta(hours=1)).isoformat()))
    status, hours = pv_forecast_hourly([states.get("sensor.solcast_today")], NOW, max_age=43200)
    assert status == "ready" and hours
    # The forecast still reads its own values and attributes.
    assert states.get("sensor.solcast_today").state == "12.3"


def test_missing_or_invalid_fetch_time_fails_closed():
    for polled in (None, state("unavailable"), state("kaputt")):
        states = view(polled)
        status, _hours = pv_forecast_hourly([states.get("sensor.solcast_today")], NOW, max_age=43200)
        assert status == "stale"


def test_other_entities_and_unconfigured_view_pass_through():
    states = view(state((NOW - timedelta(hours=13)).isoformat()))
    other = states.get("sensor.other")
    assert reported_recently(other, NOW, 60)
    plain = ForecastPollStates(States({"sensor.solcast_today": forecast()}), ("sensor.solcast_today",), None)
    assert plain.get("sensor.solcast_today").last_reported == NOW


def test_older_entity_report_is_kept():
    # A fetch after the last sensor write does not make the forecast fresher.
    states = States({"sensor.solcast_today": forecast(reported=NOW - timedelta(hours=14)),
                     "sensor.solcast_polled": state(NOW.isoformat())})
    polled_view = ForecastPollStates(states, ("sensor.solcast_today",), "sensor.solcast_polled",
                                     lambda: NOW)
    assert polled_view.get("sensor.solcast_today").last_reported == NOW - timedelta(hours=14)


def test_future_fetch_time_does_not_lift_the_cap():
    # A broken clock must not make a cached forecast look fresh (#264 review).
    states = view(state((NOW + timedelta(hours=2)).isoformat()))
    status, _hours = pv_forecast_hourly([states.get("sensor.solcast_today")], NOW, max_age=43200)
    assert status == "stale"
    # Within the usual clock tolerance a fetch counts.
    near = view(state((NOW + timedelta(seconds=30)).isoformat()))
    assert near.get("sensor.solcast_today").last_reported == NOW


def test_overflowing_fetch_time_is_unusable():
    assert forecast_polled_at(state("0001-01-01T00:00:00+01:00")) is None
    states = view(state("0001-01-01T00:00:00+01:00"))
    status, _hours = pv_forecast_hourly([states.get("sensor.solcast_today")], NOW, max_age=43200)
    assert status == "stale"


def test_last_updated_keeps_the_older_real_change():
    changed = NOW - timedelta(hours=20)
    today = SimpleNamespace(state="12.3", attributes={}, last_reported=NOW, last_updated=changed)
    states = States({"sensor.solcast_today": today,
                     "sensor.solcast_polled": state((NOW - timedelta(hours=1)).isoformat())})
    polled_view = ForecastPollStates(states, ("sensor.solcast_today",), "sensor.solcast_polled",
                                     lambda: NOW)
    capped = polled_view.get("sensor.solcast_today")
    assert capped.last_reported == NOW - timedelta(hours=1)
    assert capped.last_updated == changed
