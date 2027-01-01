import json
from datetime import date, datetime

import pytest

from app.routes.training_plans import _athlete_today, _plan_weeks, _race_place, _running_plan_view, _short_role
from core.analytics.execution import daily_run_miles
from core.storage import repository
from core.storage.db import connect
from core.storage.models import Activity, TrainingPlan

RACE = date(2026, 10, 11)


def _plan_data():
    """Four weeks, Mon/Thu rest: Foundation (1-2), Peak (3), Taper/race (4)."""
    return {
        "plan_type": "running",
        "race": "Rome Marathon 2026",
        "goal": "sub-4:00:00",
        "rest_days": ["Mon", "Thu"],
        "weekly_rhythm": {
            "Tue": "Easy run",
            "Wed": "Workout (phase-dependent: strides -> tempo)",
            "Sat": "Short shakeout; medium-long during Peak phase",
            "Sun": "Long run",
        },
        "phases": [
            {"phase": 1, "name": "Base Building", "subphases": [{"name": "Foundation", "weeks": "1-2"}]},
            {"phase": 2, "name": "Specific", "subphases": [{"name": "Peak", "weeks": "3"}, {"name": "Taper", "weeks": "4"}]},
        ],
        "weekly_schedule": [
            {"week": 1, "phase": "Foundation", "start_date": "2026-09-14", "tue": 3, "wed": 3, "sun": 6, "total": 12,
             "actual": {"total": 9.5, "verdict": "behind", "note": "Ran Thursday", "days": {"tue": 3.5, "thu": 6}}},
            {"week": 2, "phase": "Foundation", "start_date": "2026-09-21", "tue": 4, "wed": 4, "sun": 8, "total": 16, "flag": "cutback"},
            {"week": 3, "phase": "Peak", "start_date": "2026-09-28", "tue": 5, "wed": 5, "sat_note": "Optional 1.5mi shakeout", "sun": 10, "total": 20},
            {"week": 4, "phase": "Taper", "start_date": "2026-10-05", "tue": 2, "sun": 26.2, "sun_note": "RACE DAY", "total_training": 2, "flag": "race"},
        ],
    }


def _weeks(today, runs=None, data=None):
    return _plan_weeks(data or _plan_data(), today, RACE, runs or {})


def _day(week, name):
    return next(d for d in week["days"] if d["day"] == name)


def test_reviewed_week_compares_each_day_with_the_plan():
    week = _weeks(date(2026, 9, 30))[0]

    assert (_day(week, "Tue")["main"], _day(week, "Tue")["sub"]) == ("3.5", "of 3")
    assert (_day(week, "Wed")["main"], _day(week, "Wed")["sub"]) == ("Missed", "3 mi")
    assert (_day(week, "Thu")["main"], _day(week, "Thu")["sub"]) == ("6.0", "extra")
    assert _day(week, "Thu")["role"] == "Unplanned run"
    assert _day(week, "Mon")["main"] == "Rest"
    assert week["total_label"] == "9.5 / 12 mi"
    assert (week["status"], week["tone"]) == ("Behind", "warn")
    assert week["dates_label"] == "Sep 14 – 20"


def test_current_week_fills_from_synced_runs_and_only_past_days_are_missed():
    weeks = _weeks(date(2026, 9, 30), {date(2026, 9, 28): 2.0, date(2026, 10, 1): 0.0})
    week = weeks[2]

    assert week["is_current"] and week["status"] == "This week"
    assert _day(week, "Mon")["sub"] == "extra"
    assert _day(week, "Tue")["main"] == "Missed"
    # Today has not happened yet, so it is still just planned.
    assert (_day(week, "Wed")["label"], _day(week, "Wed")["main"], _day(week, "Wed")["sub"]) == ("Today", "5", "mi")
    assert _day(week, "Sun")["main"] == "10"
    assert week["total_label"] == "2 / 20 mi"


def test_nothing_is_missed_when_no_runs_have_ever_synced():
    week = _weeks(date(2026, 10, 2))[2]

    assert [d["main"] for d in week["days"]] == ["Rest", "5", "5", "Rest", "—", "Optional", "10"]
    assert week["total_label"] == "20 mi"


def test_unreviewed_past_week_uses_synced_runs_and_asks_for_a_review():
    week = _weeks(date(2026, 9, 30), {date(2026, 9, 22): 4.04})[1]

    assert week["total_label"] == "4 / 16 mi"
    assert week["status"] == "To review"
    assert _day(week, "Sun")["main"] == "Missed"


def test_unreviewed_past_week_without_runs_is_not_called_missed():
    week = _weeks(date(2026, 9, 30), {date(2026, 9, 28): 2.0})[1]

    assert week["run_total"] is None
    assert _day(week, "Sun")["main"] == "8"


def test_zero_mile_review_marks_every_run_missed():
    data = _plan_data()
    data["weekly_schedule"][0]["actual"] = {"total": 0, "verdict": "caution"}

    week = _weeks(date(2026, 9, 30), data=data)[0]

    assert [_day(week, d)["main"] for d in ("Tue", "Wed", "Sun")] == ["Missed"] * 3
    assert week["total_label"] == "0 / 12 mi"


def test_review_without_a_day_breakdown_leaves_days_as_planned():
    data = _plan_data()
    data["weekly_schedule"][0]["actual"] = {"total": 11, "verdict": "on_track"}

    week = _weeks(date(2026, 9, 30), data=data)[0]

    assert _day(week, "Tue")["main"] == "3"
    assert week["total_label"] == "11 / 12 mi"


def test_optional_day_without_miles_is_neither_missed_nor_unplanned():
    assert _day(_weeks(date(2026, 10, 5), {date(2026, 9, 29): 5.0})[2], "Sat")["main"] == "Skipped"
    done = _day(_weeks(date(2026, 10, 5), {date(2026, 10, 3): 1.5})[2], "Sat")
    assert (done["main"], done["sub"], done["kind"]) == ("1.5", "optional", "done")


def test_race_week_keeps_training_total_and_marks_the_race():
    week = _weeks(date(2026, 9, 30))[3]

    assert week["total_label"] == "2 + race"
    assert week["status"] == "Race week"
    assert _day(week, "Sun")["is_race"] is True
    assert week["chart_planned"] == pytest.approx(28.2)


def test_rest_days_follow_a_schedule_change_only_from_its_start():
    data = _plan_data()
    data["rest_days"] = ["Mon", "Fri"]
    del data["weekly_schedule"][0]["actual"]
    data["schedule_changes"] = [{"effective_from": "2026-09-21", "rest_days": ["Mon", "Thu"]}]
    weeks = _weeks(date(2026, 9, 1), data=data)

    assert (_day(weeks[0], "Thu")["main"], _day(weeks[0], "Fri")["main"]) == ("—", "Rest")
    assert (_day(weeks[1], "Thu")["main"], _day(weeks[1], "Fri")["main"]) == ("Rest", "—")


def test_short_role_keeps_short_notes_and_cuts_long_ones_at_a_natural_break():
    long_note = "LTHR field test (replaces MP tempo): 1mi warm-up, 30min steady hard effort, cool-down to 5.5mi"

    assert _short_role("Long run, easy (HR <135)") == "Long run, easy (HR <135)"
    assert _short_role(long_note) == "LTHR field test"
    assert _short_role("word " * 30).endswith("…")


def test_long_workout_text_stays_available_in_the_week_details():
    data = _plan_data()
    note = "LTHR field test: 1mi warm-up, 30min steady hard effort, lap at 10min, cool-down to 5mi"
    data["weekly_schedule"][2]["wed_note"] = note
    week = _weeks(date(2026, 9, 1), data=data)[2]

    assert _day(week, "Wed")["role"] == "LTHR field test"
    assert week["details"] == [{"label": "Wed", "text": note}]


def test_role_falls_back_to_the_first_part_of_the_weekly_rhythm():
    week = _weeks(date(2026, 9, 1))[1]

    assert _day(week, "Tue")["role"] == "Easy run"
    assert _day(week, "Wed")["role"] == "Workout"


def _view(today, runs=None, unit="mi"):
    plan = TrainingPlan(
        id="p1", title="Rome Marathon 2026 Training Plan", goal_description="", start_date=date(2026, 9, 14),
        target_date=RACE, plan_json="{}", status="active", created_at=datetime(2026, 9, 1),
    )
    return _running_plan_view(_plan_data(), plan, today, unit, runs or {})


def test_view_opens_only_the_current_phase():
    view = _view(date(2026, 9, 30))

    assert [(p["name"], p["is_open"]) for p in view["phases"]] == [("Foundation", False), ("Peak", True), ("Taper", False)]
    assert view["phases"][0]["range_label"] == "Weeks 1–2, Sep 14 – 27"
    assert view["phases"][0]["total_label"] == "9.5 / 28 mi"
    assert [p["tone"] for p in view["phases"]] == ["base", "build", "finish"]


def test_view_counts_down_to_race_day():
    view = _view(date(2026, 9, 30))

    assert view["title"] == "Rome Marathon 2026"
    assert view["road_title"] == "Road to Rome"
    assert view["headline"] == {"lead": "Week 3 of 4", "phase": "Peak", "days_left": 11}
    assert view["countdown"]["weeks_left"] == 2
    assert view["stats"][-1] == {"label": "Biggest week", "value": "20 mi, week 3"}


def test_goal_pace_uses_the_plan_unit_like_the_rest_of_the_page():
    stats = {s["label"]: s["value"] for s in _view(date(2026, 9, 30), unit="km")["stats"]}

    assert stats["Goal pace"] == "9:09 / mi"


def test_countdown_label_moves_aside_when_race_day_is_close():
    assert _view(date(2026, 9, 15))["countdown"]["crowding"] == ""
    assert _view(date(2026, 9, 30))["countdown"]["crowding"] == "tight-phone"
    last = _view(date(2026, 10, 6))["countdown"]
    assert (last["crowding"], last["label"]) == ("tight", "Race week")


@pytest.mark.parametrize("today, lead", [(date(2026, 9, 1), "Starts Sep 14"), (date(2026, 11, 1), "Finished")])
def test_view_outside_the_plan_dates_has_no_current_week(today, lead):
    view = _view(today)

    assert view["current"] is None
    assert view["headline"]["lead"] == lead
    assert not any(p["is_open"] for p in view["phases"])


def test_race_place():
    assert _race_place("Rome Marathon 2027") == "Rome"
    assert _race_place("Brooklyn Half Marathon") == "Brooklyn"
    assert _race_place("Spring 10K") is None
    assert _race_place(None) is None


def _run(id_, start, local, miles, offset=-300, type_="running"):
    return Activity(
        id=f"garmin:{id_}", source="garmin", activity_id=id_, activity_name="Run", activity_type=type_, sport_type=type_,
        start_time=start, duration_seconds=1800, distance_meters=miles * 1609.344, calories=None, avg_hr=None, max_hr=None,
        avg_speed=None, max_speed=None, elevation_gain=None, elevation_loss=None, created_at=start,
        start_time_local=local, utc_offset_minutes=offset,
    )


def test_daily_run_miles_sums_by_local_day_and_ignores_other_sports(tmp_path):
    conn = connect(tmp_path / "t.db")
    repository.upsert_activities(conn, [
        _run("1", datetime(2026, 9, 30, 1), datetime(2026, 9, 29, 20), 3.0),  # evening run: UTC says the 30th
        _run("2", datetime(2026, 9, 29, 12), datetime(2026, 9, 29, 7), 2.0),
        _run("3", datetime(2026, 9, 29, 15), datetime(2026, 9, 29, 10), 9.0, type_="cycling"),
    ])

    assert daily_run_miles(conn, date(2026, 9, 28), date(2026, 10, 4)) == {date(2026, 9, 29): pytest.approx(5.0)}


def test_athlete_today_uses_the_latest_known_utc_offset(tmp_path):
    conn = connect(tmp_path / "t.db")
    now = datetime(2026, 10, 1, 2)  # 9pm the evening before at UTC-5
    assert _athlete_today(conn, now) == date.today()

    repository.upsert_activities(conn, [_run("1", datetime(2026, 9, 29, 12), datetime(2026, 9, 29, 7), 2.0)])
    assert _athlete_today(conn, now) == date(2026, 9, 30)


def test_page_renders_the_running_plan(app, client, monkeypatch):
    from app.db import ensure_app_schema

    monkeypatch.setattr("app.routes.training_plans._athlete_today", lambda conn, now=None: date(2026, 9, 30))
    client.post("/onboarding/admin", data={"username": "athlete", "password": "hunter2hunter2"})
    conn = connect(app.state.db_path)
    ensure_app_schema(conn)
    repository.save_training_plan(conn, TrainingPlan(
        id="p1", title="Rome Marathon 2026", goal_description="Goal text", start_date=date(2026, 9, 14), target_date=RACE,
        plan_json=json.dumps(_plan_data()), status="active", created_at=datetime(2026, 9, 1),
    ))
    repository.upsert_activities(conn, [_run("1", datetime(2026, 9, 29, 12), datetime(2026, 9, 29, 7), 5.0)])
    conn.close()

    html = client.get("/training-plans").text

    assert "This week" in html and "Road to Rome" in html
    assert "2 wk to race day" in html
    assert html.count('<details class="run-card run-phase') == 3
    assert html.count('<details class="run-card run-phase" open') == 1
    assert "5.0" in html and "of 5" in html
    assert 'action="/training-plans/p1/delete"' in html
