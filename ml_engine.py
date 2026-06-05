"""
ml_engine.py  —  Smart Classroom ML Pipeline
=============================================
Three models running on your classroom.db data:

  1. RandomForestClassifier  → fire risk score  (0–100%)
  2. IsolationForest         → anomaly detection (flag weird sensor spikes)
  3. ARIMA                   → AQI forecast      (next 10 readings ~50s ahead)

How it works:
  - Loads historical data from classroom.db
  - Trains / re-trains all three models
  - Runs inference on the latest reading
  - Writes predictions back into the DB (ml_predictions table)
  - Streamlit dashboard reads that table to show ML overlay

Run once to train:
    python ml_engine.py --train

Run continuously (re-trains every 5 min, predicts every 5 s):
    python ml_engine.py --live

Import from dashboard:
    from ml_engine import get_latest_prediction, get_forecast
"""

import sqlite3
import argparse
import time
import warnings
import os
from datetime import datetime

import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier, IsolationForest
from sklearn.preprocessing import StandardScaler
from sklearn.model_selection import train_test_split
from sklearn.metrics import classification_report
import joblib

warnings.filterwarnings("ignore")

# ── CONFIG ────────────────────────────────────────────────────
DB_FILE         = "classroom.db"
MODEL_DIR       = "models"          # saved .pkl files go here
RETRAIN_EVERY   = 300               # seconds between auto-retrains
PREDICT_EVERY   = 5                 # seconds between live predictions
MIN_ROWS_TRAIN  = 30                # need at least this many rows to train

# ── FIRE RISK THRESHOLDS (used to generate labels for RF) ─────
FIRE_SMOKE_THRESH = 220
FIRE_TEMP_THRESH  = 38.0
FIRE_AQI_THRESH   = 180

# ── ANSI ──────────────────────────────────────────────────────
G  = "\033[92m"; Y = "\033[93m"; R = "\033[91m"
C  = "\033[96m"; B = "\033[1m";  D = "\033[2m"; RST = "\033[0m"


# ═══════════════════════════════════════════════════════════════
#  DATABASE  —  read + write helpers
# ═══════════════════════════════════════════════════════════════

def init_ml_table():
    """Create ml_predictions table if not present."""
    conn = sqlite3.connect(DB_FILE)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ml_predictions (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp       TEXT    NOT NULL,
            fire_risk_pct   REAL,
            anomaly         INTEGER,
            anomaly_score   REAL,
            aqi_forecast    TEXT,        -- JSON array of 10 predicted AQI values
            model_version   TEXT
        )
    """)
    conn.commit()
    conn.close()

def load_data(min_rows=1) -> pd.DataFrame:
    """Load sensor_data from DB into a cleaned DataFrame."""
    if not os.path.exists(DB_FILE):
        return pd.DataFrame()
    conn = sqlite3.connect(DB_FILE)
    df = pd.read_sql_query(
        "SELECT * FROM sensor_data ORDER BY id ASC", conn
    )
    conn.close()
    if df.empty or len(df) < min_rows:
        return pd.DataFrame()

    df["timestamp"] = pd.to_datetime(df["timestamp"])
    df = df.ffill().fillna(0)    
    return df

def save_prediction(fire_risk: float, anomaly: int,
                    anomaly_score: float, aqi_forecast: list,
                    version: str = "v1"):
    import json
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(DB_FILE)
    conn.execute("""
        INSERT INTO ml_predictions
            (timestamp, fire_risk_pct, anomaly, anomaly_score, aqi_forecast, model_version)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (ts, round(fire_risk, 2), anomaly,
          round(anomaly_score, 4), json.dumps(aqi_forecast), version))
    conn.commit()
    conn.close()

def get_latest_prediction() -> dict:
    """Called by the Streamlit dashboard."""
    import json
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT * FROM ml_predictions ORDER BY id DESC LIMIT 1"
    ).fetchone()
    conn.close()
    if not row:
        return {}
    d = dict(row)
    try:
        d["aqi_forecast"] = json.loads(d["aqi_forecast"])
    except Exception:
        d["aqi_forecast"] = []
    return d

def get_forecast() -> list:
    pred = get_latest_prediction()
    return pred.get("aqi_forecast", [])


# ═══════════════════════════════════════════════════════════════
#  FEATURE ENGINEERING
# ═══════════════════════════════════════════════════════════════

FEATURES = ["temp", "humidity", "smoke", "aqi", "co2", "motion", "fan_speed"]

def make_features(df: pd.DataFrame) -> pd.DataFrame:
    """Add rolling stats and rate-of-change features."""
    d = df[FEATURES].copy()

    # Rolling mean (last 5 readings ≈ 25 seconds)
    for col in ["temp", "smoke", "aqi"]:
        d[f"{col}_roll5"]  = d[col].rolling(5,  min_periods=1).mean()
        d[f"{col}_roll20"] = d[col].rolling(20, min_periods=1).mean()

    # Rate of change
    for col in ["temp", "smoke", "aqi"]:
        d[f"{col}_delta"] = d[col].diff().fillna(0)

    # Spike flag: value > 2 std above rolling mean
    for col in ["smoke", "temp"]:
        roll_mean = d[col].rolling(20, min_periods=1).mean()
        roll_std  = d[col].rolling(20, min_periods=1).std().fillna(1)
        d[f"{col}_spike"] = ((d[col] - roll_mean) > 2 * roll_std).astype(int)

    return d

def make_fire_labels(df: pd.DataFrame) -> pd.Series:
    """
    Rule-based label generation.
    Fire = 1 if any of the three danger conditions are met.
    The ML model learns the pattern between features and this label.
    """
    labels = (
        (df["smoke"] > FIRE_SMOKE_THRESH) |
        (df["temp"]  > FIRE_TEMP_THRESH)  |
        (df["aqi"]   > FIRE_AQI_THRESH)
    ).astype(int)
    return labels


# ═══════════════════════════════════════════════════════════════
#  MODEL 1  —  RandomForest Fire Risk Classifier
# ═══════════════════════════════════════════════════════════════

def train_fire_model(df: pd.DataFrame):
    """
    Trains a RandomForestClassifier to predict fire risk.
    Returns (model, scaler) ready for inference.
    """
    X = make_features(df)
    y = make_fire_labels(df)

    # Ensure we have both classes — if no fire events yet, synthesise a
    # few danger rows so the model knows what danger looks like
    if y.sum() == 0:
        print(f"{Y}[RF] No real fire events yet — adding synthetic danger rows for training{RST}")
        n = max(10, len(df) // 10)
        fake = pd.DataFrame({
            "temp":      np.random.uniform(40, 55, n),
            "humidity":  np.random.uniform(20, 50, n),
            "smoke":     np.random.uniform(230, 400, n),
            "aqi":       np.random.uniform(190, 300, n),
            "co2":       np.random.uniform(1500, 3000, n),
            "motion":    np.ones(n),
            "fan_speed": np.random.uniform(80, 100, n),
        })
        fake_X = make_features(fake)
        fake_y = pd.Series(np.ones(n, dtype=int))
        X = pd.concat([X, fake_X], ignore_index=True)
        y = pd.concat([y, fake_y], ignore_index=True)

    scaler = StandardScaler()
    Xs = scaler.fit_transform(X)

    X_train, X_test, y_train, y_test = train_test_split(
        Xs, y, test_size=0.2, random_state=42, stratify=y
    )

    model = RandomForestClassifier(
        n_estimators=100,
        max_depth=8,
        min_samples_leaf=2,
        class_weight="balanced",
        random_state=42,
        n_jobs=-1,
    )
    model.fit(X_train, y_train)

    # Print accuracy report
    y_pred = model.predict(X_test)
    print(f"\n{B}[RF] Fire Risk Model — Classification Report{RST}")
    print(classification_report(y_test, y_pred,
                                target_names=["Safe", "Fire Risk"],
                                zero_division=0))

    # Feature importance top 5
    feat_names = X.columns.tolist()
    importances = sorted(zip(feat_names, model.feature_importances_),
                         key=lambda x: x[1], reverse=True)[:5]
    print(f"{D}Top features: {', '.join(f'{n}({v:.2f})' for n,v in importances)}{RST}\n")

    return model, scaler

def predict_fire_risk(model, scaler, latest_row: pd.Series) -> float:
    """Returns fire risk as 0–100 float."""
    df_single = latest_row.to_frame().T.reset_index(drop=True)
    X = make_features(df_single)
    Xs = scaler.transform(X)
    prob = model.predict_proba(Xs)[0]
    # prob[1] = probability of class 1 (fire)
    return float(prob[1]) * 100


# ═══════════════════════════════════════════════════════════════
#  MODEL 2  —  IsolationForest Anomaly Detection
# ═══════════════════════════════════════════════════════════════

def train_anomaly_model(df: pd.DataFrame):
    """
    IsolationForest: unsupervised — no labels needed.
    Learns what "normal" looks like, flags deviations.
    """
    X = make_features(df)
    scaler = StandardScaler()
    Xs = scaler.fit_transform(X)

    model = IsolationForest(
        n_estimators=100,
        contamination=0.05,   # assume 5% of readings are anomalous
        random_state=42,
        n_jobs=-1,
    )
    model.fit(Xs)

    # Show how many rows flagged in training data
    preds = model.predict(Xs)
    n_anomalies = (preds == -1).sum()
    print(f"{B}[IF] Anomaly Model trained{RST} — {n_anomalies}/{len(df)} rows flagged ({n_anomalies/len(df)*100:.1f}%)")

    return model, scaler

def predict_anomaly(model, scaler, latest_row: pd.Series):
    """
    Returns (is_anomaly: int, score: float).
    score < 0 means anomaly; more negative = more unusual.
    """
    df_single = latest_row.to_frame().T.reset_index(drop=True)
    X = make_features(df_single)
    Xs = scaler.transform(X)
    pred  = model.predict(Xs)[0]           # 1 = normal, -1 = anomaly
    score = model.score_samples(Xs)[0]     # higher = more normal
    is_anomaly = 1 if pred == -1 else 0
    return is_anomaly, float(score)


# ═══════════════════════════════════════════════════════════════
#  MODEL 3  —  ARIMA AQI Forecaster
# ═══════════════════════════════════════════════════════════════

def train_and_forecast_aqi(df: pd.DataFrame, steps=10) -> list:
    """
    Fits ARIMA on the AQI time series and forecasts the next `steps` values.
    Each step ≈ 5 seconds (one reading interval).

    Falls back to a simple linear extrapolation if ARIMA fails
    (can happen with very short series or non-stationary data).
    """
    aqi_series = df["aqi"].astype(float).values

    # Need at least 20 points for ARIMA to be meaningful
    if len(aqi_series) < 20:
        # Linear extrapolation fallback
        last = float(aqi_series[-1])
        trend = float(np.diff(aqi_series[-5:]).mean()) if len(aqi_series) >= 5 else 0
        forecast = [max(0, round(last + trend * i, 1)) for i in range(1, steps + 1)]
        print(f"{Y}[ARIMA] Too few rows — using linear extrapolation fallback{RST}")
        return forecast

    try:
        from statsmodels.tsa.arima.model import ARIMA

        # Auto-select order with a simple grid (keep it fast)
        best_aic = np.inf
        best_order = (1, 1, 1)
        for p in range(3):
            for d in range(2):
                for q in range(3):
                    try:
                        m = ARIMA(aqi_series, order=(p, d, q)).fit()
                        if m.aic < best_aic:
                            best_aic   = m.aic
                            best_order = (p, d, q)
                    except Exception:
                        continue

        model = ARIMA(aqi_series, order=best_order).fit()
        raw   = model.forecast(steps=steps)
        forecast = [max(0, round(float(v), 1)) for v in raw]
        print(f"{G}[ARIMA] Order {best_order}  AIC={best_aic:.1f}  "
              f"Next 10 AQI: {[int(v) for v in forecast]}{RST}")
        return forecast

    except ImportError:
        print(f"{R}[ARIMA] statsmodels not installed — run: pip install statsmodels{RST}")
    except Exception as e:
        print(f"{Y}[ARIMA] failed ({e}) — using linear fallback{RST}")

    # Linear fallback
    last  = float(aqi_series[-1])
    trend = float(np.diff(aqi_series[-10:]).mean()) if len(aqi_series) >= 10 else 0
    trend = np.clip(trend, -10, 10)  # cap runaway trends
    return [max(0, round(last + trend * i, 1)) for i in range(1, steps + 1)]


# ═══════════════════════════════════════════════════════════════
#  MODEL PERSISTENCE
# ═══════════════════════════════════════════════════════════════

def save_models(fire_model, fire_scaler, anom_model, anom_scaler):
    os.makedirs(MODEL_DIR, exist_ok=True)
    joblib.dump(fire_model,  f"{MODEL_DIR}/fire_model.pkl")
    joblib.dump(fire_scaler, f"{MODEL_DIR}/fire_scaler.pkl")
    joblib.dump(anom_model,  f"{MODEL_DIR}/anom_model.pkl")
    joblib.dump(anom_scaler, f"{MODEL_DIR}/anom_scaler.pkl")
    print(f"{G}✓ Models saved to ./{MODEL_DIR}/{RST}")

def load_models():
    try:
        fire_model  = joblib.load(f"{MODEL_DIR}/fire_model.pkl")
        fire_scaler = joblib.load(f"{MODEL_DIR}/fire_scaler.pkl")
        anom_model  = joblib.load(f"{MODEL_DIR}/anom_model.pkl")
        anom_scaler = joblib.load(f"{MODEL_DIR}/anom_scaler.pkl")
        print(f"{G}✓ Models loaded from ./{MODEL_DIR}/{RST}")
        return fire_model, fire_scaler, anom_model, anom_scaler
    except FileNotFoundError:
        return None, None, None, None

def models_exist():
    return all(os.path.exists(f"{MODEL_DIR}/{f}") for f in [
        "fire_model.pkl", "fire_scaler.pkl",
        "anom_model.pkl", "anom_scaler.pkl"
    ])


# ═══════════════════════════════════════════════════════════════
#  FULL PIPELINE  —  train + predict cycle
# ═══════════════════════════════════════════════════════════════

def run_train_cycle(df: pd.DataFrame):
    """Train all models on df, save to disk, return them."""
    print(f"\n{B}{'='*48}{RST}")
    print(f"{B}  Training ML models on {len(df)} rows{RST}")
    print(f"{B}{'='*48}{RST}")

    fire_model,  fire_scaler = train_fire_model(df)
    anom_model,  anom_scaler = train_anomaly_model(df)
    save_models(fire_model, fire_scaler, anom_model, anom_scaler)
    return fire_model, fire_scaler, anom_model, anom_scaler

def run_predict_cycle(df, fire_model, fire_scaler, anom_model, anom_scaler):
    """Run inference on the latest row, write result to DB."""
    latest_row = df[FEATURES].iloc[-1]

    fire_risk             = predict_fire_risk(fire_model, fire_scaler, latest_row)
    is_anomaly, anom_score = predict_anomaly(anom_model, anom_scaler, latest_row)
    aqi_forecast          = train_and_forecast_aqi(df)

    save_prediction(fire_risk, is_anomaly, anom_score, aqi_forecast)

    ts = datetime.now().strftime("%H:%M:%S")
    risk_color = R if fire_risk > 60 else (Y if fire_risk > 30 else G)
    anom_color = R if is_anomaly else G
    print(
        f"[{ts}]  "
        f"Fire risk: {risk_color}{fire_risk:.1f}%{RST}  |  "
        f"Anomaly: {anom_color}{'YES' if is_anomaly else 'no'}{RST} "
        f"(score {anom_score:.3f})  |  "
        f"AQI next 5: {[int(v) for v in aqi_forecast[:5]]}"
    )
    return fire_risk, is_anomaly, anom_score, aqi_forecast


# ═══════════════════════════════════════════════════════════════
#  ENTRY POINTS
# ═══════════════════════════════════════════════════════════════

def cmd_train():
    """python ml_engine.py --train"""
    df = load_data(MIN_ROWS_TRAIN)
    if df.empty:
        print(f"{R}Not enough data yet.  Need {MIN_ROWS_TRAIN} rows in sensor_data.")
        print(f"Keep mqtt_logger.py running for a few minutes first.{RST}")
        return
    init_ml_table()
    run_train_cycle(df)
    print(f"\n{G}Training complete. Run with --live to start continuous predictions.{RST}")

def cmd_live():
    """python ml_engine.py --live  — trains once then predicts every 5s, retrains every 5 min."""
    init_ml_table()

    # Initial train
    df = load_data(MIN_ROWS_TRAIN)
    while df.empty:
        print(f"{Y}Waiting for {MIN_ROWS_TRAIN} rows in DB...{RST}")
        time.sleep(10)
        df = load_data(MIN_ROWS_TRAIN)

    fire_model, fire_scaler, anom_model, anom_scaler = (
        load_models() if models_exist()
        else run_train_cycle(df)
    )

    print(f"\n{G}Live prediction started. Press Ctrl+C to stop.{RST}\n")

    last_train = time.time()
    cycle = 0

    try:
        while True:
            df = load_data(1)
            if not df.empty:
                cycle += 1
                run_predict_cycle(df, fire_model, fire_scaler, anom_model, anom_scaler)

                # Re-train periodically as more data arrives
                if time.time() - last_train > RETRAIN_EVERY:
                    df_full = load_data(MIN_ROWS_TRAIN)
                    if not df_full.empty:
                        print(f"\n{C}[auto-retrain] {len(df_full)} rows available{RST}")
                        fire_model, fire_scaler, anom_model, anom_scaler = run_train_cycle(df_full)
                        last_train = time.time()

            time.sleep(PREDICT_EVERY)

    except KeyboardInterrupt:
        print(f"\n{Y}Live prediction stopped after {cycle} cycles.{RST}")

def cmd_status():
    """python ml_engine.py --status  — show latest prediction from DB."""
    pred = get_latest_prediction()
    if not pred:
        print(f"{Y}No predictions in DB yet.  Run --train then --live first.{RST}")
        return
    print(f"\n{B}Latest ML Prediction{RST}")
    print(f"  Timestamp   : {pred.get('timestamp')}")
    print(f"  Fire risk   : {pred.get('fire_risk_pct')}%")
    print(f"  Anomaly     : {'YES' if pred.get('anomaly') else 'no'} (score {pred.get('anomaly_score')})")
    fc = pred.get("aqi_forecast", [])
    print(f"  AQI forecast: {fc}")
    print(f"  Model ver   : {pred.get('model_version')}")


# ═══════════════════════════════════════════════════════════════
#  MAIN
# ═══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Smart Classroom ML Engine")
    parser.add_argument("--train",  action="store_true", help="Train models once")
    parser.add_argument("--live",   action="store_true", help="Continuous live prediction")
    parser.add_argument("--status", action="store_true", help="Show latest prediction")
    args = parser.parse_args()

    if args.train:
        cmd_train()
    elif args.live:
        cmd_live()
    elif args.status:
        cmd_status()
    else:
        print("Usage:")
        print("  python ml_engine.py --train    # train once")
        print("  python ml_engine.py --live     # continuous predictions")
        print("  python ml_engine.py --status   # show latest output")
