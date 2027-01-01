import os
import time
from contextlib import asynccontextmanager, nullcontext
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
import httpx
from markupsafe import Markup

from app.db import ensure_app_schema
from app.login_throttle import LoginThrottle
from core.config import get_or_create_secret_key
from core.providers.tonal_client import TonalClient
from core.security.credentials import CredentialStore
from core.storage.db import connect

from app.remote import RemoteConfig, apply_admin_credentials, load_remote_config
from app.sync import BackgroundSyncScheduler, perform_sync_pass

BASE_DIR = Path(__file__).resolve().parent
FEATHER_ICON_DIR = BASE_DIR / "static" / "assets" / "feather"
TEMPLATES = Jinja2Templates(directory=str(BASE_DIR / "templates"))

# Appended to /static/* URLs in base.html (?v=...) so a redeploy always
# fetches fresh CSS/JS instead of silently reusing whatever the browser
# cached from the previous version -- static files carry no Cache-Control
# header of their own, so without this a stale tab (or even a fresh page
# load, depending on the browser's caching heuristics) can keep running
# old JS indefinitely after a rebuild. Sourced from process start time, so
# every container restart gets a new value automatically.
STATIC_VERSION = str(int(time.time()))
TEMPLATES.env.globals["static_version"] = STATIC_VERSION


@lru_cache(maxsize=None)
def _feather_svg_source(name: str) -> str:
    return (FEATHER_ICON_DIR / f"{name}.svg").read_text()


def feather_icon(name: str, cls: str = "") -> Markup:
    """Inline a Feather icon's SVG markup so its `stroke="currentColor"`
    picks up the caller's CSS `color` (theming, hover, dark mode) -- an
    `<img src=...>` reference can't do that, since image content isn't
    styled by the page's CSS.
    """
    svg = _feather_svg_source(name)
    css_class = f"icon icon-{name} {cls}".strip()
    return Markup(svg.replace(f'class="feather feather-{name}"', f'class="{css_class}"'))


TEMPLATES.env.globals["feather_icon"] = feather_icon


def create_app(data_dir: Path, remote: RemoteConfig | None = None) -> FastAPI:
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)

    db_path = data_dir / "athlytics.db"
    env_path = data_dir / ".env"
    credentials_path = data_dir / "garmin_credentials.enc"
    token_cache_dir = data_dir / "garmin_tokens"
    strava_credentials_path = data_dir / "strava_credentials.enc"
    mi_fitness_credentials_path = data_dir / "mi_fitness_credentials.enc"
    tonal_credentials_path = data_dir / "tonal_credentials.enc"

    conn = connect(db_path)
    ensure_app_schema(conn)
    try:
        if remote is not None:
            apply_admin_credentials(conn, remote)
    finally:
        conn.close()

    secret_key = get_or_create_secret_key(env_path)
    credential_store = CredentialStore(secret_key, credentials_path)
    strava_credential_store = CredentialStore(secret_key, strava_credentials_path)
    mi_fitness_credential_store = CredentialStore(secret_key, mi_fitness_credentials_path)
    tonal_credential_store = CredentialStore(secret_key, tonal_credentials_path)

    def sync_fn(force_full_backfill: bool = False) -> None:
        def on_source_start(source: str) -> None:
            app.state.currently_syncing_source = source
            app.state.sync_metric_progress = None

        def on_metric_progress(source: str, completed: int, total: int) -> None:
            app.state.sync_metric_progress = {"completed": completed, "total": total}

        try:
            perform_sync_pass(
                db_path,
                credential_store,
                token_cache_dir,
                garmin_client_factory=app.state.garmin_client_factory,
                strava_credential_store=strava_credential_store,
                strava_http_client_factory=app.state.strava_http_client_factory,
                mi_fitness_credential_store=mi_fitness_credential_store,
                tonal_credential_store=tonal_credential_store,
                force_full_backfill=force_full_backfill,
                on_source_start=on_source_start,
                on_metric_progress=on_metric_progress,
            )
        finally:
            app.state.currently_syncing_source = None
            app.state.sync_metric_progress = None

    scheduler = BackgroundSyncScheduler(sync_fn)

    mcp_route, mcp_lifetime = None, nullcontext
    if remote is not None:
        from app.body_limit import AnonymousBodyLimit
        from app.mcp_http import build_mcp_route

        mcp_route, mcp_sessions = build_mcp_route(remote.mcp_api_key)
        mcp_lifetime = mcp_sessions.run

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.sync_scheduler.start()
        async with mcp_lifetime():
            yield
        app.state.sync_scheduler.stop()

    app = FastAPI(lifespan=lifespan)
    if mcp_route is not None:
        app.router.routes.append(mcp_route)
        app.add_middleware(AnonymousBodyLimit)
    app.state.data_dir = data_dir
    app.state.db_path = db_path
    app.state.credential_store = credential_store
    app.state.token_cache_dir = token_cache_dir
    app.state.templates = TEMPLATES
    app.state.sync_scheduler = scheduler
    app.state.currently_syncing_source = None
    app.state.sync_metric_progress = None
    app.state.pending_garmin_mfa = None
    from garminconnect import Garmin

    app.state.garmin_client_factory = Garmin
    app.state.strava_credential_store = strava_credential_store
    app.state.pending_strava_oauth = None
    app.state.strava_http_client_factory = lambda: httpx.Client(base_url="https://www.strava.com", timeout=30.0)
    app.state.mi_fitness_credential_store = mi_fitness_credential_store
    app.state.pending_mi_fitness_login = None
    app.state.tonal_credential_store = tonal_credential_store
    # Mirrors app.state.garmin_client_factory: a swappable factory so route
    # tests can inject a stub TonalClient instead of hitting the real Tonal
    # API during connect validation (app.data_sources.connect_tonal).
    app.state.tonal_client_factory = TonalClient
    app.state.remote = remote
    app.state.login_throttle = LoginThrottle() if remote is not None else None
    app.state.secure_cookies = (
        remote is not None or os.environ.get("ATHLYTICS_SECURE_COOKIES", "false").lower() == "true"
    )

    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

    from app.routes import activities as activities_routes
    from app.routes import auth as auth_routes
    from app.routes import coach as coach_routes
    from app.routes import connections as connections_routes
    from app.routes import dashboard as dashboard_routes
    from app.routes import data_sources as data_sources_routes
    from app.routes import metric_detail as metric_detail_routes
    from app.routes import onboarding as onboarding_routes
    from app.routes import settings as settings_routes
    from app.routes import strava_oauth as strava_oauth_routes
    from app.routes import sync_status as sync_status_routes
    from app.routes import training_plans as training_plans_routes

    app.include_router(auth_routes.router)
    app.include_router(onboarding_routes.router)
    app.include_router(data_sources_routes.router)
    app.include_router(strava_oauth_routes.router)
    app.include_router(sync_status_routes.router)
    app.include_router(metric_detail_routes.router)
    app.include_router(dashboard_routes.router)
    app.include_router(connections_routes.router)
    app.include_router(activities_routes.router)
    app.include_router(coach_routes.router)
    app.include_router(training_plans_routes.router)
    app.include_router(settings_routes.router)


    from app.routes import root as root_routes

    app.include_router(root_routes.router)

    return app


def data_dir_from_env() -> Path:
    return Path(os.environ.get("ATHLYTICS_DATA_DIR", "./data"))


def create_production_app() -> FastAPI:
    """Zero-argument factory for `uvicorn --factory app.main:create_production_app`.

    Deliberately not a module-level `app = create_app(...)`: that would run
    directory/DB creation as a side effect of merely *importing* app.main,
    which every test in this plan does (`from app.main import create_app`).
    A bare module-level instantiation would silently create a stray
    `./data` directory in whatever cwd happens to be active when pytest
    (or anything else) imports this module.
    """
    data_dir = data_dir_from_env()
    return create_app(data_dir, remote=load_remote_config(os.environ, data_dir))
