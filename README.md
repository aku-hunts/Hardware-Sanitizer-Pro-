# Hardware Sanitizer Pro

A small desktop app that locks your keyboard and mouse for a set time so you can wipe them down without typing gibberish or clicking things by accident. Input comes back on its own when the timer ends, or earlier if you type the unlock word.

## Features

- **Lock modes:** keyboard and mouse together, keyboard only, or mouse only.
- **Durations:** 15 seconds, 30 seconds, 1 minute or 2 minutes.
- **3-second countdown** before the lock starts, so whatever your hands are resting on doesn't get pressed. Press Esc to cancel.
- **Early unlock:** type your unlock word (default `unlock`) at any time during the lock. In mouse-only mode, press Esc or click **Unlock now**.
- **Black screen (optional):** covers every monitor while locked, which makes dust and smudges easy to spot.
- **Failsafe:** a separate timer releases input shortly after the lock should end, even if the window freezes.
- **Clear errors:** if blocking can't start, the app says why (pynput missing, permissions not granted, or Wayland on Linux) and blocks nothing.
- **Remembers your settings:** mode, duration, black screen and unlock word persist between launches.
- **Sharp on high-DPI displays,** and runs as a single Python file.

## Requirements

- Python 3.9 or newer
- Tkinter (included with the python.org installers for Windows and macOS)
- [`pynput`](https://pypi.org/project/pynput/)

## Install and run

```bash
git clone https://github.com/aku-hunts/Hardware-Sanitizer-Pro-.git
cd Hardware-Sanitizer-Pro-
python -m pip install -r requirements.txt
python Cleaner.py
```

## Usage

1. Pick a lock mode and a duration.
2. Press **Start cleaning** and take your hands off the keyboard and mouse.
3. Clean. Input comes back when the countdown reaches zero.
4. To stop early, type the unlock word. In mouse-only mode, press Esc instead.

## Platform notes

| OS | Notes |
| --- | --- |
| Windows | Works out of the box. Ctrl + Alt + Del always gets through as a last resort. If blocking is incomplete, close other tools that hook the keyboard or mouse, or run as Administrator. |
| macOS | Allow your terminal, Python or IDE in **System Settings → Privacy & Security → Accessibility** and **Input Monitoring**, then restart the app. |
| Linux | Needs an X11 session. Wayland doesn't allow global input capture, so the app shows an error there instead of locking. |

## Settings file

Your settings are saved as `settings.json` in:

- Windows: `%LOCALAPPDATA%\HardwareSanitizer\`
- macOS / Linux: `$XDG_CONFIG_HOME/HardwareSanitizer/` (or `~/.config/HardwareSanitizer/` when `XDG_CONFIG_HOME` isn't set)

Delete the file to go back to the defaults.

## App icon

If `assets/app_icon.png` exists next to `Cleaner.py`, the app uses it as the window icon.

## Build a standalone executable

```bash
python -m pip install pyinstaller
pyinstaller --onefile --windowed --name "Hardware Sanitizer Pro" Cleaner.py
```

To bundle the icon, add `--add-data "assets/app_icon.png:assets"` on macOS and Linux, or `--add-data "assets\app_icon.png;assets"` on Windows. The executable is written to `dist/`.

## Safety

This app is for cleaning, not security. Don't use it to stop someone else from using your computer. Try a short lock first to check it works on your system.

## License

[MIT](LICENSE) © 2026 Aksh Gupta
