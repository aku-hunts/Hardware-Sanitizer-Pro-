from __future__ import annotations

import atexit
import collections
import contextlib
import json
import math
import os
import sys
import threading
import time
import tkinter as tk
import traceback
from dataclasses import asdict, dataclass
from pathlib import Path
from tkinter import messagebox

APP_NAME = "Hardware Sanitizer Pro"
APP_VERSION = "v3.0"
APP_ICON = Path(__file__).with_name("assets") / "app_icon.png"
ARM_SECONDS = 3.0
FRAME_MS = 33
FAILSAFE_GRACE = 1.5
DONE_HOLD_MS = 1600
DURATIONS = ((15, "15s"), (30, "30s"), (60, "1m"), (120, "2m"))
MODES = (("both", "Both"), ("keyboard", "Keyboard"), ("mouse", "Mouse"))

C = {
    "bg": "#0c0e11",
    "card": "#14171c",
    "line": "#232831",
    "field": "#0f1216",
    "seg": "#242b35",
    "text": "#e9ecf1",
    "muted": "#8b919d",
    "faint": "#5a616e",
    "accent": "#34d47e",
    "accent_hi": "#52e394",
    "ink": "#04130b",
    "warn": "#f5b544",
    "danger": "#ff5d5d",
    "danger_bg": "#2e1316",
    "danger_hi": "#3d181c",
    "ghost": "#1d2128",
    "ghost_hi": "#262b34",
}

if sys.platform == "win32":
    FONT = "Segoe UI"
elif sys.platform == "darwin":
    FONT = "Helvetica Neue"
else:
    FONT = "DejaVu Sans"

S = 1.0


def px(n: float) -> int:
    return int(round(n * S))


def enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    with contextlib.suppress(Exception):
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except (AttributeError, OSError):
            ctypes.windll.user32.SetProcessDPIAware()


def monitors(root: tk.Misc) -> list[tuple[int, int, int, int]]:
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            import ctypes
            from ctypes import wintypes
            found: list[tuple[int, int, int, int]] = []
            proc_type = ctypes.WINFUNCTYPE(
                ctypes.c_int, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM
            )

            def collect(_h, _hdc, rect, _lp):
                r = rect.contents
                found.append((r.left, r.top, r.right - r.left, r.bottom - r.top))
                return 1

            callback = proc_type(collect)
            ctypes.windll.user32.EnumDisplayMonitors(None, None, callback, 0)
            if found:
                return found
    return [(0, 0, root.winfo_screenwidth(), root.winfo_screenheight())]


def valid_word(word: str) -> bool:
    return word.isascii() and word.isalpha() and 3 <= len(word) <= 12


def fmt_time(seconds: float) -> str:
    s = max(0, math.ceil(seconds))
    return f"{s // 60}:{s % 60:02d}" if s >= 60 else str(s)


def settings_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "HardwareSanitizer" / "settings.json"


@dataclass
class Settings:
    mode: str = "both"
    duration: int = 30
    blackout: bool = True
    unlock_word: str = "unlock"

    @classmethod
    def load(cls) -> "Settings":
        s = cls()
        try:
            data = json.loads(settings_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return s
        if not isinstance(data, dict):
            return s
        if data.get("mode") in dict(MODES):
            s.mode = data["mode"]
        if data.get("duration") in dict(DURATIONS):
            s.duration = data["duration"]
        if isinstance(data.get("blackout"), bool):
            s.blackout = data["blackout"]
        word = str(data.get("unlock_word", "")).lower()
        if valid_word(word):
            s.unlock_word = word
        return s

    def save(self) -> None:
        path = settings_path()
        with contextlib.suppress(OSError):
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
            os.replace(tmp, path)


class LockError(Exception):
    pass


class InputLock:
    def __init__(self, mode: str, word: str) -> None:
        self.mode = mode
        self.word = word
        self.unlock_requested = threading.Event()
        self._buffer: collections.deque[str] = collections.deque(maxlen=len(word))
        self._guard = threading.Lock()
        self._kbd = None
        self._mouse = None
        self._timer: threading.Timer | None = None

    @property
    def keyboard(self) -> bool:
        return self.mode in ("both", "keyboard")

    @property
    def mouse(self) -> bool:
        return self.mode in ("both", "mouse")

    @property
    def active(self) -> bool:
        return any(l is not None and l.running for l in (self._kbd, self._mouse))

    def start(self, duration: float) -> None:
        if sys.platform.startswith("linux") and (
            os.environ.get("XDG_SESSION_TYPE") == "wayland"
            or (os.environ.get("WAYLAND_DISPLAY") and not os.environ.get("DISPLAY"))
        ):
            raise LockError("Wayland blocks global input capture. Sign in with an X11 session to use the lock.")
        try:
            from pynput import keyboard, mouse
        except ImportError:
            raise LockError("pynput is not installed. Run:  pip install pynput") from None
        try:
            if self.keyboard:
                self._kbd = keyboard.Listener(on_press=self._on_press, suppress=True)
                self._kbd.start()
            if self.mouse:
                self._mouse = mouse.Listener(suppress=True)
                self._mouse.start()
        except Exception as exc:
            self.stop()
            raise LockError(f"Input capture could not start: {exc}") from exc
        for listener in (self._kbd, self._mouse):
            if listener is None:
                continue
            waiter = threading.Thread(target=listener.wait, daemon=True)
            waiter.start()
            waiter.join(2.0)
            if waiter.is_alive() or not listener.running:
                self.stop()
                raise LockError("Input capture did not start. " + permission_hint())
            if getattr(listener, "IS_TRUSTED", True) is False:
                self.stop()
                raise LockError(
                    "macOS blocked input capture. Allow your terminal or Python in System Settings → "
                    "Privacy & Security → Accessibility and Input Monitoring, then restart the app."
                )
        self._timer = threading.Timer(duration + FAILSAFE_GRACE, self.stop)
        self._timer.daemon = True
        self._timer.start()

    def _on_press(self, key) -> None:
        ch = getattr(key, "char", None)
        if not ch:
            vk = getattr(key, "vk", None)
            if sys.platform == "win32" and isinstance(vk, int) and 65 <= vk <= 90:
                ch = chr(vk)
        self._buffer.append(ch.lower() if ch and ch.isprintable() else "\0")
        if "".join(self._buffer) == self.word:
            self.unlock_requested.set()

    def stop(self) -> None:
        with self._guard:
            timer, self._timer = self._timer, None
            if timer is not None and timer is not threading.current_thread():
                timer.cancel()
            for listener in (self._kbd, self._mouse):
                if listener is not None:
                    with contextlib.suppress(Exception):
                        listener.stop()
            self._kbd = self._mouse = None


def permission_hint() -> str:
    if sys.platform == "win32":
        return "Close other input hook tools, or run as Administrator."
    if sys.platform == "darwin":
        return "Grant Accessibility and Input Monitoring access, then restart the app."
    return "An X11 session is required; elevated privileges may be needed."


def platform_note() -> str:
    if sys.platform == "win32":
        return "Ctrl + Alt + Del always works as a last resort."
    if sys.platform == "darwin":
        return "Needs Accessibility and Input Monitoring permission."
    return "Needs an X11 session."


class FlatButton(tk.Label):
    STYLES = {
        "primary": ("accent", "accent_hi", "ink"),
        "danger": ("danger_bg", "danger_hi", "danger"),
        "ghost": ("ghost", "ghost_hi", "text"),
        "disabled": ("ghost", "ghost", "faint"),
    }

    def __init__(self, master: tk.Misc, text: str, command) -> None:
        super().__init__(master, text=text, font=(FONT, 11, "bold"), pady=px(12), cursor="hand2", bd=0)
        self.command = command
        self.kind = "primary"
        self.hover = False
        self.bind("<Enter>", lambda _e: self._hover(True))
        self.bind("<Leave>", lambda _e: self._hover(False))
        self.bind("<ButtonRelease-1>", self._click)
        self.paint()

    def set(self, text: str, kind: str) -> None:
        self.kind = kind
        self.configure(text=text, cursor="arrow" if kind == "disabled" else "hand2")
        self.paint()

    def _hover(self, on: bool) -> None:
        self.hover = on
        self.paint()

    def _click(self, event) -> None:
        inside = 0 <= event.x <= self.winfo_width() and 0 <= event.y <= self.winfo_height()
        if inside and self.kind != "disabled":
            self.command()

    def paint(self) -> None:
        bg, hi, fg = self.STYLES[self.kind]
        self.configure(bg=C[hi if self.hover else bg], fg=C[fg])


class Segmented(tk.Frame):
    def __init__(self, master: tk.Misc, options, value, on_change) -> None:
        super().__init__(master, bg=C["field"], highlightthickness=1, highlightbackground=C["line"],
                         padx=px(3), pady=px(3))
        self.value = value
        self.on_change = on_change
        self.enabled = True
        self.hovered = None
        self.items: dict = {}
        for i, (val, label) in enumerate(options):
            item = tk.Label(self, text=label, font=(FONT, 10), pady=px(7), cursor="hand2", bd=0)
            item.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else px(2), 0))
            self.columnconfigure(i, weight=1, uniform="seg")
            item.bind("<Button-1>", lambda _e, v=val: self.select(v))
            item.bind("<Enter>", lambda _e, v=val: self._hover(v))
            item.bind("<Leave>", lambda _e: self._hover(None))
            self.items[val] = item
        self.paint()

    def _hover(self, val) -> None:
        self.hovered = val
        self.paint()

    def select(self, val) -> None:
        if not self.enabled or val == self.value:
            return
        self.value = val
        self.paint()
        self.on_change(val)

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        for item in self.items.values():
            item.configure(cursor="hand2" if enabled else "arrow")
        self.paint()

    def paint(self) -> None:
        for val, item in self.items.items():
            selected = val == self.value
            if not self.enabled:
                bg, fg = (C["seg"] if selected else C["field"]), C["faint"]
            elif selected:
                bg, fg = C["seg"], C["text"]
            else:
                bg, fg = C["field"], C["text"] if val == self.hovered else C["muted"]
            item.configure(bg=bg, fg=fg, font=(FONT, 10, "bold" if selected else "normal"))


class Toggle(tk.Canvas):
    def __init__(self, master: tk.Misc, value: bool, on_change) -> None:
        self.w, self.h = px(38), px(22)
        super().__init__(master, width=self.w, height=self.h, bg=master.cget("bg"), highlightthickness=0,
                         bd=0, cursor="hand2")
        self.value = value
        self.on_change = on_change
        self.enabled = True
        self.bind("<Button-1>", lambda _e: self.toggle())
        self.paint()

    def toggle(self) -> None:
        if not self.enabled:
            return
        self.value = not self.value
        self.paint()
        self.on_change(self.value)

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        self.configure(cursor="hand2" if enabled else "arrow")
        self.paint()

    def paint(self) -> None:
        self.delete("all")
        w, h = self.w, self.h
        track = (C["accent"] if self.value else C["line"]) if self.enabled else C["line"]
        knob = "#ffffff" if self.enabled else C["faint"]
        self.create_oval(0, 0, h, h, fill=track, outline="")
        self.create_oval(w - h, 0, w, h, fill=track, outline="")
        self.create_rectangle(h / 2, 0, w - h / 2, h, fill=track, outline="")
        pad = px(3)
        x = w - h if self.value else 0
        self.create_oval(x + pad, pad, x + h - pad, h - pad, fill=knob, outline="")


class Overlay:
    def __init__(self, root: tk.Tk, lock: InputLock, on_unlock) -> None:
        self.windows: list[tk.Toplevel] = []
        self.parts: list[tuple[tk.Label, tk.Frame]] = []
        if lock.keyboard:
            hint = f"Type  {lock.word.upper()}  to unlock early"
        else:
            hint = "Press Esc to unlock early"
        for x, y, w, h in monitors(root):
            win = tk.Toplevel(root)
            win.overrideredirect(True)
            win.configure(bg="#000000")
            win.geometry(f"{w}x{h}{x:+d}{y:+d}")
            with contextlib.suppress(tk.TclError):
                win.attributes("-topmost", True)
            if lock.mouse:
                with contextlib.suppress(tk.TclError):
                    win.configure(cursor="none")
            box = tk.Frame(win, bg="#000000")
            box.place(relx=0.5, rely=0.5, anchor="center")
            count = tk.Label(box, text="", font=(FONT, 88, "bold"), bg="#000000", fg=C["text"])
            count.pack()
            tk.Label(box, text="Input locked — clean away", font=(FONT, 15), bg="#000000",
                     fg=C["muted"]).pack(pady=(0, px(6)))
            tk.Label(box, text=hint, font=(FONT, 10), bg="#000000", fg=C["faint"]).pack()
            if not lock.mouse:
                btn = tk.Label(box, text="Unlock now", font=(FONT, 10, "bold"), bg=C["ghost"], fg=C["text"],
                               padx=px(18), pady=px(8), cursor="hand2")
                btn.pack(pady=(px(22), 0))
                btn.bind("<ButtonRelease-1>", lambda _e: on_unlock())
            track = tk.Frame(win, bg="#121212", height=px(4))
            track.place(relx=0, rely=1.0, relwidth=1.0, anchor="sw")
            fill = tk.Frame(track, bg=C["danger"])
            fill.place(x=0, y=0, relheight=1.0, relwidth=1.0)
            self.windows.append(win)
            self.parts.append((count, fill))
        for win in self.windows:
            win.bind("<Escape>", lambda _e: (not lock.keyboard) and on_unlock())
        if self.windows:
            self.windows[0].lift()
            with contextlib.suppress(tk.TclError):
                self.windows[0].focus_force()

    def update(self, remaining: float, frac: float) -> None:
        text = fmt_time(remaining)
        for count, fill in self.parts:
            if count.cget("text") != text:
                count.configure(text=text)
            fill.place_configure(relwidth=max(0.0, min(1.0, frac)))

    def destroy(self) -> None:
        for win in self.windows:
            with contextlib.suppress(tk.TclError):
                win.destroy()
        self.windows.clear()
        self.parts.clear()


class HardwareSanitizerApp:
    W = 440

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.settings = Settings.load()
        self.state = "idle"
        self.lock: InputLock | None = None
        self.overlay: Overlay | None = None
        self.deadline = 0.0
        self.arm_deadline = 0.0
        self.lock_duration = float(self.settings.duration)
        self.after_id: str | None = None
        self.done_id: str | None = None
        self.icon: tk.PhotoImage | None = None
        self.setup_window()
        self.build()
        self.render()
        self.fit_window()
        root.report_callback_exception = self.on_tk_error
        root.bind_all("<Escape>", self.on_escape)
        atexit.register(self.release)

    def setup_window(self) -> None:
        r = self.root
        r.title(APP_NAME)
        r.configure(bg=C["bg"])
        r.resizable(False, False)
        r.protocol("WM_DELETE_WINDOW", self.on_close)
        if APP_ICON.exists():
            with contextlib.suppress(tk.TclError):
                self.icon = tk.PhotoImage(file=str(APP_ICON))
                r.iconphoto(True, self.icon)

    def fit_window(self) -> None:
        r = self.root
        r.update_idletasks()
        w = px(self.W)
        h = r.winfo_reqheight()
        r.geometry(f"{w}x{h}+{max(0, (r.winfo_screenwidth() - w) // 2)}+{max(0, (r.winfo_screenheight() - h) // 3)}")

    def section(self, parent: tk.Misc, text: str) -> None:
        tk.Label(parent, text=text, font=(FONT, 8, "bold"), bg=C["bg"], fg=C["faint"],
                 anchor="w").pack(fill="x", pady=(px(14), px(6)))

    def build(self) -> None:
        outer = tk.Frame(self.root, bg=C["bg"], padx=px(24), pady=px(20))
        outer.pack(fill="both", expand=True)

        head = tk.Frame(outer, bg=C["bg"])
        head.pack(fill="x")
        tk.Label(head, text=APP_NAME, font=(FONT, 15, "bold"), bg=C["bg"], fg=C["text"]).pack(side="left")
        tk.Label(head, text=APP_VERSION, font=(FONT, 9), bg=C["bg"], fg=C["faint"]).pack(side="right", pady=(px(4), 0))
        tk.Label(outer, text="Lock input while you wipe your keyboard, mouse and display.", font=(FONT, 10),
                 bg=C["bg"], fg=C["muted"], anchor="w", justify="left",
                 wraplength=px(self.W - 48)).pack(fill="x", pady=(px(2), 0))

        card = tk.Frame(outer, bg=C["card"], highlightthickness=1, highlightbackground=C["line"],
                        padx=px(20), pady=px(18))
        card.pack(fill="x", pady=(px(16), 0))
        self.ring_size = px(168)
        self.ring = tk.Canvas(card, width=self.ring_size, height=self.ring_size, bg=C["card"],
                              highlightthickness=0, bd=0)
        self.ring.pack()
        self.title_lbl = tk.Label(card, text="", font=(FONT, 13, "bold"), bg=C["card"], fg=C["text"])
        self.title_lbl.pack(pady=(px(10), 0))
        self.desc_lbl = tk.Label(card, text="", font=(FONT, 10), bg=C["card"], fg=C["muted"],
                                 wraplength=px(340), justify="center")
        self.desc_lbl.pack(pady=(px(2), 0))

        self.section(outer, "LOCK")
        self.mode_ctl = Segmented(outer, MODES, self.settings.mode, self.set_mode)
        self.mode_ctl.pack(fill="x")

        self.section(outer, "DURATION")
        self.dur_ctl = Segmented(outer, DURATIONS, self.settings.duration, self.set_duration)
        self.dur_ctl.pack(fill="x")

        opts = tk.Frame(outer, bg=C["bg"])
        opts.pack(fill="x", pady=(px(16), 0))
        self.blackout_ctl = Toggle(opts, self.settings.blackout, self.set_blackout)
        self.blackout_ctl.pack(side="left")
        label_box = tk.Frame(opts, bg=C["bg"])
        label_box.pack(side="left", padx=(px(10), 0))
        tk.Label(label_box, text="Black screen while locked", font=(FONT, 10), bg=C["bg"], fg=C["text"],
                 anchor="w").pack(fill="x")
        tk.Label(label_box, text="Shows dust and smudges on the display", font=(FONT, 9), bg=C["bg"],
                 fg=C["faint"], anchor="w").pack(fill="x")

        word_row = tk.Frame(outer, bg=C["bg"])
        word_row.pack(fill="x", pady=(px(12), 0))
        tk.Label(word_row, text="Unlock word", font=(FONT, 10), bg=C["bg"], fg=C["text"]).pack(side="left")
        self.word_var = tk.StringVar(value=self.settings.unlock_word)
        self.word_entry = tk.Entry(
            word_row, textvariable=self.word_var, width=12, font=(FONT, 10), bg=C["field"], fg=C["text"],
            insertbackground=C["text"], relief="flat", highlightthickness=1, highlightbackground=C["line"],
            highlightcolor=C["accent"], disabledbackground=C["field"], disabledforeground=C["faint"], justify="center",
        )
        self.word_entry.pack(side="right", ipady=px(4))
        self.word_entry.bind("<FocusOut>", lambda _e: self.commit_word())
        self.word_entry.bind("<Return>", lambda _e: (self.commit_word(), self.root.focus_set()))

        self.button = FlatButton(outer, "Start cleaning", self.on_primary)
        self.button.pack(fill="x", pady=(px(20), 0))
        tk.Label(outer, text=platform_note(), font=(FONT, 9), bg=C["bg"], fg=C["faint"]).pack(pady=(px(10), 0))

    def set_mode(self, mode: str) -> None:
        self.settings.mode = mode
        self.settings.save()
        self.render()

    def set_duration(self, duration: int) -> None:
        self.settings.duration = duration
        self.settings.save()
        self.render()

    def set_blackout(self, value: bool) -> None:
        self.settings.blackout = value
        self.settings.save()

    def commit_word(self) -> None:
        word = self.word_var.get().strip().lower()
        if valid_word(word):
            self.settings.unlock_word = word
            self.settings.save()
        self.word_var.set(self.settings.unlock_word)

    def set_controls(self, enabled: bool) -> None:
        self.mode_ctl.set_enabled(enabled)
        self.dur_ctl.set_enabled(enabled)
        self.blackout_ctl.set_enabled(enabled)
        self.word_entry.configure(state="normal" if enabled else "disabled")

    def draw_ring(self, frac: float, color: str, big: str, small: str) -> None:
        c, size = self.ring, self.ring_size
        c.delete("all")
        t = px(9)
        pad = t / 2 + px(2)
        c.create_oval(pad, pad, size - pad, size - pad, outline=C["line"], width=t)
        frac = max(0.0, min(1.0, frac))
        if frac > 0:
            c.create_arc(pad, pad, size - pad, size - pad, start=90, extent=-359.99 * frac, style="arc",
                         outline=color, width=t)
        c.create_text(size / 2, size / 2 - px(6), text=big, fill=C["text"], font=(FONT, 28, "bold"))
        c.create_text(size / 2, size / 2 + px(28), text=small, fill=C["muted"], font=(FONT, 9))

    def mode_desc(self) -> str:
        return {
            "both": "Keyboard and mouse are blocked.",
            "keyboard": "Keyboard is blocked. Mouse still works.",
            "mouse": "Mouse is blocked. Keyboard still works.",
        }[self.settings.mode]

    def render(self, message: str = "") -> None:
        st = self.state
        if st == "idle":
            d = self.settings.duration
            self.draw_ring(1.0, C["accent"], fmt_time(d), "minutes" if d >= 60 else "seconds")
            self.title_lbl.configure(text="Ready", fg=C["text"])
            self.desc_lbl.configure(text=self.mode_desc())
            self.button.set("Start cleaning", "primary")
            self.set_controls(True)
        elif st == "arming":
            self.title_lbl.configure(text="Get ready", fg=C["warn"])
            self.desc_lbl.configure(text="Take your hands off the keyboard and mouse.")
            self.button.set("Cancel", "ghost")
            self.set_controls(False)
        elif st == "locked":
            lock = self.lock
            self.title_lbl.configure(text="Input locked", fg=C["danger"])
            if lock and lock.keyboard:
                tip = f"Type {lock.word.upper()} to unlock early."
            else:
                tip = "Press Esc to unlock early."
            self.desc_lbl.configure(text=f"{self.mode_desc()} {tip}")
            if lock and lock.mouse:
                self.button.set("Locked", "disabled")
            else:
                self.button.set("Unlock now", "danger")
            self.set_controls(False)
        elif st == "done":
            self.draw_ring(1.0, C["accent"], "✓", "input restored")
            self.title_lbl.configure(text="All clean", fg=C["accent"])
            self.desc_lbl.configure(text="Keyboard and mouse are back.")
            self.button.set("Start cleaning", "primary")
            self.set_controls(True)
        elif st == "error":
            self.draw_ring(0.0, C["danger"], "!", "not locked")
            self.title_lbl.configure(text="Couldn't lock input", fg=C["danger"])
            self.desc_lbl.configure(text=message)
            self.button.set("Try again", "primary")
            self.set_controls(True)

    def schedule(self) -> None:
        self.cancel_tick()
        self.after_id = self.root.after(FRAME_MS, self.tick)

    def cancel_tick(self) -> None:
        if self.after_id is not None:
            with contextlib.suppress(tk.TclError):
                self.root.after_cancel(self.after_id)
            self.after_id = None

    def on_primary(self) -> None:
        if self.state in ("idle", "done", "error"):
            self.arm()
        elif self.state == "arming":
            self.cancel_arm()
        elif self.state == "locked" and self.lock and not self.lock.mouse:
            self.finish()

    def on_escape(self, _event=None) -> None:
        if self.state == "arming":
            self.cancel_arm()
        elif self.state == "locked" and self.lock and not self.lock.keyboard:
            self.finish()

    def arm(self) -> None:
        if self.done_id is not None:
            with contextlib.suppress(tk.TclError):
                self.root.after_cancel(self.done_id)
            self.done_id = None
        self.commit_word()
        self.root.focus_set()
        self.state = "arming"
        self.arm_deadline = time.monotonic() + ARM_SECONDS
        self.render()
        self.tick()

    def cancel_arm(self) -> None:
        self.cancel_tick()
        self.state = "idle"
        self.render()

    def engage(self) -> None:
        lock = InputLock(self.settings.mode, self.settings.unlock_word)
        self.lock_duration = float(self.settings.duration)
        try:
            lock.start(self.lock_duration)
        except LockError as exc:
            self.fail(str(exc))
            return
        self.lock = lock
        self.deadline = time.monotonic() + self.lock_duration
        self.state = "locked"
        self.root.bell()
        if self.settings.blackout:
            self.overlay = Overlay(self.root, lock, self.finish)
        else:
            with contextlib.suppress(tk.TclError):
                self.root.attributes("-topmost", True)
            self.root.lift()
        self.render()
        self.tick()

    def tick(self) -> None:
        self.after_id = None
        now = time.monotonic()
        if self.state == "arming":
            remaining = self.arm_deadline - now
            if remaining <= 0:
                self.engage()
                return
            self.draw_ring(remaining / ARM_SECONDS, C["warn"], fmt_time(remaining), "get ready")
            self.schedule()
        elif self.state == "locked" and self.lock is not None:
            remaining = self.deadline - now
            if remaining <= 0 or self.lock.unlock_requested.is_set() or not self.lock.active:
                self.finish()
                return
            frac = remaining / self.lock_duration
            self.draw_ring(frac, C["danger"], fmt_time(remaining), "remaining")
            if self.overlay:
                self.overlay.update(remaining, frac)
            self.schedule()

    def finish(self) -> None:
        if self.state != "locked":
            return
        self.release()
        self.state = "done"
        self.root.bell()
        self.render()
        self.done_id = self.root.after(DONE_HOLD_MS, self.back_to_idle)

    def back_to_idle(self) -> None:
        self.done_id = None
        if self.state == "done":
            self.state = "idle"
            self.render()

    def fail(self, message: str) -> None:
        self.release()
        self.state = "error"
        self.render(message)

    def release(self) -> None:
        self.cancel_tick()
        if self.lock is not None:
            self.lock.stop()
            self.lock = None
        if self.overlay is not None:
            self.overlay.destroy()
            self.overlay = None
        with contextlib.suppress(tk.TclError):
            self.root.attributes("-topmost", False)

    def on_tk_error(self, exc_type, exc, tb) -> None:
        self.release()
        traceback.print_exception(exc_type, exc, tb)
        self.state = "error"
        with contextlib.suppress(Exception):
            self.render(f"Unexpected error: {exc}")

    def on_close(self) -> None:
        self.release()
        self.root.destroy()


def main() -> None:
    global S
    enable_dpi_awareness()
    root = tk.Tk()
    S = max(1.0, root.winfo_fpixels("1i") / 96.0)
    try:
        HardwareSanitizerApp(root)
    except Exception as exc:
        messagebox.showerror(APP_NAME, f"Failed to start: {exc}")
        raise
    root.mainloop()


if __name__ == "__main__":
    main()
