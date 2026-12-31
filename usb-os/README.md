# Secure-Home USB system

A Linux system on a USB stick that starts straight into the Secure-Home control center. It is Ubuntu 24.04 with everything unneeded left out. It can run from the stick, or be installed on the computer's own drive.

**Status: tested in a virtual machine only.** See [What has been tested](#what-has-been-tested).

## What you need

- A computer with a 64-bit Intel or AMD processor.
- A USB stick. 1 GB is enough for the installer. Everything on the stick is erased.
- To install: a built-in drive of 16 GB or more.
- Internet by cable, over [your router's Wi-Fi](#your-routers-wi-fi), or from a phone tethered by USB.
- For the Wi-Fi watch: a USB adapter that supports monitor mode, such as the Alfa AWUS036NHA (Atheros AR9271) or the older AWUS036H. Both hear 2.4 GHz only and have no Bluetooth.

## Install it on a computer

This erases the computer's own drive, Windows included. Copy anything you want to keep first.

1. In [Rufus](https://rufus.ie), choose `secure-home.iso` and the USB stick, and press Start. If Rufus asks, choose **DD Image mode**. The stick is erased.
2. Put the stick in the computer, turn it on and press Esc (many Asus models) or F2 to choose the stick. If it is not offered, turn off Fast Boot in the BIOS.
3. Choose your time zone, then **Erase and install**. The screen names the drive. USB sticks and memory cards are never offered.
4. When it says so, take the stick out. The computer restarts and the dashboard opens by itself.

There are no questions after that. The computer runs in Lite mode, and its Wi-Fi card makes the camera network `SecureHome-Cameras` with a password of its own, shown on the System page. **Run setup again** on that page opens the questions below, to change this or to set a maintenance password. Until then the repair account is locked.

## Update it

An update keeps the clips, cameras, connected phones, passwords, logs and settings. It needs no internet, because it comes on a USB stick.

- **From the dashboard:** put the new `secure-home.iso` on a stick, with Rufus or by copying the file. Plug it into the running computer. On the System page, press **Look for an update on a USB stick**, then **Install**. The cameras keep recording until the restart.
- **From the stick:** start the computer from it, as for a new installation, and choose **Update it, and keep the clips and settings**. Use this for versions older than 25 December 2026, which don't have the button yet.

Only versions signed with Secure-Home's own key are accepted, and each file is checked while it is copied. The dashboard refuses older versions.

The new version is written next to the old one, which stays as it is. If the new one doesn't open the dashboard and start everything that ran before, or the power fails halfway, the computer goes back to the old one by itself. The start menu also offers the version before the last update, with the settings and passwords from before the update. A phone that was removed stays removed. An update needs about 2.5 GB of free space, and in Full mode it downloads Docker and Frigate again.

## Run it from a stick instead

This leaves the computer's own drive alone. It uses the other file, `secure-home.img.xz`, and a stick of 32 GB or more. Write it with Rufus or [balenaEtcher](https://etcher.balena.io). You do not need to unpack it.

The first start asks a few questions: a maintenance password, how the cameras connect, internet, time zone, and what the computer should do. There are no preset passwords.

The three ways to run:

| | What it does | Needs |
|---|---|---|
| **Full** | Frigate records and detects people and cars here | Processor with AVX and AVX2, 4 GB of memory |
| **Lite** | Collects and shows clips from Tapo cameras. The camera does the detection | Any 64-bit processor |
| **Control screen** | Shows Frigate running on a stronger computer | Any 64-bit processor |

Setup checks the processor and suggests one. Many netbooks, and most Intel Atom, Celeron and Pentium models before 2020, have no AVX. [Frigate requires it](https://docs.frigate.video/frigate/planning_setup).

Full mode downloads Docker and Frigate on its first start, so it needs internet once. It uses the official Frigate 0.18.4, the version this repository is based on. To use your own build, put `FRIGATE_IMAGE=...` in `/etc/secure-home/frigate.env`.

On a processor with fewer than four cores, cameras you add are searched for people and vehicles in a picture of 640x360, while recordings keep their full size. People far away are harder to spot that way. To change it, edit the camera's `detect` size in Frigate.

## The screen

It opens on **Watch**: the newest open alert, every camera, the last 24 hours and the past 7 nights by hour, what is in range now, and a check of every camera and sensor.

- **Alerts** come from the Wi-Fi and Bluetooth sensors and, in Full mode, from Frigate. A Frigate alert shows here only in your alert hours, and only on this screen: it does not turn the screen on, play the sound or reach your phone. The picture next to a Wi-Fi or Bluetooth alert is the closest clip in time, so it may show something else.
- **Every camera** is shown side by side with the age of its picture. The camera that saw an open alert is outlined in red and shows that moment. The **Cameras** page adds each camera's battery and what it saw. **Go live** on a Tapo camera wakes that one camera and puts any other back to sleep, because live video drains the battery. It ends when you leave the page.
- **Movement at a Tapo camera** in your alert hours turns the screen on, plays the sound and sends a phone alert. If the same camera notices more within 10 minutes, that is still recorded, shown and listed on the phone, but without a sound. The screen can also show that camera live by itself. It shows the video that is being recorded anyway, so this costs no extra battery, and it never replaces a view you opened. The phone alert opens the camera in the [Android app](#phone-app). Away from this computer's networks this needs [Tailscale](#away-from-home).
- **Alert hours** are set on the System page: at night (the default), day and night, or your own hours. They decide when movement at a camera, a Frigate alert or an incident that reaches 35 raises an alert. They don't change the Wi-Fi and Bluetooth sensors, which alert at night, or the scores of incidents.
- **Losing power** turns the screen on, plays the sound and sends an urgent phone alert, day or night, about 15 seconds after the plug is pulled or the power goes out. There is another at 20% battery, and a normal one when the power is back. It needs a computer with a working battery. An ntfy address doesn't help if your internet router loses power too.
- **Recordings** opens Frigate, or the clips by day and camera in Lite mode.
- **System** has five parts: cameras, alerts and phone, Wi-Fi, TrueNAS, and this computer. **Nearby** has four: the map, the Wi-Fi log, camera protection and Bluetooth.
- **Sounds** has buttons that play a siren, a spoken warning or a joke, on this computer or on a Tapo camera's own speaker. The Android app has the same buttons. A new sound replaces the one that is playing in the same place, and **Stop** ends them all. A sleeping camera wakes up first, which takes a moment and some battery, and below `min_battery` it plays nothing. Nothing plays in silent mode. For a loud sound outdoors, plug a powered speaker into this computer. `make-sounds.py` makes the sounds.
- **Mark as seen** closes every open alert.
- **Silent mode** puts a bright band and frame around every page until alerts are turned back on. It needs the Bluetooth sensor's files.
- **Vehicles** appears only in Full mode with this repository's own build of Frigate, which adds the vehicle log.

Red means unknown, or needs attention. The page answers only to this computer. Phones use the [Android app](#phone-app).

## Cameras

The built-in Wi-Fi card can make a private 2.4 GHz network for the cameras. Setup checks that the card supports this and says so if it doesn't. The range is about that of a phone hotspot. For more, plug an outdoor access point into the network port, turn off its own DHCP, and choose "outdoor access point" in setup.

Devices on this network can reach the internet, unless you turn that off on the System page, but not other computers on your own network.

In Control screen mode the cameras can still join this computer. The System page shows the address to add to Frigate on the other computer, such as a TrueNAS server.

To add a Tapo camera:

1. A microSD card is optional. If you have one, put it in. In the Tapo app, connect it to the camera Wi-Fi. The name and password are on the System page.
2. On the Cameras page, press **Add a camera** and open **Add a camera that is already on your Wi-Fi**. Press **Find cameras**, choose **Use this address** next to the camera, give it a name, and enter your Tapo account password.

Clips arrive about every 10 minutes, to spare the camera's battery. Keep alerts on in the Tapo app for immediate warnings. Limits are explained in `tapo-bridge/README.md`.

Cameras with an RTSP feed are added in Frigate itself, in Full mode.

## Your router's Wi-Fi

Under **Your router's Wi-Fi** on the System page, enter the name and password of your own router. This leads to the internet, a TrueNAS on the same router, and cameras that use the router. The network may be hidden. Capital letters in its name matter.

A camera can use either network. This computer collects from both, and a camera is always added here, never on the TrueNAS too:

| | This computer's camera Wi-Fi | Your router's Wi-Fi |
|---|---|---|
| **Movement is noticed** | Within about a second, by listening for the camera's traffic | By asking the camera every 3 seconds |
| **If the router is off** | Keeps working | The camera is cut off |
| **Range** | About that of a phone hotspot | That of your router |
| **Who is on the same network** | Only the cameras, and phones you let in | Everything on your router |

To put a camera on a hidden network, choose [Other Network](https://www.tapo.com/en/faq/67/) in the Tapo app and type the name and password. Most Tapo cameras need 2.4 GHz. Then press **Find cameras** under **Add a camera** on the System page, which searches both networks. **Set up a new camera** there lists all the steps, including the setting in the Tapo app that lets this computer log in.

**Set up a new camera without the Tapo app** tries the first setup from the laptop. A new Tapo camera makes an open Wi-Fi of its own, such as `Tapo_Cam_12AB`. The USB adapter that otherwise listens joins it, and gives the camera the name and password of your Wi-Fi. The camera Wi-Fi and the router stay connected meanwhile, but nothing is noticed by the adapter.

- The calls were published for a [TC70](https://github.com/kennedn/tapo-onboarding) and a [C217](https://github.com/themacadocious/tapo-cloudless-setup). It has not been tried on a C410, or on any real camera. Whether one without a Tapo account records and wakes up for motion as usual is not known.
- All 2.4 GHz networks in range are shown, because a camera may use another name. Only an open one near the laptop that you choose is joined, and it gets your Wi-Fi only after it answered like a new camera. Compare its last 4 characters with the label of your camera: whoever makes that network gets your Wi-Fi password and the camera password.
- If no name fits, turn the camera off, search, turn it on and search again. Networks that were not there before are marked.
- The router can be chosen once the laptop itself is connected to it, by Wi-Fi or cable. With a cable, you type the name and password of the router's Wi-Fi.
- A camera may refuse a hidden network. The page then says what to change: show the name of the router's 2.4 GHz Wi-Fi during the setup, or use the Tapo app.
- What was seen is kept in `/var/lib/secure-home/first-setup.json`, without passwords.

**If all cameras use the router**, turn off the laptop's own camera Wi-Fi with **Turn off** under **The Wi-Fi this laptop makes**. It stays off after a restart and an update, and **Turn on** brings it back with the same name and password. Cameras that still use it stop recording until they are moved, so the page asks first.

What happens depends on the Wi-Fi cards, and the page says which applies before you connect:

1. **A second USB Wi-Fi adapter**, besides the one that listens, is used for the router. Nothing else changes.
2. **A built-in card that can do both** joins the router and keeps the camera Wi-Fi. Both then share one channel. When the router changes its channel, the camera Wi-Fi follows, and the cameras drop out for up to a minute. The router needs to offer 2.4 GHz on channels 1 to 11. Setting it to a fixed channel avoids the changes.
3. **A built-in card that can only do one** needs your consent to turn the camera Wi-Fi off. All cameras then have to use the router. **Disconnect** brings the camera Wi-Fi back as it was.

Many Atheros cards can do both, and Realtek's RTL8723BE can't, going by their Linux drivers. A network cable to the router avoids all of this.

- **If it doesn't work,** such as after a wrong password, everything goes back to how it was, and the page says why.
- **Afterwards** the computer connects by itself after a restart, and tries again every minute while the router is off. With one card for both, the cameras drop out for about 10 seconds when the router goes off.
- **Reserve its address** in the router's settings, because phones and the TrueNAS use it. A camera with a new address is found again by itself within about 5 minutes.
- **What the router's network can reach** is only the phone app's service, which needs a code. Devices there can't reach the cameras on the camera Wi-Fi, and those cameras can't reach them.
- **Devices on your router** don't count as unknown in the Wi-Fi watch.
- **The password** is stored on this computer, like the camera Wi-Fi's.

## Phone app

The Android app in [`android/`](../android) shows alerts and video on a phone. It works while the phone is on the same network as this computer, such as its camera Wi-Fi or your router, and needs no internet and no account there. [Tailscale](#away-from-home) makes it work anywhere.

To connect a phone, choose **Connect a phone** on the System page and follow the three steps. The code works once, for 10 minutes. **Remove** on the same page cuts a phone off at once.

- **What a phone can reach.** Only `secure_home/phones.py` on port 8790, which runs without administrator rights: alerts, pictures, recordings and live video. No settings and no other page. The firewall accepts it only from private networks.
- **How it is protected.** The connection is encrypted, and the app accepts only this computer's own certificate. The code proves both sides to each other, so nobody in between can listen in.
- **What a stranger on the Wi-Fi can do.** Not connect without a code. The service also limits how many connections one device can hold, so that it can't easily keep your phone's alerts out.
- **Silent mode.** Turning it on at the screen sends the phones a notice, so nobody can do that quietly.
- **Whether alerts arrive.** The System page shows which phones are listening now, and **Send a test alert** tries the whole way: the screen, its sound and the phones.
- **One live view at a time.** Opening a camera on a phone ends the view on the screen or on another phone.
- **The cameras' own logins.** A phone on this Wi-Fi is on the same network as the cameras. The app never contacts them, and they ask for their own password.

## Away from home

Turn this on under **Away from home** on the System page, scan the code with the phone and sign in to [Tailscale](https://tailscale.com), or make an account there. Install the Tailscale app on the phone with the same account, and open the Secure Home app once while the phone is on this computer's network. After that, alerts, recordings and live video work wherever the phone has internet.

- **How it is protected.** Tailscale encrypts everything between this computer and the phone. The app's own encryption and its connection code still apply inside it. Tailscale the company sees which of your devices are online, and not what they send. Nothing is opened to the internet.
- **What it reaches.** Only the phone app's port, 8790. Not the dashboard, the cameras or other computers here. Cameras can't reach your phones either.
- **It ends by itself.** Tailscale signs a device out after some months. The page shows when, and a phone alert comes two weeks before. To prevent it, turn off key expiry for this computer on Tailscale's website.
- **It needs internet** at this computer. Without it, phones at the farm still get alerts.
- **Turn off** signs this computer out and forgets the account.

The program is built from Tailscale's own source, without the parts that aren't needed here. New versions come with updates of Secure-Home. Tailscale's Personal plan is free for non-commercial use only.

## PIN for changes

Without a PIN, anyone at the screen can change everything. Set one under **PIN for changes** on the System page. Watching, marking alerts as seen and playing sounds stay open. Everything else asks for it: silent mode, phones, cameras, settings, deleting and shutting down. The camera Wi-Fi's password and the code for a new phone are hidden too. It stays unlocked until 10 minutes after the last change.

Five wrong PINs send an urgent phone alert and block the next tries for 5 minutes. **I forgot it** removes the PIN 24 hours later and tells the phones at once, so an intruder gains nothing by it.

It doesn't protect Frigate's own pages in Full mode, the power button, or the drive if the computer is stolen.

## Wi-Fi watch

The USB adapter listens for phones and other Wi-Fi devices around it. It only receives. It never connects to, or interferes with, anything.

- **Enrolled devices** are shown by name. To enroll a phone, connect it to the camera Wi-Fi, then choose **Enroll** on the Nearby page. Do this only when its owner knows and agrees.
- **Unknown devices** are logged as a visit: time, near, medium or far, and number of signals. The device's address is not saved, so nobody can be identified or recognized on another day.
- **At night** an unknown device turns the screen on, plays a sound, and stays on screen until dismissed.
- Devices using other networks, such as a neighbor's, are ignored.
- Visits are deleted after 14 days. You can change this.

Enrolled people's arrivals are logged with the time, after at least 4 hours away. This is for security, not for timekeeping: leaving is not logged. Tell people so before you enroll them. Removing a person deletes their arrivals.

- **The map** on the Nearby page puts every Wi-Fi and Bluetooth device in range at its likely distance. Choose a device to see whether it is coming closer, its signal over the last 10 minutes, how long it has been here, and what it is. This is kept in memory only, until a few minutes after the device leaves.
- **What a device is.** The page says how sure it is. Certain: a person or device you added, and your own cameras, by their address. Probably: what a Bluetooth device says it is, such as a watch, a tracker tag, headphones or a drone, or a phone, tablet or laptop that hides its address. Otherwise it says it can't tell. The maker comes from the address, or from what the device says itself. Many phones give neither, and strangers' phones are never recognized from an earlier visit. You can give your own Bluetooth equipment a better name from the map.
- **Conclusions** stand above the map: an unknown device that is coming closer, movement on a camera within 5 minutes of a new device, something new by Wi-Fi and Bluetooth at once, and more unknown devices than usual at this hour. What is usual is learned from the same hour on at least 5 earlier days. At night, a device that starts coming closer raises one more alert. Coming closer (10 points) and an unusual hour (5 points) also count in an incident's score. No alert is held back because something seems normal.
- **Counts.** The most devices at once in each hour, kept for four weeks to learn what is usual, and how many other networks use each Wi-Fi channel. These are numbers only, without names or addresses.

One adapter cannot tell direction, and distance is rough: a device shown at 50 ft can be anywhere from about 20 to 120 ft away. A phone can count as several signals, because phones change the address they send, and a phone with Wi-Fi off is not heard at all.

## Camera protection

The same adapter also guards the camera network. It still only listens. The result is on the Nearby page, under "Camera protection".

| Notices | How | Alert |
|---|---|---|
| **Attack** | 10 or more forged-looking disconnect messages for the camera network within 10 seconds, or 40 new networks within a minute | Any hour |
| **Camera network not heard** | Its announcements stop, or fall below a quarter of normal, for over a minute. Can be jamming, a power cut or a fault. The adapter is restarted first, to rule that out | Any hour |
| **Copy of the camera network** | Another transmitter uses its name, or its address | Any hour |
| **Quiet camera** | A camera left the network for over 30 minutes, with the likeliest reason: battery, weak signal or neither | Only if it went quiet around an attack, or at night with an unknown device near |
| **Unknown hotspot** | A new network that is strong enough and stays for 20 seconds. Can be a vehicle or a phone | Never by itself |

Alerts turn the screen on and play the sound without internet. Phone alerts need the Bluetooth sensor's files. The Android app loses its alerts while the camera Wi-Fi is jammed, and says after three minutes that it lost the laptop. An ntfy address also works then, if the internet doesn't depend on the attacked Wi-Fi. Silent mode holds all of them back.

If a separate access point or router makes the camera network, enter its name on the Nearby page and mark your own transmitters there. Copies are reported only after that.

What it misses:

- **Everything on 5 GHz and cellular**, including hotspots and jamming there.
- **Short or slow attacks.** The adapter is on the camera network's channel about 60% of the time. An attack on that channel that lasts a few seconds, or sends only a message every few seconds, can go unnoticed.
- **Whatever is out of its range.** Jamming next to a far camera may not reach the adapter. The camera then shows as quiet after 10 to 30 minutes.
- **The first minutes.** After each start or change of settings it learns for a few minutes what is normal, and for 10 minutes which networks belong to the area.
- **Who did it, and where.**

It notices attacks but cannot stop them. A wired camera at the most important place keeps recording through one.

Names and addresses of other people's networks are compared in memory and never saved. Log entries are deleted together with the visits, after 14 days unless you change it.

For other programs, the log is `/var/lib/secure-home/wifi-events.json`.

## Let a TrueNAS run the cameras

If a TrueNAS is always on, it can notice movement, record and alert by itself, so that this computer can be off. The cameras have to be on your router, not on this computer's own Wi-Fi. Install the [TrueNAS app](../truenas/command/README.md) first. Then open **System > TrueNAS > Let the TrueNAS run the cameras** and enter its address and a code from its page.

Until the TrueNAS has taken over every camera, this computer goes on recording. After that it no longer connects to them, because a camera only takes one connection. It gets their clips, movement and live video from the TrueNAS, so everything here works as before, and it passes the alerts of its own sensors on. Cameras that you add or remove here are added or removed there.

**Stop** ends that. If the TrueNAS still runs the cameras, they are removed here. If you turned that off on its page before, this computer runs them again.

## Copies on a TrueNAS

If this computer is stolen or breaks, its clips are gone with it. A small app on a TrueNAS can keep a second copy. [Install it there first](../truenas/copies/README.md), then enter the address of the TrueNAS and the code from the app's log on the System page.

- **When.** Each Tapo clip is copied a few seconds after it is saved. Clips that are already here are copied too.
- **Incident reports.** About 10 minutes after an incident ends, a report follows: what each sensor noticed, plates and exact times, as in the copy for the police and also without the names of workers. Movement by itself gets none. A note or a late clip makes a new version, and the older one stays there too. An app installed on the TrueNAS before 30 December 2026 takes clips only, and the System page says so.
- **After an outage** of the TrueNAS or the network, copying catches up by itself, with the newest clip first.
- **When it fails**, the System and Watch pages say so at once. After an hour a phone alert follows, but not at night or in silent mode.
- **What a thief can do with this computer.** Its key can only add clips. It can't show, change or delete the copies. After a theft, stop the app on the TrueNAS, so that nothing can be added either.
- **Not copied:** Frigate's own recordings in Full mode, except those of incidents you keep, and cases.

This computer needs to reach the TrueNAS over your own network, by cable or over [your router's Wi-Fi](#your-routers-wi-fi). An internet connection through a phone doesn't reach it.

## Plates and faces from a TrueNAS

In Lite mode this computer is too slow to read plates and faces. A TrueNAS that runs [Secure-Home's Frigate app](../truenas/README.md#plates-and-faces-for-a-laptop) can do it. This computer turns each clip into a video for it, and adds what it finds to the incidents, cases and vehicles here.

1. Install that app and make an account in it with the viewer role.
2. On the System page, under **Plates and faces**, enter the address of the TrueNAS and that account.
3. In the app's `settings.env`, write this computer's address after `NETBOOK=` and `on` after `PLATES_AND_FACES=`. Then stop and start the app.
4. For names instead of "unknown person", add faces of family and workers in the app, under **Face Library**.

While the TrueNAS is off, clips are recorded, shown and copied as before. It looks through the waiting ones when it is back. A clip that made way for newer ones by then is not searched.

Only the address you enter may ask this computer for the video. The video itself is not encrypted, so use this on your own network. Finding a plate or face usually takes less than a minute after the clip ends. It never delays the alert for movement.

## Incidents

The Incidents page joins what the cameras, plates, Tapo clips, Wi-Fi and Bluetooth noticed around the same time into one incident, with one timeline and a score from 0 to 100.

- **Case file.** Each visit opens with a short summary of what all sensors noticed together: unknown people and vehicles, plates, nearby devices, the order of places, and the people you enrolled with how each was recognized. It shows the clearest pictures, with faces and plates close up. **Start a case with this** fills in a new case. Face pictures need this repository's own build of Frigate with at least one enrolled person.
- **Score.** Fixed rules add points for what happened, where and when. The page lists the rules, and the points behind each score. 35 or more means check the cameras, and 60 or more is high. It rates the situation, never a person's looks or identity.
- **Set it up.** On the Incidents page, choose **Settings**. Name where each camera is, and tick the places where valuables are kept. Leave out cameras that face a public road. You can place each spot on a rough map.
- **Alerts.** In your alert hours, an incident that reaches 35 turns the screen on and sends a phone alert. So does an unknown person, even one who scores less by day, and again if somebody new comes 30 minutes later. If a camera saw only animals, the phone lists that without a sound. At 60 it sends an urgent one at any hour. Silent mode stops both.
- **Late signals.** Tapo clips can arrive many minutes late. They are put back at the time they were recorded, and the score is worked out again.
- **Known people** lower the score a little, but not at night at a place you marked.
- **Movement alone stays low**, because it is mostly animals and weather.
- **Deleted on a schedule.** Incidents go after 7 days, or sooner if the Wi-Fi or Bluetooth log is kept for less. **Keep this incident** copies its clips and pictures, and they stay until you choose to stop keeping them.
- **For the police.** A kept incident can be copied to a USB stick as one zip file, with a report, a spreadsheet, the clips and pictures, and a checksum for each. It gives the first time and the reason wherever a time was corrected. It leaves out the score, and names of workers unless you include them.

Signals are joined because they are close in time. That doesn't prove they are connected. Between incidents only license plates are compared, so the page can't say that a person came back.

In Control screen mode, Frigate on the other computer asks for an account. Make one there with the viewer role and enter it under **Settings**. Tapo cameras need the same name in both places, or the times of their replayed clips can't be corrected.

## Vehicles

In Full mode, with this repository's own build of Frigate and plate reading turned on, each license plate has its own page. It gathers everything that was saved about that plate: every visit with the time, camera, picture, close-up of the plate and video, the color, make and model, and the incidents and cases it is in.

- **Name and notes.** Write who it is, such as a worker or a feed delivery. Tick **I know this vehicle**, and it no longer starts an incident. A copied plate would pass too, so check the pictures now and then.
- **Misread plates.** The page shows how sure each reading was, and offers plates that look alike side by side. Join a wrong reading to the right page, and later readings with the same mistake go there too. One visit can also be corrected on its own. Joining and correcting can be undone, and a copy for the police says what the camera read.
- **The past.** The first start after the update brings in the visits that Frigate and the incidents still have.
- **Kept for 90 days.** **Settings** changes that, from 1 day to 2 years. Names and notes stay until you delete them, and visits in an incident or case you keep stay as long as it does.
- **Only your own cameras.** Nothing is looked up, and no owner of a plate is searched for. Leave out cameras that face a public road.

How well plates are read, measured with 1,040 short clips made from photos of real US plates, sent through the same video compression as a Tapo camera at 2 Mbps. Night, blur and angles were simulated, and no real camera was used. Plate widths are for the camera's full picture, and the distances are estimates. They hold for the Tapo C425 (2560 pixels wide) and for the C410, whose picture is smaller (2304 pixels) but shows a narrower view.

| Plate in the picture               | Read right before | Read right now | Wrong now |
| ---------------------------------- | ----------------- | -------------- | --------- |
| 110 pixels (about 10 ft), day      | 72%               | 92%            | 4%        |
| 80 pixels (about 14 ft), day       | 58%               | 86%            | 4%        |
| 60 pixels (about 18 ft), day       | 44%               | 74%            | 16%       |
| 45 pixels (about 24 ft), day       | 0%                | 16%            | 14%       |
| 110 pixels, night                  | 40%               | 62%            | 8%        |
| 80 pixels, night                   | 14%               | 40%            | 4%        |
| 80 pixels, turned 40 degrees       | 45%               | 78%            | 10%       |
| 80 pixels, turned 55 degrees       | 8%                | 45%            | 8%        |
| 80 pixels, slightly blurred        | 42%               | 82%            | 8%        |
| 80 pixels, blurred by speed        | 0%                | 2%             | 12%       |
| 80 pixels, video at 500 kbps       | 30%               | 65%            | 5%        |
| 80 pixels, 720p video at 500 kbps  | 18%               | 50%            | 18%       |

The plate models are trained by others on many photos, possibly including some of these, so new plates may be read a little less well. On plates with their characters reordered, which no model has seen, the new models still read clearly more than the old ones.

Nearly every wrong reading differs by one character. To read plates of moving vehicles, or from farther away, use a camera zoomed in on one gate, with a fast shutter and its own infrared light.

A plate that is clear to the quick plate model is not given to the thorough one, which takes seven times the processor time. In a repeat of the test above, that took 30 to 45% less processor time per vehicle by day and 10% less at night, and read as many plates right.

## Faces

Naming people is off on the laptop and on in the Windows app. It only names people you add yourself, and everyone else stays unknown. Add 5 clear photos of each person from the front, by day.

Measured with public photos of people, shrunk to the size of a face in the camera's picture and sent through video compression. Night was simulated, five people were enrolled each time, and up to 4 looks were given per visit. No real camera was used. Each number is the share of visits on which a person was named right.

| Face in the picture | Before | Small model | Large model (Windows app) |
| ------------------- | ------ | ----------- | ------------------------- |
| 55 pixels, day      | 90%    | 100%        | not measured              |
| 30 pixels, day      | 43%    | 97%         | 100%                      |
| 55 pixels, night    | 10%    | 70%         | 85%                       |
| 40 pixels, night    | not measured | not measured | 65%                  |

A face is about half as wide as a license plate, so 55 pixels is about 10 ft from a Tapo C410 or C425 in its full picture, and 5 ft in the smaller 1280 pixel one. These are 20 to 30 visits for each number, so they can be off by 10 to 20 points. In the same tests the new models named none of 660 visits of strangers, and the old one named 1 of 540. A stranger can still be named by mistake, more so when relatives of theirs are enrolled, so check the picture before you act on a name.

Each look takes about 0.03 seconds of one processor core with the small model, half of what it was, and about 0.6 seconds with the large one. Nothing runs while nobody is in view.

## Cases

The Cases page is for vehicles and people that keep coming back. It charts the hours, nights and places where incidents start.

- **Unfamiliar vehicles that came back.** In Full mode, with this repository's own build of Frigate, a vehicle is listed when its unfamiliar plate is read on two visits at least 3 hours apart. Plates can be misread, so compare the pictures.
- **Newest visits.** Every visit that reaches 35 points gets its own case file by itself, and the six newest that are in no case are shown here. They are deleted on the incidents' schedule unless you keep them.
- **Suggestions.** When a plate from a case is read on another visit, the page asks whether that visit belongs to the case. Nothing is added until you say yes.
- **Case files.** You start a case for a vehicle, an unknown person or something else, and choose its incidents yourself. It holds the pictures, times, places, description, losses, police case number and notes.
- **Alerts.** The plate in an open case adds 45 points when a camera reads it again, which sends an urgent phone alert unless silent mode is on.
- **For the police.** A case can be copied to a USB stick with all its incidents. The copy says that you put them together.
- **Kept only while needed.** A case asks for a review after 90 days. Deleting it also lets go of the incidents that only the case was keeping.

People who agreed to it are recognized by face, phone or tag. The faces, phones and Bluetooth devices of anyone else are never matched between incidents, and no stranger gets a lasting profile automatically. A wrong match could point at a neighbor, a worker or a visitor. A case is a reason to call the police, never to confront anyone.

## On a TV

Connect a TV to the HDMI port and it opens a page of its own within about 10 seconds. Nothing on it has to be pressed, so it needs no mouse, keyboard or remote. The laptop's own screen keeps the dashboard, and unplugging the TV brings everything back to how it was.

- **When nothing is going on** it shows the time, the latest picture of every camera with its age, the last activity, and which camera or sensor needs attention. The pictures are not live, because live video drains the cameras' batteries.
- **When a camera notices movement in your alert hours** the top turns red and the live video opens by itself. After that the recorded clip plays three times and stays as a picture.
- **Every other alert** appears the same way, with what to do. After 10 minutes the page goes back to the cameras and names the alert at the top until somebody marks it as seen on the laptop or it ends.
- **The alert sound** plays on the TV and on the laptop. The TV's own volume decides how loud it is there.
- **The TV stays on**, because one that loses its picture can switch itself off, and somebody would have to press its button. The picture moves by a few dots every 5 minutes.
- **Silent mode** shows a bright band on the TV too. It is turned off at the laptop.

Live video opens on the TV instead of the laptop, because only one view can be open. The TV gets 1920x1080 at most. A computer without a screen of its own shows the dashboard on its HDMI screen, as before.

## Power and processor use

- Detection looks at 5 small pictures a second. Video is saved without converting it.
- Without motion, nothing is kept.
- After 10 minutes without use the dashboard stops its video, and the screen turns off. With a TV connected both screens stay on, and the laptop's shows a black page.
- Docker and Frigate are not started in Lite and Control screen mode.
- Closing the lid does not stop it.

## Health

The Health page shows how everything is doing, and a week of battery and temperature. It is checked every minute.

- **Each camera:** when it last answered, battery, temperature, Wi-Fi signal, and how its video arrived in the past day: how much came whole, broke off or never came, the wait for the first picture, and the longest gap.
- **This computer:** processor temperature and load, memory, storage, faults and wear of the drive, and programs that stopped.
- **Copies on a TrueNAS:** what is waiting, and how fast the last clip went.

A phone alert comes once for what needs somebody: a camera that is too cold, too hot, low or offline, and a computer that is too hot, too cold, almost full, missing a program or with a failing drive. It waits until something has lasted 3 minutes, and until morning. Only an offline camera, and a computer that is about to switch off from heat, are said at night.

| Limit | Where it comes from |
|---|---|
| Cameras work from -20 to 45 °C (-4 to 113 °F) and charge from 0 to 45 °C (32 to 113 °F) | [TP-Link, C410](https://www.tp-link.com/uk/products/details/tapo-c410.html). The C425 has the same limits. Below freezing the solar panel can't charge the battery |
| Room of the computer from 5 to 35 °C (41 to 95 °F) | [Asus](https://www.manualslib.com/manual/420823/Asus-S400ca.html?page=8), from the manual of another laptop of theirs |
| Processor | What the processor itself reports, otherwise 90 °C, the limit of the [Celeron N3060](https://www.intel.com/content/www/us/en/products/sku/91832.html) |

Only temperatures that a device reports are shown. A camera's is measured inside its battery, when it is awake anyway, so this never wakes a camera. Whether a C410 or C425 reports one is not known yet: it was seen on a [C420](https://github.com/JurajNyiri/pytapo/issues/105). Inside the Windows app there is no temperature of the PC, because Windows does not pass it on.

The days until a battery is too low are a guess from how it fell in the past 3 days.

## Upkeep

- If the computer freezes, it restarts by itself, usually within a few minutes. A program that stops is started again within seconds.
- If the battery runs empty, the computer stays off when the power returns, unless its BIOS has a setting such as "Restore on AC power loss". Many laptops don't have one.
- Security updates install by themselves. If one needs a restart, it happens at 12:00.
- An update brings the Ubuntu packages of the day it was built. Newer security updates then install again by themselves, which needs internet.
- For repairs, press Ctrl+Alt+F2 and sign in as `owner` with the maintenance password. Ctrl+Alt+F1 goes back.
- Anyone at the netbook can watch the cameras, and change everything unless you set a [PIN](#pin-for-changes). Keep it somewhere locked.
- The stick holds camera and Wi-Fi passwords and is not encrypted.
- USB sticks wear out from constant recording. A small USB SSD lasts longer.

## Build the image

On Ubuntu or Debian, with `tapo-bridge/` in this repository:

```sh
sudo apt install golang-go debootstrap e2fsprogs dosfstools mtools fdisk squashfs-tools xorriso xz-utils
sudo ./build.sh
```

The results are `build/secure-home.iso`, the installer, and `build/secure-home.img.xz`, which runs from the stick. Set `ISO_ONLY=1` for the installer only. The build only writes to its own folder.

Set `SIGNING_KEY` to the private key file to make an `.iso` that can also update installed computers. The key belongs to `secure_home/update-key.pem` and must never be in this repository. Without it, the `.iso` can still install Secure-Home. For a version that others will use, build in a new, empty folder, so that it gets the newest Ubuntu packages. See `secure_home/signed.py` for how a version is checked, and `secure_home/update.py` for how it is put on the drive.

Tests: `pip install pyyaml ruamel.yaml cryptography`, then `python3 -m unittest discover -s tests` in this folder.

## What has been tested

All of this ran in a virtual machine, with simulated Wi-Fi cards. No real netbook, Alfa adapter, Bluetooth sensor or Tapo camera has been used yet.

| Works | |
|---|---|
| Start from USB | Older BIOS, 64-bit UEFI with Secure Boot on, and 32-bit UEFI |
| First start | All questions, and the system grows to fill the stick |
| Install on a drive | From the `.iso`, on an empty drive and on one with Windows partitions. A memory card in the same computer was not offered. The dashboard opened afterwards without the stick |
| Update | From the version of 24 December, started from the stick, with older BIOS and with 64-bit UEFI and Secure Boot. Then from the dashboard, with the `.iso` copied on a FAT32 stick. Clips, cameras, phone and passwords were kept |
| Update that fails | A faked and a damaged one were refused. After losing power during the installation, losing power during the first start and a version that could not start, the old one came back |
| The computer's own drive | Unchanged after running from the stick |
| Lite mode | On an emulated Intel Atom without AVX. About 640 MB of memory in use |
| Clips | H.264 and H.265 clips play in the dashboard |
| Control screen mode | With a stand-in web page in place of Frigate |
| Camera Wi-Fi | A simulated camera joins, gets an address and the time, and its internet can be blocked |
| Losing power | With a simulated battery and plug, the phone alert was ready 14 seconds after unplugging |
| Restart after a freeze | With a simulated Intel chipset, after a full freeze and after a kernel crash |
| Copies on a TrueNAS | With the real app in Docker on an ordinary computer, including an outage in the middle of a clip. On the installed system, the copying starts once the TrueNAS app is connected, and a clip arrived there unchanged |
| Sounds page | On the installed system with a simulated sound card, whose recording was not silent |
| TV | With two pretend screens and cameras on an ordinary computer: connecting, disconnecting, live video and the clip |
| Wi-Fi watch | An unknown phone at night raises an alert, and its address is not saved. A joined device does not |

| Not tested | Why |
|---|---|
| Full mode | Frigate could not be downloaded where the image was made. Only the check that decides if a computer can run it was tried |
| Copies with TrueNAS itself | None was available |
| Sound from a real laptop's speaker | Needs the real equipment |
| A real TV, its sound, and the laptop's HDMI port | Needs the real equipment |
| Update with 32-bit UEFI or in Full mode | Not tried |
| Install on eMMC storage | The virtual machine cannot imitate it. Many small laptops have it |
| Wi-Fi range, battery use and heat | Needs the real equipment. The Health page was only tried with pretend cameras and temperatures |
