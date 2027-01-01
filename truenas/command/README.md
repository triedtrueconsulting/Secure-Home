# Secure Home for TrueNAS

One app, installed by pasting one text. It holds everything: the program that runs the cameras, the reading of plates and faces, the command center, and an encrypted tunnel for phones.

It works in three ways:

- **Standing by for the Windows PC.** The PC with the [Windows app](../../windows/README.md) is the main computer. When it is off or offline, the TrueNAS [takes over the cameras by itself](#stand-by-for-the-windows-pc) and gives them back when the PC returns.
- **By itself.** The TrueNAS always runs the cameras. No other computer is needed.
- **With a Secure Home laptop,** which [hands its cameras over](#with-a-secure-home-laptop) or goes on running them.

You open the command center in a web browser on any computer or phone at home, sign in, and see:

- **Alerts** the moment something is noticed, with a sound.
- **Cameras**: the newest picture of each one, its battery, and live view.
- **Recordings** of the last 24 hours.
- **The control center**, with the cameras, incidents, cases, plates, sounds, alert hours and health.

A Tapo camera only works with one computer at a time. So don't add a camera to another app as well.

It takes about 100 MB of memory, about 200 MB more to run the cameras, and about 320 MB more to read plates and faces. It doesn't need the [older app with Frigate](../README.md).

Phones with the [Secure Home app](../../android/README.md) can connect to it, for alerts, clips and live video. Away from home they come through an encrypted tunnel.

**Status: not yet run on a real TrueNAS, with a real Windows PC or with real cameras.** It was tested with Docker Compose on an ordinary Linux computer, with the real programs of the PC and pretend cameras, in Chromium. Not tried: live view on an iPhone or in Safari, which may not show it. The clips are sent in the way that Safari needs. The tunnel was tried with a stand-in for Tailscale's sign-in server, not with Tailscale itself or a real phone.

## Install

You need TrueNAS 24.10 or newer, with an apps pool chosen on the **Apps** page, and internet. The TrueNAS, the cameras and the PC have to be on the same router, by cable or on its Wi-Fi.

1. **Install the app.** Open **Apps > Discover Apps**, then the three-dot menu next to **Custom App**, and choose **Install via YAML**. Name it `secure-home` and paste the whole text of `secure-home.yaml`. Nothing in it has to be changed.
2. **Open the page.** Go to `https://` followed by the address of the TrueNAS and `:8792`, for example `https://192.168.1.20:8792`. The browser warns about the certificate, because the app makes its own. Continue anyway.
3. **Choose "This TrueNAS"** and a password for the page. The code is in the app's log: in TrueNAS, open **Apps**, choose `secure-home`, and under **Workloads** open the logs of `center`. The camera program is then downloaded once, which takes a few minutes.

In your router, reserve the addresses of the TrueNAS and the PC, so that they stay the same.

**If the download of an image times out,** install again. Or open **System > Shell** and run `sudo docker pull` with each name after `image:` in the text first.

## Stand by for the Windows PC

This needs version 1.6 or newer of the Windows app. Leave the cameras as they are on the PC.

1. On the page of the TrueNAS, open **Settings** and choose **Connect a phone**. That shows a code.
2. On the PC, open **System > TrueNAS > Keep watching when this PC is off**. Enter the address of the TrueNAS and the code.
3. Connect your phone [to the TrueNAS](#connect-a-phone) instead of the PC. Otherwise it gets no alerts while the PC is off.

From then on:

- **The PC is shut down, restarted or put to sleep:** it says so first, and the TrueNAS takes over within seconds.
- **The PC loses its power or its network:** the TrueNAS takes over about a minute later. In that minute nobody records.
- **The PC is back:** the TrueNAS finishes a clip that it is recording, and then gives the cameras back, in about a minute.
- **The PC's network fails while it runs:** it may only use the cameras for 30 seconds at a time, and the TrueNAS has to renew that. Without it, the PC lets go of them first, and the TrueNAS takes over after that.
- **The TrueNAS is off:** the PC goes on alone. It makes sure of that first: your router still answers, and the TrueNAS is nowhere on the network.
- **Clips** that the TrueNAS recorded are copied to the PC when it is back. Clips that are only on the PC can't be watched while it is off, unless the PC [copies them](#copies-of-the-clips).
- **Cameras, alert hours, night hours and the names of plates and faces** are set on the PC. The TrueNAS gets them by itself.

**One case stays open.** If both run and both reach the cameras, but nothing gets through between the two in either direction, both use the cameras and disturb each other. A router with separate networks or a firewall between the PC and the TrueNAS could cause that. So keep both on the same network.

To end it, choose **Stop** at the same place on the PC.

## Let the TrueNAS always run the cameras

**Add cameras** in the **Control center**, which is a button at the top of the page, at port 8793 with the same password. It finds the cameras on your router. They have to be on its Wi-Fi already, set up with the Windows app or the Tapo app.

Good to know:

- **Recordings** use up to 100 GB, are kept for 30 days, and always leave 5 GB of the disk free. Change the two numbers in the text. Deleting the app deletes them.
- **Night hours** follow the time zone that is set in TrueNAS.
- **Not on the TrueNAS:** noticing phones and Wi-Fi attacks, because it has no radio for that.

## Plates and faces

The TrueNAS reads plates and faces in the clips that it records itself. There is nothing to install or turn on. Plates are under **Vehicles** in the control center, and both appear in its incidents, cases and alerts of the past.

- **It comes last.** Cameras, alerts, the takeover and your movies always go first. So a clip is read after it was recorded. Held to about the speed of an AMD A6-9225 (an estimate), a clip of 30 seconds took about 28 seconds. While something else keeps the processor fully busy, such as converting a movie, it waits. In a test with everything on one processor core, reading did not delay or shorten the recordings. The newest clip is read first. An alert never waits for it.
- **Names** come from the PC: the faces in its Face Library and the plates that you named. Without the PC, plates are read, but nobody is recognized.
- **The PC reads its own clips,** and those from the TrueNAS again once it has them, with Frigate and its stronger processor. What the TrueNAS read stays on the page of the TrueNAS.
- **It misses some.** Measured with short test videos, made from photos of US cars and of faces and pasted on a plain background: by day, 20 of 24 plates that were 110 pixels wide in the picture were read right, 1 wrong and 3 not at all. At 70 pixels it was 17, 4 and 3. In a simulated night picture it was 11, 2 and 11. Of 12 known faces, 80 pixels high, 9 were recognized by day and 8 at night, and at 55 pixels only 1. None of 36 strangers was given a name. Real cameras and real nights may do worse.
- **Parked vehicles** are read once, not in every clip.
- It keeps what it read for 30 days. **Health** in the control center shows whether it keeps up.

The first start downloads about 150 MB. Everything in it is checked against a fingerprint. It needs a processor with AVX.

It uses this project's own code for plates and faces, the same as in Frigate, without Frigate's recorder and database.

## With a Secure Home laptop

**A laptop that runs the cameras:** in step 3 of the installation, choose the laptop instead. On the laptop, open **System**, find **Phone app** and choose **Connect a phone**. Enter that code and the laptop's address. If it is silent for 3 minutes, because it lost its power or was taken, the page says so with an alert. Plates and faces are only read while the TrueNAS runs the cameras. For a laptop, there is [a separate app](../plates).

**Let it hand the cameras over,** so that it can be off:

1. If needed, open **Settings** on the page and choose **Let this TrueNAS run the cameras**.
2. Choose **Connect a phone** there. That shows a code.
3. On the laptop, open **System > TrueNAS > Let the TrueNAS run the cameras**. Enter the address of the TrueNAS and the code.
4. Wait until the laptop says that it can be off. Until then it goes on recording.

The TrueNAS takes over all cameras or none. Whenever the laptop is on, it shows them with the video from the TrueNAS, and what its own Wi-Fi and Bluetooth sensors notice also appears on the TrueNAS and its phones. Alert hours and silent mode are separate on the two. Cameras on the laptop's own Wi-Fi can't be reached from the TrueNAS, so move them to your router first. A laptop can't be combined with standing by for a PC.

## Copies of the clips

The PC, or a laptop that runs the cameras, can copy each of its clips to the TrueNAS. If somebody takes that computer, the clips are still here, and you can watch them while it is off. On the page, **Settings** shows the code. Enter it there under **System > Copies on a TrueNAS**. **Older recordings** on the page then plays and saves them. That computer can only add clips. They are kept for 90 days and up to 200 GB, and 20 GB of the disk always stay free. The oldest make room, but never one from the last 30 days. Change the numbers in the text. **Deleting the app deletes the copies.** To keep them apart from the app, make a dataset and write its path in the two places that start with `copies:/`, as the text explains.

## If an older one is installed

- **Only the command center** (`secure-home-command-center`): don't install a second one. Open that app under **Apps**, choose **Edit**, replace all of its text with that of `secure-home.yaml` and save. The password, the laptop and the phones stay connected.
- **This app in an older version:** the same way. The cameras and recordings stay.
- **The separate app for plates and faces** (`secure-home-plates-faces`): delete it, unless a laptop uses it. This app reads them now.
- **The separate app for copies** (`secure-home-copies`): delete it first, because both use port 8791. Its clips stay in their dataset. Then connect the computer that copies again.

## Connect a phone

1. Install the Secure Home app on the phone, and put the phone on your own Wi-Fi.
2. On the page, open **Settings** and choose **Connect a phone**.
3. Enter the address and the code in the app. If the app is already connected to the PC or a laptop, choose **Disconnect this phone** in it first. It listens to one computer at a time.

The phone gets every alert that the page shows.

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

- It connects to the laptop like the phone app: encrypted, to the laptop's port 8790, and only after a code from the laptop's screen. The laptop needs no other open port. It only connects to this app itself to copy clips or to hand its cameras over, after a code from the page.
- A laptop that hands its cameras over sends the password of your Tapo account with them, encrypted, to the exact computer that the code came from. It is kept in the app's own storage. Only a laptop connected that way may see the cameras' addresses or change them, not a phone.
- The camera program is downloaded from this project's GitHub page. The text holds its fingerprint, and so does the program for every package that it needs. Anything else is refused. It has no open port of its own.
- There is no default password. Whoever forgets it can choose a new one with a new code from the same laptop, or from the app's log in TrueNAS.
- After 5 wrong passwords, an address has to wait 10 minutes. A browser stays signed in until it hasn't been used for 30 days.
- The page itself can only look. Nothing on it changes a setting of the laptop, or deletes a clip. The control center at port 8793 can change settings, and asks for the same sign-in. A connected phone can also play a sound on the laptop or a camera, as it can when connected to the laptop.
- A phone's code works once, for 10 minutes, and 5 wrong tries end it. The app remembers the certificate of this TrueNAS and talks to nothing else. Lost a phone? Remove it under **Settings**, and in Tailscale.
- Don't forward ports 8790 to 8793 and 8971 in your router. The tunnel needs no open port.
- To end its access, remove "TrueNAS command center" on the laptop under **System > Phone app**.
- It keeps the last 200 alerts, and up to 1 GB of the clips and pictures that somebody opened. The copies of the clips are kept apart from that.
- The page is the only way to watch the copies. The laptop can't read, change or delete them, so neither can somebody who took it.
- The page shows the two accounts of the app for plates and faces, to whoever is signed in. That app opens one port, 8971, encrypted and with a password. The video that it gets from the laptop is not encrypted, so keep both on your own network.

## If something is wrong

- **"The laptop doesn't answer":** check that the laptop is on, and that its address is the one on its System page.
- **"Another computer answers at the laptop's address":** the laptop got another address, or was installed again. Enter the new address under **Settings**, with a new code if it was installed again.
- **"The laptop no longer accepts this TrueNAS":** it was removed on the laptop. Enter a new code under **Settings**.
- **"The laptop also connects to its cameras":** both computers use the same cameras and keep ending each other's connection. Let the laptop hand them over, or remove them there.
- **"The download did not work":** the TrueNAS needs internet for the camera program. It tries again every minute.
- **The tunnel is not running:** restart the app on the TrueNAS, and look at the logs of its `tunnel` container. It needs internet.
- **Live view ends when somebody else opens one:** only one live view runs at a time, on all phones and screens together, to save the cameras' batteries.

## Make the text

```sh
python3 truenas/command/make_app.py
```

This packs the programs and `web/`, with `../copies/receiver.py`, into `app.yaml` and writes `secure-home.yaml`. `python3 truenas/plates/make_app.py` writes `secure-home-plates-faces.yaml`. The camera program is too large for the text. `python3 truenas/station/make_package.py FOLDER` packs `usb-os/secure_home` and `tapo-bridge/tapo_bridge` into one file, always the same for the same code. **Put that file into `station/` on the `downloads` branch before giving anybody the new text**, and leave the older ones there for older texts. `secure-home-plates-faces.yaml` holds only the changes to Frigate since the commit in `BASE`. After merging a new version of Frigate, change `BASE` and `BASE_VERSION` there. TrueNAS refuses more than 64 KB, so keep both small. Tests: `python3 -m unittest discover -s tests` in `truenas/`, which also use the laptop's program in `usb-os/`.
