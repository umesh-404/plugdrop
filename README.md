<p align="center">
  <img src="docs/hero.webp" alt="PlugDrop on Windows, showing the photo library of the iPhone beside it" width="100%">
</p>

<p align="center">
  <a href="https://github.com/umesh-404/plugdrop/releases/latest"><img src="https://img.shields.io/github/v/release/umesh-404/plugdrop?label=download&color=0071e3" alt="Latest release"></a>
  <img src="https://img.shields.io/badge/Windows-10%20%7C%2011-0071e3" alt="Windows 10 and 11">
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-GPL--3.0-0071e3" alt="GPL-3.0"></a>
</p>

Windows shows an iPhone as folders with names like `103APPLE`. PlugDrop shows it the way you know it: your albums, favourites, Live Photos and files. Copy what you want to your PC, send files back, and use the iPhone from your PC's screen and keyboard, over a plain USB cable.

No cloud, no account, no jailbreak, and nothing to install on the iPhone.

## Download

**[Get PlugDrop for Windows](https://github.com/umesh-404/plugdrop/releases/latest)**, open `PlugDrop-Setup`, and it starts by itself a few seconds later. No administrator rights needed.

You also need:

1. **[Apple Devices](https://apps.microsoft.com/detail/9np83lwlpz9k)**, Apple's free app from the Microsoft Store. It brings the USB service that PlugDrop uses. Open it once.
2. A cable. The first time you plug in, unlock the iPhone and tap **Trust**. Every iPhone or iPad asks this once. With several plugged in, choose one in the sidebar.

> Windows may warn that the publisher is unknown, because the installer isn't signed with a paid certificate. Choose **More info**, then **Run anyway**. Each release on GitHub shows the installer's SHA-256 checksum, so you can check your copy.

## What it does

### Your real albums, in the right order

Folders, favourites, media types and everything you haven't copied yet. It follows Windows' light or dark look.

![Albums](docs/albums.webp)

### Pick many at once

Click **Select**, then click or drag across photos. Ctrl, Shift and Ctrl+A work too. Ctrl+C copies the originals, ready to paste in File Explorer or an editor.

![Selecting photos](docs/select.webp)

### Find a trip by its dates

Choose a day, a month, a year or any range, in the library or inside an album. Then copy just that.

![Choosing dates](docs/dates.webp)

### Originals, with everything in them

Files are copied byte for byte, so location, HDR, depth and camera data stay as they were, and so do the dates. The iPhone computes a checksum of every file, and PlugDrop compares it with the copy.

Keep the original names, or have the files named by date, time and album, such as `2025-05-13 14.32.10.HEIC`. You see an example before you copy.

If you like, it also saves edited versions, Live Photo videos, captions and albums (as `.xmp`), and a JPEG beside each HEIC.

![Copy options](docs/copy.webp)

### See photos and play videos before copying

4K videos play straight from the phone. Space plays, M mutes, F fills the screen.

![Photo viewer](docs/viewer.webp)

### Files, both ways

The same app folders as under On My iPhone in the Files app. Drop files on a folder to send them to the iPhone. Their created and modified dates come along.

![On My iPhone](docs/files.webp)

### Your iPhone's screen, live (preview)

See the iPhone in the window and use it: click to tap, drag to swipe, type with your keyboard, and copy and paste text between both. It can play the iPhone's sound and save screenshots.

This part is new and has so far been tested only with a simulated iPhone, so please report what doesn't work. It needs iOS 27 or later and **Developer Mode**, which you switch on yourself under Settings, Privacy & Security. Apple allows it only in that mode. Developer Mode weakens some of the iPhone's own protections, so switch it off if you don't use this. Everything else in PlugDrop works without it.

![The iPhone's screen](docs/screen.webp)

### Interruptions don't matter

If the cable is pulled, the copy waits up to 10 minutes, and continues from the same byte when you plug it back in. Start a copy again later and it skips what is already there. It never overwrites a file on your PC.

<details>
<summary><b>More pictures</b>: storage, light look, updates</summary>

![What fills the iPhone's storage](docs/storage.webp)
![Light look](docs/light.webp)
![A new version is available](docs/update.webp)

</details>

## What it can't do

These are limits that iOS sets for every program on a computer.

| Not possible | Why, and what works instead |
|---|---|
| Adding photos straight into the iPhone's library | iOS lets only apps on the iPhone, and Apple's own sync, do that. Send them to an app such as VLC. Then open Files on the iPhone, go to On My iPhone, VLC, select them and tap Share, Save Images. |
| Photos that are only in iCloud | The original isn't on the phone. They are counted and reported. Open them on the iPhone to download them. |
| Files lying directly in On My iPhone, the Downloads folder, iCloud Drive | iOS opens only the folders of apps. Move the file into one of them in the Files app, and it shows up. |
| Hidden photos | Left out on purpose, because the iPhone locks them. |

When sending to the iPhone, a created date can't be later than the modified date; the iPhone then shows the modified date for both. Folders you send get today's date, the files in them keep theirs.

## Speed

The cable decides. Over USB 2, expect about 35 to 40 MB/s, or roughly 45 minutes for 100 GB. Pro models from the iPhone 15 Pro on support 10 Gb/s, with a USB 3 cable rated for 10 Gb/s and a USB 3 port on the PC. PlugDrop itself managed over 800 MB/s in tests with a simulated iPhone.

## Privacy

Everything stays between your iPhone and your PC. PlugDrop only ever reads the photo library. It writes to the iPhone only what you send to an app's folder, and, if you use the iPhone's screen, Apple's developer component.

It asks GitHub whether there is a newer version, when it starts and every six hours. Start it with `--no-updates` to turn that off. An update is only installed when you say so, after its checksum was verified, and never during a copy.

It goes online for one other thing: the first time you open the iPhone's screen, it downloads Apple's developer component (about 20 MB) from GitHub, and Apple's server approves it for your iPhone, which involves the iPhone's chip number.

PlugDrop keeps a log and a list of the photos you already copied in `%LOCALAPPDATA%\PlugDrop`. Uninstalling it under Settings, Apps removes both. Your copied photos stay.

## Building it yourself

You need Windows and [uv](https://docs.astral.sh/uv/).

```powershell
git clone https://github.com/umesh-404/plugdrop
cd plugdrop
uv run python -m plugdrop             # run it
uv run python -m plugdrop --demo      # with a simulated iPhone, no phone needed
uv run pytest                         # test the engine
uv run python -m tests.run_interface  # test the interface in a hidden Edge
uv run python build.py                # make the program and its installer in dist
```

<details>
<summary>How the code is organised</summary>

| File | What it does |
|---|---|
| `device.py` | Connects to the iPhone through Apple's USB service |
| `library.py` | Reads albums and photos from a copy of the photo database |
| `transfer.py`, `copying.py`, `fastlane.py` | Copy to the PC, verify, and continue after interruptions |
| `files.py` | App folders, and sending files to the iPhone |
| `screen.py`, `mirror.py`, `recode.py`, `webtalk.py` | The iPhone's screen, in a process of its own, and converting its video for PCs that can't play HEVC |
| `server.py`, `web/` | The interface, served only to PlugDrop's own window |
| `updates.py`, `installation.py` | New versions, installing and uninstalling |
| `tests/fakephone.py` | A simulated iPhone that can also misbehave: pulled cables, damaged data |
| `tests/fakescreen.py` | The screen of that simulated iPhone |

The iPhone serves the connection that was opened last and lets older ones wait. So `device.py` opens the connections for copying first and those for thumbnails and checksums after them. Keep that order.

To publish a version, change it in `plugdrop/__init__.py` and `pyproject.toml`, run `build.py`, and attach `PlugDrop-Setup-x.y.z.exe` to a GitHub release tagged `vx.y.z`. Installed copies offer it by themselves.

</details>

Bug reports and pull requests are welcome. For a bug, please attach `%LOCALAPPDATA%\PlugDrop\plugdrop.log`.

## Licence

[GPL-3.0-or-later](LICENSE). PlugDrop stands on [pymobiledevice3](https://github.com/doronz88/pymobiledevice3) (GPL-3.0), which speaks the iPhone's language, and on pywebview, Starlette, uvicorn, Pillow and pillow-heif. The typeface is [Inter](https://rsms.me/inter/) (SIL Open Font License).

PlugDrop is an independent project. It is not made, endorsed or supported by Apple. iPhone, Live Photos and iCloud are trademarks of Apple Inc.
