# Tapo bridge

Gets video from Tapo battery and solar cameras (such as the C410 and C425) into Frigate, so Frigate can look for people, faces, vehicles and plates in it.

These cameras have no RTSP feed. They sleep, and wake up on motion. When one wakes up, the bridge opens its live video over your own network, records it, and shows it to Frigate at the same time, as if it came from an ordinary camera. A microSD card in the camera is optional.

**Status: not yet tried on a real camera.** It has been tested with sample video only. Start with one camera.

## What to expect

- **The first seconds are missing without a card.** Expect about 3 to 6 seconds: noticing takes up to about 3, then the camera has to wake up and sign in. This is an estimate until it has been tried on a real camera.
- **Frigate is a few seconds behind.** If several cameras notice something at once, Frigate sees the first one as it happens and the others afterwards, one at a time. All are recorded at the same time.
- **Frigate shows the time of playback.** The real time is printed in the bottom right of the picture, and listed in `playback.jsonl`. There, `clock_error` is how many seconds were added to the camera's own time.
- **Only motion the camera noticed is available.** If the camera did not wake up, Frigate cannot see it.
- **Plates are readable only up close.** The lens is very wide. Expect about 15 feet or less, and test at night. This is an estimate from the lens angle, not a measurement.
- **Logging in to the camera uses battery.** One C425 owner [measured](https://github.com/JurajNyiri/HomeAssistant-Tapo-Control/issues/1403) that checking every minute cut a charge from about 25 days to under 2. The bridge logs in as rarely as it can, as described below.

## How it notices motion

A sleeping camera answers one kind of network message without waking up. The bridge uses it to see whether the camera is asleep. A camera that wakes by itself has noticed motion.

Only a connection to the camera's control port (443) wakes it. The video port (8800) does not answer while it sleeps. So the bridge signs in again before every live video, and tries for about half a minute if the camera is slow or behind a weak Wi-Fi extender.

If your camera does not answer in its sleep, the bridge asks every second and takes the first answer as a sign that it woke up.

## Is the camera online?

`/status` says so as `online`, with `silent_minutes` since it was last heard from. One that answers in its sleep is never woken for this. Only after two minutes of silence does the bridge try a connection that wakes it, then after 1, 5, 10, 20 and 30 minutes. Two in a row that fail mean offline. A camera that comes back is noticed within seconds, and the bridge goes on by itself. `video_problem` and `video_failures` tell why live video did not start.

- **When this computer makes the cameras' Wi-Fi network,** the bridge listens for the camera's own traffic every second, which costs the camera nothing. It sends the question only when the camera has sent something, and otherwise every 30 seconds. This needs no setting, but it does not work from inside Docker.
- **On any other network,** it sends the question every 3 seconds. Set `watch_seconds` higher if the battery drops too fast.
- **If the camera doesn't answer the question,** a burst of traffic after a quiet minute counts as motion. That only works on this computer's own Wi-Fi. Without that and without a card, the bridge has no way to notice motion.

The question was [worked out by the owner of a C460](https://github.com/JurajNyiri/HomeAssistant-Tapo-Control/issues/1503). Whether a C410 or C425 answers it, and how much battery that uses, is not known yet. Watch the battery level for the first week. `watch_seconds: 0` turns noticing off, and with it recording from live video.

## Recording

- **Length:** 30 seconds. Change it with `record_seconds`, up to 120. If the camera is still awake 20 seconds later, or wakes up again, another recording starts.
- **Animals:** after three recordings within an hour, further ones last 15 seconds. The camera still records every time it wakes up, so a person who comes after a herd is not missed. Only at 50% battery or less, it also leaves up to a minute between those short recordings.
- **Battery:** nothing is recorded below `min_battery` (5%). Lithium batteries give less in the cold, so in freezing weather a camera can switch off before it gets there. From [Tapo's own figures](https://www.tapo.com/uk/product/smart-camera/tapo-c425/) (300 days at 230 seconds a day), a full charge of a C425 is roughly 16 to 19 hours of video, so 30 seconds is about 0.05%. For the C410, [their figures](https://www.tp-link.com/uk/products/details/tapo-c410.html) (180 days at 250 seconds a day) come to about 12.5 hours, or 0.07%. If animals woke the camera without a break for ten hours, that could use roughly a quarter of a charge in a night (an estimate). The solar panel comes on top of that.
- **Sound** is not recorded.

### Lower quality to save battery

Add `quality` to a camera in `config.yml`:

- `full` (default): the best picture.
- `auto`: the camera's smaller live picture while the battery is at 50% or less, and the best one otherwise.
- `low`: always the smaller picture.

TP-Link [recommends a lower resolution](https://www.tp-link.com/uk/support/faq/3598) for a longer battery life, but gives no numbers, and how much this saves has not been measured. Faces and plates can't be expected to be readable in the smaller picture, and people far away are easier to miss. `recording` on the status page shows the picture size and megabytes per minute of the last recording. If a camera doesn't send the smaller picture, the bridge records in full quality instead, says so in the warnings, and tries again a day later.

Clips from a microSD card keep the camera's own quality. Shorter recordings (`record_seconds`) save battery too, without a worse picture.

### With a microSD card

The bridge finds the card by itself, within about an hour of the next recording or 12 hours at most. Restart it to look right away. It then compares the camera's clips with what it recorded, and copies only what is missing: the first seconds, and any gap from lost Wi-Fi. Nothing is saved twice.

It does this about 75 seconds after the camera goes back to sleep, and at most every 10 minutes. When it is quiet, it checks after an hour, then after two, then every four, as long as these checks find nothing new. If noticing motion doesn't work on your camera, it checks every 10 to 30 minutes instead, and events reach Frigate up to about 35 minutes late.

## Motion alerts

Set `frigate_url: http://frigate:5000` in `config.yml` and the bridge creates an alert in Frigate within about 5 seconds of the camera waking up. To get it on your phone, turn on [Frigate's notifications](https://docs.frigate.video/configuration/notifications).

At that point nobody has looked at the picture. The alert means "something moved", which can be cattle or wind, and it has no useful image. Frigate checks for people and vehicles once the video arrives. Opening the camera in the Tapo app also wakes it and causes an alert.

Another program can learn of motion right away from `http://localhost:8710/motion?after=0&wait=50`, which answers as soon as there is something newer than `after`.

## Camera settings and health

Each time the bridge has a camera awake for a check, it also reads the camera's settings and condition. This is one extra message, so it causes no extra wake-ups. Because quiet cameras are checked only every one to four hours, or every 12 hours without a card, the values can be that old.

- **Settings:** add `settings` to a camera in `config.yml` to choose motion, person and vehicle detection, motion sensitivity, night vision, privacy mode and clip length. See `config.example.yml`. Restart the bridge after a change. It writes only what differs, at the next check.
- **Health:** the status page (see [below](#if-something-is-wrong)) shows Wi-Fi signal, microSD card state, clock error, the battery's temperature if the camera reports it, and how video arrived in the past day. It warns when privacy mode is on, motion detection is off, the card has a problem or the clock is wrong, because the camera would then miss or misdate an event.

The bridge can't change the camera's own picture resolution, which its microSD card uses too. That is in the Tapo app, under **Video & Display > Video Quality**.

## Live view

Live view wakes the camera, so it only runs while you watch. To protect the battery, a view ends after 2 minutes, each camera allows 10 minutes an hour, and it is off below `min_battery`. If a recording is running, you join it. Watching is not saved.

1. The bridge has no password, so make it reachable only from the computer it runs on. Add this under `tapo-bridge:` in `docker-compose.yml`, then run `docker compose up -d`:

   ```yaml
       ports:
         - "127.0.0.1:8710:8710"
   ```

2. On that computer, open `http://localhost:8710/live/barn.ts` in VLC.

**Do not add the live address to Frigate or go2rtc.** Frigate's dashboard opens every stream it knows about when the page loads, which would wake the cameras each time.

## Playing a sound

`curl -H "Content-Type: audio/ogg" --data-binary @sound.ogg http://127.0.0.1:8710/speak/<name>` plays a sound on a camera's own speaker, and answers when it has ended. `curl -X DELETE` on the same address stops it. Only the computer that runs the bridge may do this.

It can play while the camera sends live video, and a long sound doesn't keep the camera from recording. The camera's speaker takes up to 2 seconds to start, so 2 seconds of silence go first. That number comes from pytapo, which was tried on a C425. Playing during live video has only been tried with a stand-in for the camera.

## What still needs the Tapo app


- Adding the camera to your account and Wi-Fi, and turning on the two settings in step 1 below.
- Firmware updates. Turn on automatic updates if your camera offers it, and check the bridge after each one.

After that, the bridge doesn't need the app. Keep the app's alerts on until you have seen the bridge's alerts work reliably on your farm.

## Set up

You need Frigate running in Docker, and the camera on the same network.

1. In the Tapo app, turn on motion detection, and recording to the microSD card if there is one. Then turn on **Me > Third-Party Services > Third-Party Compatibility**, which lets other software log in to the camera. TP-Link [warns](https://www.tp-link.com/en/support/faq/4416) that this can lower its security protections, so use a strong, unique password for the Tapo account.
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
         width: 2560 # like width and height in config.yml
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

6. Walk past the camera, and look for yourself in Frigate a few seconds later. A plain gray picture between clips is normal.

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

- **"The camera did not offer the safe login":** the bridge only uses the newer login, because the old one gives a hash of your password to whatever answers at the camera's address. Update the camera in the Tapo app.
- **Login fails:** check the password, then the Third-Party Compatibility setting from step 1. The bridge waits longer after each failure because repeated bad logins lock the camera.
- **Checks fail now and then:** connect only one program to each camera. Don't run this bridge and the Home Assistant Tapo integration on the same one.
- **Live view gives an error:** 503 means the camera is busy, or a battery limit was reached. 502 means the camera did not answer.
- **The camera answers but won't wake up:** the log says so. One owner found that a sleeping camera ignores logins that come from its own router's address. If this computer also provides the cameras' Wi-Fi, give it a second address on that network and hand out the other one as the router.
- **The camera's clock is wrong:** see [Without internet](#without-internet).
- **Clips are missing or late:** check that `TZ` in `.env` matches the camera's time zone.
- **The bridge says the camera is in use:** close the live view in the Tapo app.

## Notes

- Clips are copied, not moved. The originals stay on the camera's card, if it has one.
- Played clips are deleted after `retain_days`, or sooner when the copies reach `max_gb`. Export anything you need as evidence from Frigate or the camera before then.
- If Frigate is off, clips wait and play when it returns. Waiting clips are never deleted. If they fill `max_gb`, recording stops until there is room, and newer clips stay on the camera's card. With `show_at_once: true` they are also in the played folder from the start, and the oldest make way.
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
