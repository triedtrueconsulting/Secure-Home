// A small Bluetooth sensor for Secure-Home.
//
// It listens passively for Bluetooth LE broadcasts and, every five seconds,
// sends the netbook one signed packet with each address and signal strength.
// It never asks devices for more, connects to them, or stores what it heard.
// The packet layout is described in secure_home/bluetooth_remote.py.

#include <Arduino.h>
#include <NimBLEDevice.h>
#include <Preferences.h>
#include <WiFi.h>
#include <WiFiUdp.h>
#include <mbedtls/md.h>

#include "config.h"

static const uint16_t PORT = 8767;
static const uint32_t WINDOW_MS = 5000;
static const size_t MAX_DEVICES = 150; // keeps the packet under one frame
static const size_t RECORD = 8;
static const size_t SIGNATURE = 32;
static const size_t ID_LENGTH = sizeof(SENSOR_ID) - 1;
static const size_t HEADER = 4 + 1 + ID_LENGTH + 8;

static_assert(ID_LENGTH > 0 && ID_LENGTH <= 32, "SENSOR_ID must be 1 to 32 letters");
static_assert(sizeof(SENSOR_KEY) - 1 == 64, "SENSOR_KEY must be 64 hex digits");

static uint8_t packet[HEADER + 1 + MAX_DEVICES * RECORD + SIGNATURE];
static uint8_t key[32];
static uint64_t counter;
static WiFiUDP udp;
static portMUX_TYPE lock = portMUX_INITIALIZER_UNLOCKED;
static uint8_t records[MAX_DEVICES * RECORD];
static size_t recordCount = 0;

class Heard : public NimBLEScanCallbacks {
  void onDiscovered(const NimBLEAdvertisedDevice *device) override {
    const ble_addr_t *address = device->getAddress().getBase();
    uint8_t record[RECORD];
    record[0] = address->type;
    memcpy(record + 1, address->val, 6);
    record[7] = static_cast<uint8_t>(device->getRSSI());
    portENTER_CRITICAL(&lock);
    if (recordCount < MAX_DEVICES) {
      memcpy(records + recordCount * RECORD, record, RECORD);
      recordCount++;
    }
    portEXIT_CRITICAL(&lock);
  }
};

static Heard heard;

static uint8_t hexDigit(char c) {
  if (c >= '0' && c <= '9')
    return c - '0';
  return (c | 0x20) - 'a' + 10;
}

static void sendPacket() {
  size_t position = 0;
  memcpy(packet, "SHB1", 4);
  position += 4;
  packet[position++] = ID_LENGTH;
  memcpy(packet + position, SENSOR_ID, ID_LENGTH);
  position += ID_LENGTH;
  counter++;
  for (int shift = 56; shift >= 0; shift -= 8)
    packet[position++] = counter >> shift;

  portENTER_CRITICAL(&lock);
  size_t count = recordCount;
  packet[position++] = count;
  memcpy(packet + position, records, count * RECORD);
  recordCount = 0;
  portEXIT_CRITICAL(&lock);
  position += count * RECORD;

  mbedtls_md_hmac(mbedtls_md_info_from_type(MBEDTLS_MD_SHA256), key, sizeof(key),
                  packet, position, packet + position);
  position += SIGNATURE;

  if (WiFi.status() != WL_CONNECTED)
    return;
  if (udp.beginPacket(NETBOOK_IP, PORT)) {
    udp.write(packet, position);
    udp.endPacket();
  }
}

void setup() {
  Serial.begin(115200);
  setCpuFrequencyMhz(80); // the lowest speed that keeps Wi-Fi and Bluetooth on

  for (size_t i = 0; i < sizeof(key); i++)
    key[i] = hexDigit(SENSOR_KEY[i * 2]) << 4 | hexDigit(SENSOR_KEY[i * 2 + 1]);

  // Counting restarts keeps the packet counter rising after a power cut, so
  // the netbook can refuse packets that someone recorded and played back.
  Preferences saved;
  saved.begin("sensor", false);
  uint32_t starts = saved.getUInt("starts", 0) + 1;
  saved.putUInt("starts", starts);
  saved.end();
  counter = static_cast<uint64_t>(starts) << 32;

  WiFi.mode(WIFI_STA);
  WiFi.setSleep(true); // saves power, and Bluetooth needs it to share the radio
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_NAME, WIFI_PASSWORD);

  NimBLEDevice::init("");
  NimBLEScan *scan = NimBLEDevice::getScan();
  scan->setScanCallbacks(&heard, false);
  scan->setActiveScan(false);
  scan->setInterval(100);
  scan->setWindow(50);
  scan->setMaxResults(0);
}

void loop() {
  // Restarting the scan clears its list of devices already reported.
  if (!NimBLEDevice::getScan()->start(WINDOW_MS, false, true))
    Serial.println("Scan did not start");
  delay(WINDOW_MS + 50);
  sendPacket();
  Serial.printf("Wi-Fi %s\n", WiFi.status() == WL_CONNECTED ? "connected" : "not connected");
}
