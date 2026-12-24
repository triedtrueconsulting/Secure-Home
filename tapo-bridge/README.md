# Tapo bridge

Gets video from Tapo battery and solar cameras (such as the C425) into Frigate, so Frigate can look for people, faces, vehicles and plates in it.

These cameras have no RTSP feed. They sleep, wake on motion, and save a clip to their microSD card. The bridge collects those clips over your own network and plays them to Frigate as if they came from an ordinary camera.

**Status: not yet tried on a real camera.** It has been tested with sample video only. Start with one camera.

## What to expect

- **It is not live.** With the default settings, Frigate usually sees an event 1 to 15 minutes after it happened. Keep person and vehicle alerts turned on in the Tapo app for immediate warnings.
- **Frigate shows the time of playback.** The real time is printed in the bottom right of the picture, and listed in `playback.jsonl`.
- **Only motion the camera noticed is available.** If the camera did not record it, Frigate cannot see it.
- **Plates are readable only up close.** The lens is very wide. Expect about 15 feet or less, and test at night. This is an estimate from the lens angle, not a measurement.
- **Checking uses battery.** One C425 owner [measured](https://github.com/JurajNyiri/HomeAssistant-Tapo-Control/issues/1403) that checking every minute cut a charge from about 25 days to under 2. The bridge checks every 10 minutes and allows no less than 5. Watch the battery level for the first week.

## Set up

You need Frigate running in Docker, and the camera on the same network with a microSD card in it. Clips saved only to a Tapo hub or the cloud are not supported.

1. In the Tapo app, turn on recording to the microSD card. If the bridge cannot log in later, also turn on **Me > Third-Party Services > Third-Party Compatibility**. TP-Link [warns](https://www.tp-link.com/en/support/faq/4416) that this lowers its security protections, so leave it off if you don't need it.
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

## If something is wrong

`docker compose logs tapo-bridge` says what happened at each check. For the battery level and waiting clips:

```sh
docker compose exec tapo-bridge python -c "import urllib.request as r; print(r.urlopen('http://localhost:8710/status').read().decode())"
```

- **Login fails:** check the password, then the Third-Party Compatibility setting from step 1. The bridge waits longer after each failure because repeated bad logins lock the camera.
- **Clips are missing or late:** check that `TZ` in `.env` matches the camera's time zone.
- **The bridge says the camera is in use:** close the live view in the Tapo app.

## Notes

- Clips are copied, not moved. The originals stay on the camera's card.
- Played clips are deleted after `retain_days`. Export anything you need as evidence from Frigate or the camera before then.
- If Frigate is off, clips wait and play when it returns.
- Each camera uses about a fifth of a CPU core while idle at full resolution, and more while a clip plays.
- The video stream has no password. Do not publish port 8710.
- Camera access uses [pytapo](https://github.com/JurajNyiri/pytapo), which is unofficial. A Tapo firmware update can break it.

## Tests

With ffmpeg installed:

```sh
pip install -r requirements.txt
python -m unittest discover
```
