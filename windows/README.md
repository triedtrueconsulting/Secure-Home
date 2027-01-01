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
- Phones use port `8790`. The firewall rules cover private networks with the local subnet, and
  Tailscale's own addresses.
- Somebody who takes the PC has the recordings. BitLocker or device encryption helps.
- The installer has no code signature, so Windows shows "Windows protected your PC".

## After a power cut, or if the app stops

- **Signing in by itself** is a choice under Storage and app settings. `setup/signin.ps1`
  asks for the password in Windows' own window, checks it, and keeps it as an LSA secret,
  which is where Windows looks for it. It is not in a file or a readable part of the
  registry, but an administrator of the PC can get it. The app locks the screen as soon as
  it opens, so the desktop is open for the first seconds. Uninstalling undoes it.
- **If the app stops by itself,** a task in Windows opens it again within 5 minutes
  (`setup/watch.ps1`). It leaves the app closed after Quit. The engine goes on recording
  meanwhile, but there are no alerts without the app.

The scripts were tried with stand-ins for Windows. Neither has run on a real PC yet.

## If the engine's disk is deleted

The engine is one file, `ext4.vhdx`, in a folder of its own. It holds the cameras, phones,
alert settings, cases and Frigate's index. Recordings and faces are in the folder for
recordings. Up to 1.6.0 the engine could be inside that folder, so somebody who moved the
recordings to another drive and deleted the old folder deleted the engine too.

- The app then says so, and sets the engine up again only after a yes, because the file may
  still be in the Recycle Bin.
- It removes what Windows remembers of the old engine only if Windows can't find the file, the
  drive is there, and the file isn't at the same place on another drive.
- New engines never go inside the folder for recordings. A note in the engine's folder says
  what it is.

## The graphics card

If the PC has an NVIDIA card, the engine finds people and vehicles with it. Windows passes its
driver into WSL by itself, so only the driver for Windows is needed, version 570 or newer.

- This takes another build of Frigate (`-tensorrt`, 5 GB to download, about 12 GB on the drive
  of the engine). A PC that already has the normal one goes on recording with it meanwhile. It
  is skipped if the drive has less than 30 GB free.
- At each start, `usb-os/secure_home/windows_card_test.py` runs in a container of its own. If
  the card fails, is slower or finds something else than the processor, the processor is used.
  The reason is in the saved report.
- The detector is called `graphics_card` on Frigate's System page, and `ov` on the processor.
- Detectors that the owner changed in Frigate's settings are left alone. Plates and faces stay
  on the processor, where they were measured.

Up to the GTX 10 series, cards work because Frigate 0.18 uses CUDA 12. CUDA 13 leaves them out,
so check this before a newer Frigate. Tried without a card, not with a real one.

## First setup of a camera

A new camera makes an open Wi-Fi of its own. System, Cameras, Add a camera sets it up
without the Tapo app, like the laptop does (`usb-os/secure_home/first_setup.py`). The engine
has no Wi-Fi inside Windows, so the app lends it the PC's:

1. The engine queues orders (`usb-os/secure_home/windows_wifi.py`), and the app fetches them
   (`app/src/wifi.js`): search, join the camera, go back.
2. `app/setup/wifi.ps1` and `Wifi.cs` carry them out through Windows' `wlanapi.dll`. An
   adapter that isn't in use is taken first. Windows doesn't remember the camera's network.
3. While the PC is on the camera's network, the engine reaches the camera at 127.0.0.2. The
   app passes that on, from the address of the Wi-Fi adapter.

If the PC's only connection is that adapter, it is off the owner's network for up to 2
minutes, twice for each camera. The app writes down which network to go back to first, so it
also goes back after a crash, and after 6 minutes whatever the engine does.

Tried with a pretend `wlanapi.dll` and a pretend camera, not on real Windows or with a real
C410. Firmware updates from TP-Link still need the Tapo app.

## When Windows blocks the network to the engine

A VPN or a firewall on the PC can block the small network between Windows and WSL. Then the
engine can't look up names, download Frigate or reach a camera, and the app can't reach the
engine. The app notices this if the engine doesn't answer, or if the engine has no internet
and Windows does. It then starts `usb-os/secure_home/windows_pipe.py` in the engine with
`wsl.exe`, and everything goes through that program's input and output
(`app/src/pipe.js`): what the app asks the engine, and the engine's connections to the
internet and the cameras, which Windows then makes itself. Names are looked up with
Windows' own servers. The engine can't reach programs that only listen for the PC itself.

Docker has networks of its own (`198.18.0.0/16`) that no home network uses. **Save a report**
in the app lists the protection programs, network adapters and routes of the PC. Tried with
stand-ins for Windows, not with a real VPN.

## Cameras that change their address

A router can give a camera a new address, mostly after a power cut. Every 5 minutes the
engine asks each Tapo camera at its saved address which one it is, which needs no password
and doesn't wake it. If another one or nobody answers there, it searches the network, saves
the new address and restarts the camera bridge. A camera has to have answered once at the
address it was added with. Tried with pretend cameras only.

## Away from home

The phone app also works through [Tailscale](https://tailscale.com), which needs no change to
the router. The app on the PC finds Tailscale's address by itself within a minute, listens
there too, and tells every connected phone. The phone tries the farm's own address and this
one, and stays with the one that works. It accepts only the PC's own certificate at both.

1. Install Tailscale on the PC, and sign in. Right-click its icon next to the clock, and
   choose Preferences, Run unattended.
2. On Tailscale's Machines page, choose Disable key expiry for the PC. Otherwise it needs a
   new sign-in after 180 days, and the alerts stop until then.
3. Install Tailscale on the phone, sign in to the same account and turn it on. In Android's
   settings, let it run in the background without battery limits.
4. Open the Secure Home app once while the phone is on the farm's network.

Not tried yet with a real PC, a real phone or Tailscale itself.

## When the PC is off

A TrueNAS with [the Secure-Home app](../truenas/command/README.md) can take over the cameras
whenever the PC is off or offline, and give them back afterwards. Connect it under System >
TrueNAS > Keep watching when this PC is off, and connect the phone to the TrueNAS instead of
the PC. Without a TrueNAS, nobody records while the PC is off.

## What it does not do

- Update itself from the laptop's USB stick: a newer installer does that here.
- Notice Wi-Fi jamming and Bluetooth devices: WSL can't use those adapters. The laptop can.
- Use a graphics card of AMD or Intel. Detection then runs on the processor.
- Record before somebody has signed in to Windows. Windows can do that by itself: see below.

## Building

Needs Linux as root, with debootstrap, pigz, librsvg2-bin, ImageMagick, Node 22 and Wine.

```bash
windows/engine/build.sh /var/tmp/engine
windows/app/prepare.sh /var/tmp/engine
cd windows/app && npm ci && npm run dist   # dist/Secure-Home-Setup-<version>.exe
```

For an `.msi`, which needs the `wixl` and `msitools` packages:

```bash
windows/msi/build.sh windows/app/dist/Secure-Home-Setup-<version>.exe
```

The `.msi` holds that same installer and runs it without its window. Either file updates an
installation made with the other, Windows lists Secure Home once, and removing it is the same.

`scripts/check.sh windows` runs the app's tests. The engine's are in `usb-os/tests`.
