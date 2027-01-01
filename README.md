# Athlytics 🏃‍♂️⚡

> **Your personal health data, 100% self-hosted and private — paired with an evidence-based AI sports coach that speaks MCP.**

[![Tests](https://github.com/mrtial/Athlytics/actions/workflows/tests.yml/badge.svg)](https://github.com/mrtial/Athlytics/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/)
[![Docker Ready](https://img.shields.io/badge/docker-ready-2496ED.svg?logo=docker&logoColor=white)](https://www.docker.com/)
[![MCP Server](https://img.shields.io/badge/MCP-Enabled-8A2BE2.svg)](https://modelcontextprotocol.io/)

---

Athlytics brings together your health, recovery, and workout data from your favorite wearables (**Garmin Connect**, **Strava**, **Apple Health**, **Mi Fitness**, and **Tonal**), stores it in a database you control, and powers both a web dashboard and a bidirectional **AI Coach** using the [Model Context Protocol (MCP)](https://modelcontextprotocol.io/).

With Athlytics, you get complete data privacy, zero subscription lock-in, and an intelligent AI coach capable of checking your recovery, detecting fatigue, and writing structured training plans directly to your dashboard.

<div align="center">

<img width="33%" alt="Athlytics Dashboard Overview" src="https://github.com/user-attachments/assets/a2d624fc-043b-453e-b4f1-080f2c411afa" />
<img width="33%" alt="Metric Detail & Analytics" src="https://github.com/user-attachments/assets/ed71a318-1858-43aa-97dc-92aa3831309d" />
<img width="33%" alt="AI Coach & Training Plans" src="https://github.com/user-attachments/assets/9434db06-906b-4c18-a992-7458c7fdbbda" />

</div>

---

## ✨ Why Athlytics?

- 🔒 **Private & Self-Hosted**: All metrics live in one SQLite database, on your computer or on a server you control. Passwords and API tokens are encrypted at rest with Fernet (AES-128-CBC / HMAC-SHA256). Zero cloud telemetry or data harvesting.
- ⌚ **Multi-Wearable Support**: Headless, resumable synchronization with Garmin Connect, Strava, Apple Health, Mi Fitness, and Tonal smart gym.
- 📈 **Sports-Science Intelligence**: Trailing rolling baselines (7d, 14d, 30d), period-over-period deltas, and statistical anomaly detection ($|z| \ge 2.0$) for early fatigue and sickness warnings.
- 🤖 **Actionable AI Coach via MCP**: Gives AI assistants (Claude, Gemini, ChatGPT) living health context (`athlytics://`) and bidirectional tools to query trends, set goals, log coach notes, and build periodized training plans.
- 🎨 **Web Dashboard**: Clean interface with Dark, Light, and System themes, athlete personas (*Endurance Runner*, *Strength & General Fitness*, *Sleep & Recovery Focus*), and interactive progress charts.

---

## Choose how to run it

| | Option A: Run locally | Option B: Host it on Fly.io |
| :--- | :--- | :--- |
| **Good for** | Trying it out, or using it at your desk | Using Claude on your phone, with your computer off |
| **Where your data lives** | On your computer | On a server you rent from Fly.io |
| **Who can reach it** | Devices on your network | Anyone with your password or key |
| **Daily sync** | Only while your computer is on | Every day |
| **Cost** | Free | About $3.84 a month of usage, which Fly's Free plan covers up to $5 |
| **You need** | Docker | A Fly.io account with a payment card |
| **Setup** | One command | Nine steps |

Not sure? Start with Option A. You can [move to Fly.io later](docs/self-hosting.md#move-an-existing-install) and keep your data.

### Option A: Run locally

With Docker installed, run this in the project folder:

```bash
docker compose up -d --build
```

Then open **[http://localhost:8000](http://localhost:8000)** to create your account, choose your athlete persona, and connect your data sources. To connect your AI assistant, see the [AI Coach & MCP Guide](docs/ai-coach.md).

> [!TIP]
> **Prefer to have an AI assistant do it?** Paste this into Claude Code, Cursor, or another assistant that can run commands:
> ```text
> I want to set up and run Athlytics on my computer.
> Please help me:
> 1. Start the application using Docker Compose (`docker compose up -d --build`).
> 2. Verify that the web dashboard is running at http://localhost:8000.
> 3. Connect my AI client to the Athlytics MCP server so you can act as my personal health and training coach.
> Walk me through each step and help me connect my wearable data!
> ```

### Option B: Host it yourself on Fly.io

You'll end up with a private dashboard at `https://your-app-name.fly.dev` and an address you can add to Claude.

**Before you start, know what you're agreeing to:**

- **Your health data and wearable logins will be on a server on the internet.** You control it, and it's protected by a password and a key.
- **Anyone who has the key can read and change your data.** Treat it like a password.
- **If you go over $5 of usage in a month, Fly bills you for the whole month,** not just the extra. The setup below is expected to use about $3.84. Prices are from January 2027, so check [Fly's pricing](https://fly.io/docs/about/pricing/) first.

Everywhere you see `your-app-name`, use the name you choose in step 3. On Windows, use [WSL](https://learn.microsoft.com/windows/wsl/install) and follow the Linux instructions.

#### Step 1: Get what you need

1. Create a [Fly.io account](https://fly.io) and add a payment card. Without one, Fly stops your app after a few minutes.
2. Install [Git](https://git-scm.com/downloads) if you don't have it.
3. Install Fly's command-line tool. On a Mac with Homebrew, run the command below. For anything else, use [Fly's install page](https://fly.io/docs/flyctl/install/).

   ```bash
   brew install flyctl
   ```
4. Sign in:

   ```bash
   fly auth login
   ```

**You should see:** your browser opens, and the terminal says you're logged in.

#### Step 2: Get the code

```bash
git clone https://github.com/mrtial/Athlytics.git
cd Athlytics
```

**You should see:** a new `Athlytics` folder. Run every command from here on inside it.

#### Step 3: Name your app

Make your own copy of the settings file:

```bash
cp deploy/fly/fly.example.toml fly.toml
```

Open `fly.toml` in a text editor and change the two lines marked `CHANGE`. Use the same name in both. It can have lowercase letters, numbers and dashes. Then create the app with that name:

```bash
fly apps create your-app-name
```

**You should see:** a message that the app was created. If the name is taken, pick another and change both lines again.

#### Step 4: Create storage

```bash
fly volumes create athlytics_data --region iad --size 1 --snapshot-retention 14 --yes
```

**You should see:** the details of a 1 GB volume in region `iad`. Fly backs it up daily and keeps each backup for 14 days.

#### Step 5: Choose your login and create your key

You'll log in to the dashboard with a username and password you choose here. Claude uses a separate key, which this creates for you.

1. Create a file for all three:

   ```bash
   (umask 077 && printf 'ATHLYTICS_ADMIN_USERNAME=\nATHLYTICS_ADMIN_PASSWORD=\nATHLYTICS_MCP_API_KEY=%s\n' "$(openssl rand -hex 32)" > fly.secrets)
   ```
2. Open it. On a Mac:

   ```bash
   open -e fly.secrets
   ```

   On Linux or WSL:

   ```bash
   nano fly.secrets
   ```
3. Fill in the first two lines. Type straight after each `=`, with no spaces:
   - **`ATHLYTICS_ADMIN_USERNAME=`** Any name you like.
   - **`ATHLYTICS_ADMIN_PASSWORD=`** A password you'll remember, with at least 12 characters. Four or more random words joined by dashes are easy to remember and hard to guess. Use only letters, numbers and dashes, and don't reuse a password from another site, because your dashboard is on the internet.
4. Leave the `ATHLYTICS_MCP_API_KEY=` line as it is, and **copy the key into your password manager**. You'll need it in step 8, and nobody has to remember it. Then save the file and close it. In `nano`, that's Ctrl+O, Enter, then Ctrl+X.
5. Check the file. This doesn't show your password:

   ```bash
   awk -F= '/USERNAME/{print ($2 != "" ? "username: ok" : "username: blank")} /PASSWORD/{print ($2 ~ /^[A-Za-z0-9-]+$/ && length($2) >= 12 ? "password: ok" : "password: too short, or has a space or symbol")}' fly.secrets
   ```

   If either line isn't `ok`, open the file, fix it and save it again. Athlytics won't start with a password that's too short.
6. Send all three to Fly:

   ```bash
   fly secrets import --stage < fly.secrets
   ```
7. Delete the file:

   ```bash
   rm fly.secrets
   ```

**You should see:** a message that the secrets are staged. They take effect in the next step. To change your login later, see [Change or reset your password](docs/self-hosting.md#change-or-reset-your-password).

#### Step 6: Put it online

```bash
fly deploy --ha=false
```

The first time takes a few minutes. `--ha=false` matters: without it, Fly may create a second machine, which costs extra and can't share your database.

**You should see:** the deploy finish without errors, and `https://your-app-name.fly.dev/healthz` show `{"status":"ok"}` in your browser. If the deploy fails, see [The app won't start](docs/self-hosting.md#the-app-wont-start). If your browser can't find the address, see [The address doesn't open](docs/self-hosting.md#the-address-doesnt-open).

#### Step 7: Open the dashboard

Go to `https://your-app-name.fly.dev` and log in with the username and password from step 5. Answer the setup questions, then connect your data sources.

**You should see:** the first sync start after you connect a source. If Athlytics says Garmin is refusing logins, or that it couldn't log in to Garmin, don't keep trying. See [Garmin refuses the login](docs/self-hosting.md#garmin-refuses-the-login).

#### Step 8: Connect Claude

Use your own Claude account, on any personal plan. The Free plan allows one custom connector. **Don't add this to a work or school account:** on Team and Enterprise plans, a connector's key is shared, so other people could see your health data.

1. On the web, open [Claude's connector settings](https://claude.ai/customize/connectors).
2. Choose **+ Add**, then **Add custom connector**.
3. Enter `https://your-app-name.fly.dev/mcp` and choose **Continue**.
4. Under **Sign-in method**, choose **API key**.
5. Paste the key from step 5 (`ATHLYTICS_MCP_API_KEY`). For **Send as**, choose **Authorization: Bearer**.
6. Choose **Add**.

**You should see:** Athlytics in your list of connectors.

#### Step 9: Check that it works

Start a new chat in Claude and ask:

```text
What Athlytics metrics do I have?
```

Then ask again in the Claude app on your phone, with your computer off.

**You should see:** Claude use Athlytics and list your metrics. The list may be short until the first sync finishes.

**What next?** The [self-hosting guide](docs/self-hosting.md) covers updates, backups, checking your costs, changing your key or password, and fixing problems.

---

## 📚 Documentation Hub

Explore our guides to get the most out of Athlytics:

| Guide | Description |
| :--- | :--- |
| ☁️ **[Self-Hosting Guide](docs/self-hosting.md)** | After hosting on Fly.io: updates, backups, costs, changing your key or password, moving an existing install, and fixing problems. |
| 🛠️ **[Developer & Setup Guide](docs/development.md)** | Local Python setup, running with Docker, MCP server usage, running the test suite, and managing the dev sandbox database. |
| 🔌 **[Data Sources & Integrations](docs/integrations.md)** | Step-by-step guides for connecting Garmin, Strava, Apple Health (with iOS Shortcut), Mi Fitness (QR login), and Tonal. |
| 🤖 **[AI Coach & MCP Guide](docs/ai-coach.md)** | How to connect your AI assistant, browse built-in coaching skills, and copy-paste prompt templates for daily check-ins. |
| 🏃 **[Training Plans & Adaptive Coaching](docs/training-plans.md)** | Evidence-based training principles (recovery gating, 10% volume rule, deloads) and how to adapt plans over time. |

---

## 🧭 Project Structure

```text
athlytics/
├── core/             # Pure sports-science logic, storage, and provider adapters
├── app/              # FastAPI web dashboard, UI templates, and auth
├── mcp_server/       # Model Context Protocol server (bidirectional AI tools & living context)
├── skills/           # Bundled playbooks for Claude, Gemini, and OpenAI
├── deploy/           # Example settings for hosting on Fly.io
├── docs/             # Full user, integration, and developer documentation
├── scripts/          # Helper utilities (interactive MFA login, database backup/restore)
├── tests/            # 600+ unit, integration, and MCP contract tests
└── docker-compose.yml# Single-command Docker orchestration
```

---

## 📄 License & Open Source

Athlytics is free and open-source software licensed under the **[MIT License](LICENSE)**. You are free to use, modify, and distribute it for personal or commercial use.
