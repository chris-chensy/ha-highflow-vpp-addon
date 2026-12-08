# HighFlow VPP

Read-only bridge from a [HighFlow Energy](https://highflow.energy) / MyVPP account to Home Assistant.

The add-on signs in to the MyVPP MCP server (`https://api.myvpp.ai/mcp`), polls it, and publishes one MQTT device, **HighFlow VPP**. It never sends a battery plan or schedule. Home Assistant shows each sensor as **HighFlow VPP** plus what it measures, for example **HighFlow VPP Grid Import Total** (`sensor.highflow_grid_import_total`).

## Read-only guarantee

Every MCP request passes through a hardcoded allowlist before it is sent. The only tools that can ever be called are:

- `list_power_stations`
- `get_realtime_data`
- `get_energy_summary`
- `get_daily_energy` (allowed, not polled; today's figures come from `get_realtime_data`)
- `get_energy_forecast`
- `get_aemo_prices`
- `get_plan_status`
- `list_bills`

Anything else is refused in the add-on, including `check_battery_plan`, `list_battery_plans`, `list_battery_schedules`, and every create, change, cancel and stop tool. The VPP terms forbid interfering with HighFlow's battery control, and this add-on has no code path that does.

`get_power_station` is also refused. That tool returns the inverter serial, the premise address and the meter NMI. Those values are never requested, logged or published. `list_power_stations` does include an address; the add-on keeps only the station id, in memory, and publishes nothing from that response.

## Installation

This GitHub repository is **private**. The add-on store only installs repositories it can read without credentials, so adding this URL under **Settings → Add-ons → Add-on store → ⋮ → Repositories** will fail until the repository is public. Use a local install instead.

### Local add-on (this private repo)

1. Copy the `highflow_vpp` folder (the one that contains `config.yaml`, not the whole git checkout) into Home Assistant's local add-on directory:
   - Home Assistant OS or Supervised: the `addons` share, which is `/addons` on the host. The Samba or SSH add-on can drop it there.
   - A checkout of this repo works too: point the host's `/addons` at a copy of the `highflow_vpp` directory.
2. In the add-on store, open **⋮ → Check for updates**, then **Local add-ons**.
3. Install **HighFlow VPP**. Do not start it yet. Set the options (the defaults are fine) and start it.
4. The sidebar gains **HighFlow VPP**. That page is the sign-in UI.

The Supervisor builds the image on the device from the `Dockerfile`. No pre-built image is published.

### Add-on store (only once this repository is public)

1. **Settings → Add-ons → Add-on store → ⋮ → Repositories**, and add `https://github.com/chris-chensy/ha-highflow-vpp-addon`.
2. Install **HighFlow VPP** from the store and start it.

## MQTT broker

With the defaults, the add-on asks the Supervisor for the Mosquitto add-on (`services: mqtt:want`) and uses that broker. Install and start **Mosquitto broker**, and make sure Home Assistant's MQTT integration is connected to it. Discovery uses the `homeassistant` prefix.

`mqtt:want` rather than `mqtt:need` is deliberate. `need` would refuse to start this add-on unless Mosquitto is installed, and the manual broker below would never be reachable.

To use a different broker, set **MQTT broker host** (and port, username, password, TLS). Those options win over Mosquitto. If you set the host by hand for the Mosquitto add-on, it is `core-mosquitto` (port 1883, with a Home Assistant user's name and password); `localhost`, `homeassistant.local` and the add-on's long slug name do not resolve from inside this add-on. Leave the host empty to use the automatic setup.

The add-on still starts if no broker is available. The UI then shows MQTT as not configured, the add-on log says why (for example `answered HTTP 400: Service not enabled`), and it asks the Supervisor again every 30 seconds until Mosquitto appears. Sensors show up as soon as it connects; nothing needs a restart.

## Sign-in

Open **HighFlow VPP** in the sidebar.

1. Click **Sign in to HighFlow**. A new tab opens on HighFlow's own login page.
2. Sign in and approve the request.
3. The tab is sent to `http://127.0.0.1:47821/oauth/callback?code=…&state=…` and the browser says the site can't be reached. That is expected: nothing listens there.
4. Copy the whole address from that tab and paste it into the add-on page, then click **Finish sign-in**.

The page then shows **Signed in**, the granted scope, the last poll time and the last error. Tokens are stored in `/data/tokens.json` with mode `0600` and refreshed automatically. **Sign out** deletes them.

### Why the redirect works this way

HighFlow's authorization server (`https://api.highflowconnect.com.au/api/auth`) only accepts redirect URIs that are `https`, or plain `http` on `127.0.0.1` or `localhost`. Two things rule out a normal ingress callback:

- The ingress URL is `https://<ha>/api/hassio_ingress/<token>/…`. The token changes, and the path only answers when the browser sends the `ingress_session` cookie. It cannot be registered as a stable OAuth redirect.
- The sidebar panel loads the add-on in an iframe at the bare ingress URL. A redirect inside that iframe does not land back on a path the add-on can see, and the panel does not pass the query string in.

So the add-on registers a public client (dynamic client registration, no client secret) with the loopback redirect URI, sends the user through authorization code + PKCE S256, and completes the exchange from the address the user pastes. The `state` must match a sign-in this add-on started in the last 15 minutes, and the code is bound to the PKCE verifier, which never leaves the add-on.

### Automatic redirect (optional)

If you can put an HTTPS URL in front of the add-on, set **OAuth redirect URI** to that exact URL, for example `https://ha.example.com/highflow/callback`, and publish host port **8100**. The add-on listens on 8100 for that path only, exchanges the code itself and shows a short confirmation page. The URI has to be `https` (or loopback HTTP); anything else is ignored. Leave the option empty for the paste-the-address flow.

### Scopes

The add-on asks for `energy:read bills:read offline_access` and does not ask for `schedules:manage`.

Checked against the live server without a user session: dynamic client registration accepts that set, and the authorization endpoint redirects to HighFlow's login with exactly those scopes. An unknown scope is rejected with `invalid_scope`. The registration response echoes a scope list that also contains `schedules:manage`; the authorization request still asks for the minimal set, and that is what limits the grant.

What could not be checked without completing a login is the scope the consent screen actually grants. The UI shows the scope from the token response. If HighFlow rejects the minimal set with `invalid_scope` (or later answers `insufficient_scope`), the next sign-in also requests `schedules:manage`, the UI explains why, and the allowlist still blocks every battery tool.

## Options

| Option | Default | Meaning |
|---|---|---|
| Realtime poll interval | 60 s (30–3600) | `get_realtime_data` |
| Slow poll interval | 15 min (15–60) | summary, plan, bills, forecast, AEMO prices |
| Power station id | empty | empty uses the only station; with several, the first is used and the UI says so |
| Log level | info | tokens, codes, serials, addresses and NMIs are removed from logs at every level |
| MQTT host, port, username, password, TLS | empty / 1883 | empty host uses the Mosquitto add-on |
| MQTT discovery prefix | `homeassistant` | must match the MQTT integration |
| OAuth redirect URI | empty | empty uses the paste-the-address sign-in |

Failed polls back off exponentially (30 s, 60 s, 120 s, … capped at 15 min) and return to the normal interval after one success. Three realtime failures in a row mark the device unavailable.

## Entities

One device, **HighFlow VPP** (manufacturer HighFlow Energy). All of them share `highflow_vpp/availability` (`online` / `offline`, retained) and a last-will of `offline`.

Home Assistant prefixes the device name, so the UI name is **HighFlow VPP** plus the name in this table. The entity id is fixed.

| Entity ID | Measures | Unit | Device class | State class | From |
|---|---|---|---|---|---|
| `sensor.highflow_solar_power` | Solar Power | W | power | measurement | realtime |
| `sensor.highflow_home_power` | Home Power | W | power | measurement | realtime |
| `sensor.highflow_battery_power` | Battery Power (negative = discharging) | W | power | measurement | realtime |
| `sensor.highflow_battery_charge_power` | Battery Charging Power | W | power | measurement | realtime |
| `sensor.highflow_battery_discharge_power` | Battery Discharging Power | W | power | measurement | realtime |
| `sensor.highflow_grid_power` | Grid Power (positive = importing) | W | power | measurement | realtime |
| `sensor.highflow_grid_phase_a_power` | Grid Phase A Power (disabled by default) | W | power | measurement | realtime |
| `sensor.highflow_grid_phase_b_power` | Grid Phase B Power (disabled by default) | W | power | measurement | realtime |
| `sensor.highflow_grid_phase_c_power` | Grid Phase C Power (disabled by default) | W | power | measurement | realtime |
| `sensor.highflow_solar_to_home_power` | Solar to Home Power | W | power | measurement | realtime |
| `sensor.highflow_solar_to_battery_power` | Solar to Battery Power | W | power | measurement | realtime |
| `sensor.highflow_solar_to_grid_power` | Solar to Grid Power | W | power | measurement | realtime |
| `sensor.highflow_battery_to_home_power` | Battery to Home Power | W | power | measurement | realtime |
| `sensor.highflow_battery_to_grid_power` | Battery to Grid Power | W | power | measurement | realtime |
| `sensor.highflow_grid_to_home_power` | Grid to Home Power | W | power | measurement | realtime |
| `sensor.highflow_grid_to_battery_power` | Grid to Battery Power | W | power | measurement | realtime |
| `sensor.highflow_battery_soc` | Battery SOC | % | battery | measurement | realtime |
| `sensor.highflow_battery_soh` | Battery SOH | % | | measurement | realtime |
| `sensor.highflow_battery_voltage` | Battery Voltage (diagnostic) | V | voltage | measurement | realtime |
| `sensor.highflow_battery_current` | Battery Current (diagnostic) | A | current | measurement | realtime |
| `sensor.highflow_battery_temperature` | Battery Temperature (diagnostic) | °C | temperature | measurement | realtime |
| `sensor.highflow_inverter_temperature` | Inverter Temperature (diagnostic) | °C | temperature | measurement | realtime |
| `sensor.highflow_grid_frequency` | Grid Frequency (diagnostic) | Hz | frequency | measurement | realtime |
| `sensor.highflow_self_sufficiency` | Self Sufficiency | % | | measurement | realtime |
| `sensor.highflow_system_status` | System Status (diagnostic, inverter code as reported) | | | | realtime |
| `sensor.highflow_solar_today` | Solar Energy Today | kWh | energy | total_increasing | realtime |
| `sensor.highflow_home_today` | Home Energy Today | kWh | energy | total_increasing | realtime |
| `sensor.highflow_grid_import_today` | Grid Import Today | kWh | energy | total_increasing | realtime |
| `sensor.highflow_grid_export_today` | Grid Export Today | kWh | energy | total_increasing | realtime |
| `sensor.highflow_battery_charge_today` | Battery Charged Today | kWh | energy | total_increasing | realtime |
| `sensor.highflow_battery_discharge_today` | Battery Discharged Today | kWh | energy | total_increasing | realtime |
| `sensor.highflow_solar_total` | Solar Energy Total | kWh | energy | total_increasing | realtime |
| `sensor.highflow_home_total` | Home Energy Total | kWh | energy | total_increasing | realtime |
| `sensor.highflow_grid_import_total` | Grid Import Total | kWh | energy | total_increasing | realtime |
| `sensor.highflow_grid_export_total` | Grid Export Total | kWh | energy | total_increasing | realtime |
| `sensor.highflow_battery_charge_total` | Battery Charged Total | kWh | energy | total_increasing | realtime |
| `sensor.highflow_battery_discharge_total` | Battery Discharged Total | kWh | energy | total_increasing | realtime |
| `sensor.highflow_data_timestamp` | Data Timestamp (diagnostic) | | timestamp | | realtime |
| `sensor.highflow_yesterday_solar` | Solar Energy Yesterday | kWh | energy | | daily summary |
| `sensor.highflow_yesterday_home` | Home Energy Yesterday | kWh | energy | | daily summary |
| `sensor.highflow_yesterday_grid_import` | Grid Import Yesterday | kWh | energy | | daily summary |
| `sensor.highflow_yesterday_grid_export` | Grid Export Yesterday | kWh | energy | | daily summary |
| `sensor.highflow_month_grid_import` | Grid Import This Month | kWh | energy | | daily summary + today |
| `sensor.highflow_plan_name` | Energy Plan | | | | plan |
| `sensor.highflow_plan_status` | Energy Plan Status | | | | plan |
| `sensor.highflow_current_vpp` | Current VPP | | | | plan |
| `sensor.highflow_allowance` | Monthly Allowance | kWh | energy | | plan |
| `sensor.highflow_allowance_value` | Monthly Allowance Value | AUD | monetary | | plan |
| `sensor.highflow_allowance_used` | Allowance Used | kWh | energy | | plan + this month's import |
| `sensor.highflow_allowance_remaining` | Allowance Remaining | kWh | energy | | plan + this month's import |
| `sensor.highflow_latest_bill_amount` | Latest Bill Amount | AUD | monetary | | bills |
| `sensor.highflow_latest_bill_month` | Latest Bill Month | | | | bills |
| `sensor.highflow_latest_bill_due` | Latest Bill Due Date | | date | | bills |
| `sensor.highflow_forecast_solar_today` | Forecast Solar Today | kWh | energy | | forecast |
| `sensor.highflow_forecast_usage_today` | Forecast Usage Today | kWh | energy | | forecast |
| `sensor.highflow_forecast_solar_24h` | Forecast Solar Next 24h | kWh | energy | | forecast |
| `sensor.highflow_forecast_usage_24h` | Forecast Usage Next 24h | kWh | energy | | forecast |
| `sensor.highflow_aemo_price` | AEMO Price (latest 5-minute regional reference price) | AUD/MWh | | measurement | AEMO |
| `sensor.highflow_aemo_price_kwh` | AEMO Price per kWh | AUD/kWh | | measurement | AEMO |
| `sensor.highflow_aemo_forecast_price` | AEMO Forecast Price (next 30-minute forecast) | AUD/MWh | | measurement | AEMO |
| `sensor.highflow_last_update` | Last Update (diagnostic) | | timestamp | | add-on |
| `sensor.highflow_bridge_status` | Bridge Status (diagnostic: `ok`, `error` or `signed_out`) | | | | add-on |

A value the equipment or the account does not have is published as `null`, which Home Assistant shows as unknown. An empty plan list or an empty bill list (this account has neither yet) leaves those sensors unknown; it is not an error.

### Energy dashboard

Under **Settings → Dashboards → Energy**:

- Grid consumption: `sensor.highflow_grid_import_total`
- Return to grid: `sensor.highflow_grid_export_total`
- Solar production: `sensor.highflow_solar_total`

These are `total_increasing` energy sensors in kWh. The "today" sensors reset at midnight; Home Assistant treats that drop as a meter reset. Battery charge and discharge totals are published the same way, but only once the inverter reports lifetime battery energy (it often does not, and those sensors stay unknown).

`sensor.highflow_month_grid_import` has no state class. It can dip at midnight until HighFlow writes yesterday's summary, and a `total_increasing` class would record that dip as a reset.

### Allowance and bills

The allowance sensors follow the plan's `allowanceKwh` and `allowanceAmountAud`. **Allowance used** is this month's grid import (finished days from the daily summary, plus today's import so far), and **remaining** is the allowance minus that. That assumes the plan's free allowance is counted against grid import. HighFlow does not return a separate "allowance used" figure.

The bill sensors use the newest bill from `list_bills`: amount in AUD (negative is a credit), the issue month, and the due date. The bill text itself is never fetched.

### Prices and forecast

AEMO prices are the wholesale regional reference price, not the retail tariff. The forecast sensors use the median (`totalMedianKwh` for 24 h, and the station's local calendar day for "today"). An expired forecast is ignored. Forecasts are rolled out station by station; until one exists the sensors stay unknown.

## Privacy

Published MQTT state contains only the fields in the table above. Logs go through a redaction filter, and the web server writes no access log, so a pasted callback URL is not logged. `/data/tokens.json` and `/data/oauth_clients.json` are mode `0600`.

The sign-in page is served on the ingress port and answers only to the Supervisor's ingress proxy (`172.30.32.2`). State-changing requests also require a custom header the page sends, so a cross-site form post cannot finish a sign-in.

## Troubleshooting

- **MQTT: No broker.** Install and start the Mosquitto broker add-on and leave **MQTT broker host** empty, or set the host to `core-mosquitto` with a username and password. The log line `Could not read the MQTT service from the Supervisor: ...` says what the Supervisor answered. `Service not enabled` means the Mosquitto add-on is not running (or has not registered yet); restart it.
- **MQTT: `Name does not resolve`.** The manual **MQTT broker host** is not a name the add-on can see. For the Mosquitto add-on use `core-mosquitto`, or clear the option.
- **HighFlow page says `Something went wrong ... invalid_request ... client_id is required`.** That page is HighFlow's, shown after its sign-in step when the authorization request it rebuilt has no client id. The add-on's link does carry one (the log line `Built the HighFlow sign-in link` lists the parameters, and the client id is never printed). Try the sign-in in a private/incognito window, or sign out of the HighFlow web app first, then click **Sign in** again. If it still happens, tell HighFlow support that `/api/auth/oauth2/authorize` resumed after login reports `client_id is required` for a dynamically registered public client with a loopback redirect. You can paste that error page's address into the add-on and it will show the same message.
- **Power station: several found.** Set **Power station id** to the id you want. The UI does not print it (it is an account identifier); take it from a HighFlow session you already trust.
- **Last error mentions authorization.** Sign in again. A rejected refresh token signs you out.
- **Sensors unknown.** The device is signed in but HighFlow has no value for that field yet (no plan, no bill, no forecast, or the inverter does not report it).
- **Scope note on the sign-in page.** HighFlow refused the minimal scopes. Sign in once more. Battery tools stay blocked.

## Development

From a checkout of this repository, with Python 3.12 or newer:

```bash
pip install -r requirements-dev.txt
ruff check . && ruff format --check .
pytest
```

The tests run a mock authorization server and a mock MCP server. They cover dynamic client registration, PKCE, refresh, the allowlist refusing every battery control tool, discovery payloads, and empty plan and bill responses. Completing a real HighFlow login needs a browser and an account, so CI does not do that.
