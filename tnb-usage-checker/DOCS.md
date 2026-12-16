# TNB Usage Checker

TNB Usage Checker tracks Malaysian **TNB** electricity for one or more accounts. For each account it can:

- **Import myTNB smart meter data.** It logs in to the myTNB portal and pulls hourly usage (kWh) and cost (RM). These become long-term statistics you can pick in the **Energy dashboard**.
- **Estimate the running bill live** from a local energy sensor such as a Shelly EM or CT clamp. It uses the 2025 TNB domestic tariff: General or Time-of-Use, capacity, network, retail, AFA, EEI, KWTBB, SST and NEM export credit.

> **Disclaimer:** myTNB has no public API. The portal flow is unofficial and may break if TNB changes its website. Bill estimates are indicative only. Your TNB bill is authoritative.

## Requirements

- Home Assistant OS or Supervised.
- For myTNB data: a smart meter (AMI) and a myTNB login.
- For the live estimate: a cumulative grid-import energy sensor (kWh, Wh or MWh).
- Optional: the **Mosquitto broker** app and the MQTT integration. See [MQTT or not](#mqtt-or-not).

## Installation

1. Go to **Settings → Apps → App store**, open **⋮ → Repositories** and add:

   ```text
   https://github.com/nerowentah/haos-addons
   ```

2. Install **TNB Usage Checker**.
3. Open the **Configuration** tab, set up your accounts (below), then **Start** the app.
4. Open **TNB Usage** from the sidebar to see the panel.

## Configuration

```yaml
portal_interval_hours: 6
meter_poll_seconds: 60
afa_rate: -0.0047           # RM/kWh; update monthly from TNB/ST announcements
calendarific_api_key: ""    # optional
extra_holidays:
  - "2026-03-21"            # e.g. Hari Raya Aidilfitri
notify_on_failure: true
notify_on_unpaid: true
mqtt: true
mytnb_username: "you@example.com"   # one myTNB login for every account below
mytnb_password: "********"
accounts:
  - name: "Home"
    account_number: "123456789012"   # the 12-digit number on the bill
    tariff: "tou"
    billing_start_day: 12
    import_entity: "sensor.shelly_em_channel_1_energy"
    export_entity: "sensor.solar_export_energy"
  - name: "Shop"
    account_number: "123456789013"
    tariff: "general"
    billing_start_day: 1
  - name: "Parents"                  # belongs to a different myTNB login
    account_number: "123456789014"
    tariff: "general"
    billing_start_day: 5
    mytnb_username: "parents@example.com"
    mytnb_password: "********"
```

### Several accounts, one login

1. Put your myTNB email and password **once** at the top (`mytnb_username`, `mytnb_password`).
2. Add one entry under `accounts` per electricity account, with its **`account_number`**. That is the 12-digit number printed on your TNB bill, also shown in the myTNB app under each account. Spaces and dashes are ignored.
3. For an account that belongs to someone else's myTNB login, also set `mytnb_username` and `mytnb_password` on that account only.

If sync reports `meter_error`, myTNB uses an encoded account id in its smart meter link rather than the number on the bill. Paste the link as `smartmeter_url` (see [Troubleshooting](#troubleshooting)). Each account still gets its own portal session, and accounts sync one after another, never in parallel.

### Global options

| Option | Default | Description |
| --- | --- | --- |
| `portal_interval_hours` | `6` | Hours between myTNB syncs (1-168, up to 7 days). TNB data is about 2 days behind. The amount due is read on every sync. |
| `meter_poll_seconds` | `60` | How often each account's energy sensor is read (10-600). |
| `afa_rate` | `0.0` | Automatic Fuel Adjustment in RM/kWh. A negative value is a rebate. It only applies above 600 kWh. |
| `calendarific_api_key` | `""` | Optional key for lunar public holidays (ToU off-peak). |
| `extra_holidays` | `[]` | Extra `YYYY-MM-DD` dates treated as off-peak all day. |
| `notify_on_failure` | `true` | Master switch for sync failure and recovery notifications. |
| `notify_on_unpaid` | `true` | Notify when myTNB shows a new amount due, remind once a week while it stays unpaid, and say when it is paid. Also a panel switch. |
| `mqtt` | `true` | Use MQTT discovery when a broker is found. See [MQTT or not](#mqtt-or-not). |
| `mytnb_username`, `mytnb_password` | empty | The shared myTNB login, used by every account that has an `account_number` and no login of its own. |
| `maintenance_windows` | `daily 00:00-06:00` | When TNB does system maintenance (Malaysia time), one per line: `daily 00:00-06:00`, `sun 01:00-05:00`, `mon-fri 23:00-02:00` (crosses midnight), `weekends 02:00-04:00` or `mon,wed 00:00-24:00`. The app never calls myTNB inside a window: a sync due then waits until the window ends, plus a few random minutes, and **Sync myTNB now** explains why it is paused. An empty list allows syncing at any time. |
| `daily_report` | `true` | Once per account and day, when a sync brings in a new complete day (all hourly readings), notify the phones with that day's kWh and RM, the change from the day before, and the cycle so far. myTNB data is about 2 days behind, so the report is about the day before yesterday. |
| `debug_login` | `false` | Logs every myTNB login step: redirects, HTTP status, page titles, and cookie and form field names. Use it to debug `auth_error` and `meter_error`. Passwords, cookie and form values, and account numbers (only the last 4 characters are shown) are never logged. It is also a switch in the panel. `log_level: debug` shows the same trace. |
| `log_level` | `info` | How much is logged: `trace`, `debug`, `info`, `notice`, `warning`, `error` or `fatal`. Use `debug` while troubleshooting. Applies without a restart. |

### Account options

| Option | Required | Description |
| --- | --- | --- |
| `name` | yes | Friendly name. It also sets the ids: `Home` gives the device `TNB Home` and entities `sensor.tnb_home_*`. Names must be unique. |
| `tariff` | yes | `general` or `tou`. |
| `billing_start_day` | yes | Day of the month your billing cycle starts (1-31). Short months use their last day. |
| `account_number` | for myTNB | The 12-digit TNB account number from your bill. Enables myTNB sync with the shared login. |
| `mytnb_username`, `mytnb_password` | optional | Only for an account under a different myTNB login. Set both together. |
| `smartmeter_url` | optional | The address of **View Energy Usage** for this account on the myTNB website. Only needed if sync reports `meter_error`. When set, it is used instead of `account_number` for usage. Keep `account_number` as well: the app uses it to pick this account's amount due on the myTNB dashboard. |
| `import_entity` | optional | Cumulative grid-import energy sensor (kWh, Wh or MWh). Enables the live estimate. |
| `export_entity` | optional | Cumulative grid-export energy sensor, for NEM. Needs `import_entity`. |
| `enabled`, `portal_enabled`, `meter_enabled`, `statistics_enabled` | optional | On/off switches, all on by default. These are the panel switches. |

Every account needs an `account_number` (with a myTNB login), an `import_entity`, or both.

Changes made in the Configuration tab are picked up within about 30 seconds. You don't need to restart the app.

### If the configuration has a problem

The app no longer stops and restarts in a loop. It keeps running, and the panel shows **Configuration needs attention**. That page gives the exact problem (for example *"Account 'Home': add account_number, the 12-digit number printed on your TNB bill"*) and an example. Fix the option in the Configuration tab and save. The app starts within 15 seconds, with no restart.

## Panel

Open **TNB Usage** from the sidebar, or click **Open web UI** on the app page. Only administrators see it. The panel follows your Home Assistant theme, including dark mode, and works on phones.

- **Account cards** show:
  - the bill estimate and predicted bill
  - usage for the cycle and for today, and the peak/off-peak split
  - myTNB cycle usage, cost, data freshness and sync status
  - a **Sync myTNB now** button
- **Account switches:**
  - **Account** turns the whole account on or off.
  - **myTNB sync** turns portal syncing on or off.
  - **Energy dashboard import** controls whether synced data becomes long-term statistics.
  - **Live bill estimate** turns energy-sensor polling on or off.

  A switched-off source keeps its entities. They show as *unavailable* instead of being deleted.
- **Settings card:**
  - AFA, today's holiday status and the sync intervals
  - **Entities via**, which shows whether MQTT or the states API is in use
  - the **Use MQTT when available** and **Sync failure notifications** switches
- **Phones card:** one switch per Companion app linked to this Home Assistant. Phones are found automatically at start and every 5 minutes. New phones are on, and phones that are no longer linked disappear. You never type phone names.

Account and settings switches are saved into the app options, so they also show in the Configuration tab. Phone switches are kept by the app itself. Every switch applies immediately.

## MQTT or not

| | With MQTT (Mosquitto broker app installed) | Without MQTT |
| --- | --- | --- |
| Entities | One **device** per account, entities can be renamed and assigned to areas | Plain entities with the same `sensor.tnb_*` ids, no device |
| After a Home Assistant restart | Come back immediately (retained discovery) | Come back within 5 minutes |
| Energy dashboard statistics | Yes | Yes (statistics don't depend on MQTT) |

- The app checks for a broker every minute.
- **Broker installed later:** the app switches to MQTT within a minute, with no restart. The states-API entities are removed first, so the entity ids stay the same.
- **MQTT switched off:** turn off **Use MQTT when available** in the panel, or set `mqtt: false`. The MQTT devices are removed and the plain entities take over.
- **Which mode is active:** the panel's **Entities via** shows it.

## Entities

**From myTNB** (if credentials are set):

| Entity | Description |
| --- | --- |
| `sensor.tnb_<id>_portal_usage_cycle` / `_portal_cost_cycle` | kWh and RM so far in the current billing cycle, according to TNB |
| `sensor.tnb_<id>_portal_usage_latest_day` / `_portal_cost_latest_day` | The most recent day TNB has published |
| `sensor.tnb_<id>_amount_due` | Amount due on the account page in RM. A credit shows as a negative number. |
| `sensor.tnb_<id>_due_date` | When the amount is due, if myTNB shows it |
| `binary_sensor.tnb_<id>_payment_due` | On while an amount is due, off once it is paid |
| `sensor.tnb_<id>_portal_data_as_of`, `_portal_last_sync`, `_portal_status` | Diagnostics |
| `sensor.tnb_<id>_stats_status`, `_stats_last_import` | Energy dashboard import status and its last run (diagnostics) |

**From the energy sensor** (if `import_entity` is set):

| Entity | Description |
| --- | --- |
| `sensor.tnb_<id>_bill_estimate` | Estimated bill so far. The attributes hold the full breakdown and past cycles. |
| `sensor.tnb_<id>_predicted_bill` / `_predicted_kwh` | Projected bill and usage at the end of the cycle (current trend blended with the last 3 cycles) |
| `sensor.tnb_<id>_cycle_import` / `_cycle_peak` / `_cycle_offpeak` / `_cycle_export` | Billing-cycle kWh |
| `sensor.tnb_<id>_today_import` / `_today_export` | kWh today |
| `sensor.tnb_<id>_current_rate` | Approximate RM cost of the next kWh |
| `sensor.tnb_<id>_current_period` | `peak`, `off-peak` or `flat` |
| `sensor.tnb_<id>_tier` | `1` (≤1500 kWh) or `2` |
| `sensor.tnb_<id>_days_remaining`, `_nem_carry_kwh` | Diagnostics |

There is also one shared entity: `binary_sensor.tnb_holiday_today`.

**Billing cycles:**

- Each cycle follows the account's `billing_start_day`.
- Finished cycles are archived, and the last 12 are kept.
- NEM excess is carried forward.

**Energy sensor safeguards:**

- A meter that resets is re-baselined automatically.
- Unrealistic jumps (more than 10 kWh per 5 minutes) are ignored.

## Energy dashboard

1. Open **Settings → Dashboards → Energy → Electricity grid → Add consumption**.
2. Select the statistic **TNB &lt;name&gt; usage** (`power_tnb:usage_<id>`).
3. Under cost, choose **Use an entity tracking the total costs** and select **TNB &lt;name&gt; cost** (`power_tnb:cost_<id>`).

The statistics appear after the first successful sync. Every sync re-imports the last 30 days, so hours TNB publishes late are filled in rather than skipped.

**Checking that the import works:** the account card in the app's sidebar panel shows **Energy import** and **Last import**. The same state is on the diagnostic entities `sensor.tnb_<id>_stats_status` and `sensor.tnb_<id>_stats_last_import`:

| Status | Meaning |
| --- | --- |
| `ok` | The last sync imported usage and cost. |
| `error` | The myTNB sync worked but the statistics import failed. The app log has the reason. |
| `off` | **Energy dashboard import** is switched off for this account. |
| `pending` | No sync has finished since the app started. |

The panel also lists the two statistic ids and has a button that opens **Settings → Dashboards → Energy**. Importing statistics is independent of MQTT and of the live bill estimate: either can be used on its own.

**Cost is daily.** myTNB publishes usage hourly but cost only per day, so each cost row is dated at local midnight. The Energy dashboard's cost total is exact; only the hourly cost graph puts a whole day's cost on its first hour.

## Tariff used

TNB domestic tariff for Peninsular Malaysia, valid 1 July 2025 to 31 December 2027:

| Item | Rate |
| --- | --- |
| Energy, General | 27.03 sen/kWh. Above 1500 kWh the whole bill is charged at 37.03 sen. |
| Energy, ToU | Peak 28.52 / off-peak 24.43 sen. Above 1500 kWh: 38.52 / 34.43 sen. |
| Capacity / Network | 4.55 / 12.85 sen/kWh |
| Retail | RM10 per month, waived at 600 kWh or less |
| AFA | `afa_rate` × kWh, only above 600 kWh |
| EEI (Energy Efficiency Incentive) | Rebate on the whole bill, from 25 sen/kWh (≤200 kWh) sliding down to 0.5 sen/kWh (≤1000 kWh) |
| KWTBB | 1.6% when above 300 kWh |
| SST | 8% on the share of usage above 600 kWh, plus the retail charge |
| NEM | Exports are credited at the off-peak energy rate plus capacity plus network, up to the import charges. Any excess is carried forward. |

**ToU:**

- Weekdays 14:00-22:00 count as peak. Readings that cross a boundary are split by time.
- Weekends and public holidays count as off-peak.
- Fixed-date holidays are built in. Lunar holidays come from `calendarific_api_key` or the `extra_holidays` list.

## Notifications

When a myTNB sync fails and when it recovers, the app notifies every phone that is switched on in the **Phones** card. It sends one notification per change, not one per retry. With no linked phones, it creates a persistent notification instead.

## Passwords and secrets

- **Where they live:** Home Assistant's Supervisor stores the app options, including `mytnb_password`, `smartmeter_url` and `calendarific_api_key`. The app keeps no copy: its own file `/data/state.json` never holds a password, token or account number. Home Assistant encrypts its backups.
- **Masked:** password fields show as dots in the Configuration tab.
- **Never logged:** passwords, tokens and cookie values never appear in the log or the panel, and numbers are masked.
- **`!secret`:** to keep a value out of the app options, put it in `/config/secrets.yaml` and reference it, for example `mytnb_password: "!secret mytnb_password"`.
  - The panel switches and live edits keep the reference as it is. The app never writes the value back.
  - A new or changed secret takes effect after you **restart** the app, because the Supervisor reads `secrets.yaml` only at start. Until then the panel keeps the old value and the log says a restart is needed.
- Anyone who can open the app's Configuration tab, or log in to the host, can still see the values. Give the Home Assistant admin role only to people you trust.

## Troubleshooting

- **`maintenance` status (TNB maintenance):** myTNB answered with a maintenance page or HTTP 503 outside your windows. The app keeps the last data, sends no failure alert, and retries after 30 min, then 1 h, 2 h, 4 h, up to 6 h. It returns to the normal schedule after the next successful sync. If this keeps happening at the same time of day, add that time to `maintenance_windows`.

- **`error` and `rate_limited` status (HTTP errors and rate limits):** a step of the portal sync got an HTTP error from myTNB. The log names the step and what the code means, for example `Portal step 'handoff' returned HTTP 500 (server error on myTNB's side)`.
  - **Retries:** after 30 min, then 1 h, 2 h and 4 h, never longer than `portal_interval_hours`. If the fifth try in a row also fails, the app stops for the day and tries again at the next day's first sync: midnight Malaysia time, or the end of a `maintenance_windows` entry that covers midnight (06:00 by default), plus a few minutes. A successful sync resets this.
  - **Rate limits:** HTTP 429 shows `rate_limited`. When myTNB sends a `Retry-After` header, the app never retries sooner than that.
  - **Alerts:** your phones get one failure notification after the third failure in a row, and a "recovered" notification when syncing works again.

  | HTTP code | Meaning | What to do |
  | --- | --- | --- |
  | 400, 404, 405 | myTNB rejected the request or the page moved. The portal has probably changed. | Update the app. If the newest version fails too, turn on `debug_login` and open an issue with the log. |
  | 401, 403 | The session was refused (or blocked by the portal's firewall). | The app logs in again on its own. If it continues, check the password with a browser login. |
  | 408, 504 | myTNB took too long to answer. | Nothing; the app retries. |
  | 429 | Too many requests: myTNB is rate limiting. | Nothing; the app waits longer. Raise `portal_interval_hours` if it happens often. |
  | 500, 502 | Server error on myTNB's side. | Usually temporary. If every sync fails for a day, turn on `debug_login` and look at the last step before the error. |
  | 503 | Maintenance. | Shown as `maintenance` (above). |

- **What do the `s6-rc` lines in the log mean?** The app runs as an s6-overlay service, the process supervisor built into Home Assistant app images. Only s6 warnings and errors are logged. Older versions printed `legacy-cont-init`, `legacy-services` and `s6-rc.d is empty` on every start. Those came from running without a proper service definition and were harmless. The service is registered in the `user` bundle under `/etc/s6-overlay/user-bundles.d`, so the old `defining user bundles ... is deprecated` line no longer appears.
- **Icons missing in the app store:** open **⋮ → Check for updates** in the app store. Home Assistant caches app icons per repository refresh.

- **`auth_error` status:**
  - Check the email and password by logging in to myTNB in a browser.
  - Check that the account has a smart meter and that **View Energy Usage** opens the smartliving dashboard.
  - After an auth error the app waits one full sync interval before trying again, to avoid getting your account locked.
  - `auth_error` only means myTNB rejected the email or password. A smartliving redirect loop or an HTTP error shows `error` instead (see below).
- **`meter_error` status (Smart meter not found):** the login worked, but the smartliving dashboard did not return a meter for this account.
  - Log in at myaccount.mytnb.com.my, open **View Energy Usage** on the account, and copy the address from the browser. It contains `/AccountManagement/SmartMeter/Index/TRIL?caNo=...`.
  - Paste it as the account's `smartmeter_url` and save. You can keep `account_number`.
  - The app retries every 3 hours until it works.
- **Debugging a login:** turn on **Verbose login log** in the panel, or `debug_login` in the Configuration tab. The next sync logs each step as `[login]`, `[sso]`, `[smart meter page]`, `[dashboard n]`, `[usage page n]` and so on, with redirects. A healthy run ends with `[dashboard n] ... title 'Energy Engage' ... sdpudcid yes`. If the dashboard keeps redirecting to `smartliving.../login`, the smart meter link did not identify the account. The log is safe to share. Turn the switch off again afterwards.
- **No entities:**
  - Check **Entities via** in the panel.
  - **With MQTT:** make sure the Mosquitto broker and the MQTT integration are running.
  - **Without MQTT:** the entities come back within 5 minutes of a Home Assistant restart.
- **Estimate is too low after a restart:** energy used while the app was stopped is still counted when it comes back, because readings are cumulative. A meter reset (the reading going backwards) is not counted.
- **Privacy:** passwords, cookies, tokens and smart meter URLs (which contain your account number) are never logged. The panel never shows them.

## Credits

Inspired by:

- [feiming/homeassistant-MyTNB](https://github.com/feiming/homeassistant-MyTNB), for the myTNB login flow and statistics import
- [salihinsaealal/home-assistant-tnb-calculator](https://github.com/salihinsaealal/home-assistant-tnb-calculator), for the tariff, ToU, holidays, spike guard and predictions
- [zubir2k/HomeAssistantTNB](https://github.com/zubir2k/HomeAssistantTNB), the original bill template

Not affiliated with Tenaga Nasional Berhad.
