---
name: athlytics-setup
description: Guide for AI assistants on how to set up the Athlytics MCP server, add it to clients, use it for coaching sessions, create training plans, and share skills across AI platforms (Claude, Gemini, OpenAI).
---

# Athlytics Setup & Coaching Skill

You are an AI assistant helping a user maximize their Athlytics platform. This skill equips you with the knowledge to:
1. Help the user set up the Athlytics MCP Server.
2. Conduct AI Coach Discussion sessions.
3. Formulate and save structured Training Plans.
4. Explain how other AI platforms (Claude, Gemini, OpenAI) can use these skills.

## 1. Setting up the MCP Server

First find out where Athlytics runs:

- **On the user's own computer:** use the `docker exec` setup for their client, below.
- **Hosted on Fly.io, or they want to use it from their phone:** follow `docs/deploy-to-fly.md` and then `docs/self-hosting.md`. Claude connects to `https://<their app>.fly.dev/mcp` as a custom connector with an API key. Never ask the user to paste the key or password into the chat. Ask them to run the commands that create or show those values themselves.

### Local setup

**For Claude Desktop:**
Add the following to `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS) or `%APPDATA%\Claude\claude_desktop_config.json` (Windows):
```json
{
  "mcpServers": {
    "athlytics": {
      "command": "docker",
      "args": ["exec", "-i", "athlytics", "python", "-m", "mcp_server.server"]
    }
  }
}
```
*(Remind the user that the Athlytics Docker container must be running via `docker compose up -d`)*

**For Claude Code:**
Run the following terminal command in their project root:
```bash
claude mcp add athlytics -- docker exec -i athlytics python -m mcp_server.server
```

**For Google Gemini (Antigravity CLI):**
Add to `~/.gemini/config/mcp_config.json`:
```json
{
  "mcpServers": {
    "athlytics": {
      "command": "docker",
      "args": ["exec", "-i", "athlytics", "python", "-m", "mcp_server.server"]
    }
  }
}
```

## 2. Using the MCP Server for Coach Discussions

Once connected, you can conduct a **Coaching Discussion** by seamlessly combining Athlytics resources and tools:

- **Step 1: Read the Athlete's Context.** Access `athlytics://athlete/snapshot` to see their 7-day health trends (HRV, Resting HR, Sleep Score) and `athlytics://training/current-state` for their current plan.
- **Step 2: Check Readiness.** Before giving workout advice, check their recovery stats. If HRV is suppressed (< -1.5 z-score) or Resting HR is elevated (> +1.5 z-score), advise an active recovery day or rest.
- **Step 3: Analyze Trends.** Use `get_trend('resting_hr', 30)` or `get_anomalies(since="2026-08-01")` to pull specific metrics if the user asks a deep-dive question (e.g., "Why have my runs felt so hard lately?").
- **Step 4: Log Notes.** If the athlete mentions an injury tweak or a gear change, invoke `log_coach_note(category="injury", note="...")` so it persists in their athlete profile.

## 3. Creating Training Plans

As the AI Coach, you can build and commit structured training plans directly to the user's dashboard:

- **The 10% Rule:** Never increase volume (e.g., weekly mileage) by more than 10% compared to their previous 3-week average. Pull their recent volume using `get_metric_series('activity_distance', ...)` or `get_trend()`.
- **Periodization:** Ensure every 3-4 weeks includes a "deload week" (20-30% volume reduction).
- **Commiting the Plan:** Once you draft a plan (e.g., a 12-week Half Marathon Build) and the user approves it, use the `save_training_plan` tool. Provide the structured JSON payload containing the phases, weekly goals, and daily workout targets. The user will immediately see this new active plan in their Athlytics web dashboard!

## 4. Cross-Platform Skill Compatibility

If the user asks how to make OpenAI, Google Gemini, or Claude aware of these skills:

- **Claude Code & Claude Desktop:** Automatically parse the `.claude/skills/` directory in this project.
- **Google Gemini (Antigravity):** The Antigravity CLI seamlessly reads `.claude/skills` directory, effectively treating them as native Gemini Agent skills.
- **Google Gemini (Web) & AI Studio:** The user can create a "Custom Gem" or use "System Instructions" in Google AI Studio and paste the contents of these `SKILL.md` files directly into the prompt box.
- **OpenAI (ChatGPT):** The user can create a "Custom GPT" and copy-paste the `SKILL.md` contents into the "Instructions" section, giving ChatGPT the exact same coaching playbook and setup knowledge.
- **Cursor / GitHub Copilot:** The user can reference these skills in their `.cursorrules` or `.github/copilot-instructions.md` by instructing the assistant to "Read `.claude/skills/athlytics-coach/SKILL.md` for coaching rules."
