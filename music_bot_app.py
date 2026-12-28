"""musicz — a window app around the music downloader.

Everything in one place: first-time setup (downloads slskd and writes its settings), start/stop downloading
with a live log, an editor for the song list, quick "add artist / album / song", the slskd web page,
and import/export of the music library for moving to another PC.

Build into musicz.exe with build_exe.bat (PyInstaller).
"""
import os, sys, re, io, json, queue, shutil, secrets, threading, zipfile, subprocess, webbrowser, time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext

APP_NAME = "musicz"
SLSKD_VERSION = "0.26.2"
IS_MAC = sys.platform == "darwin"
_SLSKD_OS = "win-x64" if os.name == "nt" else ("osx-arm64" if IS_MAC and os.uname().machine == "arm64" else
                                              "osx-x64" if IS_MAC else "linux-x64")
SLSKD_URL = f"https://github.com/slskd/slskd/releases/download/{SLSKD_VERSION}/slskd-{SLSKD_VERSION}-{_SLSKD_OS}.zip"
SLSKD_BIN = "slskd.exe" if os.name == "nt" else "slskd"
SLSKD_WEB = "http://localhost:5030"

LOCALAPPDATA = os.environ.get("LOCALAPPDATA") or (
    os.path.expanduser("~/Library/Application Support") if IS_MAC else os.path.expanduser("~"))
DATA_DIR = os.path.join(LOCALAPPDATA, APP_NAME)                 # app settings, tracks.txt, logs
SLSKD_APP_DIR = os.path.join(LOCALAPPDATA, "slskd")             # slskd's own data (same as before)
SLSKD_YML = os.path.join(SLSKD_APP_DIR, "slskd.yml")
CONFIG_FILE = os.path.join(DATA_DIR, "config.json")
TRACKS = os.path.join(DATA_DIR, "tracks.txt")


def desktop_dir() -> str:
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
            ctypes.windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buf)  # CSIDL_DESKTOPDIRECTORY
            if buf.value: return buf.value
        except Exception:
            pass
    return os.path.join(os.path.expanduser("~"), "Desktop")


DESKTOP = desktop_dir()


# ----------------------------------------------------------------------------------------------- settings
def load_config() -> dict:
    cfg = {}
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f: cfg = json.load(f)
    except Exception:
        pass
    cfg.setdefault("library", os.path.join(DESKTOP, "music_new"))
    return cfg


def save_config(cfg: dict):
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(CONFIG_FILE, "w", encoding="utf-8") as f: json.dump(cfg, f, indent=2)


def first_run_migration(cfg: dict, log):
    """First run on a computer: start a NEW, empty song list. A song list is never copied in
    (not from Desktop\\music_bot, the old MusicBot app, or an export). Only app settings carry over."""
    first = not os.path.exists(TRACKS)
    os.makedirs(DATA_DIR, exist_ok=True)
    old_cfg = os.path.join(LOCALAPPDATA, "MusicBot", "config.json")   # the app's earlier name
    if first and os.path.isfile(old_cfg) and not os.path.exists(CONFIG_FILE):
        shutil.copy2(old_cfg, CONFIG_FILE); cfg.update(load_config())
    if first:
        open(TRACKS, "w", encoding="utf-8").close()
        log("New song list started. Add artists, albums or songs above.")
    return first


# ----------------------------------------------------------------------------------------------- slskd
def read_api_key() -> str:
    """The bot's API key from slskd.yml (first key under web: authentication: api_keys:)."""
    try:
        txt = open(SLSKD_YML, encoding="utf-8").read()
    except Exception:
        return ""
    i = txt.find("api_keys")
    if i < 0: return ""
    m = re.search(r"^\s+key:\s*['\"]?([^'\"\s#]+)", txt[i:], re.M)
    return m.group(1) if m else ""


def read_slskd_username() -> str:
    try:
        txt = open(SLSKD_YML, encoding="utf-8").read()
    except Exception:
        return ""
    m = re.search(r"^soulseek:\s*\n(?:[ \t]+.*\n)*?[ \t]+username:\s*['\"]?([^'\"\n#]+)", txt, re.M)
    return m.group(1).strip() if m else ""


def soulseek_state():
    """(logged_in, text) from slskd's API, or (None, '') if slskd can't be asked."""
    import requests
    key = read_api_key()
    if not key: return None, ""
    try:
        r = requests.get(f"{SLSKD_WEB}/api/v0/server", headers={"X-API-Key": key}, timeout=3)
        if r.status_code != 200: return None, ""
        d = r.json()
        return bool(d.get("isLoggedIn")), str(d.get("state") or "")
    except Exception:
        return None, ""


def read_shares() -> list:
    try:
        lines = open(SLSKD_YML, encoding="utf-8").read().splitlines()
    except Exception:
        return []
    out, in_sh, in_dirs = [], False, False
    for l in lines:
        if re.match(r"^shares:\s*$", l): in_sh = True; continue
        if in_sh and l and not l[0].isspace(): break
        if in_sh and re.match(r"^\s+directories:\s*$", l): in_dirs = True; continue
        if in_dirs:
            m = re.match(r"^\s+-\s*(.+?)\s*$", l)
            if m: out.append(m.group(1).strip("'\"")); continue
            if l.strip(): in_dirs = False
    return out


def add_shares(paths: list) -> list:
    """Add folders to slskd's shared folders (keeps everything else in slskd.yml). Returns the ones added."""
    have = {os.path.normcase(os.path.normpath(x)) for x in read_shares()}
    new = [os.path.normpath(x) for x in paths if os.path.normcase(os.path.normpath(x)) not in have]
    if not new: return []
    try:
        lines = open(SLSKD_YML, encoding="utf-8").read().splitlines()
    except Exception:
        lines = []
    items = [f"    - {yml_quote(x)}" for x in new]
    i_sh = next((i for i, l in enumerate(lines) if re.match(r"^shares:\s*$", l)), None)
    if i_sh is None:
        lines += ["", "shares:", "  directories:"] + items
    else:
        j = i_sh + 1
        while j < len(lines) and (not lines[j].strip() or lines[j][0].isspace()):
            if re.match(r"^\s+directories:\s*$", lines[j]): break
            j += 1
        if j < len(lines) and re.match(r"^\s+directories:\s*$", lines[j]):
            k = j + 1
            while k < len(lines) and re.match(r"^\s+-", lines[k]): k += 1
            lines[k:k] = items
        else:
            lines[i_sh + 1:i_sh + 1] = ["  directories:"] + items
    shutil.copy2(SLSKD_YML, SLSKD_YML + ".bak") if os.path.exists(SLSKD_YML) else None
    with open(SLSKD_YML, "w", encoding="utf-8") as f: f.write("\n".join(lines) + "\n")
    return new


def rescan_shares():
    import requests
    key = read_api_key()
    try: requests.put(f"{SLSKD_WEB}/api/v0/shares", headers={"X-API-Key": key}, timeout=5)
    except Exception: pass


def find_slskd_exe():
    cands = [os.path.join(DATA_DIR, "slskd", SLSKD_BIN)]
    try:
        for d in sorted(os.listdir(DESKTOP), reverse=True):
            if d.lower().startswith("slskd-"): cands.append(os.path.join(DESKTOP, d, SLSKD_BIN))
    except Exception:
        pass
    return next((c for c in cands if os.path.isfile(c)), None)


def slskd_running() -> bool:
    import urllib.request, urllib.error
    try:
        urllib.request.urlopen(SLSKD_WEB, timeout=2); return True
    except urllib.error.HTTPError:
        return True          # it answered (e.g. 401) -> it's up
    except Exception:
        return False


_SLSKD_PROC = None
_JOB = None
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# other people's searches we couldn't answer (closed port) and similar background noise
_SLSKD_HIDE = re.compile(r"(?i)resolve search response|post-login actions|distributed|parent candidate|"
                         r"failed attempt #\d|did not complete successfully|task for download")
_SLSKD_SHOW = re.compile(r"(?i)\b(WRN|ERR|FTL|warn|error|fatal)\b|logged in|disconnected|connected to the soulseek|"
                         r"invalid password|already logged in|share scan.*(complete|found)")


def _kill_with_app(proc):
    """Windows: put slskd in a job object so it can never outlive musicz (even if musicz crashes)."""
    global _JOB
    if os.name != "nt": return
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        if _JOB is None:
            _JOB = k32.CreateJobObjectW(None, None)
            class BASIC(ctypes.Structure):
                _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                            ("SchedulingClass", wintypes.DWORD)]
            class IO(ctypes.Structure):
                _fields_ = [(n, ctypes.c_uint64) for n in ("r", "w", "o", "rt", "wt", "ot")]
            class EXT(ctypes.Structure):
                _fields_ = [("Basic", BASIC), ("Io", IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                            ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                            ("PeakJobMemoryUsed", ctypes.c_size_t)]
            info = EXT(); info.Basic.LimitFlags = 0x2000          # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            k32.SetInformationJobObject(_JOB, 9, ctypes.byref(info), ctypes.sizeof(info))
        k32.AssignProcessToJobObject(_JOB, wintypes.HANDLE(proc._handle))
    except Exception:
        pass


def start_slskd(log) -> bool:
    """Runs slskd hidden, as part of musicz: no console window, its important messages go to musicz's
    terminal, and it stops when musicz closes."""
    global _SLSKD_PROC
    if slskd_running(): return True
    exe = find_slskd_exe()
    if not exe:
        log("slskd isn't installed yet — use Setup first."); return False
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    env = dict(os.environ)
    if os.name != "nt": env["SLSKD_APP_DIR"] = SLSKD_APP_DIR       # same settings folder musicz writes
    _SLSKD_PROC = subprocess.Popen([exe], cwd=os.path.dirname(exe), creationflags=flags, env=env,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, encoding="utf-8", errors="replace", bufsize=1)
    _kill_with_app(_SLSKD_PROC)

    def relay(proc=_SLSKD_PROC):
        for line in proc.stdout:
            line = _ANSI.sub("", line).strip()
            if line and _SLSKD_SHOW.search(line) and not _SLSKD_HIDE.search(line):
                log(f"[slskd] {line[-220:]}")
        log("[slskd] stopped.")
    threading.Thread(target=relay, daemon=True).start()
    log("Starting slskd...")
    for _ in range(40):
        time.sleep(1.5)
        if slskd_running():
            log("slskd is up. Giving it a few seconds to log in to Soulseek..."); time.sleep(6); return True
        if _SLSKD_PROC.poll() is not None:
            break
    log("[!] slskd didn't start. Check your login in Setup.")
    return False


def stop_slskd(log=None):
    global _SLSKD_PROC
    if _SLSKD_PROC and _SLSKD_PROC.poll() is None:
        _SLSKD_PROC.terminate()
        try: _SLSKD_PROC.wait(5)
        except Exception: _SLSKD_PROC.kill()
    _SLSKD_PROC = None
    if os.name == "nt":                     # also one left over from the old .bat launcher
        subprocess.run(["taskkill", "/im", "slskd.exe", "/f"], capture_output=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    if log: log("slskd stopped.")


def yml_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def write_slskd_config(user: str, password: str, shares: list) -> str:
    os.makedirs(SLSKD_APP_DIR, exist_ok=True)
    if os.path.exists(SLSKD_YML):
        shutil.copy2(SLSKD_YML, SLSKD_YML + ".bak")
    key = "musicbot_" + secrets.token_hex(16)
    lines = ["soulseek:", f"  username: {yml_quote(user)}", f"  password: {yml_quote(password)}",
             "  listen_port: 50300", "", "shares:", "  directories:"]
    lines += [f"    - {yml_quote(os.path.normpath(p))}" for p in shares]          # backslashes: see notes
    lines += ["", "web:", "  authentication:", "    api_keys:", "      music_bot:",
              f"        key: {key}", "        role: administrator", "        cidr: 127.0.0.1/32,::1/128", ""]
    with open(SLSKD_YML, "w", encoding="utf-8") as f: f.write("\n".join(lines))
    return key


def download_slskd(log) -> bool:
    import requests
    target = os.path.join(DATA_DIR, "slskd")
    tmp = os.path.join(DATA_DIR, "slskd.zip")
    log(f"Downloading slskd {SLSKD_VERSION} (about 60 MB)...")
    try:
        with requests.get(SLSKD_URL, stream=True, timeout=30) as r:
            r.raise_for_status()
            total, done, last = int(r.headers.get("content-length") or 0), 0, 0
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk); done += len(chunk)
                    if total and done * 10 // total > last:
                        last = done * 10 // total; log(f"   {last * 10}%")
        with zipfile.ZipFile(tmp) as z: z.extractall(target)
        os.remove(tmp)
        if os.name != "nt":                                  # zip files don't keep the "can run" flag
            exe = os.path.join(target, SLSKD_BIN)
            os.chmod(exe, 0o755)
            if IS_MAC: subprocess.run(["xattr", "-dr", "com.apple.quarantine", target], capture_output=True)
        log("slskd installed.")
        return True
    except Exception as e:
        log(f"[!] slskd download failed: {e}")
        return False


# ----------------------------------------------------------------------------------------------- music files
def library_stats(path: str):
    n = size = 0
    for root, _, files in os.walk(path):
        for f in files:
            if f.lower().endswith(".mp3"):
                n += 1
                try: size += os.path.getsize(os.path.join(root, f))
                except OSError: pass
    return n, size


def copy_tree_no_overwrite(src: str, dst: str, log) -> int:
    copied = 0
    for root, _, files in os.walk(src):
        rel = os.path.relpath(root, src)
        for f in files:
            d = os.path.join(dst, rel, f)
            if os.path.exists(d): continue
            os.makedirs(os.path.dirname(d), exist_ok=True)
            shutil.copy2(os.path.join(root, f), d); copied += 1
            if copied % 100 == 0: log(f"   {copied} files copied...")
    return copied


# ----------------------------------------------------------------------------------------------- log plumbing
class QueueWriter(io.TextIOBase):
    """Sends print() output from the bot (running in a thread) to the window."""
    def __init__(self, q): self.q = q
    def write(self, s):
        if s: self.q.put(s)
        return len(s)
    def flush(self): pass



# ----------------------------------------------------------------------------------------------- look & feel
UI_FONT = "Segoe UI" if os.name == "nt" else ("Helvetica Neue" if IS_MAC else "Helvetica")
MONO_FONT = "Cascadia Mono" if os.name == "nt" else ("Menlo" if IS_MAC else "DejaVu Sans Mono")
BG, CARD, BORDER = "#f2f2f5", "#ffffff", "#e5e5ea"
TEXT, MUTED, ACCENT = "#1d1d1f", "#86868b", "#1d1d1f"   # black & white UI
FIELD, HOVER = "#f5f5f7", "#f5f5f8"
TERM_BG, TERM_BAR, TERM_FG = "#1c1c1e", "#2c2c2e", "#e5e5ea"
UI_SCALE = 1.0          # 1.0 at 100% Windows scaling, 1.5 at 150%... set when the window opens


def enable_sharp_text():
    """Tell Windows musicz draws itself at full resolution (otherwise it stretches the window like a
    photo at 125%/150% scaling and everything looks blurry). Must run before the first window."""
    if os.name != "nt": return
    try:
        import ctypes
        try: ctypes.windll.shcore.SetProcessDpiAwareness(2)          # per-monitor
        except Exception: ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def setup_scale(root):
    """Measure the screen once; every pixel size in the app goes through px()."""
    global UI_SCALE, UI_FONT
    try: UI_SCALE = float(os.environ.get("MUSICZ_SCALE") or 0) or max(1.0, root.winfo_fpixels("1i") / 96.0)
    except Exception: UI_SCALE = 1.0
    if os.environ.get("MUSICZ_SCALE"): root.tk.call("tk", "scaling", UI_SCALE * 96 / 72)
    if os.name == "nt":
        try:
            from tkinter import font as tkfont
            if "Segoe UI Variable Text" in tkfont.families(root): UI_FONT = "Segoe UI Variable Text"   # Windows 11
        except Exception:
            pass


def px(n) -> int:
    return int(round(n * UI_SCALE))


def style_titlebar(win, color=BG):
    """Windows 11: title bar in the window's own colour and rounded corners (no white strip on top)."""
    if os.name != "nt": return
    try:
        import ctypes
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
        c = color.lstrip("#"); ref = int(c[4:6] + c[2:4] + c[0:2], 16)          # COLORREF is 0x00BBGGRR
        dwm = ctypes.windll.dwmapi
        for attr, val in ((35, ref), (36, 0x001F1D1D), (33, 2)):           # caption colour, text colour, round
            v = ctypes.c_int(val)
            dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))
    except Exception:
        pass


def apply_theme(root):
    st = ttk.Style(root)
    st.theme_use("clam")
    st.configure(".", background=BG, foreground=TEXT, font=(UI_FONT, 10))
    st.configure("TFrame", background=BG)
    st.configure("TLabel", background=BG, foreground=TEXT)
    st.configure("TCheckbutton", background=BG)
    st.configure("Mac.TEntry", fieldbackground=FIELD, bordercolor=BORDER, lightcolor=BORDER,
                 darkcolor=BORDER, padding=(px(8), px(3)))
    st.map("Mac.TEntry", bordercolor=[("focus", ACCENT)], lightcolor=[("focus", ACCENT)])
    st.configure("TEntry", fieldbackground="#ffffff", bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
                 padding=(px(6), px(3)))
    st.configure("TButton", background="#e8e8ed", bordercolor=BORDER, lightcolor="#e8e8ed",
                 darkcolor="#e8e8ed", padding=(px(12), px(5)), relief="flat")
    st.map("TButton", background=[("active", "#dcdce1")])
    # thin scrollbars without arrows, like macOS / Windows 11
    for orient in ("Vertical", "Horizontal"):
        name = f"Thin.{orient}.TScrollbar"
        st.layout(name, [(f"{orient}.Scrollbar.trough", {"sticky": "nswe", "children": [
            (f"{orient}.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])
        st.configure(name, troughcolor=CARD, background="#d1d1d6", bordercolor=CARD, lightcolor="#d1d1d6",
                     darkcolor="#d1d1d6", arrowsize=px(7), width=px(7), gripcount=0, relief="flat")
        st.map(name, background=[("active", "#aeaeb2"), ("pressed", "#8e8e93")])
        dark = f"Dark.{orient}.TScrollbar"
        st.layout(dark, st.layout(name))
        st.configure(dark, troughcolor=TERM_BG, background="#48484a", bordercolor=TERM_BG, lightcolor="#48484a",
                     darkcolor="#48484a", arrowsize=px(7), width=px(7), gripcount=0, relief="flat")
    root.option_add("*TCombobox*Listbox.font", (UI_FONT, 10))


def round_rect(cv, x0, y0, x1, y1, r, **kw):
    """Rounded rectangle on a canvas (smooth polygon)."""
    r = max(0, min(r, (x1 - x0) / 2, (y1 - y0) / 2))
    pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1, x0 + r, y1,
           x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
    return cv.create_polygon(pts, smooth=True, splinesteps=max(12, px(12)), **kw)


class RoundCard(tk.Frame):
    """A frame with rounded corners. Put widgets in it like a normal Frame; pack() places the card.
    expand=True: the card fills the space it's given (inner content stretches)."""
    def __init__(self, parent, fill=CARD, border=BORDER, radius=14, pad=14, expand=False, outer_bg=None):
        self._cv = tk.Canvas(parent, bg=outer_bg or parent.cget("bg"), highlightthickness=0, bd=0, height=px(60))
        super().__init__(self._cv, bg=fill)
        self._fill, self._border, self._r, self._pad, self._expand = fill, border, px(radius), px(pad), expand
        self._win = self._cv.create_window(self._pad, self._pad, window=self, anchor="nw")
        self._cv.bind("<Configure>", self._layout)
        if not expand:
            self.bind("<Configure>", self._fit, add="+")
            self.after_idle(self._fit)

    def _fit(self, _=None):
        self.update_idletasks()
        h = self.winfo_reqheight() + 2 * self._pad
        if int(self._cv.cget("height")) != h: self._cv.configure(height=h)

    def _layout(self, e):
        cv, p = self._cv, self._pad
        cv.delete("bg")
        round_rect(cv, 0, 0, e.width - 1, e.height - 1, self._r, fill=self._fill,
                   outline=self._border or self._fill, width=1, tags="bg")
        cv.tag_lower("bg")
        cv.itemconfigure(self._win, width=max(1, e.width - 2 * p))
        if self._expand: cv.itemconfigure(self._win, height=max(1, e.height - 2 * p))

    # placing the card means placing its canvas
    def pack(self, **kw): self._cv.pack(**kw)
    def pack_forget(self): self._cv.pack_forget()
    def grid(self, **kw): self._cv.grid(**kw)
    def winfo_ismapped(self): return self._cv.winfo_ismapped()


def card(parent, **kw):
    return RoundCard(parent, **kw)


def placeholder(entry, text):
    """Grey hint text inside an entry, like macOS."""
    def show(_=None):
        if not entry.get():
            entry.insert(0, text); entry.configure(foreground=MUTED); entry._ph = True
    def hide(_=None):
        if getattr(entry, "_ph", False):
            entry.delete(0, "end"); entry.configure(foreground=TEXT); entry._ph = False
    entry.bind("<FocusIn>", hide); entry.bind("<FocusOut>", show)
    real_get = entry.get
    entry.get = lambda: "" if getattr(entry, "_ph", False) else real_get()
    real_insert = entry.insert
    def insert(i, s):
        if getattr(entry, "_ph", False) and s != text:
            real_delete(0, "end"); entry.configure(foreground=TEXT); entry._ph = False
        real_insert(i, s)
    real_delete = entry.delete
    def delete(a, b=None):
        real_delete(a, b)
        if entry.focus_get() is not entry and not real_get(): show()
    entry.insert, entry.delete = insert, delete
    show()


class MacSlider(tk.Canvas):
    """Thin macOS-style slider: grey track, dark fill, white round knob."""
    def __init__(self, parent, lo, hi, value, command, length=130):
        self.L, self.H = px(length), px(20)
        super().__init__(parent, width=self.L, height=self.H, bg=parent.cget("bg"), highlightthickness=0, cursor="hand2")
        self.lo, self.hi, self.v, self.cmd = lo, hi, value, command
        for ev in ("<Button-1>", "<B1-Motion>"): self.bind(ev, self._drag)
        self._draw()

    def _x(self): m = px(8); return m + (self.v - self.lo) / (self.hi - self.lo) * (self.L - 2 * m)

    def _draw(self):
        self.delete("all"); x, m, c = self._x(), px(8), self.H / 2
        self.create_line(m, c, self.L - m, c, fill="#d1d1d6", width=px(4), capstyle="round")
        self.create_line(m, c, x, c, fill=ACCENT, width=px(4), capstyle="round")
        self.create_oval(x - px(8), c - px(8), x + px(8), c + px(8), fill="#ffffff", outline="#c7c7cc")

    def _drag(self, e):
        m = px(8)
        self.v = min(self.hi, max(self.lo, self.lo + (e.x - m) / (self.L - 2 * m) * (self.hi - self.lo)))
        self._draw(); self.cmd(self.v)


class PillButton(tk.Canvas):
    """Rounded macOS-style button drawn on a canvas. kind: primary | danger | secondary | ghost."""
    COLORS = {"primary": ("#1d1d1f", "#3a3a3c", "#ffffff"), "danger": ("#48484a", "#5a5a5e", "#ffffff"),
              "secondary": ("#e8e8ed", "#dcdce1", "#1d1d1f"), "ghost": (None, "#e6e6eb", "#1d1d1f")}

    def __init__(self, parent, text, command, kind="secondary", big=False):
        self.bgc = parent.cget("bg")
        self.font = (UI_FONT, 11 if big else 10, "bold" if kind in ("primary", "danger") else "normal")
        self.pad_x, self.h = (px(22), px(40)) if big else (px(14), px(30))
        tmp = tk.Label(parent, text=text, font=self.font)
        w = tmp.winfo_reqwidth() + self.pad_x * 2 - px(8); tmp.destroy()
        super().__init__(parent, width=w, height=self.h, bg=self.bgc, highlightthickness=0, cursor="hand2")
        self.text, self.command, self.kind, self.state, self.hover = text, command, kind, "normal", False
        self.bind("<Enter>", lambda e: self._set_hover(True)); self.bind("<Leave>", lambda e: self._set_hover(False))
        self.bind("<ButtonRelease-1>", self._click)
        self.bind("<Configure>", lambda e: self._draw())
        self._draw()

    def _set_hover(self, v): self.hover = v; self._draw()

    def _click(self, e):
        if self.state != "disabled" and 0 <= e.x <= self.winfo_width() and 0 <= e.y <= self.winfo_height():
            self.command()

    def _draw(self):
        self.delete("all")
        w, h = int(self.winfo_width() or self.cget("width")), int(self.cget("height"))
        if w < 4: w = int(self.cget("width"))
        base, hov, fg = self.COLORS[self.kind]
        fill = hov if self.hover else base
        if self.state == "disabled":
            fill, fg = ("#ececf0" if base else None), "#b0b0b5"
        if fill: round_rect(self, 0, 0, w - 1, h - 1, h / 2, fill=fill, outline=fill)
        self.create_text(w / 2, h / 2, text=self.text, fill=fg, font=self.font)

    def configure(self, cnf=None, **kw):
        if "state" in kw:
            self.state = kw.pop("state"); self.configure(cursor="arrow" if self.state == "disabled" else "hand2")
        if "text" in kw:
            self.text = kw.pop("text")
        if kw or cnf: super().configure(cnf, **kw)
        self._draw()
    config = configure

# ----------------------------------------------------------------------------------------------- feature 1 widgets
STATUS_COLORS = {"Waiting": "#aeaeb2", "Looking up": "#aeaeb2", "Searching": "#1d1d1f", "Downloading": "#1d1d1f",
                 "Done": "#30b158", "Failed": "#e5483d", "Not Found": "#f29a1a", "Retry later": "#f29a1a",
                 "Missing": "#e5483d"}
# soft status pills: (background, text)
STATUS_PILL = {"Done": ("#e4f6e9", "#1e7d38"), "Failed": ("#fde8e6", "#c0392b"), "Missing": ("#fde8e6", "#c0392b"),
               "Not Found": ("#fff1dd", "#a86200"), "Retry later": ("#fff1dd", "#a86200"),
               "Searching": ("#ececf1", "#1d1d1f"), "Downloading": ("#ececf1", "#1d1d1f")}


class StatusPill(tk.Canvas):
    """SLSK status in the top bar: red = off, yellow = connecting, green = connected. Click to start/stop."""
    STATES = {"off": ("#e5483d", "SLSK Off", "Start SLSK"), "connecting": ("#f5b400", "Connecting…", "Stop SLSK"),
              "nologin": ("#f29a1a", "Not logged in", "Stop SLSK"), "on": ("#30b158", "SLSK Connected", "Stop SLSK")}

    def __init__(self, parent, command):
        self.W, self.H = px(162), px(32)
        super().__init__(parent, width=self.W, height=self.H, bg=parent.cget("bg"), highlightthickness=0, cursor="hand2")
        self.state, self.hover, self.command = "connecting", False, command
        self.bind("<Enter>", lambda e: self._h(True)); self.bind("<Leave>", lambda e: self._h(False))
        self.bind("<ButtonRelease-1>", lambda e: self.command(self.state))
        self._draw()

    def _h(self, v): self.hover = v; self._draw()

    def set(self, state):
        if state != self.state: self.state = state; self._draw()

    def _draw(self):
        self.delete("all")
        color, text, hover_text = self.STATES[self.state]
        w, h = self.W, self.H
        round_rect(self, 0, 0, w - 1, h - 1, h / 2, fill="#ececf1" if self.hover else "#ffffff", outline=BORDER)
        c = h / 2
        self.create_oval(px(13), c - px(5), px(23), c + px(5), fill=color, outline="")
        self.create_text(px(32), c, text=hover_text if self.hover else text, anchor="w", fill=TEXT,
                         font=(UI_FONT, 10, "bold"))


class Mascot:
    """The arrow. Lives in the left gutter of the song list, points at the song being worked on,
    taps impatiently when idle, and flies into errors and bonks them."""
    def __init__(self, songs):
        import mascot_sprite as ms
        self.s, cv = songs, songs.cv
        big = UI_SCALE >= 1.4 and getattr(ms, "PNG_B64_2X", None)
        sheet = tk.PhotoImage(data=ms.PNG_B64_2X if big else ms.PNG_B64)
        S = ms.SIZE * (2 if big else 1)
        self.S, self.k = S, S / ms.SIZE                      # k: sprite pixels per design pixel
        self.frames, self.ms = {}, {}
        for r, (name, n, ms_) in enumerate(ms.ANIMS):
            fr = []
            for c in range(n):
                im = tk.PhotoImage(width=S, height=S)
                im.tk.call(im, "copy", sheet, "-from", c * S, r * S, c * S + S, r * S + S, "-to", 0, 0)
                fr.append(im)
            self.frames[name], self.ms[name] = fr, ms_
        self._sheet = sheet
        self.home = px(6)
        self.x, self.y = float(self.home), 2.0
        self.item = cv.create_image(self.x, self.y, image=self.frames["idle"][0], anchor="nw", tags="mascot")
        self.anim, self.i, self.active = "idle", 0, None
        self.script = []          # list of steps while doing a bonk/celebration
        self.errors, self.dones = [], []
        self._tick()

    def error(self, key): self.errors.append(key)
    def done(self, key):
        if len(self.dones) < 2: self.dones.append(key)

    def _row_y(self, key):
        i = self.s.index.get(key)
        return None if i is None else self.s.row_top(i) + (self.s.row_h() - self.S) // 2 - px(2)

    def _start_bonk(self, key):
        y = self._row_y(key)
        if y is None: return
        self.s.see(key)
        wall = self.s.status_x() - px(4) - self.S
        steps = [("move", self.home, y)]
        steps += [("frame", "error", k) for k in (0, 1, 2, 1, 2)]
        x = self.home
        while x < wall:                                     # full speed
            x = min(wall, x + px(22)); steps.append(("fly", x, y))
        steps += [("frame", "error", k) for k in range(5, 14)]
        while x > self.home:
            x = max(self.home, x - px(10)); steps.append(("back", x, y))
        self.script = steps

    def _tick(self):
        cv = self.s.cv
        delay = 70
        if not self.script:
            if self.errors: self._start_bonk(self.errors.pop(0))
            elif self.dones:
                key = self.dones.pop(0); y = self._row_y(key)
                if y is not None:
                    self.script = [("move", self.home, y)] + [("frame", "done", k) for k in range(12)]
        if self.script:
            step = self.script.pop(0)
            if step[0] == "move":
                self.x, self.y = step[1], step[2]
            elif step[0] == "frame":
                cv.itemconfigure(self.item, image=self.frames[step[1]][step[2]]); delay = self.ms[step[1]]
            elif step[0] == "fly":
                self.x = step[1]; self.i += 1
                cv.itemconfigure(self.item, image=self.frames["error"][3 + self.i % 2]); delay = 25
            elif step[0] == "back":
                self.x = step[1]; cv.itemconfigure(self.item, image=self.frames["idle"][0]); delay = 30
        else:
            name = "idle"
            st = self.s.rows[self.s.index[self.active]]["status"] if self.active in self.s.index else None
            if st == "Searching": name = "search"
            elif st == "Downloading": name = "download"
            ty = self._row_y(self.active) if st in ("Searching", "Downloading") else cv.canvasy(0) + px(2)
            if ty is None: ty = cv.canvasy(0) + px(2)
            self.y += (ty - self.y) * 0.35
            if abs(ty - self.y) < 1: self.y = ty
            if name != self.anim: self.anim, self.i = name, 0
            fr = self.frames[name]; self.i = (self.i + 1) % len(fr)
            cv.itemconfigure(self.item, image=fr[self.i]); delay = self.ms[name]
        cv.coords(self.item, round(self.x), round(self.y)); cv.tag_raise("mascot")
        cv.after(delay, self._tick)


class SongList(tk.Frame):
    """The middle of the window: every song with its status, source and quality."""
    ROW, GUT = 40, 48

    def __init__(self, parent):
        super().__init__(parent, bg=CARD)
        self.hdr = tk.Canvas(self, height=px(26), bg=CARD, highlightthickness=0); self.hdr.pack(fill="x")
        body = tk.Frame(self, bg=CARD); body.pack(fill="both", expand=True)
        self.cv = tk.Canvas(body, bg=CARD, highlightthickness=0)
        self.sb = ttk.Scrollbar(body, orient="vertical", command=self.cv.yview, style="Thin.Vertical.TScrollbar")
        self.cv.configure(yscrollcommand=self.sb.set)
        self.cv.pack(side="left", fill="both", expand=True); self.sb.pack(side="right", fill="y")
        self.rows, self.index, self._hover = [], {}, None
        self.cv.bind("<Configure>", lambda e: self.redraw())
        self.cv.bind("<Motion>", self._motion); self.cv.bind("<Leave>", lambda e: self._set_hover(None))
        for w in (self.cv, self.hdr):
            w.bind("<Enter>", lambda e: self._wheel(True), add="+"); w.bind("<Leave>", lambda e: self._wheel(False), add="+")
        self.mascot = Mascot(self)

    def _wheel(self, on):
        if on:
            self.cv.bind_all("<MouseWheel>", lambda e: self.cv.yview_scroll(int(-e.delta / 120) or (-1 if e.delta > 0 else 1), "units"))
            self.cv.bind_all("<Button-4>", lambda e: self.cv.yview_scroll(-1, "units"))
            self.cv.bind_all("<Button-5>", lambda e: self.cv.yview_scroll(1, "units"))
        else:
            for ev in ("<MouseWheel>", "<Button-4>", "<Button-5>"): self.cv.unbind_all(ev)

    # geometry
    def row_h(self): return px(self.ROW)
    def row_top(self, i): return i * self.row_h()
    def _width(self): return max(self.cv.winfo_width(), px(500))
    def status_x(self): return int(self._width() * 0.50)
    def _cols(self):
        w = self._width(); sx = self.status_x()
        return {"song": px(self.GUT), "status": sx, "source": sx + px(160), "quality": w - px(82)}

    # data
    def add(self, key, song, status="Waiting", after=None, **kw):
        if key in self.index:
            self.set_row(key, status=status, **kw); return
        row = {"key": key, "song": song, "status": status, "pct": None, "source": "", "quality": ""}
        row.update({k: v for k, v in kw.items() if v is not None})
        pos = self.index[after] + 1 if after in self.index else len(self.rows)
        self.rows.insert(pos, row); self._reindex(); self.redraw()

    def add_many(self, items, after=None):
        """items: (key, song) pairs, inserted in order after `after` (or at the end)."""
        pos = self.index[after] + 1 if after in self.index else len(self.rows)
        new = [{"key": k, "song": s, "status": "Waiting", "pct": None, "source": "", "quality": ""}
               for k, s in items if k not in self.index]
        seen = set(); new = [r for r in new if not (r["key"] in seen or seen.add(r["key"]))]
        self.rows[pos:pos] = new; self._reindex(); self.redraw()

    def remove(self, key):
        if key in self.index:
            del self.rows[self.index[key]]; self._reindex(); self.redraw()

    def set_row(self, key, **kw):
        i = self.index.get(key)
        if i is None: return
        row = self.rows[i]
        for k, v in kw.items():
            if k == "pct" or v is not None: row[k] = v
        if kw.get("status") not in (None, "Downloading"): row["pct"] = None
        self._draw_row(i)

    def counts(self):
        c = {}
        for r in self.rows: c[r["status"]] = c.get(r["status"], 0) + 1
        return c

    def see(self, key):
        i = self.index.get(key)
        if i is None or not self.rows: return
        top, bot = self.cv.yview()
        n = len(self.rows)
        f = i / n
        if not (top <= f <= bot - 1 / n):
            self.cv.yview_moveto(max(0, f - (bot - top) / 3))

    def _reindex(self):
        self.index = {r["key"]: i for i, r in enumerate(self.rows)}

    # hover highlight
    def _motion(self, e):
        i = int(self.cv.canvasy(e.y) // self.row_h())
        self._set_hover(i if 0 <= i < len(self.rows) else None)

    def _set_hover(self, i):
        if i == self._hover: return
        old, self._hover = self._hover, i
        for j in (old, i):
            if j is not None and j < len(self.rows): self._draw_row(j)

    # drawing
    def redraw(self):
        cv = self.cv
        cv.delete("row")
        c = self._cols()
        self.hdr.delete("all")
        for name, x in (("SONG", c["song"]), ("STATUS", c["status"]), ("SOURCE", c["source"]), ("QUALITY", c["quality"])):
            self.hdr.create_text(x, px(12), text=name, anchor="w", fill="#a1a1a6", font=(UI_FONT, 8, "bold"))
        self.hdr.create_line(0, px(25), self.hdr.winfo_width(), px(25), fill=BORDER)
        for i in range(len(self.rows)): self._draw_row(i)
        if not self.rows:
            cv.create_text(self._width() / 2 + px(20), px(70), text="No songs yet — add an artist, album or song above.",
                           fill=MUTED, font=(UI_FONT, 10), tags="row")
        cv.configure(scrollregion=(0, 0, self._width(), max(len(self.rows) * self.row_h() + px(8), 1)))
        cv.tag_raise("mascot")

    def _fit(self, text, width, font_px=7):
        n = max(4, int(width / (font_px * UI_SCALE)))
        return text if len(text) <= n else text[:n - 1] + "…"

    def _draw_row(self, i):
        cv, r, c = self.cv, self.rows[i], self._cols()
        tag = f"r{id(r)}"
        cv.delete(tag)
        h = self.row_h(); y0 = self.row_top(i); ym = y0 + h / 2
        t = ("row", tag)
        if i == self._hover:
            round_rect(cv, px(self.GUT) - px(10), y0 + px(3), self._width() - px(6), y0 + h - px(3), px(9),
                       fill=HOVER, outline="", tags=t)
        else:
            cv.create_line(px(self.GUT), y0 + h - 1, self._width() - px(6), y0 + h - 1, fill="#f0f0f3", tags=t)
        dim = r["status"] in ("Waiting", "Looking up")
        cv.create_text(c["song"], ym, text=self._fit(r["song"], c["status"] - c["song"] - px(14)), anchor="w",
                       fill=MUTED if dim else TEXT, font=(UI_FONT, 10), tags=t)
        label = r["status"] + (f"  {r['pct']}%" if r["status"] == "Downloading" and r["pct"] is not None else "")
        if r["status"] == "Looking up": label = "Looking up…"
        pill = STATUS_PILL.get(r["status"])
        x = c["status"]
        if pill:
            bgc, fgc = pill
            tid = cv.create_text(x + px(11), ym, text=label, anchor="w", fill=fgc, font=(UI_FONT, 9, "bold"), tags=t)
            bx = cv.bbox(tid)
            round_rect(cv, x, ym - px(11), bx[2] + px(11), ym + px(11), px(11), fill=bgc, outline="", tags=t)
            if r["status"] == "Downloading" and r["pct"] is not None:       # progress fills the pill
                fx = x + (bx[2] + px(11) - x) * max(0, min(100, r["pct"])) / 100
                if fx - x > px(6):
                    round_rect(cv, x, ym - px(11), fx, ym + px(11), px(11), fill="#cfcfd6", outline="", tags=t)
            cv.tag_raise(tid)
        else:
            cv.create_oval(x + px(2), ym - px(3), x + px(8), ym + px(3), fill=STATUS_COLORS.get(r["status"], MUTED),
                           outline="", tags=t)
            cv.create_text(x + px(15), ym, text=label, anchor="w", fill=MUTED, font=(UI_FONT, 9), tags=t)
        cv.create_text(c["source"], ym, text=self._fit(r["source"], c["quality"] - c["source"] - px(10), 6.5),
                       anchor="w", fill=MUTED, font=(UI_FONT, 9), tags=t)
        cv.create_text(c["quality"], ym, text=r["quality"], anchor="w", fill=MUTED, font=(UI_FONT, 9), tags=t)
        cv.tag_raise("mascot")


class MissingView(tk.Frame):
    """Songs Soulseek didn't have after a few runs, with links to buy them."""
    ROW = 40

    def __init__(self, parent, app):
        super().__init__(parent, bg=CARD)
        self.app = app
        top = tk.Frame(self, bg=CARD); top.pack(fill="x", pady=(0, 6))
        tk.Label(top, text="Not on Soulseek after a few tries. Buy it on Bandcamp or Beatport, then add the file "
                           "here — musicz tags and sorts it.", bg=CARD, fg=MUTED, font=(UI_FONT, 9)).pack(side="left")
        PillButton(top, "Add bought files…", app.add_bought_files, kind="secondary").pack(side="right")
        body = tk.Frame(self, bg=CARD); body.pack(fill="both", expand=True)
        self.cv = tk.Canvas(body, bg=CARD, highlightthickness=0)
        sb = ttk.Scrollbar(body, orient="vertical", command=self.cv.yview, style="Thin.Vertical.TScrollbar")
        self.cv.configure(yscrollcommand=sb.set)
        self.cv.pack(side="left", fill="both", expand=True); sb.pack(side="right", fill="y")
        self.cv.bind("<Configure>", lambda e: self.refresh())
        self.items = []

    def refresh(self):
        import library_utils as L
        try: self.items = L.missing_songs()
        except Exception: self.items = []
        cv = self.cv; cv.delete("all")
        w = max(cv.winfo_width(), px(500)); R = px(self.ROW)
        if not self.items:
            cv.create_text(w / 2, px(50), text="Nothing missing. 🎉", fill=MUTED, font=(UI_FONT, 10))
        for i, e in enumerate(self.items):
            y0 = i * R; ym = y0 + R / 2
            cv.create_line(0, y0 + R - 1, w, y0 + R - 1, fill="#f0f0f3")
            cv.create_oval(px(6), ym - px(4), px(14), ym + px(4), fill=STATUS_COLORS["Missing"], outline="")
            cv.create_text(px(22), ym - px(8), text=SongList._fit(None, e["q"], w - px(420)), anchor="w", fill=TEXT, font=(UI_FONT, 10))
            cv.create_text(px(22), ym + px(10), text=f"tried {e.get('tries', 0)} runs · last {e.get('last', '')}", anchor="w",
                           fill=MUTED, font=(UI_FONT, 8))
            x = w - px(8)
            for label, fn, bold in (("✕", self._remove, False), ("Try again", self._retry, False),
                                    ("Beatport ↗", self._beatport, True), ("Bandcamp ↗", self._bandcamp, True)):
                t = cv.create_text(x, ym, text=label, anchor="e", fill=TEXT if bold else MUTED,
                                   font=(UI_FONT, 10, "bold" if bold else "normal"))
                bx = cv.bbox(t)
                hit = cv.create_rectangle(bx[0] - px(6), ym - px(13), bx[2] + px(6), ym + px(13), outline="", fill="")
                for it in (t, hit):
                    cv.tag_bind(it, "<Button-1>", lambda ev, e=e, fn=fn: fn(e))
                    cv.tag_bind(it, "<Enter>", lambda ev: cv.configure(cursor="hand2"))
                    cv.tag_bind(it, "<Leave>", lambda ev: cv.configure(cursor=""))
                x = bx[0] - px(22)
        cv.configure(scrollregion=(0, 0, w, max(len(self.items) * R, 1)))
        self.app._update_tabs()

    @staticmethod
    def _q(e):
        import urllib.parse
        return urllib.parse.quote_plus(f"{e.get('artist') or ''} {e.get('title') or e['q']}".strip())

    def _bandcamp(self, e): webbrowser.open(f"https://bandcamp.com/search?q={self._q(e)}&item_type=t")
    def _beatport(self, e): webbrowser.open(f"https://www.beatport.com/search/tracks?q={self._q(e)}")

    def _retry(self, e):
        import library_utils as L
        L.retry_miss(e["q"]); self.app.log(f"Will search for {e['q']} again.")
        self.app.songs.set_row(e["q"].lower(), status="Waiting", source="")
        self.refresh(); self.app._download_now([e["q"]])

    def _remove(self, e):
        import library_utils as L
        if not messagebox.askyesno(APP_NAME, f"Stop looking for “{e['q']}”?\nIt's removed from the song list too."): return
        L.clear_miss(e["q"]); L._remove_lines({e["q"]})
        self.app.songs.remove(e["q"].lower()); self.refresh()


def text_placeholder(txt, hint):
    """Grey hint inside a multi-line Text box."""
    def show(_=None):
        if not txt.get("1.0", "end-1c").strip():
            txt.delete("1.0", "end"); txt.insert("1.0", hint); txt.configure(foreground=MUTED); txt._ph = True
    def hide(_=None):
        if getattr(txt, "_ph", False):
            txt.delete("1.0", "end"); txt.configure(foreground=TEXT); txt._ph = False
    txt.bind("<FocusIn>", hide, add="+"); txt.bind("<FocusOut>", show, add="+")
    txt.value = lambda: "" if getattr(txt, "_ph", False) else txt.get("1.0", "end-1c")
    txt.show_hint = show
    show()


# ----------------------------------------------------------------------------------------------- the window
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        setup_scale(self)
        self.title("musicz")
        try:
            base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
            self.iconbitmap(os.path.join(base, "musicz.ico"))
        except Exception:
            pass
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h = min(px(1080), int(sw * 0.9)), min(px(780), int(sh * 0.88))
        self.geometry(f"{w}x{h}+{(sw - w) // 2}+{max(0, (sh - h) // 3)}")
        self.minsize(px(820), px(560))
        self.cfg = load_config()
        self.logq = queue.Queue()
        sys.stdout = sys.stderr = QueueWriter(self.logq)
        self.bot_thread = None
        self.bot = None            # download_tag_organize module, imported on first use
        self._build()
        self.after(50, lambda: style_titlebar(self))
        self.after(100, self._pump_log)
        self.after(200, self._startup)

    # ---- layout: status bar on top, Add songs, the song list, Logs drawer at the bottom
    def _build(self):
        self.configure(bg=BG)
        self.attributes("-alpha", float(self.cfg.get("opacity", 0.94)))
        apply_theme(self)
        self.evq = queue.Queue()

        root = tk.Frame(self, bg=BG); root.pack(fill="both", expand=True, padx=px(20), pady=(px(12), px(10)))

        # top bar: logo + name, login, USB chip, SLSK pill, More
        head = tk.Frame(root, bg=BG); head.pack(fill="x")
        try:
            import mascot_sprite as ms
            big = UI_SCALE >= 1.4 and getattr(ms, "PNG_B64_2X", None)
            sheet = tk.PhotoImage(data=ms.PNG_B64_2X if big else ms.PNG_B64)
            S = ms.SIZE * (2 if big else 1)
            self._logo = tk.PhotoImage(width=S, height=S)
            self._logo.tk.call(self._logo, "copy", sheet, "-from", 0, 0, S, S, "-to", 0, 0)
            tk.Label(head, image=self._logo, bg=BG).pack(side="left", padx=(0, px(6)))
        except Exception:
            pass
        tk.Label(head, text="musicz", bg=BG, fg=TEXT, font=(UI_FONT, 21, "bold")).pack(side="left")
        self.slskd_lbl = tk.Label(head, text="", bg=BG, fg=MUTED, font=(UI_FONT, 10))
        self.slskd_lbl.pack(side="left", padx=(px(14), 0), pady=(px(6), 0))
        self.more_btn = PillButton(head, "More  ▾", self._more_menu, kind="ghost")
        self.more_btn.pack(side="right")
        self.pill = StatusPill(head, self._pill_click); self.pill.pack(side="right", padx=px(8))
        self.usb = None
        self.usb_chip = tk.Label(head, text="", bg="#ffffff", fg=TEXT, font=(UI_FONT, 9), padx=px(10), pady=px(6),
                                 cursor="hand2", highlightthickness=1, highlightbackground=BORDER)
        self.usb_chip.bind("<Button-1>", lambda e: self._usb_menu())

        # add songs (hero)
        add = card(root, pad=18); add.pack(fill="x", pady=(px(12), 0))
        tk.Label(add, text="Add songs", bg=CARD, fg=TEXT, font=(UI_FONT, 14, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, px(8)))
        field = card(add, fill=FIELD, border=BORDER, radius=12, pad=8)
        field.grid(row=1, column=0, sticky="we")
        self.add_t = tk.Text(field, height=3, wrap="word", font=(UI_FONT, 11), relief="flat", undo=True, bd=0,
                             background=FIELD, foreground=TEXT, insertbackground=TEXT, padx=px(6), pady=px(2),
                             highlightthickness=0)
        self.add_t.pack(fill="x")
        text_placeholder(self.add_t, "Type or paste artists, albums or songs — one per line\n"
                                     "e.g.  Daft Punk   ·   Discovery   ·   One More Time")
        self.add_t.bind("<Return>", lambda e: (self.add_anything(), "break")[1])
        self.add_t.bind("<Shift-Return>", lambda e: None)
        add.columnconfigure(0, weight=1)
        self.add_btn = PillButton(add, "Add", self.add_anything, kind="primary", big=True)
        self.add_btn.grid(row=1, column=1, padx=(px(12), 0), sticky="n")
        tk.Label(add, text="Artist = all their albums   ·   Album = the whole album   ·   Song = just that song   ·   "
                           "Enter adds, Shift+Enter = new line",
                 bg=CARD, fg="#a1a1a6", font=(UI_FONT, 9)).grid(row=2, column=0, columnspan=2, sticky="w", pady=(px(8), 0))

        # bottom: footer + logs drawer (packed before the list so they keep their space)
        foot = tk.Frame(root, bg=BG); foot.pack(side="bottom", fill="x", pady=(px(8), 0))
        self.lib_lbl = tk.Label(foot, text="", bg=BG, fg=MUTED, font=(UI_FONT, 9), cursor="hand2")
        self.lib_lbl.pack(side="left"); self.lib_lbl.bind("<Button-1>", lambda e: self.open_library())
        try:
            import installer as _I
            tk.Label(foot, text=f"musicz {_I.VERSION}", bg=BG, fg="#b0b0b5", font=(UI_FONT, 8)).pack(side="right", padx=(px(14), 0))
        except Exception:
            pass
        tk.Label(foot, text="Transparency", bg=BG, fg=MUTED, font=(UI_FONT, 9)).pack(side="right", padx=(px(6), 0))
        MacSlider(foot, 0.75, 1.0, float(self.cfg.get("opacity", 0.94)), self._set_opacity).pack(side="right")

        drawer = card(root, fill=TERM_BG, border=TERM_BG, radius=12, pad=4)
        drawer.pack(side="bottom", fill="x", pady=(px(10), 0))
        bar = tk.Frame(drawer, bg=TERM_BG, cursor="hand2"); bar.pack(fill="x")
        self.logs_arrow = tk.Label(bar, text="▸  Logs", bg=TERM_BG, fg="#d0d0d5", font=(UI_FONT, 9, "bold"),
                                   padx=px(10), pady=px(4), cursor="hand2")
        self.logs_arrow.pack(side="left")
        self.last_line = tk.Label(bar, text="", bg=TERM_BG, fg="#8e8e93", font=(MONO_FONT, 9), anchor="w",
                                  cursor="hand2")
        self.last_line.pack(side="left", fill="x", expand=True, padx=(0, px(8)))
        for w in (bar, self.logs_arrow, self.last_line): w.bind("<Button-1>", lambda e: self._toggle_logs())
        self.term = tk.Frame(drawer, bg=TERM_BG)
        tk.Frame(self.term, bg="#2c2c2e", height=1).pack(fill="x", padx=px(8))
        body = tk.Frame(self.term, bg=TERM_BG); body.pack(fill="both", expand=True)
        self.log_box = tk.Text(body, height=8, wrap="word", font=(MONO_FONT, 10), state="disabled",
                               background=TERM_BG, foreground=TERM_FG, insertbackground="white", relief="flat",
                               borderwidth=0, padx=px(12), pady=px(8), selectbackground="#3a5a8a", highlightthickness=0)
        lsb = ttk.Scrollbar(body, orient="vertical", command=self.log_box.yview, style="Dark.Vertical.TScrollbar")
        self.log_box.configure(yscrollcommand=lsb.set)
        self.log_box.pack(side="left", fill="both", expand=True); lsb.pack(side="right", fill="y", pady=px(4))
        for tag, color in (("dim", "#8e8e93"), ("ok", "#5af78e"), ("warn", "#f3f99d"), ("err", "#ff6e67"), ("head", "#57c7ff")):
            self.log_box.tag_configure(tag, foreground=color)
        self.logs_open = False

        # song list (takes the rest)
        sc = card(root, pad=16, expand=True); sc.pack(fill="both", expand=True, pady=(px(12), 0))
        top = tk.Frame(sc, bg=CARD); top.pack(fill="x", pady=(0, px(6)))
        self.tab_songs = tk.Label(top, text="Songs", bg=CARD, fg=TEXT, font=(UI_FONT, 14, "bold"), cursor="hand2")
        self.tab_songs.pack(side="left")
        self.tab_missing = tk.Label(top, text="Missing", bg=CARD, fg=MUTED, font=(UI_FONT, 14, "bold"), cursor="hand2")
        self.tab_missing.pack(side="left", padx=(px(16), 0))
        self.tab_songs.bind("<Button-1>", lambda e: self._show_tab("songs"))
        self.tab_missing.bind("<Button-1>", lambda e: self._show_tab("missing"))
        self.count_lbl = tk.Label(top, text="", bg=CARD, fg=MUTED, font=(UI_FONT, 9))
        self.count_lbl.pack(side="left", padx=(px(14), 0), pady=(px(3), 0))
        self.stop_btn = PillButton(top, "■  Stop", self.stop_bot, kind="danger")
        self.stop_btn.pack(side="right"); self.stop_btn.configure(state="disabled")
        self.start_btn = PillButton(top, "▶  Start downloading", self.start_bot, kind="primary")
        self.start_btn.pack(side="right", padx=px(6))
        self.songs = SongList(sc); self.songs.pack(fill="both", expand=True)
        self.missing = MissingView(sc, self); self.tab = "songs"

        self.protocol("WM_DELETE_WINDOW", self.on_close)

    def _show_tab(self, which):
        self.tab = which
        if which == "songs":
            self.missing.pack_forget(); self.songs.pack(fill="both", expand=True)
        else:
            self.songs.pack_forget(); self.missing.pack(fill="both", expand=True); self.missing.refresh()
        self._update_tabs()

    def _update_tabs(self):
        try:
            import library_utils as L
            L.TRACKS_FILE = TRACKS
            n = len(L.missing_songs())
        except Exception:
            n = 0
        self.tab_missing.configure(text=f"Missing ({n})" if n else "Missing")
        self.tab_songs.configure(fg=TEXT if self.tab == "songs" else MUTED)
        self.tab_missing.configure(fg=TEXT if self.tab == "missing" else MUTED)
        if self.tab == "songs": self.count_lbl.pack(side="left", padx=(12, 0), pady=(3, 0))
        else: self.count_lbl.pack_forget()

    def add_bought_files(self):
        files = filedialog.askopenfilenames(title="Pick the songs you bought",
                                            filetypes=[("MP3 files", "*.mp3"), ("All files", "*.*")])
        if not files: return
        def work():
            self._load_bot()
            import library_utils as L
            for f in files:
                try:
                    q = L.add_bought_file(f)
                    if q:
                        self.log(f"Added bought song: {q}")
                        self.evq.put(("song", {"q": q, "status": "Done", "source": "Bought"}))
                except Exception as e:
                    self.log(f"[!] Couldn't add {os.path.basename(f)}: {e}")
            self.after(0, self.missing.refresh)
            self.after(0, self._refresh_status_now)
        self._bg(work)

    @staticmethod
    def _installed():
        try:
            import installer as I
            return I.applies() and I.is_installed_copy()
        except Exception:
            return False

    def _toggle_logs(self):
        self.logs_open = not self.logs_open
        if self.logs_open:
            self.term.pack(fill="both", expand=True); self.logs_arrow.configure(text="▾  Logs")
            self.log_box.see("end")
        else:
            self.term.pack_forget(); self.logs_arrow.configure(text="▸  Logs")

    def _more_menu(self):
        m = tk.Menu(self, tearoff=0, font=(UI_FONT, 10))
        for label, cmd in (("Edit song list…", self.edit_tracks), (None, None),
                           ("Open music folder", self.open_library), ("Change music folder…", self.change_library),
                           ("Share folders…", self.share_folders), (None, None),
                           ("Import music…", self.import_music), ("Export for another PC…", self.export_bundle),
                           ("USB drive…", self._usb_menu),
                           ("MusicBrainz contact email…", lambda: self._mb_contact_popup()),
                           (None, None), ("Soulseek login / setup…", self.setup_dialog),
                           ("Open slskd page", lambda: webbrowser.open(SLSKD_WEB))) + (
                           ((None, None), ("Check for updates…", lambda: self._check_updates(manual=True)),
                            ("Uninstall musicz…", lambda: uninstall_screen(self)))
                           if self._installed() else
                           ((None, None), ("Check for updates…", lambda: self._check_updates(manual=True)))
                           if IS_MAC else ()):
            if label: m.add_command(label=label, command=cmd)
            else: m.add_separator()
        b = self.more_btn
        try: m.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height() + 2)
        finally: m.grab_release()

    def _pill_click(self, state):
        if state == "off":
            self.pill.set("connecting")
            self._bg(lambda: (start_slskd(self.log) and self._check_login(), self.after(0, self._refresh_status_now)))
        else:
            if self._bot_running():
                if not messagebox.askyesno(APP_NAME, "Downloads are running. Stop them and turn SLSK off?"): return
                self.stop_bot()
            elif not messagebox.askyesno(APP_NAME, "Turn SLSK off? You stop sharing until you turn it back on."):
                return
            self._bg(lambda: (stop_slskd(self.log), self.after(0, self._refresh_status_now)))

    # ---- song list rows
    def _load_list_rows(self):
        """Show what's still in the song list as Waiting."""
        lines = [l.strip() for l in open(TRACKS, encoding="utf-8")] if os.path.exists(TRACKS) else []
        for r in [r for r in self.songs.rows if r["key"].startswith("line:") and r["status"] == "Waiting"]:
            self.songs.remove(r["key"])
        self.songs.add_many([("line:" + l.lower(), l) for l in lines if l])
        self._update_counts()

    def _update_counts(self):
        c = self.songs.counts()
        parts = [f"{c[k]} {k.lower()}" for k in ("Done", "Downloading", "Searching", "Waiting", "Looking up",
                                                  "Retry later", "Failed", "Not Found", "Missing") if c.get(k)]
        self.count_lbl.configure(text="  ·  ".join(parts))

    def _on_event(self, kind, kw):
        s = self.songs
        if kind == "lookup":
            for l in kw["lines"]:
                k = "line:" + l.lower()
                if k in s.index: s.set_row(k, status="Looking up")
                else: s.add(k, l, status="Looking up")
        elif kind == "queue":
            by_src = {}
            for q, src in kw["tasks"]: by_src.setdefault((src or "").lower(), []).append(q)
            for src, qs in by_src.items():
                anchor = "line:" + src
                items = []
                for q in qs:
                    k = q.lower()
                    if k in s.index:
                        if s.rows[s.index[k]]["status"] not in ("Done",): s.set_row(k, status="Waiting")
                    else: items.append((k, q))
                s.add_many(items, after=anchor if anchor in s.index else None)
            for l in kw["lines"]:
                k = "line:" + l.lower()
                if l.lower() in by_src: s.remove(k)
                elif k in s.index:
                    s.set_row(k, status="Not Found"); s.mascot.error(k)
        elif kind == "song":
            k = kw["q"].lower()
            if k not in s.index: s.add(k, kw["q"])
            prev = s.rows[s.index[k]]["status"]
            s.set_row(k, status=kw.get("status"), pct=kw.get("pct"), source=kw.get("source"),
                     quality=kw.get("quality"))
            st = kw.get("status")
            if st in ("Searching", "Downloading"): s.mascot.active = k
            if st in ("Failed", "Not Found", "Retry later", "Missing") and prev != st: s.mascot.error(k)
            if st == "Done" and prev != "Done" and kw.get("source") != "Library":
                s.mascot.done(k); self._usb_new_download()
        elif kind == "missing_changed":
            self._update_tabs()
            if self.tab == "missing": self.missing.refresh()
        elif kind in ("stopped", "finished"):
            for r in s.rows:
                if r["status"] in ("Searching", "Downloading", "Looking up"): s.set_row(r["key"], status="Waiting")
            s.mascot.active = None
        self._update_counts()

    def _set_opacity(self, v):
        v = round(float(v), 2)
        self.attributes("-alpha", v)
        self.cfg["opacity"] = v
        if not getattr(self, "_op_pending", False):
            self._op_pending = True
            self.after(800, lambda: (save_config(self.cfg), setattr(self, "_op_pending", False)))

    def center(self, win):
        win.update_idletasks()
        x = self.winfo_rootx() + (self.winfo_width() - win.winfo_width()) // 2
        y = self.winfo_rooty() + (self.winfo_height() - win.winfo_height()) // 3
        win.geometry(f"+{max(x, 0)}+{max(y, 0)}")

    # ---- logging
    def log(self, msg: str):
        self.logq.put(msg + "\n")

    def _pump_log(self):
        try:
            chunks = []
            while True: chunks.append(self.logq.get_nowait())
        except queue.Empty:
            pass
        try:
            for _ in range(400):
                self._on_event(*self.evq.get_nowait())
        except queue.Empty:
            pass
        if chunks:
            for line in reversed("".join(chunks).splitlines()):
                if line.strip() and not line.startswith("[slskd]") and not set(line.strip()) <= set("!=-"):
                    self.last_line.configure(text=line.strip()[:140]); break
            self.log_box.configure(state="normal")
            for line in "".join(chunks).splitlines(keepends=True):
                low = line.lower()
                tag = ("dim" if line.startswith("[slskd]") and "[!" not in line and "WRN" not in line
                       and "ERR" not in line else
                       "err" if ("error" in low or "[x]" in low or "failed" in low) else
                       "warn" if ("[alert]" in low or "could not" in low or "[!]" in low or "busy" in low) else
                       "ok" if ("sorted into" in low or "installed" in low or " is up" in low or "all done" in low) else
                       "head" if (line.startswith("---") or line.startswith("===")) else None)
                self.log_box.insert("end", line, tag)
            if int(self.log_box.index("end-1c").split(".")[0]) > 5000:
                self.log_box.delete("1.0", "1000.0")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")
        self.after(150, self._pump_log)

    def _bg(self, fn):
        threading.Thread(target=fn, daemon=True).start()

    # ---- status
    def _startup(self):
        first = first_run_migration(self.cfg, self.log)
        save_config(self.cfg)
        self.log(f"musicz ready. Song list: {TRACKS}")
        self._load_list_rows()
        self._update_tabs()
        self.after(1500, self._usb_watch)
        self.after(15000, self._check_updates)
        self._apply_mb_contact()
        self.after(2500, self._ask_mb_contact_once)
        self._refresh_status()
        if first or not os.path.exists(SLSKD_YML) or not find_slskd_exe():
            self.log("Welcome! Log in with your Soulseek account to start.")
            self.after(300, lambda: self.setup_dialog(login=True))
        else:
            self._starting = True; self.pill.set("connecting")
            self._bg(lambda: (start_slskd(self.log), self._check_login(), setattr(self, "_starting", False),
                              self.after(0, self._refresh_status_now)))
        self.after(800, self._offer_bundled_music)

    def _check_login(self, wait=30):
        """After slskd starts: confirm the Soulseek login worked, or say so clearly."""
        for _ in range(wait // 3):
            ok, state = soulseek_state()
            if ok: self.log(f"Logged in to Soulseek as {read_slskd_username() or 'you'}."); return True
            time.sleep(3)
        ok, state = soulseek_state()
        if ok is False:
            self.log(f"[!] Couldn't log in to Soulseek ({state or 'not connected'}). "
                     "Check the username and password: Setup... (another device using the same account also "
                     "logs you out).")
        return False

    def share_folders(self, first_time=False):
        """Pick folders that already have music and share them on Soulseek (files aren't moved)."""
        if first_time:
            if not messagebox.askyesno(APP_NAME, "Do you already have music on this PC?\n\n"
                                                 "Share it from the start: people on Soulseek block you less "
                                                 "when you share music too. Your files stay where they are."):
                return
        picked = []
        while True:
            d = filedialog.askdirectory(title="Pick a folder with music to share")
            if d: picked.append(d)
            if not d or not messagebox.askyesno(APP_NAME, f"Sharing {len(picked)} folder(s). Add another one?"):
                break
        if not picked: return

        def work():
            added = add_shares(picked)
            if not added:
                self.log("Those folders were already shared."); return
            for d in added:
                n, size = library_stats(d)
                self.log(f"Now sharing {d}  ({n} songs, {size / 1e9:.1f} GB)")
            time.sleep(3)          # slskd notices the settings change by itself
            rescan_shares()
            self.log("slskd is scanning the new folders — they're visible to others in a minute or two.")
        self._bg(work)

    def _offer_bundled_music(self):
        """Exported from another PC? A music_new.zip next to musicz.exe gets offered once."""
        here = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
        z = os.path.join(here, "music_new.zip")
        if os.path.isfile(z) and not self.cfg.get("imported_" + z):
            self.cfg["imported_" + z] = True; save_config(self.cfg)
            if messagebox.askyesno(APP_NAME, f"Found music_new.zip next to the app.\nImport it into {self.cfg['library']}?"):
                self._import_from(z)

    def _refresh_status(self):
        self._refresh_status_now()
        self.after(10000, self._refresh_status)

    def _refresh_status_now(self):
        def work():
            up = slskd_running()
            logged = soulseek_state()[0] if up else None
            n, size = library_stats(self.cfg["library"]) if os.path.isdir(self.cfg["library"]) else (0, 0)
            def ui():
                if not up:
                    if self.pill.state != "connecting" or not getattr(self, "_starting", False): self.pill.set("off")
                else:
                    self.pill.set("on" if logged else "nologin" if logged is False else "connecting")
                who = read_slskd_username()
                self.slskd_lbl.configure(text=f"logged in as {who}" if (up and logged and who) else "")
                self.lib_lbl.configure(text=f"{self.cfg['library']}   ·   {n} song{'' if n == 1 else 's'}"
                                            f"  ·  {size / 1e9:.1f} GB")
            self.after(0, ui)
        self._bg(work)

    # ---- bot
    def _load_bot(self):
        os.environ["MUSIC_LIBRARY_DIR"] = self.cfg["library"]
        os.chdir(DATA_DIR)                       # tracks.txt / blocked_users.txt live here
        if self.bot is None:
            import download_tag_organize as bot
            self.bot = bot
        import library_utils as L
        L.MUSIC_LIBRARY_DIR = self.cfg["library"]
        L.REJECTED_DIR = os.path.join(os.path.dirname(L.MUSIC_LIBRARY_DIR),
                                      os.path.basename(L.MUSIC_LIBRARY_DIR) + "_rejected")
        L.TRACKS_FILE = TRACKS
        self.bot.MUSIC_LIBRARY_DIR = self.cfg["library"]
        self.bot.TRACKS_FILE = TRACKS
        key = read_api_key()
        if key: self.bot.SLSKD_API_KEY = key
        self.bot.ON_EVENT = lambda kind, kw: self.evq.put((kind, kw))
        self._apply_mb_contact()

    def start_bot(self):
        if self.bot_thread and self.bot_thread.is_alive(): return
        if not read_api_key():
            messagebox.showwarning(APP_NAME, "slskd isn't set up yet (no API key in its settings).\nRun Setup first.")
            return
        self.start_btn.configure(state="disabled"); self.stop_btn.configure(state="normal")

        def run():
            try:
                if not start_slskd(self.log): return
                self._load_bot()
                self.log("\n================ Download run started ================")
                self.bot.main()
            except Exception as e:
                import traceback
                self.log(f"[x] The bot crashed: {e}\n{traceback.format_exc()}")
            finally:
                self.after(0, lambda: (self.start_btn.configure(state="normal"),
                                       self.stop_btn.configure(state="disabled")))
                if self.bot and not self.bot.STOP.is_set() and not self.bot.PENDING.empty():
                    self.after(500, self.start_bot)      # something was added just as the run ended
        self.bot_thread = threading.Thread(target=run, daemon=True)
        self.bot_thread.start()

    def stop_bot(self):
        if self.bot:
            self.bot.STOP.set()
            self.log("Stopping after the current step...")
        self.stop_btn.configure(state="disabled")

    # ---- song list
    def _bot_running(self):
        return bool(self.bot_thread and self.bot_thread.is_alive())

    def _download_now(self, lines):
        """New song-list lines start downloading right away: queued next in a running download,
        or a download run is started."""
        if not lines: return
        if self._bot_running():
            for l in lines: self.bot.PENDING.put(l)
            self.log(f"Queued next: {', '.join(lines)}")
        elif read_api_key():
            self._load_bot()
            for l in lines: self.bot.PENDING.put(l)      # goes first, before the rest of the list
            self.log(f"Starting the download for: {', '.join(lines)}")
            self.start_bot()

    def _add_lines(self, items):
        """items: (line, what). Put them in the song list and start downloading right away."""
        existing = open(TRACKS, encoding="utf-8").read() if os.path.exists(TRACKS) else ""
        have = {l.strip().lower() for l in existing.splitlines()}
        new = []
        for line, what in items:
            if line.lower() in have or line.lower() in (n.lower() for n in new):
                self.log(f"Already in the list: {line}"); continue
            if " - " in line and " - album:" not in line:          # a single song we may already have
                try:
                    self._load_bot()
                    import library_utils as L
                    art, title = line.split(" - ", 1)
                    if L.is_already_in_library({"query": line, "artist": art, "title": title, "album": None}):
                        self.log(f"Already downloaded: {line}")
                        self.songs.add(line.lower(), line, status="Done", source="Library"); continue
                except Exception:
                    pass
            new.append(line)
            self.log(f"Added {what + ': ' if what else ''}{line}")
        if not new: self._update_counts(); return
        with open(TRACKS, "a", encoding="utf-8") as f:
            f.write(("" if existing.endswith("\n") or not existing else "\n") + "\n".join(new) + "\n")
        for l in new: self.songs.add("line:" + l.lower(), l, status="Waiting")
        self._update_counts()
        self._download_now(new)

    def _add_line(self, line: str, what: str = ""):
        self._add_lines([(line, what)])

    def add_anything(self):
        texts = [l.strip() for l in self.add_t.value().splitlines() if l.strip()]
        if not texts: return
        self.add_t.delete("1.0", "end")
        if self.focus_get() is not self.add_t: self.add_t.show_hint()
        self.log(f"Looking up {len(texts)} thing(s)..." if len(texts) > 1 else f"Looking up \"{texts[0]}\"...")

        def work():
            import deezer_helper as dz
            sure, ask, missing = [], [], []
            for text in texts:
                if re.search(r"(^album\s*:)|(\s-\s*album\s*:)", text, re.IGNORECASE):
                    sure.append((text, "album")); continue
                try:
                    cands = dz.search_anything(text)
                except Exception as e:
                    self.log(f"[!] Couldn't look up \"{text}\" ({e})."); ask.append((text, self._manual(text))); continue
                pick = dz.obvious_choice(cands)
                if pick: sure.append((pick["line"], self._what(pick)))
                elif cands: ask.append((text, cands))
                else: missing.append(text)

            def ui():
                for t in missing:
                    self.log(f"Nothing found for \"{t}\". Check the spelling, or type it as \"Artist - Song\".")
                    self.songs.add("miss:" + t.lower(), t, status="Not Found", source="Deezer")
                    self.songs.mascot.error("miss:" + t.lower())
                if sure: self._add_lines(sure)
                if ask: self._check_these(ask)
                self._update_counts()
            self.after(0, ui)
        self._bg(work)

    @staticmethod
    def _what(c):
        return {"artist": "whole artist", "album": "album", "song": "song"}[c["kind"]]

    @staticmethod
    def _manual(text):
        """When the lookup site can't be reached: let the user say what it is."""
        if " - " in text:
            art, rest = text.split(" - ", 1)
            return [{"kind": "song", "title": rest, "artist": art, "line": text},
                    {"kind": "album", "title": rest, "artist": art, "line": f"{art} - album: {rest}"}]
        return [{"kind": "artist", "title": text, "artist": text, "line": text}]

    def _check_these(self, asks):
        """One window for every name that could be several things: pick one per line (or skip)."""
        win = tk.Toplevel(self, bg=BG); win.title("Check these"); win.transient(self); win.resizable(False, True)
        try: win.attributes("-alpha", float(self.cfg.get("opacity", 0.94)))
        except Exception: pass
        f = tk.Frame(win, bg=BG, padx=18, pady=16); f.pack(fill="both", expand=True)
        tk.Label(f, text="Check these", bg=BG, fg=TEXT, font=(UI_FONT, 14, "bold")).pack(anchor="w")
        tk.Label(f, text="These names could be more than one thing — pick what to download.",
                 bg=BG, fg=MUTED, font=(UI_FONT, 9)).pack(anchor="w", pady=(0, 8))
        outer = tk.Frame(f, bg=BG); outer.pack(fill="both", expand=True)
        cv = tk.Canvas(outer, bg=BG, highlightthickness=0, width=520)
        inner = tk.Frame(cv, bg=BG); cv.create_window(0, 0, window=inner, anchor="nw")
        if len(asks) > 2 or sum(len(c) for _, c in asks) > 8:
            sb = ttk.Scrollbar(outer, orient="vertical", command=cv.yview); sb.pack(side="right", fill="y")
            cv.configure(yscrollcommand=sb.set)
        cv.pack(side="left", fill="both", expand=True)
        icons = {"artist": "👤", "album": "💿", "song": "♪"}
        choices = []
        for text, cands in asks:
            var = tk.IntVar(value=0)
            choices.append((var, cands))
            tk.Label(inner, text=f"“{text}”", bg=BG, fg=TEXT, font=(UI_FONT, 11, "bold")).pack(anchor="w", pady=(8, 2))
            for n, c in enumerate(cands):
                row = tk.Frame(inner, bg=CARD, highlightthickness=1, highlightbackground=BORDER, padx=10, pady=5)
                row.pack(fill="x", pady=2)
                tk.Radiobutton(row, variable=var, value=n, bg=CARD, activebackground=CARD,
                               highlightthickness=0).pack(side="left")
                tk.Label(row, text=icons[c["kind"]], bg=CARD, fg=TEXT, font=(UI_FONT, 12), width=2).pack(side="left")
                sub = {"artist": "Artist · all studio albums", "album": f"Album · {c['artist']}",
                       "song": f"Song · {c['artist']}"}[c["kind"]]
                tk.Label(row, text=f"{c['title']}", bg=CARD, fg=TEXT, font=(UI_FONT, 10, "bold")).pack(side="left", padx=(4, 8))
                tk.Label(row, text=sub, bg=CARD, fg=MUTED, font=(UI_FONT, 9)).pack(side="left")
                for w in row.winfo_children()[1:] + [row]:
                    w.bind("<Button-1>", lambda e, v=var, n=n: v.set(n))
            row = tk.Frame(inner, bg=BG, padx=10); row.pack(fill="x")
            tk.Radiobutton(row, text="Skip this one", variable=var, value=-1, bg=BG, fg=MUTED, activebackground=BG,
                           highlightthickness=0, font=(UI_FONT, 9)).pack(side="left")
        inner.update_idletasks()
        cv.configure(scrollregion=(0, 0, inner.winfo_reqwidth(), inner.winfo_reqheight()),
                     width=max(520, inner.winfo_reqwidth()), height=min(440, inner.winfo_reqheight()))

        def go():
            picked = [(cands[v.get()]["line"], self._what(cands[v.get()])) for v, cands in choices if v.get() >= 0]
            win.destroy()
            if picked: self._add_lines(picked)
        btns = tk.Frame(f, bg=BG); btns.pack(fill="x", pady=(12, 0))
        PillButton(btns, "Add selected", go, kind="primary").pack(side="right")
        PillButton(btns, "Cancel", win.destroy, kind="secondary").pack(side="right", padx=6)
        win.bind("<Escape>", lambda e: win.destroy())
        self.center(win)

    def edit_tracks(self):
        if not (self.bot_thread and self.bot_thread.is_alive()):
            try:
                self._load_bot()
                import library_utils as L
                n = L.prune_downloaded_songs()
                if n: self.log(f"Removed {n} already-downloaded song(s) from the list (kept in done.txt).")
            except Exception as e:
                self.log(f"[!] Couldn't check the list against the library: {e}")
        win = tk.Toplevel(self, bg=BG); win.title("Song list — still to download"); win.geometry("640x620"); win.transient(self)
        try: win.attributes("-alpha", float(self.cfg.get("opacity", 0.94)))
        except Exception: pass
        help_txt = ("Only what's still missing is listed. Finished lines move to done.txt.\n"
                    "One line each:\n"
                    "   Artist                      → all studio albums\n"
                    "   Artist - album: Album name  → one album\n"
                    "   Artist - Song title         → one song")
        ttk.Label(win, text=help_txt, font=(MONO_FONT, 9), padding=12, justify="left", foreground=MUTED).pack(anchor="w")
        txt = scrolledtext.ScrolledText(win, wrap="none", font=(MONO_FONT, 10), undo=True, relief="flat",
                                        background=CARD, foreground=TEXT, padx=10, pady=8,
                                        highlightthickness=1, highlightbackground=BORDER)
        txt.pack(fill="both", expand=True, padx=10)
        if os.path.exists(TRACKS): txt.insert("1.0", open(TRACKS, encoding="utf-8").read())
        bar = tk.Frame(win, bg=BG, padx=10, pady=10); bar.pack(fill="x")

        before = {l.strip().lower() for l in (open(TRACKS, encoding="utf-8").read().splitlines()
                                              if os.path.exists(TRACKS) else []) if l.strip()}

        def save():
            body = txt.get("1.0", "end-1c").rstrip()
            with open(TRACKS, "w", encoding="utf-8") as f: f.write(body + ("\n" if body else ""))
            added = [l.strip() for l in body.splitlines() if l.strip() and l.strip().lower() not in before]
            self.log("Song list saved."); win.destroy()
            if not self._bot_running(): self._load_list_rows()
            self._download_now(added)
        PillButton(bar, "Save", save, kind="primary").pack(side="right")
        PillButton(bar, "Cancel", win.destroy, kind="secondary").pack(side="right", padx=6)
        self.center(win)
        ttk.Label(bar, text="New lines start downloading when you save.", foreground=MUTED).pack(side="left")

    # ---- library
    def open_library(self):
        os.makedirs(self.cfg["library"], exist_ok=True)
        self._open_path(self.cfg["library"])

    def change_library(self):
        d = filedialog.askdirectory(title="Choose the music library folder", initialdir=self.cfg["library"])
        if d:
            self.cfg["library"] = os.path.normpath(d); save_config(self.cfg)
            self.log(f"Library folder: {self.cfg['library']}\n"
                     "Remember: slskd only shares the folders listed in Setup.")
            self._refresh_status()

    def import_music(self):
        src = filedialog.askopenfilename(title="Pick music_new.zip (or Cancel to pick a folder)",
                                         filetypes=[("Zip", "*.zip")])
        if not src:
            src = filedialog.askdirectory(title="Pick a music folder to import")
        if src: self._import_from(src)

    def _import_from(self, src: str):
        lib = self.cfg["library"]

        def work():
            os.makedirs(lib, exist_ok=True)
            self.log(f"Importing music from {src} ... (existing songs are never overwritten)")
            if src.lower().endswith(".zip"):
                tmp = os.path.join(DATA_DIR, "_import")
                shutil.rmtree(tmp, ignore_errors=True)
                with zipfile.ZipFile(src) as z: z.extractall(tmp)
                inner = [d for d in os.listdir(tmp) if os.path.isdir(os.path.join(tmp, d))]
                base = os.path.join(tmp, inner[0]) if len(inner) == 1 and inner[0].lower().startswith("music") else tmp
                n = copy_tree_no_overwrite(base, lib, self.log)
                shutil.rmtree(tmp, ignore_errors=True)
            else:
                n = copy_tree_no_overwrite(src, lib, self.log)
            self.log(f"Imported {n} files into {lib}.")
        self._bg(work)

    def export_bundle(self):
        if self.bot_thread and self.bot_thread.is_alive():
            messagebox.showinfo(APP_NAME, "Stop the download run first, so no half-downloaded song gets packed.")
            return
        dest = filedialog.askdirectory(title="Where should the export folder go? (e.g. a USB stick)")
        if not dest: return
        with_music = messagebox.askyesno(APP_NAME, "Include your downloaded music (music_new.zip)?\n\n"
                                                   "The other PC starts with its own empty song list either way.")
        out = os.path.join(dest, "musicz_export")

        def work():
            os.makedirs(out, exist_ok=True)
            if getattr(sys, "frozen", False):
                if IS_MAC:                                   # .../musicz.app/Contents/MacOS/musicz
                    bundle = os.path.abspath(os.path.join(os.path.dirname(sys.executable), "..", ".."))
                    shutil.copytree(bundle, os.path.join(out, "musicz.app"), symlinks=True, dirs_exist_ok=True)
                else:
                    shutil.copy2(sys.executable, os.path.join(out, "musicz.exe"))
            self.log(f"Copied the musicz app to {out} (the song list stays on this computer)")
            if with_music and os.path.isdir(self.cfg["library"]):
                self.log("Zipping the music... (MP3s don't shrink, this is just to make one file)")
                zpath = os.path.join(out, "music_new.zip")
                with zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED, allowZip64=True) as z:
                    for root, _, files in os.walk(self.cfg["library"]):
                        for f in files:
                            full = os.path.join(root, f)
                            z.write(full, os.path.join("music_new", os.path.relpath(full, self.cfg["library"])))
                self.log(f"Music zipped: {os.path.getsize(zpath) / 1e9:.1f} GB")
            self.log(f"Export ready: {out}\nOn the other PC: run musicz.exe from that folder; "
                     "it offers to import music_new.zip and starts a new song list.")
            self._open_path(out)
        self._bg(work)

    # ---- setup
    def setup_dialog(self, login=False):
        win = tk.Toplevel(self, bg=BG); win.title("Log in" if login else "Setup"); win.transient(self)
        win.grab_set(); win.resizable(False, False)
        f = ttk.Frame(win, padding=20); f.pack(fill="both")
        ttk.Label(f, text="Log in to Soulseek" if login else "Setup", font=(UI_FONT, 16, "bold")).grid(
            row=0, column=0, columnspan=3, sticky="w")
        f.grid_rowconfigure(0, minsize=34)
        f = ttk.Frame(f); f.grid(row=1, column=0, columnspan=3, sticky="w")
        have_cfg = os.path.exists(SLSKD_YML) and not login     # login mode always asks for the account
        intro = ("musicz uses your Soulseek account to search and download. New to Soulseek? Just pick a "
                 "username and password — the account is created the first time you log in."
                 if login else "slskd connects you to Soulseek. Setup downloads it and writes its settings.")
        ttk.Label(f, text=intro, wraplength=460).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))
        ttk.Label(f, text="Soulseek username").grid(row=1, column=0, sticky="w")
        user_e = ttk.Entry(f, width=32); user_e.grid(row=1, column=1, columnspan=2, sticky="w", pady=3)
        if read_slskd_username(): user_e.insert(0, read_slskd_username())
        ttk.Label(f, text="Soulseek password").grid(row=2, column=0, sticky="w")
        pass_e = ttk.Entry(f, width=32, show="•"); pass_e.grid(row=2, column=1, columnspan=2, sticky="w", pady=3)
        ttk.Label(f, text="Music library").grid(row=3, column=0, sticky="w")
        lib_v = tk.StringVar(value=self.cfg["library"])
        ttk.Entry(f, textvariable=lib_v, width=44).grid(row=3, column=1, sticky="w", pady=3)
        ttk.Button(f, text="…", width=3,
                   command=lambda: lib_v.set(filedialog.askdirectory(initialdir=lib_v.get()) or lib_v.get())
                   ).grid(row=3, column=2, padx=4)
        old_music = os.path.join(DESKTOP, "music")
        share_old = tk.BooleanVar(value=os.path.isdir(old_music))
        if os.path.isdir(old_music):
            ttk.Checkbutton(f, text=f"Also share {old_music}", variable=share_old).grid(
                row=4, column=1, columnspan=2, sticky="w")
        note = ("You already have slskd settings. Saving replaces them (a .bak copy is kept).\n"
                "Leave the login empty to keep your current settings and only install slskd."
                if have_cfg else "The password is saved in slskd's settings file on this PC only.")
        ttk.Label(f, text=note, foreground=MUTED, wraplength=460).grid(row=5, column=0, columnspan=3, sticky="w", pady=8)

        def go():
            user, pw, lib = user_e.get().strip(), pass_e.get(), os.path.normpath(lib_v.get().strip())
            if not have_cfg and (not user or not pw):
                messagebox.showinfo(APP_NAME, "Type your Soulseek username and password.", parent=win); return
            self.cfg["library"] = lib; save_config(self.cfg)
            win.destroy()

            def work():
                os.makedirs(lib, exist_ok=True)
                if not find_slskd_exe() and not download_slskd(self.log): return
                if user and pw:
                    if slskd_running(): stop_slskd(self.log); time.sleep(2)
                    shares = [lib] + ([old_music] if share_old.get() and os.path.isdir(old_music) else [])
                    write_slskd_config(user, pw, shares)
                    self.log(f"slskd settings saved ({SLSKD_YML}). Shared: {', '.join(shares)}")
                if start_slskd(self.log) and user and pw:
                    if not self._check_login(): return
                self.log("Setup done. Add music with the boxes above, then press Start downloading.")
                if login and not self.cfg.get("share_asked"):
                    self.cfg["share_asked"] = True; save_config(self.cfg)
                    self.after(0, lambda: self.share_folders(first_time=True))
                self._refresh_status()
            self._bg(work)

        btns = tk.Frame(f, bg=BG); btns.grid(row=6, column=0, columnspan=3, sticky="e")
        PillButton(btns, "Cancel", win.destroy, kind="secondary").pack(side="right")
        PillButton(btns, "Log in" if login else "Save and install", go, kind="primary").pack(side="right", padx=6)
        pass_e.bind("<Return>", lambda e: go())
        self.center(win)
        (pass_e if user_e.get() else user_e).focus_set()

    # ---- USB drives: notice them, organize them, sync both ways (asks with popups first)
    def _usb_watch(self):
        def work():
            try:
                import usb_sync as U
                drives = U.list_drives()
            except Exception:
                drives = []
            self.after(0, lambda: self._usb_seen(drives))
        if not getattr(self, "_usb_busy", False): self._bg(work)
        self.after(4000, self._usb_watch)

    def _usb_seen(self, drives):
        if any(isinstance(w, tk.Toplevel) and w.winfo_exists() for w in self.winfo_children()):
            return                         # a popup (login, Check these…) is open: ask about the USB after it
        known = getattr(self, "_usb_known", None)
        ids = {d["id"]: d for d in drives}
        self._usb_known = ids
        act = getattr(self, "usb", None)
        if act and act["id"] not in ids:                       # pulled out
            self.usb = None; self._usb_chip_update()
            if getattr(self, "_usb_syncing", False):
                messagebox.showwarning(APP_NAME, f"The USB ({act['label']}) was removed while copying.\n"
                                                 "Nothing is lost — plug it back in and musicz carries on.")
            else:
                self.log(f"USB {act['label']} removed.")
        elif act:
            act.update(ids[act["id"]]); self._usb_chip_update()
        if known is None: known = {}
        for d in drives:
            if d["id"] in known: continue
            pref = self.cfg.setdefault("usb", {}).get(d["id"])
            if pref is None:
                self._usb_ask(d)
            elif pref.get("use") and not self.usb:
                self.usb = d; self._usb_chip_update(); self._usb_plan(ask=True)

    def _usb_ask(self, d):
        win = self._popup("USB found")
        f = win.body
        tk.Label(f, text=f"USB found: {d['label']}  ({d['root']})", bg=BG, fg=TEXT,
                 font=(UI_FONT, 14, "bold")).pack(anchor="w")
        tk.Label(f, text=f"{d['total'] / 1e9:.1f} GB  ·  {d['free'] / 1e9:.1f} GB free", bg=BG, fg=MUTED,
                 font=(UI_FONT, 9)).pack(anchor="w", pady=(0, 10))
        tk.Label(f, text="Use it for music? musicz organizes the songs on it into Artist / Album folders\n"
                         f"(in {os.path.join(d['root'], 'Music')}) and keeps it in sync with this PC.\n"
                         "You'll see exactly what it will do before anything changes.",
                 bg=BG, fg=TEXT, font=(UI_FONT, 10), justify="left").pack(anchor="w")

        def choose(use):
            win.destroy()
            if use is None: return                             # ask again next time it's plugged in
            self.cfg.setdefault("usb", {})[d["id"]] = {"use": use, "auto": True, "label": d["label"]}
            save_config(self.cfg)
            if use:
                self.usb = d; self._usb_chip_update(); self._usb_plan(ask=True)
            else:
                self.log(f"OK, musicz won't touch {d['label']}. (More ▾ → USB… to change that.)")
        btns = tk.Frame(f, bg=BG); btns.pack(fill="x", pady=(14, 0))
        PillButton(btns, "Use for music", lambda: choose(True), kind="primary").pack(side="right")
        PillButton(btns, "Not this one", lambda: choose(False), kind="secondary").pack(side="right", padx=6)
        PillButton(btns, "Ask later", lambda: choose(None), kind="ghost").pack(side="left")
        self.center(win)

    def _popup(self, title):
        win = tk.Toplevel(self, bg=BG); win.title(title); win.transient(self); win.resizable(False, False)
        try: win.attributes("-alpha", float(self.cfg.get("opacity", 0.94)))
        except Exception: pass
        win.body = tk.Frame(win, bg=BG, padx=px(20), pady=px(16)); win.body.pack(fill="both", expand=True)
        win.after(30, lambda: style_titlebar(win))
        win.bind("<Escape>", lambda e: win.destroy())
        return win

    def _usb_plan(self, ask=True, quiet_copy=False):
        """Scan the USB, then show what a sync would do (or, for new downloads, just copy them)."""
        d = self.usb
        if not d or getattr(self, "_usb_busy", False): return
        self._usb_busy = True; self._usb_chip_update("Scanning…")

        def work():
            import usb_sync as U
            try:
                plan = U.plan_sync(d["root"], self.cfg["library"],
                                   progress=lambda n, t: self.after(0, lambda: self._usb_chip_update(f"Scanning… {n}/{t}")))
            except Exception as e:
                self.log(f"[!] Couldn't read the USB: {e}"); plan = None
            def ui():
                self._usb_busy = False; self._usb_chip_update()
                if not plan: return
                d["songs"] = plan["usb_songs"]; self._usb_chip_update()
                if quiet_copy:
                    if plan["to_usb"]: self._usb_run(plan, {"to_usb": True}, popup=False)
                    return
                if not any(plan[k] for k in ("organize", "dupes", "untagged", "to_usb", "to_pc")):
                    if ask: self.log(f"USB {d['label']} is up to date ({plan['usb_songs']} songs)."); return
                if ask: self._usb_plan_popup(plan)
            self.after(0, ui)
        self._bg(work)

    def _usb_plan_popup(self, plan):
        import usb_sync as U
        d = self.usb
        win = self._popup("Sync USB")
        f = win.body
        tk.Label(f, text=f"Sync {d['label']}", bg=BG, fg=TEXT, font=(UI_FONT, 14, "bold")).pack(anchor="w")
        tk.Label(f, text="Tick what musicz should do. Nothing is deleted — duplicates go to a _duplicates folder.",
                 bg=BG, fg=MUTED, font=(UI_FONT, 9)).pack(anchor="w", pady=(0, 10))
        mb = lambda items, i=2: sum(x[i] for x in items) / 1e6
        ok, need, free = U.fits(plan, d["root"])
        n_org = len(plan["organize"]) + len(plan["untagged"]) + len(plan["dupes"])
        folders = ", ".join(f"{k} ({v})" for k, v in sorted(plan["folders"].items(), key=lambda x: -x[1])[:4])
        rows = [("organize", n_org, f"Organize {n_org} song(s) already on the USB into Artist / Album",
                 (f"from: {folders}" if folders else "") +
                 (f"  ·  {len(plan['dupes'])} duplicate(s) → _duplicates" if plan["dupes"] else "") +
                 (f"  ·  {len(plan['untagged'])} without tags → _Unsorted" if plan["untagged"] else ""),
                 [(a, b) for a, b in plan["organize"] + plan["untagged"] + plan["dupes"]]),
                ("to_usb", len(plan["to_usb"]), f"Copy {len(plan['to_usb'])} song(s) from this PC to the USB",
                 f"{mb(plan['to_usb']):,.0f} MB" + ("" if ok else f"  ·  ⚠ only {free / 1e9:.1f} GB free — the newest "
                                                         "songs that fit are copied"),
                 [(a, b) for a, b, _ in plan["to_usb"]]),
                ("to_pc", len(plan["to_pc"]), f"Copy {len(plan['to_pc'])} song(s) that are only on the USB to this PC",
                 f"{mb(plan['to_pc']):,.0f} MB  ·  they go into your music folder and get shared on Soulseek too",
                 [(a, b) for a, b, _, _ in plan["to_pc"]])]
        vars_ = {}
        for key, n, text, sub, items in rows:
            if not n: continue
            row = tk.Frame(f, bg=CARD, highlightthickness=1, highlightbackground=BORDER, padx=10, pady=8)
            row.pack(fill="x", pady=3)
            v = tk.BooleanVar(value=True); vars_[key] = v
            tk.Checkbutton(row, variable=v, bg=CARD, activebackground=CARD, highlightthickness=0).pack(side="left", anchor="n")
            txt = tk.Frame(row, bg=CARD); txt.pack(side="left", fill="x", expand=True)
            tk.Label(txt, text=text, bg=CARD, fg=TEXT, font=(UI_FONT, 10, "bold"), anchor="w").pack(fill="x")
            if sub: tk.Label(txt, text=sub, bg=CARD, fg=MUTED, font=(UI_FONT, 9), anchor="w", wraplength=460,
                             justify="left").pack(fill="x")
            PillButton(row, "See list", lambda t=text, it=items: self._usb_list(t, it, d["root"]),
                       kind="ghost").pack(side="right")
        auto = tk.BooleanVar(value=self.cfg.get("usb", {}).get(d["id"], {}).get("auto", True))
        tk.Checkbutton(f, text="Also copy new downloads to this USB automatically while it's plugged in",
                       variable=auto, bg=BG, activebackground=BG, fg=TEXT, highlightthickness=0,
                       font=(UI_FONT, 9)).pack(anchor="w", pady=(8, 0))

        def go():
            self.cfg.setdefault("usb", {}).setdefault(d["id"], {"use": True})["auto"] = bool(auto.get())
            save_config(self.cfg)
            do = {k: bool(v.get()) for k, v in vars_.items()}
            win.destroy()
            if any(do.values()): self._usb_run(plan, do)
        btns = tk.Frame(f, bg=BG); btns.pack(fill="x", pady=(14, 0))
        PillButton(btns, "Start", go, kind="primary").pack(side="right")
        PillButton(btns, "Not now", win.destroy, kind="secondary").pack(side="right", padx=6)
        self.center(win)

    def _usb_list(self, title, items, root):
        win = self._popup("See list")
        win.resizable(True, True)
        tk.Label(win.body, text=title, bg=BG, fg=TEXT, font=(UI_FONT, 11, "bold")).pack(anchor="w", pady=(0, 6))
        t = scrolledtext.ScrolledText(win.body, width=100, height=20, font=(MONO_FONT, 9), relief="flat",
                                      background=CARD, foreground=TEXT, highlightthickness=1, highlightbackground=BORDER)
        t.pack(fill="both", expand=True)
        lib = self.cfg["library"]
        short = lambda p: ("USB:" + os.path.relpath(p, root)) if os.path.normcase(p).startswith(os.path.normcase(root)) \
            else ("PC:" + os.path.relpath(p, lib) if os.path.normcase(p).startswith(os.path.normcase(lib)) else p)
        t.insert("1.0", "\n".join(f"{short(a)}\n      → {short(b)}" for a, b in items[:3000]) +
                 (f"\n… and {len(items) - 3000} more" if len(items) > 3000 else ""))
        t.configure(state="disabled")
        PillButton(win.body, "Close", win.destroy, kind="secondary").pack(anchor="e", pady=(8, 0))
        self.center(win)

    def _usb_run(self, plan, do, popup=True):
        import usb_sync as U
        d = self.usb
        if not d: return
        self._usb_busy = self._usb_syncing = True
        names = {"organized": "Organizing", "dupes": "Moving duplicates", "to_usb": "Copying to USB",
                 "to_pc": "Copying to PC"}

        def work():
            res = U.run_sync(plan, do, d["root"],
                             progress=lambda n, t, w: self.after(0, lambda: self._usb_chip_update(
                                 f"{names.get(w, 'Syncing')} {n}/{t}" if w else None)))
            def ui():
                self._usb_busy = self._usb_syncing = False; self._usb_chip_update()
                msg = []
                if res["organized"]: msg.append(f"organized {res['organized']} song(s)")
                if res["dupes"]: msg.append(f"moved {res['dupes']} duplicate(s) to _duplicates")
                if res["to_usb"]: msg.append(f"copied {res['to_usb']} song(s) to the USB")
                if res["to_pc"]: msg.append(f"copied {res['to_pc']} song(s) to this PC")
                if res["errors"]: msg.append(f"{res['errors']} file(s) couldn't be copied (see Logs)")
                text = ", ".join(msg) or "nothing to do"
                self.log(f"USB {d['label']}: {text}.")
                if res["to_pc"]:
                    self._bg(rescan_shares); self._refresh_status_now()
                if res["removed"] or not popup: return
                self._usb_done_popup(d, text)
            self.after(0, ui)
        self._bg(work)

    def _usb_done_popup(self, d, text):
        win = self._popup("USB synced")
        tk.Label(win.body, text=f"{d['label']} is synced ✓", bg=BG, fg=TEXT, font=(UI_FONT, 14, "bold")).pack(anchor="w")
        tk.Label(win.body, text=text[0].upper() + text[1:] + ".", bg=BG, fg=MUTED, font=(UI_FONT, 10),
                 wraplength=420, justify="left").pack(anchor="w", pady=(4, 0))
        btns = tk.Frame(win.body, bg=BG); btns.pack(fill="x", pady=(14, 0))
        PillButton(btns, "Eject USB", lambda: (win.destroy(), self.usb_eject()), kind="primary").pack(side="right")
        PillButton(btns, "Keep it plugged in", win.destroy, kind="secondary").pack(side="right", padx=6)
        self.center(win)

    def usb_eject(self):
        d = self.usb
        if not d: return
        if getattr(self, "_usb_busy", False):
            messagebox.showinfo(APP_NAME, "Wait until the USB finishes copying."); return
        def work():
            import usb_sync as U
            ok = U.eject(d["root"])
            self.after(0, lambda: messagebox.showinfo(APP_NAME, f"You can unplug {d['label']} now." if ok else
                       f"Couldn't eject {d['label']} — close any window using it and try again."))
        self._bg(work)

    def _usb_menu(self):
        d = self.usb
        m = tk.Menu(self, tearoff=0, font=(UI_FONT, 10))
        if d:
            m.add_command(label="Sync now…", command=lambda: self._usb_plan(ask=True))
            m.add_command(label="Open USB music folder", command=lambda: self._open_path(os.path.join(d["root"], "Music")))
            auto = tk.BooleanVar(value=self.cfg.get("usb", {}).get(d["id"], {}).get("auto", True))
            def flip():
                self.cfg.setdefault("usb", {}).setdefault(d["id"], {"use": True})["auto"] = bool(auto.get())
                save_config(self.cfg)
            m.add_checkbutton(label="Copy new downloads automatically", variable=auto, command=flip)
            m.add_separator()
            m.add_command(label="Eject", command=self.usb_eject)
            m.add_command(label="Stop using this USB", command=self._usb_forget)
        others = [x for x in getattr(self, "_usb_known", {}).values() if not d or x["id"] != d["id"]]
        for x in others:
            m.add_command(label=f"Use {x['label']} ({x['root']}) for music…", command=lambda x=x: self._usb_ask(x))
        if not d and not others: m.add_command(label="Plug in a USB drive", state="disabled")
        w = self.usb_chip if self.usb_chip.winfo_ismapped() else self.more_btn
        try: m.tk_popup(w.winfo_rootx(), w.winfo_rooty() + w.winfo_height() + 2)
        finally: m.grab_release()

    def _usb_forget(self):
        d = self.usb
        if d and messagebox.askyesno(APP_NAME, f"Stop using {d['label']} for music? Its files stay as they are."):
            self.cfg.setdefault("usb", {})[d["id"]] = {"use": False, "label": d["label"]}
            save_config(self.cfg); self.usb = None; self._usb_chip_update()

    def _usb_chip_update(self, busy=None):
        d = getattr(self, "usb", None)
        if not d:
            self.usb_chip.pack_forget(); return
        if busy is not None: self._usb_busy_text = busy
        txt = getattr(self, "_usb_busy_text", None) if getattr(self, "_usb_busy", False) else None
        songs = f"{d.get('songs', 0):,} songs  ·  " if d.get("songs") is not None else ""
        self.usb_chip.configure(text=f"USB · {d['label']} · " + (txt or f"{songs}{d['free'] / 1e9:.1f} GB free") + "  ▾")
        if not self.usb_chip.winfo_ismapped(): self.usb_chip.pack(side="right", padx=(0, 4), before=self.pill)

    def _usb_new_download(self):
        """A song finished downloading: copy it to the USB a little later (several at once)."""
        d = self.usb
        if not d or not self.cfg.get("usb", {}).get(d["id"], {}).get("auto", True): return
        if getattr(self, "_usb_timer", None): self.after_cancel(self._usb_timer)
        self._usb_timer = self.after(20000, lambda: self._usb_plan(ask=False, quiet_copy=True))

    def _open_path(self, p):
        if os.name == "nt": os.startfile(p)
        elif sys.platform == "darwin": subprocess.Popen(["open", p])
        else: subprocess.Popen(["xdg-open", p])

    # ---- auto-updates from github.com/joffmanncode/musicz/releases
    def _check_updates(self, manual=False):
        import installer as I
        if not I.updates_supported():
            if manual: messagebox.showinfo(APP_NAME, "Updates work in the installed musicz (open musicz.exe and press Install)."
                                           if not IS_MAC else "Updates work in the built musicz.app.")
            return
        def work():
            import installer as I
            try:
                info = I.check_update()
            except Exception as e:
                if manual: self.after(0, lambda e=e: messagebox.showwarning(APP_NAME, f"Couldn't check for updates:\n{e}"))
                return
            def ui():
                if not info:
                    if manual: messagebox.showinfo(APP_NAME, f"musicz {I.VERSION} is the newest version.")
                elif manual or self.cfg.get("skip_update") != info["version"]:
                    self._update_popup(info)
            self.after(0, ui)
        self._bg(work)
        if not manual: self.after(6 * 3600 * 1000, self._check_updates)

    def _update_popup(self, info):
        import installer as I
        win = self._popup("Update available")
        f = win.body
        tk.Label(f, text=f"musicz {info['version']} is out", bg=BG, fg=TEXT, font=(UI_FONT, 14, "bold")).pack(anchor="w")
        tk.Label(f, text=f"You have {I.VERSION}.", bg=BG, fg=MUTED, font=(UI_FONT, 9)).pack(anchor="w", pady=(0, 8))
        if info["notes"]:
            tk.Label(f, text="\n".join(info["notes"].splitlines()[:12]), bg=CARD, fg=TEXT, font=(UI_FONT, 10),
                     justify="left", anchor="w", wraplength=440, padx=12, pady=10,
                     highlightthickness=1, highlightbackground=BORDER).pack(fill="x")
        status = tk.Label(f, text="", bg=BG, fg=MUTED, font=(UI_FONT, 9)); status.pack(anchor="w", pady=(8, 0))

        def go():
            for b in (upd, later, skip): b.configure(state="disabled")
            def work():
                try:
                    new = I.download_update(info, progress=lambda p: self.after(
                        0, lambda: status.configure(text=f"Downloading… {p}%")))
                except Exception as e:
                    self.after(0, lambda e=e: (status.configure(text=str(e)), later.configure(state="normal")))
                    return
                def ui():
                    status.configure(text="Restarting musicz…"); win.update()
                    if self._bot_running(): self.bot.STOP.set()
                    stop_slskd()
                    try:
                        I.apply_update(new)
                    except Exception as e:
                        status.configure(text=f"Couldn't install the update: {e}"); later.configure(state="normal")
                        return
                    self.destroy()
                self.after(0, ui)
            self._bg(work)

        def skip_it():
            self.cfg["skip_update"] = info["version"]; save_config(self.cfg); win.destroy()
        btns = tk.Frame(f, bg=BG); btns.pack(fill="x", pady=(12, 0))
        upd = PillButton(btns, "Update now", go, kind="primary"); upd.pack(side="right")
        later = PillButton(btns, "Later", win.destroy, kind="secondary"); later.pack(side="right", padx=6)
        skip = PillButton(btns, "Skip this version", skip_it, kind="ghost"); skip.pack(side="left")
        self.center(win)

    # ---- MusicBrainz contact (they ask apps to send one, so they can reach you if something misbehaves)
    def _apply_mb_contact(self):
        try:
            import mb_helper
            mb_helper.set_contact(self.cfg.get("mb_contact", ""))
        except Exception:
            pass

    def _ask_mb_contact_once(self):
        if self.cfg.get("mb_contact_asked"): return
        if any(isinstance(w, tk.Toplevel) and w.winfo_exists() for w in self.winfo_children()):
            self.after(3000, self._ask_mb_contact_once); return          # wait until the login popup is closed
        self._mb_contact_popup(first=True)

    def _mb_contact_popup(self, first=False):
        win = self._popup("MusicBrainz")
        f = win.body
        tk.Label(f, text="Your email for MusicBrainz", bg=BG, fg=TEXT, font=(UI_FONT, 14, "bold")).pack(anchor="w")
        tk.Label(f, text="musicz uses MusicBrainz (a free music database) to find which album each song is on.\n"
                         "They ask every app to include a contact email, so they can write to you if musicz\n"
                         "ever overloads their site. It's only sent to MusicBrainz, never shown anywhere.\n"
                         "Optional — if you skip, musicz sends its GitHub page instead.",
                 bg=BG, fg=MUTED, font=(UI_FONT, 9), justify="left").pack(anchor="w", pady=(4, px(10)))
        e = ttk.Entry(f, style="Mac.TEntry", font=(UI_FONT, 11), width=38)
        e.pack(fill="x", ipady=px(3))
        if self.cfg.get("mb_contact"): e.insert(0, self.cfg["mb_contact"])
        err = tk.Label(f, text="", bg=BG, fg="#c0392b", font=(UI_FONT, 9)); err.pack(anchor="w", pady=(px(4), 0))

        def done(value):
            self.cfg["mb_contact"] = value; self.cfg["mb_contact_asked"] = True
            save_config(self.cfg); self._apply_mb_contact(); win.destroy()
            if value: self.log("MusicBrainz contact email saved.")

        def save():
            v = e.get().strip()
            if v and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", v):
                err.configure(text="That doesn't look like an email address."); return
            done(v)
        btns = tk.Frame(f, bg=BG); btns.pack(fill="x", pady=(px(10), 0))
        PillButton(btns, "Save", save, kind="primary").pack(side="right")
        PillButton(btns, "Skip" if first or not self.cfg.get("mb_contact") else "Remove it",
                   lambda: done(""), kind="secondary").pack(side="right", padx=px(6))
        e.bind("<Return>", lambda ev: save())
        self.center(win); e.focus_set()

    # ---- closing
    def on_close(self):
        if self.bot_thread and self.bot_thread.is_alive():
            if not messagebox.askyesno(APP_NAME, "A download run is going. Stop it and close musicz?"): return
            self.bot.STOP.set()
        stop_slskd()                       # everything runs inside musicz: closing it stops it all
        self.destroy()

# ----------------------------------------------------------------------------------------------- install / uninstall
def _small_window(root, title):
    """A small musicz-style window (its own Tk when there's no main window yet)."""
    win = root if root is not None else tk.Tk()
    if root is None:
        setup_scale(win)
        win.title(title); apply_theme(win); win.configure(bg=BG); win.resizable(False, False)
        win.after(50, lambda: style_titlebar(win))
        try:
            base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
            win.iconbitmap(os.path.join(base, "musicz.ico"))
        except Exception:
            pass
    body = tk.Frame(win, bg=BG, padx=px(24), pady=px(20)); body.pack(fill="both", expand=True)
    return win, body


def _center_screen(win):
    win.update_idletasks()
    w, h = win.winfo_width(), win.winfo_height()
    win.geometry(f"+{(win.winfo_screenwidth() - w) // 2}+{(win.winfo_screenheight() - h) // 3}")


def installer_screen():
    """Shown when musicz.exe is opened from anywhere but its installed place. Returns True to just run it."""
    import installer as I
    win, f = _small_window(None, "Install musicz")
    result = {"run": False}
    installed, same = I.is_installed(), I.is_installed() and I.same_as_installed()
    title = "musicz is installed" if same else ("Update musicz" if installed else "Install musicz")
    tk.Label(f, text=title, bg=BG, fg=TEXT, font=(UI_FONT, 18, "bold")).pack(anchor="w")
    tk.Label(f, text=("This version is already installed." if same else
                      "Replaces the installed musicz with this version. Your songs, list and login stay." if installed else
                      "Puts musicz in your apps (Start menu, Desktop and Settings → Apps).\n"
                      "No admin password needed. Your music stays where it is."),
             bg=BG, fg=MUTED, font=(UI_FONT, 10), justify="left").pack(anchor="w", pady=(4, 12))
    desk = tk.BooleanVar(value=True)
    here = I.this_exe().lower()
    rm_setup = tk.BooleanVar(value=any(s in here for s in ("\\desktop\\", "\\downloads\\")))
    if not same:
        if not installed:
            tk.Checkbutton(f, text="Desktop shortcut", variable=desk, bg=BG, activebackground=BG,
                           highlightthickness=0, font=(UI_FONT, 10)).pack(anchor="w")
        tk.Checkbutton(f, text=f"Delete this setup file afterwards ({os.path.basename(I.this_exe())})",
                       variable=rm_setup, bg=BG, activebackground=BG, highlightthickness=0,
                       font=(UI_FONT, 10)).pack(anchor="w")
    msg = tk.Label(f, text="", bg=BG, fg=TEXT, font=(UI_FONT, 10)); msg.pack(anchor="w", pady=(8, 0))

    def do_install():
        if I.other_instance_running():
            messagebox.showinfo(APP_NAME, "musicz is open. Close it first, then press Install again.", parent=win)
            return
        msg.configure(text="Installing…"); win.update()
        try:
            I.install(desktop_icon=bool(desk.get()) or installed)
        except Exception as e:
            messagebox.showerror(APP_NAME, f"Couldn't install: {e}", parent=win); msg.configure(text=""); return
        if rm_setup.get(): I.delete_after_exit([I.this_exe()])
        I.launch_installed(); win.destroy()

    def open_installed():
        I.launch_installed(); win.destroy()

    def just_run():
        result["run"] = True; win.destroy()
    btns = tk.Frame(f, bg=BG); btns.pack(fill="x", pady=(16, 0))
    if same:
        PillButton(btns, "Open musicz", open_installed, kind="primary").pack(side="right")
        PillButton(btns, "Reinstall", do_install, kind="secondary").pack(side="right", padx=6)
    else:
        PillButton(btns, "Update" if installed else "Install", do_install, kind="primary").pack(side="right")
        PillButton(btns, "Cancel", win.destroy, kind="secondary").pack(side="right", padx=6)
        PillButton(btns, "Just open it", just_run, kind="ghost").pack(side="left")
    win.bind("<Escape>", lambda e: win.destroy())
    _center_screen(win); win.mainloop()
    return result["run"]


def uninstall_screen(app=None):
    """'Uninstall musicz' — from Settings → Apps (its own window) or from More ▾ inside musicz."""
    import installer as I
    if app is None and I.other_instance_running():
        r = tk.Tk(); r.withdraw()
        messagebox.showinfo(APP_NAME, "musicz is open. Close it first, then uninstall again.")
        r.destroy(); return
    win, f = _small_window(tk.Toplevel(app, bg=BG) if app else None, "Uninstall musicz")
    if app:
        win.title("Uninstall musicz"); win.transient(app); win.resizable(False, False); win.grab_set()
    cfg = load_config()
    tk.Label(f, text="Uninstall musicz?", bg=BG, fg=TEXT, font=(UI_FONT, 18, "bold")).pack(anchor="w")
    tk.Label(f, text=f"Your music stays in {cfg.get('library')}.", bg=BG, fg=MUTED,
             font=(UI_FONT, 10)).pack(anchor="w", pady=(4, 12))
    wipe = tk.BooleanVar(value=False)
    tk.Checkbutton(f, text="Also delete my settings, song list and Soulseek login", variable=wipe, bg=BG,
                   activebackground=BG, highlightthickness=0, font=(UI_FONT, 10)).pack(anchor="w")

    def go():
        if app and app._bot_running(): app.bot.STOP.set()
        stop_slskd()
        I.uninstall(bool(wipe.get()), [DATA_DIR, SLSKD_APP_DIR])
        messagebox.showinfo(APP_NAME, "musicz was uninstalled." + ("" if wipe.get() else
                            "\nYour settings are kept in case you install it again."), parent=win)
        if app: app.destroy()
        else: win.destroy()
    btns = tk.Frame(f, bg=BG); btns.pack(fill="x", pady=(16, 0))
    PillButton(btns, "Uninstall", go, kind="danger").pack(side="right")
    PillButton(btns, "Cancel", win.destroy, kind="secondary").pack(side="right", padx=6)
    win.bind("<Escape>", lambda e: win.destroy())
    if app: app.center(win)
    else: _center_screen(win); win.mainloop()


if __name__ == "__main__":
    enable_sharp_text()
    import installer as I
    if I.applies():
        if "--uninstall" in sys.argv:
            uninstall_screen(); sys.exit(0)
        if not I.is_installed_copy() and "--portable" not in sys.argv:
            if not installer_screen(): sys.exit(0)
        if "--updated" in sys.argv:                 # the old version is still closing: wait for it
            for _ in range(40):
                if I.take_single_instance(): break
                time.sleep(0.5)
            else:
                sys.exit(0)
            I.after_update_cleanup()
        elif not I.take_single_instance():
            _r = tk.Tk(); _r.withdraw()
            messagebox.showinfo(APP_NAME, "musicz is already open (look in the taskbar).")
            sys.exit(0)
    if IS_MAC and getattr(sys, "frozen", False) and "--updated" in sys.argv:
        import installer as I
        I.after_update_cleanup()
    if getattr(sys, "frozen", False):
        # inside musicz.exe the bot modules are bundled; make relative files resolve to the data folder
        os.makedirs(DATA_DIR, exist_ok=True)
    App().mainloop()
