# Secure-Home

Alerts and video from your own cameras. The recordings stay on your own computers.

## Download

| File | For |
|---|---|
| [All files (ZIP, about 500 MB)](https://github.com/triedtrueconsulting/secure-home/archive/refs/heads/downloads.zip) | A laptop. It also holds the files below, except the one for Windows. Open `START-HERE.txt` in it first. |
| [secure-home.yaml](https://github.com/triedtrueconsulting/secure-home/blob/downloads/secure-home.yaml) | TrueNAS 24.10 or newer: runs the cameras, so that the laptop can be off, with alerts and video in a browser and a tunnel for phones. [Guide](truenas/command/README.md) |
| [secure-home-plates-faces.yaml](https://github.com/triedtrueconsulting/secure-home/blob/downloads/secure-home-plates-faces.yaml) | TrueNAS, optional: reads plates and faces. [Guide](truenas/command/README.md#plates-and-faces) |
| [secure-home.apk](https://github.com/triedtrueconsulting/secure-home/raw/refs/heads/downloads/secure-home.apk) | Android phone. [Guide](android/README.md) |
| [Windows installer 1.4.3 (ZIP, about 440 MB)](https://github.com/triedtrueconsulting/secure-home/archive/b88dffc13a53a1f12868aabb0b3af5d7a70f0fd0.zip) | Windows 10 PC. Extract it, open `make-windows.bat`, then the installer that it makes. `START-HERE-WINDOWS.txt` in it has the steps. |

No sign-in is needed. For the two TrueNAS files, press **Copy raw file** on the page and paste the text into TrueNAS under **Apps > Discover Apps > Install via YAML**.

Most of this has been tested in simulations and virtual machines, not yet with every real camera and computer. Each guide says what was not tested. Try it before you rely on it.

## The parts

- [`usb-os/`](usb-os/README.md): the system for the laptop
- [`truenas/`](truenas/README.md): the apps for TrueNAS
- [`android/`](android/README.md): the phone app
- [`windows/`](windows/README.md): the app for Windows 10
- [`tapo-bridge/`](tapo-bridge/README.md): connects Tapo battery cameras

## Based on Frigate

Secure-Home is a fork of [Frigate](https://github.com/blakeblackshear/frigate), based on release **v0.18.4**. Frigate's full history is included, so newer releases can be merged in:

```sh
git remote add upstream https://github.com/blakeblackshear/frigate
git fetch --no-tags upstream refs/tags/<version>:refs/tags/<version>
git merge <version>
```

Build the image with `make local`. This produces `frigate:latest` for the machine you build on.

Frigate's code is under the [MIT License](LICENSE), but its name and logo are not, as described in [TRADEMARK.md](TRADEMARK.md). Secure-Home uses its own name and logo. It is not made or endorsed by Frigate, Inc. The names in `docs/`, in the settings file and in the code are unchanged, so that [Frigate's documentation](https://docs.frigate.video) still applies and its releases still merge.

The name is swapped while translations load, in `web/src/utils/productName.ts`. The translation files stay as Frigate wrote them.

To support Frigate itself, use its author's [GitHub Sponsors page](https://github.com/sponsors/blakeblackshear).
