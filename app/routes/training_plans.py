import json
import re
from datetime import date, datetime, timedelta, timezone
from itertools import groupby

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from app.dependencies import is_password_protected, require_admin_page
from app.settings import DEFAULT_SKIN, get_athlete_age, get_athlete_name, get_persona, get_skin, get_theme, get_unit
from core.analytics.execution import METERS_PER_MILE, daily_run_miles
from core.storage import repository
from core.storage.models import TrainingPlan

router = APIRouter()

_OPERATOR_SYMBOLS = {"gte": "≥", "lte": "≤", "eq": "="}
_WINDOW_LABELS = {
    "daily": "per day",
    "weekly_sum": "per week",
    "weekly_avg": "weekly avg",
    "by_date": "by target date",
}
_DAY_ORDER = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
_FLAG_LABELS = {
    "cutback": "Cutback",
    "key": "Key week",
    "taper": "Taper",
    "race": "Race week",
    "transition": "Transition",
    "travel": "Travel",
}
_VERDICTS = {
    "on_track": ("On track", ""),
    "ahead": ("Ahead", "ok"),
    "behind": ("Behind", "warn"),
    "caution": ("Caution", "bad"),
}
_MAX_ROLE_LENGTH = 52
_MARATHON_MILES = 26.2188
_MARATHON_KM = 42.195


def _operator_symbol(operator: str) -> str:
    return _OPERATOR_SYMBOLS.get(operator, operator)


def _window_label(window: str) -> str:
    return _WINDOW_LABELS.get(window, window.replace("_", " "))


def _format_target_value(metric_type: str, value: float, unit: str) -> str:
    if metric_type.startswith("race_predictor"):
        total = int(value)
        hours, minutes, seconds = total // 3600, (total % 3600) // 60, total % 60
        return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"
    if metric_type == "activity_distance":
        return f"{value * 0.621371:.1f} mi" if unit == "mi" else f"{value:.1f} km"
    return f"{value:g}"


def _parse_plan_data(plan_json: str) -> dict | None:
    try:
        data = json.loads(plan_json)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _goal_pace_label(goal: str | None, unit: str) -> str | None:
    """'sub-4:00:00' -> '9:09 / mi' -- the goal marathon finish time divided
    by the marathon distance, matching the "Goal pace" stat. Returns None
    when goal isn't a recognizable "sub-H:MM:SS" time (nothing to divide).
    """
    if not goal:
        return None
    match = re.search(r"(\d+):(\d{2}):(\d{2})", goal)
    if not match:
        return None
    hours, minutes, seconds = (int(g) for g in match.groups())
    total_seconds = hours * 3600 + minutes * 60 + seconds
    distance = _MARATHON_MILES if unit == "mi" else _MARATHON_KM
    pace_seconds = total_seconds / distance
    pace_minutes, pace_remainder = divmod(round(pace_seconds), 60)
    unit_label = "mi" if unit == "mi" else "km"
    return f"{pace_minutes}:{pace_remainder:02d} / {unit_label}"


def _stat_row(plan_data: dict, plan_target_date: date, plan_start_date: date, unit: str) -> list[dict]:
    baseline = plan_data.get("baseline") or {}
    stats = [
        {"label": "Race day", "value": plan_target_date.strftime("%b %d, %Y")},
        {"label": "Start date", "value": plan_start_date.strftime("%b %d, %Y")},
        {"label": "Duration", "value": f"{plan_data.get('total_weeks', '—')} weeks"},
        {"label": "Training days", "value": f"{plan_data.get('training_days_per_week', '—')} / week"},
    ]
    if baseline.get("marathon_predictor_hms"):
        stats.append({"label": "Current predictor", "value": baseline["marathon_predictor_hms"]})
    goal_pace = _goal_pace_label(plan_data.get("goal"), unit)
    if goal_pace:
        stats.append({"label": "Goal pace", "value": goal_pace, "accent": True})
    return stats


def _effective_schedule(plan_data: dict, on: date | None) -> tuple[set[str], dict]:
    """Rest days and weekly rhythm in force on `on`.

    The plan-level `rest_days`/`weekly_rhythm` describe the original schedule.
    Each `schedule_changes` entry (`effective_from` ISO date, plus optional
    `rest_days` / `weekly_rhythm`) overrides them from that date forward, so a
    mid-plan change never rewrites how earlier weeks render.
    """
    rest_days = set(plan_data.get("rest_days") or [])
    rhythm = plan_data.get("weekly_rhythm") or {}
    if on is None:
        return rest_days, rhythm
    changes = sorted(plan_data.get("schedule_changes") or [], key=lambda c: c.get("effective_from") or "")
    for change in changes:
        effective_from = change.get("effective_from")
        if not effective_from or date.fromisoformat(effective_from) > on:
            continue
        if "rest_days" in change:
            rest_days = set(change["rest_days"] or [])
        if "weekly_rhythm" in change:
            rhythm = change["weekly_rhythm"] or {}
    return rest_days, rhythm


def _weekly_rhythm(plan_data: dict, today: date | None = None) -> list[dict]:
    rest_days, rhythm = _effective_schedule(plan_data, today or date.today())
    rows = []
    for day in _DAY_ORDER:
        role = rhythm.get(day)
        if role is None:
            continue
        rows.append(
            {
                "day": day,
                "role": role,
                "is_rest": day in rest_days,
                "is_long": "long run" in role.lower(),
            }
        )
    return rows


def _week_date_range_label(start_iso: str) -> str:
    start = date.fromisoformat(start_iso)
    end = start + timedelta(days=6)
    return f"{start:%b %d} – {end:%b %d}"


def _strength_stat_row(plan_data: dict, plan_target_date: date, plan_start_date: date) -> list[dict]:
    baseline = plan_data.get("baseline") or {}
    stats = [
        {"label": "Target date", "value": plan_target_date.strftime("%b %d, %Y")},
        {"label": "Start date", "value": plan_start_date.strftime("%b %d, %Y")},
        {"label": "Duration", "value": f"{plan_data.get('total_weeks', '—')} weeks"},
    ]
    # Session count is only meaningful when this plan prescribes specific
    # sessions -- a goal-only plan (e.g. "follow Tonal's own program, just
    # track the score") has no session count to report.
    sessions = plan_data.get("sessions") or {}
    if sessions:
        stats.append({"label": "Sessions / week", "value": f"{len(sessions)} / week"})
    if baseline.get("tonal_strength_score") is not None:
        stats.append({"label": "Baseline score", "value": str(baseline["tonal_strength_score"]), "accent": True})
    return stats


def _session_table(plan_data: dict) -> dict:
    """Strength-plan counterpart to `_week_table` -- one row per named
    session (e.g. "Upper A") instead of one row per week, since a strength
    plan's meaningful unit is session -> movements -> sets/reps, not a
    single daily mileage number."""
    day_index = {day: i for i, day in enumerate(_DAY_ORDER)}
    sessions = plan_data.get("sessions") or {}
    rows = []
    for name, session in sessions.items():
        movements = session.get("movements") or []
        set_count = sum(m.get("sets") or 0 for m in movements if isinstance(m.get("sets"), (int, float)))
        rows.append(
            {
                "name": name,
                "day": session.get("day"),
                "focus": session.get("focus"),
                "movements": [
                    {"name": m.get("name"), "sets": m.get("sets"), "reps": m.get("reps")}
                    for m in movements
                ],
                "set_count": set_count,
            }
        )
    rows.sort(key=lambda row: day_index.get(row["day"], len(_DAY_ORDER)))
    return {"rows": rows}


def _actual_log_table(plan_data: dict) -> dict:
    """Actual-only log for a strength plan that doesn't prescribe specific
    sessions (e.g. the athlete follows Tonal's own guided program) -- just
    what got done each week, with no plan-vs-actual comparison since there's
    no plan to compare against. Written by the tonal-weekly-checkin skill.
    Most recent week first."""
    entries = plan_data.get("actual_log") or []
    rows = []
    for entry in sorted(entries, key=lambda e: e.get("week_start", ""), reverse=True):
        week_start = entry.get("week_start")
        workouts = entry.get("workouts") or []
        rows.append(
            {
                "week_label": _week_date_range_label(week_start) if week_start else "",
                "session_count": len(workouts),
                "total_volume_lbs": sum(w.get("volume_lbs") or 0 for w in workouts),
                "workouts": [
                    {
                        "date": w.get("date"),
                        "title": w.get("title"),
                        "duration_min": w.get("duration_min"),
                        "volume_lbs": w.get("volume_lbs"),
                        "sets": w.get("sets"),
                        "movements": w.get("movements") or [],
                    }
                    for w in (entry.get("workouts") or [])
                ],
                "strength_score": entry.get("strength_score"),
                "note": entry.get("note"),
            }
        )
    return {"rows": rows}


def _phase_tones(plan_data: dict) -> dict[str, str]:
    """Colour step per subphase name: every base-building subphase shares one,
    later ones deepen, and the taper takes the race-day colour."""
    tones = {}
    specific_count = 0
    for phase in plan_data.get("phases") or []:
        for sub in phase.get("subphases") or []:
            name = sub.get("name") or ""
            if name.lower() == "taper":
                tones[name] = "finish"
            elif phase.get("phase") == 1:
                tones[name] = "base"
            else:
                tones[name] = "build" if specific_count == 0 else "peak"
                specific_count += 1
    return tones


def _short_date(day: date) -> str:
    return f"{day:%b} {day.day}"


def _short_range(start: date, end: date) -> str:
    return f"{_short_date(start)} – {end.day if start.month == end.month else _short_date(end)}"


def _short_role(text: str | None) -> str:
    """A workout note trimmed to fit a day cell, cut at a natural break."""
    text = (text or "").strip()
    if len(text) <= _MAX_ROLE_LENGTH:
        return text
    head = re.split(r"[:;]| \(", text, maxsplit=1)[0].strip()
    if len(head) <= _MAX_ROLE_LENGTH:
        return head
    return head[:_MAX_ROLE_LENGTH].rsplit(" ", 1)[0] + "…"


def _race_place(race: str | None) -> str | None:
    """'Rome Marathon 2027' -> 'Rome', or None when the name has no such place."""
    match = re.match(r"(.+?)\s+(?:half\s+)?marathon\b", race or "", re.IGNORECASE)
    return match.group(1) if match else None


def _athlete_today(conn, now_utc: datetime | None = None) -> date:
    """Today where the athlete is, from the UTC offset of their latest activity.

    The server usually runs in UTC, which is already tomorrow during a US
    evening. Falls back to the server's date when no activity has an offset.
    """
    for activity in repository.get_activities(conn, limit=20):
        if activity.utc_offset_minutes is not None:
            now_utc = now_utc or datetime.now(timezone.utc).replace(tzinfo=None)
            return (now_utc + timedelta(minutes=activity.utc_offset_minutes)).date()
    return date.today()


def _plan_day(
    name: str,
    day: date | None,
    planned: float | None,
    note: str | None,
    rhythm_role: str | None,
    is_rest: bool,
    ran: dict | None,
    is_over: bool,
    today: date,
    race_date: date,
    distance_unit: str,
) -> dict:
    """One day of a plan week: what was planned, what happened, and how to show it.

    `ran` maps day keys to distances, or is None when there is no record either
    way, in which case nothing is called missed.
    """
    done = (ran or {}).get(name.lower()) or 0
    is_optional = (note or "").lower().startswith("optional")
    role = _short_role(note) if note else re.split(r";| \(", rhythm_role or "", maxsplit=1)[0]
    if done and planned:
        kind, main, sub = "done", f"{done:.1f}", f"of {planned:g}"
    elif done and is_optional:
        kind, main, sub = "done", f"{done:.1f}", "optional"
    elif done:
        kind, main, sub, role = "extra", f"{done:.1f}", "extra", "Unplanned run"
    elif (planned or is_optional) and is_over and ran is not None:
        kind = "missed"
        main = "Skipped" if is_optional else "Missed"
        sub = f"{planned:g} {distance_unit}" if planned else ""
    elif planned:
        kind, main, sub = "planned", f"{planned:g}", distance_unit
    elif is_optional:
        kind, main, sub = "rest", "Optional", ""
    else:
        kind, main, sub, role = "rest", "Rest" if is_rest else "—", "", ""
    is_today = day == today
    return {
        "day": name,
        "label": "Today" if is_today else f"{name} {day.day}" if day else name,
        "role": role,
        "full_role": note if note and kind != "extra" else role,
        "main": main,
        "sub": sub,
        "kind": kind,
        "is_today": is_today,
        "is_race": bool(planned and day == race_date),
    }


def _week_status(week: dict, is_current: bool, is_past: bool, verdict: str | None) -> tuple[str | None, str]:
    """Label and colour for a week; what happened outranks what was planned."""
    flag = week.get("flag")
    if flag == "race":
        return _FLAG_LABELS[flag], "race"
    if is_current:
        return "This week", "now"
    if verdict in _VERDICTS:
        return _VERDICTS[verdict]
    if is_past and flag != "travel":
        return "To review", "strong"
    if flag == "taper":  # the phase heading already says it
        return None, ""
    return _FLAG_LABELS.get(flag), "bad" if flag == "key" else "strong"


def _plan_weeks(
    plan_data: dict, today: date, race_date: date, run_distances: dict[date, float]
) -> list[dict]:
    """Every scheduled week with its planned and actual distance per day.

    Weekly check-ins write an `actual` object onto a week after reviewing it
    (see the marathon-weekly-checkin skill). Until then, `run_distances` (synced
    runs by local day) fills in the current week and any unreviewed past week.
    """
    distance_unit = plan_data.get("unit") or "mi"
    weeks = []
    for week in plan_data.get("weekly_schedule") or []:
        start = date.fromisoformat(week["start_date"]) if week.get("start_date") else None
        dates = [start + timedelta(days=i) if start else None for i in range(7)]
        is_current = bool(start and dates[0] <= today <= dates[6])
        is_past = bool(start and dates[6] < today)
        rest_days, rhythm = _effective_schedule(plan_data, start)

        actual = week.get("actual") or {}
        synced = {name.lower(): run_distances[day] for name, day in zip(_DAY_ORDER, dates) if run_distances.get(day)}
        if synced and (is_current or (is_past and not actual)):
            ran, run_total = synced, sum(synced.values())
        elif actual:
            run_total = actual.get("total")
            ran = actual.get("days") if "days" in actual else ({} if run_total == 0 else None)
        elif is_current and run_distances:
            ran, run_total = {}, 0
        else:
            ran, run_total = None, None

        days = [
            _plan_day(
                name, day, week.get(name.lower()), week.get(f"{name.lower()}_note"), rhythm.get(name),
                is_rest=name in rest_days, ran=ran, is_over=(bool(actual) and not is_current) or bool(day and day < today),
                today=today, race_date=race_date, distance_unit=distance_unit,
            )
            for name, day in zip(_DAY_ORDER, dates)
        ]
        planned_total = week.get("total", week.get("total_training"))
        is_race_week = week.get("flag") == "race"
        planned_label = f"{planned_total:g}" if planned_total is not None else "—"
        ran_label = f"{round(run_total, 1):g} / " if run_total is not None else ""
        status, tone = _week_status(week, is_current, is_past, actual.get("verdict"))
        weeks.append(
            {
                "week": week.get("week"),
                "phase": week.get("phase"),
                "start": start,
                "end": dates[6],
                "dates_label": _short_range(start, dates[6]) if start else "",
                "days": days,
                "planned_total": planned_total or 0,
                "run_total": run_total,
                # The race itself is left out of the training total but belongs on the chart.
                "chart_planned": sum(week.get(name.lower()) or 0 for name in _DAY_ORDER) if is_race_week else planned_total or 0,
                "total_label": f"{ran_label}{planned_label} {'+ race' if is_race_week else distance_unit}",
                "status": status,
                "tone": tone,
                "is_current": is_current,
                "is_race_week": is_race_week,
                "note": actual.get("note"),
                "details": [
                    {"label": d["day"], "text": d["full_role"]} for d in days if d["full_role"] != d["role"]
                ],
            }
        )
    return weeks


def _plan_phases(weeks: list[dict], tones: dict[str, str], distance_unit: str) -> list[dict]:
    """Consecutive weeks of the same phase, grouped; only the current one starts open."""
    phases = []
    for name, group in groupby(weeks, key=lambda w: w["phase"]):
        members = list(group)
        first, last = members[0], members[-1]
        weeks_label = str(first["week"]) if first is last else f"{first['week']}–{last['week']}"
        run_totals = [w["run_total"] for w in members if w["run_total"] is not None]
        ran_label = f"{round(sum(run_totals), 1):g} / " if run_totals else ""
        dates_label = f", {_short_range(first['start'], last['end'])}" if first["start"] and last["end"] else ""
        phases.append(
            {
                "name": name or "Plan",
                "weeks": members,
                "week_count": len(members),
                "weeks_label": weeks_label,
                "range_label": f"Week{'' if first is last else 's'} {weeks_label}{dates_label}",
                "total_label": f"{ran_label}{sum(w['planned_total'] for w in members):g} {distance_unit}",
                "tone": tones.get(name, "base"),
                "is_open": any(w["is_current"] for w in members),
            }
        )
    return phases


def _compact_phases(phases: list[dict]) -> list[dict]:
    """Phase blocks for a phone: consecutive base subphases become one "Base" block."""
    blocks = []
    for is_base, group in groupby(phases, key=lambda p: p["tone"] == "base"):
        members = list(group)
        if is_base and len(members) > 1:
            first, last = members[0]["weeks"][0], members[-1]["weeks"][-1]
            blocks.append(
                {
                    "name": "Base",
                    "week_count": sum(p["week_count"] for p in members),
                    "weeks_label": f"{first['week']}–{last['week']}",
                    "tone": "base",
                    "is_open": any(p["is_open"] for p in members),
                }
            )
        else:
            blocks.extend(members)
    return blocks


def _running_plan_view(
    plan_data: dict, plan: TrainingPlan, today: date, unit: str, run_distances: dict[date, float]
) -> dict:
    """Everything the running-plan layout shows, ready to print."""
    distance_unit = plan_data.get("unit") or "mi"
    weeks = _plan_weeks(plan_data, today, plan.target_date, run_distances)
    phases = _plan_phases(weeks, _phase_tones(plan_data), distance_unit)
    current_index = next((i for i, w in enumerate(weeks) if w["is_current"]), None)
    current = weeks[current_index] if current_index is not None else None
    days_left = (plan.target_date - today).days

    if current:
        headline = {"lead": f"Week {current['week']} of {plan_data.get('total_weeks') or len(weeks)}", "phase": current["phase"]}
    elif today < plan.start_date:
        headline = {"lead": f"Starts {_short_date(plan.start_date)}", "phase": None}
    else:
        headline = {"lead": "Finished" if days_left < 0 else f"Race day {_short_date(plan.target_date)}", "phase": None}
    headline["days_left"] = days_left if days_left >= 0 else None

    stats = [{"label": "Race day", "value": f"{_short_date(plan.target_date)}, {plan.target_date.year}"}]
    goal = plan_data.get("goal")
    if goal:
        stats.append({"label": "Goal", "value": goal[0].upper() + goal[1:]})
    goal_pace = _goal_pace_label(goal, distance_unit)
    if goal_pace:
        stats.append({"label": "Goal pace", "value": goal_pace})
    training_weeks = [w for w in weeks if not w["is_race_week"]]
    biggest = max(training_weeks, key=lambda w: w["planned_total"], default=None)
    if biggest:
        stats.append({"label": "Biggest week", "value": f"{biggest['planned_total']:g} {distance_unit}, week {biggest['week']}"})

    # A little headroom so the biggest week's label fits above its bar.
    chart_max = max((max(w["chart_planned"], w["run_total"] or 0) for w in weeks), default=0) * 1.15 or 1
    bars = [
        {
            "planned_pct": round(w["chart_planned"] / chart_max * 100, 1),
            "run_pct": round((w["run_total"] or 0) / chart_max * 100, 1),
            "top_pct": round(max(w["chart_planned"], w["run_total"] or 0) / chart_max * 100, 1),
            "tone": "finish" if w["is_race_week"] else "now" if w["is_current"] else "",
            "tag": f"{w['planned_total']:g}" if w is biggest else None,
        }
        for w in weeks
    ]

    countdown = None
    if current:
        here, finish = ((current_index + 0.5) / len(weeks) * 100, (len(weeks) - 0.5) / len(weeks) * 100)
        weeks_left = len(weeks) - current_index
        countdown = {
            "week": current["week"],
            "weeks_left": weeks_left,
            "label": "Race week" if weeks_left == 1 else f"{weeks_left} wk to race day",
            "short_label": "Race week" if weeks_left == 1 else f"{weeks_left} wk to go",
            "here_pct": round(here, 2),
            "finish_pct": round(finish, 2),
            "label_pct": round((here + finish) / 2, 2),
            # Late in the plan the dots are too close for a label between them.
            "crowding": "tight" if finish - here < 17 else "tight-phone" if finish - here < 33 else "",
        }

    place = _race_place(plan_data.get("race") or plan.title)
    shown = {"Race day", "Goal pace"}
    return {
        "title": re.sub(r"\s+training plan$", "", plan.title, flags=re.IGNORECASE),
        "headline": headline,
        "current": current,
        "current_progress_pct": (
            min(round((current["run_total"] or 0) / current["planned_total"] * 100, 1), 100)
            if current and current["planned_total"] else 0
        ),
        "distance_unit": distance_unit,
        "road_title": f"Road to {place}" if place else "Road to race day",
        "week_count": len(weeks),
        "bars": bars,
        "phases": phases,
        "compact_phases": _compact_phases(phases),
        "countdown": countdown,
        "stats": stats,
        "about_stats": [s for s in _stat_row(plan_data, plan.target_date, plan.start_date, unit) if s["label"] not in shown],
        "rhythm": _weekly_rhythm(plan_data, today),
    }


@router.get("/training-plans")
def training_plans_page(request: Request, conn=Depends(require_admin_page)):
    templates = request.app.state.templates
    unit = get_unit(conn)

    today = _athlete_today(conn)
    plans = repository.get_training_plans(conn)
    plans_view = []
    for plan in plans:
        plan_data = _parse_plan_data(plan.plan_json)
        view = {
            "plan": plan,
            "start_label": plan.start_date.strftime("%b %d, %Y"),
            "target_label": plan.target_date.strftime("%b %d, %Y"),
            "data": plan_data,
        }
        plan_type = plan_data.get("plan_type") if plan_data else None
        is_running = plan_type == "running" or (plan_type is None and plan_data and plan_data.get("weekly_schedule"))
        is_strength = plan_type == "strength" or (plan_type is None and plan_data and plan_data.get("sessions"))

        if is_running:
            run_distances = daily_run_miles(conn, plan.start_date, min(today, plan.target_date))
            if plan_data.get("unit") == "km":
                run_distances = {day: miles * METERS_PER_MILE / 1000 for day, miles in run_distances.items()}
            view["running"] = _running_plan_view(plan_data, plan, today, unit, run_distances)
        elif is_strength:
            view["stats"] = _strength_stat_row(plan_data, plan.target_date, plan.start_date)
            view["rhythm"] = _weekly_rhythm(plan_data, today)
            if plan_data.get("sessions"):
                view["session_table"] = _session_table(plan_data)
            if plan_data.get("actual_log"):
                view["actual_log_table"] = _actual_log_table(plan_data)
        plans_view.append(view)
    # The newest active running plan opens in full even when a strength plan is newer.
    main_running = next((v for v in plans_view if "running" in v and v["plan"].status == "active"), None)
    for index, view in enumerate(plans_view):
        view["is_open"] = index == 0 or view is main_running

    targets = repository.get_targets(conn)
    targets_view = [
        {
            "target": target,
            "metric_label": target.metric_type.replace("_", " ").title(),
            "operator_symbol": _operator_symbol(target.operator),
            "value_label": _format_target_value(target.metric_type, target.target_value, unit),
            "window_label": _window_label(target.target_window),
            "date_range_label": (
                f"{target.start_date.strftime('%b %d, %Y')} → "
                f"{target.end_date.strftime('%b %d, %Y') if target.end_date else 'ongoing'}"
            ),
        }
        for target in targets
    ]

    return templates.TemplateResponse(
        request=request,
        name="training_plans.html",
        context={
            "authenticated": True,
            "password_protected": is_password_protected(conn),
            "theme": get_theme(conn),
            "skin": get_skin(conn) or DEFAULT_SKIN,
            "athlete_name": get_athlete_name(conn),
            "athlete_age": get_athlete_age(conn),
            "persona": get_persona(conn),
            "plans_view": plans_view,
            "targets_view": targets_view,
            "active_page": "training_plans",
        },
    )


@router.post("/training-plans/{plan_id}/status")
def update_training_plan_status(
    plan_id: str,
    status: str = Form(...),
    conn=Depends(require_admin_page),
):
    repository.update_plan_status(conn, plan_id, status)
    return RedirectResponse(url="/training-plans", status_code=303)


@router.post("/training-plans/{plan_id}/delete")
def delete_training_plan(
    plan_id: str,
    conn=Depends(require_admin_page),
):
    repository.delete_training_plan(conn, plan_id)
    return RedirectResponse(url="/training-plans", status_code=303)
