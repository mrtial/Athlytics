# Self-Hosting Guide (Fly.io)

For looking after an Athlytics install on Fly.io. If you haven't set one up yet, start with [Host Athlytics on Fly.io](deploy-to-fly.md).

Run every command inside your `Athlytics` folder, where your `fly.toml` is. Replace `your-app-name` with your app's name. On Windows, use [WSL](https://learn.microsoft.com/windows/wsl/install).

- [Connect your data sources](#connect-your-data-sources)
- [Add it to your phone](#add-it-to-your-phone)
- [Update to the latest version](#update-to-the-latest-version)
- [Back up your data](#back-up-your-data)
- [Check your costs](#check-your-costs)
- [Replace your key](#replace-your-key)
- [Change or reset your password](#change-or-reset-your-password)
- [Move an existing install](#move-an-existing-install)
- [The app won't start](#the-app-wont-start)
- [The address doesn't open](#the-address-doesnt-open)
- [Claude can't connect](#claude-cant-connect)
- [Garmin refuses the login](#garmin-refuses-the-login)
- [What's protected and what isn't](#whats-protected-and-what-isnt)
- [Stop hosting](#stop-hosting)

---

## Connect your data sources

Follow [Data Sources & Integrations](integrations.md), with these differences:

- **Strava:** use `your-app-name.fly.dev` as the Authorization Callback Domain and `https://your-app-name.fly.dev` as the website.
- **Apple Health Shortcut:** use the `https://your-app-name.fly.dev` address. Your phone doesn't need to be on your home network.
- **Garmin with two-step login:** enter the code on the dashboard when it asks. You don't need the `docker exec` command.
- **Full history syncs:** use the **Full History Sync** button in the Garmin section of the Connections page. It appears once Garmin is connected, covers all your sources, and runs in the background. Claude can't start one on a hosted install, because it takes longer than a chat can wait.

## Add it to your phone

Athlytics can sit on your home screen and open full screen like an app. It opens on your training plan.

- **iPhone:** open `https://your-app-name.fly.dev` in Safari, tap **Share**, then **Add to Home Screen**. If you see **Open as Web App**, leave it on.
- **Android:** open it in Chrome, tap the **⋮** menu, then **Add to Home screen** or **Install app**.

The icon uses the accent colour you have when you install it. If you change your accent later, an iPhone keeps the old icon until you delete the app from your home screen and add it again. Android may update it after a while.

Log in once inside the new app, even if you're already logged in in the browser. You'll be asked again every 30 days. It needs an internet connection, and it updates itself when you update Athlytics.

## Update to the latest version

[Download a backup](#back-up-your-data) first. Then:

```bash
git pull
```

```bash
fly deploy --ha=false
```

Your data, logins and `fly.toml` are kept. If the release changed `deploy/fly/fly.example.toml`, copy those changes into your own `fly.toml` before deploying.

## Back up your data

**Automatic:** Fly saves a snapshot of your storage every day and keeps each one for 14 days. Snapshots stay on Fly, so download your own copy now and then.

**Download a copy** of your metrics, activities, plans and notes:

```bash
fly ssh console -C "python /app/scripts/export_db.py --db /data/athlytics.db --output /data/backup.sql"
```

```bash
fly ssh sftp get /data/backup.sql "athlytics-backup-$(date +%Y%m%d).sql"
```

```bash
fly ssh console -C "rm /data/backup.sql"
```

**Protect this file like a password.** It isn't encrypted, and it holds your health data plus your current dashboard logins and Apple Health token, so someone who has it could get into your dashboard. If it leaks, [change your password](#change-or-reset-your-password) and regenerate the Apple Health token on the Connections page. The file doesn't include your wearable logins. To open it on your computer, see [Backup and Restore](development.md#backup-and-restore).

**Restore a snapshot.** This puts everything back as it was on that day, in new storage. The current storage is left alone.

1. Find your volume's ID, then list its snapshots:

   ```bash
   fly volumes list
   ```

   ```bash
   fly volumes snapshots list VOLUME_ID
   ```
2. Create new storage from the snapshot you want:

   ```bash
   fly volumes create athlytics_restored --snapshot-id SNAPSHOT_ID --region iad --size 1 --snapshot-retention 14 --yes
   ```
3. In `fly.toml`, change `source = "athlytics_data"` to `source = "athlytics_restored"`.
4. Remove the old machine. This doesn't delete any storage. Get its ID from `fly machine list`:

   ```bash
   fly machine destroy --force MACHINE_ID
   ```
5. Deploy again:

   ```bash
   fly deploy --ha=false
   ```

Once you're sure everything is there, delete the old volume with `fly volumes destroy VOLUME_ID`, since Fly charges for storage you aren't using. **This can't be undone**, so check the ID first.

## Check your costs

The setup in [the nine steps](deploy-to-fly.md) is expected to use about **$3.84 a month**: $3.69 for the machine and $0.15 for 1 GB of storage (January 2027 prices). If your total for the month is $5 or less, you pay nothing. If it's more, you pay all of it: $6 of usage costs $6, not $1. Going over also moves you from Fly's Free plan to its paid Developer plan.

- **Your usage so far:** open Billing in the [Fly dashboard](https://fly.io/dashboard). Set a spend alert there too. An alert emails you but doesn't stop the spending.
- **You should have one machine:**

  ```bash
  fly machine list
  ```
- **You should have one volume:**

  ```bash
  fly volumes list
  ```
- **Memory:** open your app in the Fly dashboard and choose Metrics. The machine has 512 MB. Moving to 1 GB would take you over $5 a month.

## Replace your key

Do this if the key may have leaked. The old key stops working straight away.

1. Create a new key and save it in your password manager:

   ```bash
   (umask 077 && printf 'ATHLYTICS_MCP_API_KEY=%s\n' "$(openssl rand -hex 32)" > fly.secrets)
   ```

   ```bash
   cat fly.secrets
   ```
2. Send it to Fly, which restarts the app, then delete the file:

   ```bash
   fly secrets import < fly.secrets
   ```

   ```bash
   rm fly.secrets
   ```
3. In [Claude's connector settings](https://claude.ai/customize/connectors), remove Athlytics and add it again with the new key, as in [step 8 of the setup](deploy-to-fly.md#step-8-connect-claude).

The Apple Health Shortcut uses its own token, which still works. If that leaked too, choose **Regenerate Token** on the Connections page.

## Change or reset your password

This also works if you've forgotten the old one. It logs out every browser. It doesn't affect Claude or the Apple Health Shortcut, which have their own keys.

1. Create a file for your new login:

   ```bash
   (umask 077 && printf 'ATHLYTICS_ADMIN_USERNAME=\nATHLYTICS_ADMIN_PASSWORD=\n' > fly.secrets)
   ```
2. Open it. On a Mac:

   ```bash
   open -e fly.secrets
   ```

   On Linux or WSL:

   ```bash
   nano fly.secrets
   ```
3. Type your username after `ATHLYTICS_ADMIN_USERNAME=` and your new password after `ATHLYTICS_ADMIN_PASSWORD=`, with no spaces. Fill in both, even if only one is changing. The password needs at least 12 characters. Four or more random words joined by dashes are easy to remember and hard to guess. Use only letters, numbers and dashes. Then save the file and close it. In `nano`, that's Ctrl+O, Enter, then Ctrl+X.
4. Check the file. This doesn't show your password:

   ```bash
   awk -F= '/USERNAME/{print ($2 != "" ? "username: ok" : "username: blank")} /PASSWORD/{print ($2 ~ /^[A-Za-z0-9-]+$/ && length($2) >= 12 ? "password: ok" : "password: too short, or has a space or symbol")}' fly.secrets
   ```

   If either line isn't `ok`, open the file, fix it and save it again. Athlytics won't start with a password that's too short.
5. Send it to Fly, which restarts the app. Delete the file once that has worked:

   ```bash
   fly secrets import < fly.secrets
   ```

   ```bash
   rm fly.secrets
   ```

**Site offline after this?** The new login was refused. Fix it with the steps above, then [deploy again](#the-app-wont-start), because Fly doesn't restart an app that has stopped.

**Locked out?** After 10 wrong passwords, nobody can log in for 15 minutes. Browsers that are already logged in keep working, and so does Claude.

## Move an existing install

This moves the data and wearable logins from Athlytics in Docker on your computer to Fly.io.

**Never run both copies at once.** Each would renew your Garmin session separately and could log the other out, and their data would drift apart.

1. **Set up Fly.** Follow [steps 1 to 5 of the setup](deploy-to-fly.md), then come back here. In step 2, run `git pull` in the `Athlytics` folder you already have instead of cloning it again. **Don't deploy yet**, because Fly won't overwrite a database the app has already created.
2. **Stop the copy on your computer:**

   ```bash
   docker stop athlytics
   ```
3. **Copy your data out.** This makes a folder called `athlytics-move`, checks the copied database, and leaves the original alone:

   ```bash
   mkdir -m 700 athlytics-move
   docker run --rm -i --volumes-from athlytics -v "$PWD/athlytics-move:/out" athlytics:latest python - <<'PY'
   import os, shutil, sqlite3
   from pathlib import Path

   data, out = Path("/data"), Path("/out")
   source = sqlite3.connect(data / "athlytics.db")
   copy = sqlite3.connect(out / "athlytics.db")
   source.backup(copy)
   copy.execute("PRAGMA journal_mode=DELETE")
   print("Database check:", copy.execute("PRAGMA integrity_check").fetchone()[0])
   print("Readings:", copy.execute("SELECT COUNT(*) FROM metric_reading").fetchone()[0])
   copy.close()
   for file in [data / ".env", *data.glob("*.enc")]:
       if file.exists():
           shutil.copy2(file, out)
   if (data / "garmin_tokens").is_dir():
       shutil.copytree(data / "garmin_tokens", out / "garmin_tokens")
   owner = out.stat()
   for path in out.rglob("*"):
       os.chown(path, owner.st_uid, owner.st_gid)
   print("Copied:", ", ".join(sorted(p.name for p in out.iterdir())))
   PY
   ```

   **You should see:** `Database check: ok`, a number of readings, and a list of files including `.env` and `athlytics.db`.
4. **Upload it.** Start a temporary machine that holds your storage, then copy the folder to it:

   ```bash
   fly machine run python:3.11-slim sleep 3600 --name upload --region iad --vm-size shared-cpu-1x --volume athlytics_data:/data
   ```

   ```bash
   fly ssh sftp put --recursive athlytics-move /data/incoming
   ```
5. **Compare the two copies.** Both commands should print the same lines:

   ```bash
   (cd athlytics-move && find . -type f -exec shasum -a 256 {} + | sort)
   ```

   ```bash
   fly ssh console -C "sh -c 'cd /data/incoming && find . -type f -exec sha256sum {} + | sort'"
   ```
6. **Put the files in place:**

   ```bash
   fly ssh console -C "sh -c 'chmod -R go-rwx /data/incoming && mv /data/incoming/* /data/incoming/.env /data/ && rmdir /data/incoming && ls -lA /data'"
   ```
7. **Remove the temporary machine.** Your storage is kept. Get the machine's ID from `fly machine list`:

   ```bash
   fly machine destroy --force MACHINE_ID
   ```
8. **Give it a public address.** Fly normally does this on an app's first deploy, but may not after a temporary machine has been used. Both of these are free:

   ```bash
   fly ips allocate-v4 --shared
   ```

   ```bash
   fly ips allocate-v6
   ```
9. **Carry on from [step 6 of the setup](deploy-to-fly.md#step-6-put-it-online).** Log in with the new username and password, even if you didn't have a password before.
10. **Check your data.** Your history should be on the dashboard, and the Connections page should show your sources as connected. Choose **Sync Now** and check that each one finishes.
11. **Update your iPhone Shortcut,** if you use one for Apple Health. Change its address to `https://your-app-name.fly.dev` and keep the same token. Until you do, it keeps sending data to the stopped copy.
12. **Tidy up.** When you're happy, delete the `athlytics-move` folder. It contains your health data and the means to unlock your wearable logins. Keep the stopped Docker copy for a while as a fallback.

If your AI assistant on this computer was using `docker exec`, remove that entry and use the new connector.

**To go back:** stop the Fly machine with `fly machine stop MACHINE_ID`, then run `docker start athlytics`. Anything added on Fly since the move stays on Fly. Garmin may ask you to log in again.

## The app won't start

Look at the recent logs:

```bash
fly logs --no-tail
```

A line with `RemoteConfigError` names the setting to fix. It never shows the value.

| The message mentions | What to do |
| :--- | :--- |
| `ATHLYTICS_PUBLIC_URL` is not set | Add it under `[env]` in `fly.toml`, as in `deploy/fly/fly.example.toml`. Athlytics won't start with a key or password set but no address, because your data could end up online with no password. |
| `ATHLYTICS_PUBLIC_URL` must be just an https:// address | Use `https://your-app-name.fly.dev`, with nothing after it. |
| `ATHLYTICS_MCP_API_KEY` | It's missing, shorter than 32 characters, or contains spaces or unusual characters. [Replace your key](#replace-your-key). |
| Set both `ATHLYTICS_ADMIN_USERNAME` and `ATHLYTICS_ADMIN_PASSWORD` | Only one is set. Put both in `fly.secrets` and import them as in [Change or reset your password](#change-or-reset-your-password). |
| `ATHLYTICS_ADMIN_PASSWORD` must be at least 12 characters | [Choose a longer one](#change-or-reset-your-password). |
| The admin has no password yet | Set both the username and password, as above. |
| `ATHLYTICS_DB_PATH` | In `fly.toml`, it must be `/data/athlytics.db`, and `ATHLYTICS_DATA_DIR` must be `/data`. |

To see which secrets are set, without their values, run `fly secrets list`.

**After any of these fixes, deploy again.** Changing a secret only restarts an app that's still running, and yours may have stopped:

```bash
fly deploy --ha=false
```

## The address doesn't open

If the deploy worked but your browser says it can't find the site, check whether the app has a public address:

```bash
fly ips list
```

**If the list is empty,** add the two free addresses:

```bash
fly ips allocate-v4 --shared
```

```bash
fly ips allocate-v6
```

**If it lists addresses,** wait about ten minutes. If you opened the site before it had an address, your computer or router can remember that it didn't exist. A phone on mobile data usually finds it sooner.

## Claude can't connect

- **Check the app is up:** `https://your-app-name.fly.dev/healthz` should show `{"status":"ok"}`.
- **Check the address:** it ends in `/mcp`, with no slash after it. Opening it in a browser shows "Method Not Allowed", which is normal.
- **Check the key:** it's the long `ATHLYTICS_MCP_API_KEY` value, not your password or the Apple Health token. **Send as** should be **Authorization: Bearer**.
- **"A sync is already running":** something else is using that source. Try again in a few minutes.

## Garmin refuses the login

Garmin sometimes blocks new logins from servers. When you connect, Athlytics says that Garmin is refusing logins or that it couldn't log in to Garmin. Logging in once at home and uploading the saved session may get around it. You need [uv](https://docs.astral.sh/uv/getting-started/installation/) for this.

1. On the dashboard, open Connections. If Garmin is shown as connected, choose **Disconnect Garmin**, because otherwise Athlytics keeps retrying, which can make a block last longer. Your synced history stays.
2. If Garmin said there were too many attempts, wait a few hours. Then log in from your computer:

   ```bash
   uv run python scripts/login_garmin.py --data-dir ./garmin-login
   ```
3. Remove any old session on the server, because Fly never overwrites a file:

   ```bash
   fly ssh console -C "sh -c 'mkdir -p /data/garmin_tokens && rm -f /data/garmin_tokens/garmin_tokens.json'"
   ```
4. Upload the new one:

   ```bash
   fly ssh sftp put --mode 0600 garmin-login/garmin_tokens/garmin_tokens.json /data/garmin_tokens/garmin_tokens.json
   ```
5. Back on the Connections page, connect Garmin with your usual email and password. Athlytics uses the session you uploaded instead of logging in again.
6. Delete the `garmin-login` folder from your computer. It contains your Garmin login.

## What's protected and what isn't

- **Three things open your data.** Keep all of them private:

  | | What it opens | How to replace it |
  | :--- | :--- | :--- |
  | Password | The dashboard | [Change or reset your password](#change-or-reset-your-password) |
  | Key | Everything Claude can read and change, through `/mcp` | [Replace your key](#replace-your-key) |
  | Apple Health token | Reading your metrics, adding data and starting syncs | **Regenerate Token** on the Connections page |
- **The key and the token don't expire.** They work until you replace them.
- **Your wearable logins are encrypted, but the key that unlocks them is stored beside them.** That protects you if one file leaks, not if someone gets your whole volume or a snapshot. Protect your Fly account with two-factor login.
- **Fly.io runs the server,** so you're trusting them with the data on it.

## Stop hosting

[Download a backup](#back-up-your-data) first. Stopping the machine isn't enough to end all charges, because Fly still charges for storage. To remove everything:

```bash
fly apps destroy your-app-name
```

**This permanently deletes the app, your data and your secrets.** Then remove Athlytics from your connectors in Claude.
