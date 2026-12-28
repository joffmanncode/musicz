<p align="center">
  <img src="docs/mascot.gif" width="128" alt="the musicz arrow, impatiently waiting">
</p>

<h1 align="center">musicz</h1>

<p align="center">
  <b>Your music library, sorted.</b><br>
  A desktop app for Windows and Mac that organizes your music into clean Artist / Album folders,<br>
  keeps your USB sticks in sync, and is guarded by a very impatient arrow.
</p>

<p align="center">
  <a href="https://github.com/joffmanncode/musicz/releases/latest"><b>⬇ Download the latest version</b></a>
</p>

<p align="center">
  <img src="docs/screenshot.png" width="760" alt="musicz window">
</p>

## What it does

- **Organizes your library**: every song goes into `Artist / Album / 01 - Title.mp3`, with proper tags (title, artist, album, track number). Albums are looked up on Deezer and MusicBrainz, and editions, remixes and live versions are kept apart.
- **Add anything in one box**: type or paste artists, albums or songs, one per line. If a name could mean several things ("Discovery"), it asks which one you meant.
- **Live song list**: each song shows its status (Waiting, Searching, Downloading %, Done, Retry later, Missing), source and quality.
- **Missing tab**: songs that can't be found get *Bandcamp* and *Beatport* buttons so you can buy them, and **Add bought files…** tags and sorts what you bought.
- **USB sync**: plug in a USB stick and musicz offers to organize it, copy your library to it, and copy anything that's only on the stick back to your computer. Nothing is ever deleted: duplicates go to a `_duplicates` folder.
- **The arrow**: it taps impatiently when idle, looks around while searching, points at what's downloading, and flies full speed into errors.
- **Installs and updates itself**: one file installs musicz like a normal app (Start menu, Settings → Apps). New versions from this page are offered automatically.

## Install

**Windows**
1. Download `musicz.exe` from the [latest release](https://github.com/joffmanncode/musicz/releases/latest).
2. Open it and press **Install**. No admin password needed.
3. If Windows SmartScreen or your antivirus warns about an unknown app, that's because musicz isn't code-signed (that costs money every year). It's built from the code on this page by GitHub Actions.

**Mac** (Intel and Apple-chip Macs)
1. Download `musicz-mac.zip` from the [latest release](https://github.com/joffmanncode/musicz/releases/latest) and double-click it to unzip.
2. Drag **musicz.app** into **Applications**.
3. The first time, **right-click → Open → Open** (macOS asks because the app isn't from the App Store).

To uninstall: Windows → Settings → Apps → musicz → Uninstall (or *More ▾ → Uninstall musicz…*). Mac → drag musicz to the Trash. Your music is never touched.

## Good to know

- To fetch songs you add, musicz uses [slskd](https://github.com/slskd/slskd), a client for the Soulseek peer-to-peer network, and asks for a Soulseek account the first time it opens. You're responsible for what you download: please respect the copyright rules where you live and support the artists you love (that's what the Bandcamp and Beatport buttons are for).
- Album lookups use the public [Deezer](https://developers.deezer.com/) and [MusicBrainz](https://musicbrainz.org/) APIs. You can give MusicBrainz a contact email in *More ▾*, as they ask apps to do.
- Settings, your song list and your login stay on your own computer.

## Building it yourself

Every published release is built automatically by [GitHub Actions](.github/workflows/build.yml) on Windows and macOS and attached to the release. To build locally on Windows: install Python 3.12, then

```
pip install pyinstaller slskd-api mutagen requests
python make_version_info.py
python -m PyInstaller --onefile --windowed --noupx --name musicz --icon musicz.ico --add-data "musicz.ico;." --version-file version_info.txt music_bot_app.py
```

---

<p align="center"><sub>made by <a href="https://github.com/joffmanncode">@joffmanncode</a> · feedback and ideas welcome in <a href="https://github.com/joffmanncode/musicz/issues">Issues</a></sub></p>
