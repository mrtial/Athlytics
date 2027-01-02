from datetime import date, datetime, timedelta

import pytest

from app.dashboard_metrics import build_dashboard_metrics, resolve_pins
from app.db import ensure_app_schema
from app.settings import get_dashboard_pins, set_dashboard_pins
from core.storage import repository
from core.storage.db import connect
from core.storage.models import Activity, MetricReading

AS_OF = date(2026, 6, 30)


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "test.db")
    ensure_app_schema(c)
    yield c
    c.close()


def _seed(conn, metric_type, values, unit="x", end=AS_OF):
    """One reading a day; the last value lands on `end`. None skips the day."""
    start = end - timedelta(days=len(values) - 1)
    repository.upsert_readings(conn, [
        MetricReading("garmin", metric_type, datetime.combine(start + timedelta(days=i), datetime.min.time()), v, unit)
        for i, v in enumerate(values) if v is not None
    ])


def _one(conn, metric_type, unit="km"):
    (metric,) = build_dashboard_metrics(conn, [metric_type], unit=unit, as_of=AS_OF)["metrics"]
    return metric


def test_average_metric_plots_the_seven_day_average_that_the_big_number_shows(conn):
    _seed(conn, "resting_hr", [50.0] * 60 + [43, 44, 45, 46, 47, 48, 49])
    metric = _one(conn, "resting_hr")
    assert metric["kind"] == "average"
    assert len(metric["series"]) == 365
    assert metric["value"] == metric["series"][-1] == 46
    assert metric["series"][0] is None


def test_normal_range_excludes_the_week_being_judged(conn):
    _seed(conn, "hrv", [58.0, 62.0] * 30 + [40.0] * 7)
    metric = _one(conn, "hrv")
    assert 57 < metric["low"] < 59
    assert 61 < metric["high"] < 63
    assert metric["status"] == "below"
    assert metric["alert"] is True


def test_value_inside_the_range_is_normal(conn):
    _seed(conn, "hrv", [58.0, 62.0] * 30 + [60.0] * 7)
    metric = _one(conn, "hrv")
    assert metric["status"] == "normal"
    assert metric["alert"] is False


@pytest.mark.parametrize("week, status, good", [(50.0, "below", True), (70.0, "above", False), (60.0, "normal", False)])
def test_a_low_resting_hr_is_surfaced_as_good_news(conn, week, status, good):
    _seed(conn, "resting_hr", [58.0, 62.0] * 30 + [week] * 7)
    metric = _one(conn, "resting_hr")
    assert (metric["status"], metric["good"]) == (status, good)
    assert metric["alert"] is (status != "normal")


def test_only_recovery_metrics_raise_alerts(conn):
    _seed(conn, "steps", [9000.0, 11000.0] * 30 + [20000.0] * 7)
    metric = _one(conn, "steps")
    assert metric["status"] == "above"
    assert metric["alert"] is False


def test_no_range_until_there_is_enough_history(conn):
    _seed(conn, "hrv", [58.0, 62.0] * 4)
    metric = _one(conn, "hrv")
    assert metric["low"] is None
    assert metric["status"] == "learning"
    assert metric["alert"] is False


def test_stale_metric_says_when_it_was_last_read_and_never_alerts(conn):
    _seed(conn, "hrv", [58.0, 62.0] * 30 + [40.0] * 7, end=AS_OF - timedelta(days=20))
    metric = _one(conn, "hrv")
    assert metric["status"] == "stale"
    assert metric["last_reading"] == "2026-06-10"
    assert metric["value"] is not None
    assert metric["alert"] is False


def test_provider_no_data_markers_are_ignored(conn):
    _seed(conn, "stress", [30.0] * 6 + [-1.0])
    assert _one(conn, "stress")["value"] == 30
    _seed(conn, "sleep_score", [80.0] * 6 + [0.0])
    assert _one(conn, "sleep_score")["value"] == 80


def test_several_readings_in_a_day_are_averaged_before_the_week_is(conn):
    repository.upsert_readings(conn, [
        MetricReading("garmin", "body_battery", datetime(2026, 6, 29, 8), 20.0, "percent"),
        MetricReading("garmin", "body_battery", datetime(2026, 6, 29, 9), 40.0, "percent"),
        MetricReading("garmin", "body_battery", datetime(2026, 6, 30, 8), 60.0, "percent"),
    ])
    assert _one(conn, "body_battery")["value"] == 45


def test_occasional_metric_shows_its_latest_reading(conn):
    _seed(conn, "weight", [72.0] + [None] * 30 + [70.0] + [None] * 20)
    metric = _one(conn, "weight")
    assert metric["kind"] == "reading"
    assert metric["value"] == 70
    assert metric["last_reading"] == "2026-06-10"
    assert metric["series"][-1] is None


def test_race_prediction_has_no_normal_range(conn):
    _seed(conn, "race_predictor_5k", [1400.0, 1410.0] * 40)
    metric = _one(conn, "race_predictor_5k")
    assert metric["group"] == "race"
    assert metric["low"] is None
    assert metric["status"] == "latest"


def test_distance_is_a_weekly_total_in_the_athletes_unit(conn):
    _seed(conn, "activity_distance", [10.0] * 67)
    metric = _one(conn, "activity_distance", unit="mi")
    assert metric["kind"] == "total"
    assert metric["unit"] == "mi"
    assert metric["value"] == pytest.approx(43.5, abs=0.01)
    assert metric["usual"] == pytest.approx(43.5, abs=0.01)
    assert _one(conn, "activity_distance", unit="km")["value"] == pytest.approx(70)


def test_rest_days_count_as_zero_in_the_usual_week(conn):
    _seed(conn, "activity_distance", [10.0, None] * 33 + [10.0])
    metric = _one(conn, "activity_distance")
    assert metric["series"][-2] == 0
    assert metric["usual"] == pytest.approx(35, abs=1)


def test_usual_week_needs_four_weeks_of_history(conn):
    _seed(conn, "activity_distance", [10.0] * 20)
    assert _one(conn, "activity_distance")["usual"] is None


def _run(start, local, source="garmin"):
    return Activity(
        id=f"{source}:1", source=source, activity_id="1", activity_name="Evening run", activity_type="running",
        sport_type="running", start_time=start, duration_seconds=1800.0, distance_meters=5000.0, calories=None,
        avg_hr=None, max_hr=None, avg_speed=None, max_speed=None, elevation_gain=None, elevation_loss=None,
        created_at=start, start_time_local=local,
    )


def test_evening_run_counts_on_the_athletes_local_day(conn):
    start = datetime(2026, 7, 1, 0, 30)  # 8:30 PM on June 30 in New York
    repository.upsert_activities(conn, [_run(start, datetime(2026, 6, 30, 20, 30))])
    repository.upsert_readings(conn, [MetricReading("garmin", "activity_distance", start, 5.0, "km")])
    metric = _one(conn, "activity_distance")
    assert metric["series"][-1] == 5
    assert metric["value"] == 5


def test_metrics_without_readings_are_listed_by_name_only(conn):
    result = build_dashboard_metrics(conn, ["hrv", "spo2"], as_of=AS_OF)
    assert result["metrics"] == []
    assert result["empty"] == [
        {"id": "hrv", "name": "HRV", "group": "recovery"},
        {"id": "spo2", "name": "Blood oxygen", "group": "recovery"},
    ]


def test_every_dashboard_metric_has_a_definition():
    from app.dashboard_metrics import METRICS
    from app.settings import PERSONA_METRIC_TYPES

    assert {m for types in PERSONA_METRIC_TYPES.values() for m in types} <= set(METRICS)


def test_default_pins_prefer_the_core_six_and_skip_race_predictions():
    full = ["hrv", "resting_hr", "vo2max", "body_battery", "sleep_score", "training_load",
            "activity_distance", "race_predictor_5k"]
    assert resolve_pins(None, full) == [
        "resting_hr", "sleep_score", "training_load", "activity_distance", "vo2max", "body_battery",
    ]
    assert resolve_pins(None, ["weight", "steps", "race_predictor_5k"]) == ["weight", "steps"]


def test_saved_pins_keep_their_order_and_drop_unavailable_metrics():
    assert resolve_pins(["weight", "gone", "hrv"], ["hrv", "weight"]) == ["weight", "hrv"]
    assert resolve_pins([], ["hrv"]) == []


def test_pins_round_trip_and_reject_unknown_metrics(conn):
    assert get_dashboard_pins(conn) is None
    set_dashboard_pins(conn, ["hrv", "weight", "hrv"])
    assert get_dashboard_pins(conn) == ["hrv", "weight"]
    set_dashboard_pins(conn, [])
    assert get_dashboard_pins(conn) == []
    with pytest.raises(ValueError):
        set_dashboard_pins(conn, ["not_a_metric"])
    with pytest.raises(ValueError):
        set_dashboard_pins(conn, ["race_predictor_5k"])


def _login(app, client):
    client.post("/onboarding/admin", data={"username": "athlete", "password": "hunter2hunter2"})
    client.post("/onboarding/profile", data={"athlete_name": "Athlete Name", "athlete_dob": "1995-06-15"})
    client.post("/onboarding/persona", data={"persona": "full_overview"})
    client.post("/onboarding/theme", data={"theme": "light"})
    app.state.credential_store.save({"email": "a@example.com", "password": "x"})


def test_dashboard_metrics_api_requires_login(client):
    assert client.get("/api/dashboard-metrics").status_code == 401


def test_dashboard_metrics_api_uses_the_browsers_date(app, client):
    _login(app, client)
    body = client.get("/api/dashboard-metrics?as_of=2026-06-30").json()
    assert body["as_of"] == "2026-06-30"
    assert set(body) == {"as_of", "metrics", "empty", "pins"}


def test_saving_pins_over_http(app, client):
    assert client.post("/settings/dashboard-pins", data={"pins": "hrv"}, follow_redirects=False).status_code == 303
    _login(app, client)
    assert client.post("/settings/dashboard-pins", data={"pins": "hrv,weight"}).status_code == 204
    conn = connect(app.state.db_path)
    assert get_dashboard_pins(conn) == ["hrv", "weight"]
    conn.close()
    assert client.post("/settings/dashboard-pins", data={"pins": ""}).status_code == 204
    assert client.post("/settings/dashboard-pins", data={"pins": "nope"}).status_code == 400
