/*
 * ============================================================
 *  SMART CLASSROOM — ARDUINO UNO R4 WIFI SIMULATOR
 * ============================================================
 */

#include <WiFiS3.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>

/* ── USER CONFIG ─────────────────────────────────────────── */
const char* WIFI_SSID      = "Helping the poor is my passion";
const char* WIFI_PASSWORD  = "Hari@1385HSPT";

const char* MQTT_BROKER    = " 10.43.25.55";
const int   MQTT_PORT      = 1883;

const char* MQTT_CLIENT_ID = "UNO_R4_Classroom";
/* ─────────────────────────────────────────────────────────── */

/* ── MQTT TOPICS ─────────────────────────────────────────── */
#define TOPIC_DATA       "classroom/data"
#define TOPIC_ALERT      "classroom/alert"
#define TOPIC_STATUS     "classroom/status"

#define TOPIC_CMD_FAN    "classroom/command/fan"
#define TOPIC_CMD_LED    "classroom/command/led"
#define TOPIC_CMD_THRESH "classroom/command/threshold"
/* ─────────────────────────────────────────────────────────── */

int THRESH_SMOKE = 220;
int THRESH_AQI   = 150;

#define SEND_INTERVAL_MS    5000
#define STATUS_INTERVAL_MS  30000

WiFiClient wifiClient;
PubSubClient mqtt(wifiClient);

/* ── SENSOR STRUCT ───────────────────────────────────────── */
struct SensorData {
  float temp;
  float humidity;

  int aqi;
  int smoke;
  int co2_ppm;

  int motion;
  int fire;

  int fan_speed;
  int led_bright;
};

SensorData currentData;

/* ───────────────────────────────────────────────────────── */
SensorData readSensors() {

  SensorData d;

  static float baseTemp  = 26.0;
  static float baseHumid = 60.0;
  static int baseSmoke   = 80;

  static int driftDir = 1;
  static int driftCount = 0;

  driftCount++;

  if (driftCount % 20 == 0) {
    driftDir = -driftDir;
  }

  baseTemp  += driftDir * 0.1 + (random(-10, 10) / 100.0);
  baseHumid += driftDir * 0.2 + (random(-20, 20) / 100.0);
  baseSmoke += driftDir * 3 + random(-5, 5);

  baseTemp  = constrain(baseTemp, 20.0, 38.0);
  baseHumid = constrain(baseHumid, 30.0, 90.0);
  baseSmoke = constrain(baseSmoke, 40, 350);

  d.temp     = baseTemp + (random(-5, 5) / 10.0);
  d.humidity = baseHumid + (random(-10, 10) / 10.0);

  d.smoke = baseSmoke + random(-10, 10);

  d.aqi = map(d.smoke, 40, 350, 20, 300);
  d.aqi = constrain(d.aqi, 0, 500);

  d.co2_ppm = map(d.aqi, 0, 300, 400, 2500);

  d.motion = (random(100) < 70) ? 1 : 0;

  d.fire = (d.smoke > THRESH_SMOKE || d.temp > 45.0) ? 1 : 0;

  float fanDrive = (d.temp - 24.0) / (38.0 - 24.0) * 100.0;

  d.fan_speed = constrain((int)fanDrive, 0, 100);

  d.led_bright = d.motion ? 100 : 20;

  return d;
}

/* ───────────────────────────────────────────────────────── */
void publishData(SensorData& d) {

  StaticJsonDocument<192> doc;

  doc["temp"]       = String(d.temp, 1);
  doc["humidity"]   = String(d.humidity, 1);

  doc["aqi"]        = d.aqi;
  doc["smoke"]      = d.smoke;
  doc["co2"]        = d.co2_ppm;

  doc["motion"]     = d.motion;
  doc["fire"]       = d.fire;

  doc["fan_speed"]  = d.fan_speed;
  doc["led_bright"] = d.led_bright;

  doc["uptime_s"]   = millis() / 1000;

  char buf[192];

  serializeJson(doc, buf);

  bool ok = mqtt.publish(TOPIC_DATA, buf, true);

  Serial.print("[MQTT] Publish: ");

  if (ok) {
    Serial.println("SUCCESS");
  } else {
    Serial.println("FAILED");
  }

  Serial.println(buf);
}

/* ───────────────────────────────────────────────────────── */
void publishAlert(SensorData& d) {

  StaticJsonDocument<128> alert;

  if (d.fire) {

    alert["type"] = "FIRE";
    alert["level"] = "CRITICAL";
    alert["message"] = "Smoke/heat threshold exceeded";

    alert["smoke"] = d.smoke;
    alert["temp"] = String(d.temp, 1);

  } else if (d.aqi > THRESH_AQI) {

    alert["type"] = "AQI_HIGH";
    alert["level"] = "WARNING";
    alert["message"] = "Air quality unhealthy";

    alert["aqi"] = d.aqi;
  }

  char buf[128];

  serializeJson(alert, buf);

  mqtt.publish(TOPIC_ALERT, buf);

  Serial.println("[ALERT]");
  Serial.println(buf);
}

/* ───────────────────────────────────────────────────────── */
void publishStatus() {

  StaticJsonDocument<128> s;

  s["device"] = MQTT_CLIENT_ID;
  s["ip"] = WiFi.localIP().toString();

  s["rssi"] = WiFi.RSSI();
  s["uptime_s"] = millis() / 1000;

  s["sim_mode"] = true;

  char buf[128];

  serializeJson(s, buf);

  mqtt.publish(TOPIC_STATUS, buf);

  Serial.println("[STATUS]");
  Serial.println(buf);
}

/* ───────────────────────────────────────────────────────── */
void onMQTTMessage(char* topic, byte* payload, unsigned int len) {

  char msg[128] = {0};

  memcpy(msg, payload, min(len, (unsigned int)127));

  Serial.print("[CMD] Topic: ");
  Serial.println(topic);

  Serial.print("[CMD] Payload: ");
  Serial.println(msg);

  StaticJsonDocument<128> doc;

  if (deserializeJson(doc, msg)) {
    return;
  }

  if (strcmp(topic, TOPIC_CMD_FAN) == 0) {

    int spd = doc["speed"] | -1;

    if (spd >= 0) {

      currentData.fan_speed = constrain(spd, 0, 100);

      Serial.print("Fan Speed Set: ");
      Serial.println(currentData.fan_speed);
    }
  }

  else if (strcmp(topic, TOPIC_CMD_LED) == 0) {

    int bri = doc["brightness"] | -1;

    if (bri >= 0) {

      currentData.led_bright = constrain(bri, 0, 100);

      Serial.print("LED Brightness Set: ");
      Serial.println(currentData.led_bright);
    }
  }

  else if (strcmp(topic, TOPIC_CMD_THRESH) == 0) {

    if (doc.containsKey("smoke")) {
      THRESH_SMOKE = doc["smoke"];
    }

    if (doc.containsKey("aqi")) {
      THRESH_AQI = doc["aqi"];
    }

    Serial.print("Smoke Threshold: ");
    Serial.println(THRESH_SMOKE);

    Serial.print("AQI Threshold: ");
    Serial.println(THRESH_AQI);
  }
}

/* ───────────────────────────────────────────────────────── */
void connectWiFi() {

  Serial.print("Connecting to WiFi");

  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  int tries = 0;

  while (WiFi.status() != WL_CONNECTED && tries < 30) {

    delay(500);
    Serial.print(".");

    tries++;
  }

  if (WiFi.status() == WL_CONNECTED) {

    Serial.println();
    Serial.println("WiFi Connected");

    Serial.print("IP Address: ");
    Serial.println(WiFi.localIP());

  } else {

    Serial.println();
    Serial.println("WiFi Failed");

    while (1);
  }
}

/* ───────────────────────────────────────────────────────── */
void connectMQTT() {

  while (!mqtt.connected()) {

    Serial.println("Connecting to MQTT...");

    if (mqtt.connect(MQTT_CLIENT_ID)) {

      Serial.println("MQTT Connected");

      mqtt.subscribe(TOPIC_CMD_FAN);
      mqtt.subscribe(TOPIC_CMD_LED);
      mqtt.subscribe(TOPIC_CMD_THRESH);

      publishStatus();

    } else {

      Serial.print("MQTT Failed. rc=");
      Serial.println(mqtt.state());

      delay(3000);
    }
  }
}

/* ───────────────────────────────────────────────────────── */
void setup() {

  Serial.begin(115200);

  delay(1000);

  Serial.println("=================================");
  Serial.println(" SMART CLASSROOM - UNO R4 WIFI");
  Serial.println("=================================");

  randomSeed(analogRead(A0));

  connectWiFi();

  mqtt.setServer(MQTT_BROKER, MQTT_PORT);

  mqtt.setCallback(onMQTTMessage);

  mqtt.setBufferSize(256);

  connectMQTT();

  Serial.println("System Ready");
}

/* ───────────────────────────────────────────────────────── */
void loop() {

  if (!mqtt.connected()) {
    connectMQTT();
  }

  mqtt.loop();

  unsigned long now = millis();

  static unsigned long lastData = 0;

  if (now - lastData >= SEND_INTERVAL_MS) {

    lastData = now;

    currentData = readSensors();

    publishData(currentData);

    if (currentData.fire || currentData.aqi > THRESH_AQI) {
      publishAlert(currentData);
    }
  }

  static unsigned long lastStatus = 0;

  if (now - lastStatus >= STATUS_INTERVAL_MS) {

    lastStatus = now;

    publishStatus();
  }
}