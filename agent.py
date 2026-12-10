"""
AquaSmart agent: MQTT (Mosquitto) -> InfluxDB + SQLite -> REST API -> dashboard.

Integration with the noyau (shared course core), see agent.manifest.json:
  1. The noyau calls POST /tenant/activate when a company subscribes to AquaSmart.
     It sends X-Tenant-Id (the company ID) and Authorization: Bearer <tenant_api_key>.
     We store that pair: it is the company's identity in AquaSmart.
  2. The ESP32 publishes on aquasmart/<tenant_id>/telemetry and puts the key in
     its JSON ("key"). Messages with an unknown tenant or a wrong key are dropped.
  3. The company opens http://<agent>:5000/login and pastes its key (shown in the
     noyau under "Mon compte"). It then sees only its own tank (company isolation).
  4. Alerts are also pushed to the noyau via POST /webhooks/agent-events.

Flow:
  ESP32 --WiFi/MQTT--> Mosquitto --> agent.py --> InfluxDB (readings, time series)
                                             `--> SQLite  (alerts, and readings if InfluxDB is off)
  dashboard (browser) <-- REST API (Flask) <-- agent.py

Expected MQTT message on topic  aquasmart/<tenant_id>/telemetry  (JSON):
  {"key": "tak_...", "distance_cm": 42.7, "wet": 0, "rssi": -61}
  - key         : the tenant_api_key the noyau gave this company
  - distance_cm : ultrasonic distance from sensor to water surface (A02YYUW)
  - wet         : 1 if the tray probe under the tank detects water, else 0
  - rssi        : optional WiFi signal strength

Run:  pip install -r requirements.txt  &&  python agent.py
All settings come from environment variables (see CONFIG below).
"""

import json
import logging
import urllib.request
import os
import sqlite3
import threading
import time
from collections import deque
from datetime import datetime, timezone

import paho.mqtt.client as mqtt
from flask import Flask, jsonify, redirect, request, send_from_directory, session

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
NOYAU_URL = env("NOYAU_URL", "http://localhost:8000")   # where the noyau runs
SECRET_KEY = env("SECRET_KEY", "aquasmart-dev-secret")  # signs the dashboard session cookie
PUBLIC_MQTT_HOST = env("PUBLIC_MQTT_HOST", "")          # IP shown to users for the ESP32 (optional)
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
CREATE TABLE IF NOT EXISTS tenants (
    tenant_id TEXT PRIMARY KEY,      -- company ID given by the noyau (X-Tenant-Id)
    api_key TEXT UNIQUE NOT NULL,    -- tenant_api_key given by the noyau
    config TEXT,                     -- JSON config sent at activation
    activated_at REAL
);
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


# --------------------------------------------------------------------------
# TENANTS (companies subscribed through the noyau)
# In this agent tank_id == tenant_id: one company = one tank (project scope).
# --------------------------------------------------------------------------
def get_tenant(tenant_id):
    with db_lock:
        row = db.execute("SELECT * FROM tenants WHERE tenant_id=?", (tenant_id,)).fetchone()
    return dict(row) if row else None


def get_tenant_by_key(api_key):
    with db_lock:
        row = db.execute("SELECT * FROM tenants WHERE api_key=?", (api_key,)).fetchone()
    return dict(row) if row else None


def tenant_cfg(tenant_id):
    t = get_tenant(tenant_id)
    try:
        return json.loads(t["config"] or "{}") if t else {}
    except ValueError:
        return {}


def notify_noyau(tenant_id, event_type, severity, data):
    """Push an event to the noyau standard webhook (fire and forget, in a thread)."""
    t = get_tenant(tenant_id)
    if not t:
        return

    def send():
        req = urllib.request.Request(
            NOYAU_URL.rstrip("/") + "/webhooks/agent-events",
            data=json.dumps({"event_type": event_type, "severity": severity, "data": data}).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {t['api_key']}",
                     "X-Tenant-Id": tenant_id},
            method="POST")
        try:
            urllib.request.urlopen(req, timeout=5).read()
        except Exception as e:
            log.warning("noyau webhook failed (%s): %s", event_type, e)

    threading.Thread(target=send, daemon=True).start()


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
def distance_to_level(distance_cm, cfg=None):
    cfg = cfg or {}
    empty = float(cfg.get("empty_distance_cm", EMPTY_DISTANCE_CM))
    full = float(cfg.get("full_distance_cm", FULL_DISTANCE_CM))
    span = (empty - full) or 1.0
    pct = (empty - distance_cm) / span * 100.0
    return round(max(0.0, min(100.0, pct)), 1)


ALERT_SEVERITY = {"low_level": "high", "rapid_drop": "high", "tray_wet": "critical", "stale": "medium"}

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
    notify_noyau(tank_id, f"aquasmart_{a_type}", ALERT_SEVERITY.get(a_type, "medium"),
                 {"type": a_type, "message": message, "value": value})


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

    low = float(tenant_cfg(tank_id).get("low_level_pct", LOW_LEVEL_PCT))
    if r["level_pct"] < low:
        raise_alert(tank_id, "low_level", f"Niveau bas: {r['level_pct']}% (< {low}%)", r["level_pct"])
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
        tank_id = msg.topic.split("/")[1]          # = tenant_id (company ID from the noyau)
        data = json.loads(msg.payload.decode())
        tenant = get_tenant(tank_id)
        if not tenant or data.get("key") != tenant["api_key"]:
            log.warning("Rejected message on %s: unknown tenant or wrong key", msg.topic)
            return
        distance = float(data["distance_cm"])
        r = {
            "tank_id": tank_id,
            "ts": time.time(),
            "distance_cm": round(distance, 1),
            "level_pct": distance_to_level(distance, json.loads(tenant["config"] or "{}")),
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
app.secret_key = SECRET_KEY


def ok(data=None):
    """Standard envelope required by the noyau contract."""
    return jsonify({"status": "ok", "data": data or {}, "error": None})


def err(message, code):
    return jsonify({"status": "error", "data": None, "error": message}), code


def bearer():
    h = request.headers.get("Authorization", "")
    return h[7:].strip() if h.startswith("Bearer ") else None


# ---------- Contract routes called by the noyau (see agent.manifest.json) ----------
STARTED = time.time()


@app.get("/health")
def health():
    return ok({"uptime_seconds": int(time.time() - STARTED), "mqtt_connected": mqtt_connected})


@app.post("/tenant/activate")
def tenant_activate():
    tenant_id = request.headers.get("X-Tenant-Id")
    api_key = bearer()
    if not tenant_id or not api_key:
        return err("X-Tenant-Id et Authorization requis", 400)
    config = (request.get_json(silent=True) or {}).get("config") or {}
    with db_lock:
        db.execute("DELETE FROM tenants WHERE api_key=? AND tenant_id<>?", (api_key, tenant_id))
        db.execute("INSERT OR REPLACE INTO tenants(tenant_id, api_key, config, activated_at) VALUES (?,?,?,?)",
                   (tenant_id, api_key, json.dumps(config), time.time()))
        db.commit()
    log.info("Tenant activated by the noyau: %s", tenant_id)
    return ok({"activated": True, "mqtt_topic": f"aquasmart/{tenant_id}/telemetry"})


@app.post("/tenant/deactivate")
def tenant_deactivate():
    tenant_id = request.headers.get("X-Tenant-Id")
    t = get_tenant(tenant_id) if tenant_id else None
    if t and bearer() and bearer() != t["api_key"]:
        return err("Cle API invalide pour ce tenant", 403)
    with db_lock:   # purge everything that belongs to this company
        db.execute("DELETE FROM readings WHERE tank_id=?", (tenant_id,))
        db.execute("DELETE FROM alerts WHERE tank_id=?", (tenant_id,))
        db.execute("DELETE FROM tenants WHERE tenant_id=?", (tenant_id,))
        db.commit()
    with state_lock:
        state.pop(tenant_id, None)
    log.info("Tenant deactivated by the noyau: %s", tenant_id)
    return ok({"deactivated": True, "data_purged": True})


@app.get("/tenant/<tenant_id>/status")
def tenant_status(tenant_id):
    if not get_tenant(tenant_id):
        return err("Tenant non active", 404)
    with state_lock:
        s = state.get(tenant_id)
        last = dict(s["latest"]) if s else None
    online = bool(last) and time.time() - last["ts"] <= STALE_AFTER_S
    return ok({"state": "running" if online else "waiting_for_device", "derniere_mesure": last})


@app.get("/config-schema")
def config_schema():
    return ok({
        "type": "object",
        "properties": {
            "empty_distance_cm": {"type": "number", "default": EMPTY_DISTANCE_CM,
                                  "description": "Distance capteur -> fond quand le reservoir est vide (cm)"},
            "full_distance_cm": {"type": "number", "default": FULL_DISTANCE_CM,
                                 "description": "Distance capteur -> surface quand le reservoir est plein (cm)"},
            "low_level_pct": {"type": "number", "default": LOW_LEVEL_PCT,
                              "description": "Seuil d'alerte niveau bas (%)"},
        },
    })


@app.post("/exchange/notify")
def exchange_notify():
    return ok({"processed": True})   # AquaSmart consumes nothing from the bus


@app.after_request
def cors(resp):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, X-Tenant-Id"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resp


# ---------- Dashboard login: the company pastes its noyau key ----------
def current_tenant():
    tid = session.get("tenant_id")
    return get_tenant(tid) if tid else None


@app.route("/login", methods=["GET", "POST"])
def login():
    key = (request.form.get("key") or request.args.get("key") or "").strip()
    if key:
        t = get_tenant_by_key(key)
        if t:
            session.clear()
            session["tenant_id"] = t["tenant_id"]
            return redirect("/")
        return redirect("/login?error=1")
    return send_from_directory(DASHBOARD_DIR, "login.html")


@app.get("/logout")
def logout():
    session.clear()
    return redirect("/login")


@app.get("/")
def index():
    if not current_tenant():
        return redirect("/login")
    return send_from_directory(DASHBOARD_DIR, "index.html")


@app.get("/<path:filename>")
def static_files(filename):
    # style.css, app.js and any other dashboard asset
    return send_from_directory(DASHBOARD_DIR, filename)


@app.before_request
def require_login_for_api():
    if request.path.startswith("/api/") and request.method != "OPTIONS" and not current_tenant():
        return jsonify({"error": "non connecte"}), 401


def my_tank():
    return session["tenant_id"]   # a company can only ever read its own tank


@app.get("/api/me")
def api_me():
    t = current_tenant()
    host = PUBLIC_MQTT_HOST or request.host.split(":")[0]
    return jsonify({"tenant_id": t["tenant_id"], "api_key": t["api_key"],
                    "mqtt_host": host, "mqtt_port": MQTT_PORT,
                    "mqtt_topic": f"aquasmart/{t['tenant_id']}/telemetry",
                    "activated_at": t["activated_at"]})


@app.get("/api/tanks")
def api_tanks():
    return jsonify([my_tank()])


@app.get("/api/latest")
def api_latest():
    tank_id = my_tank()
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
    minutes = max(1, min(int(request.args.get("minutes", 60)), 7 * 24 * 60))
    return jsonify(load_history(my_tank(), minutes))


@app.get("/api/alerts")
def api_alerts():
    only_active = request.args.get("active", "0") == "1"
    q = "SELECT * FROM alerts WHERE tank_id=?"
    if only_active:
        q += " AND resolved_at IS NULL"
    q += " ORDER BY created_at DESC LIMIT 100"
    with db_lock:
        rows = db.execute(q, (my_tank(),)).fetchall()
    return jsonify([dict(r) for r in rows])


@app.post("/api/alerts/<int:alert_id>/ack")
def api_ack(alert_id):
    with db_lock:
        cur = db.execute("UPDATE alerts SET acknowledged_at=? WHERE id=? AND tank_id=? AND acknowledged_at IS NULL",
                         (time.time(), alert_id, my_tank()))
        db.commit()
    return jsonify({"ok": cur.rowcount == 1})


@app.get("/api/status")
def api_status():
    cfg = tenant_cfg(my_tank())
    return jsonify({
        "mqtt_connected": mqtt_connected,
        "mqtt_broker": f"{MQTT_HOST}:{MQTT_PORT}",
        "influxdb": bool(influx_write),
        "noyau_url": NOYAU_URL,
        "config": {
            "empty_distance_cm": float(cfg.get("empty_distance_cm", EMPTY_DISTANCE_CM)),
            "full_distance_cm": float(cfg.get("full_distance_cm", FULL_DISTANCE_CM)),
            "low_level_pct": float(cfg.get("low_level_pct", LOW_LEVEL_PCT)),
            "rapid_drop_pct": RAPID_DROP_PCT,
            "rapid_drop_window_s": RAPID_DROP_WINDOW_S, "wet_consecutive": WET_CONSECUTIVE,
            "stale_after_s": STALE_AFTER_S,
        },
    })


if __name__ == "__main__":
    start_mqtt()
    threading.Thread(target=stale_watchdog, daemon=True).start()
    log.info("API + dashboard on http://0.0.0.0:%d", API_PORT)
    app.run(host="0.0.0.0", port=API_PORT, debug=False, use_reloader=False)
