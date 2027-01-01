# Secure-Home for TrueNAS

Runs Secure-Home on a TrueNAS computer: recording, detection of people and vehicles, plate reading and the vehicle log. Recordings stay on the NAS. The netbook with the [USB system](../usb-os) can then be the screen, the camera Wi-Fi and the Bluetooth and Wi-Fi sensor.

**For Tapo cameras, use [the newer app](command/README.md) instead.** It is installed by pasting a text, without copying files. It runs the cameras by itself, or takes over while the Windows PC is off. It also reads plates and faces, and shows alerts and video in a web browser. The app on this page is for a TrueNAS that records with Frigate. Don't install both: they use the same port.

- [Clip copies](copies/README.md) is also there as a small app of its own. It keeps a second copy of the camera clips here.

**Status: not yet run on a real TrueNAS.** See [What has been tested](#what-has-been-tested).

## What you need

- TrueNAS 24.10 or newer, with an apps pool chosen on the **Apps** page. Older versions can't run this kind of app.
- An Intel or AMD processor with AVX2. Plate reading turns itself on with 8 GB of memory and four processor cores or more. On a smaller computer you can still turn it on, with `lpr` and `vehicle_recognition` in `config/config.yml`.
- Internet on the first start. It downloads a few GB.
- A fixed address for the NAS, set in TrueNAS or reserved in your router.

## Install

First open **Apps > Discover Apps** and the three-dot menu next to **Custom App**. If there is no **Install via YAML**, stop here and see [TrueNAS 24.04](#truenas-2404).

1. **Make a place for it.** In TrueNAS open **Datasets**, select your pool, choose **Add Dataset**, name it `secure-home` and pick the **SMB** preset, so that you can copy files to it from your computer. Allow only your own user on the share, because the folder will hold camera passwords and recordings.
2. **Set a limit.** Give the dataset a quota, such as 500 GiB. When it is almost full, the oldest recordings are deleted. Without a quota, recordings can fill the whole pool.
3. **Copy the files.** Unpack `secure-home-truenas.zip` and copy what is *inside* its `secure-home` folder to the share.
4. **Install the app.** Open **Apps > Discover Apps**, then the three-dot menu next to **Custom App**, and choose **Install via YAML**. Name it `secure-home`, paste this, and replace `tank` with the name of your pool:

   ```yaml
   include:
     - /mnt/tank/secure-home/compose.yaml
   services: {}
   ```

   The last line looks useless, but [TrueNAS 25.10 refuses the app without it](https://forums.truenas.com/t/25-10-rc1-custom-app-yaml-input-bug/55300).
5. **Sign in.** When the app is running, open the logs of its `frigate` container and find the line with `Password:`. It is made up on the first start and shown only then. Open `https://<address of the NAS>:8971`, accept the certificate warning, and sign in as `admin`. Change the password under **Settings > Users**.

The first start picks the settings for the computer: detection on the Intel graphics chip if there is one, otherwise on the processor.

## Add cameras

**Cameras on the netbook's Wi-Fi.** Write the netbook's address after `NETBOOK=` in `settings.env`, then stop and start the app. The cameras that the netbook collects are added by themselves. Do the same after adding a camera to the netbook. The netbook needs a fixed address, and has to know the address of the NAS.

**Cameras with an RTSP feed.** Add them in Secure-Home itself, under **Settings > Camera management > Add New Camera**.

**Tapo cameras without the netbook**, on the same network as the NAS:

1. Prepare each camera as in step 1 and 2 of [the bridge's guide](../tapo-bridge/README.md#set-up).
2. Write their addresses in `tapo-cameras.yml` and your Tapo password in `settings.env`.
3. Edit the app in TrueNAS and add `  - /mnt/tank/secure-home/tapo.yaml` below the first line under `include:`.

Never list a camera on both the netbook and the NAS. It would drain the battery twice as fast.

A camera that you delete in Secure-Home comes back at the next start if the netbook or `tapo-cameras.yml` still has it. Remove it there first.

## Plates and faces for a laptop

The laptop in Lite mode records the cameras itself, but can't read plates or recognize faces. This app can do that for it, and the laptop shows the results in its incidents and cases.

1. Install the app as above and sign in. Under **Settings > Users**, add an account for the laptop with the viewer role.
2. On the laptop, open **System > Plates and faces** and enter the address of the NAS and that account.
3. In `settings.env`, write the laptop's address after `NETBOOK=` and `on` after `PLATES_AND_FACES=`. Stop and start the app.
4. Add faces of family and workers under **Face Library**. About five clear pictures by day for each person work best.

With `PLATES_AND_FACES=on` the app searches a picture of 1280x720 instead of 640x360 on a small NAS, because plates and faces can't be read in less. In a test at about the power of an AMD A6-9225, with half of it taken by another program and three cameras playing at once, it skipped 14% of the pictures, still read the plate and recognized the face on both other cameras. It used about 1.4 GB of memory. A real scene with more people and animals takes more.

## TrueNAS 24.04

This version runs apps in a different way and has to be updated to 24.10 first. **Don't do that before saving your other apps.** Since June 2025 TrueNAS [no longer moves them over by itself](https://www.truenas.com/blog/app-migration-deadline/), so a movie app has to be installed again afterwards. Films and other files in your datasets are not part of the app, and stay.

1. In **System > General**, save the configuration file, with the secret seed, to another computer.
2. For every app, take pictures of its settings, above all the storage paths. If its settings are kept in an `ixVolume` or PVC instead of a folder of your own, copy them to a dataset of their own first.
3. Make a recursive snapshot of the pool.
4. Update to 24.10, one version at a time. Don't upgrade the pool (its ZFS features), so that going back stays possible.
5. Install the movie app again with the same folders, and check that it plays. Then install Secure-Home.

If something goes wrong, choose the old version under **System > Boot** and restart. TrueNAS 24.10 [leaves the old apps' data as it was](https://www.truenas.com/docs/scale/24.10/gettingstarted/scalereleasenotes/).

## On a small NAS that also streams movies

Tuned for an AMD A6-9225 with two cores and 11 GB of memory. It finds people and vehicles only, 5 times a second. With fewer than four cores, detection looks at a picture of 640x360, while the recording keeps its full size. People far away are harder to spot that way.

- **What to expect:** in a test with about the power of that processor, and half of it taken by movies, Frigate skipped 35 to 60% of the pictures while clips from three cameras played. All three cameras still raised an alert, but in rougher tests some didn't. Between clips there is little to do.
- **Limits** are in `compose.yaml`: other apps go first when the processor is busy, and Secure-Home gets at most 3 GB of memory. It needs about 1.3 GB.
- **Movies:** choose Direct Play or original quality in the player. This processor is too slow to convert a film. Secure-Home doesn't need the AMD graphics chip.
- **Tapo cameras:** let the netbook collect them if you can. That saves the NAS the work of making the video.
- **More features:** run it for a few days first. Then turn on plate reading (`lpr`, and `vehicle_recognition` for the log), and later face recognition with the `small` model. Turn on one at a time. If movies stutter or detection falls behind, turn the last one off.

## Vehicle color, make and model

The log starts with time, photo and plate. Color, make and model need an AI model, which can run on the NAS if it has a strong graphics card, on another computer, or at a cloud provider. See [the vehicle log guide](../docs/docs/configuration/vehicle_log.md).

## Safety

- Don't forward port 8971 in your router. To look from elsewhere, use a VPN.
- Port 5000 has no password and is deliberately not reachable. Don't add it.
- Video from the netbook to the NAS is not encrypted, so keep both on your own network.
- Anyone who can write to the share can change the program.

## Update

Stop the app. Delete `app` and `tapo-bridge` from the share, copy those two and `compose.yaml` and `tapo.yaml` from the new zip, and start the app. **Leave `config`, `recordings`, `settings.env` and `tapo-cameras.yml` alone.**

## If something is wrong

- **The app stops at once:** open the logs of the `setup` container. It says what to fix.
- **A netbook camera is missing:** the `setup` log says whether the netbook answered. Its firewall lets in only the NAS address it was given.
- **Password lost:** in `config/config.yml` add the two lines below, restart the app, take the new password from the `frigate` log, and remove the lines again.

  ```yaml
  auth:
    reset_admin_password: true
  ```

## What has been tested

With Docker Compose on an ordinary Linux computer, not on TrueNAS: installing with the text above, the first start, handing over a camera from the real Tapo bridge program, and an update. The settings it writes were loaded by this repository's own settings check, including those for a small computer.

Not tested: TrueNAS itself, the real Frigate image with this code laid over it, detection, a graphics chip, and a real camera. The Frigate image could not be downloaded where this was made, so a stand-in took its place.

## Make the zip

With Node.js 20 or newer, and `frigate/`, `web/` and `tapo-bridge/` in this repository:

```sh
./package.sh
```

The result is `build/secure-home-truenas.zip`. Nothing has to be published, and GitHub Actions is not needed.

Tests: `pip install ruamel.yaml`, then `python3 -m unittest discover tests` in this folder.
