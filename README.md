# Clipz

Clipz remembers the last minute of your game and saves it as a clip when you press a hotkey, or by itself when you make
a play worth keeping. It runs on Windows, macOS and Linux, and your clips stay on your computer: there is no account, no
upload and no tracking.

![The home page of Clipz with the last session, its best play and the favorites](docs/images/home.png)

## Download

| System | File | What it is |
|---|---|---|
| Windows 10 and 11, 64-bit | [Clipz-Setup-4.0.0.exe][win-setup] | Self-contained installer (includes FFmpeg and WASAPI game audio) |
| | [Clipz-4.0.0-windows-x64.zip][win-zip] | The same without installing: unpack it and start `Clipz.exe` |
| macOS 14.4 or newer | [Clipz-4.0.0-macos-apple-silicon.dmg][mac-arm] | For Macs with an M1 or newer |
| | [Clipz-4.0.0-macos-intel.dmg][mac-intel] | For Macs with an Intel processor |
| Linux, x86_64 | [Clipz-4.0.0-linux-x86_64.AppImage][linux-appimage] | Self-contained single file for distributions from 2022 or newer |
| | [clipz-4.0.0-1-any.pkg.tar.zst][linux-arch] | Package for Arch Linux, CachyOS and their relatives |

[win-setup]: https://github.com/dillonjohnson729-byte/Clipz/releases/download/v4.0.0/Clipz-Setup-4.0.0.exe
[win-zip]: https://github.com/dillonjohnson729-byte/Clipz/releases/download/v4.0.0/Clipz-4.0.0-windows-x64.zip
[mac-arm]: https://github.com/dillonjohnson729-byte/Clipz/releases/download/v4.0.0/Clipz-4.0.0-macos-apple-silicon.dmg
[mac-intel]: https://github.com/dillonjohnson729-byte/Clipz/releases/download/v4.0.0/Clipz-4.0.0-macos-intel.dmg
[linux-appimage]: https://github.com/dillonjohnson729-byte/Clipz/releases/download/v4.0.0/Clipz-4.0.0-linux-x86_64.AppImage
[linux-arch]: https://github.com/dillonjohnson729-byte/Clipz/releases/download/v4.0.0/clipz-4.0.0-1-any.pkg.tar.zst

Checksums are in `SHA256SUMS` on the [release page](https://github.com/dillonjohnson729-byte/Clipz/releases/latest).

## First start

### Windows

The installer isn't signed, so Windows SmartScreen may stop it. Choose **More info**, then **Run anyway**. You don't need
administrator rights.

- **Game sound:** Clipz records what you hear automatically through Windows WASAPI loopback — no *Stereo Mix* or virtual
  audio driver is needed. You can also choose a specific loopback device under Settings, Recording.
- **Microphone:** to have your voice in your clips, choose your microphone under Settings, Recording.
- **Picture:** Clipz records the first screen. Set your game to borderless or windowed mode. If clips come out black,
  change "Screen capture" to "Compatible" under Settings, Recording.

### macOS

1. Open the disk image, drag Clipz into Applications and open it from there.
2. The first time, macOS says that it could not verify Clipz, because Clipz has no paid Apple developer signature. Choose
   **Done**. Then open System Settings, **Privacy & Security**, scroll down to "Clipz was blocked" and choose
   **Open Anyway**. You need to do this once for every new version.
3. In the same place, allow Clipz under **Screen & System Audio Recording** (macOS 14 calls it Screen Recording). Allow the
   microphone too if you want your voice in your clips. Then open Clipz again.

If recording doesn't start after an update, remove Clipz from that list and allow it once more.

Clipz records picture, game sound and microphone with Apple's ScreenCaptureKit, so you need no extra sound driver. If that
can't start, Clipz falls back to ffmpeg.

### Linux

Make the AppImage executable, then open it:

```bash
chmod +x Clipz-4.0.0-linux-x86_64.AppImage
./Clipz-4.0.0-linux-x86_64.AppImage
```

The AppImage brings Python, Qt, FFmpeg, hotkeys, notifications and its own screen recorder, so no extra packages are
required.

On Wayland, pictures stay on the graphics card from the screen to the finished video if you have an NVIDIA card. KDE Plasma
records right away; other desktops ask once which screen to share. With AMD or Intel graphics, or on an X11 desktop,
Clipz records too, but [gpu-screen-recorder](https://git.dec05eba.com/gpu-screen-recorder/about/) does it with less work.
Clipz uses it there when it is installed.

On Arch Linux and CachyOS, use the package:

```bash
sudo pacman -U clipz-4.0.0-1-any.pkg.tar.zst
```

To keep the replay buffer running even without the app, run `systemctl --user enable --now clipz.service`.

## Recording and GPU Eco mode

The replay buffer turns on when Clipz opens. It records up to 60 frames per second at the resolution of your screen, with game
sound and microphone on separate tracks.

- **Game-only Eco switch:** open the status panel at the top left (or Settings, Recording) and turn on **Game-only Eco**
  so the graphics card rests at 0% on the desktop until you launch a game.
- **GPU Eco mode:** under Settings, Recording. On Linux, **Automatic** only encodes a picture when the screen has
  changed, so menus and quiet scenes cost the graphics card next to nothing. **Maximum GPU savings** also records at most
  30 frames per second, on every system. While a game is in front, the Clipz window pauses its previews and frees their
  video memory.

## Your clips and command palette

The rail on the left has your clips, your favorites and your games. The strip at the top shows what is being recorded and
the hotkeys for it. Home opens with your last session, its best play and a **Highlight reel** button that joins the
session's plays into one video. Below are your favorites, your best plays and earlier sessions.

Press **Ctrl+K** anywhere in Clipz to open the **Command palette** and jump straight to any action, game, clip or setting.
The search (**Ctrl+F**) understands plays, games, days, tags and smart filters such as `unwatched`, `gold`, `favorites`,
`1080p`, `4k` and `>30s`.

Clips may use 50 GB. When that is full, **Clipz deletes the oldest ones by itself**. Favorites always stay. You can change
both under Settings, Library.

## Hotkeys

| | Windows and Linux | macOS |
|---|---|---|
| Save the last minute | Alt+F10 | Control+Option+S |
| Save the last 30 seconds | Alt+F11 | Control+Option+Shift+S |
| Start or stop a recording | Alt+F9 | Control+Option+R |
| Bookmark this moment | Alt+F8 | Control+Option+B |
| Screenshot | Alt+F7 | Control+Option+P |
| Open or close the overlay | Alt+F6 | Control+Option+O |

**At first these only work while Clipz is in front.** To use them in games, choose "Use hotkeys in games" on the home page.
You can change the keys under Settings, Hotkeys. Clipz has to keep running, but its window can be closed: it stays in the
tray, or in the menu bar on a Mac.

On Windows, macOS, KDE Plasma and desktops with the XDG Global Shortcuts portal (including inside the Linux AppImage),
this works right away with no extra packages. On tiling Wayland compositors without a shortcut portal, you can also bind
the [commands](#commands) of Clipz in your desktop settings. For example in Hyprland:

```ini
bind = ALT, F10, exec, clipz save
bind = ALT, F9, exec, clipz record-toggle
bind = ALT, F8, exec, clipz bookmark
```

Or in Sway:

```ini
bindsym Mod1+F10 exec clipz save
bindsym Mod1+F9 exec clipz record-toggle
bindsym Mod1+F8 exec clipz bookmark
```

## Auto-clipping

Clipz notices which game you play and saves a clip when you make a play that counts. Plays that follow each other quickly
share one clip, named after the best of them. A clip begins 12 seconds before the first play and ends 4 seconds after the
last one.

Your games are listed under Settings, Auto-clipping. For each of them you can tick the plays that count, choose how much is
kept before and after, or turn it off.

![The settings for auto-clipping, with the plays of one game](docs/images/auto-clipping.png)

| Game | Clipped from the start | You can add | What you do once |
|---|---|---|---|
| Counter-Strike 2 | Triple and quad kills, aces, knife kills, bomb defuses | Every kill, headshots, double kills, Zeus kills, round MVPs, assists, deaths, match wins | Restart the game after Clipz has found it |
| Dota 2 | Double, triple and ultra kills, rampages, kill streaks, match wins | Every kill, picking up the Aegis, assists, deaths | Add `-gamestateintegration` to the launch options in Steam |
| Rainbow Six Siege (Windows) | Double, triple and quad kills, aces, clutches | Every kill, headshots, deaths | Keep Match Replay turned on in the game's settings |
| Rocket League (Windows, Linux) | Goals, with aerial, long and overtime goals named as such, hat tricks, epic saves, match wins | Saves, assists, demolitions | Restart the game after Clipz has found it |
| League of Legends (Windows, macOS) | Double, triple, quadra and pentakills, aces of your team, stolen dragons and barons, match wins | Every kill, dragons, barons, assists, deaths | Nothing |
| War Thunder | Every kill, double, triple and quad kills, five or more | Deaths | Type your player name into Clipz |
| Minecraft, Java Edition | Challenges, advancements, player kills | Deaths | Nothing. On servers the game has to be set to English |
| World of Warcraft | Boss kills, Mythic+ runs in time, player kills | Deaths | Turn on advanced combat logging in the game's network settings. Type `/combatlog` in the chat when you start to play |
| Elite Dangerous (Windows, Linux) | Commander kills | Deaths | Nothing |
| F1 25, F1 24, F1 23 (Windows, Linux) | Fastest laps, race wins | Overtakes, collisions | Turn on UDP telemetry in the game's settings, with port 20777 |
| Team Fortress 2, Counter-Strike: Source, Half-Life 2: Deathmatch, Garry's Mod, Day of Defeat: Source | Double, triple and quad kills, five or more | Every kill, deaths | Add `-condebug` to the launch options in Steam |

### How Clipz knows

Clipz never reads a game's memory and never puts code into a game. In the games above it only uses what the game itself
tells other programs:

- **Official interfaces:** Counter-Strike 2 and Dota 2 report through their game-state interface, Rocket League through its
  Stats API, League of Legends through Riot's live data, and F1 through its telemetry. Clipz turns this on by itself
  where a file is needed for it: it puts a small one into the folder of Counter-Strike 2 and Dota 2, and changes the settings
  file of Rocket League. You can switch that off under Settings, Auto-clipping.
- **What the game writes or shows itself:** the log of Minecraft, the combat log of World of Warcraft, the flight journal of
  Elite Dangerous, the console log of the older Valve games, and the battle log that War Thunder shows on your computer.
- **Replays:** Rainbow Six Siege saves a match replay after every round, and Clipz reads your kills from it. So these clips
  only appear when the round is over. While you play it, the replay buffer reaches back five and a half minutes.

### Any other game

You can show Clipz what to look for. Save a clip in which your play can be seen, open the game under Settings,
Auto-clipping, and choose **Show a play**. Then draw a box around a kill line or a word such as "Victory". While you play,
Clipz looks at that part of the screen four times a second and saves a clip when it appears. This takes a few percent of one
processor core.

It works best with something that only shows up for your own plays, such as the kill line with your name. You can try it on
your clip before you save it.

Clipz can also follow a log file with rules of your own, and on Windows, macOS and Linux it can clip automatically when
your microphone hears a sudden burst of excitement above the room's ambient noise.

If nothing is clipped, check that the replay buffer is on. **Diagnostics**, below the settings, shows what Clipz is
listening to and what is missing.

## The overlay

Press Alt+F6 (Control+Option+O on a Mac) in a game to open the overlay, and Esc to go back. It shows the clips and bookmarks
of your session on a line. You can watch a clip, save a new one, take a screenshot, start a recording or turn the replay
buffer off. While you play, a short message in a corner tells you when a play was clipped.

![The overlay above a game, with the clips of the session](docs/images/overlay.png)

The overlay is an ordinary window above your game, like something on a second screen. Nothing is put into the game. Where it
can be seen depends on your system:

| System | The overlay appears |
|---|---|
| Windows | Above borderless and windowed games. Games in exclusive full screen cover it. Since Windows 10 version 2004 it stays out of your recordings. |
| macOS | Above windowed and full-screen games |
| KDE Plasma, Hyprland, Sway, niri and COSMIC, on Wayland | Above windowed and full-screen games, with the Arch package |
| Linux with X11 | Above windowed and full-screen games |
| GNOME and other Wayland desktops, and the AppImage on Wayland | As a normal window that covers the screen. There are no messages in the corner. |

If a game covers the overlay, switch the game to borderless or windowed full screen.

## The editor

![The editor with a part in slow motion and a text](docs/images/editor.png)

- **Cut:** split a clip, remove parts, and give every part its own speed from a quarter to four times. **Smart trim
  action** analyses audio and visual energy to cut straight to the action in any clip from any game, even manual clips
  with no game integration.
- **Frame:** 16:9, vertical 9:16, square or 4:5. Zoom in up to five times, separately for every part, and drag the picture
  to where the action is.
- **Text:** place it with the mouse, and choose on the timeline when it shows.
- **Sound:** set game and microphone separately, add music, fade in and out.
- **Export:** hardware-accelerated video export (with automatic software fallback), a GIF of up to 30 seconds, or the
  sound as MP3. You can keep a video under 10, 25 or 50 MB, or make its picture smaller. Any frame can be saved as a PNG.

If you only shorten a clip, choose between two ways: exact to the frame, or a fast copy without any loss that may begin up to
a second early.

Every change can be undone. An export is always a new file, and the recording itself is never changed.

| Key | |
|---|---|
| Space | Play or pause |
| Left, Right | 5 seconds back or forward, with Shift 1 second |
| Ctrl+Left, Ctrl+Right | Previous or next play |
| `,` and `.` | One frame back or forward |
| I, O | Start or end the clip here |
| S, Delete | Split here, remove this part |
| T | Add a text |
| Ctrl+Z, Ctrl+Shift+Z | Undo, redo |
| Ctrl+S | Export |
| F | Full screen |

On a Mac, use Command instead of Ctrl.

## Commands

The most important things also work from a terminal:

```bash
clipz save                              # save the last minute
clipz save --seconds 30                 # save the last 30 seconds
clipz record-toggle                     # start or stop a recording
clipz bookmark "Nice shot"              # bookmark this moment
clipz screenshot                        # save a screenshot
clipz list --favorites                  # list your clips
clipz trim clip.mp4 --start 5 --end 20  # shorten a clip without loss
clipz smart-trim clip.mp4               # auto-detect action peaks and trim to them
clipz compress clip.mp4 --target-mb 10  # make it small enough for Discord
clipz gif clip.mp4 --start 2 --end 6    # turn a part into a GIF
clipz audio clip.mp4 --mode mute-mic    # remove your voice
clipz cleanup --dry-run                 # how many clips a cleanup would delete
clipz games                             # what Clipz catches in which game
clipz ui --open                         # open your library in the browser
clipz doctor                            # check this computer and say what is missing
```

`save` and `record-toggle` need Clipz to be running. `clipz <command> --help` shows all options.

The command has another name in some downloads:

- **Windows:** `clipz-cli.exe`, next to `Clipz.exe`
- **macOS:** `/Applications/Clipz.app/Contents/MacOS/clipz-cli`
- **AppImage:** the file itself, for example `./Clipz-4.0.0-linux-x86_64.AppImage save`

## Files and folders

| | Windows | macOS | Linux |
|---|---|---|---|
| Clips | `Videos\Clipz` | `~/Movies/Clipz` | `~/Videos/Clipz` |
| Settings | `%APPDATA%\Clipz` | `~/Library/Application Support/Clipz` | `~/.config/clipz` |
| Library and taught plays | `%LOCALAPPDATA%\Clipz\data` | `~/Library/Application Support/Clipz/data` | `~/.local/share/clipz` |
| Previews and logs | `%LOCALAPPDATA%\Clipz\cache` | `~/Library/Caches/Clipz` | `~/.cache/clipz` |

Every game gets its own folder, and clips are named after the play, for example
`Counter-Strike_2/Counter-Strike_2_TripleKill_2026-12-02_21-14-08.mp4`.

All settings are in the app. They are stored in `config.toml`, and `clipz config-path` shows where that is.

Clipz only talks to programs on your own computer. Counter-Strike 2 and Dota 2 report to `127.0.0.1:7421`, and the library in
the browser is at `127.0.0.1:7420`.

## Building it yourself

On Linux, from a copy of this repository:

```bash
makepkg -si                           # Arch package
./install-clipz.sh --self-contained   # or into ~/.local with its own venv + bundled FFmpeg on any Linux
bin/clipz-app                         # or just start it from here
```

The installer, the disk images and the AppImage need Python 3.14 and the versions in `packaging/requirements.txt`. The
complete steps are in `.github/workflows/release.yml`. In short:

Windows, with Inno Setup installed:

```bat
py -3.14 -m venv .venv
.venv\Scripts\pip install -r packaging\requirements.txt
.venv\Scripts\python packaging\make_icons.py
.venv\Scripts\pyinstaller --noconfirm --clean packaging\clipz.spec
.venv\Scripts\python packaging\fetch_ffmpeg.py build\ffmpeg
xcopy /i build\ffmpeg\bin dist\Clipz\ffmpeg
.venv\Scripts\python packaging\windows\build_audio_helper.py dist\Clipz\ffmpeg\clipz-win-audio.exe
iscc /DAppVersion=4.0.0 packaging\windows\clipz.iss
```

macOS, with Python from python.org:

```bash
python3.14 -m venv .venv && .venv/bin/pip install -r packaging/requirements.txt
PYTHON=.venv/bin/python packaging/macos/build.sh
```

AppImage:

```bash
docker run --rm -v "$PWD:/src" -w /src almalinux:9 packaging/linux/build-appimage.sh
```

The tests run with `python -m unittest discover -s tests`. The pictures on this page are made by
`python packaging/make_screenshots.py`, with made-up clips.

## Licence

Clipz is free software under the [MIT licence](LICENSE). The downloads for Windows and macOS and the AppImage also contain
PyQt6 and ffmpeg, so each of them as a whole is under the GPL v3. The fonts are under the SIL Open Font License. Details are
in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Clipz is not affiliated with the makers of the games it supports. Their names belong to their owners.
