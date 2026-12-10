# AquaSmart v1: ESP32 → Mosquitto → agent.py → InfluxDB → Dashboard

```
ESP32 (ultrasonic distance + tray water probe)
   │  WiFi, MQTT  topic aquasmart/<TENANT_ID>/telemetry  {"key":"tak_...","distance_cm":42.7,"wet":0,"rssi":-61}
   ▼
Mosquitto (port 1883)
   ▼
agent.py ── InfluxDB (readings, time series for charts)
   │     └─ SQLite   (alerts + backup copy of readings)
   ▼  REST API, port 5000 (login = noyau tenant key)
Dashboard  http://localhost:5000/   (live values + charts + alerts, refresh every 2 s)
```

## Login through the noyau (company isolation)
AquaSmart is an agent of the course **noyau**. The noyau gives each company its identity; AquaSmart uses it as the login.

1. Noyau running on the PC (`start.bat`, port 8000) and AquaSmart running (port 5000).
2. Register AquaSmart once: `python register_noyau.py --admin-email <admin> --admin-password <pwd>`
   (or without the admin options, then click *Certifier* and *Publier* in http://localhost:8000/admin).
3. A company logs in to the noyau → **Catalogue** → **Souscrire** on AquaSmart.
   The noyau calls `POST /tenant/activate` with `X-Tenant-Id` (company ID) and `Authorization: Bearer tak_...`.
4. In the noyau **Mon compte**, copy the *clé API du tenant* (`tak_...`), open http://localhost:5000 and paste it: the company sees only its own tank.
5. The card **Mon ESP32** shows `TENANT_ID` and `TENANT_KEY`: paste them in the firmware (or the simulator).
   The ESP32 publishes on `aquasmart/<TENANT_ID>/telemetry` with `"key"` in the JSON; wrong keys are dropped.
6. Alerts also go to the noyau (`/webhooks/agent-events`) and show in the company's *Mon compte*.
   Cancelling the subscription calls `/tenant/deactivate`, which purges that company's data.

Contract routes (envelope `{"status","data","error"}`): `GET /health`, `POST /tenant/activate`, `POST /tenant/deactivate`,
`GET /tenant/<id>/status`, `GET /config-schema`, `POST /exchange/notify`. Manifest: `agent.manifest.json`.

## Files
| File | Role |
|---|---|
| `agent.manifest.json`, `register_noyau.py` | Noyau manifest and one-shot registration script |
| `agent.py` | Noyau contract routes + login, MQTT subscriber, level % calculation, alert rules, InfluxDB + SQLite storage, REST API, serves the dashboard |
| `dashboard/index.html`, `style.css`, `app.js` | Dashboard: animated tank, live sensor cards, charts, stats, alert log with acknowledge, toasts, dark/light theme |
| `firmware/aquasmart_esp32/aquasmart_esp32.ino` | ESP32 sketch: A02YYUW over UART2 + water probe on GPIO27, publishes every 5 s |
| `simulator.py` | Fake ESP32 for testing without hardware (`--leak` triggers alerts) |
| `docker-compose.yml`, `Dockerfile`, `mosquitto/mosquitto.conf` | Mosquitto + InfluxDB + agent in one command |

## Run it

**Option A: everything in Docker**
```bash
docker compose up --build
python simulator.py --tenant <TENANT_ID> --key <TENANT_KEY>   # or power on the ESP32
# open http://localhost:5000
```
InfluxDB UI: http://localhost:8086 (admin / aquasmart123, token `aquasmart-dev-token`).

**Option B: Python on your PC**
```bash
pip install -r requirements.txt
# Mosquitto and InfluxDB running locally (or via: docker compose up mosquitto influxdb)
export INFLUX_TOKEN=aquasmart-dev-token      # leave empty to run on SQLite only
python agent.py
```

## ESP32
1. Arduino IDE → install the ESP32 board package and the **PubSubClient** library.
2. Edit `WIFI_SSID`, `WIFI_PASSWORD`, `MQTT_HOST` (IP of the PC running Mosquitto), `TENANT_ID` and `TENANT_KEY` (dashboard card *Mon ESP32*) at the top of the sketch.
3. Wiring: A02YYUW TX → GPIO16, RX → GPIO17, 5V, GND. Water probe DO → GPIO27 (set `WET_ACTIVE_LOW` to match your module).
4. Serial monitor at 115200 shows each publish.

## Calibration
Set in env vars (or docker-compose): `EMPTY_DISTANCE_CM` (sensor to bottom when empty) and `FULL_DISTANCE_CM` (sensor to surface when full).
Level % = (EMPTY − distance) / (EMPTY − FULL) × 100, clamped 0–100.

## Alerts (from the project docs)
| Type | Rule | Env var |
|---|---|---|
| `low_level` | level < 20 % | `LOW_LEVEL_PCT` |
| `rapid_drop` | drop ≥ 15 points within 5 min | `RAPID_DROP_PCT`, `RAPID_DROP_WINDOW_S` |
| `tray_wet` | probe wet 3 samples in a row | `WET_CONSECUTIVE` |
| `stale` | no message for 60 s | `STALE_AFTER_S` |

One active alert per type; it resolves automatically when the condition clears. Alerts can be acknowledged from the dashboard.

## Dashboard API (needs the login session cookie; each company only sees its own data)
| Method | Path | Returns |
|---|---|---|
| GET | `/api/status` | MQTT connected?, InfluxDB on?, thresholds |
| GET | `/api/me` | `{tenant_id, api_key, mqtt_host, mqtt_port, mqtt_topic}` |
| GET | `/api/latest` | `{online, age_s, reading:{distance_cm, level_pct, wet, rssi, ts}}` |
| GET | `/api/history?minutes=60` | list of `{ts, distance_cm, level_pct, wet}` (from InfluxDB, SQLite fallback) |
| GET | `/api/alerts?active=1` | alerts (`active=1` = unresolved only) |
| POST | `/api/alerts/<id>/ack` | `{ok: true}` |

Quick test:
```bash
mosquitto_pub -t aquasmart/<TENANT_ID>/telemetry -m '{"key":"<TENANT_KEY>","distance_cm":50,"wet":0}'
curl localhost:5000/health
```
