"""musicz.exe is its own installer and uninstaller (Windows, per-user, no admin needed).

  * Run from anywhere else (Desktop, Downloads...)  ->  "Install musicz" (or "Update") window.
  * Installed copy:  %LOCALAPPDATA%\\Programs\\musicz\\musicz.exe  + Start menu + Desktop shortcut,
    listed in Settings > Apps (HKCU ...\\Uninstall\\musicz).
  * musicz.exe --uninstall  (what Settings > Apps runs)  ->  removes the app and shortcuts.
    Music is never touched; settings / song list / Soulseek login only if the box is ticked.
"""
import os, sys, shutil, hashlib, subprocess

APP = "musicz"
VERSION = "1.8"                     # bump this for every release; the GitHub release tag must be v<VERSION>
UPDATE_REPO = "joffmanncode/musicz"
PUBLISHER = "José Hoffmann"
LOCAL = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
INSTALL_DIR = os.path.join(LOCAL, "Programs", APP)
INSTALLED_EXE = os.path.join(INSTALL_DIR, APP + ".exe")
START_MENU = os.path.join(os.environ.get("APPDATA") or "", "Microsoft", "Windows", "Start Menu", "Programs")
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\musicz"
MUTEX_NAME = "Local\\musicz_single_instance"
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def applies() -> bool:
    """Only the real Windows .exe installs itself (not the .py while developing, not the Mac app)."""
    return os.name == "nt" and getattr(sys, "frozen", False)


def this_exe() -> str:
    return os.path.abspath(sys.executable)


def is_installed_copy() -> bool:
    return os.path.normcase(this_exe()) == os.path.normcase(INSTALLED_EXE)


def is_installed() -> bool:
    return os.path.isfile(INSTALLED_EXE)


def _sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""): h.update(b)
    return h.hexdigest()


def same_as_installed() -> bool:
    try: return os.path.getsize(this_exe()) == os.path.getsize(INSTALLED_EXE) and _sha(this_exe()) == _sha(INSTALLED_EXE)
    except OSError: return False


# ---------------------------------------------------------------------------------------- one musicz at a time
_mutex = None

def take_single_instance() -> bool:
    """False if another musicz window is already open."""
    global _mutex
    if os.name != "nt": return True
    import ctypes
    k32 = ctypes.windll.kernel32
    h = k32.CreateMutexW(None, False, MUTEX_NAME)
    if k32.GetLastError() == 183:                                 # ERROR_ALREADY_EXISTS
        k32.CloseHandle(h); return False
    _mutex = h
    return True


def other_instance_running() -> bool:
    if os.name != "nt": return False
    import ctypes
    h = ctypes.windll.kernel32.OpenMutexW(0x00100000, False, MUTEX_NAME)   # SYNCHRONIZE
    if h: ctypes.windll.kernel32.CloseHandle(h); return True
    return False


# ---------------------------------------------------------------------------------------- install / uninstall
def desktop() -> str:
    try:
        import ctypes
        from ctypes import wintypes
        buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
        ctypes.windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buf)
        if buf.value: return buf.value
    except Exception:
        pass
    return os.path.join(os.path.expanduser("~"), "Desktop")


def _shortcut(lnk: str, target: str):
    """Make a .lnk shortcut with Windows' own IShellLink (no PowerShell or scripts)."""
    import ctypes
    from ctypes import wintypes, POINTER, byref, c_void_p, HRESULT, WINFUNCTYPE

    class GUID(ctypes.Structure):
        _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD), ("d", ctypes.c_ubyte * 8)]

    def guid(s):
        g = GUID(); ctypes.oledll.ole32.CLSIDFromString(s, byref(g)); return g

    CLSID_ShellLink = guid("{00021401-0000-0000-C000-000000000046}")
    IID_IShellLinkW = guid("{000214F9-0000-0000-C000-000000000046}")
    IID_IPersistFile = guid("{0000010B-0000-0000-C000-000000000046}")

    def method(obj, index, *argtypes):
        vtbl = ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents
        return WINFUNCTYPE(HRESULT, c_void_p, *argtypes)(vtbl[index])

    ole32 = ctypes.oledll.ole32
    try: ole32.CoInitialize(None)
    except OSError: pass                                   # already initialised on this thread
    link = c_void_p()
    ole32.CoCreateInstance(byref(CLSID_ShellLink), None, 1, byref(IID_IShellLinkW), byref(link))
    try:
        method(link, 20, wintypes.LPCWSTR)(link, target)                               # SetPath
        method(link, 9, wintypes.LPCWSTR)(link, os.path.dirname(target))              # SetWorkingDirectory
        method(link, 7, wintypes.LPCWSTR)(link, APP)                                    # SetDescription
        method(link, 17, wintypes.LPCWSTR, ctypes.c_int)(link, target, 0)               # SetIconLocation
        pf = c_void_p()
        method(link, 0, POINTER(GUID), POINTER(c_void_p))(link, byref(IID_IPersistFile), byref(pf))   # QueryInterface
        try:
            method(pf, 6, wintypes.LPCWSTR, wintypes.BOOL)(pf, lnk, True)              # IPersistFile::Save
        finally:
            method(pf, 2)(pf)                                                           # Release
    finally:
        method(link, 2)(link)


def install(desktop_icon=True) -> str:
    """Copy this exe into place, make shortcuts, register in Settings > Apps. Returns the installed exe."""
    import winreg
    os.makedirs(INSTALL_DIR, exist_ok=True)
    tmp = INSTALLED_EXE + ".new"
    shutil.copyfile(this_exe(), tmp)
    os.replace(tmp, INSTALLED_EXE)
    os.makedirs(START_MENU, exist_ok=True)
    _shortcut(os.path.join(START_MENU, APP + ".lnk"), INSTALLED_EXE)
    if desktop_icon: _shortcut(os.path.join(desktop(), APP + ".lnk"), INSTALLED_EXE)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
        for name, val in (("DisplayName", APP), ("DisplayVersion", VERSION), ("Publisher", PUBLISHER),
                          ("DisplayIcon", INSTALLED_EXE + ",0"), ("InstallLocation", INSTALL_DIR),
                          ("UninstallString", f'"{INSTALLED_EXE}" --uninstall'),
                          ("QuietUninstallString", f'"{INSTALLED_EXE}" --uninstall')):
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, val)
        winreg.SetValueEx(k, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(k, "NoRepair", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(k, "EstimatedSize", 0, winreg.REG_DWORD, os.path.getsize(INSTALLED_EXE) // 1024)
    return INSTALLED_EXE


def delete_after_exit(paths: list):
    """A running exe can't delete itself: a hidden cmd keeps trying for ~30 s after musicz closes."""
    steps = []
    for p in paths:
        q = p.replace('"', "")
        steps.append(f'(if exist "{q}\\*" (rmdir /s /q "{q}") else (if exist "{q}" del /f /q "{q}"))')
    loop = " & ".join(steps)
    cmd = f'for /l %i in (1,1,30) do ( ping -n 2 127.0.0.1 >nul & {loop} ) >nul 2>&1'
    subprocess.Popen(f'cmd.exe /d /s /c "{cmd}"', creationflags=NOWIN | getattr(subprocess, "DETACHED_PROCESS", 0),
                     close_fds=True)


def uninstall(remove_data: bool, data_dirs: list):
    """Remove shortcuts and the Settings > Apps entry now; the program folder (and data, if asked)
    once musicz has closed."""
    import winreg
    for lnk in (os.path.join(START_MENU, APP + ".lnk"), os.path.join(desktop(), APP + ".lnk")):
        try: os.remove(lnk)
        except OSError: pass
    try: winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)
    except OSError: pass
    targets = [INSTALL_DIR] + (list(data_dirs) if remove_data else [])
    delete_after_exit([t for t in targets if t and os.path.exists(t)])


def launch_installed():
    subprocess.Popen([INSTALLED_EXE], cwd=INSTALL_DIR, close_fds=True,
                     creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))


# ---------------------------------------------------------------------------------------- auto-updates (GitHub)
IS_MAC = sys.platform == "darwin"
ASSET = "musicz-mac.zip" if IS_MAC else "musicz.exe"     # what each computer downloads from a release


def mac_bundle() -> str:
    """.../musicz.app (the running app), from .../musicz.app/Contents/MacOS/musicz"""
    return os.path.abspath(os.path.join(os.path.dirname(sys.executable), "..", ".."))


def updates_supported() -> bool:
    """Windows: the installed copy. Mac: the built musicz.app."""
    if not getattr(sys, "frozen", False): return False
    if IS_MAC: return mac_bundle().endswith(".app")
    return os.name == "nt" and is_installed_copy()


def _cache_dir() -> str:
    d = os.path.expanduser("~/Library/Caches/musicz") if IS_MAC else INSTALL_DIR
    os.makedirs(d, exist_ok=True)
    return d

def _ver(t: str) -> tuple:
    import re
    return tuple(int(x) for x in re.findall(r"\d+", t or "")[:4]) or (0,)


def pick_asset(assets: dict):
    """The file for this computer in a release, whatever it was named when uploaded:
    Windows -> musicz.exe, else any .exe; Mac -> musicz-mac.zip, else a .zip with 'mac' in it, else any .zip."""
    if ASSET.lower() in assets: return assets[ASSET.lower()]
    ext = ".zip" if IS_MAC else ".exe"
    cands = [a for n, a in assets.items() if n.endswith(ext)]
    if IS_MAC:
        cands.sort(key=lambda a: "mac" not in a["name"].lower())
    return cands[0] if cands else None


def check_update():
    """Newest release on github.com/<UPDATE_REPO>/releases. Returns a dict if it's newer than this
    musicz and has a musicz.exe, else None."""
    import requests
    r = requests.get(f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest", timeout=15,
                     headers={"Accept": "application/vnd.github+json", "User-Agent": f"musicz/{VERSION}"})
    if r.status_code == 404: return None                          # no releases yet
    r.raise_for_status()
    rel = r.json()
    if rel.get("draft") or rel.get("prerelease"): return None
    tag = rel.get("tag_name") or ""
    if _ver(tag) <= _ver(VERSION): return None
    assets = {a["name"].lower(): a for a in rel.get("assets", [])}
    exe = pick_asset(assets)
    if not exe: return None                                       # no file for this kind of computer yet
    sha = assets.get(exe["name"].lower() + ".sha256")
    return {"version": tag.lstrip("vV"), "notes": (rel.get("body") or "").strip(), "url": exe["browser_download_url"],
            "size": exe.get("size") or 0, "sha_url": sha["browser_download_url"] if sha else None,
            "page": rel.get("html_url")}


def download_update(info: dict, progress=None) -> str:
    """Download and check the new musicz.exe (Windows) or musicz-mac.zip (Mac). Returns its path."""
    import requests
    dest = os.path.join(_cache_dir(), "update.zip") if IS_MAC else INSTALLED_EXE + ".download"
    h, done = hashlib.sha256(), 0
    with requests.get(info["url"], stream=True, timeout=30, headers={"User-Agent": f"musicz/{VERSION}"}) as r:
        r.raise_for_status()
        with open(dest, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk); h.update(chunk); done += len(chunk)
                if progress and info["size"]: progress(done * 100 // info["size"])
    with open(dest, "rb") as f: head = f.read(2)
    problem = ("it isn't a zip file" if IS_MAC and head != b"PK" else
               "it isn't a Windows program" if not IS_MAC and head != b"MZ" else
               "the download is incomplete" if info["size"] and done != info["size"] else None)
    if not problem and info.get("sha_url"):
        want = requests.get(info["sha_url"], timeout=15).text.split()[0].strip().lower()
        if want != h.hexdigest(): problem = "its checksum doesn't match"
    if problem:
        os.remove(dest)
        raise RuntimeError(f"The update was rejected: {problem}.")
    return dest


def apply_update(new_exe: str):
    """Swap in the new exe (a running exe can be renamed, not overwritten) and start it."""
    if IS_MAC: return _apply_update_mac(new_exe)
    old = INSTALLED_EXE + ".old"
    try: os.remove(old)
    except OSError: pass
    os.replace(INSTALLED_EXE, old)
    try:
        os.replace(new_exe, INSTALLED_EXE)
    except Exception:
        os.replace(old, INSTALLED_EXE); raise
    subprocess.Popen([INSTALLED_EXE, "--updated"], cwd=INSTALL_DIR, close_fds=True,
                     creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))


def _apply_update_mac(zip_path: str):
    """Unzip the new musicz.app, put it where the running one is, and reopen it."""
    bundle = mac_bundle()
    parent = os.path.dirname(bundle)
    if not os.access(parent, os.W_OK):
        raise RuntimeError(f"musicz can't write to {parent}. Move musicz.app to Applications and try again.")
    work = os.path.join(_cache_dir(), "update")
    shutil.rmtree(work, ignore_errors=True); os.makedirs(work)
    subprocess.run(["ditto", "-x", "-k", zip_path, work], check=True, capture_output=True)
    new_app = next((os.path.join(work, d) for d in os.listdir(work) if d.endswith(".app")), None)
    if not new_app or not os.path.isfile(os.path.join(new_app, "Contents", "MacOS", "musicz")):
        raise RuntimeError("The update was rejected: musicz.app isn't in the zip.")
    old = bundle + ".old"
    shutil.rmtree(old, ignore_errors=True)
    os.rename(bundle, old)                                  # same folder: instant, and undoable
    try:
        subprocess.run(["ditto", new_app, bundle], check=True, capture_output=True)
    except Exception:
        shutil.rmtree(bundle, ignore_errors=True); os.rename(old, bundle); raise
    subprocess.run(["xattr", "-dr", "com.apple.quarantine", bundle], capture_output=True)
    shutil.rmtree(work, ignore_errors=True)
    try: os.remove(zip_path)
    except OSError: pass
    subprocess.Popen(["open", "-n", bundle, "--args", "--updated"], close_fds=True)


def after_update_cleanup():
    """First start of a new version: remove the old exe and show the new version in Settings > Apps."""
    if IS_MAC:
        shutil.rmtree(mac_bundle() + ".old", ignore_errors=True); return
    for p in (INSTALLED_EXE + ".old", INSTALLED_EXE + ".download"):
        try: os.remove(p)
        except OSError: pass
    try:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
            winreg.SetValueEx(k, "DisplayVersion", 0, winreg.REG_SZ, VERSION)
    except Exception:
        pass
