# All Secure-Home files, version 2026.12.31.0358

1. [Download the ZIP](https://github.com/triedtrueconsulting/secure-home/archive/refs/heads/downloads.zip), about 500 MB. No sign-in is needed.
2. Right-click the downloaded file and choose **Extract All**.
3. In the new folder, open `make-iso.bat`. If Windows warns, choose **More info**, then **Run anyway**. It joins the pieces into `secure-home.iso` and checks the result.
4. Follow `START-HERE.txt`. **The laptop only needs an update:** copy `secure-home.iso` onto a USB stick, plug it into the running laptop, and choose **Look for an update on a USB stick** on the System page. Clips and settings stay.

| File | For |
|---|---|
| `secure-home.iso` (made in step 3) | the ASUS laptop |
| `secure-home.yaml` | TrueNAS: runs the cameras, so that the laptop can be off, with alerts and video in a browser and on phones |
| `secure-home.apk` | the Android phone |
| `secure-home-plates-faces.yaml` | TrueNAS: plates and faces, optional |

## Windows 10

The installer is a download of its own: [Windows installer 1.5.2 (ZIP)](https://github.com/triedtrueconsulting/secure-home/archive/05e4323fded27c5679ea8549792b48fe7037d75a.zip), about 440 MB. Extract it like the other one and open `make-windows.bat`. It makes `Secure-Home-Setup-1.5.2.exe`. `START-HERE-WINDOWS.txt` has the next steps. It sets up new cameras without the Tapo app. It also updates an older version, and recordings and settings stay.

## TrueNAS or phone only

The `station` folder holds the camera program that the TrueNAS app downloads by itself. You don't need to open it.

For the TrueNAS or the phone alone, open that file above and copy or download just that one.
