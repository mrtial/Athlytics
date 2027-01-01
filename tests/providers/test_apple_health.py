import zipfile
from datetime import date, datetime
from io import BytesIO
from pathlib import Path

import pytest

from core.providers.apple_health import (
    APPLE_HEALTH_METRIC_TYPES,
    SLEEP_ASLEEP_VALUES,
    HK_QUANTITY_MAP,
    AppleHealthProvider,
    aggregate_daily,
    aggregate_mindful_minutes,
    aggregate_sleep_hours,
    aggregate_stand_hours,
    apple_health_local_date,
    parse_apple_health_timestamp,
)

FIXTURE_XML = (Path(__file__).parent.parent / "fixtures" / "apple_health_export.xml").read_bytes()


def _zip_payload(xml_bytes: bytes) -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("apple_health_export/export.xml", xml_bytes)
    return buf.getvalue()


def test_parse_apple_health_timestamp_converts_offset_to_naive_utc():
    result = parse_apple_health_timestamp("2026-05-01 07:30:00 -0400")

    assert result == datetime(2026, 5, 1, 11, 30, 0)
    assert result.tzinfo is None


def test_parse_apple_health_timestamp_handles_utc_offset():
    result = parse_apple_health_timestamp("2026-05-01 07:30:00 +0000")

    assert result == datetime(2026, 5, 1, 7, 30, 0)


def test_hk_quantity_map_covers_shared_and_apple_only_metric_types():
    assert HK_QUANTITY_MAP["HKQuantityTypeIdentifierRestingHeartRate"] == ("resting_hr", "bpm", "mean")
    assert HK_QUANTITY_MAP["HKQuantityTypeIdentifierStepCount"] == ("steps", "count", "sum")
    assert HK_QUANTITY_MAP["HKQuantityTypeIdentifierAppleExerciseTime"] == ("exercise_minutes", "min", "sum")


def test_aggregate_daily_sums_cumulative_values():
    readings = {date(2026, 1, 1): [100.0, 200.0, 50.0]}

    result = aggregate_daily(readings, "sum")

    assert result == {date(2026, 1, 1): 350.0}


def test_aggregate_daily_averages_point_in_time_values():
    readings = {date(2026, 1, 1): [50.0, 54.0]}

    result = aggregate_daily(readings, "mean")

    assert result == {date(2026, 1, 1): 52.0}


def test_aggregate_daily_handles_multiple_days_independently():
    readings = {date(2026, 1, 1): [50.0], date(2026, 1, 2): [60.0, 70.0]}

    result = aggregate_daily(readings, "mean")

    assert result == {date(2026, 1, 1): 50.0, date(2026, 1, 2): 65.0}


def test_sleep_asleep_values_excludes_awake_and_in_bed():
    assert "HKCategoryValueSleepAnalysisAsleepCore" in SLEEP_ASLEEP_VALUES
    assert "HKCategoryValueSleepAnalysisAsleepDeep" in SLEEP_ASLEEP_VALUES
    assert "HKCategoryValueSleepAnalysisAsleepREM" in SLEEP_ASLEEP_VALUES
    assert "HKCategoryValueSleepAnalysisAwake" not in SLEEP_ASLEEP_VALUES
    assert "HKCategoryValueSleepAnalysisInBed" not in SLEEP_ASLEEP_VALUES


def test_sleep_asleep_values_includes_unspecified():
    # Devices/apps without stage-specific sleep tracking (pre-Watch-Series-6,
    # or third-party apps) record AsleepUnspecified rather than Core/Deep/REM.
    assert "HKCategoryValueSleepAnalysisAsleepUnspecified" in SLEEP_ASLEEP_VALUES


def test_aggregate_sleep_hours_sums_only_asleep_stages():
    stage_records = [
        ("HKCategoryValueSleepAnalysisAsleepCore", datetime(2026, 1, 1, 23, 0), datetime(2026, 1, 2, 1, 0), date(2026, 1, 2)),
        ("HKCategoryValueSleepAnalysisAsleepDeep", datetime(2026, 1, 2, 1, 0), datetime(2026, 1, 2, 3, 0), date(2026, 1, 2)),
        ("HKCategoryValueSleepAnalysisAwake", datetime(2026, 1, 2, 3, 0), datetime(2026, 1, 2, 3, 15), date(2026, 1, 2)),
    ]

    result = aggregate_sleep_hours(stage_records)

    # Bucketed by the night's local ending date (2026-01-02): 2h Core + 2h Deep = 4.0 hours.
    assert result == {date(2026, 1, 2): 4.0}


def test_aggregate_mindful_minutes_sums_session_durations():
    session_records = [
        (datetime(2026, 1, 1, 8, 0), datetime(2026, 1, 1, 8, 10), date(2026, 1, 1)),
        (datetime(2026, 1, 1, 20, 0), datetime(2026, 1, 1, 20, 5), date(2026, 1, 1)),
    ]

    result = aggregate_mindful_minutes(session_records)

    assert result == {date(2026, 1, 1): 15.0}


def test_aggregate_stand_hours_counts_only_stood_hours():
    stand_records = [
        ("HKCategoryValueAppleStandHourStood", date(2026, 1, 1)),
        ("HKCategoryValueAppleStandHourIdle", date(2026, 1, 1)),
        ("HKCategoryValueAppleStandHourStood", date(2026, 1, 1)),
    ]

    result = aggregate_stand_hours(stand_records)

    assert result == {date(2026, 1, 1): 2.0}


def test_apple_health_metric_types_includes_shared_and_apple_only_types():
    assert "resting_hr" in APPLE_HEALTH_METRIC_TYPES
    assert "steps" in APPLE_HEALTH_METRIC_TYPES
    assert "mindful_minutes" in APPLE_HEALTH_METRIC_TYPES
    assert "sleep_duration" in APPLE_HEALTH_METRIC_TYPES
    assert "stand_hours" in APPLE_HEALTH_METRIC_TYPES


def test_ingest_yields_aggregated_daily_readings_from_zip():
    provider = AppleHealthProvider()
    readings = list(provider.ingest(_zip_payload(FIXTURE_XML)))

    by_type = {r.metric_type: r for r in readings}

    assert by_type["resting_hr"].value == 52.0  # mean of 50, 54
    assert by_type["resting_hr"].source == "apple_health"
    assert by_type["resting_hr"].unit == "bpm"

    assert by_type["steps"].value == 2000.0  # sum of 1200, 800

    assert by_type["mindful_minutes"].value == 10.0

    assert by_type["sleep_duration"].value == 2.0  # 2 hours Core, Awake excluded
    assert by_type["sleep_duration"].unit == "hr"

    assert by_type["stand_hours"].value == 1.0


def _ingest_percent_records(record_type: str, *values: str) -> list[float]:
    records = "".join(
        f'<Record type="{record_type}" sourceName="Watch" unit="%" value="{value}"'
        ' startDate="2026-01-01 08:00:00 -0500" endDate="2026-01-01 08:00:00 -0500"/>'
        for value in values
    )
    readings = list(AppleHealthProvider().ingest(_zip_payload(f"<HealthData>{records}</HealthData>".encode())))
    assert {r.unit for r in readings} == {"percent"}
    return [r.value for r in readings]


@pytest.mark.parametrize(
    "record_type, exported, stored",
    [
        ("HKQuantityTypeIdentifierOxygenSaturation", "0.97", 97.0),
        ("HKQuantityTypeIdentifierOxygenSaturation", "1", 100.0),
        ("HKQuantityTypeIdentifierWalkingAsymmetryPercentage", "0.07", 7.0),
        ("HKQuantityTypeIdentifierWalkingAsymmetryPercentage", "0", 0.0),
        ("HKQuantityTypeIdentifierAppleWalkingSteadiness", "0.85", 85.0),
    ],
)
def test_ingest_stores_percent_fractions_on_a_0_to_100_scale(record_type, exported, stored):
    assert _ingest_percent_records(record_type, exported) == [pytest.approx(stored)]


def test_ingest_keeps_percent_values_already_on_a_0_to_100_scale():
    assert _ingest_percent_records("HKQuantityTypeIdentifierOxygenSaturation", "97") == [97.0]


def test_ingest_scales_each_percent_record_before_averaging_the_day():
    values = _ingest_percent_records("HKQuantityTypeIdentifierOxygenSaturation", "0.95", "97")

    assert values == [pytest.approx(96.0)]


def test_ingest_never_writes_sleep_data_under_garmins_sleep_score_type():
    # Garmin's sleep_score is a 0-100 quality score; Apple Health's sleep data
    # here is hours-asleep -- a different physical quantity that must never
    # land under the same metric_type (see spec's Metric Mapping section).
    provider = AppleHealthProvider()
    readings = list(provider.ingest(_zip_payload(FIXTURE_XML)))

    metric_types = {r.metric_type for r in readings}
    assert "sleep_score" not in metric_types
    assert "sleep_duration" in metric_types


def test_ingest_skips_unrecognized_record_types_without_erroring():
    provider = AppleHealthProvider()
    readings = list(provider.ingest(_zip_payload(FIXTURE_XML)))

    metric_types = {r.metric_type for r in readings}
    assert "uv_exposure" not in metric_types  # HKQuantityTypeIdentifierUVExposure has no mapping


def test_ingest_produces_naive_utc_midnight_timestamps():
    provider = AppleHealthProvider()
    readings = list(provider.ingest(_zip_payload(FIXTURE_XML)))

    for r in readings:
        assert r.timestamp.tzinfo is None
        assert r.timestamp.hour == 0 and r.timestamp.minute == 0


def test_ingest_buckets_by_local_day_not_utc_day():
    # 22:00 Eastern (-0500) converts to 03:00 UTC the *next* day. Bucketing
    # must still attribute this reading to Jan 1 (the local day it
    # happened), not Jan 2 (the UTC day) -- the bug this test guards
    # against silently shifted every evening reading in negative-UTC-offset
    # timezones onto the wrong day.
    xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<HealthData>
  <Record type="HKQuantityTypeIdentifierStepCount" sourceName="iPhone" unit="count" startDate="2026-01-01 22:00:00 -0500" endDate="2026-01-01 22:30:00 -0500" value="500"/>
</HealthData>"""
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("apple_health_export/export.xml", xml)

    provider = AppleHealthProvider()
    readings = list(provider.ingest(buf.getvalue()))

    assert len(readings) == 1
    assert readings[0].timestamp.date() == date(2026, 1, 1)


def test_apple_health_local_date_uses_the_strings_own_offset_not_utc():
    # Same instant as parse_apple_health_timestamp's UTC-conversion test,
    # but the local calendar date must stay on the string's own day even
    # though UTC conversion would land on the same day here -- exercised
    # properly by test_ingest_buckets_by_local_day_not_utc_day above, which
    # crosses the UTC day boundary.
    assert apple_health_local_date("2026-05-01 07:30:00 -0400") == date(2026, 5, 1)


STEPS = "HKQuantityTypeIdentifierStepCount"
EXERCISE = "HKQuantityTypeIdentifierAppleExerciseTime"
SLEEP = "HKCategoryTypeIdentifierSleepAnalysis"
MINDFUL = "HKCategoryTypeIdentifierMindfulSession"
STAND_HOUR = "HKCategoryTypeIdentifierAppleStandHour"
CORE = "HKCategoryValueSleepAnalysisAsleepCore"
DEEP = "HKCategoryValueSleepAnalysisAsleepDeep"
STOOD = "HKCategoryValueAppleStandHourStood"
IDLE = "HKCategoryValueAppleStandHourIdle"


def _record(record_type: str, source: str | None, start: str, end: str, value: object = "", offset: str = "-0500") -> str:
    """start/end are "HH:MM" on 2026-01-02, or "YYYY-MM-DD HH:MM" in full."""
    def stamp(moment: str) -> str:
        return f"{moment if ' ' in moment else '2026-01-02 ' + moment}:00 {offset}"

    source_attr = "" if source is None else f'sourceName="{source}" '
    return (
        f'<Record type="{record_type}" {source_attr}'
        f'startDate="{stamp(start)}" endDate="{stamp(end)}" value="{value}"/>'
    )


def _ingest(*records: str) -> dict[tuple[str, date], float]:
    xml = f'<?xml version="1.0" encoding="UTF-8"?><HealthData>{"".join(records)}</HealthData>'
    readings = AppleHealthProvider().ingest(_zip_payload(xml.encode()))
    return {(r.metric_type, r.timestamp.date()): r.value for r in readings}


JAN_2 = date(2026, 1, 2)


def test_ingest_counts_fully_overlapping_steps_from_two_sources_once():
    result = _ingest(
        _record(STEPS, "Oura", "08:00", "20:00", 7500),
        _record(STEPS, "Connect", "08:00", "20:00", 8000),
    )

    assert result == {("steps", JAN_2): 8000.0}


def test_ingest_counts_same_sleep_from_two_sources_once():
    result = _ingest(
        _record(SLEEP, "Connect", "01:00", "07:00", CORE),
        _record(SLEEP, "Oura", "01:00", "07:00", CORE),
    )

    assert result == {("sleep_duration", JAN_2): 6.0}


def test_ingest_counts_only_the_higher_rate_source_where_steps_partly_overlap():
    # 10:00-10:30 phone only (500), 10:30-11:00 phone at 1000/h beats the
    # watch's 600/h (500), 11:00-11:30 watch only (300).
    result = _ingest(
        _record(STEPS, "iPhone", "10:00", "11:00", 1000),
        _record(STEPS, "Watch", "10:30", "11:30", 600),
    )

    assert result == {("steps", JAN_2): 1300.0}


def test_ingest_keeps_steps_from_sources_covering_different_times():
    result = _ingest(
        _record(STEPS, "iPhone", "08:00", "09:00", 1201),
        _record(STEPS, "Watch", "09:00", "10:07", 733),  # touching is not overlapping
        _record(STEPS, "Watch", "15:00", "16:00", 2500),
    )

    assert result == {("steps", JAN_2): 4434.0}


def test_ingest_resolves_three_overlapping_step_sources():
    # Watch leads 10:00-11:00 (1200), then Ring 11:00-12:00 (900); the
    # phone is slower than one of them throughout.
    result = _ingest(
        _record(STEPS, "iPhone", "10:00", "12:00", 1000),
        _record(STEPS, "Watch", "10:00", "11:00", 1200),
        _record(STEPS, "Ring", "10:30", "12:00", 1350),
    )

    assert result == {("steps", JAN_2): 2100.0}


def test_ingest_still_adds_overlapping_steps_from_the_same_source():
    result = _ingest(
        _record(STEPS, "Watch", "10:00", "11:00", 300),
        _record(STEPS, "Watch", "10:00", "11:00", 400),
        _record(STEPS, "iPhone", "10:00", "11:00", 600),
    )

    assert result == {("steps", JAN_2): 700.0}  # 300 + 400 together beat 600


def test_ingest_counts_overlapping_exercise_minutes_once():
    result = _ingest(
        _record(EXERCISE, "Watch", "10:00", "10:30", 30),
        _record(EXERCISE, "Connect", "10:00", "10:30", 24),
        _record(EXERCISE, "Connect", "18:00", "18:10", 10),
    )

    assert result == {("exercise_minutes", JAN_2): 40.0}


def test_ingest_keeps_the_value_of_zero_length_step_records():
    result = _ingest(
        _record(STEPS, "iPhone", "10:30", "10:30", 50),
        _record(STEPS, "iPhone", "12:00", "12:00", 7),
        _record(STEPS, "iPhone", "12:00", "12:00", 8),
        _record(STEPS, "Watch", "10:00", "11:00", 600),
    )

    assert result == {("steps", JAN_2): 665.0}


def test_ingest_counts_zero_length_step_records_at_the_same_instant_once():
    result = _ingest(
        _record(STEPS, "iPhone", "10:30", "10:30", 50),
        _record(STEPS, "Watch", "10:30", "10:30", 60),
    )

    assert result == {("steps", JAN_2): 60.0}


def test_ingest_treats_records_without_a_source_name_as_one_more_source():
    result = _ingest(
        _record(STEPS, None, "10:00", "11:00", 500),
        _record(STEPS, "Watch", "10:00", "11:00", 800),
        _record(STEPS, None, "12:00", "13:00", 100),
        _record(STEPS, None, "12:00", "13:00", 100),
    )

    assert result == {("steps", JAN_2): 1000.0}


def test_ingest_compares_steps_by_instant_when_utc_offsets_differ():
    # 10:00-11:00 at -0500 is 09:00-10:00 at -0600: the same hour.
    result = _ingest(
        _record(STEPS, "iPhone", "10:00", "11:00", 900, offset="-0500"),
        _record(STEPS, "Watch", "09:00", "10:00", 1000, offset="-0600"),
    )

    assert result == {("steps", JAN_2): 1000.0}


def test_ingest_unions_overnight_sleep_stages_across_sources():
    # Watch 23:00-03:00 and 04:00-06:00, ring 22:30-05:00 as one block:
    # asleep 22:30-06:00. All end on the morning of Jan 2.
    result = _ingest(
        _record(SLEEP, "Watch", "2026-01-01 23:00", "03:00", CORE),
        _record(SLEEP, "Watch", "03:00", "04:00", "HKCategoryValueSleepAnalysisAwake"),
        _record(SLEEP, "Watch", "04:00", "06:00", DEEP),
        _record(SLEEP, "Ring", "2026-01-01 22:30", "05:00", CORE),
    )

    assert result == {("sleep_duration", JAN_2): 7.5}


def test_ingest_unions_overlapping_sleep_within_one_source():
    result = _ingest(
        _record(SLEEP, "Watch", "01:00", "05:00", CORE),
        _record(SLEEP, "Watch", "02:00", "03:00", DEEP),  # nested: must not pull the end back
        _record(SLEEP, "Watch", "04:00", "06:00", CORE),
    )

    assert result == {("sleep_duration", JAN_2): 5.0}


def test_ingest_unions_overlapping_mindful_sessions():
    result = _ingest(
        _record(MINDFUL, "Watch", "08:00", "08:10"),
        _record(MINDFUL, "Calm", "08:05", "08:20"),
        _record(MINDFUL, "Calm", "20:00", "20:05"),
    )

    assert result == {("mindful_minutes", JAN_2): 25.0}


def test_ingest_counts_each_stood_hour_once():
    result = _ingest(
        _record(STAND_HOUR, "Watch", "09:00", "10:00", STOOD),
        _record(STAND_HOUR, "Old Watch", "09:00", "10:00", STOOD),
        _record(STAND_HOUR, "Old Watch", "10:00", "11:00", IDLE),
        _record(STAND_HOUR, "Watch", "10:00", "11:00", STOOD),
        _record(STAND_HOUR, "Watch", "11:00", "12:00", IDLE),
    )

    assert result == {("stand_hours", JAN_2): 2.0}


def test_ingest_keeps_both_stood_hours_when_clocks_go_back():
    # 01:00 happens twice on 2026-11-01 in US Eastern; they are two hours.
    result = _ingest(
        _record(STAND_HOUR, "Watch", "2026-11-01 01:00", "2026-11-01 01:59", STOOD, offset="-0400"),
        _record(STAND_HOUR, "Watch", "2026-11-01 01:00", "2026-11-01 01:59", STOOD, offset="-0500"),
    )

    assert result == {("stand_hours", date(2026, 11, 1)): 2.0}


def test_ingest_leaves_point_in_time_metrics_averaged_across_sources():
    result = _ingest(
        _record("HKQuantityTypeIdentifierRestingHeartRate", "Watch", "07:00", "07:00", 50),
        _record("HKQuantityTypeIdentifierRestingHeartRate", "Ring", "07:00", "07:00", 56),
    )

    assert result == {("resting_hr", JAN_2): 53.0}


def test_ingest_single_source_totals_match_plain_sums_exactly():
    # Awkward durations and overlapping records: any rate * time round trip
    # would leave float drift such as 9652.999999999998.
    steps = [("08:00", "08:07", 613), ("08:03", "08:14", 1009), ("09:01", "09:01", 31), ("10:00", "17:13", 8000)]
    minutes = [("08:00", "08:07", 0.1), ("08:07", "08:10", 0.2), ("09:00", "09:07", 0.3)]

    result = _ingest(
        *[_record(STEPS, "Watch", start, end, value) for start, end, value in steps],
        *[_record(EXERCISE, "Watch", start, end, value) for start, end, value in minutes],
        _record(SLEEP, "Watch", "00:10", "01:17", CORE),
        _record(SLEEP, "Watch", "01:17", "04:36", DEEP),
        _record(MINDFUL, "Watch", "08:00", "08:07"),
        _record(MINDFUL, "Watch", "09:00", "09:11"),
    )

    assert result == {
        ("steps", JAN_2): 9653.0,
        ("exercise_minutes", JAN_2): sum([0.1, 0.2, 0.3]),
        ("sleep_duration", JAN_2): 67 / 60 + 199 / 60,
        ("mindful_minutes", JAN_2): 18.0,
    }
