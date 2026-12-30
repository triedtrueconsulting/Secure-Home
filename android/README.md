# Secure Home for Android

Alerts and camera video on a phone, straight from the laptop over its own Wi-Fi, or from the [command center on a TrueNAS](../truenas/command/README.md#connect-a-phone). No Google service is involved, and at home no internet or account. The app is about 0.2 MB and runs on Android 8 and newer.

**Status: tested in a simulated Android only, not yet on a phone.** See [What has been tested](#what-has-been-tested).

## Install

1. Copy `secure-home.apk` to the phone and open it. Android asks to allow installs from the app you opened it with. Google Play Protect may warn, because the app is not from the Play Store.
2. Join the laptop's camera Wi-Fi. If Android says it has no internet, choose to stay connected.
3. On the laptop, open **System** and choose **Connect a phone**. Enter the address and code in the app.
4. Allow notifications, and allow the app to run in the background. Without the second, Android holds alerts back while the screen is off.

The laptop needs a Secure-Home version that includes `usb-os/secure_home/phones.py`.

## What it does

- **Alerts** arrive at once, also with the screen off. Tapping one opens its camera live.
- **Sounds** are soft wooden notes: two for an alert, a longer phrase for an urgent one. Alerts within 20 seconds of each other chime once. A switch plays urgent alerts even when the phone is on silent.
- **Live video, recordings and the latest picture** of every camera. Live video runs only while it is on the screen, because it uses the camera's battery. Cameras without live video in the app show a new picture every second.
- **Play a sound** plays a siren, a spoken warning or a joke on the laptop or on a camera, not on the phone. The button appears when the laptop's version has the sounds.
- **Lost the laptop.** The laptop says something every minute, which doesn't keep the phone awake. If it stops, or the phone leaves the Wi-Fi, the app says so at the top, in its permanent notification, and after three minutes with a sound. Missed alerts arrive when it is back.

## Limits

- Out of range of the laptop's Wi-Fi there are no alerts and no video. With the Windows app or the TrueNAS there are, through Tailscale: see [Away from the farm](../windows/README.md#away-from-the-farm) and [Away from home](../truenas/command/README.md#away-from-home).
- Which movements raise an alert is decided on the laptop. By default most do so only at night. The alert hours are on the System page.
- Some phone makers stop apps in the background despite the permission. If the "Connected" notification disappears, look for a battery setting for the app.

## Build

`./build.sh` makes the app without Android Studio. `./build.sh test` also runs the tests. After that, `THROUGH=truenas tests/run.sh` runs them again through the TrueNAS command center. The top of the file lists what it needs. `make-sounds.py` makes the sounds.

The app has no libraries, which keeps it small. It is plain Java 8 without lambdas, because the tool that converts it, dx, supports no more, and Google's own server for the newer one is not reachable everywhere.

Keep the signing key. Android refuses an update that was signed with another one, and the app would have to be removed and connected again. The key does not belong in this repository.

## What has been tested

| Works | |
|---|---|
| Connecting, alerts, missed alerts, silent mode, removing a phone, losing the laptop | In Robolectric, a simulated Android 14, against the laptop's real programs with a pretend camera |
| Finding the computer at its second address when the first does not answer | The same way, without Tailscale |
| Choosing a sound and where it plays, and showing why it did not | The same way |
| Reading live video, H.264 and H.265 | Every picture matches the original |

| Not tested | Why |
|---|---|
| A real phone: sound, video on the screen, alerts while it sleeps | None here, and no emulator |
| Android staying on a Wi-Fi without internet | Needs the laptop's real Wi-Fi |
| Tailscale, changing between Wi-Fi and cellular | Needs a real phone and PC |
| A real Tapo camera, battery use | Needs the equipment |
