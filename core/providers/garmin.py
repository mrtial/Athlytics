from __future__ import annotations

import logging
import sqlite3
import time as time_module
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Callable

from garminconnect import (
    Garmin,
    GarminConnectAuthenticationError,
    GarminConnectTooManyRequestsError,
)

from core.errors import UserMessageError
from core.providers.base import RateLimitError
from core.providers.normalize import normalize_activity_type
from core.security.credentials import CredentialStore
from core.storage.models import (
    Activity,
    ActivityLap,
    MetricReading,
    SleepRestlessMoment,
    SleepSession,
    SleepStageSegment,
)

logger = logging.getLogger(__name__)

STAGE_CODE_TO_NAME: dict[float, str] = {0.0: "deep", 1.0: "light", 2.0: "rem", 3.0: "awake"}

GARMIN_METRIC_TYPES: list[str] = [
    "resting_hr",
    "hrv",
    "vo2max",
    "body_battery",
    "weight",
    "sleep_score",
    "sleep_duration",
    "steps",
    "stress",
    "respiration",
    "spo2",
    "training_load",
    "race_predictor_5k",
    "race_predictor_10k",
    "race_predictor_half_marathon",
    "race_predictor_marathon",
    "activity_duration",
    "activity_distance",
    "activity_calories",
]

SYNC_RESYNC_GRACE_DAYS = 3  # re-walk the trailing 3 days on every sync so a
                            # provider value that arrives a day or two late
                            # (e.g. Garmin's resting_hr lag, or an overnight
                            # sleep summary that finalizes after this
                            # provider's own checkpoint has already moved
                            # past it) still gets picked up instead of being
                            # skipped forever. Duplicated from
                            # mcp_server.server/app.sync's identical
                            # constant of the same name rather than imported
                            # from either -- both of those modules import
                            # GarminProvider from here, so importing back
                            # from them would be a cycle, and this module
                            # has no lower-level shared home for the
                            # constant to live instead.

ACTIVITY_HYDRATION_MAX_BACKFILL_DAYS = 90  # first-run cap for lap hydration: one
                                           # get_activity_splits call per activity,
                                           # so an unbounded since= would issue
                                           # hundreds of sequential calls (same
                                           # livelock risk as sleep hydration).

ACTIVITY_DETAIL_PACE_SECONDS = 0.5  # pause between per-activity detail calls

SLEEP_HYDRATION_MAX_BACKFILL_DAYS = 30  # first-run cap: sleep hydration is
                                         # one Garmin API call per day (unlike
                                         # Tonal's single bulk fetch), so an
                                         # unbounded since= here would issue
                                         # thousands of sequential calls on a
                                         # brand-new connection's first sync
                                         # -- app.sync's BACKFILL_LOOKBACK_DAYS
                                         # is 3650 days, and with no
                                         # sleep-detail checkpoint yet that
                                         # would otherwise become ~3650
                                         # sequential get_sleep_data() calls
                                         # on the first background sync.
                                         # Deeper history stays reachable on
                                         # demand via the
                                         # refetch_garmin_sleep_detail_range
                                         # MCP tool.


class GarminAuthError(Exception):
    """Raised when Garmin authentication fails, requires MFA this headless
    context cannot complete, or no credentials are configured yet.

    Distinct from RateLimitError: an auth failure is not retryable with
    backoff. A later Dashboard plan catches this to surface a sync-status
    panel prompting the user to reconnect, per the design doc's Error
    Handling section ("Garmin auth failures and MFA challenges are
    surfaced in a sync-status panel, not silently retried forever").
    """


class GarminMfaRequired(GarminAuthError, UserMessageError):
    """Raised when Garmin's login stops for an MFA/2FA code.

    Carries the live, partially-authenticated `Garmin` client and the
    `client_state` its `resume_login(client_state, mfa_code)` needs to
    finish -- that session state lives only on this in-memory object and
    can't be reconstructed from credentials alone, so the caller (an HTTP
    route) must keep it alive server-side between the request that
    triggers this and the follow-up request carrying the user's code (see
    complete_garmin_mfa).
    """

    def __init__(self, client, client_state):
        super().__init__(
            "Garmin requires an MFA/2FA code to complete login; enter the "
            "code sent to your phone to finish connecting."
        )
        self.client = client
        self.client_state = client_state


class GarminProvider:
    name = "garmin"

    def __init__(
        self,
        credential_store: CredentialStore,
        token_cache_dir: Path,
        garmin_client_factory: Callable[..., Garmin] = Garmin,
    ):
        credentials = credential_store.load()
        if credentials is None:
            raise GarminAuthError("no Garmin credentials configured; connect a data source first")

        self._client = garmin_client_factory(
            credentials["email"], credentials["password"], return_on_mfa=True
        )
        try:
            needs_mfa, client_state = self._client.login(str(token_cache_dir))
        except GarminConnectAuthenticationError as exc:
            raise GarminAuthError(f"Garmin authentication failed: {exc}") from exc

        if needs_mfa:
            raise GarminMfaRequired(self._client, client_state)

        self._race_predictor_cache: dict[tuple[date, date], list[MetricReading]] = {}
        self._activities_cache: dict[tuple[date, date], list[MetricReading]] = {}
        self._activity_records_cache: dict[tuple[date, date], list[Activity]] = {}
        self._sleep_cache: dict[tuple[date, date], list[MetricReading]] = {}

        self._registry: dict[str, Callable[[date, date], list[MetricReading]]] = {
            "resting_hr": self._fetch_resting_hr,
            "hrv": self._fetch_hrv,
            "vo2max": self._fetch_vo2max,
            "body_battery": self._fetch_body_battery,
            "weight": self._fetch_weight,
            "sleep_score": lambda s, e: self._fetch_sleep("sleep_score", s, e),
            "sleep_duration": lambda s, e: self._fetch_sleep("sleep_duration", s, e),
            "steps": self._fetch_steps,
            "stress": self._fetch_stress,
            "respiration": self._fetch_respiration,
            "spo2": self._fetch_spo2,
            "training_load": self._fetch_training_load,
            "race_predictor_5k": lambda s, e: self._fetch_race_predictor("race_predictor_5k", s, e),
            "race_predictor_10k": lambda s, e: self._fetch_race_predictor("race_predictor_10k", s, e),
            "race_predictor_half_marathon": lambda s, e: self._fetch_race_predictor(
                "race_predictor_half_marathon", s, e
            ),
            "race_predictor_marathon": lambda s, e: self._fetch_race_predictor("race_predictor_marathon", s, e),
            "activity_duration": lambda s, e: self._fetch_activity_metric("activity_duration", s, e),
            "activity_distance": lambda s, e: self._fetch_activity_metric("activity_distance", s, e),
            "activity_calories": lambda s, e: self._fetch_activity_metric("activity_calories", s, e),
        }

    def _fetch_single_day_metric(
        self,
        garmin_method: Callable[[str], object],
        parse_fn: Callable[[object, date], list[MetricReading]],
        start: date,
        end: date,
    ) -> list[MetricReading]:
        """Shared driver for Garmin endpoints that only accept one date at a
        time (no start/end range parameter). Loops one calendar day at a
        time across [start, end], calling garmin_method(day.isoformat())
        and parse_fn(raw_response, day) for each, concatenating results."""
        readings: list[MetricReading] = []
        day = start
        while day <= end:
            try:
                raw = self._call(garmin_method, day.isoformat())
                if raw:
                    readings.extend(parse_fn(raw, day))
            except (RateLimitError, GarminAuthError):
                raise
            except Exception as exc:
                logger.debug("Skipping unrecorded/error day %s for %s: %s", day, getattr(garmin_method, "__name__", str(garmin_method)), exc)
            day += timedelta(days=1)
        return readings

    @staticmethod
    def _parse_resting_hr(raw: list[dict] | dict) -> list[MetricReading]:
        """Map get_rhr_daily() or get_rhr_day() response to MetricReading list."""
        if isinstance(raw, dict):
            metric_list = (
                raw.get("allMetrics", {}).get("metricsMap", {}).get("WELLNESS_RESTING_HEART_RATE")
                or raw.get("allMetrics", {}).get("metricsMap", {}).get("RESTING_HEART_RATE")
                or []
            )
            if not metric_list and raw.get("restingHeartRate") is not None:
                cdate = raw.get("calendarDate") or raw.get("statisticsStartDate")
                if cdate:
                    metric_list = [{"calendarDate": cdate, "value": raw.get("restingHeartRate")}]
            raw = metric_list

        readings = []
        for entry in raw:
            calendar_date = entry.get("calendarDate")
            rhr_value = entry.get("restingHeartRate") or entry.get("value")
            if calendar_date is None or rhr_value is None:
                continue
            readings.append(
                MetricReading(
                    source="garmin",
                    metric_type="resting_hr",
                    timestamp=datetime.combine(date.fromisoformat(calendar_date), time.min),
                    value=float(rhr_value),
                    unit="bpm",
                )
            )
        return readings

    def _fetch_resting_hr(self, start: date, end: date) -> list[MetricReading]:
        if hasattr(self._client, "get_rhr_daily"):
            raw = self._call(self._client.get_rhr_daily, start.isoformat(), end.isoformat())
            return self._parse_resting_hr(raw)
        return self._fetch_single_day_metric(
            self._client.get_rhr_day, lambda r, d: self._parse_resting_hr(r), start, end
        )

    @staticmethod
    def _parse_hrv(raw: dict | None) -> list[MetricReading]:
        """Map get_hrv_data_range() or get_hrv_data() response to MetricReading list."""
        if raw is None or not isinstance(raw, dict):
            return []
        entries = raw.get("hrvSummaries")
        if entries is None and "hrvSummary" in raw:
            entries = [raw["hrvSummary"]] if raw["hrvSummary"] else []
        elif entries is None:
            entries = []

        readings = []
        for entry in entries:
            calendar_date = entry.get("calendarDate")
            hrv_value = entry.get("lastNightAvg")
            if calendar_date is None or hrv_value is None:
                continue
            readings.append(
                MetricReading(
                    source="garmin",
                    metric_type="hrv",
                    timestamp=datetime.combine(date.fromisoformat(calendar_date), time.min),
                    value=float(hrv_value),
                    unit="ms",
                )
            )
        return readings

    def _fetch_hrv(self, start: date, end: date) -> list[MetricReading]:
        if hasattr(self._client, "get_hrv_data_range"):
            raw = self._call(self._client.get_hrv_data_range, start.isoformat(), end.isoformat())
            return self._parse_hrv(raw)
        return self._fetch_single_day_metric(
            self._client.get_hrv_data, lambda r, d: self._parse_hrv(r), start, end
        )

    @staticmethod
    def _parse_vo2max(raw: dict | list, day: date | None = None) -> list[MetricReading]:
        """Map get_max_metrics_range(), get_max_metrics(), or get_training_status() response to MetricReading list."""
        if not raw:
            return []
        if isinstance(raw, dict) and "mostRecentVO2Max" in raw:
            generic = raw.get("mostRecentVO2Max", {}).get("generic") or {}
            val = generic.get("vo2MaxPreciseValue") or generic.get("vo2MaxValue")
            cdate_str = generic.get("calendarDate")
            if val is not None:
                ts_date = date.fromisoformat(cdate_str) if cdate_str else (day or date.today())
                return [
                    MetricReading(
                        source="garmin",
                        metric_type="vo2max",
                        timestamp=datetime.combine(ts_date, time.min),
                        value=float(val),
                        unit="ml/kg/min",
                    )
                ]

        if isinstance(raw, dict):
            entries = raw.get("generic") or [raw]
        else:
            entries = raw
        readings = []
        for entry in entries:
            calendar_date = entry.get("calendarDate")
            vo2max_value = entry.get("vo2MaxValue") or entry.get("vo2MaxPreciseValue")
            if calendar_date is None or vo2max_value is None:
                continue
            readings.append(
                MetricReading(
                    source="garmin",
                    metric_type="vo2max",
                    timestamp=datetime.combine(date.fromisoformat(calendar_date), time.min),
                    value=float(vo2max_value),
                    unit="ml/kg/min",
                )
            )
        return readings

    def _fetch_vo2max(self, start: date, end: date) -> list[MetricReading]:
        if hasattr(self._client, "get_max_metrics_range"):
            raw = self._call(self._client.get_max_metrics_range, start.isoformat(), end.isoformat())
            res = self._parse_vo2max(raw)
            if res:
                return res
        if hasattr(self._client, "get_training_status"):
            return self._fetch_single_day_metric(
                self._client.get_training_status, lambda r, d: self._parse_vo2max(r, d), start, end
            )
        return self._fetch_single_day_metric(
            self._client.get_max_metrics, lambda r, d: self._parse_vo2max(r, d), start, end
        )

    @staticmethod
    def _parse_body_battery(raw: list[dict] | dict) -> list[MetricReading]:
        """Map get_body_battery()'s response to MetricReading list."""
        if not raw:
            return []
        if isinstance(raw, dict):
            raw = [raw]
        readings = []
        for day_entry in raw:
            # Legacy format: bodyBatteryValues
            intraday = day_entry.get("bodyBatteryValues") or []
            for point in intraday:
                raw_timestamp = point.get("timestamp")
                value = point.get("value")
                if raw_timestamp is None or value is None:
                    continue
                if isinstance(raw_timestamp, str):
                    ts = datetime.fromisoformat(raw_timestamp)
                    if ts.tzinfo is not None:
                        ts = ts.astimezone(timezone.utc).replace(tzinfo=None)
                else:
                    ts = raw_timestamp
                readings.append(
                    MetricReading(
                        source="garmin",
                        metric_type="body_battery",
                        timestamp=ts,
                        value=float(value),
                        unit="percent",
                    )
                )

            # Modern format: bodyBatteryValuesArray: [[epoch_ms, level], ...]
            arr = day_entry.get("bodyBatteryValuesArray") or []
            for item in arr:
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    ts_ms, val = item[0], item[1]
                    if val is not None and ts_ms is not None:
                        ts = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).replace(tzinfo=None)
                        readings.append(
                            MetricReading(
                                source="garmin",
                                metric_type="body_battery",
                                timestamp=ts,
                                value=float(val),
                                unit="percent",
                            )
                        )
        return readings

    def _fetch_body_battery(self, start: date, end: date) -> list[MetricReading]:
        raw = self._call(self._client.get_body_battery, start.isoformat(), end.isoformat())
        return self._parse_body_battery(raw)

    @staticmethod
    def _parse_weight(raw: dict) -> list[MetricReading]:
        """Map get_body_composition()'s response to MetricReading list."""
        entries = raw.get("dateWeightList") or []
        readings = []
        for entry in entries:
            calendar_date = entry.get("calendarDate")
            weight_raw = entry.get("weight")
            if calendar_date is None or weight_raw is None:
                continue
            weight_kg = float(weight_raw) / 1000.0
            readings.append(
                MetricReading(
                    source="garmin",
                    metric_type="weight",
                    timestamp=datetime.combine(date.fromisoformat(calendar_date), time.min),
                    value=weight_kg,
                    unit="kg",
                )
            )
        return readings

    def _fetch_weight(self, start: date, end: date) -> list[MetricReading]:
        raw = self._call(self._client.get_body_composition, start.isoformat(), end.isoformat())
        return self._parse_weight(raw)

    @staticmethod
    def _parse_sleep(raw: list[dict] | dict) -> list[MetricReading]:
        """Map get_sleep_daily() or get_sleep_data() response to MetricReading
        list: a sleep_score reading and/or a sleep_duration reading per day,
        each independently skipped if its source field is missing/null."""
        if not raw:
            return []
        if isinstance(raw, dict):
            dto = raw.get("dailySleepDTO") or raw
            raw = [dto]
        readings = []
        for entry in raw:
            calendar_date = entry.get("calendarDate")
            if calendar_date is None:
                continue
            timestamp = datetime.combine(date.fromisoformat(calendar_date), time.min)

            overall_score_obj = (
                entry.get("overallSleepScore")
                or entry.get("sleepScores", {}).get("overall")
                or entry.get("sleepScore")
            )
            if isinstance(overall_score_obj, dict):
                sleep_score = overall_score_obj.get("value")
            else:
                sleep_score = overall_score_obj
            if sleep_score is not None:
                readings.append(
                    MetricReading(
                        source="garmin",
                        metric_type="sleep_score",
                        timestamp=timestamp,
                        value=float(sleep_score),
                        unit="score",
                    )
                )

            total_sleep_seconds = entry.get("totalSleepSeconds")
            if total_sleep_seconds is not None:
                readings.append(
                    MetricReading(
                        source="garmin",
                        metric_type="sleep_duration",
                        timestamp=timestamp,
                        value=float(total_sleep_seconds) / 3600.0,  # seconds -> hours, matching apple_health's sleep_duration unit
                        unit="hr",
                    )
                )
        return readings

    @staticmethod
    def _parse_sleep_session(raw: dict, source_id_prefix: str) -> SleepSession | None:
        """Map get_sleep_data()'s rich per-day response to a SleepSession.
        Distinct from _parse_sleep (which reads the summary get_sleep_daily()
        shape) -- several field names differ between the two endpoints, see
        docs/superpowers/plans/2026-09-20-garmin-sleep-detail.md Task 3's
        field-mapping table."""
        dto = raw.get("dailySleepDTO") or {}
        calendar_date = dto.get("calendarDate")
        if calendar_date is None:
            return None

        def _ms_to_dt(ms):
            return (
                datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).replace(tzinfo=None)
                if ms is not None
                else None
            )

        scores = dto.get("sleepScores") or {}

        def _score_value(key):
            return (scores.get(key) or {}).get("value")

        def _score_qualifier(key):
            return (scores.get(key) or {}).get("qualifierKey")

        need = dto.get("sleepNeed") or {}
        d = date.fromisoformat(calendar_date)

        return SleepSession(
            id=f"{source_id_prefix}:{calendar_date}",
            calendar_date=d,
            sleep_start_utc=_ms_to_dt(dto.get("sleepStartTimestampGMT")),
            sleep_end_utc=_ms_to_dt(dto.get("sleepEndTimestampGMT")),
            sleep_start_local=_ms_to_dt(dto.get("sleepStartTimestampLocal")),
            sleep_end_local=_ms_to_dt(dto.get("sleepEndTimestampLocal")),
            total_sleep_seconds=dto.get("sleepTimeSeconds"),
            nap_time_seconds=dto.get("napTimeSeconds"),
            deep_sleep_seconds=dto.get("deepSleepSeconds"),
            light_sleep_seconds=dto.get("lightSleepSeconds"),
            rem_sleep_seconds=dto.get("remSleepSeconds"),
            awake_sleep_seconds=dto.get("awakeSleepSeconds"),
            unmeasurable_sleep_seconds=dto.get("unmeasurableSleepSeconds"),
            awake_count=dto.get("awakeCount"),
            restless_moments_count=raw.get("restlessMomentsCount"),
            avg_sleep_stress=dto.get("avgSleepStress"),
            avg_heart_rate=dto.get("avgHeartRate"),
            avg_overnight_hrv=raw.get("avgOvernightHrv"),
            avg_respiration=dto.get("averageRespirationValue"),
            lowest_respiration=dto.get("lowestRespirationValue"),
            highest_respiration=dto.get("highestRespirationValue"),
            overall_score=_score_value("overall"),
            overall_score_qualifier=_score_qualifier("overall"),
            duration_qualifier=_score_qualifier("totalDuration"),
            stress_qualifier=_score_qualifier("stress"),
            awake_count_qualifier=_score_qualifier("awakeCount"),
            restlessness_qualifier=_score_qualifier("restlessness"),
            rem_percentage=_score_value("remPercentage"),
            rem_percentage_qualifier=_score_qualifier("remPercentage"),
            light_percentage=_score_value("lightPercentage"),
            light_percentage_qualifier=_score_qualifier("lightPercentage"),
            deep_percentage=_score_value("deepPercentage"),
            deep_percentage_qualifier=_score_qualifier("deepPercentage"),
            sleep_need_baseline_minutes=need.get("baseline"),
            sleep_need_actual_minutes=need.get("actual"),
            sleep_need_feedback=need.get("feedback"),
            score_feedback=dto.get("sleepScoreFeedback"),
            score_insight=dto.get("sleepScoreInsight"),
            score_personalized_insight=dto.get("sleepScorePersonalizedInsight"),
            created_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )

    @staticmethod
    def _parse_sleep_stage_segments(raw: dict, session_id: str) -> list[SleepStageSegment]:
        segments = []
        for i, entry in enumerate(raw.get("sleepLevels") or []):
            stage = STAGE_CODE_TO_NAME.get(entry.get("activityLevel"))
            start_str, end_str = entry.get("startGMT"), entry.get("endGMT")
            if stage is None or start_str is None or end_str is None:
                continue
            start = datetime.fromisoformat(start_str)
            end = datetime.fromisoformat(end_str)
            segments.append(
                SleepStageSegment(
                    id=f"{session_id}:{i}", sleep_session_id=session_id, segment_index=i,
                    stage=stage, start_utc=start, end_utc=end,
                    duration_seconds=(end - start).total_seconds(),
                )
            )
        return segments

    @staticmethod
    def _parse_sleep_restless_moments(raw: dict, session_id: str) -> list[SleepRestlessMoment]:
        moments = []
        for entry in raw.get("sleepRestlessMoments") or []:
            ms, value = entry.get("startGMT"), entry.get("value")
            if ms is None or value is None:
                continue
            moments.append(
                SleepRestlessMoment(
                    sleep_session_id=session_id,
                    occurred_at_utc=datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).replace(tzinfo=None),
                    value=int(value),
                )
            )
        return moments

    def _fetch_sleep(self, metric_type: str, start: date, end: date) -> list[MetricReading]:
        """Shared fetch for sleep_score and sleep_duration: both are derived
        from the same underlying get_sleep_daily()/get_sleep_data() response,
        so it's fetched and parsed once per (start, end) and cached, then
        filtered down to the requested metric_type -- same pattern as
        _fetch_race_predictor and _fetch_activity_metric below."""
        cache_key = (start, end)
        if cache_key not in self._sleep_cache:
            if hasattr(self._client, "get_sleep_daily"):
                raw = self._call(self._client.get_sleep_daily, start.isoformat(), end.isoformat())
                self._sleep_cache[cache_key] = self._parse_sleep(raw)
            else:
                self._sleep_cache[cache_key] = self._fetch_single_day_metric(
                    self._client.get_sleep_data, lambda r, d: self._parse_sleep(r), start, end
                )
        return [r for r in self._sleep_cache[cache_key] if r.metric_type == metric_type]

    def hydrate_recent_sleep(self, conn: sqlite3.Connection, since: date, until: date | None = None) -> dict:
        """Fetch and persist rich per-night sleep detail (session + stage
        timeline + restlessness events) for every day from `since` through
        `until` (defaults to today). A genuinely separate fetch from
        _fetch_sleep/_parse_sleep -- see this file's module docstring /
        docs/superpowers/specs/2026-09-20-garmin-sleep-detail-design.md
        Section 2 for why the two can't share a cache or call pattern."""
        from core.storage import repository

        nights = 0
        segments_total = 0
        moments_total = 0
        day = since
        until = until or date.today()
        while day <= until:
            try:
                raw = self._call(self._client.get_sleep_data, day.isoformat())
                if not raw:
                    day += timedelta(days=1)
                    continue
                session = self._parse_sleep_session(raw, source_id_prefix=self.name)
                if session is None:
                    day += timedelta(days=1)
                    continue
                segments = self._parse_sleep_stage_segments(raw, session_id=session.id)
                moments = self._parse_sleep_restless_moments(raw, session_id=session.id)

                repository.upsert_sleep_session(conn, session)
                repository.replace_sleep_stage_segments(conn, session.id, segments)
                repository.replace_sleep_restless_moments(conn, session.id, moments)

                nights += 1
                segments_total += len(segments)
                moments_total += len(moments)
            except (RateLimitError, GarminAuthError):
                raise
            except Exception:
                logger.warning("failed to hydrate sleep detail for %s", day, exc_info=True)
            day += timedelta(days=1)

        return {"nights": nights, "segments": segments_total, "restless_moments": moments_total}

    def sync_hydration(self, conn: sqlite3.Connection, start_date: date, end_date: date, force_full_history: bool) -> str:
        """Checkpoint-driven wrapper around hydrate_recent_sleep -- the
        single call site both Garmin sync entry points must use
        (mcp_server.server.sync_garmin_data, and app.sync.perform_sync_pass's
        own background/manual sync pass), so rich per-night sleep detail
        (session, stage-timeline segments, restless-moment events) always
        gets hydrated after *any* Garmin sync, not just an MCP-triggered
        one -- mirroring TonalProvider.sync_hydration, whose docstring
        documents a real regression from a hydration step existing only on
        one of two sync entry points (a background pass silently skipped
        it because it predated that method and only called
        sync_all_metrics). Without this method wired into both entry
        points the same way, sleep_session/segment/restless-moment rows
        would only ever get populated when someone calls the
        sync_garmin_data MCP tool directly -- never from the app's normal
        scheduled/background sync.

        Returns a short human-readable status string, matching
        sync_all_metrics's results-dict value convention -- callers should
        record it the same way (e.g. results["garmin_sleep_detail"] = ...).
        """
        from core.storage import repository

        if force_full_history:
            return "skipped (full history sync)"
        checkpoint = repository.get_checkpoint(conn, "garmin", "garmin_sleep_detail")
        # Unlike Tonal's sync_hydration (which only re-walks the checkpoint
        # day itself), Garmin sleep summaries can finalize a day or two
        # after the fact -- the same reason the regular Garmin metric sync
        # already re-walks a trailing grace window (see
        # SYNC_RESYNC_GRACE_DAYS / sync_all_metrics's resync_grace_days) --
        # so re-hydrating just the checkpoint day isn't enough here.
        #
        # Also clamp to SLEEP_HYDRATION_MAX_BACKFILL_DAYS regardless of how
        # far back start_date reaches: a first-ever hydration (no
        # checkpoint yet) with app.sync's 3650-day backfill_start would
        # otherwise walk ~3650 individual get_sleep_data() calls and risk a
        # rate-limit livelock (see SLEEP_HYDRATION_MAX_BACKFILL_DAYS's
        # docstring).
        hydrate_since = max(
            start_date,
            end_date - timedelta(days=SLEEP_HYDRATION_MAX_BACKFILL_DAYS),
            (checkpoint - timedelta(days=SYNC_RESYNC_GRACE_DAYS)) if checkpoint else date.min,
        )
        try:
            hydration = self.hydrate_recent_sleep(conn, since=hydrate_since)
            repository.set_checkpoint(conn, "garmin", "garmin_sleep_detail", end_date)
            nights_word = "night" if hydration["nights"] == 1 else "nights"
            return (
                f"{hydration['nights']} {nights_word} "
                f"({hydration['segments']} stage segments, "
                f"{hydration['restless_moments']} restless moments)"
            )
        except Exception as exc:
            # Isolate hydration failures (rate limits, auth errors,
            # unexpected per-day parse errors that escaped
            # hydrate_recent_sleep's own per-day try/except) from a good
            # sync_all_metrics pass -- don't let a hydration error discard
            # that. Leave the checkpoint untouched so the next sync retries
            # this window.
            logger.warning("Garmin sleep-detail hydration failed", exc_info=True)
            return f"hydration failed: {exc}"

    @staticmethod
    def _parse_activity_series(raw: dict | None) -> list[dict]:
        """Map get_activity_details() into per-sample dicts in neutral units.

        Descriptors name each metric's column; a metric the device or sport does
        not record (power on a bike without a meter, cadence on a hike) is simply
        absent and stays None in every sample.
        """
        if not isinstance(raw, dict):
            return []
        index = {m.get("key"): m.get("metricsIndex") for m in raw.get("metricDescriptors") or []}
        columns = {
            "elapsed_s": "sumDuration",
            "distance_m": "sumDistance",
            "heart_rate": "directHeartRate",
            "speed_mps": "directSpeed",
            "cadence_spm": "directDoubleCadence",
            "power_watts": "directPower",
            "elevation_m": "directElevation",
        }
        samples = []
        for row in raw.get("activityDetailMetrics") or []:
            values = row.get("metrics") or []

            def value_of(key: str) -> float | None:
                i = index.get(key)
                if i is None or i >= len(values) or values[i] is None:
                    return None
                return float(values[i])

            sample = {name: value_of(key) for name, key in columns.items()}
            if sample["elapsed_s"] is not None:
                samples.append(sample)
        return samples

    def fetch_activity_series(self, raw_activity_id: str) -> list[dict]:
        """Live-fetch the full-resolution time series for one activity (never stored)."""
        return self._parse_activity_series(self._call(self._client.get_activity_details, raw_activity_id, 2000, 0))

    def hydrate_activity_laps(self, conn: sqlite3.Connection, since: date, until: date | None = None) -> dict:
        """Fetch and persist laps for every Garmin activity in [since, until]
        that has none yet. Never-hydrated activities only, so a repeat call is
        free. Rate-limit and auth errors propagate (the caller leaves its
        checkpoint untouched so the window is retried); any other per-activity
        failure is logged and skipped so one bad activity cannot discard the rest."""
        from core.storage import repository

        until = until or date.today()
        activities = 0
        laps_total = 0
        for activity_id, raw_activity_id in repository.get_activity_ids_missing_laps(conn, self.name, since, until):
            try:
                raw = self._call(self._client.get_activity_splits, raw_activity_id)
                laps = self._parse_activity_laps(raw, activity_id=activity_id)
                if laps:
                    repository.replace_activity_laps(conn, activity_id, laps)
                    activities += 1
                    laps_total += len(laps)
            except (RateLimitError, GarminAuthError):
                raise
            except Exception:
                logger.warning("failed to hydrate laps for %s", activity_id, exc_info=True)
            if ACTIVITY_DETAIL_PACE_SECONDS:
                time_module.sleep(ACTIVITY_DETAIL_PACE_SECONDS)
        return {"activities": activities, "laps": laps_total}

    def sync_activity_hydration(
        self, conn: sqlite3.Connection, start_date: date, end_date: date, force_full_history: bool
    ) -> str:
        """Checkpoint-driven wrapper around hydrate_activity_laps, run after
        every Garmin sync from the same two call sites as sync_hydration
        (mcp_server.server.sync_garmin_data and app.sync.perform_sync_pass).
        Own checkpoint (`garmin_activity_laps`), a trailing grace-window re-walk,
        a 90-day first-run cap, and skipped on force_full_history. Returns a
        short status string; a failure leaves the checkpoint untouched."""
        from core.storage import repository

        if force_full_history:
            return "skipped (full history sync)"
        checkpoint = repository.get_checkpoint(conn, "garmin", "garmin_activity_laps")
        hydrate_since = max(
            start_date,
            end_date - timedelta(days=ACTIVITY_HYDRATION_MAX_BACKFILL_DAYS),
            (checkpoint - timedelta(days=SYNC_RESYNC_GRACE_DAYS)) if checkpoint else date.min,
        )
        try:
            hydration = self.hydrate_activity_laps(conn, since=hydrate_since, until=end_date)
            repository.set_checkpoint(conn, "garmin", "garmin_activity_laps", end_date)
            activities_word = "activity" if hydration["activities"] == 1 else "activities"
            return f"{hydration['activities']} {activities_word} ({hydration['laps']} laps)"
        except Exception as exc:
            logger.warning("Garmin activity-lap hydration failed", exc_info=True)
            return f"hydration failed: {exc}"

    @staticmethod
    def _parse_steps(raw: list[dict], day: date) -> list[MetricReading]:
        """Map one day's get_steps_data() response to a single daily-total
        MetricReading, summing all intraday entries."""
        total = sum(entry.get("steps") or 0 for entry in raw)
        return [
            MetricReading(
                source="garmin",
                metric_type="steps",
                timestamp=datetime.combine(day, time.min),
                value=float(total),
                unit="count",
            )
        ]

    def _fetch_steps(self, start: date, end: date) -> list[MetricReading]:
        return self._fetch_single_day_metric(self._client.get_steps_data, self._parse_steps, start, end)

    @staticmethod
    def _parse_stress(raw: dict, day: date) -> list[MetricReading]:
        """Map one day's get_stress_data() response to a single daily
        summary-stress MetricReading."""
        stress_value = raw.get("avgStressLevel")
        if stress_value is None:
            return []
        return [
            MetricReading(
                source="garmin",
                metric_type="stress",
                timestamp=datetime.combine(day, time.min),
                value=float(stress_value),
                unit="score",
            )
        ]

    def _fetch_stress(self, start: date, end: date) -> list[MetricReading]:
        return self._fetch_single_day_metric(self._client.get_stress_data, self._parse_stress, start, end)

    @staticmethod
    def _parse_respiration(raw: dict, day: date) -> list[MetricReading]:
        """Map get_respiration_data()'s response to MetricReading list."""
        value = raw.get("avgWakingRespirationValue") or raw.get("avgRespiration") or raw.get("avgSleepRespirationValue")
        if value is None:
            return []
        return [
            MetricReading(
                source="garmin",
                metric_type="respiration",
                timestamp=datetime.combine(day, time.min),
                value=float(value),
                unit="breaths_per_min",
            )
        ]

    def _fetch_respiration(self, start: date, end: date) -> list[MetricReading]:
        return self._fetch_single_day_metric(self._client.get_respiration_data, self._parse_respiration, start, end)

    @staticmethod
    def _parse_spo2(raw: dict, day: date) -> list[MetricReading]:
        """Map get_spo2_data()'s response to MetricReading list."""
        if not raw or not isinstance(raw, dict):
            return []
        value = (
            raw.get("averageSpO2")
            or raw.get("avgSleepSpO2")
            or raw.get("latestSpO2")
            or raw.get("lastSevenDaysAvgSpO2")
        )
        if value is None:
            return []
        return [
            MetricReading(
                source="garmin",
                metric_type="spo2",
                timestamp=datetime.combine(day, time.min),
                value=float(value),
                unit="percent",
            )
        ]

    def _fetch_spo2(self, start: date, end: date) -> list[MetricReading]:
        return self._fetch_single_day_metric(self._client.get_spo2_data, self._parse_spo2, start, end)

    @staticmethod
    def _parse_training_load(raw: dict, day: date) -> list[MetricReading]:
        """Map get_training_status()'s response to MetricReading list."""
        if not raw or not isinstance(raw, dict):
            return []
        value = raw.get("trainingLoad")
        if value is None and isinstance(raw.get("mostRecentTrainingStatus"), dict):
            status_dict = raw["mostRecentTrainingStatus"]
            value = status_dict.get("trainingLoad")
            if value is None and isinstance(status_dict.get("latestTrainingStatusData"), dict):
                for dev_data in status_dict["latestTrainingStatusData"].values():
                    if isinstance(dev_data, dict):
                        acute_dto = dev_data.get("acuteTrainingLoadDTO") or {}
                        value = acute_dto.get("dailyTrainingLoadAcute") or dev_data.get("weeklyTrainingLoad")
                        if value is not None:
                            break
        if value is None:
            return []
        return [
            MetricReading(
                source="garmin",
                metric_type="training_load",
                timestamp=datetime.combine(day, time.min),
                value=float(value),
                unit="load",
            )
        ]

    def _fetch_training_load(self, start: date, end: date) -> list[MetricReading]:
        return self._fetch_single_day_metric(self._client.get_training_status, self._parse_training_load, start, end)

    @staticmethod
    def _parse_race_predictions(raw: dict | list) -> list[MetricReading]:
        """Map get_race_predictions response to MetricReading list:
        4 metric types (5K/10K/half/marathon) per calendar day present in the response."""
        if not raw:
            return []
        if isinstance(raw, list):
            entries = raw
        elif isinstance(raw, dict):
            entries = raw.get("dailyPredictions") or [raw]
        else:
            entries = []
        distance_to_metric_type = {
            "time5K": "race_predictor_5k",
            "time10K": "race_predictor_10k",
            "timeHalfMarathon": "race_predictor_half_marathon",
            "timeMarathon": "race_predictor_marathon",
        }
        readings = []
        for entry in entries:
            calendar_date = entry.get("calendarDate")
            if calendar_date is None:
                continue
            timestamp = datetime.combine(date.fromisoformat(calendar_date), time.min)
            for raw_key, metric_type in distance_to_metric_type.items():
                seconds = entry.get(raw_key)
                if seconds is None:
                    continue
                readings.append(
                    MetricReading(
                        source="garmin",
                        metric_type=metric_type,
                        timestamp=timestamp,
                        value=float(seconds),
                        unit="seconds",
                    )
                )
        return readings

    def _fetch_race_predictor(self, metric_type: str, start: date, end: date) -> list[MetricReading]:
        cache_key = (start, end)
        if cache_key not in self._race_predictor_cache:
            raw = self._call(
                self._client.get_race_predictions, start.isoformat(), end.isoformat(), "daily"
            )
            self._race_predictor_cache[cache_key] = self._parse_race_predictions(raw)
        return [r for r in self._race_predictor_cache[cache_key] if r.metric_type == metric_type]

    @staticmethod
    def _parse_activities(raw: list[dict]) -> list[MetricReading]:
        """Map get_activities_by_date()'s response to MetricReading list:
        3 metric types (duration/distance/calories) per activity."""
        readings = []
        for activity in raw:
            raw_start = activity.get("startTimeGMT") or activity.get("startTimeLocal")
            if raw_start is None:
                continue
            if isinstance(raw_start, str):
                ts = datetime.fromisoformat(raw_start)
                if ts.tzinfo is not None:
                    ts = ts.astimezone(timezone.utc).replace(tzinfo=None)
            else:
                ts = raw_start

            duration_raw = activity.get("duration")
            distance_raw = activity.get("distance")
            calories_raw = activity.get("calories")

            if duration_raw is not None:
                readings.append(
                    MetricReading(
                        "garmin", "activity_duration", ts, float(duration_raw) / 60.0, "minutes"
                    )
                )
            if distance_raw is not None:
                readings.append(
                    MetricReading(
                        "garmin", "activity_distance", ts, float(distance_raw) / 1000.0, "km"
                    )
                )
            if calories_raw is not None:
                readings.append(
                    MetricReading("garmin", "activity_calories", ts, float(calories_raw), "kcal")
                )
        return readings

    @staticmethod
    def _parse_activity_records(raw: list[dict]) -> list[Activity]:
        """Map get_activities_by_date()'s response to full normalized Activity records."""
        activities = []
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        for act in raw:
            raw_id = act.get("activityId")
            raw_start = act.get("startTimeGMT") or act.get("startTimeLocal")
            if raw_start is None:
                continue
            if isinstance(raw_start, str):
                ts = datetime.fromisoformat(raw_start)
                if ts.tzinfo is not None:
                    ts = ts.astimezone(timezone.utc).replace(tzinfo=None)
            else:
                ts = raw_start

            act_id_str = str(raw_id) if raw_id is not None else str(int(ts.timestamp()))

            name = act.get("activityName") or "Workout"
            type_obj = act.get("activityType")
            if isinstance(type_obj, dict):
                sport_key = type_obj.get("typeKey") or "other"
            elif isinstance(type_obj, str):
                sport_key = type_obj
            else:
                sport_key = "other"

            norm_type = normalize_activity_type(sport_key)

            duration = float(act.get("duration") or 0.0)
            distance = float(act["distance"]) if act.get("distance") is not None else None
            calories = float(act["calories"]) if act.get("calories") is not None else None
            avg_hr = float(act["averageHR"]) if act.get("averageHR") is not None else None
            max_hr = float(act["maxHR"]) if act.get("maxHR") is not None else None
            avg_speed = float(act["averageSpeed"]) if act.get("averageSpeed") is not None else None
            max_speed = float(act["maxSpeed"]) if act.get("maxSpeed") is not None else None
            elev_gain = float(act["elevationGain"]) if act.get("elevationGain") is not None else None
            elev_loss = float(act["elevationLoss"]) if act.get("elevationLoss") is not None else None

            def opt_float(key: str) -> float | None:
                return float(act[key]) if act.get(key) is not None else None

            # Local wall-clock start + offset: the day an activity "belongs to"
            # must come from the provider's own local time, never an assumed zone.
            start_local = None
            utc_offset_minutes = None
            raw_local = act.get("startTimeLocal")
            if isinstance(raw_local, str):
                start_local = datetime.fromisoformat(raw_local)
                if start_local.tzinfo is not None:
                    start_local = start_local.replace(tzinfo=None)
                if act.get("startTimeGMT") is not None:
                    utc_offset_minutes = round((start_local - ts).total_seconds() / 60)

            activities.append(
                Activity(
                    id=f"garmin:{act_id_str}",
                    source="garmin",
                    activity_id=act_id_str,
                    activity_name=name,
                    activity_type=norm_type,
                    sport_type=sport_key,
                    start_time=ts,
                    duration_seconds=duration,
                    distance_meters=distance,
                    calories=calories,
                    avg_hr=avg_hr,
                    max_hr=max_hr,
                    avg_speed=avg_speed,
                    max_speed=max_speed,
                    elevation_gain=elev_gain,
                    elevation_loss=elev_loss,
                    created_at=now,
                    start_time_local=start_local,
                    utc_offset_minutes=utc_offset_minutes,
                    moving_duration_seconds=opt_float("movingDuration"),
                    hr_zone_1_s=opt_float("hrTimeInZone_1"),
                    hr_zone_2_s=opt_float("hrTimeInZone_2"),
                    hr_zone_3_s=opt_float("hrTimeInZone_3"),
                    hr_zone_4_s=opt_float("hrTimeInZone_4"),
                    hr_zone_5_s=opt_float("hrTimeInZone_5"),
                    aerobic_training_effect=opt_float("aerobicTrainingEffect"),
                    anaerobic_training_effect=opt_float("anaerobicTrainingEffect"),
                    training_effect_label=act.get("trainingEffectLabel"),
                    activity_training_load=opt_float("activityTrainingLoad"),
                    avg_cadence=opt_float("averageRunningCadenceInStepsPerMinute"),
                    avg_power=opt_float("avgPower"),
                    norm_power=opt_float("normPower"),
                )
            )
        return activities

    @staticmethod
    def _parse_activity_laps(raw: dict | None, activity_id: str) -> list[ActivityLap]:
        """Map get_activity_splits()'s response to ActivityLap rows for one activity.

        `activity_id` is the full activity.id (e.g. "garmin:123"). Missing or
        empty payloads yield no laps; absent per-lap keys stay None (never 0).
        """
        if not isinstance(raw, dict):
            return []
        laps = []
        for position, lap in enumerate(raw.get("lapDTOs") or [], start=1):
            def opt_float(key: str) -> float | None:
                return float(lap[key]) if lap.get(key) is not None else None

            laps.append(
                ActivityLap(
                    activity_id=activity_id,
                    lap_index=int(lap.get("lapIndex") or position),
                    distance_meters=opt_float("distance"),
                    duration_seconds=opt_float("duration"),
                    avg_speed_mps=opt_float("averageSpeed"),
                    avg_hr=opt_float("averageHR"),
                    max_hr=opt_float("maxHR"),
                    avg_cadence=opt_float("averageRunCadence"),
                    avg_power_watts=opt_float("averagePower"),
                    elevation_gain_meters=opt_float("elevationGain"),
                    intensity_type=lap.get("intensityType"),
                )
            )
        return laps

    def fetch_activities(self, start: date, end: date) -> list[Activity]:
        """Fetch full Activity objects across [start, end]."""
        cache_key = (start, end)
        if cache_key not in self._activity_records_cache:
            raw = self._call(self._client.get_activities_by_date, start.isoformat(), end.isoformat())
            if not isinstance(raw, list):
                raw = []
            self._activities_cache[cache_key] = self._parse_activities(raw)
            self._activity_records_cache[cache_key] = self._parse_activity_records(raw)
        return self._activity_records_cache[cache_key]

    def _fetch_activity_metric(self, metric_type: str, start: date, end: date) -> list[MetricReading]:
        cache_key = (start, end)
        if cache_key not in self._activities_cache:
            raw = self._call(self._client.get_activities_by_date, start.isoformat(), end.isoformat())
            if not isinstance(raw, list):
                raw = []
            self._activities_cache[cache_key] = self._parse_activities(raw)
            self._activity_records_cache[cache_key] = self._parse_activity_records(raw)
        return [r for r in self._activities_cache[cache_key] if r.metric_type == metric_type]

    def supported_metric_types(self) -> list[str]:
        return list(GARMIN_METRIC_TYPES)

    def fetch(self, metric_type: str, start: date, end: date) -> list[MetricReading]:
        if metric_type not in self._registry:
            raise UserMessageError(f"unsupported metric_type for GarminProvider: {metric_type!r}")
        return self._registry[metric_type](start, end)

    def _call(self, garmin_method: Callable[..., object], *args: object) -> object:
        """Call a garminconnect client method, mapping its exceptions onto
        this codebase's error contract (RateLimitError / GarminAuthError)."""
        try:
            return garmin_method(*args)
        except GarminConnectTooManyRequestsError as exc:
            raise RateLimitError(str(exc)) from exc
        except GarminConnectAuthenticationError as exc:
            raise GarminAuthError(f"Garmin session was rejected: {exc}") from exc


def complete_garmin_mfa(client: Garmin, client_state: object, mfa_code: str, token_cache_dir: Path) -> None:
    """Finish a login that stopped for GarminMfaRequired, using the code the
    user just entered. On success, persists the resulting session to
    token_cache_dir so a fresh GarminProvider(...) construction right after
    this (and every sync after that) picks it up from the token cache
    instead of needing MFA again -- resume_login() itself doesn't write the
    token cache, only a normal from-scratch login does.
    """
    try:
        client.resume_login(client_state, mfa_code)
    except GarminConnectAuthenticationError as exc:
        raise GarminAuthError(f"Invalid or expired MFA code: {exc}") from exc
    client.client.dump(str(token_cache_dir))
