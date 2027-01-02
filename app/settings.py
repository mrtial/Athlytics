import secrets
import sqlite3
from datetime import date

PERSONAS: list[str] = [
    "endurance_runner",
    "strength_general_fitness",
    "sleep_recovery_focus",
    "full_overview",
]

THEMES: list[str] = ["light", "dark"]

SKINS: list[str] = ["lime", "cyan", "amber", "blue", "violet", "pink", "coral", "teal"]

DEFAULT_PERSONA = "full_overview"
DEFAULT_THEME = "light"
DEFAULT_SKIN = "lime"

# Every metric_type string below is one of GarminProvider's 18 registered
# canonical types (core/providers/garmin.py's _registry, verified directly
# against the merged Plan 2 code) -- analytics/dashboard widgets operate on
# these generic metric_type strings, never Garmin-specific shapes.
PERSONA_METRIC_TYPES: dict[str, list[str]] = {
    "endurance_runner": [
        "vo2max",
        "resting_hr",
        "hrv",
        "training_load",
        "activity_distance",
        "activity_duration",
        "race_predictor_5k",
        "race_predictor_10k",
        "race_predictor_half_marathon",
        "race_predictor_marathon",
    ],
    "strength_general_fitness": [
        "weight",
        "steps",
        "activity_calories",
        "activity_duration",
        "training_load",
        "resting_hr",
        "exercise_minutes",
        "walking_asymmetry",
        "walking_steadiness",
    ],
    "sleep_recovery_focus": [
        "sleep_score",
        "hrv",
        "body_battery",
        "stress",
        "resting_hr",
        "respiration",
        "sleep_duration",
        "mindful_minutes",
        "stand_hours",
    ],
    "full_overview": [
        "resting_hr",
        "hrv",
        "vo2max",
        "body_battery",
        "weight",
        "sleep_score",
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
        "sleep_duration",
        "mindful_minutes",
        "stand_hours",
        "exercise_minutes",
        "walking_asymmetry",
        "walking_steadiness",
    ],
}


def get_setting(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM app_setting WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        """
        INSERT INTO app_setting (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )
    conn.commit()


def get_persona(conn: sqlite3.Connection) -> str | None:
    """None until explicitly set -- app.dependencies.onboarding_status relies
    on this to detect the persona onboarding step is still incomplete.
    Does NOT fall back to DEFAULT_PERSONA (that default is only used to
    pre-fill the settings form, Task 10)."""
    return get_setting(conn, "persona")


def get_theme(conn: sqlite3.Connection) -> str | None:
    """Same contract as get_persona: None until explicitly set."""
    return get_setting(conn, "theme")


def set_persona(conn: sqlite3.Connection, persona: str) -> None:
    if persona not in PERSONAS:
        raise ValueError(f"unknown persona: {persona!r}")
    set_setting(conn, "persona", persona)


def set_theme(conn: sqlite3.Connection, theme: str) -> None:
    if theme not in THEMES:
        raise ValueError(f"unknown theme: {theme!r}")
    set_setting(conn, "theme", theme)


def get_skin(conn: sqlite3.Connection) -> str | None:
    """Same contract as get_theme: None until explicitly set."""
    return get_setting(conn, "skin")


def set_skin(conn: sqlite3.Connection, skin: str) -> None:
    if skin not in SKINS:
        raise ValueError(f"unknown skin: {skin!r}")
    set_setting(conn, "skin", skin)


UNITS: list[str] = ["km", "mi"]
DEFAULT_UNIT = "km"


def get_dashboard_pins(conn: sqlite3.Connection) -> list[str] | None:
    """Metric types pinned on the dashboard, in order. None until the athlete
    first edits them, which is different from having unpinned everything ([])."""
    raw = get_setting(conn, "dashboard_pins")
    if raw is None:
        return None
    return [pin for pin in raw.split(",") if pin]


def set_dashboard_pins(conn: sqlite3.Connection, pins: list[str]) -> None:
    from app.dashboard_metrics import PINNABLE

    unknown = [pin for pin in pins if pin not in PINNABLE]
    if unknown:
        raise ValueError(f"can't pin {', '.join(unknown)}")
    set_setting(conn, "dashboard_pins", ",".join(dict.fromkeys(pins)))


def get_unit(conn: sqlite3.Connection) -> str:
    return get_setting(conn, "unit") or DEFAULT_UNIT


def set_unit(conn: sqlite3.Connection, unit: str) -> None:
    if unit not in UNITS:
        raise ValueError(f"unknown unit: {unit!r}")
    set_setting(conn, "unit", unit)


def get_athlete_name(conn: sqlite3.Connection) -> str:
    return get_setting(conn, "athlete_name") or ""


def get_athlete_dob(conn: sqlite3.Connection) -> str:
    """ISO date string (YYYY-MM-DD), or "" if never set."""
    return get_setting(conn, "athlete_dob") or ""


def calculate_age(dob: date, today: date | None = None) -> int:
    today = today or date.today()
    years = today.year - dob.year
    had_birthday_this_year = (today.month, today.day) >= (dob.month, dob.day)
    return years if had_birthday_this_year else years - 1


def get_athlete_age(conn: sqlite3.Connection) -> str:
    """Computed from the stored date of birth so it's never stale -- there's
    no separate "age" setting to fall out of sync with reality. "" if no
    DOB is on file yet."""
    dob_str = get_athlete_dob(conn)
    if not dob_str:
        return ""
    try:
        dob = date.fromisoformat(dob_str)
    except ValueError:
        return ""
    return str(calculate_age(dob))


def set_athlete_profile(conn: sqlite3.Connection, name: str, dob: str) -> None:
    set_setting(conn, "athlete_name", name.strip())
    set_setting(conn, "athlete_dob", dob.strip())


def generate_api_token() -> str:
    """Same generation scheme as app.session.create_session's session
    tokens -- url-safe so it drops into a Shortcuts header field or a
    query string without escaping."""
    return secrets.token_urlsafe(32)


def get_api_token(conn: sqlite3.Connection) -> str | None:
    """None until a token has been generated -- app/routes/settings.py
    auto-generates one on first Settings page view."""
    return get_setting(conn, "api_token")


def set_api_token(conn: sqlite3.Connection, token: str) -> None:
    set_setting(conn, "api_token", token)
