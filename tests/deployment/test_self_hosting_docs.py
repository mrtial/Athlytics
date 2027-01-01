"""Checks the self-hosting instructions against the code they describe."""
import re
import stat
import subprocess
import tomllib
from pathlib import Path

import pytest

import app.remote as remote

ROOT = Path(__file__).resolve().parent.parent.parent
README = ROOT / "README.md"
SETUP = ROOT / "docs" / "deploy-to-fly.md"
GUIDE = ROOT / "docs" / "self-hosting.md"
FLY_EXAMPLE = ROOT / "deploy" / "fly" / "fly.example.toml"
DOCS = [README, GUIDE, ROOT / "CONTRIBUTING.md", *sorted((ROOT / "docs").glob("*.md"))]
SECRET_NAMES = {remote.API_KEY_VAR, remote.USERNAME_VAR, remote.PASSWORD_VAR}


@pytest.fixture(scope="module")
def fly():
    return tomllib.loads(FLY_EXAMPLE.read_text())


def test_fly_example_runs_one_small_machine_that_never_sleeps(fly):
    # The daily sync runs inside the app, so a sleeping machine would miss it.
    assert fly["primary_region"] == "iad"
    assert fly["vm"] == [{"size": "shared-cpu-1x", "memory": "512mb"}]
    service = fly["http_service"]
    assert (service["internal_port"], service["force_https"]) == (8000, True)
    assert (service["auto_stop_machines"], service["auto_start_machines"]) == ("off", False)
    assert service["checks"][0]["path"] == "/healthz"


def test_fly_example_keeps_data_on_the_volume(fly):
    mount = fly["mounts"]
    assert (mount["source"], mount["destination"], mount["snapshot_retention"]) == ("athlytics_data", "/data", 14)


def test_fly_example_starts_once_the_secrets_are_set(fly, tmp_path):
    # Loads the example through the app's own startup check.
    env = {
        **fly["env"],
        remote.API_KEY_VAR: "k" * 64,
        remote.USERNAME_VAR: "athlete",
        remote.PASSWORD_VAR: "correct-horse-12",
    }
    config = remote.load_remote_config(env, Path(fly["env"]["ATHLYTICS_DATA_DIR"]))

    assert config.public_url == f"https://{fly['app']}.fly.dev"
    assert fly["env"]["FORWARDED_ALLOW_IPS"] == "*"


def test_fly_example_holds_no_secrets(fly):
    assert not SECRET_NAMES & fly["env"].keys()


def test_readme_offers_both_ways_to_run_it():
    headings = [line for line in README.read_text().splitlines() if line.startswith("#")]
    wanted = ["## Choose how to run it", "### Option A: Run locally", "### Option B: Host it yourself on Fly.io"]
    assert [h for h in headings if h in wanted] == wanted


def test_readme_sends_hosting_readers_to_the_setup_guide():
    option_b = _section(README, "### Option B: Host it yourself on Fly.io")
    assert "](docs/deploy-to-fly.md)" in option_b
    # What to know before choosing it, without opening the guide.
    assert "on the internet" in option_b and "$5" in option_b and "payment card" in option_b
    # The steps live in one place, so they can't drift apart.
    assert not [c for c in _commands(README.read_text()) if c.startswith("fly ")]


@pytest.mark.parametrize("doc", [README, SETUP, GUIDE], ids=lambda path: path.name)
def test_docs_explain_what_going_over_the_free_amount_costs(doc):
    # "Fly bills the whole month" alone left readers asking what they'd pay.
    text = doc.read_text()
    assert "$5 or less" in text and "$6 of usage costs $6, not $1" in text


def test_setup_guide_has_nine_steps_in_order():
    steps = re.findall(r"^## Step (\d+)\b", SETUP.read_text(), re.MULTILINE)
    assert steps == [str(n) for n in range(1, 10)]


@pytest.mark.parametrize("text", [
    "fly auth login",
    "git clone https://github.com/mrtial/Athlytics.git",
    "cp deploy/fly/fly.example.toml fly.toml",
    "fly apps create your-app-name",
    "fly volumes create athlytics_data --region iad --size 1 --snapshot-retention 14 --yes",
    "openssl rand -hex 32",
    "fly secrets import --stage < fly.secrets",
    "rm fly.secrets",
    "fly deploy --ha=false",
    "https://your-app-name.fly.dev/healthz",
    "https://your-app-name.fly.dev/mcp",
    "$5",
    "self-hosting.md",
])
def test_setup_guide_includes(text):
    assert text in SETUP.read_text()


def test_setup_commands_match_the_fly_example(fly):
    text = SETUP.read_text()
    assert fly["app"] == "your-app-name"
    assert f"fly volumes create {fly['mounts']['source']} --region {fly['primary_region']}" in text
    assert f"--snapshot-retention {fly['mounts']['snapshot_retention']}" in text


def test_setup_guide_sets_exactly_the_secrets_the_app_reads():
    section = _section(SETUP, "## Step 5")
    assert set(re.findall(r"ATHLYTICS_\w+", section)) == SECRET_NAMES


@pytest.mark.parametrize("claim", ["on your own computer", "Local Web Dashboard", "local web dashboard"])
def test_readme_does_not_claim_it_only_runs_locally(claim):
    assert claim not in README.read_text()


@pytest.mark.parametrize("name", sorted(
    {value for key, value in vars(remote).items() if key.endswith("_VAR")}
))
def test_guide_explains_every_setting_that_can_stop_startup(name):
    section = GUIDE.read_text().split("## The app won't start")[1].split("\n## ")[0]
    assert name in section


@pytest.mark.parametrize("doc", DOCS, ids=lambda path: path.name)
def test_relative_links_point_to_real_files(doc):
    links = re.findall(r"\]\((?!https?://|#|mailto:)([^)#\s]+)", doc.read_text())
    missing = [link for link in links if not (doc.parent / link).exists()]
    assert missing == []


@pytest.mark.parametrize("path", [
    "docs/development.md", "docs/self-hosting.md", "skills/athlytics-setup/SKILL.md", "deploy/fly/fly.example.toml",
])
def test_hosting_mentions_point_to_the_setup_guide(path):
    text = (ROOT / path).read_text()
    assert "deploy-to-fly.md" in text
    assert "in the README" not in text and "Option B in `README.md`" not in text and "steps in README.md" not in text


@pytest.mark.parametrize("path", ["docs/ai-coach.md", "docs/training-plans.md", "skills/athlytics-setup/SKILL.md"])
def test_local_setup_docs_point_to_hosting(path):
    assert "self-hosting.md" in (ROOT / path).read_text()


@pytest.mark.parametrize("path", ["CONTRIBUTING.md", "docs/development.md"])
def test_contributor_docs_install_from_the_lockfile(path):
    text = (ROOT / path).read_text()
    assert "uv sync --extra dev" in text
    assert "uv lock" in text
    assert "pip install -e" not in text
    assert "no CI yet" not in text and "no GitHub Actions workflow" not in text


def _anchors(path):
    text = re.sub(r"```.*?```", "", path.read_text(), flags=re.DOTALL)
    headings = re.findall(r"^#+ (.+)$", text, re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-") for heading in headings}


@pytest.mark.parametrize("doc", DOCS, ids=lambda path: path.name)
def test_links_point_to_real_headings(doc):
    links = re.findall(r"\]\((?!https?://)([^)#\s]*)#([^)\s]+)\)", doc.read_text())
    if doc not in (README, SETUP, GUIDE):
        # The older guides' own contents lists are not covered here.
        links = [(file, anchor) for file, anchor in links if file]
    else:
        assert links
    missing = [(file, anchor) for file, anchor in links if anchor not in _anchors(doc.parent / file if file else doc)]
    assert missing == []


def _commands(text):
    return [line.strip() for block in re.findall(r"```bash\n(.*?)```", text, re.DOTALL) for line in block.splitlines()]


@pytest.mark.parametrize("doc", [SETUP, GUIDE], ids=lambda path: path.name)
def test_every_deploy_keeps_to_one_machine(doc):
    deploys = [c for c in _commands(doc.read_text()) if c.startswith("fly deploy")]
    assert deploys and set(deploys) == {"fly deploy --ha=false"}


def test_guide_commands_use_the_same_storage_as_the_fly_example(fly):
    commands = _commands(GUIDE.read_text())
    mount = fly["mounts"]
    upload = next(c for c in commands if c.startswith("fly machine run"))
    assert f"--volume {mount['source']}:{mount['destination']}" in upload
    assert f"--region {fly['primary_region']}" in upload
    export = next(c for c in commands if "export_db.py" in c)
    assert f"--db {fly['env']['ATHLYTICS_DB_PATH']} " in export


def _section(doc, heading):
    level = heading.split(" ")[0]
    return re.split(rf"\n#{{1,{len(level)}}} ", doc.read_text().split(heading)[1])[0]


LOGIN_STEPS = [(SETUP, "## Step 5"), (GUIDE, "## Change or reset your password")]


@pytest.mark.parametrize("doc,heading", LOGIN_STEPS, ids=["first-login", "change-login"])
def test_readers_choose_their_own_login(doc, heading, tmp_path):
    section = _section(doc, heading)
    command = next(c for c in _commands(section) if "> fly.secrets" in c)
    subprocess.run(["bash", "-c", command], cwd=tmp_path, check=True)
    made = tmp_path / "fly.secrets"

    assert stat.S_IMODE(made.stat().st_mode) == 0o600
    values = dict(line.split("=", 1) for line in made.read_text().splitlines())
    # Left blank on purpose: a login printed in public docs would get used.
    assert values[remote.USERNAME_VAR] == values[remote.PASSWORD_VAR] == ""
    if doc == SETUP:
        assert re.fullmatch(r"[0-9a-f]{64}", values[remote.API_KEY_VAR])
    else:
        assert remote.API_KEY_VAR not in values
    assert "open -e fly.secrets" in _commands(section) and "nano fly.secrets" in _commands(section)
    assert remote.USERNAME_VAR in section and remote.PASSWORD_VAR in section
    assert f"at least {remote.MIN_PASSWORD_LENGTH} characters" in section


@pytest.mark.parametrize("doc,heading", LOGIN_STEPS, ids=["first-login", "change-login"])
@pytest.mark.parametrize("username,password,expected", [
    ("sam", "river-candle-9", ["username: ok", "password: ok"]),
    ("sam", "river-candl", ["username: ok", "password: too short, or has a space or symbol"]),
    ("sam", "river candle 9", ["username: ok", "password: too short, or has a space or symbol"]),
    ("sam", 'river#"candle', ["username: ok", "password: too short, or has a space or symbol"]),
    ("", "", ["username: blank", "password: too short, or has a space or symbol"]),
])
def test_login_is_checked_before_it_is_sent(doc, heading, username, password, expected, tmp_path):
    # A password the app refuses takes a running site offline.
    commands = _commands(_section(doc, heading))
    check = next(c for c in commands if c.startswith("awk"))
    assert commands.index(check) < next(i for i, c in enumerate(commands) if c.startswith("fly secrets import"))
    (tmp_path / "fly.secrets").write_text(
        f"{remote.USERNAME_VAR}={username}\n{remote.PASSWORD_VAR}={password}\n{remote.API_KEY_VAR}=key\n"
    )

    result = subprocess.run(["bash", "-c", check], cwd=tmp_path, check=True, capture_output=True, text=True)

    assert result.stdout.splitlines() == expected


def test_moving_an_install_adds_a_public_address_before_deploying():
    # Fly doesn't add one by itself once the temporary upload machine has run.
    section = _section(GUIDE, "## Move an existing install")
    steps = ["fly machine destroy", "fly ips allocate-v4 --shared", "fly ips allocate-v6", "#step-6-put-it-online"]
    positions = [section.index(step) for step in steps]
    assert positions == sorted(positions)


def test_paid_addresses_are_never_suggested():
    commands = _commands(SETUP.read_text()) + _commands(GUIDE.read_text())
    assert {c for c in commands if "allocate-v4" in c} == {"fly ips allocate-v4 --shared"}


def test_setup_guide_says_what_to_do_when_the_address_does_not_open():
    assert "self-hosting.md#the-address-doesnt-open" in _section(SETUP, "## Step 6")
    assert "fly ips list" in _commands(_section(GUIDE, "## The address doesn't open"))


def test_moving_an_install_uploads_before_the_first_deploy():
    section = GUIDE.read_text().split("## Move an existing install")[1].split("\n## ")[0]
    assert "Don't deploy yet" in section
    assert section.index("docker stop athlytics") < section.index("fly ssh sftp put") < section.index("#step-6-put-it-online")


def test_a_startup_fix_always_ends_with_a_deploy():
    # Changing a secret only restarts machines that are still running.
    section = GUIDE.read_text().split("## The app won't start")[1].split("\n## ")[0]
    assert "fly deploy --ha=false" in _commands(section)


def test_garmin_rescue_disconnects_before_reconnecting():
    # A source that is still connected hides the connect form and keeps retrying.
    section = GUIDE.read_text().split("## Garmin refuses the login")[1].split("\n## ")[0]
    assert "Disconnect Garmin" in section
    assert section.index("Disconnect Garmin") < section.index("login_garmin.py") < section.index("fly ssh sftp put")


@pytest.mark.parametrize("doc", [SETUP, GUIDE], ids=lambda path: path.name)
def test_docs_describe_the_garmin_errors_the_app_shows(doc):
    from app.connect_errors import CONNECT_ERRORS

    text = doc.read_text()
    assert "Internal Server Error" not in text
    assert "refusing logins" in text and "refusing logins" in CONNECT_ERRORS["garmin_blocked"]
    assert "couldn't log in to Garmin" in text and "couldn't log in to Garmin" in CONNECT_ERRORS["garmin_unavailable"]
