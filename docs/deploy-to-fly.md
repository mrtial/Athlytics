# Host Athlytics on Fly.io

Nine steps to put Athlytics on a server, so you can use it from Claude on your phone with your computer off. You'll end up with a private dashboard at `https://your-app-name.fly.dev` and an address you can add to Claude.

Moving an install you already have? Start with [Move an existing install](self-hosting.md#move-an-existing-install), which tells you when to come back here. To run Athlytics on your computer instead, see [Option A in the README](../README.md#option-a-run-locally).

**Before you start, know what you're agreeing to:**

- **Your health data and wearable logins will be on a server on the internet.** You control it, and it's protected by a password and a key.
- **Anyone who has the key can read and change your data.** Treat it like a password.
- **Fly is free only up to $5 of usage a month.** If your total for the month is $5 or less, you pay nothing. If it's more, you pay all of it: $6 of usage costs $6, not $1. The setup below is expected to use about $3.84. Prices are from January 2027, so check [Fly's pricing](https://fly.io/docs/about/pricing/) first.

Everywhere you see `your-app-name`, use the name you choose in step 3. On Windows, use [WSL](https://learn.microsoft.com/windows/wsl/install) and follow the Linux instructions.

## Step 1: Get what you need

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

## Step 2: Get the code

```bash
git clone https://github.com/mrtial/Athlytics.git
cd Athlytics
```

**You should see:** a new `Athlytics` folder. Run every command from here on inside it.

## Step 3: Name your app

Make your own copy of the settings file:

```bash
cp deploy/fly/fly.example.toml fly.toml
```

Open `fly.toml` in a text editor and change the two lines marked `CHANGE`. Use the same name in both. It can have lowercase letters, numbers and dashes. Then create the app with that name:

```bash
fly apps create your-app-name
```

**You should see:** a message that the app was created. If the name is taken, pick another and change both lines again.

## Step 4: Create storage

```bash
fly volumes create athlytics_data --region iad --size 1 --snapshot-retention 14 --yes
```

**You should see:** the details of a 1 GB volume in region `iad`. Fly backs it up daily and keeps each backup for 14 days.

## Step 5: Choose your login and create your key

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

**You should see:** a message that the secrets are staged. They take effect in the next step. To change your login later, see [Change or reset your password](self-hosting.md#change-or-reset-your-password).

## Step 6: Put it online

```bash
fly deploy --ha=false
```

The first time takes a few minutes. `--ha=false` matters: without it, Fly may create a second machine, which costs extra and can't share your database.

**You should see:** the deploy finish without errors, and `https://your-app-name.fly.dev/healthz` show `{"status":"ok"}` in your browser. If the deploy fails, see [The app won't start](self-hosting.md#the-app-wont-start). If your browser can't find the address, see [The address doesn't open](self-hosting.md#the-address-doesnt-open).

## Step 7: Open the dashboard

Go to `https://your-app-name.fly.dev` and log in with the username and password from step 5. Answer the setup questions, then connect your data sources.

**You should see:** the first sync start after you connect a source. If Athlytics says Garmin is refusing logins, or that it couldn't log in to Garmin, don't keep trying. See [Garmin refuses the login](self-hosting.md#garmin-refuses-the-login).

## Step 8: Connect Claude

Use your own Claude account, on any personal plan. The Free plan allows one custom connector. **Don't add this to a work or school account:** on Team and Enterprise plans, a connector's key is shared, so other people could see your health data.

1. On the web, open [Claude's connector settings](https://claude.ai/customize/connectors).
2. Choose **+ Add**, then **Add custom connector**.
3. Enter `https://your-app-name.fly.dev/mcp` and choose **Continue**.
4. Under **Sign-in method**, choose **API key**.
5. Paste the key from step 5 (`ATHLYTICS_MCP_API_KEY`). For **Send as**, choose **Authorization: Bearer**.
6. Choose **Add**.

**You should see:** Athlytics in your list of connectors.

## Step 9: Check that it works

Start a new chat in Claude and ask:

```text
What Athlytics metrics do I have?
```

Then ask again in the Claude app on your phone, with your computer off.

**You should see:** Claude use Athlytics and list your metrics. The list may be short until the first sync finishes.

**What next?** The [self-hosting guide](self-hosting.md) covers updates, backups, checking your costs, changing your key or password, and fixing problems.
