FROM python:3.11-slim

WORKDIR /app

# Install git, which is required by uv to resolve git+https:// dependencies
# (e.g., mi-fitness). Use apt-get with --no-install-recommends to keep the
# image size minimal.
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*

# Install the project and its runtime dependencies at the exact versions in
# uv.lock, the same ones the tests run against. pyproject.toml declares the
# allowed ranges; after changing it, run `uv lock`. Installing into /usr/local
# rather than a virtualenv keeps plain `python -m mcp_server.server` working
# for `docker exec`. This installs core/app/mcp_server as site-packages; the
# source tree copied below is a second way to import them from /app.
COPY --from=ghcr.io/astral-sh/uv:0.11.12 /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/usr/local UV_PYTHON_DOWNLOADS=never
COPY . .
RUN uv sync --frozen --no-editable --inexact --no-cache

# The FastAPI app (app.main:create_production_app) serves the dashboard
# here. Its own lifespan hook starts the in-process background sync
# scheduler (app.sync.BackgroundSyncScheduler, a daemon thread) --
# there is no separate process or command for the scheduler.
EXPOSE 8000

# GET /healthz (app/routes/root.py) is a credential-free, DB-free liveness
# route. Don't probe /login: for a passwordless admin it issues a new session
# and redirects, so every probe both failed (redirect loop) and added rows to
# the session table. Uses stdlib urllib rather than curl/wget, neither of
# which python:3.11-slim installs by default.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8000/healthz', timeout=3).status == 200 else 1)"

# Default command: the dashboard/API server + background scheduler.
# The MCP server (mcp_server/server.py) is deliberately NOT started
# here -- per the design doc's Deployment section, it is a separate
# stdio entrypoint launched on demand by the user's AI client (via
# `docker exec` against this running container, or `docker run` with a
# different command against this same image), never a long-lived
# compose service. See DEPLOYMENT.md.
CMD ["uvicorn", "app.main:create_production_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
