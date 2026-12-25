# Secure-Home for Windows 10

One installer that turns a Windows PC into the whole Secure-Home computer: cameras, live
view, recordings, detection, alerts, cases and the phone app.

```
Secure Home (Electron, windows/app)              Windows
  window, tray, sounds, notifications, setup
  phone entrance on port 8790 of the PC
        │ one port, with a new key at each start
Engine (Ubuntu in WSL 2, windows/engine)         Linux, inside Windows
  the control center and the phone service (usb-os/secure_home)
  the Tapo bridge (tapo-bridge)
  Frigate in Docker, with this repository's changes
        │
D:\Secure-Home\Recordings and "For the police"   a drive of the PC
```

The engine is the same code as on the laptop. What differs is in
`usb-os/secure_home/windows.py`. The Windows app and the engine talk through
`windows_link.py`. The engine has no speaker, so the app plays the sound buttons:
`windows_speaker.py` there and `windows/app/src/sounds.js` here.

## What it needs

- Windows 10 version 21H2 or newer (22H2 recommended), or Windows 11, 64-bit
- A processor with AVX2 and virtualization turned on in the BIOS
- 8 GB of memory, or 16 GB to describe vehicles
- 60 GB free, plus the recordings
- Internet during setup. Afterwards it only needs the local network

## What setup does

1. Checks the PC and asks which drive to use and how much of it.
2. Turns on Virtual Machine Platform, and on Windows 10 also Windows Subsystem for Linux,
   which WSL 2 needs there. It installs Microsoft's WSL 2.6.3 if there is no
   newer version. Windows asks for permission once, and often wants a restart.
3. Installs the engine as a WSL system named `SecureHome`.
4. The engine downloads Frigate, several GB, and starts it.

A newer installer replaces the program and the engine's program. It keeps the camera
settings, phones, incidents and recordings.

## Security

- The control center and Frigate have no password of their own, so nothing else can open
  them. The engine has one open port, `18790`, which wants a key that changes at every start.
- The window reaches both through a proxy in the app with its own password. It can't open
  anything else.
- Phones use port `8790`. The firewall rule covers private networks and the local subnet.
- Somebody who takes the PC has the recordings. BitLocker or device encryption helps.
- The installer has no code signature, so Windows shows "Windows protected your PC".

## What it does not do

- Update itself from the laptop's USB stick: a newer installer does that here.
- Notice Wi-Fi jamming and Bluetooth devices: WSL can't use those adapters. The laptop can.
- Use the graphics card. Detection runs on the processor.
- Record before somebody has signed in to Windows.

## Building

Needs Linux as root, with debootstrap, pigz, librsvg2-bin, ImageMagick, Node 22 and Wine.

```bash
windows/engine/build.sh /var/tmp/engine
windows/app/prepare.sh /var/tmp/engine
cd windows/app && npm ci && npm run dist   # dist/Secure-Home-Setup-<version>.exe
```

`scripts/check.sh windows` runs the app's tests. The engine's are in `usb-os/tests`.
