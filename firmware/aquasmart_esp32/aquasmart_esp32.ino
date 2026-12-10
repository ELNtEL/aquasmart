/*
 * AquaSmart ESP32 firmware
 * - Reads distance from A02YYUW / SEN0311 waterproof ultrasonic sensor (UART, 9600 baud)
 * - Reads a water-presence probe in the tray under the tank (digital pin)
 * - Publishes JSON over WiFi to Mosquitto every PUBLISH_INTERVAL_MS:
 *     topic   aquasmart/<TENANT_ID>/telemetry
 *     payload {"key":"<TENANT_KEY>","distance_cm":42.7,"wet":0,"rssi":-61}
 *
 * TENANT_ID / TENANT_KEY come from the noyau: when your company subscribes to
 * AquaSmart in the noyau catalogue, the agent receives them. Log in to the
 * AquaSmart dashboard with the key and copy both values from the "Mon ESP32" card.
 * The agent drops any message whose key does not match the tenant.
 *
 * Libraries (Arduino Library Manager): PubSubClient (Nick O'Leary)
 * Board: "ESP32 Dev Module"
 *
 * Wiring:
 *   A02YYUW  red -> 5V, black -> GND, TX (yellow) -> GPIO16 (ESP RX2), RX (white) -> GPIO17 (ESP TX2)
 *            (leave RX unconnected or tied high for "processed" output mode, default)
 *   Water probe (e.g. rain/water sensor module DO pin) -> GPIO27, VCC -> 3.3V, GND -> GND
 *            Most modules pull DO LOW when wet; set WET_ACTIVE_LOW accordingly.
 */

#include <WiFi.h>
#include <PubSubClient.h>

// ---------- EDIT THESE ----------
const char* WIFI_SSID     = "YOUR_WIFI";
const char* WIFI_PASSWORD = "YOUR_PASSWORD";
const char* MQTT_HOST     = "192.168.1.10";   // IP of the PC running Mosquitto
const uint16_t MQTT_PORT  = 1883;
const char* TENANT_ID     = "PASTE_TENANT_ID";   // company ID from the noyau
const char* TENANT_KEY    = "PASTE_TENANT_KEY";  // tak_... key from the noyau
const unsigned long PUBLISH_INTERVAL_MS = 5000;
// --------------------------------

const int US_RX_PIN = 16;      // ESP32 receives sensor TX here
const int US_TX_PIN = 17;
const int WET_PIN = 27;
const bool WET_ACTIVE_LOW = true;

HardwareSerial US(2);
WiFiClient wifiClient;
PubSubClient mqtt(wifiClient);
char topic[128];
float lastDistanceCm = -1;

// A02YYUW frame: 0xFF, DATA_H, DATA_L, SUM  (distance in mm)
bool readUltrasonic(float &cm) {
  unsigned long start = millis();
  uint8_t buf[4];
  while (millis() - start < 300) {
    if (US.available() && US.read() == 0xFF) {
      buf[0] = 0xFF;
      if (US.readBytes(buf + 1, 3) != 3) return false;
      uint8_t sum = (buf[0] + buf[1] + buf[2]) & 0xFF;
      if (sum != buf[3]) continue;                 // bad checksum, keep looking
      int mm = (buf[1] << 8) | buf[2];
      if (mm < 30) return false;                   // below blind zone = invalid
      cm = mm / 10.0;
      return true;
    }
  }
  return false;
}

// Median of 5 readings to remove spikes from ripples
bool readDistanceMedian(float &cm) {
  float v[5]; int n = 0;
  for (int i = 0; i < 5; i++) {
    while (US.available()) US.read();              // flush old frames
    float d;
    if (readUltrasonic(d)) v[n++] = d;
    delay(110);
  }
  if (n == 0) return false;
  for (int i = 0; i < n; i++)
    for (int j = i + 1; j < n; j++)
      if (v[j] < v[i]) { float t = v[i]; v[i] = v[j]; v[j] = t; }
  cm = v[n / 2];
  return true;
}

int readWet() {
  int raw = digitalRead(WET_PIN);
  return WET_ACTIVE_LOW ? (raw == LOW) : (raw == HIGH);
}

void connectWifi() {
  if (WiFi.status() == WL_CONNECTED) return;
  Serial.printf("WiFi: connecting to %s", WIFI_SSID);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  while (WiFi.status() != WL_CONNECTED) { delay(500); Serial.print("."); }
  Serial.printf("\nWiFi OK, IP %s\n", WiFi.localIP().toString().c_str());
}

void connectMqtt() {
  while (!mqtt.connected()) {
    String id = String("aquasmart-") + String(TENANT_ID).substring(0, 8) + "-" + String((uint32_t)ESP.getEfuseMac(), HEX);
    Serial.printf("MQTT: connecting to %s:%u ... ", MQTT_HOST, MQTT_PORT);
    if (mqtt.connect(id.c_str())) {
      Serial.println("OK");
    } else {
      Serial.printf("failed (%d), retry in 3 s\n", mqtt.state());
      delay(3000);
    }
  }
}

void setup() {
  Serial.begin(115200);
  US.begin(9600, SERIAL_8N1, US_RX_PIN, US_TX_PIN);
  pinMode(WET_PIN, INPUT_PULLUP);
  snprintf(topic, sizeof(topic), "aquasmart/%s/telemetry", TENANT_ID);
  connectWifi();
  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setBufferSize(512);                       // topic + key are longer than the 256 B default
}

unsigned long lastPublish = 0;

void loop() {
  connectWifi();
  connectMqtt();
  mqtt.loop();

  if (millis() - lastPublish >= PUBLISH_INTERVAL_MS) {
    lastPublish = millis();
    float cm;
    if (readDistanceMedian(cm)) {
      lastDistanceCm = cm;
    } else {
      Serial.println("Ultrasonic: no valid reading");
      if (lastDistanceCm < 0) return;              // nothing to send yet
    }
    int wet = readWet();
    char payload[192];
    snprintf(payload, sizeof(payload), "{\"key\":\"%s\",\"distance_cm\":%.1f,\"wet\":%d,\"rssi\":%d}",
             TENANT_KEY, lastDistanceCm, wet, WiFi.RSSI());
    bool ok = mqtt.publish(topic, payload);
    Serial.printf("%s %s -> %s\n", ok ? "PUB" : "FAIL", topic, payload);
  }
}
