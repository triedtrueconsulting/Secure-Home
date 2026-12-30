# Clip copies for TrueNAS

A small app that keeps a second copy of Secure-Home's camera clips and incident reports on a TrueNAS, so that a stolen or broken computer doesn't take them with it. It needs neither the Secure-Home app for TrueNAS nor Frigate, and about 25 MB of memory.

[The Secure Home app](../command/README.md) already contains it. Use this one if you want only the copies, in a dataset of your own.

**Status: not yet run on a real TrueNAS.** It was tested with Docker Compose on an ordinary Linux computer.

## Install

You need TrueNAS 24.10 or newer, with an apps pool chosen on the **Apps** page, and a fixed address for it.

1. **Make a place for the clips.** Open **Datasets**, select your pool, choose **Add Dataset**, name it `secure-home-clips` and pick the **SMB** preset. In the share's advanced settings, turn on **Export Read Only**. You can then watch the clips from your own computer, and nobody can delete them over the network.
2. **Install the app.** Open **Apps > Discover Apps**, then the three-dot menu next to **Custom App**, and choose **Install via YAML**. Name it `secure-home-copies` and paste the whole text of `secure-home-copies.yaml`. Change `tank` in the line marked CHANGE to the name of your pool.
3. **Connect the computer with the clips.** When the app is running, open its log. The last line has a code. On the Secure-Home computer, open **System > Copies on a TrueNAS** and enter the address of the TrueNAS and the code.

Each code works once. Connecting another computer ends the access of the first one, and the clips stay.

## What it keeps

Clips are sorted by camera and day: `driveway/2026-01-31/2026-01-31 22-15-04 to 22-15-34 driveway.mp4`, in the time of the computer that recorded them.

What the sensors noticed is in `Incident reports`, with one .zip file for each incident that a person, a vehicle or a high score was part of. Open `report.html` inside it. A changed report comes as a second file. To get these with an app from before 30 December 2026, delete that app in TrueNAS, install the new text with the same folder, and connect the computer again. The clips stay.

- **For 90 days**, counted from when a clip arrived. Change `KEEP_DAYS`.
- **Up to 200 GB.** Change `MAX_GB`. When that is reached, the oldest clips make room, but never one that arrived in the last 30 days. If there are only those, new clips are refused and the Secure-Home computer says so.

Copy a clip that you need for longer to another place.

## Safety

- The connected computer can only add clips. There is no way to ask this app for a clip, or to change or delete one. Someone with the stolen computer can fill the space up to the limit, but that can't push out the clips of the last 30 days.
- The connection is encrypted, and the two recognize each other by the code from the log.
- After a theft, stop the app, so that nothing can be added.
- Don't forward port 8791 in your router.
- It doesn't help against someone who takes the TrueNAS too, or who has its password. Keep it in another place than the Secure-Home computer.

## If something is wrong

- **"The TrueNAS doesn't answer":** check that the app is running, and that both are on the same network.
- **"Another computer, or a new installation, answers":** the app was deleted and installed again. Connect with the new code from its log.
- **The app doesn't start:** the dataset in the line marked CHANGE doesn't exist, or the pool has another name.

## Make the text

```sh
python3 truenas/copies/make_app.py
```

This puts `receiver.py` into `app.yaml` and writes `secure-home-copies.yaml`. Tests: `python3 -m unittest discover -s tests` in `truenas/` and in `usb-os/`.
