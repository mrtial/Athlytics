"""Everything the dashboard draws for each metric: a year of daily points, the
big number, and how that number compares with what is normal for the athlete.

Metrics come in three kinds, because averaging them all the same way misleads:

- "average": read most days (HRV, sleep score). Each point is the trailing
  7-day average, so the line always ends at the big number.
- "reading": updated now and then (weight, VO2 max, race predictions). Points
  are the actual readings; the big number is the latest one.
- "total": adds up (distance, activity time). Points are daily totals with rest
  days as 0; the big number is the last 7 days added together.
"""
import statistics
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from core.storage import repository

SERIES_DAYS = 365
WEEK = 7
BASELINE_DAYS = 60
# Below this many days with a reading, a "normal range" would be noise.
MIN_BASELINE_DAYS = 10
MIN_TOTAL_HISTORY_DAYS = 28
KM_TO_MI = 0.621371


@dataclass(frozen=True)
class MetricDef:
    name: str
    group: str  # "recovery", "training" or "race"
    kind: str  # "average", "reading" or "total"
    unit: str = ""
    decimals: int = 0
    format: str = "number"  # "number", "minutes", "hours" or "clock"


METRICS: dict[str, MetricDef] = {
    "hrv": MetricDef("HRV", "recovery", "average", "ms"),
    "stress": MetricDef("Stress", "recovery", "average"),
    "resting_hr": MetricDef("Resting HR", "recovery", "average", "bpm"),
    "sleep_score": MetricDef("Sleep score", "recovery", "average"),
    "body_battery": MetricDef("Body Battery", "recovery", "average", "%"),
    "sleep_duration": MetricDef("Sleep duration", "recovery", "average", format="hours"),
    "respiration": MetricDef("Respiration", "recovery", "average", "br/m", 1),
    "spo2": MetricDef("Blood oxygen", "recovery", "average", "%", 1),
    "mindful_minutes": MetricDef("Mindful time", "recovery", "total", format="minutes"),
    "training_load": MetricDef("Training load", "training", "average"),
    "activity_distance": MetricDef("Distance", "training", "total", "km", 1),
    "vo2max": MetricDef("VO2 max", "training", "reading", "ml/kg/min", 1),
    "activity_duration": MetricDef("Activity time", "training", "total", format="minutes"),
    "activity_calories": MetricDef("Activity calories", "training", "total", "kcal"),
    "exercise_minutes": MetricDef("Exercise time", "training", "total", format="minutes"),
    "steps": MetricDef("Steps", "training", "average"),
    "stand_hours": MetricDef("Stand hours", "training", "average", "h", 1),
    "weight": MetricDef("Weight", "training", "reading", "kg", 1),
    "walking_asymmetry": MetricDef("Walking asymmetry", "training", "average", "%", 1),
    "walking_steadiness": MetricDef("Walking steadiness", "training", "average", "%", 1),
    "race_predictor_5k": MetricDef("5K", "race", "reading", format="clock"),
    "race_predictor_10k": MetricDef("10K", "race", "reading", format="clock"),
    "race_predictor_half_marathon": MetricDef("Half marathon", "race", "reading", format="clock"),
    "race_predictor_marathon": MetricDef("Marathon", "race", "reading", format="clock"),
}

# Directions that are good news. Still worth a look at the top of the page, but
# not in warning colors.
GOOD_DIRECTION = {
    "hrv": "above",
    "resting_hr": "below",
    "stress": "below",
    "sleep_score": "above",
    "sleep_duration": "above",
    "body_battery": "above",
    "spo2": "above",
}

PINNABLE = {metric_type for metric_type, d in METRICS.items() if d.group != "race"}
MAX_DEFAULT_PINS = 6
PREFERRED_PINS = ["resting_hr", "sleep_score", "training_load", "activity_distance", "vo2max", "body_battery"]


def resolve_pins(saved: list[str] | None, available: list[str]) -> list[str]:
    """The athlete's pins that still have a connected source, or a default set
    if they never chose any. An empty saved list means "no pins", not default."""
    candidates = [m for m in available if m in PINNABLE]
    if saved is not None:
        return [m for m in saved if m in candidates]
    preferred = [m for m in PREFERRED_PINS if m in candidates]
    return (preferred + [m for m in candidates if m not in preferred])[:MAX_DEFAULT_PINS]


def _is_reading(metric_type: str, value: float) -> bool:
    # Garmin stores "couldn't measure" as -1 for stress and 0 for sleep score.
    if metric_type == "stress":
        return value >= 0
    if metric_type == "sleep_score":
        return value > 0
    return True


def _values_by_day(conn, metric_type: str, start: date, end: date, local_days: dict) -> dict[date, list[float]]:
    """Activity readings are stamped in UTC, so an evening run can fall on the
    next UTC day. Fetch a day either side and file each under its local day."""
    readings = repository.get_readings(conn, metric_type, start - timedelta(days=1), end + timedelta(days=1))
    by_day: dict[date, list[float]] = {}
    for r in readings:
        day = local_days.get((r.source, r.timestamp), r.timestamp.date())
        if start <= day <= end and _is_reading(metric_type, r.value):
            by_day.setdefault(day, []).append(r.value)
    return by_day


def _local_activity_days(conn, start: date, end: date) -> dict[tuple[str, datetime], date]:
    rows = conn.execute(
        "SELECT source, start_time, start_time_local FROM activity "
        "WHERE start_time_local IS NOT NULL AND start_time >= ? AND start_time < ?",
        (
            datetime.combine(start - timedelta(days=1), time.min).isoformat(),
            datetime.combine(end + timedelta(days=2), time.min).isoformat(),
        ),
    )
    return {
        (source, datetime.fromisoformat(start_time)): datetime.fromisoformat(local).date()
        for source, start_time, local in rows
    }


def _mean(values: list[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return sum(present) / len(present) if present else None


def _build_metric(metric_type: str, by_day: dict[date, list[float]], start: date, as_of: date, unit: str) -> dict:
    definition = METRICS[metric_type]
    display_unit, scale = definition.unit, 1.0
    if metric_type == "activity_distance" and unit == "mi":
        display_unit, scale = "mi", KM_TO_MI

    total = definition.kind == "total"
    days = [start + timedelta(days=i) for i in range((as_of - start).days + 1)]
    daily: list[float | None] = []
    for day in days:
        values = by_day.get(day)
        if values:
            daily.append((sum(values) if total else sum(values) / len(values)) * scale)
        else:
            daily.append(0.0 if total else None)

    if definition.kind == "average":
        points = [_mean(daily[max(0, i - WEEK + 1): i + 1]) for i in range(len(daily))]
    else:
        points = daily

    # The 60 days before this week, so a bad week can't shift its own yardstick.
    baseline = daily[-(BASELINE_DAYS + WEEK): -WEEK]
    last_day = max(by_day)
    low = high = usual = None
    if total:
        value = sum(daily[-WEEK:])
        history = min(BASELINE_DAYS, (days[-WEEK] - min(by_day)).days)
        if history >= MIN_TOTAL_HISTORY_DAYS:
            usual = sum(baseline[-history:]) / history * WEEK or None
        status = "total"
    else:
        value = next(v for v in reversed(points) if v is not None)
        present = [v for v in baseline if v is not None]
        if definition.group != "race" and len(present) >= MIN_BASELINE_DAYS:
            mean, spread = statistics.mean(present), statistics.stdev(present)
            low, high = mean - spread, mean + spread
        if definition.kind == "average" and (as_of - last_day).days >= WEEK:
            status = "stale"
        elif definition.group == "race":
            status = "latest"
        elif low is None:
            status = "latest" if definition.kind == "reading" else "learning"
        else:
            # Compare at the precision shown, so "48, normal 48 to 51" is never "below".
            shown, lo, hi = (round(v, definition.decimals) for v in (value, low, high))
            status = "below" if shown < lo else "above" if shown > hi else "normal"

    def rounded(v: float | None) -> float | None:
        return None if v is None else round(v, 2)

    return {
        "id": metric_type,
        "name": definition.name,
        "group": definition.group,
        "kind": definition.kind,
        "unit": display_unit,
        "decimals": definition.decimals,
        "format": definition.format,
        "value": rounded(value),
        "low": rounded(low),
        "high": rounded(high),
        "usual": rounded(usual),
        "status": status,
        "alert": definition.group == "recovery" and status in ("below", "above"),
        "good": GOOD_DIRECTION.get(metric_type) == status,
        "last_reading": last_day.isoformat(),
        "series": [rounded(v) for v in points[-SERIES_DAYS:]],
    }


def build_dashboard_metrics(conn, metric_types: list[str], unit: str = "km", as_of: date | None = None) -> dict:
    as_of = as_of or date.today()
    # A week more than is drawn, so the first point's 7-day average is complete.
    start = as_of - timedelta(days=SERIES_DAYS + WEEK - 1)
    local_days = _local_activity_days(conn, start, as_of)
    metrics, empty = [], []
    for metric_type in metric_types:
        by_day = _values_by_day(
            conn, metric_type, start, as_of, local_days if metric_type.startswith("activity_") else {}
        )
        if by_day:
            metrics.append(_build_metric(metric_type, by_day, start, as_of, unit))
        else:
            definition = METRICS[metric_type]
            empty.append({"id": metric_type, "name": definition.name, "group": definition.group})
    return {"as_of": as_of.isoformat(), "metrics": metrics, "empty": empty}
