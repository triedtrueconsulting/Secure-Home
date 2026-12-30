# Secure Home for TrueNAS and the laptop

One app, installed by pasting one text: the command center, copies of the clips, and an encrypted tunnel for phones. [Plate and face reading](#plates-and-faces) is a second, optional text.

The command center is a second one next to the laptop's. You open it in a web browser on any computer or phone at home, sign in, and see:

- **Alerts** the moment the laptop sends them, with a sound.
- **Cameras**: the newest picture of each one, its battery, and live view.
- **Recordings** of the last 24 hours.
- **When the laptop is gone.** If it is silent for 3 minutes, because it lost its power or was taken, the page says so with an alert. The laptop can't do that itself.

The laptop stays the main computer. It records, and it is the only one that connects to the cameras. So a camera is always added on the laptop, whether it uses the laptop's own Wi-Fi or your router's, and it then appears here by itself. Don't add it to another app on the TrueNAS as well: a Tapo camera only works with one.

It needs neither Frigate nor the [Secure-Home app for TrueNAS](../README.md), and about 100 MB of memory.

Phones with the [Secure Home app](../../android/README.md) can connect to it too, for alerts, clips and live video. Away from home they come through an encrypted tunnel.

**Status: not yet run on a real TrueNAS or with real cameras.** It was tested with Docker Compose on an ordinary Linux computer, with the laptop's real programs and three pretend cameras, in Chromium. Not tried: live view on an iPhone or in Safari, which may not show it. The clips are sent in the way that Safari needs. The app's own tests also pass through this command center. The tunnel was tried with a stand-in for Tailscale's sign-in server, not with Tailscale itself or a real phone.

## Install

You need TrueNAS 24.10 or newer, with an apps pool chosen on the **Apps** page. The laptop has to be on the same network as the TrueNAS, by cable or on your router's Wi-Fi.

1. **Install the app.** Open **Apps > Discover Apps**, then the three-dot menu next to **Custom App**, and choose **Install via YAML**. Name it `secure-home` and paste the whole text of `secure-home.yaml`. Nothing in it has to be changed.
2. **Open the page.** Go to `https://` followed by the address of the TrueNAS and `:8792`, for example `https://192.168.1.20:8792`. The browser warns about the certificate, because the app makes its own. Continue anyway.
3. **Connect the laptop.** On the laptop, open **System**, find **Phone app** and choose **Connect a phone**. Enter the code and the laptop's address on the page, and choose a password.

In your router, reserve the addresses of both, so that they stay the same. If the laptop gets another one, enter it under **Settings** on the page.

## If an older one is installed

- **Only the command center** (`secure-home-command-center`): don't install a second one. Open that app under **Apps**, choose **Edit**, replace all of its text with that of `secure-home.yaml` and save. The password, the laptop and the phones stay connected.
- **The separate app for copies** (`secure-home-copies`): delete it first, because both use port 8791. Its clips stay in their dataset. Then connect the laptop again, as below.

## Copies of the clips

If somebody takes the laptop, the clips are still here. On the page, open **Settings** to see the code. On the laptop, open **System > Copies on a TrueNAS** and enter the address of the TrueNAS and that code. **Older recordings** on the page then plays and saves them.

The laptop can only add clips. They are kept for 90 days and up to 200 GB, and 20 GB of the disk always stay free. The oldest make room, but never one from the last 30 days. Change the numbers in the text.

**Deleting the app deletes the copies.** Editing or updating it doesn't. To keep them apart from the app, make a dataset and write its path in the two places that start with `copies:/`, as the text explains.

## Plates and faces

The laptop is too slow for this, so the TrueNAS can do it. It is a text of its own, because TrueNAS takes no more than 64 KB at once, and because it downloads several GB and keeps the processor busy while clips play. Movies go first.

1. Install the app above and connect the laptop.
2. Install a second app the same way, named `secure-home-plates-faces`, with the text of `secure-home-plates-faces.yaml`. The first start takes several minutes.
3. On the page, open **Settings**. When **Plates and faces** shows a user name and password, enter them on the laptop under **System > Plates and faces**.
4. A few minutes later the cameras are there. New ones are added by themselves.
5. For faces, open **Face Library** from the page's **Settings** and add about five clear pictures by day for each person.

What it finds appears on the laptop, in its incidents, cases and vehicles. It needs a processor with AVX2 and about 1.4 GB of memory. It keeps its own video for 1 to 14 days, and nothing in it has to be saved.

It runs the official Frigate 0.18.4 with Secure-Home's improvements for plates and faces laid over it. If they don't fit, it says so in the log of `setup` and runs without them. **Not tried with the real Frigate image**, which could not be downloaded where this was made. Frigate itself was run from source in its place, with a stand-in for its detection.

## Connect a phone

1. Install the Secure Home app on the phone, and put the phone on your own Wi-Fi.
2. On the page, open **Settings** and choose **Connect a phone**.
3. Enter the address and the code in the app. If the app is already connected to the laptop, choose **Disconnect this phone** in it first. It listens to one computer at a time.

The phone gets every alert of the laptop, and is also told when the laptop stops answering.

## Away from home

The tunnel is [Tailscale](https://tailscale.com), which encrypts everything between your own devices and needs no change in the router. Only devices signed in to your Tailscale account can use it, and it leads to this page and the phone service, nothing else on the TrueNAS. Until you sign in, it does nothing, and everything at home works without it.

1. On the page, open **Settings**. Under **Away from home**, choose **Sign in to Tailscale** and approve the TrueNAS with your account.
2. Install Tailscale on the phone, sign in with the same account and turn it on.
3. Open the Secure Home app once while the phone is still at home. It learns the second address by itself.
4. Turn off Wi-Fi on the phone. The app should say **Connected** again within a minute.
5. On Tailscale's [Machines page](https://login.tailscale.com/admin/machines), open the menu of `secure-home-nas` and choose **Disable key expiry**. Otherwise the tunnel stops after 180 days, until you sign in again.

A computer with Tailscale can open the page from anywhere too. **Settings** shows the address.

Turn on two-step sign-in for the account you use with Tailscale, because it is the key to the tunnel. Even then, the page still asks for its password and the app for its code.

## Sound

A browser only plays sounds after a click. If the button at the top says **Turn on the sound**, click it once after opening the page.

## Safety

- It connects to the laptop like the phone app: encrypted, to the laptop's port 8790, and only after a code from the laptop's screen. The laptop needs no other open port, and never connects to this app.
- There is no default password. Whoever forgets it can choose a new one with a new code from the same laptop.
- After 5 wrong passwords, an address has to wait 10 minutes. A browser stays signed in until it hasn't been used for 30 days.
- The page can only look. Nothing on it changes a setting of the laptop, or deletes a clip. A connected phone can also play a sound on the laptop or a camera, as it can when connected to the laptop.
- A phone's code works once, for 10 minutes, and 5 wrong tries end it. The app remembers the certificate of this TrueNAS and talks to nothing else. Lost a phone? Remove it under **Settings**, and in Tailscale.
- Don't forward ports 8790, 8791, 8792 and 8971 in your router. The tunnel needs no open port.
- To end its access, remove "TrueNAS command center" on the laptop under **System > Phone app**.
- It keeps the last 200 alerts, and up to 1 GB of the clips and pictures that somebody opened. The copies of the clips are kept apart from that.
- The page is the only way to watch the copies. The laptop can't read, change or delete them, so neither can somebody who took it.
- The page shows the two accounts of the app for plates and faces, to whoever is signed in. That app opens one port, 8971, encrypted and with a password. The video that it gets from the laptop is not encrypted, so keep both on your own network.

## If something is wrong

- **"The laptop doesn't answer":** check that the laptop is on, and that its address is the one on its System page.
- **"Another computer answers at the laptop's address":** the laptop got another address, or was installed again. Enter the new address under **Settings**, with a new code if it was installed again.
- **"The laptop no longer accepts this TrueNAS":** it was removed on the laptop. Enter a new code under **Settings**.
- **The tunnel is not running:** restart the app on the TrueNAS, and look at the logs of its `tunnel` container. It needs internet.
- **Live view ends when somebody else opens one:** only one live view runs at a time, on all phones and screens together, to save the cameras' batteries.

## Make the text

```sh
python3 truenas/command/make_app.py
```

This packs the programs and `web/`, with `../copies/receiver.py`, into `app.yaml` and writes `secure-home.yaml`. `python3 truenas/plates/make_app.py` writes `secure-home-plates-faces.yaml`. It holds only the changes to Frigate since the commit in `BASE`. After merging a new version of Frigate, change `BASE` and `BASE_VERSION` there. TrueNAS refuses more than 64 KB, so keep both small. Tests: `python3 -m unittest discover -s tests` in `truenas/`, which also use the laptop's program in `usb-os/`.
