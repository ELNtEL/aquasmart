# AquaSmart v1: ESP32 → Mosquitto → agent.py → InfluxDB → Dashboard

```
ESP32 (ultrasonic distance + tray water probe)
   │  WiFi, MQTT  topic aquasmart/tank1/telemetry  {"distance_cm":42.7,"wet":0,"rssi":-61}
   ▼
Mosquitto (port 1883, no auth)
   ▼
agent.py ── InfluxDB (readings, time series for charts)
   │     └─ SQLite   (alerts + backup copy of readings)
   ▼  REST API, port 5000 (open, no auth)
Dashboard  http://localhost:5000/   (live values + charts + alerts, refresh every 2 s)
```

## Files
| File | Role |
|---|---|
| `agent.py` | MQTT subscriber, level % calculation, alert rules, InfluxDB + SQLite storage, REST API, serves the dashboard |
| `dashboard/index.html`, `style.css`, `app.js` | Dashboard: animated tank, live sensor cards, charts, stats, alert log with acknowledge, toasts, dark/light theme |
| `firmware/aquasmart_esp32/aquasmart_esp32.ino` | ESP32 sketch: A02YYUW over UART2 + water probe on GPIO27, publishes every 5 s |
| `simulator.py` | Fake ESP32 for testing without hardware (`--leak` triggers alerts) |
| `docker-compose.yml`, `Dockerfile`, `mosquitto/mosquitto.conf` | Mosquitto + InfluxDB + agent in one command |

## Run it

**Option A: everything in Docker**
```bash
docker compose up --build
python simulator.py            # or power on the ESP32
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
2. Edit `WIFI_SSID`, `WIFI_PASSWORD`, `MQTT_HOST` (IP of the PC running Mosquitto) at the top of the sketch.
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

## API (no auth, CORS open)
| Method | Path | Returns |
|---|---|---|
| GET | `/api/status` | MQTT connected?, InfluxDB on?, thresholds |
| GET | `/api/tanks` | `["tank1"]` |
| GET | `/api/latest?tank=tank1` | `{online, age_s, reading:{distance_cm, level_pct, wet, rssi, ts}}` |
| GET | `/api/history?tank=tank1&minutes=60` | list of `{ts, distance_cm, level_pct, wet}` (from InfluxDB, SQLite fallback) |
| GET | `/api/alerts?tank=tank1&active=1` | alerts (`active=1` = unresolved only) |
| POST | `/api/alerts/<id>/ack` | `{ok: true}` |

Quick test:
```bash
mosquitto_pub -t aquasmart/tank1/telemetry -m '{"distance_cm":50,"wet":0}'
curl localhost:5000/api/latest
```
