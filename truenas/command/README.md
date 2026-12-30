# Command center for TrueNAS

A second command center on the TrueNAS. You open it in a web browser on any computer or phone at home, sign in, and see:

- **Alerts** the moment the laptop sends them, with a sound.
- **Cameras**: the newest picture of each one, its battery, and live view.
- **Recordings** of the last 24 hours.
- **When the laptop is gone.** If it is silent for 3 minutes, because it lost its power or was taken, the page says so with an alert. The laptop can't do that itself.

The laptop stays the main computer. It records, and it is the only one that connects to the cameras. So a camera is always added on the laptop, whether it uses the laptop's own Wi-Fi or your router's, and it then appears here by itself. Don't add it to another app on the TrueNAS as well: a Tapo camera only works with one.

It needs neither Frigate nor the [Secure-Home app for TrueNAS](../README.md), and about 40 MB of memory.

**Status: not yet run on a real TrueNAS or with real cameras.** It was tested with Docker Compose on an ordinary Linux computer, with the laptop's real programs and three pretend cameras, in Chromium. Not tried: live view on an iPhone or in Safari, which may not show it. The clips are sent in the way that Safari needs.

## Install

You need TrueNAS 24.10 or newer, with an apps pool chosen on the **Apps** page. The laptop has to be on the same network as the TrueNAS, by cable or on your router's Wi-Fi.

1. **Install the app.** Open **Apps > Discover Apps**, then the three-dot menu next to **Custom App**, and choose **Install via YAML**. Name it `secure-home-command-center` and paste the whole text of `secure-home-command-center.yaml`. Nothing in it has to be changed.
2. **Open the page.** Go to `https://` followed by the address of the TrueNAS and `:8792`, for example `https://192.168.1.20:8792`. The browser warns about the certificate, because the app makes its own. Continue anyway.
3. **Connect the laptop.** On the laptop, open **System**, find **Phone app** and choose **Connect a phone**. Enter the code and the laptop's address on the page, and choose a password.

In your router, reserve the addresses of both, so that they stay the same. If the laptop gets another one, enter it under **Settings** on the page.

A browser only plays sounds after a click. If the button at the top says **Turn on the sound**, click it once after opening the page.

## Safety

- It connects to the laptop like the phone app: encrypted, to the laptop's port 8790, and only after a code from the laptop's screen. The laptop needs no other open port, and never connects to this app.
- There is no default password. Whoever forgets it can choose a new one with a new code from the same laptop.
- After 5 wrong passwords, an address has to wait 10 minutes. A browser stays signed in until it hasn't been used for 30 days.
- It can only look. Nothing on the page changes a setting of the laptop, or deletes a clip.
- Don't forward port 8792 in your router.
- To end its access, remove "TrueNAS command center" on the laptop under **System > Phone app**.
- It keeps the last 200 alerts, and up to 1 GB of the clips and pictures that somebody opened. For a copy of every clip, use the [copies app](../copies/README.md).

## If something is wrong

- **"The laptop doesn't answer":** check that the laptop is on, and that its address is the one on its System page.
- **"Another computer answers at the laptop's address":** the laptop got another address, or was installed again. Enter the new address under **Settings**, with a new code if it was installed again.
- **"The laptop no longer accepts this TrueNAS":** it was removed on the laptop. Enter a new code under **Settings**.
- **Live view ends when somebody else opens one:** only one live view runs at a time, on all phones and screens together, to save the cameras' batteries.

## Make the text

```sh
python3 truenas/command/make_app.py
```

This packs `center.py` and `web/` into `app.yaml` and writes `secure-home-command-center.yaml`. TrueNAS refuses more than 64 KB, so keep it small. Tests: `python3 -m unittest discover -s tests` in `truenas/`, which also use the laptop's program in `usb-os/`.
