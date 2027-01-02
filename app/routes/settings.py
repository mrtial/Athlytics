from datetime import date

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from app.dependencies import is_password_protected, require_admin_page
from app.settings import (
    DEFAULT_PERSONA,
    DEFAULT_SKIN,
    DEFAULT_THEME,
    DEFAULT_UNIT,
    PERSONAS,
    SKINS,
    THEMES,
    UNITS,
    generate_api_token,
    get_athlete_age,
    get_athlete_dob,
    get_athlete_name,
    get_persona,
    get_skin,
    get_theme,
    get_unit,
    set_api_token,
    set_athlete_profile,
    set_dashboard_pins,
    set_persona,
    set_skin,
    set_theme,
    set_unit,
)

router = APIRouter()


def _settings_context(conn, request, *, theme, persona_error=None, theme_error=None, unit_error=None, skin_error=None, profile_error=None):
    today = date.today()
    return {
        "authenticated": True,
        "password_protected": is_password_protected(conn),
        "personas": PERSONAS,
        "themes": THEMES,
        "skins": SKINS,
        "units": UNITS,
        "current_persona": get_persona(conn) or DEFAULT_PERSONA,
        "current_theme": theme,
        "theme": theme,
        "current_skin": get_skin(conn) or DEFAULT_SKIN,
        "skin": get_skin(conn) or DEFAULT_SKIN,
        "current_unit": get_unit(conn) or DEFAULT_UNIT,
        "athlete_name": get_athlete_name(conn),
        "athlete_dob": get_athlete_dob(conn),
        "athlete_age": get_athlete_age(conn),
        "dob_min": today.replace(year=today.year - 120).isoformat(),
        "dob_max": today.isoformat(),
        "persona_error": persona_error,
        "theme_error": theme_error,
        "unit_error": unit_error,
        "skin_error": skin_error,
        "profile_error": profile_error,
    }


@router.get("/settings")
def settings_page(request: Request, conn=Depends(require_admin_page)):
    templates = request.app.state.templates
    theme = get_theme(conn) or DEFAULT_THEME
    return templates.TemplateResponse(
        request=request,
        name="settings.html",
        context=_settings_context(conn, request, theme=theme),
    )


@router.post("/settings/profile")
def settings_update_profile(
    request: Request,
    athlete_name: str = Form(""),
    athlete_dob: str = Form(""),
    conn=Depends(require_admin_page),
):
    set_athlete_profile(conn, athlete_name, athlete_dob)
    return RedirectResponse(url="/settings", status_code=303)


@router.post("/settings/unit")
def settings_update_unit(
    request: Request,
    unit: str = Form(...),
    conn=Depends(require_admin_page),
):
    templates = request.app.state.templates
    try:
        set_unit(conn, unit)
    except ValueError as exc:
        theme = get_theme(conn) or DEFAULT_THEME
        return templates.TemplateResponse(
            request=request,
            name="settings.html",
            context=_settings_context(conn, request, theme=theme, unit_error=str(exc)),
            status_code=400,
        )
    return RedirectResponse(url="/settings", status_code=303)


@router.post("/settings/persona")
def settings_update_persona(request: Request, persona: str = Form(...), conn=Depends(require_admin_page)):
    templates = request.app.state.templates
    try:
        set_persona(conn, persona)
    except ValueError as exc:
        theme = get_theme(conn) or DEFAULT_THEME
        return templates.TemplateResponse(
            request=request,
            name="settings.html",
            context=_settings_context(conn, request, theme=theme, persona_error=str(exc)),
            status_code=400,
        )
    return RedirectResponse(url="/settings", status_code=303)


@router.post("/settings/theme")
def settings_update_theme(request: Request, theme: str = Form(...), conn=Depends(require_admin_page)):
    templates = request.app.state.templates
    try:
        set_theme(conn, theme)
    except ValueError as exc:
        current_theme = get_theme(conn) or DEFAULT_THEME
        return templates.TemplateResponse(
            request=request,
            name="settings.html",
            context=_settings_context(conn, request, theme=current_theme, theme_error=str(exc)),
            status_code=400,
        )
    return RedirectResponse(url="/settings", status_code=303)


@router.post("/settings/skin")
def settings_update_skin(request: Request, skin: str = Form(...), conn=Depends(require_admin_page)):
    templates = request.app.state.templates
    try:
        set_skin(conn, skin)
    except ValueError as exc:
        theme = get_theme(conn) or DEFAULT_THEME
        return templates.TemplateResponse(
            request=request,
            name="settings.html",
            context=_settings_context(conn, request, theme=theme, skin_error=str(exc)),
            status_code=400,
        )
    return RedirectResponse(url="/settings", status_code=303)


@router.post("/settings/dashboard-pins")
def settings_update_dashboard_pins(pins: str = Form(""), conn=Depends(require_admin_page)):
    try:
        set_dashboard_pins(conn, [pin for pin in pins.split(",") if pin])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return Response(status_code=204)


@router.post("/settings/api-token/regenerate")
def settings_regenerate_api_token(request: Request, conn=Depends(require_admin_page)):
    set_api_token(conn, generate_api_token())
    return RedirectResponse(url="/connections", status_code=303)
