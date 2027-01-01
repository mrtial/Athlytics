from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from app.auth import authenticate_admin, get_admin
from app.dependencies import get_conn
from app.session import SESSION_COOKIE_NAME, SESSION_LIFETIME, create_session, delete_session
from app.settings import DEFAULT_SKIN, DEFAULT_THEME, get_skin, get_theme

router = APIRouter()


def set_session_cookie(response, request: Request, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE_NAME,
        token,
        httponly=True,
        samesite="lax",
        secure=request.app.state.secure_cookies,
        max_age=int(SESSION_LIFETIME.total_seconds()),
    )


def clear_session_cookie(response) -> None:
    response.delete_cookie(SESSION_COOKIE_NAME)


@router.get("/login")
def login_form(request: Request, conn=Depends(get_conn)):
    admin = get_admin(conn)
    if admin is not None and not admin.password_protected:
        # This athlete opted out of login protection during onboarding, so
        # there's no password to prompt for -- re-issue a session instead
        # of showing a login form nobody can complete (e.g. after the
        # 30-day session cookie expires or gets cleared).
        token = create_session(conn)
        response = RedirectResponse(url="/dashboard", status_code=303)
        set_session_cookie(response, request, token)
        return response

    templates = request.app.state.templates
    theme = get_theme(conn) or DEFAULT_THEME
    skin = get_skin(conn) or DEFAULT_SKIN
    return templates.TemplateResponse(
        request=request, name="login.html", context={"error": None, "theme": theme, "skin": skin}
    )


@router.post("/login")
def login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    conn=Depends(get_conn),
):
    templates = request.app.state.templates
    theme = get_theme(conn) or DEFAULT_THEME
    skin = get_skin(conn) or DEFAULT_SKIN

    def refuse(error: str, status_code: int):
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": error, "theme": theme, "skin": skin},
            status_code=status_code,
        )

    throttle = request.app.state.login_throttle  # None in local mode
    if throttle is not None and throttle.is_locked():
        return refuse("Too many failed attempts. Try again in 15 minutes.", 429)
    if not authenticate_admin(conn, username, password):
        if throttle is not None:
            throttle.record_failure()
        return refuse("Invalid username or password.", 401)
    if throttle is not None:
        throttle.record_success()

    token = create_session(conn)
    response = RedirectResponse(url="/dashboard", status_code=303)
    set_session_cookie(response, request, token)
    return response


@router.post("/logout")
def logout(request: Request, conn=Depends(get_conn)):
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if token:
        delete_session(conn, token)
    response = RedirectResponse(url="/login", status_code=303)
    clear_session_cookie(response)
    return response
