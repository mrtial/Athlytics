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

You'll get a private dashboard at your own `fly.dev` address, and Athlytics in Claude on any device.

Before you choose this, know that your health data and wearable logins will be on a server on the internet, protected by a password and a key. You also need a payment card. If your total for the month is $5 or less, you pay nothing. If it's more, you pay all of it: $6 of usage costs $6, not $1.

**➡️ [Set it up in nine steps](docs/deploy-to-fly.md)**

---

## 📚 Documentation Hub

Explore our guides to get the most out of Athlytics:

| Guide | Description |
| :--- | :--- |
| 🚀 **[Host Athlytics on Fly.io](docs/deploy-to-fly.md)** | The nine steps to put Athlytics on a server and connect it to Claude. |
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
