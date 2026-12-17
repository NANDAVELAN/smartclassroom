# Smart Classroom Monitoring

Monitors a classroom over MQTT, stores every reading in SQLite, and shows live values, fire risk, anomalies and an air quality forecast on a Streamlit dashboard.

**The sensor data is simulated.** An Arduino UNO R4 WiFi generates realistic readings and publishes them, so the whole pipeline runs without sensors.

## Architecture

```mermaid
flowchart LR
    A[Arduino UNO R4 WiFi<br/>simulated sensors] -->|MQTT every 5 s| B[Mosquitto broker]
    B --> C[mqtt_logger.py]
    C --> D[(SQLite<br/>classroom.db)]
    D --> E[ml_engine.py]
    E -->|predictions| D
    D --> F[Streamlit dashboard]
    F -->|fan, LED, thresholds| B
    B -->|commands| A
```

## Features

- Temperature, humidity, AQI, smoke, CO2, occupancy, fan speed and LED brightness, published as JSON.
- Alerts when smoke, temperature or AQI crosses a threshold.
- Fan, LED and threshold commands sent from the dashboard to the board.

| Model | Purpose |
|---|---|
| Random forest | Fire risk score, 0 to 100% |
| Isolation forest | Flags unusual readings, no labels needed |
| ARIMA | Forecasts the next 10 AQI values, about 50 seconds ahead |

## Run it

You need Python 3.11 and an MQTT broker such as Mosquitto on port 1883.

```bash
python -m venv venv
venv\Scripts\activate          # Linux or macOS: source venv/bin/activate
pip install -r requirements.txt
```

1. In `esp32_simulator/esp32_simulator.ino`, set your Wi-Fi name, Wi-Fi password and broker IP address. Flash the board. Do not commit those values.
2. Run each command in its own terminal:

```bash
python mqtt_logger.py          # stores incoming readings
python ml_engine.py --live     # predicts every 5 s, retrains every 5 min
streamlit run dashboard.py     # opens the dashboard
```

The models need at least 30 stored readings to train.

## MQTT topics

| Topic | Direction | Content |
|---|---|---|
| `classroom/data` | board to server | Sensor readings, every 5 s |
| `classroom/alert` | board to server | Fire or AQI alert |
| `classroom/status` | board to server | Heartbeat, every 30 s |
| `classroom/command/fan` | server to board | `{"speed": 0-100}` |
| `classroom/command/led` | server to board | `{"brightness": 0-100}` |
| `classroom/command/threshold` | server to board | `{"smoke": n, "aqi": n}` |

## Files

| File | Role |
|---|---|
| `esp32_simulator/` | Arduino UNO R4 WiFi sketch (the folder name is from an earlier ESP32 version) |
| `mqtt_logger.py` | Subscribes to MQTT and writes to SQLite |
| `ml_engine.py` | Trains the models and writes predictions |
| `dashboard.py`, `dashboard_ml.py` | Dashboard and its ML panel |
| `db_inspect.py` | Looks inside the database |

## Limitations

- The fire labels come from fixed thresholds, not real fires. The model learns those rules, so its accuracy says nothing about real fire detection.
- The next simulated reading overwrites a manual fan or LED command within about 5 seconds.
- MQTT has no authentication or encryption. Use it only on a trusted network.
