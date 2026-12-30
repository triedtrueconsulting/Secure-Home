# Bluetooth sensor

Listens for Bluetooth devices near the netbook, and near any small sensors you add around the property. It learns what always stays put, ignores that, and reports what is new.

**Status: not yet tried on real Bluetooth hardware.** It has been tested on Ubuntu 24.04 with its real Bluetooth software, using virtual adapters and virtual devices. That can't show real range, or how a given phone or adapter behaves.

## What it does

- **First day: learning.** For 24 hours of listening, it notes which devices stay in one place, such as a TV or a pump controller. There are no unknown device alerts until this finishes. To start over, press **Learn what stays put again**.
- **Night: alerts.** An unknown device turns on the screen, plays the sound and sends a phone alert if you set one up. Night is 8 PM to 6 AM unless you change it in the Nearby tab.
- **Day: log only.** An unknown device that is still there when night starts then raises the alert.
- **Equipment.** You also get an alert, day or night, when equipment it has learned goes quiet for 30 minutes or seems to have moved, or when one of those sensors goes offline for 5 minutes. A dead battery looks the same as a theft.
- **Silent mode.** Stops phone alerts, sounds and pop-ups, for Wi-Fi as well. Everything is still logged.

## What it can't do

- **It can't point to a device.** One sensor gives no direction, so on the map only the distance from the middle means something. With several, the alert names the sensor that heard the device best.
- **Distance is a rough guess.** Near is likely within 15 ft, medium roughly 10 to 50 ft, and far roughly 30 ft or more. A pocket, a wall or a different phone changes them. The map shows them in feet with a wide range, based on a typical phone. A walk test, described below, replaces that with measurements from your site.
- **Range is short.** Expect tens of feet around each sensor, not the whole property. Cameras and gate alerts still do the main job.
- **It misses devices that aren't broadcasting.** That includes phones with Bluetooth off, and older "classic" Bluetooth devices, which only answer when asked. This sensor never asks.
- **It can't tell strangers' phones apart.** Phones keep changing their Bluetooth address. The sensor counts them and reports when there are more than usual. If some are usually nearby, one extra phone may be missed, and it can't say which signal is the new one. Enrolling your own and your workers' phones helps, because those are then left out of the count.

## Recognize your workers

Enroll only people who know and agree. There are two ways.

**Their phone.** Pairing once gives the netbook a key that recognizes that phone even when its address changes. It should work for most iPhones. Some Android phones don't list the netbook, or broadcast too rarely to be useful.

1. In the Nearby tab, under **Add a worker's phone**, enter the name and confirm they agree.
2. On the phone, open Bluetooth settings and tap **Secure-Home**. On some Samsung phones, first turn on "Show unsupported Bluetooth LE devices" in Developer options.
3. Check that the codes match on both screens.
4. When it says the phone is enrolled, they can remove Secure-Home from the phone's Bluetooth list. The key keeps working.

The sensor stops listening while you pair, for up to 3 minutes. This needs the netbook's own Bluetooth, or a USB adapter, to be version 4.0 or newer.

**A tag.** Use a small Bluetooth tag with a fixed address, such as a beacon key fob. Trackers like AirTags change their address and won't work.

1. Hold the tag beside the netbook.
2. In the Nearby tab, find the Bluetooth device marked **Near** in the list beside the map and choose it. Check the end of its address against the tag if one is printed there.
3. Press **Name this device**, enter the name, and confirm the person agrees.

While a tag is in range, up to two extra phones or watches there are treated as that worker's. With an enrolled phone it is one. A stranger's phone could hide behind that allowance. Set `private_per_worker` to 0 to turn it off.

**To remove someone,** press **Remove** beside their name. That deletes their key or tag, and their entries in the log, except ones saved with an incident.

## Walk test for distance

1. Measure spots at about 10, 30 and 60 ft from a sensor. More spots, farther out, are better.
2. In the Nearby tab, under **Distance walk test**, choose an enrolled phone or tag to carry, the sensor, and the distance.
3. Press **Start**. Walk to the spot within 30 seconds and stand still for 45 seconds.
4. Repeat for each spot, and for each sensor you want to measure.

After three spots, distances show as a range, such as "about 15 to 65 ft". The range is wide on purpose, because phones and pockets differ. Measure again if you move the sensor.

## Privacy

- It only listens to what devices broadcast. It never connects, pairs or asks for more.
- From a broadcast it reads the address, the signal strength, the type of device, such as a watch or a tracker tag, and which company's it is. It skips the name, which often is a person's. The type and the company are only shown while the device is in range, and never logged.
- The log never holds the address of an unknown device, so it can't show whether the same device came before.
- Changing addresses are never linked to each other, except for phones whose owners agreed and paired.
- Workers' phone keys are in `/var/lib/secure-home-bluetooth/keys.json`, which only the sensor and the administrator can read. The disk isn't encrypted, so someone who steals the netbook could get them. A key lets its holder recognize that phone nearby. It doesn't give access to the phone.
- Entries are deleted after 7 days, unless you save one with a reported incident.
- Place sensors well inside your land. If one hears a public road or a neighbor, give it a stricter `min_rssi`, such as -75.

## Settings

These go in `/etc/secure-home/settings.json`. Leave out anything you don't want to change, then run `sudo systemctl restart secure-home-bluetooth`.

```json
{
  "night": {"from": "20:00", "to": "06:00"},
  "alerts": {"ntfy_url": ""},
  "bluetooth": {
    "zone": "Netbook",
    "keep_days": 7,
    "learn_hours": 24,
    "min_rssi": -88,
    "day_alerts": false,
    "private_per_worker": 2,
    "frigate_url": "http://127.0.0.1:5000",
    "sensors": [
      {"id": "north-gate", "zone": "North gate", "key": "64 hex digits", "min_rssi": -80}
    ]
  }
}
```

**Phone alerts** use [ntfy](https://ntfy.sh). Install its app, subscribe to a topic with a long, hard to guess name, and put `https://ntfy.sh/your-topic-name` in `ntfy_url`. Anyone who knows the name can read the alerts, which include the place name but no names of people or addresses.

**Camera events.** Each unknown entry shows the Frigate camera event closest in time, within 2 minutes. Clips from the Tapo bridge arrive late under the playback time, so they can be matched wrongly.

## Add a sensor at a gate or building

You need an ESP32 board with Bluetooth, such as an ESP32-DevKitC. The ESP32-S2 has no Bluetooth. It needs steady USB power, a weatherproof box, and 2.4 GHz Wi-Fi where it is mounted.

1. Install [PlatformIO](https://platformio.org/install) on a computer and open `usb-os/esp32-sensor`.
2. Copy `src/config.example.h` to `src/config.h`. Fill in the Wi-Fi, the netbook's address, a short id, and a key from `openssl rand -hex 32`. Use a different key for each sensor.
3. Plug in the board and run `pio run -t upload`.
4. Add the same id and key to `sensors` in the netbook's settings, with a zone name, and restart the service.
5. The zone shows as online in the Nearby tab within a minute. Press **Learn what stays put again** so it learns the new spot.

Each sensor signs what it sends, so nobody can fake one without its key. The addresses it hears are not encrypted beyond your Wi-Fi password.

## If the netbook's Bluetooth is too old

This needs Bluetooth 4.0 or newer. If the Nearby tab says the netbook is too old, plug in a USB Bluetooth adapter. The small sensors work either way.

## Power use

The adapter filters out repeats, so the processor wakes about once per device every 5 seconds. The radio listens half of the time. To save more, lower `duty`, for example to 0.25. Short visits are then easier to miss.
