# All Secure-Home files

Start with the Windows PC, then the TrueNAS, then the phone. `START-HERE.txt` has the steps.

## 1. Windows 10 PC, the main computer

[Windows installer 1.6.1 (ZIP)](https://github.com/triedtrueconsulting/secure-home/archive/ce59f3ce4c19b1c36b1dca8cdcc50bd9b0b79443.zip), about 440 MB. No sign-in is needed.

1. Right-click the downloaded file and choose **Extract All**.
2. In the new folder, open `make-windows.bat`. If Windows warns, choose **More info**, then **Run anyway**. It makes `Secure-Home-Setup-1.6.1.exe`.
3. Open that file. `START-HERE-WINDOWS.txt` has the next steps. It also updates an older version. Cameras, recordings and settings stay.

## 2. TrueNAS

[secure-home.yaml](https://github.com/triedtrueconsulting/secure-home/blob/downloads/secure-home.yaml) is one app for everything. It takes over the cameras while the PC is off, reads plates and faces, and shows alerts and video in a browser and on phones. Press **Copy raw file** on that page and paste the text into TrueNAS under **Apps > Discover Apps > Install via YAML**. Part 2 of `START-HERE.txt` has the steps.

The `station` folder holds the programs that this app downloads by itself. You don't need to open it.

## 3. Android phone

[secure-home.apk](https://github.com/triedtrueconsulting/secure-home/raw/refs/heads/downloads/secure-home.apk)

## Only if you use a laptop

1. [Download the ZIP](https://github.com/triedtrueconsulting/secure-home/archive/refs/heads/downloads.zip), about 500 MB, and extract it. It also holds the TrueNAS and phone files.
2. In the new folder, open `make-iso.bat`. It joins the pieces into `secure-home.iso`, version 2026.12.31.0358, and checks the result.
3. Follow part 4 of `START-HERE.txt`. A laptop that already has Secure-Home only needs an update, and its clips and settings stay.
