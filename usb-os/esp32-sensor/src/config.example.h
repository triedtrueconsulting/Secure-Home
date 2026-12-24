// Copy this file to config.h and fill it in. Git ignores the copy.
#pragma once

#define WIFI_NAME "farm-wifi"
#define WIFI_PASSWORD ""

// The netbook's address on the farm network. Reserve it in the router.
#define NETBOOK_IP "192.168.1.50"

// These two must match this sensor's entry in the netbook's settings.json.
#define SENSOR_ID "north-gate"
#define SENSOR_KEY "" // 64 hex digits, from: openssl rand -hex 32
