# Oura Ring and multi-source metrics: design and plan

Status: **proposed, not built**. Written 2027-01-01 from research into Oura's API and the code at that time. The order of
work is at the end.

**Recommendation:** add a polled Oura provider that uses Oura's official API with OAuth2, run by the existing
daily sync. First make source priority work for any provider, because today's storage code would mix or
double-count Oura data. Leave out webhooks and Oura workouts at first. When any two sources report
the same metric, show both on the charts and let the AI coach help choose the main one.

**Check before building:** that a ring with an active membership is available for testing, and that Oura accepts an
`http://localhost` redirect address.

How each claim was checked:

- **(docs)**: Oura's own documentation, read 2027-01-01
- **(sandbox)**: seen in Oura's public fake-data API; the real API may differ
- **(tested)**: seen by running Athlytics' code on a throwaway database with made-up values
- **(third party)**: someone else's documentation
- **(unverified)**: not confirmed

## 1. Access routes

### Official API

| Question | Answer |
|---|---|
| Version | V2 only; V1 is gone. The current spec is 1.44 (docs: [API reference][api]) |
| Sign-in | OAuth2 only. Personal access tokens were deprecated in December 2025 and no longer work (docs: [API reference][api]) |
| Cost | The API is free (docs). Gen3 and newer rings need an active membership to use it, $5.99 a month or $69.99 a year in the US. Gen2 doesn't (docs: [API article][support-api], [membership][membership]) |
| Limits on users | 10 users per app without Oura's approval (docs). If each person registers their own app, as with Strava, approval is never needed |
| Scopes | `email`, `personal`, `daily`, `heartrate`, `workout`, `tag`, `session`, `spo2`, plus `heart_health`, which is in the spec but not on the sign-in page. Separated by spaces. The user can refuse any of them (docs: [authentication][auth]) |
| Rate limit | 5,000 requests per 5 minutes (docs: [errors][errors]). The newer text describes separate per-token and per-app limits without numbers. A 429 includes `Retry-After` |
| Required header | `User-Agent` on every request, or it may be rejected with a 403 (docs) |
| Access token | Typically lasts 30 days (docs). The response gives `expires_in`, not Strava's `expires_at` |
| Refresh token | **Works once.** Each refresh returns a new one that must be saved (docs) |
| Redirect address | Must exactly match one registered on the app; several can be registered (docs) |
| Webhooks | Need a public address. One subscription per data type and event, and subscriptions expire (docs). One source says after 90 days (third party: [Open Wearables][ow]) |
| Registering an app | [Developer portal][portal]; needs an Oura account. Reportedly needs no ring, membership or approval (third party: [Open Wearables][ow]) |

**`http://localhost` is unclear.** Oura's docs don't say. [Open Wearables][ow] says it is rejected and HTTPS is
required; [another developer's notes][notes] show it working. Only registering an app will settle it.

### Data export file

Requested from Oura's Membership Hub, as CSV. It can take up to 10 days and works without a membership
(docs: [export][export], [membership][membership]). Its fields are said to follow the API's data models. I haven't seen a real file.

### Through Apple Health

Oura writes sleep and its stages, steps, heart rate, breathing rate, active energy, mindful minutes and workouts.
Its list does **not** include HRV, resting heart rate, readiness, temperature or blood oxygen
(docs: [Apple Health][ah]). It also needs an iPhone, and a membership for Gen3 and newer.

**Double-counting is fixed.** The importer used to add every device's records together, so 8,000 and 7,500 steps
became 15,500 (tested). Since [PR #9][pr9], time that several devices cover counts once. The import still combines
them into one `apple_health` value, so this route can't show Garmin and Oura as separate lines.

## 2. Data

Daily summaries have one value per day. Sleep stages come in 30-second or 5-minute steps, and heart rate every
5 minutes (docs).

**How far back:** no limit is documented. The docs suggest requesting 1 to 3 months at a time. The sandbox
returned 10 years in one request, but that data is generated. Real history starts when the ring was first worn.

### Worth storing first

| Oura field | Athlytics `metric_type` | Notes |
|---|---|---|
| `sleep.average_hrv` | `hrv` (ms) | Night average, like Garmin's. Use the main sleep only. The API docs don't name the formula |
| `sleep.lowest_heart_rate` | `resting_hr` (bpm) | Oura has no single "resting" field; its app shows both lowest and average. The API's figure can differ slightly from the app's |
| `sleep.total_sleep_duration` | `sleep_duration` (hr) | Seconds divided by 3,600. Main sleep only; naps go to the sleep table |
| `daily_sleep.score` | `sleep_score` | 1 to 100, but Oura's own formula |
| `daily_activity.steps` | `steps` (count) | Oura's day starts at 4 a.m., so late-night steps can land on a different day from Garmin's |
| `daily_spo2.spo2_percentage.average` | `spo2` (percent) | Measured during sleep. Gen3 or newer |
| `daily_readiness.score` | **new:** `oura_readiness_score` | Not comparable with Garmin's Body Battery |
| `daily_readiness.temperature_deviation` | **new:** `oura_temperature_deviation` (°C) | Garmin sync has no equivalent. Possible early sign of illness |
| `sleep` periods and stages | `sleep_session`, `sleep_stage_segment` | See below |

Per `docs/provider-detail-data.md`, each new metric also needs a rule in the coaching check-in that uses it.

**Sleep table mapping.** Start and end, total, deep, light, REM, awake, average heart rate, HRV, breathing rate
and score all fit. Percentages can be calculated. Oura has nothing for sleep need, sleep stress, feedback text or the
rating labels, so those stay null. `restless_periods` looks similar to `restless_moments_count`, but I
couldn't confirm they measure the same thing.

Oura can return several sleep periods per day. Use `long_sleep` for the night and count `sleep` and `late_nap` as
naps. Skip `deleted` and `rest`; `rest` means a false detection.

### Leave for later

| Data | Why |
|---|---|
| Workouts | No average heart rate, and duplicates are likely (section 4) |
| `average_breath` to `respiration` | Measured asleep. Athlytics stores Garmin's **waking** rate first, so they aren't comparable |
| VO2 max, cardiovascular age | `vo2max` exists, but Garmin already fills it. Cardiovascular age would be new |
| Daytime stress, resilience, activity score, active calories | No coaching rule uses them yet |
| 5-minute heart rate, tags, sessions | Large or low value. Fetch on demand if ever needed |

## 3. Fit with the code

Strava is the template for sign-in, and Garmin for sleep detail.

| File | Change |
|---|---|
| `core/providers/oura.py` (new) | Token exchange and refresh, `OuraAuthError`, `OuraProvider`, sleep detail |
| `core/providers/registry.py` | New entry with `flow_type="oauth_redirect"` |
| `app/routes/oura_oauth.py` (new) | Authorize and callback routes, like `strava_oauth.py` |
| `app/main.py` | `oura_credentials.enc` store, pending sign-in state, new router |
| `app/sync.py` | An Oura block in `perform_sync_pass`, including sleep detail |
| `mcp_server/server.py` | `sync_oura_data`; fix both sleep tools (section 4) |
| `core/storage/db.py`, `core/storage/repository.py` | Source priority (section 4) |
| `core/scheduler/locks.py` | Add `oura` to the per-provider locks. They cover one process only |
| `core/security/credentials.py` | Safer file replacement (below) |
| `app/routes/connections.py`, `app/routes/data_sources.py`, `app/templates/partials/connect_sources.html` | Connect card, and a source picker that isn't fixed to Garmin and Apple Health |
| Other templates, `docs/integrations.md`, `README.md` | Provider lists |
| `tests/providers/`, `tests/app/`, `tests/storage/`, `tests/mcp_server/` | Tests |

`core/scheduler/sync.py` needs no change for daily metrics.

### Where copying Strava would go wrong

1. **Losing the refresh token.** It works once, so a crash between refreshing and saving means signing in again.
   `CredentialStore.save` overwrites the file in place; it should write a temporary file and then swap it in.
2. **Two processes refreshing at once.** The dashboard and a local MCP process could both use the same token, and
   one would fail. If a refresh is rejected, reload the saved file once and use the newer token if there is one.
3. **The last day goes missing.** Athlytics treats the end date as included, but the sandbox leaves it out. Request one
   extra day and filter by Oura's `day` field, which is right either way.
4. **An expired membership would be invisible.** A 403 during a fetch is only recorded as "failed", with no
   reason on the dashboard. Make one small request when the provider starts, and report a 403 as an
   `OuraAuthError` that mentions both membership and permissions.
5. **Sign-in protection.** Send and check `state`, and use PKCE, which Oura recommends. The Strava route now checks `state` ([PR #11][pr11]) but doesn't use PKCE.
6. **Memory during the first sync.** The sync handles one metric at a time, so cached responses pile up. Cache parsed values,
   and use Oura's `fields` option to skip the long heart rate lists. This matters on the 512 MB machine in the Fly.io example config.

**First sync:** five endpoints over 10 years in 30-day chunks is about 610 requests, far below the limit. With the
existing one-second pauses and eight metrics, expect roughly 16 minutes plus response time.

### Laptop and Fly.io

| | Laptop | Fly.io |
|---|---|---|
| Redirect address | `http://localhost:8000/oauth/oura/callback`, **if Oura accepts it** | `https://<app>.fly.dev/oauth/oura/callback` |
| Daily polling | Works while the laptop is on | Works |
| Webhooks | Not possible without a tunnel | Possible |

- The connect card should show the exact address to register. `localhost`, `127.0.0.1` and a different port all
  count as different addresses.
- On Fly, `deploy/fly/fly.example.toml` already sets `FORWARDED_ALLOW_IPS=*`, which makes the address `https://`.
- If Oura rejects localhost, the simplest free workaround is to register an HTTPS address you control and paste the
  returned code into Athlytics. A temporary tunnel also works.
- Don't run copies of the same login in both places: the first to refresh disables the other.

## 4. Overlap with Garmin

### What would happen today (tested)

| Situation | Result |
|---|---|
| Both report HRV on the same day | Garmin's value is used; Oura's stays stored but hidden |
| Only Oura has a value that day | Oura's value fills the gap, so **one trend line mixes two devices** |
| Oura and Apple Health, no Garmin | Apple Health wins |
| Oura and Mi Fitness, no Garmin | **Both values are returned** and averaged, because neither is in the priority list |
| You choose Oura for a metric | **Rejected**, by the code and by a database rule that allows only `garmin` and `apple_health` |
| Both have sleep detail for one night | `get_sleep_pattern` counts **two nights** and averages them. `get_sleep_detail` only looks for Garmin |
| Same workout, starts 3 minutes apart | Garmin's is kept, whichever synced first |
| Same workout, starts 8 minutes apart | **Both are kept** |
| Same workout in Oura and Tonal | Whichever synced first is kept, which could drop Tonal's |

Mixing devices matters most for HRV, resting heart rate and sleep score. A single Oura night could look like a
sudden change and set off an anomaly alert.

### How it should work

1. **Default order:** Garmin, Oura, Apple Health, Mi Fitness. Garmin stays first, so this step alone changes nothing you see. Oura goes
   above Apple Health because Oura also writes there.
2. **Any connected source can be chosen per metric**, for example Oura for sleep and Garmin for steps. The
   database rule can't be edited in place, so that small table has to be rebuilt once, keeping existing choices.
3. **Use one device throughout for `hrv`, `resting_hr` and `sleep_score`:** your chosen source, or else the first in the default
   order that has ever reported that metric. Show gaps as gaps. Don't decide this per date range: anomaly detection reads
   the baseline and the recent days separately, so it could still compare an Oura night with a Garmin baseline. Steps and
   sleep duration can keep filling day by day. This also changes how Garmin and Apple Health combine for those three metrics.
   These are the defaults; section 5 lets you change them per metric.
4. **One sleep session per night** in both sleep tools, following the `sleep_score` choice and naming the source.
5. **Don't import Oura workouts at first.** Those workouts normally already arrive from Garmin, Strava or Tonal. If added later, put Oura last
   in `ACTIVITY_SOURCE_PRIORITY` and compare overlapping times, since auto-detected starts may be more than 5 minutes off.

## 5. Several sources for one metric: show all, choose one

**This applies to every source, not only Oura:** Garmin, Apple Health, Mi Fitness, Oura and any added later. The code
should work from whichever sources have readings for a metric, never from a fixed list of names. Garmin and Oura are
used below as examples.

**Storage needs no change.** Readings are stored per source, so no source overwrites another.
`get_readings` hides one when reading back. It must keep doing that: `build_metric_detail` averages every reading
it gets for a day, so returning all of them would blend the devices.

### Charts show every source

- The detail chart draws one line per source, with a legend and every value on hover. The metric-detail API needs
  a separate series per source, read without the priority filter.
- HRV is a bar chart today. It switches to lines when more than one source has data.
- The small metric cards keep one number, from the main device, labelled with its name.

| Data | One line per source? |
|---|---|
| Any metric that several sources report, such as `resting_hr`, `hrv`, `sleep_duration`, `steps`, `spo2` | Yes. Compare direction more than exact numbers |
| `sleep_score` | Yes, with a note that each company uses its own formula |
| A company's own measure, such as Oura readiness or Garmin Body Battery | No. Different measures, so separate charts |
| Workouts | No. Keep one copy, or mileage counts twice |

### The coach helps choose the main device

Averages, trends, alerts and coaching need one value per day. Until you choose, the main device is the
first in the default order (section 4) that has reported the metric. After about 14 days with readings from two sources, the coach explains what it sees, suggests an option and asks.

| Finding | Suggestion |
|---|---|
| **Close:** the gap is small next to normal day-to-day changes | Keep the current main device and let the other fill missing days |
| **Steady gap:** they differ but rise and fall together | Pick one and don't fill gaps |
| **No pattern** | Pick one and don't mix. The data can't show which is right |

Rules:

- Athlytics calculates the comparison, so the coach doesn't judge from a few numbers.
- Each metric is asked about separately, and only once. It asks again only if something changes, such as a new device or a
  shift in the gap.
- It never switches devices without your yes, and you can change the choice at any time.
- Filled days are marked on the chart and in what the coach reads.
- Never offer filling for `sleep_score`, because each company's formula differs even when the numbers happen to be close.
- **No averaging of devices.** A day with only one device would jump to that device's level and look like a real
  change, and odd readings would be harder to trace.
- **With three or more sources,** compare each one with the main device. You choose one main device and, if the numbers are
  close, one source to fill gaps.
- **Apple Health may hold copies of another source's data.** Garmin Connect and Oura can both write there, so a close
  match may be the same readings twice, not two devices agreeing. The import doesn't keep the original device's name,
  so the coach should say this whenever it compares Apple Health with another source.

What it needs:

- The source allowed to fill gaps (or none), saved next to the main device in `metric_source_priority`. Add it in the same table rebuild as
  section 4, item 2. The dashboard, alerts and every chat then use the same choice.
- Two MCP tools: one compares two sources for a metric, one saves the choice.
- A rule in the coaching instructions and check-in skills for when to ask.
- Exact cut-offs for "close" and "steady". The 14 days is a starting point, not a tested number; set the rest
  using real data from two devices.

## 6. Approaches compared

| Approach | For | Against |
|---|---|---|
| **A. Official API, daily polling (chosen)** | Full data including HRV, readiness and temperature. Same code on the laptop and Fly. Free beyond the membership | Each user registers an Oura app. Localhost is uncertain. Up to a day's delay unless you press sync |
| B. Official API with webhooks | New data about 30 seconds after the phone syncs | Needs a public address, so Fly only. Needs subscription renewal and signature checks. Polling is still needed to catch missed events |
| C. Apple Health or the CSV export | Little or no sign-in work. The CSV works without a membership | Apple Health lacks the most useful data and merges devices into one value. The CSV is manual and can take 10 days |

A fits because Athlytics already syncs daily, and one person's use is nowhere near the rate limit. B can be added
later without redoing A. C's CSV import is worth considering only for people without a membership.

## Risks

- Oura could change its terms, as it did by ending personal access tokens. Without a membership, API access stops.
- Sleep and readiness reach Oura's servers only after you open the Oura app (docs), so a morning sync can miss last night. The
  existing three-day re-check picks it up later.
- Turning on single-source HRV may leave visible gaps where values were previously filled in.
- All payload details come from documentation and fake data. Expect small corrections with a real account.

## Decisions and open questions

- **Decided:** for any metric with more than one source, the default order picks the main device (Garmin first) until there
  are enough shared days. Then the coach asks about the main device and gap filling (section 5).
- **Open:** is a ring with an active membership available? Without one, Oura support can only be tested with made-up
  data and should be labelled untested.
- **Open:** does Oura accept an `http://localhost` redirect address?
- **Proposed:** skip Oura workouts at first.

## Order of work

1. **Check the unknowns.** Confirm the ring and membership, register an Oura app, and try the localhost address.
2. **PR 1: source priority for any provider.** Section 4, items 1 to 4, plus the gap-filling setting from section 5. Useful without Oura, since it also fixes the Mi
   Fitness case.
3. **PR 2: one chart line per source** (section 5). Doesn't need Oura.
4. **PR 3: the coach's device choice** (section 5). Doesn't need Oura to build, but setting its cut-offs needs about 14 days
   of real data from two devices.
5. **PR 4: Oura sign-in and daily metrics**, with `sync_oura_data`, tests and docs. Use the
   existing per-provider lock (`core/scheduler/locks.py`) in the sync and the MCP tool.
6. **PR 5: Oura sleep detail**, including the stage timeline.
7. **Live check:** compare two weeks against the Oura app, including dates, units and the last day of each range. Adjust the
   coach's cut-offs with the same data.
8. **Later, if wanted:** workouts, webhooks on Fly, CSV import.

[api]: https://cloud.ouraring.com/v2/docs
[auth]: https://cloud.ouraring.com/docs/authentication
[errors]: https://cloud.ouraring.com/docs/error-handling
[portal]: https://developer.ouraring.com/applications
[support-api]: https://support.ouraring.com/hc/en-us/articles/4415266939155-The-Oura-API
[membership]: https://support.ouraring.com/hc/en-us/articles/4409086524819-Oura-Membership
[export]: https://support.ouraring.com/hc/en-us/articles/360025441594-Export-Share-Your-Oura-Data
[ah]: https://support.ouraring.com/hc/en-us/articles/360025438734-Apple-Health-Integration
[ow]: https://openwearables.io/docs/providers/oura-api-integration
[notes]: https://cdn.jsdelivr.net/npm/pi-oura-hr@1.2.0/OURA-API.md
[pr9]: https://github.com/mrtial/Athlytics/pull/9
[pr11]: https://github.com/mrtial/Athlytics/pull/11
