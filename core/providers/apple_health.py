"""Apple Health XML import provider.

Streams Apple's exported apple_health_export/export.xml and yields
MetricReading objects, mapping HealthKit record types onto Athlytics's
canonical metric_type vocabulary. See docs/superpowers/specs/
2026-08-16-apple-health-provider.md for the full design.
"""
from __future__ import annotations

import zipfile
import xml.etree.ElementTree as ET
from array import array
from datetime import date, datetime, time, timedelta, timezone
from io import BytesIO
from typing import Iterable, Iterator

from core.storage.models import MetricReading

APPLE_HEALTH_TIMESTAMP_FMT = "%Y-%m-%d %H:%M:%S %z"

SOURCE = "apple_health"

# HealthKit quantity-type identifier -> (metric_type, unit, aggregation).
# aggregation is "sum" for cumulative daily totals, "mean" for point-in-time
# readings averaged across the day's samples. For metric_types Garmin also
# reports (resting_hr, hrv, vo2max, weight, spo2, respiration, steps), the
# unit string here MUST exactly match the literal GarminProvider already
# uses for that metric_type (core/providers/garmin.py) -- same metric_type
# with two different unit strings would corrupt MetricSummary.unit and any
# UI/MCP text that assumes one unit per metric_type. walking_asymmetry and
# walking_steadiness have no Garmin equivalent, so their unit is free to
# choose ("percent", matching HealthKit's own percentage semantics).
HK_QUANTITY_MAP: dict[str, tuple[str, str, str]] = {
    "HKQuantityTypeIdentifierRestingHeartRate": ("resting_hr", "bpm", "mean"),
    "HKQuantityTypeIdentifierHeartRateVariabilitySDNN": ("hrv", "ms", "mean"),
    "HKQuantityTypeIdentifierVO2Max": ("vo2max", "ml/kg/min", "mean"),
    "HKQuantityTypeIdentifierBodyMass": ("weight", "kg", "mean"),
    "HKQuantityTypeIdentifierOxygenSaturation": ("spo2", "percent", "mean"),
    "HKQuantityTypeIdentifierRespiratoryRate": ("respiration", "breaths_per_min", "mean"),
    "HKQuantityTypeIdentifierStepCount": ("steps", "count", "sum"),
    "HKQuantityTypeIdentifierWalkingAsymmetryPercentage": ("walking_asymmetry", "percent", "mean"),
    "HKQuantityTypeIdentifierAppleWalkingSteadiness": ("walking_steadiness", "percent", "mean"),
    "HKQuantityTypeIdentifierAppleExerciseTime": ("exercise_minutes", "min", "sum"),
}


def _parse_aware(value: str) -> datetime:
    return datetime.strptime(value, APPLE_HEALTH_TIMESTAMP_FMT)


def parse_apple_health_timestamp(value: str) -> datetime:
    """Apple Health timestamps are offset-aware strings like
    "2026-05-01 07:30:00 -0400". Convert to naive UTC per MetricReading's
    timezone contract (core/storage/models.py)."""
    ts_aware = datetime.strptime(value, APPLE_HEALTH_TIMESTAMP_FMT)
    return ts_aware.astimezone(timezone.utc).replace(tzinfo=None)


def apple_health_local_date(value: str) -> date:
    """The calendar date in the source's own timezone, parsed directly
    from the offset-aware string before any UTC conversion -- used for
    day-bucketing so a reading is attributed to the day it happened
    locally, matching how Garmin's own calendarDate already works.
    Contrast with parse_apple_health_timestamp, which converts to UTC
    and is used only for elapsed-duration math (sleep/mindful session
    length), where local vs. UTC makes no difference since it's a
    difference between two instants, not a calendar-day lookup.
    """
    return datetime.strptime(value, APPLE_HEALTH_TIMESTAMP_FMT).date()


def aggregate_daily(readings_by_day: dict[date, list[float]], aggregation: str) -> dict[date, float]:
    """Reduce each day's raw sample list to a single value. "sum" for
    cumulative types (steps, exercise minutes); "mean" for point-in-time
    types (resting heart rate, weight)."""
    if aggregation == "sum":
        return {day: sum(values) for day, values in readings_by_day.items()}
    if aggregation == "mean":
        return {day: sum(values) / len(values) for day, values in readings_by_day.items()}
    raise ValueError(f"unknown aggregation: {aggregation!r}")


def count_overlaps_once(samples_by_source: dict[str | None, array]) -> list[float]:
    """One day's samples of a cumulative type, reduced to the values to sum.

    Every device and app writing to Apple Health logs the same walk again,
    so wherever records from different sources overlap in time only the
    source with the highest rate (value per second) counts for that stretch.
    This approximates Apple's own merging, which follows the user's source
    priority list; the records here carry no such ranking. Records from one
    source always add up.

    samples_by_source: sourceName -> flat (start, end, value) triples, times
    in epoch seconds.
    """
    if len(samples_by_source) == 1:
        # Nothing to resolve; returning the raw values keeps a single-source
        # day's total free of any rate * time rounding.
        (samples,) = samples_by_source.values()
        return list(samples[2::3])

    counted: list[float] = []
    instants: dict[float, dict[str | None, float]] = {}
    records: list[tuple[str | None, float, float]] = []  # source, duration, value
    events: list[tuple[float, int, int]] = []  # time, 0 = end / 1 = start, index into records
    for source, samples in samples_by_source.items():
        for start, end, value in zip(samples[::3], samples[1::3], samples[2::3]):
            if end <= start:
                at_instant = instants.setdefault(start, {})
                at_instant[source] = at_instant.get(source, 0.0) + value
                continue
            events.append((start, 1, len(records)))
            events.append((end, 0, len(records)))
            records.append((source, end - start, value))
    events.sort()

    # A zero-length record has no rate to compare. It takes no time away from
    # a record that spans it, so both count; only another source's record at
    # the very same instant competes with it.
    counted.extend(max(by_source.values()) for by_source in instants.values())

    # Sweep through the day keeping, per source, the seconds it has led so
    # far. A record then counts for the share of its duration its source led,
    # read off as a difference between two points, so the work stays
    # proportional to the number of records however many of them overlap.
    led_seconds = dict.fromkeys(samples_by_source, 0.0)
    led_at_start = [0.0] * len(records)
    open_records: dict[str | None, int] = {}
    rates: dict[str | None, float] = {}
    previous = 0.0
    for moment, is_start, index in events:
        if rates and moment > previous:
            led_seconds[max(rates, key=rates.__getitem__)] += moment - previous
        previous = moment

        source, duration, value = records[index]
        if is_start:
            led_at_start[index] = led_seconds[source]
            open_records[source] = open_records.get(source, 0) + 1
            rates[source] = rates.get(source, 0.0) + value / duration
            continue
        # Multiply before dividing: whole steps over whole seconds stay exact.
        counted.append(value * (led_seconds[source] - led_at_start[index]) / duration)
        open_records[source] -= 1
        if open_records[source]:
            rates[source] -= value / duration
        else:
            del rates[source]  # not "-=", which could leave a rounding residue leading an empty stretch
    return counted


def _union_length(intervals: Iterable[tuple[datetime, datetime]], unit: timedelta) -> float:
    """Time covered by at least one of the intervals, in the given unit."""
    total = 0.0
    covered_until = datetime.min
    for start, end in sorted(intervals):
        if end > covered_until:
            total += (end - max(start, covered_until)) / unit
            covered_until = end
    return total


SLEEP_ASLEEP_VALUES: set[str] = {
    "HKCategoryValueSleepAnalysisAsleepCore",
    "HKCategoryValueSleepAnalysisAsleepDeep",
    "HKCategoryValueSleepAnalysisAsleepREM",
    "HKCategoryValueSleepAnalysisAsleepUnspecified",
}

STAND_HOUR_STOOD_VALUE = "HKCategoryValueAppleStandHourStood"


def aggregate_sleep_hours(stage_records: list[tuple[str, datetime, datetime, date]]) -> dict[date, float]:
    """stage_records: (category value, startDate, endDate, local_end_date)
    -- local_end_date is endDate's calendar date in the source's own
    timezone (not UTC-derived), used for bucketing so a night's sleep is
    attributed to the correct local morning it ends. Only Asleep* stages
    count; Awake/InBed are excluded. Time that several records cover (a
    watch and a ring both tracking the night) counts once."""
    asleep_by_day: dict[date, list[tuple[datetime, datetime]]] = {}
    for value, start, end, local_end_date in stage_records:
        if value not in SLEEP_ASLEEP_VALUES:
            continue
        asleep_by_day.setdefault(local_end_date, []).append((start, end))
    return {day: _union_length(intervals, timedelta(hours=1)) for day, intervals in asleep_by_day.items()}


def aggregate_mindful_minutes(session_records: list[tuple[datetime, datetime, date]]) -> dict[date, float]:
    """session_records: (startDate, endDate, local_start_date) per
    HKCategoryTypeIdentifierMindfulSession record. Bucketed by
    local_start_date (the source's own timezone), not a UTC-derived date.
    Time that several sessions cover counts once."""
    sessions_by_day: dict[date, list[tuple[datetime, datetime]]] = {}
    for start, end, local_start_date in session_records:
        sessions_by_day.setdefault(local_start_date, []).append((start, end))
    return {day: _union_length(intervals, timedelta(minutes=1)) for day, intervals in sessions_by_day.items()}


def aggregate_stand_hours(stand_records: list[tuple[str, date]]) -> dict[date, float]:
    """stand_records: (category value, local_start_date), one per distinct
    hour and value -- the caller drops repeats, since these tuples no longer
    say which hour they are. Counts only hours marked Stood (not Idle)."""
    counts_by_day: dict[date, float] = {}
    for value, local_day in stand_records:
        if value != STAND_HOUR_STOOD_VALUE:
            continue
        counts_by_day[local_day] = counts_by_day.get(local_day, 0.0) + 1
    return counts_by_day


SLEEP_TYPE = "HKCategoryTypeIdentifierSleepAnalysis"
MINDFUL_TYPE = "HKCategoryTypeIdentifierMindfulSession"
STAND_HOUR_TYPE = "HKCategoryTypeIdentifierAppleStandHour"

APPLE_HEALTH_METRIC_TYPES: list[str] = [
    *[metric_type for metric_type, _, _ in HK_QUANTITY_MAP.values()],
    "sleep_duration",  # distinct from Garmin's sleep_score -- see HK_QUANTITY_MAP's comment above
    "mindful_minutes",
    "stand_hours",
]

_SLEEP_UNIT = "hr"
_MINDFUL_UNIT = "min"
_STAND_HOUR_UNIT = "count"

# metric_type -> unit, for callers that need to attach the right unit to an
# already-aggregated value (e.g. the lightweight multi-metric Shortcut
# endpoint) without re-deriving it from HK_QUANTITY_MAP by hand.
METRIC_TYPE_UNITS: dict[str, str] = {
    metric_type: unit for metric_type, unit, _ in HK_QUANTITY_MAP.values()
} | {
    "sleep_duration": _SLEEP_UNIT,
    "mindful_minutes": _MINDFUL_UNIT,
    "stand_hours": _STAND_HOUR_UNIT,
}


def _percent_to_0_100(value: float) -> float:
    """HealthKit's percent unit runs from 0.0 to 1.0 (Apple's
    HKUnit.percent() docs), and exports write it that way despite labelling
    it unit="%": 97% SpO2 is value="0.97". Garmin stores the same metric as
    97.0. A value above 1 is outside HealthKit's range, so some other tool
    wrote it on a 0-100 scale already."""
    return value * 100 if value <= 1 else value


class AppleHealthProvider:
    name = SOURCE

    def ingest(self, payload: bytes) -> Iterator[MetricReading]:
        xml_bytes = self._extract_export_xml(payload)

        quantity_samples: dict[str, dict[date, list[float]]] = {}
        # Flat arrays rather than a tuple per record: step counts are the
        # bulk of a years-long export.
        cumulative_samples: dict[str, dict[date, dict[str | None, array]]] = {}
        sleep_stage_records: list[tuple[str, datetime, datetime, date]] = []
        mindful_records: list[tuple[datetime, datetime, date]] = []
        stand_hours: dict[tuple[str, datetime], date] = {}

        for _, elem in ET.iterparse(BytesIO(xml_bytes), events=("end",)):
            if elem.tag != "Record":
                elem.clear()
                continue

            record_type = elem.get("type")

            if record_type in HK_QUANTITY_MAP:
                metric_type, _, aggregation = HK_QUANTITY_MAP[record_type]
                value = float(elem.get("value"))
                if aggregation == "sum":
                    start = _parse_aware(elem.get("startDate"))
                    end = _parse_aware(elem.get("endDate"))
                    (
                        cumulative_samples.setdefault(metric_type, {})
                        .setdefault(start.date(), {})
                        .setdefault(elem.get("sourceName"), array("d"))
                        .extend((start.timestamp(), end.timestamp(), value))
                    )
                else:
                    local_day = apple_health_local_date(elem.get("startDate"))
                    quantity_samples.setdefault(metric_type, {}).setdefault(local_day, []).append(value)
            elif record_type == SLEEP_TYPE:
                start = parse_apple_health_timestamp(elem.get("startDate"))
                end = parse_apple_health_timestamp(elem.get("endDate"))
                local_end_date = apple_health_local_date(elem.get("endDate"))
                sleep_stage_records.append((elem.get("value"), start, end, local_end_date))
            elif record_type == MINDFUL_TYPE:
                start = parse_apple_health_timestamp(elem.get("startDate"))
                end = parse_apple_health_timestamp(elem.get("endDate"))
                local_start_date = apple_health_local_date(elem.get("startDate"))
                mindful_records.append((start, end, local_start_date))
            elif record_type == STAND_HOUR_TYPE:
                start = _parse_aware(elem.get("startDate"))
                # Aware datetimes compare by instant, so the repeated hour
                # when clocks go back stays two hours.
                hour = start.replace(minute=0, second=0)
                stand_hours.setdefault((elem.get("value"), hour), start.date())
            # else: unrecognized type -- skip silently, expected for a real export.

            elem.clear()

        for metric_type, sources_by_day in cumulative_samples.items():
            quantity_samples[metric_type] = {
                day: count_overlaps_once(samples_by_source) for day, samples_by_source in sources_by_day.items()
            }

        for metric_type, samples_by_day in quantity_samples.items():
            aggregation = next(agg for mt, _, agg in HK_QUANTITY_MAP.values() if mt == metric_type)
            unit = next(u for mt, u, _ in HK_QUANTITY_MAP.values() if mt == metric_type)
            if unit == "percent":
                samples_by_day = {
                    day: [_percent_to_0_100(value) for value in values] for day, values in samples_by_day.items()
                }
            daily_values = aggregate_daily(samples_by_day, aggregation)
            for day, value in daily_values.items():
                yield MetricReading(
                    source=SOURCE,
                    metric_type=metric_type,
                    timestamp=datetime.combine(day, time.min),
                    value=value,
                    unit=unit,
                )

        for day, hours in aggregate_sleep_hours(sleep_stage_records).items():
            yield MetricReading(
                source=SOURCE, metric_type="sleep_duration", timestamp=datetime.combine(day, time.min),
                value=hours, unit=_SLEEP_UNIT,
            )

        for day, minutes in aggregate_mindful_minutes(mindful_records).items():
            yield MetricReading(
                source=SOURCE, metric_type="mindful_minutes", timestamp=datetime.combine(day, time.min),
                value=minutes, unit=_MINDFUL_UNIT,
            )

        stood = [(value, day) for (value, _), day in stand_hours.items()]
        for day, count in aggregate_stand_hours(stood).items():
            yield MetricReading(
                source=SOURCE, metric_type="stand_hours", timestamp=datetime.combine(day, time.min),
                value=count, unit=_STAND_HOUR_UNIT,
            )

    @staticmethod
    def _extract_export_xml(payload: bytes) -> bytes:
        with zipfile.ZipFile(BytesIO(payload)) as zf:
            for name in zf.namelist():
                if name.endswith("export.xml"):
                    return zf.read(name)
        raise ValueError("uploaded zip does not contain an export.xml")
