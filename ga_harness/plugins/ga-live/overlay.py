"""Always-on-top reply window for GA Live.

The worker keeps the newest assistant reply in ``Feed`` and mirrors it through
``Overlay`` to a child process running this file. The child owns the window, so
a slow or broken display can never block the agent: the worker only hands the
latest text to a writer thread, and the child exits when its stdin closes.

The window ignores the mouse, never takes focus and is excluded from screen
capture. It must not change what the model sees or where its clicks land.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

TAIL = 700
_THINKING = re.compile(r"<thinking>.*?(?:</thinking>|\Z)", re.S)
_TAGS = re.compile(r"</?summary>")
_BLANKS = re.compile(r"\n\s*\n+")


def supported():
    # Click-through and capture exclusion are implemented for Windows only.
    return sys.platform == "win32"


def clean(text, limit=TAIL):
    text = _BLANKS.sub("\n", _TAGS.sub("", _THINKING.sub("", text or ""))).strip()
    return text if len(text) <= limit else "…" + text[-limit:].lstrip()


class Feed:
    """Newest assistant reply: streamed chunks first, then the final text.

    ``begin`` marks a new model request but keeps the previous reply visible
    until the first chunk arrives. After ``final`` further chunks are tool
    output, not the reply, and are ignored until the next ``begin``.
    """

    def __init__(self, show, *, interval=0.05, clock=time.monotonic):
        self.show, self.interval, self.clock = show, interval, clock
        self.lock = threading.Lock()
        self.text, self.fresh, self.sealed, self.sent = "", False, False, 0.0

    def begin(self):
        with self.lock:
            self.fresh, self.sealed = True, False

    def chunk(self, text):
        with self.lock:
            if self.sealed or not text:
                return
            if self.fresh:
                self.text, self.fresh = "", False
            self.text += str(text)
            now = self.clock()
            if now - self.sent < self.interval:
                return
            self.sent, view = now, clean(self.text)
        self.show(view)

    def final(self, text):
        with self.lock:
            self.sealed = True
            if str(text or "").strip():
                self.text, self.fresh = str(text), False
            view = clean(self.text)
        self.show(view)


class Overlay:
    """Child-process window. Every failure degrades to no window."""

    def __init__(self, popen=subprocess.Popen, executable=None):
        self.popen, self.executable = popen, executable
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.proc, self.latest, self.closed = None, None, False

    def _python(self):
        exe = Path(self.executable or sys.executable)
        windowed = exe.with_name("pythonw.exe")
        return str(windowed if sys.platform == "win32" and windowed.exists() else exe)

    def open(self):
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = self.popen([self._python(), "-I", str(Path(__file__).resolve())],
                              stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, creationflags=flags)
        except (OSError, ValueError):
            return False
        with self.lock:
            self.proc, self.closed = proc, False
        threading.Thread(target=self._write, args=(proc,), name="ga_live_overlay", daemon=True).start()
        return True

    def show(self, text):
        with self.lock:
            if self.proc is None or self.closed:
                return
            self.latest = text
        self.wake.set()

    def _write(self, proc):
        # Latest wins: a stalled child costs one pending string, never the agent.
        try:
            while True:
                self.wake.wait()
                with self.lock:
                    text, self.latest = self.latest, None
                    closed = self.closed or self.proc is not proc  # closed, or replaced by a reopen
                    self.wake.clear()
                if text is not None:
                    line = json.dumps({"text": text}, ensure_ascii=False) + "\n"
                    proc.stdin.write(line.encode("utf-8"))
                    proc.stdin.flush()
                if closed:
                    return
        except (OSError, ValueError):
            with self.lock:
                if self.proc is proc:
                    self.proc = None
        finally:
            try:
                proc.stdin.close()
            except (OSError, ValueError):
                pass

    def close(self):
        with self.lock:
            proc, self.proc, self.closed, self.latest = self.proc, None, True, None
        self.wake.set()
        if proc is None:
            return
        try:
            proc.wait(timeout=1)
        except (subprocess.TimeoutExpired, OSError):
            try:
                proc.kill()
            except OSError:
                pass


# ------------------------------------------------------------------ child side

def _pass_through(hwnd):
    import ctypes
    user32 = ctypes.windll.user32
    layered, transparent, toolwindow, noactivate = 0x80000, 0x20, 0x80, 0x08000000
    style = user32.GetWindowLongW(hwnd, -20)
    user32.SetWindowLongW(hwnd, -20, style | layered | transparent | toolwindow | noactivate)
    user32.SetWindowDisplayAffinity(hwnd, 0x11)  # WDA_EXCLUDEFROMCAPTURE; ignored before Windows 10 2004


def main():
    import queue
    import tkinter as tk

    if sys.stdin is None:
        return 1
    if sys.platform == "win32":
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    inbox = queue.Queue()

    def pump():
        try:
            for raw in sys.stdin.buffer:
                try:
                    inbox.put(json.loads(raw.decode("utf-8")))
                except ValueError:
                    continue
        finally:
            inbox.put(None)

    root = tk.Tk()
    root.withdraw()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    scale = root.winfo_fpixels("1i") / 96
    px = lambda n: int(n * scale)
    width, margin, solid, faded = px(380), px(24), 0.92, 0.18
    root.configure(bg="#16181d")
    family = "Microsoft YaHei UI" if sys.platform == "win32" else "TkDefaultFont"
    tk.Label(root, text="GA Live", bg="#16181d", fg="#8b93a1", font=(family, 9), anchor="w").pack(
        fill="x", padx=px(12), pady=(px(8), 0))
    body = tk.Label(root, text="…", bg="#16181d", fg="#f2f4f7", font=(family, 11), justify="left",
                    anchor="nw", wraplength=width - px(24))
    body.pack(fill="both", expand=True, padx=px(12), pady=(px(4), px(10)))

    def place():
        root.update_idletasks()
        height = root.winfo_reqheight()
        x = root.winfo_screenwidth() - width - margin
        y = root.winfo_screenheight() - height - margin - px(48)
        root.geometry(f"{width}x{height}+{x}+{y}")

    def fit(text):
        # Keep the newest lines when the reply is taller than a third of the screen.
        limit = root.winfo_screenheight() // 3
        body.configure(text=text or "…")
        lines = text.split("\n")
        while len(lines) > 1 and body.winfo_reqheight() > limit:
            lines = lines[1:]
            body.configure(text="…\n" + "\n".join(lines))
        place()

    def drain():
        text, alive = None, True
        try:
            while True:
                item = inbox.get_nowait()
                if item is None:
                    alive = False
                    break
                if isinstance(item, dict) and isinstance(item.get("text"), str):
                    text = item["text"]
        except queue.Empty:
            pass
        if not alive:
            root.destroy()
            return
        if text is not None:
            fit(text)
        root.after(40, drain)

    def fade():
        # The window ignores clicks, so step aside visually when the pointer is on it.
        x, y = root.winfo_pointerxy()
        inside = (root.winfo_rootx() <= x < root.winfo_rootx() + root.winfo_width()
                  and root.winfo_rooty() <= y < root.winfo_rooty() + root.winfo_height())
        root.attributes("-alpha", faded if inside else solid)
        root.after(150, fade)

    place()
    root.attributes("-alpha", solid)
    root.deiconify()
    root.update_idletasks()
    if sys.platform == "win32":
        import ctypes
        try:
            _pass_through(ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id())
        except (AttributeError, OSError):
            pass
    threading.Thread(target=pump, name="stdin", daemon=True).start()
    root.after(40, drain)
    root.after(150, fade)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
