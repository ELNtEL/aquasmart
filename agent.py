"""
AquaSmart agent: MQTT (Mosquitto) -> InfluxDB + SQLite -> REST API -> dashboard.

Flow:
  ESP32 --WiFi/MQTT--> Mosquitto --> agent.py --> InfluxDB (readings, time series)
                                             \--> SQLite  (alerts, and readings if InfluxDB is off)
  dashboard (browser) <-- REST API (Flask) <-- agent.py

Expected MQTT message on topic  aquasmart/<tank_id>/telemetry  (JSON):
  {"distance_cm": 42.7, "wet": 0, "rssi": -61}
  - distance_cm : ultrasonic distance from sensor to water surface (A02YYUW)
  - wet         : 1 if the tray probe under the tank detects water, else 0
  - rssi        : optional WiFi signal strength

Run:  pip install -r requirements.txt  &&  python agent.py
All settings come from environment variables (see CONFIG below).
"""

import json
import logging
import os
import sqlite3
import threading
import time
from collections import deque
from datetime import datetime, timezone

import paho.mqtt.client as mqtt
from flask import Flask, jsonify, request, send_from_directory

# --------------------------------------------------------------------------
# CONFIG
# --------------------------------------------------------------------------
def env(name, default):
    return os.environ.get(name, default)

MQTT_HOST = env("MQTT_HOST", "localhost")
MQTT_PORT = int(env("MQTT_PORT", "1883"))
MQTT_USER = env("MQTT_USER", "")
MQTT_PASS = env("MQTT_PASS", "")
MQTT_TOPIC = env("MQTT_TOPIC", "aquasmart/+/telemetry")

INFLUX_URL = env("INFLUX_URL", "http://localhost:8086")
INFLUX_TOKEN = env("INFLUX_TOKEN", "")          # empty token = InfluxDB disabled
INFLUX_ORG = env("INFLUX_ORG", "aquasmart")
INFLUX_BUCKET = env("INFLUX_BUCKET", "water")

SQLITE_PATH = env("SQLITE_PATH", "aquasmart.db")
API_PORT = int(env("API_PORT", "5000"))

# Tank calibration: distance measured when tank is EMPTY and when FULL (cm)
EMPTY_DISTANCE_CM = float(env("EMPTY_DISTANCE_CM", "120"))
FULL_DISTANCE_CM = float(env("FULL_DISTANCE_CM", "20"))

# Alert rules (from the project docs)
LOW_LEVEL_PCT = float(env("LOW_LEVEL_PCT", "20"))        # level below 20 %
RAPID_DROP_PCT = float(env("RAPID_DROP_PCT", "15"))      # drop of 15 points...
RAPID_DROP_WINDOW_S = int(env("RAPID_DROP_WINDOW_S", "300"))  # ...within 5 min
WET_CONSECUTIVE = int(env("WET_CONSECUTIVE", "3"))       # tray wet 3 samples in a row
STALE_AFTER_S = int(env("STALE_AFTER_S", "60"))          # no message for 60 s

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("aquasmart")

# --------------------------------------------------------------------------
# STORAGE
# --------------------------------------------------------------------------
db_lock = threading.Lock()
db = sqlite3.connect(SQLITE_PATH, check_same_thread=False)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS readings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tank_id TEXT, ts REAL, distance_cm REAL, level_pct REAL, wet INTEGER, rssi INTEGER
);
CREATE INDEX IF NOT EXISTS idx_readings_ts ON readings(tank_id, ts);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tank_id TEXT, type TEXT, message TEXT, value REAL,
    created_at REAL, resolved_at REAL, acknowledged_at REAL
);
""")
db.commit()

influx_write = None
influx_query = None
if INFLUX_TOKEN:
    try:
        from influxdb_client import InfluxDBClient, Point
        from influxdb_client.client.write_api import SYNCHRONOUS
        _influx = InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG)
        influx_write = _influx.write_api(write_options=SYNCHRONOUS)
        influx_query = _influx.query_api()
        log.info("InfluxDB enabled at %s (bucket %s)", INFLUX_URL, INFLUX_BUCKET)
    except Exception as e:  # keep running on SQLite only
        log.warning("InfluxDB unavailable (%s), using SQLite for readings", e)
else:
    log.info("INFLUX_TOKEN not set, readings stored in SQLite only")


def save_reading(r):
    """Write one reading to InfluxDB (if enabled) and always to SQLite (cheap backup)."""
    if influx_write:
        try:
            p = (Point("tank")
                 .tag("tank_id", r["tank_id"])
                 .field("distance_cm", float(r["distance_cm"]))
                 .field("level_pct", float(r["level_pct"]))
                 .field("wet", int(r["wet"]))
                 .time(datetime.fromtimestamp(r["ts"], tz=timezone.utc)))
            if r.get("rssi") is not None:
                p = p.field("rssi", int(r["rssi"]))
            influx_write.write(bucket=INFLUX_BUCKET, record=p)
        except Exception as e:
            log.warning("InfluxDB write failed: %s", e)
    with db_lock:
        db.execute(
            "INSERT INTO readings(tank_id, ts, distance_cm, level_pct, wet, rssi) VALUES (?,?,?,?,?,?)",
            (r["tank_id"], r["ts"], r["distance_cm"], r["level_pct"], r["wet"], r.get("rssi")))
        db.commit()


def load_history(tank_id, minutes):
    since = time.time() - minutes * 60
    if influx_query:
        try:
            flux = f'''
from(bucket: "{INFLUX_BUCKET}")
  |> range(start: -{int(minutes)}m)
  |> filter(fn: (r) => r._measurement == "tank" and r.tank_id == "{tank_id}")
  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")
  |> sort(columns: ["_time"])'''
            out = []
            for table in influx_query.query(flux, org=INFLUX_ORG):
                for rec in table.records:
                    v = rec.values
                    out.append({"ts": rec.get_time().timestamp(),
                                "distance_cm": v.get("distance_cm"),
                                "level_pct": v.get("level_pct"),
                                "wet": v.get("wet")})
            return out
        except Exception as e:
            log.warning("InfluxDB query failed (%s), falling back to SQLite", e)
    with db_lock:
        rows = db.execute(
            "SELECT ts, distance_cm, level_pct, wet FROM readings WHERE tank_id=? AND ts>=? ORDER BY ts",
            (tank_id, since)).fetchall()
    return [dict(r) for r in rows]

# --------------------------------------------------------------------------
# LOGIC: level computation + alert rules
# --------------------------------------------------------------------------
def distance_to_level(distance_cm):
    span = EMPTY_DISTANCE_CM - FULL_DISTANCE_CM
    pct = (EMPTY_DISTANCE_CM - distance_cm) / span * 100.0
    return round(max(0.0, min(100.0, pct)), 1)


state = {}  # tank_id -> {"latest": reading, "last_seen": ts, "wet_streak": n, "window": deque}
state_lock = threading.Lock()


def raise_alert(tank_id, a_type, message, value=None):
    """Open an alert unless one of this type is already active for this tank."""
    with db_lock:
        active = db.execute(
            "SELECT id FROM alerts WHERE tank_id=? AND type=? AND resolved_at IS NULL",
            (tank_id, a_type)).fetchone()
        if active:
            return
        db.execute(
            "INSERT INTO alerts(tank_id, type, message, value, created_at) VALUES (?,?,?,?,?)",
            (tank_id, a_type, message, value, time.time()))
        db.commit()
    log.warning("ALERT [%s] %s: %s", tank_id, a_type, message)


def resolve_alert(tank_id, a_type):
    with db_lock:
        cur = db.execute(
            "UPDATE alerts SET resolved_at=? WHERE tank_id=? AND type=? AND resolved_at IS NULL",
            (time.time(), tank_id, a_type))
        db.commit()
    if cur.rowcount:
        log.info("resolved [%s] %s", tank_id, a_type)


def evaluate_rules(tank_id, r):
    with state_lock:
        s = state.setdefault(tank_id, {"wet_streak": 0, "window": deque()})
        s["latest"] = r
        s["last_seen"] = r["ts"]
        s["wet_streak"] = s["wet_streak"] + 1 if r["wet"] else 0
        win = s["window"]
        win.append((r["ts"], r["level_pct"]))
        while win and win[0][0] < r["ts"] - RAPID_DROP_WINDOW_S:
            win.popleft()
        max_recent = max(l for _, l in win)
        wet_streak = s["wet_streak"]

    resolve_alert(tank_id, "stale")  # data is flowing again

    if r["level_pct"] < LOW_LEVEL_PCT:
        raise_alert(tank_id, "low_level", f"Niveau bas: {r['level_pct']}% (< {LOW_LEVEL_PCT}%)", r["level_pct"])
    else:
        resolve_alert(tank_id, "low_level")

    drop = max_recent - r["level_pct"]
    if drop >= RAPID_DROP_PCT:
        raise_alert(tank_id, "rapid_drop",
                    f"Baisse rapide: -{drop:.1f} pts en {RAPID_DROP_WINDOW_S // 60} min", drop)
    elif drop < RAPID_DROP_PCT / 2:
        resolve_alert(tank_id, "rapid_drop")

    if wet_streak >= WET_CONSECUTIVE:
        raise_alert(tank_id, "tray_wet", f"Bac humide ({wet_streak} mesures consecutives)", wet_streak)
    elif wet_streak == 0:
        resolve_alert(tank_id, "tray_wet")


def stale_watchdog():
    while True:
        now = time.time()
        with state_lock:
            seen = {t: s["last_seen"] for t, s in state.items()}
        for tank_id, last in seen.items():
            if now - last > STALE_AFTER_S:
                raise_alert(tank_id, "stale", f"Aucune donnee depuis {int(now - last)} s", now - last)
        time.sleep(5)

# --------------------------------------------------------------------------
# MQTT
# --------------------------------------------------------------------------
mqtt_connected = False


def on_connect(client, userdata, flags, reason_code, properties=None):
    global mqtt_connected
    mqtt_connected = (reason_code == 0)
    log.info("MQTT connected (%s), subscribing to %s", reason_code, MQTT_TOPIC)
    client.subscribe(MQTT_TOPIC)


def on_disconnect(client, userdata, *args):
    global mqtt_connected
    mqtt_connected = False
    log.warning("MQTT disconnected, will retry")


def on_message(client, userdata, msg):
    try:
        tank_id = msg.topic.split("/")[1]
        data = json.loads(msg.payload.decode())
        distance = float(data["distance_cm"])
        r = {
            "tank_id": tank_id,
            "ts": time.time(),
            "distance_cm": round(distance, 1),
            "level_pct": distance_to_level(distance),
            "wet": 1 if int(data.get("wet", 0)) else 0,
            "rssi": data.get("rssi"),
        }
    except Exception as e:
        log.warning("Bad message on %s: %s (%s)", msg.topic, msg.payload[:100], e)
        return
    save_reading(r)
    evaluate_rules(tank_id, r)


def start_mqtt():
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="aquasmart-agent")
    if MQTT_USER:
        client.username_pw_set(MQTT_USER, MQTT_PASS)
    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    client.connect_async(MQTT_HOST, MQTT_PORT, keepalive=30)
    client.loop_start()
    return client

# --------------------------------------------------------------------------
# REST API
# --------------------------------------------------------------------------
DASHBOARD_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard")
app = Flask(__name__)


@app.after_request
def cors(resp):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resp


@app.get("/")
def index():
    return send_from_directory(DASHBOARD_DIR, "index.html")


@app.get("/<path:filename>")
def static_files(filename):
    # style.css, app.js and any other dashboard asset
    return send_from_directory(DASHBOARD_DIR, filename)


@app.get("/api/tanks")
def api_tanks():
    with state_lock:
        tanks = list(state.keys())
    if not tanks:
        with db_lock:
            tanks = [r[0] for r in db.execute("SELECT DISTINCT tank_id FROM readings")]
    return jsonify(tanks)


@app.get("/api/latest")
def api_latest():
    tank_id = request.args.get("tank", "tank1")
    with state_lock:
        s = state.get(tank_id)
        latest = dict(s["latest"]) if s else None
    if latest is None:
        with db_lock:
            row = db.execute("SELECT * FROM readings WHERE tank_id=? ORDER BY ts DESC LIMIT 1",
                             (tank_id,)).fetchone()
        latest = dict(row) if row else None
    if latest is None:
        return jsonify({"tank_id": tank_id, "online": False, "reading": None})
    age = time.time() - latest["ts"]
    return jsonify({"tank_id": tank_id, "online": age <= STALE_AFTER_S,
                    "age_s": round(age, 1), "reading": latest})


@app.get("/api/history")
def api_history():
    tank_id = request.args.get("tank", "tank1")
    minutes = max(1, min(int(request.args.get("minutes", 60)), 7 * 24 * 60))
    return jsonify(load_history(tank_id, minutes))


@app.get("/api/alerts")
def api_alerts():
    tank_id = request.args.get("tank", "tank1")
    only_active = request.args.get("active", "0") == "1"
    q = "SELECT * FROM alerts WHERE tank_id=?"
    if only_active:
        q += " AND resolved_at IS NULL"
    q += " ORDER BY created_at DESC LIMIT 100"
    with db_lock:
        rows = db.execute(q, (tank_id,)).fetchall()
    return jsonify([dict(r) for r in rows])


@app.post("/api/alerts/<int:alert_id>/ack")
def api_ack(alert_id):
    with db_lock:
        cur = db.execute("UPDATE alerts SET acknowledged_at=? WHERE id=? AND acknowledged_at IS NULL",
                         (time.time(), alert_id))
        db.commit()
    return jsonify({"ok": cur.rowcount == 1})


@app.get("/api/status")
def api_status():
    return jsonify({
        "mqtt_connected": mqtt_connected,
        "mqtt_broker": f"{MQTT_HOST}:{MQTT_PORT}",
        "influxdb": bool(influx_write),
        "config": {
            "empty_distance_cm": EMPTY_DISTANCE_CM, "full_distance_cm": FULL_DISTANCE_CM,
            "low_level_pct": LOW_LEVEL_PCT, "rapid_drop_pct": RAPID_DROP_PCT,
            "rapid_drop_window_s": RAPID_DROP_WINDOW_S, "wet_consecutive": WET_CONSECUTIVE,
            "stale_after_s": STALE_AFTER_S,
        },
    })


if __name__ == "__main__":
    start_mqtt()
    threading.Thread(target=stale_watchdog, daemon=True).start()
    log.info("API + dashboard on http://0.0.0.0:%d", API_PORT)
    app.run(host="0.0.0.0", port=API_PORT, debug=False, use_reloader=False)
