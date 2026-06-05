"""
dashboard.py  —  Smart Classroom Real-Time Dashboard
=====================================================
Streamlit dashboard that reads from classroom.db and
auto-refreshes every 5 seconds.

Run AFTER mqtt_logger.py is already running.

Usage:
    streamlit run dashboard.py

Opens at:  http://localhost:8501
"""
# At the top of dashboard.py (with other imports)
from dashboard_ml import render_ml_panel



import sqlite3
import time
import json
import os
from datetime import datetime, timedelta

import pandas as pd
import plotly.graph_objects as go
import plotly.express as px
import streamlit as st
import paho.mqtt.publish as publish

# ── CONFIG ────────────────────────────────────────────────────
DB_FILE       = "classroom.db"
MQTT_BROKER   = "localhost"
MQTT_PORT     = 1883
REFRESH_SECS  = 5
HISTORY_MINS  = 30

# ═══════════════════════════════════════════════════════════════
#  PAGE CONFIG
# ═══════════════════════════════════════════════════════════════
st.set_page_config(
    page_title="Smart Classroom",
    page_icon="🏫",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown("""
<style>
div[data-testid="metric-container"] {
    background: #f8f9fb;
    border: 1px solid #e8eaf0;
    border-radius: 10px;
    padding: 14px 18px;
}
.section-hdr {
    font-size: 12px;
    font-weight: 600;
    color: #999;
    text-transform: uppercase;
    letter-spacing: 1px;
    margin: 4px 0 10px;
}
</style>
""", unsafe_allow_html=True)


# ═══════════════════════════════════════════════════════════════
#  DATABASE HELPERS
# ═══════════════════════════════════════════════════════════════

def query(sql, params=()):
    try:
        conn = sqlite3.connect(DB_FILE)
        df = pd.read_sql_query(sql, conn, params=params)
        conn.close()
        return df
    except Exception:
        return pd.DataFrame()

def get_latest():
    df = query("SELECT * FROM sensor_data ORDER BY id DESC LIMIT 1")
    return df.iloc[0].to_dict() if not df.empty else None

def get_history(minutes=HISTORY_MINS):
    since = (datetime.now() - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")
    return query(
        "SELECT * FROM sensor_data WHERE timestamp >= ? ORDER BY timestamp ASC",
        (since,)
    )

def get_recent_alerts(n=10):
    return query("SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (n,))

def get_stats():
    df = query("""
        SELECT
            COUNT(*)                         AS total_rows,
            ROUND(AVG(temp),1)               AS avg_temp,
            ROUND(AVG(humidity),1)           AS avg_hum,
            ROUND(AVG(aqi),0)                AS avg_aqi,
            MAX(aqi)                         AS max_aqi,
            SUM(fire)                        AS fire_events,
            ROUND(AVG(fan_speed),0)          AS avg_fan,
            ROUND(AVG(CASE WHEN motion=0 THEN 1.0 ELSE 0 END)*100,1) AS empty_pct
        FROM sensor_data
    """)
    return df.iloc[0].to_dict() if not df.empty else {}


# ═══════════════════════════════════════════════════════════════
#  AQI HELPERS
# ═══════════════════════════════════════════════════════════════

def aqi_color(v):
    if not v:     return "#aaa"
    if v <= 50:   return "#00c853"
    if v <= 100:  return "#aeea00"
    if v <= 150:  return "#ffd600"
    if v <= 200:  return "#ff6d00"
    if v <= 300:  return "#d50000"
    return               "#6a0080"

def aqi_label(v):
    if not v:     return "No data"
    if v <= 50:   return "Good"
    if v <= 100:  return "Moderate"
    if v <= 150:  return "Unhealthy for Sensitive Groups"
    if v <= 200:  return "Unhealthy"
    if v <= 300:  return "Very Unhealthy"
    return               "Hazardous ⚠️"


# ═══════════════════════════════════════════════════════════════
#  MQTT COMMAND SENDER
# ═══════════════════════════════════════════════════════════════

def send_cmd(topic, payload):
    try:
        publish.single(topic, json.dumps(payload),
                       hostname=MQTT_BROKER, port=MQTT_PORT)
        return True
    except Exception as e:
        st.toast(f"MQTT error: {e}", icon="⚠️")
        return False


# ═══════════════════════════════════════════════════════════════
#  CHART BUILDERS
# ═══════════════════════════════════════════════════════════════

PLOT_BG = "rgba(0,0,0,0)"
GRID_C  = "#f0f0f4"

def base_layout(h=220):
    return dict(
        height=h,
        margin=dict(t=20, b=30, l=44, r=16),
        paper_bgcolor=PLOT_BG,
        plot_bgcolor=PLOT_BG,
        font=dict(size=11),
        legend=dict(orientation="h", y=1.18, x=0, font_size=11),
    )

def aqi_gauge(aqi):
    fig = go.Figure(go.Indicator(
        mode="gauge+number",
        value=aqi or 0,
        number={"font": {"size": 36}},
        title={"text": f"<b>{aqi_label(aqi)}</b>", "font": {"size": 12}},
        gauge={
            "axis": {"range": [0, 300], "tickwidth": 1, "tickcolor": "#ccc"},
            "bar":  {"color": aqi_color(aqi), "thickness": 0.28},
            "steps": [
                {"range": [0,   50],  "color": "#e8f5e9"},
                {"range": [50,  100], "color": "#f9fbe7"},
                {"range": [100, 150], "color": "#fff8e1"},
                {"range": [150, 200], "color": "#fff3e0"},
                {"range": [200, 300], "color": "#fce4ec"},
            ],
            "threshold": {"line": {"color": "#e53935", "width": 3},
                          "thickness": 0.75, "value": 150},
        }
    ))
    fig.update_layout(height=230, margin=dict(t=20,b=10,l=10,r=10),
                      paper_bgcolor=PLOT_BG)
    return fig

def temp_hum_chart(df):
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=df["timestamp"], y=df["temp"],
        name="Temp (°C)", line=dict(color="#ef5350", width=2),
        fill="tozeroy", fillcolor="rgba(239,83,80,0.07)"
    ))
    fig.add_trace(go.Scatter(
        x=df["timestamp"], y=df["humidity"],
        name="Humidity (%)", line=dict(color="#42a5f5", width=2),
        yaxis="y2"
    ))
    layout = base_layout()
    layout.update(
        yaxis=dict(title="°C", showgrid=True, gridcolor=GRID_C),
        yaxis2=dict(title="%", overlaying="y", side="right",
                    showgrid=False, range=[0,100]),
        xaxis=dict(showgrid=False),
    )
    fig.update_layout(**layout)
    return fig

def aqi_chart(df):
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=df["timestamp"], y=df["aqi"],
        name="AQI", line=dict(color="#7e57c2", width=2.5),
        fill="tozeroy", fillcolor="rgba(126,87,194,0.07)"
    ))
    fig.add_hline(y=150, line_dash="dash", line_color="orange",
                  annotation_text="Unhealthy", annotation_font_size=10)
    fig.add_hline(y=200, line_dash="dash", line_color="red",
                  annotation_text="Very Unhealthy", annotation_font_size=10)
    layout = base_layout()
    layout.update(
        yaxis=dict(title="AQI", showgrid=True, gridcolor=GRID_C, range=[0,320]),
        xaxis=dict(showgrid=False),
    )
    fig.update_layout(**layout)
    return fig

def smoke_co2_chart(df):
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=df["timestamp"], y=df["smoke"],
        name="Smoke", line=dict(color="#ff7043", width=2),
        fill="tozeroy", fillcolor="rgba(255,112,67,0.08)"
    ))
    fig.add_trace(go.Scatter(
        x=df["timestamp"], y=df["co2"],
        name="CO₂ ppm", line=dict(color="#26c6da", width=2),
        yaxis="y2"
    ))
    layout = base_layout()
    layout.update(
        yaxis=dict(title="Smoke", showgrid=True, gridcolor=GRID_C),
        yaxis2=dict(title="CO₂ ppm", overlaying="y", side="right", showgrid=False),
        xaxis=dict(showgrid=False),
    )
    fig.update_layout(**layout)
    return fig

def fan_led_chart(df):
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=df["timestamp"], y=df["fan_speed"],
        name="Fan %", line=dict(color="#26a69a", width=2),
        fill="tozeroy", fillcolor="rgba(38,166,154,0.08)"
    ))
    fig.add_trace(go.Scatter(
        x=df["timestamp"], y=df["led_bright"],
        name="LED %", line=dict(color="#ffa726", width=2, dash="dot"),
    ))
    layout = base_layout(h=200)
    layout.update(
        yaxis=dict(title="%", range=[0,110], showgrid=True, gridcolor=GRID_C),
        xaxis=dict(showgrid=False),
    )
    fig.update_layout(**layout)
    return fig

def occupancy_timeline(df):
    fig = px.bar(df, x="timestamp", y="motion",
                 color="motion",
                 color_discrete_map={0: "#e0e0e0", 1: "#66bb6a"})
    fig.update_layout(
        height=110, showlegend=False,
        margin=dict(t=6, b=24, l=36, r=10),
        paper_bgcolor=PLOT_BG, plot_bgcolor=PLOT_BG,
        yaxis=dict(tickvals=[0,1], ticktext=["Empty","In use"]),
        xaxis=dict(showgrid=False),
        bargap=0.08,
    )
    return fig


# ═══════════════════════════════════════════════════════════════
#  SIDEBAR
# ═══════════════════════════════════════════════════════════════

def sidebar():
    with st.sidebar:
        st.markdown("### 🏫 Smart Classroom")
        st.markdown("---")
        auto = st.checkbox("Auto-refresh every 5s", value=True)

        st.markdown("---")
        st.markdown('<p class="section-hdr">History window</p>', unsafe_allow_html=True)
        hist_mins = st.slider("Show last N minutes", 5, 120, HISTORY_MINS, step=5)

        st.markdown("---")
        st.markdown('<p class="section-hdr">Manual controls</p>', unsafe_allow_html=True)
        st.caption("Commands sent via MQTT → ESP32 → STM32")

        fan_v = st.slider("Fan speed %", 0, 100, 50, step=5)
        if st.button("▶ Set Fan"):
            if send_cmd("classroom/command/fan", {"speed": fan_v}):
                st.success(f"Fan → {fan_v}%")

        led_v = st.slider("LED brightness %", 0, 100, 100, step=5)
        if st.button("▶ Set LED"):
            if send_cmd("classroom/command/led", {"brightness": led_v}):
                st.success(f"LED → {led_v}%")

        st.markdown("---")
        st.markdown('<p class="section-hdr">Alarm thresholds</p>', unsafe_allow_html=True)
        s_thresh = st.number_input("Smoke threshold", 50, 500, 220, step=10)
        a_thresh = st.number_input("AQI threshold",   50, 400, 150, step=10)
        if st.button("▶ Apply"):
            if send_cmd("classroom/command/threshold",
                        {"smoke": int(s_thresh), "aqi": int(a_thresh)}):
                st.success("Thresholds updated")

        st.markdown("---")
        st.caption(f"DB: `{DB_FILE}`")
        st.caption(f"Broker: `{MQTT_BROKER}:{MQTT_PORT}`")
        return auto, hist_mins


# ═══════════════════════════════════════════════════════════════
#  MAIN
# ═══════════════════════════════════════════════════════════════

def main():
    auto_refresh, hist_mins = sidebar()

    # Title row
    hc1, hc2 = st.columns([4, 1])
    with hc1:
        st.markdown("## 🏫 Smart Classroom — Live Monitor")
    with hc2:
        st.caption(f"🕐 {datetime.now().strftime('%H:%M:%S')}")

    # Guard: DB must exist
    if not os.path.exists(DB_FILE):
        st.error("**classroom.db not found.**  Run `python mqtt_logger.py` first, then reload.")
        st.stop()

    # Load all data
    latest  = get_latest()
    history = get_history(hist_mins)
    alerts  = get_recent_alerts()
    stats   = get_stats()

    # Guard: data must exist
    if latest is None:
        st.warning("No data yet. Is `mqtt_logger.py` running and ESP32 publishing?")
        if auto_refresh:
            time.sleep(REFRESH_SECS)
            st.rerun()
        st.stop()

    # ── STATUS BANNER ─────────────────────────────────────────
    if latest.get("fire"):
        st.error("## 🔥 FIRE ALERT — Smoke/heat threshold exceeded! Check the room immediately.")
    elif (latest.get("aqi") or 0) > 200:
        st.error(f"⚠️ AQI **{latest['aqi']}** — {aqi_label(latest['aqi'])}. Evacuate or ventilate.")
    elif (latest.get("aqi") or 0) > 150:
        st.warning(f"⚠️ AQI **{latest['aqi']}** — {aqi_label(latest['aqi'])}. Sensitive groups at risk.")
    else:
        st.success(f"✅  All clear — AQI **{latest.get('aqi','?')}** ({aqi_label(latest.get('aqi'))}) · Room {'occupied' if latest.get('motion') else 'empty'}")

    st.markdown("---")

    # ── ROW 1: METRIC CARDS ───────────────────────────────────
    m1, m2, m3, m4, m5, m6 = st.columns(6)
    avg_temp = stats.get("avg_temp") or 0
    with m1: st.metric("🌡 Temperature", f"{latest.get('temp','?')}°C",
                        delta=f"{round(float(latest.get('temp') or 0) - float(avg_temp), 1)} vs avg")
    with m2: st.metric("💧 Humidity",    f"{latest.get('humidity','?')}%")
    with m3: st.metric("🌫 AQI",          f"{latest.get('aqi','?')}")
    with m4: st.metric("🚬 Smoke",        f"{latest.get('smoke','?')}")
    with m5: st.metric("🚶 Room",         "Occupied" if latest.get("motion") else "Empty")
    with m6: st.metric("🔥 Fire",         "⚠ ALERT" if latest.get("fire") else "Safe",
                        delta_color="off")

    st.markdown("")

    # ── ROW 2: GAUGE + ACTUATORS + STATS ──────────────────────
    g1, g2, g3 = st.columns([2, 2, 2])

    with g1:
        st.markdown('<p class="section-hdr">AQI gauge</p>', unsafe_allow_html=True)
        st.plotly_chart(aqi_gauge(latest.get("aqi")), use_container_width=True)

    with g2:
        st.markdown('<p class="section-hdr">Actuator status</p>', unsafe_allow_html=True)
        fan = latest.get("fan_speed", 0) or 0
        led = latest.get("led_bright", 0) or 0
        st.markdown("**Fan speed**")
        st.progress(int(fan) / 100)
        st.caption(f"{fan}%  —  {'auto PID' if fan < 100 else 'max'}")
        st.markdown("**LED brightness**")
        st.progress(int(led) / 100)
        st.caption(f"{led}%  —  {'occupied' if led > 20 else 'dim (no motion)'}")
        st.markdown(f"**CO₂** &nbsp; `{latest.get('co2','?')} ppm`")

    with g3:
        st.markdown('<p class="section-hdr">Session summary</p>', unsafe_allow_html=True)
        st.metric("Total readings",    int(stats.get("total_rows") or 0))
        st.metric("Avg temp",          f"{stats.get('avg_temp','?')}°C")
        st.metric("Max AQI",           int(stats.get("max_aqi") or 0))
        st.metric("Fire events",       int(stats.get("fire_events") or 0))
        st.metric("Room empty",        f"{stats.get('empty_pct', 0) or 0}% of time")

    st.markdown("---")

    # ── ROW 3: TREND CHARTS ───────────────────────────────────
    if not history.empty and len(history) > 2:
        st.markdown(f'<p class="section-hdr">Trends — last {hist_mins} min</p>',
                    unsafe_allow_html=True)

        r1c1, r1c2 = st.columns(2)
        with r1c1:
            st.caption("Temperature & Humidity")
            st.plotly_chart(temp_hum_chart(history), use_container_width=True)
        with r1c2:
            st.caption("Air Quality Index (AQI)")
            st.plotly_chart(aqi_chart(history), use_container_width=True)

        r2c1, r2c2 = st.columns(2)
        with r2c1:
            st.caption("Smoke & CO₂")
            st.plotly_chart(smoke_co2_chart(history), use_container_width=True)
        with r2c2:
            st.caption("Fan & LED control")
            st.plotly_chart(fan_led_chart(history), use_container_width=True)

        st.caption("Occupancy timeline")
        st.plotly_chart(occupancy_timeline(history), use_container_width=True)

    else:
        st.info("Charts appear after a few readings accumulate. Waiting...")

    st.markdown("---")

    # ── ROW 4: ALERTS + RAW TABLE ─────────────────────────────
    al_col, tbl_col = st.columns([1, 2])

    with al_col:
        st.markdown('<p class="section-hdr">Alert log</p>', unsafe_allow_html=True)
        if alerts.empty:
            st.success("No alerts — all safe!")
        else:
            for _, row in alerts.iterrows():
                msg = f"**{row.get('alert_type','')}** — {row.get('message','')}  \n`{row.get('timestamp','')}`"
                if row.get("level") == "CRITICAL":
                    st.error(f"🔥 {msg}")
                else:
                    st.warning(f"⚠️ {msg}")

    with tbl_col:
        st.markdown('<p class="section-hdr">Latest readings</p>', unsafe_allow_html=True)
        if not history.empty:
            cols = ["timestamp","temp","humidity","aqi","smoke",
                    "co2","motion","fire","fan_speed","led_bright"]
            disp = history[cols].tail(15).sort_values("timestamp", ascending=False).copy()
            disp.columns = ["Time","Temp°C","Hum%","AQI","Smoke",
                            "CO₂","Motion","Fire","Fan%","LED%"]
            st.dataframe(disp, use_container_width=True, hide_index=True)

    # At the bottom of main(), after the alerts/table section
    render_ml_panel()

    # ── AUTO REFRESH ──────────────────────────────────────────
    if auto_refresh:
        time.sleep(REFRESH_SECS)
        st.rerun()


if __name__ == "__main__":
    main()
