"""
dashboard_ml.py  —  ML Panel add-on for the Streamlit dashboard
================================================================
Drop this into the same folder as dashboard.py.
Then add ONE line at the bottom of dashboard.py to show the ML panel:

    from dashboard_ml import render_ml_panel
    render_ml_panel()           # add this at the end of main()

This file is self-contained — if ml_predictions table is empty
(ml_engine.py not running yet) it shows a friendly "not ready" card
and never crashes the main dashboard.
"""

import sqlite3
import json
import os
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

DB_FILE = "classroom.db"

PLOT_BG = "rgba(0,0,0,0)"
GRID_C  = "#f0f0f4"


# ── DB helpers ────────────────────────────────────────────────

def _query(sql, params=()):
    try:
        conn = sqlite3.connect(DB_FILE)
        df   = pd.read_sql_query(sql, conn, params=params)
        conn.close()
        return df
    except Exception:
        return pd.DataFrame()


def get_latest_ml() -> dict:
    """Return the most recent ml_predictions row as a dict."""
    df = _query("SELECT * FROM ml_predictions ORDER BY id DESC LIMIT 1")
    if df.empty:
        return {}
    d = df.iloc[0].to_dict()
    try:
        d["aqi_forecast"] = json.loads(d["aqi_forecast"])
    except Exception:
        d["aqi_forecast"] = []
    return d


def get_ml_history(n=100) -> pd.DataFrame:
    """Return recent ML predictions for trend charts."""
    return _query(
        "SELECT * FROM ml_predictions ORDER BY id DESC LIMIT ?", (n,)
    ).iloc[::-1].reset_index(drop=True)


def get_aqi_history(n=50) -> pd.DataFrame:
    return _query(
        "SELECT timestamp, aqi FROM sensor_data ORDER BY id DESC LIMIT ?", (n,)
    ).iloc[::-1].reset_index(drop=True)


# ── Risk colour helpers ───────────────────────────────────────

def risk_color(pct):
    if pct < 20:  return "#00c853"   # green
    if pct < 40:  return "#aeea00"   # lime
    if pct < 60:  return "#ffd600"   # amber
    if pct < 80:  return "#ff6d00"   # orange
    return               "#d50000"   # red

def risk_label(pct):
    if pct < 20:  return "Very Low"
    if pct < 40:  return "Low"
    if pct < 60:  return "Moderate"
    if pct < 80:  return "High"
    return               "CRITICAL"


# ── Chart builders ────────────────────────────────────────────

def _fire_risk_gauge(pct):
    fig = go.Figure(go.Indicator(
        mode  = "gauge+number",
        value = pct,
        number= {"suffix": "%", "font": {"size": 34}},
        title = {"text": f"<b>{risk_label(pct)}</b>", "font": {"size": 12}},
        gauge = {
            "axis": {"range": [0, 100], "tickwidth": 1, "tickcolor": "#ccc"},
            "bar":  {"color": risk_color(pct), "thickness": 0.28},
            "steps": [
                {"range": [0,  20], "color": "#e8f5e9"},
                {"range": [20, 40], "color": "#f9fbe7"},
                {"range": [40, 60], "color": "#fff8e1"},
                {"range": [60, 80], "color": "#fff3e0"},
                {"range": [80,100], "color": "#fce4ec"},
            ],
            "threshold": {
                "line": {"color": "#e53935", "width": 3},
                "thickness": 0.75,
                "value": 60,
            },
        },
    ))
    fig.update_layout(
        height=230, margin=dict(t=20, b=10, l=10, r=10),
        paper_bgcolor=PLOT_BG,
    )
    return fig


def _fire_risk_trend(ml_df: pd.DataFrame):
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=ml_df["timestamp"], y=ml_df["fire_risk_pct"],
        name="Fire Risk %",
        line=dict(color="#ef5350", width=2),
        fill="tozeroy", fillcolor="rgba(239,83,80,0.08)"
    ))
    fig.add_hline(y=60, line_dash="dash", line_color="orange",
                  annotation_text="High", annotation_font_size=10)
    fig.add_hline(y=80, line_dash="dash", line_color="red",
                  annotation_text="Critical", annotation_font_size=10)
    fig.update_layout(
        height=210,
        margin=dict(t=20, b=30, l=44, r=16),
        paper_bgcolor=PLOT_BG, plot_bgcolor=PLOT_BG,
        yaxis=dict(title="%", range=[0, 105], showgrid=True, gridcolor=GRID_C),
        xaxis=dict(showgrid=False),
        font=dict(size=11),
    )
    return fig


def _aqi_forecast_chart(history_df: pd.DataFrame, forecast: list):
    """Actual AQI (solid) + ARIMA forecast (dashed) on one chart."""
    fig = go.Figure()

    # Historical actual
    if not history_df.empty:
        fig.add_trace(go.Scatter(
            x=history_df["timestamp"], y=history_df["aqi"],
            name="Actual AQI",
            line=dict(color="#7e57c2", width=2.5),
        ))

    # Forecast — extend x-axis by 5s per step
    if forecast and not history_df.empty:
        try:
            last_ts  = pd.to_datetime(history_df["timestamp"].iloc[-1])
            fc_times = [
                (last_ts + pd.Timedelta(seconds=5 * (i + 1))).strftime("%Y-%m-%d %H:%M:%S")
                for i in range(len(forecast))
            ]
            fig.add_trace(go.Scatter(
                x=fc_times, y=forecast,
                name="ARIMA Forecast",
                line=dict(color="#ff7043", width=2, dash="dot"),
                marker=dict(size=5),
            ))
            # Uncertainty band (±10% of forecast value)
            fc_arr = np.array(forecast)
            upper  = (fc_arr * 1.10).tolist()
            lower  = (fc_arr * 0.90).tolist()
            fig.add_trace(go.Scatter(
                x=fc_times + fc_times[::-1],
                y=upper + lower[::-1],
                fill="toself",
                fillcolor="rgba(255,112,67,0.12)",
                line=dict(color="rgba(0,0,0,0)"),
                name="±10% CI",
                showlegend=True,
            ))
        except Exception:
            pass

    fig.add_hline(y=150, line_dash="dash", line_color="orange",
                  annotation_text="Unhealthy", annotation_font_size=10)

    fig.update_layout(
        height=230,
        margin=dict(t=20, b=30, l=44, r=16),
        paper_bgcolor=PLOT_BG, plot_bgcolor=PLOT_BG,
        yaxis=dict(title="AQI", showgrid=True, gridcolor=GRID_C, range=[0, 320]),
        xaxis=dict(showgrid=False),
        legend=dict(orientation="h", y=1.18, x=0, font_size=11),
        font=dict(size=11),
    )
    return fig


def _anomaly_timeline(ml_df: pd.DataFrame):
    colors = ml_df["anomaly"].map({0: "#66bb6a", 1: "#ef5350"})
    fig = go.Figure()
    fig.add_trace(go.Bar(
        x=ml_df["timestamp"],
        y=ml_df["anomaly"].map({0: 0.5, 1: 1.0}),
        marker_color=colors.tolist(),
        name="Anomaly",
    ))
    fig.update_layout(
        height=100,
        margin=dict(t=6, b=24, l=36, r=10),
        paper_bgcolor=PLOT_BG, plot_bgcolor=PLOT_BG,
        yaxis=dict(tickvals=[0, 0.5, 1.0],
                   ticktext=["", "Normal", "Anomaly"],
                   showgrid=False),
        xaxis=dict(showgrid=False),
        showlegend=False,
        bargap=0.1,
    )
    return fig


# ═══════════════════════════════════════════════════════════════
#  MAIN PANEL  —  called from dashboard.py
# ═══════════════════════════════════════════════════════════════

def render_ml_panel():
    st.markdown("---")
    st.markdown("## 🤖 ML Intelligence Layer")

    pred    = get_latest_ml()
    ml_hist = get_ml_history(100)
    aqi_hist= get_aqi_history(50)

    # ── Not-ready guard ──────────────────────────────────────
    if not pred:
        st.info(
            "**ML models not running yet.**  "
            "Open a new terminal and run:\n\n"
            "```bash\n"
            "python ml_engine.py --train   # first time\n"
            "python ml_engine.py --live    # then this\n"
            "```\n\n"
            "The panel updates automatically once predictions start flowing."
        )
        return

    fire_risk = pred.get("fire_risk_pct", 0) or 0
    anomaly   = bool(pred.get("anomaly", 0))
    anom_score= pred.get("anomaly_score", 0) or 0
    forecast  = pred.get("aqi_forecast", [])
    ml_ts     = pred.get("timestamp", "?")

    # ── Top alert banners ────────────────────────────────────
    if fire_risk >= 80:
        st.error(f"🤖 **ML Fire Risk: {fire_risk:.0f}%** — Model predicts CRITICAL fire conditions.")
    elif fire_risk >= 60:
        st.warning(f"🤖 **ML Fire Risk: {fire_risk:.0f}%** — Model predicts HIGH risk. Check sensors.")
    elif anomaly:
        st.warning(f"🤖 **Anomaly detected** — Sensor reading is outside learned normal range.")
    else:
        st.success(f"🤖 ML: Fire risk **{fire_risk:.0f}%** · No anomalies · Last updated {ml_ts}")

    # ── Row 1: gauges + metrics ───────────────────────────────
    c1, c2, c3, c4 = st.columns([2, 2, 1, 1])

    with c1:
        st.caption("🔥 Fire Risk Score")
        st.plotly_chart(_fire_risk_gauge(fire_risk), use_container_width=True)

    with c2:
        st.caption("📈 AQI — Actual + ARIMA Forecast (next 50s)")
        st.plotly_chart(_aqi_forecast_chart(aqi_hist, forecast), use_container_width=True)

    with c3:
        st.markdown("**Anomaly**")
        if anomaly:
            st.error(f"⚠️ Detected\nScore: `{anom_score:.3f}`")
        else:
            st.success(f"✅ Normal\nScore: `{anom_score:.3f}`")

        st.markdown("**Forecast AQI**")
        if forecast:
            st.metric("Next reading",  f"{forecast[0]:.0f}")
            st.metric("+50s",          f"{forecast[-1]:.0f}")

    with c4:
        st.markdown("**Risk trend**")
        if not ml_hist.empty:
            recent_risk = ml_hist["fire_risk_pct"].tail(10)
            trend = float(recent_risk.diff().mean() or 0)
            if trend > 1:
                st.markdown("📈 **Rising**")
            elif trend < -1:
                st.markdown("📉 **Falling**")
            else:
                st.markdown("➡️ **Stable**")
            st.metric("10-reading avg", f"{recent_risk.mean():.1f}%")
            st.metric("10-reading max", f"{recent_risk.max():.1f}%")

        st.markdown("**Model info**")
        st.caption(f"Ver: `{pred.get('model_version','?')}`")
        n_preds = len(ml_hist)
        st.caption(f"Predictions: {n_preds}")

    # ── Row 2: history trends ─────────────────────────────────
    if not ml_hist.empty and len(ml_hist) > 3:
        r2c1, r2c2 = st.columns(2)
        with r2c1:
            st.caption("Fire risk % over time")
            st.plotly_chart(_fire_risk_trend(ml_hist), use_container_width=True)
        with r2c2:
            st.caption("Anomaly timeline (red = flagged)")
            st.plotly_chart(_anomaly_timeline(ml_hist), use_container_width=True)

    # ── Forecast table ────────────────────────────────────────
    if forecast:
        with st.expander("📊 Full ARIMA forecast — next 10 readings (~50 seconds)"):
            fc_df = pd.DataFrame({
                "Step":      [f"+{(i+1)*5}s" for i in range(len(forecast))],
                "Forecast AQI": [f"{v:.1f}" for v in forecast],
                "Level":     [
                    "Good" if v<=50 else "Moderate" if v<=100 else
                    "Sensitive" if v<=150 else "Unhealthy" if v<=200 else "Very Unhealthy"
                    for v in forecast
                ]
            })
            st.dataframe(fc_df, use_container_width=True, hide_index=True)
