from datetime import date
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from app.dashboard_metrics import build_dashboard_metrics, resolve_pins
from app.dependencies import is_password_protected, onboarding_status, require_admin_api, require_admin_page
from app.settings import (
    DEFAULT_PERSONA,
    DEFAULT_SKIN,
    PERSONA_METRIC_TYPES,
    get_athlete_age,
    get_athlete_name,
    get_dashboard_pins,
    get_persona,
    get_skin,
    get_theme,
    get_unit,
)
from app.widgets import build_recent_activities
from core.providers.registry import PROVIDER_REGISTRY

router = APIRouter()


def _dashboard_data(conn, state, as_of: date | None = None) -> tuple[dict, bool]:
    """The metrics payload for the athlete's persona and connected sources,
    plus whether any source is connected at all."""
    connected_metric_types: set[str] = set()
    has_connected_source = False
    for provider in PROVIDER_REGISTRY:
        if provider.is_connected(conn, state):
            has_connected_source = True
            connected_metric_types.update(provider.metric_types)

    persona = get_persona(conn) or DEFAULT_PERSONA
    metric_types = [mt for mt in PERSONA_METRIC_TYPES[persona] if mt in connected_metric_types]
    data = build_dashboard_metrics(conn, metric_types, unit=get_unit(conn) or "km", as_of=as_of)
    data["pins"] = resolve_pins(get_dashboard_pins(conn), metric_types)
    return data, has_connected_source


@router.get("/api/dashboard-metrics")
def dashboard_metrics(request: Request, as_of: date | None = None, conn=Depends(require_admin_api)):
    """The same payload the page embeds, for a browser whose local date differs
    from the server's (a UTC server is already on tomorrow in the US evening)."""
    return _dashboard_data(conn, request.app.state, as_of)[0]


@router.get("/dashboard")
def dashboard_page(request: Request, conn=Depends(require_admin_page)):
    status = onboarding_status(conn, request.app.state)
    # "connect" (admin/profile/persona/theme done, no data source yet) still
    # renders the page -- the dashboard itself is the right place to show
    # that empty state and point at Connections, rather than yanking the
    # athlete away from a page they deliberately navigated to. Every earlier
    # step is a real prerequisite the page can't render without, so those
    # still redirect.
    if status not in ("connect", "complete"):
        return RedirectResponse(url=f"/onboarding/{status}", status_code=303)

    persona = get_persona(conn)
    theme = get_theme(conn)
    skin = get_skin(conn) or DEFAULT_SKIN
    unit = get_unit(conn) or "km"
    athlete_name = get_athlete_name(conn)
    athlete_age = get_athlete_age(conn)

    dashboard_data, has_connected_source = _dashboard_data(conn, request.app.state)
    activities = build_recent_activities(conn, unit=unit, limit=5)

    first_name = athlete_name.split()[0] if athlete_name else "Athlete"
    today_formatted = date.today().strftime("%a, %d %b")

    templates = request.app.state.templates
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "dashboard_data": dashboard_data,
            "activities": activities,
            "persona": persona,
            "theme": theme,
            "skin": skin,
            "unit": unit,
            "athlete_name": athlete_name,
            "athlete_first_name": first_name,
            "athlete_age": athlete_age,
            "today_formatted": today_formatted,
            "has_connected_source": has_connected_source,
            "authenticated": True,
            "password_protected": is_password_protected(conn),
            "active_page": "dashboard",
        },
    )
