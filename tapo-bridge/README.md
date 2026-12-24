# Tapo bridge

Gets video from Tapo battery and solar cameras (such as the C425) into Frigate, so Frigate can look for people, faces, vehicles and plates in it.

These cameras have no RTSP feed. They sleep, wake on motion, and save a clip to their microSD card. The bridge collects those clips over your own network and plays them to Frigate as if they came from an ordinary camera.

**Status: not yet tried on a real camera.** It has been tested with sample video only. Start with one camera.

## What to expect

- **It is not live.** The clip reaches Frigate minutes after the event. See [Motion alerts](#motion-alerts) for a faster warning.
- **Frigate shows the time of playback.** The real time is printed in the bottom right of the picture, and listed in `playback.jsonl`. There, `clock_error` is how many seconds were added to the camera's own time.
- **Only motion the camera noticed is available.** If the camera did not record it, Frigate cannot see it.
- **Plates are readable only up close.** The lens is very wide. Expect about 15 feet or less, and test at night. This is an estimate from the lens angle, not a measurement.
- **Logging in to the camera uses battery.** One C425 owner [measured](https://github.com/JurajNyiri/HomeAssistant-Tapo-Control/issues/1403) that checking every minute cut a charge from about 25 days to under 2. The bridge logs in as rarely as it can, as described below.

## How it decides when to check

A sleeping camera answers one kind of network message without waking up. The bridge sends it every 10 seconds to see whether the camera is asleep. A camera that wakes by itself has noticed motion.

- **After motion:** the bridge waits for the camera to go back to sleep, then collects the clip about 75 seconds later. It leaves at least 10 minutes between checks.
- **When quiet:** it checks once an hour in case it missed something.
- **If watching doesn't work on your camera:** it falls back to a check every 10 minutes, slowing to every 30 when quiet. Frigate can then see an event up to about 35 minutes late.

This was [worked out by the owner of a C460](https://github.com/JurajNyiri/HomeAssistant-Tapo-Control/issues/1503). Whether a C425 does the same, and how much battery the question itself uses, is not known yet. Watch the battery level for the first week. `watch_seconds: 0` turns it off.

## Motion alerts

Set `frigate_url: http://frigate:5000` in `config.yml` and the bridge creates an alert in Frigate within about 10 seconds of the camera waking up. To get it on your phone, turn on [Frigate's notifications](https://docs.frigate.video/configuration/notifications).

At that point nobody has looked at the picture. The alert means "something moved", which can be cattle or wind, and it has no useful image. Frigate checks for people and vehicles once the clip arrives. Opening the camera in the Tapo app also wakes it and causes an alert.

## Camera settings and health

Each time the bridge has a camera awake for a check, it also reads the camera's settings and condition. This is one extra message, so it causes no extra wake-ups. Because quiet cameras are checked about once an hour, the values can be that old.

- **Settings:** add `settings` to a camera in `config.yml` to choose motion, person and vehicle detection, motion sensitivity, night vision, privacy mode and clip length. See `config.example.yml`. Restart the bridge after a change. It writes only what differs, at the next check.
- **Health:** the status page (see [below](#if-something-is-wrong)) shows Wi-Fi signal, microSD card state and clock error. It warns when privacy mode is on, motion detection is off, the card has a problem or the clock is wrong, because the camera would then miss or misdate an event.

Picture resolution can't be changed here, because the camera library has no command for it.

## Live view

Live view wakes the camera, so it only runs while you watch. To protect the battery, a view ends after 2 minutes, each camera allows 10 minutes an hour, and it is off below `min_battery`. Clips are not collected while you watch.

1. The bridge has no password, so make it reachable only from the computer it runs on. Add this under `tapo-bridge:` in `docker-compose.yml`, then run `docker compose up -d`:

   ```yaml
       ports:
         - "127.0.0.1:8710:8710"
   ```

2. On that computer, open `http://localhost:8710/live/barn.ts` in VLC.

**Do not add the live address to Frigate or go2rtc.** Frigate's dashboard opens every stream it knows about when the page loads, which would wake the cameras each time.

## What still needs the Tapo app


- Adding the camera to your account and Wi-Fi, and turning on the two settings in step 1 below.
- Firmware updates. Turn on automatic updates if your camera offers it, and check the bridge after each one.

After that, the bridge doesn't need the app. Keep the app's alerts on until you have seen the bridge's alerts work reliably on your farm.

## Set up

You need Frigate running in Docker, and the camera on the same network with a microSD card in it. Clips saved only to a Tapo hub or the cloud are not supported.

1. In the Tapo app, turn on recording to the microSD card. Then turn on **Me > Third-Party Services > Third-Party Compatibility**, which lets other software log in to the camera. TP-Link [warns](https://www.tp-link.com/en/support/faq/4416) that this can lower its security protections, so use a strong, unique password for the Tapo account.
2. In your router, reserve an IP address for the camera.
3. In this folder, copy `config.example.yml` to `config.yml` and `.env.example` to `.env`. Fill in the camera address, your Tapo account password and your time zone. Git ignores both copies.
4. Create the shared network, connect Frigate to it, and start the bridge. Replace `frigate` at the end of the second line if your container has another name.

   ```sh
   docker network create frigate
   docker network connect frigate frigate
   docker compose up -d --build
   ```

   To keep the connection when Frigate is recreated, also add the `frigate` network to Frigate's own compose file.

5. Add the camera to Frigate's configuration:

   ```yaml
   go2rtc:
     streams:
       barn: http://tapo-bridge:8710/barn.ts

   cameras:
     barn:
       ffmpeg:
         inputs:
           - path: rtsp://127.0.0.1:8554/barn
             input_args: preset-rtsp-restream
             roles: [detect, record]
       detect:
         enabled: true
         width: 2560
         height: 1440
         fps: 5
       objects:
         track: [person, car, truck]
       motion:
         mask:
           recorded_time:
             friendly_name: Recorded time
             coordinates: "0.6,0.94,1,0.94,1,1,0.6,1"
       record:
         enabled: true
         continuous:
           days: 0 # otherwise it stores hours of gray picture
   ```

6. Walk past the camera, wait for the next check, and look for the clip in Frigate. A plain gray picture between clips is normal.

## Without internet

The bridge, the camera's login and its microSD recording are all local, and TP-Link forum staff say [recording continues without internet](https://community.tp-link.com/en/smart-home/forum/topic/539338). This has not been tried on a C425.

- **First setup needs internet**, and so do firmware updates.
- **The clock can drift**, because the cameras set it from the internet. The bridge corrects clip times when it can. It is better to run a time server on the camera network and [redirect the cameras' time requests to it](https://peyloride.com/posts/fixing-tapo-cameras-time-without-internet-access-openwrt-setup/).
- **Tapo app alerts stop.** Use the bridge's [motion alerts](#motion-alerts).
- **Refuse blocked traffic instead of dropping it** (`REJECT`, not `DROP`). [One owner](https://community.tp-link.com/en/smart-home/forum/topic/734360) had late and missing recordings otherwise.

## If something is wrong

`docker compose logs tapo-bridge` says what happened at each check. For the battery level and waiting clips:

```sh
docker compose exec tapo-bridge python -c "import urllib.request as r; print(r.urlopen('http://localhost:8710/status').read().decode())"
```

- **Login fails:** check the password, then the Third-Party Compatibility setting from step 1. The bridge waits longer after each failure because repeated bad logins lock the camera.
- **Checks fail now and then:** connect only one program to each camera. Don't run this bridge and the Home Assistant Tapo integration on the same one.
- **Live view gives an error:** 503 means the camera is busy, or a battery limit was reached. 502 means the camera did not answer.
- **The camera answers but won't wake up:** the log says so. One owner found that a sleeping camera ignores logins that come from its own router's address. If this computer also provides the cameras' Wi-Fi, give it a second address on that network and hand out the other one as the router.
- **The camera's clock is wrong:** see [Without internet](#without-internet).
- **Clips are missing or late:** check that `TZ` in `.env` matches the camera's time zone.
- **The bridge says the camera is in use:** close the live view in the Tapo app.

## Notes

- Clips are copied, not moved. The originals stay on the camera's card.
- Played clips are deleted after `retain_days`, or sooner when the copies reach `max_gb`. Export anything you need as evidence from Frigate or the camera before then.
- If Frigate is off, clips wait and play when it returns. Waiting clips are never deleted. If they fill `max_gb`, newer ones stay on the camera's card until there is room.
- Clips from different cameras play one after another, so three cameras that notice the same event don't overload a small computer. The last one reaches Frigate a few minutes later. Motion alerts are not delayed. On a stronger computer, raise `clips_at_once`.
- Each camera uses about a tenth of a CPU core between clips at full resolution, and more while a clip plays. If you don't need plates, setting `width: 1280` and `height: 720` lowers the work for the bridge and Frigate. Use the same size in Frigate's `detect` settings.
- The video has no password. Do not publish port 8710 to your network.
- Camera access uses [pytapo](https://github.com/JurajNyiri/pytapo), which is unofficial. A Tapo firmware update can break it. Which settings to read, and how firmwares differ, was learned from [Tapo Control](https://github.com/JurajNyiri/HomeAssistant-Tapo-Control) by the same author. None of its code is included.

## Tests

With ffmpeg installed:

```sh
pip install -r requirements.txt
python -m unittest discover
```
