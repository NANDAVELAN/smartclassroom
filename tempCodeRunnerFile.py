"""
mqtt_logger.py  —  Smart Classroom MQTT Subscriber + SQLite Logger
==================================================================
Subscribes to all classroom MQTT topics, parses JSON,
stores every reading into SQLite, and prints a live feed.

Run this FIRST before the Streamlit dashboard.
It must stay running in the background the whole time.

Usage:
    pip install paho-mqtt
    python mqtt_logger.py

The database file  classroom.db  is created automatically
in the same folder. Streamlit dashboard reads from it.
"""

import json
import sqlite3
import time
import threading
from datetime import datetime
import paho.mqtt.client as mqtt

# ── CONFIG ────────────────────────────────────────────────────
BROKER      = "localhost"       # change to broker IP if on another machine
PORT        = 1883
DB_FILE     = "classroom.db"   # SQLite database path

TOPICS = [
    "classroom/data",           # main sensor readings
    "classroom/alert",          # fire / AQI alerts
    "classroom/status",         # ESP32 heartbeat
]

# ── ANSI COLORS ───────────────────────────────────────────────
R  = "\033[91m"   # red
G  = "\033[92m"   # green
Y  = "\033[93m"   # yellow
C  = "\033[96m"   # cyan
B  = "\033[94m"   # blue
DIM = "\033[2m"
RST = "\033[0m"
BOLD = "\033[1m"


# ═══════════════════════════════════════════════════════════════
#  DATABASE  —  setup and insert helpers
# ═══════════════════════════════════════════════════════════════

def init_db():
    """Create tables if they don't exist yet."""
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()

    # Main sensor readings — one row every 5 seconds
    c.execute("""
        CREATE TABLE IF NOT EXISTS sensor_data (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp   TEXT    NOT NULL,
            temp        REAL,
            humidity    REAL,
            aqi         INTEGER,
            smoke       INTEGER,
            co2         INTEGER,
            motion      INTEGER,
            fire        INTEGER,
            fan_speed   INTEGER,
            led_bright  INTEGER,
            uptime_s    INTEGER
        )
    """)

    # Alert log — fire events and AQI breaches
    c.execute("""
        CREATE TABLE IF NOT EXISTS alerts (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp   TEXT    NOT NULL,
            alert_type  TEXT,
            level       TEXT,
            message     TEXT,
            value       REAL
        )
    """)

    # ESP32 heartbeats
    c.execute("""
        CREATE TABLE IF NOT EXISTS device_status (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp   TEXT    NOT NULL,
            device      TEXT,
            ip          TEXT,
            rssi        INTEGER,
            uptime_s    INTEGER,
            sim_mode    INTEGER
        )
    """)

    conn.commit()
    conn.close()
    print(f"{G}✓ Database ready:{RST} {DB_FILE}")


def insert_sensor(data: dict):
    """Insert one sensor reading row."""
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(DB_FILE)
    conn.execute("""
        INSERT INTO sensor_data
            (timestamp, temp, humidity, aqi, smoke, co2,
             motion, fire, fan_speed, led_bright, uptime_s)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        ts,
        data.get("temp"),
        data.get("humidity"),
        data.get("aqi"),
        data.get("smoke"),
        data.get("co2"),
        data.get("motion"),
        data.get("fire"),
        data.get("fan_speed"),
        data.get("led_bright"),
        data.get("uptime_s"),
    ))
    conn.commit()
    conn.close()


def insert_alert(data: dict):
    """Insert one alert row."""
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(DB_FILE)
    conn.execute("""
        INSERT INTO alerts (timestamp, alert_type, level, message, value)
        VALUES (?, ?, ?, ?, ?)
    """, (
        ts,
        data.get("type"),
        data.get("level"),
        data.get("message"),
        data.get("smoke") or data.get("aqi") or data.get("value"),
    ))
    conn.commit()
    conn.close()


def insert_status(data: dict):
    """Insert one heartbeat row."""
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(DB_FILE)
    conn.execute("""
        INSERT INTO device_status
            (timestamp, device, ip, rssi, uptime_s, sim_mode)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (
        ts,
        data.get("device"),
        data.get("ip"),
        data.get("rssi"),
        data.get("uptime_s"),
        1 if data.get("sim_mode") else 0,
    ))
    conn.commit()
    conn.close()


# ═══════════════════════════════════════════════════════════════
#  PRETTY PRINT  —  live terminal output
# ═══════════════════════════════════════════════════════════════

def aqi_label(aqi):
    if aqi is None:   return f"{DIM}?{RST}"
    if aqi <= 50:     return f"{G}Good ({aqi}){RST}"
    if aqi <= 100:    return f"{G}Moderate ({aqi}){RST}"
    if aqi <= 150:    return f"{Y}Sensitive ({aqi}){RST}"
    if aqi <= 200:    return f"{Y}Unhealthy ({aqi}){RST}"
    if aqi <= 300:    return f"{R}Very Unhealthy ({aqi}){RST}"
    return f"{R}{BOLD}Hazardous ({aqi}){RST}"

def print_sensor(data):
    ts   = datetime.now().strftime("%H:%M:%S")
    fire = f"{R}🔥 FIRE{RST}" if data.get("fire") else f"{G}Safe{RST}"
    occ  = "Occupied" if data.get("motion") else f"{DIM}Empty{RST}"
    print(f"\n{BOLD}[{ts}] sensor reading{RST}")
    print(f"  Temp {data.get('temp')}°C  |  Humidity {data.get('humidity')}%  |  CO₂ {data.get('co2')} ppm")
    print(f"  AQI  {aqi_label(data.get('aqi'))}  |  Smoke {data.get('smoke')}")
    print(f"  Room {occ}  |  Fire {fire}")
    print(f"  Fan  {data.get('fan_speed')}%  |  LED {data.get('led_bright')}%")

def print_alert(data):
    level = data.get("level", "")
    color = R if level == "CRITICAL" else Y
    ts    = datetime.now().strftime("%H:%M:%S")
    print(f"\n{color}{BOLD}⚠  ALERT [{ts}] {level}: {data.get('message')}{RST}")
    print(f"   Type: {data.get('type')}  |  Value: {data.get('smoke') or data.get('aqi')}")

def print_status(data):
    ts = datetime.now().strftime("%H:%M:%S")
    sim = " (simulator)" if data.get("sim_mode") else ""
    print(f"{C}[{ts}] heartbeat  {data.get('device')}{sim}  IP={data.get('ip')}  RSSI={data.get('rssi')}dBm  up={data.get('uptime_s')}s{RST}")


# ═══════════════════════════════════════════════════════════════
#  MQTT CALLBACKS
# ═══════════════════════════════════════════════════════════════

# Counters for the session summary
_counts = {"data": 0, "alert": 0, "status": 0, "error": 0}

def on_connect(client, userdata, flags, rc):
    if rc == 0:
        print(f"{G}✓ Connected to broker {BROKER}:{PORT}{RST}")
        for topic in TOPICS:
            client.subscribe(topic)
            print(f"  {DIM}subscribed:{RST} {topic}")
        print(f"\n{DIM}Waiting for data from ESP32...{RST}\n")
    else:
        codes = {1:"wrong protocol", 2:"bad client id", 3:"broker unavailable",
                 4:"bad credentials", 5:"not authorised"}
        print(f"{R}✗ Connection refused: {codes.get(rc, f'rc={rc}')}{RST}")

def on_disconnect(client, userdata, rc):
    if rc != 0:
        print(f"{Y}⚡ Unexpected disconnect (rc={rc}), reconnecting...{RST}")

def on_message(client, userdata, msg):
    global _counts
    topic   = msg.topic
    raw     = msg.payload.decode("utf-8", errors="replace")

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        _counts["error"] += 1
        print(f"{R}[ERROR] bad JSON on {topic}: {raw[:80]}{RST}")
        return

    if topic == "classroom/data":
        _counts["data"] += 1
        print_sensor(data)
        insert_sensor(data)

    elif topic == "classroom/alert":
        _counts["alert"] += 1
        print_alert(data)
        insert_alert(data)

    elif topic == "classroom/status":
        _counts["status"] += 1
        print_status(data)
        insert_status(data)


# ═══════════════════════════════════════════════════════════════
#  STATS PRINTER  —  prints DB row count every 60s
# ═══════════════════════════════════════════════════════════════

def stats_thread():
    while True:
        time.sleep(60)
        try:
            conn = sqlite3.connect(DB_FILE)
            rows = conn.execute("SELECT COUNT(*) FROM sensor_data").fetchone()[0]
            conn.close()
            print(f"\n{B}[stats] DB rows: {rows}  |  session — data:{_counts['data']} alerts:{_counts['alert']} errors:{_counts['error']}{RST}\n")
        except Exception:
            pass


# ═══════════════════════════════════════════════════════════════
#  QUERY HELPERS  —  call these from dashboard or REPL
# ═══════════════════════════════════════════════════════════════

def get_recent(n=50):
    """Return the last n sensor rows as a list of dicts."""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT * FROM sensor_data ORDER BY id DESC LIMIT ?", (n,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in reversed(rows)]

def get_alerts(n=20):
    """Return the last n alerts."""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (n,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_stats():
    """Return aggregate stats for the dashboard summary cards."""
    conn = sqlite3.connect(DB_FILE)
    row = conn.execute("""
        SELECT
            COUNT(*)                        AS total_rows,
            ROUND(AVG(temp), 1)             AS avg_temp,
            ROUND(AVG(humidity), 1)         AS avg_humidity,
            ROUND(AVG(aqi), 0)              AS avg_aqi,
            MAX(aqi)                        AS max_aqi,
            SUM(fire)                       AS fire_events,
            ROUND(AVG(fan_speed), 0)        AS avg_fan,
            ROUND(AVG(CASE WHEN motion=0 THEN 1.0 ELSE 0 END)*100, 1) AS empty_pct
        FROM sensor_data
    """).fetchone()
    conn.close()
    return dict(row) if row else {}


# ═══════════════════════════════════════════════════════════════
#  MAIN
# ═══════════════════════════════════════════════════════════════

def main():
    print(f"\n{BOLD}Smart Classroom — MQTT Logger{RST}")
    print("=" * 42)

    init_db()

    # Start background stats printer
    t = threading.Thread(target=stats_thread, daemon=True)
    t.start()

    # Build MQTT client
    client = mqtt.Client(client_id="classroom_logger", clean_session=True)
    client.on_connect    = on_connect
    client.on_disconnect = on_disconnect
    client.on_message    = on_message

    try:
        client.connect(BROKER, PORT, keepalive=60)
    except ConnectionRefusedError:
        print(f"{R}✗ Cannot reach broker at {BROKER}:{PORT}")
        print(f"  Start Mosquitto first:  mosquitto -v{RST}")
        return

    print(f"\n{DIM}Press Ctrl+C to stop.{RST}\n")

    try:
        client.loop_forever()
    except KeyboardInterrupt:
        print(f"\n\n{Y}Stopped.{RST}")
        conn = sqlite3.connect(DB_FILE)
        total = conn.execute("SELECT COUNT(*) FROM sensor_data").fetchone()[0]
        conn.close()
        print(f"Total rows in DB: {BOLD}{total}{RST}")
        print(f"Session — data:{_counts['data']}  alerts:{_counts['alert']}  errors:{_counts['error']}")

if __name__ == "__main__":
    main()
