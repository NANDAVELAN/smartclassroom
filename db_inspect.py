"""
db_inspect.py  —  Quick database inspection tool
=================================================
Run this anytime to see what's stored in classroom.db.
Useful for debugging before building the dashboard.

Usage:
    python db_inspect.py
    python db_inspect.py --rows 20      # show last 20 sensor rows
    python db_inspect.py --alerts       # show alert log
    python db_inspect.py --stats        # show summary stats only
"""

import sqlite3
import sys
import os

DB_FILE = "classroom.db"

G   = "\033[92m"
Y   = "\033[93m"
R   = "\033[91m"
C   = "\033[96m"
DIM = "\033[2m"
RST = "\033[0m"
B   = "\033[1m"

def check_db():
    if not os.path.exists(DB_FILE):
        print(f"{R}✗ {DB_FILE} not found.")
        print(f"  Run mqtt_logger.py first and wait for some data.{RST}")
        sys.exit(1)

def show_stats():
    conn = sqlite3.connect(DB_FILE)
    row = conn.execute("""
        SELECT
            COUNT(*)                        AS total_readings,
            ROUND(AVG(temp), 1)             AS avg_temp,
            MIN(temp)                       AS min_temp,
            MAX(temp)                       AS max_temp,
            ROUND(AVG(humidity), 1)         AS avg_humidity,
            ROUND(AVG(aqi), 0)              AS avg_aqi,
            MAX(aqi)                        AS max_aqi,
            SUM(fire)                       AS fire_events,
            ROUND(AVG(fan_speed), 0)        AS avg_fan_pct,
            MIN(timestamp)                  AS first_reading,
            MAX(timestamp)                  AS last_reading
        FROM sensor_data
    """).fetchone()
    alerts = conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0]
    conn.close()

    if not row or row[0] == 0:
        print(f"{Y}No sensor data yet. Is mqtt_logger.py running?{RST}")
        return

    print(f"\n{B}── Database Summary ─────────────────────{RST}")
    print(f"  Readings   : {G}{row[0]}{RST}")
    print(f"  First      : {DIM}{row[9]}{RST}")
    print(f"  Last       : {DIM}{row[10]}{RST}")
    print(f"  Temp       : avg {row[1]}°C  (min {row[2]}  max {row[3]})")
    print(f"  Humidity   : avg {row[4]}%")
    print(f"  AQI        : avg {row[5]}  max {row[6]}")
    print(f"  Fire events: {R if row[7] else G}{row[7]}{RST}")
    print(f"  Avg fan    : {row[8]}%")
    print(f"  Alerts     : {Y}{alerts}{RST}")

def show_rows(n=10):
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT * FROM sensor_data ORDER BY id DESC LIMIT ?", (n,)
    ).fetchall()
    conn.close()

    if not rows:
        print(f"{Y}No rows yet.{RST}")
        return

    print(f"\n{B}── Last {n} sensor readings ─────────────{RST}")
    header = f"{'timestamp':<20} {'temp':>5} {'hum':>5} {'aqi':>5} {'smoke':>6} {'motion':>7} {'fire':>5} {'fan':>4}"
    print(f"{DIM}{header}{RST}")
    print(f"{DIM}{'─'*70}{RST}")
    for r in reversed(rows):
        fire_col  = R if r['fire']   else G
        occ_col   = G if r['motion'] else DIM
        aqi_col   = R if r['aqi'] and r['aqi'] > 150 else (Y if r['aqi'] and r['aqi'] > 100 else G)
        print(
            f"{r['timestamp']:<20} "
            f"{str(r['temp']):>5} "
            f"{str(r['humidity']):>5} "
            f"{aqi_col}{str(r['aqi']):>5}{RST} "
            f"{str(r['smoke']):>6} "
            f"{occ_col}{'yes' if r['motion'] else 'no':>7}{RST} "
            f"{fire_col}{'YES' if r['fire'] else 'no':>5}{RST} "
            f"{str(r['fan_speed']):>4}%"
        )

def show_alerts():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT * FROM alerts ORDER BY id DESC LIMIT 20"
    ).fetchall()
    conn.close()

    if not rows:
        print(f"{G}No alerts logged. System is safe!{RST}")
        return

    print(f"\n{B}── Alert log (last 20) ──────────────────{RST}")
    for r in rows:
        color = R if r['level'] == 'CRITICAL' else Y
        print(f"  {color}[{r['timestamp']}] {r['level']:10} {r['alert_type']:12} {r['message']}{RST}")


if __name__ == "__main__":
    check_db()
    args = sys.argv[1:]

    if "--alerts" in args:
        show_alerts()
    elif "--stats" in args:
        show_stats()
    else:
        n = 10
        if "--rows" in args:
            idx = args.index("--rows")
            try:
                n = int(args[idx + 1])
            except (IndexError, ValueError):
                pass
        show_stats()
        show_rows(n)
        show_alerts()
