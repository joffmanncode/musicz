"""USB drives for musicz: notice a plugged-in USB, organize the mp3s on it into Artist/Album folders,
and keep it in sync with the PC library both ways (PC -> USB and USB-only songs -> PC).

Nothing is ever deleted: duplicates are moved into a _duplicates folder on the USB.
For testing on a PC without USB drives, MUSICZ_FAKE_USB=path1;path2 pretends those folders are drives.
"""
import os, re, sys, shutil, string, subprocess
from library_utils import _norm, _stem_title, sanitize_name, canon_album, to_win_long_path

USB_MUSIC_FOLDER = "Music"          # where the organized music goes on the USB
SKIP_DIRS = {"system volume information", "$recycle.bin", "recycler", ".trashes", ".spotlight-v100",
             ".fseventsd", "_duplicates", "found.000"}


# ------------------------------------------------------------------------------------------- drives
def list_drives() -> list:
    """Plugged-in removable drives: [{'id', 'root', 'label', 'total', 'free', 'removable'}].
    'id' is the volume serial number, so the same USB is recognised on any letter."""
    fake = os.environ.get("MUSICZ_FAKE_USB")
    if fake:
        out = []
        for p in filter(None, fake.split(";")):
            if os.path.isdir(p):
                du = shutil.disk_usage(p)
                out.append({"id": "fake-" + os.path.basename(p.rstrip("/\\")), "root": p,
                            "label": os.path.basename(p.rstrip("/\\")), "total": du.total, "free": du.free,
                            "removable": True})
        return out
    if sys.platform == "darwin":
        out, root_dev = [], os.stat("/").st_dev
        try: names = os.listdir("/Volumes")
        except OSError: names = []
        for n in names:
            p = os.path.join("/Volumes", n)
            try:
                if not os.path.ismount(p) or os.stat(p).st_dev == root_dev: continue   # the Mac's own disk
                du = shutil.disk_usage(p)
            except OSError:
                continue
            if n.startswith(".") or n in ("Recovery", "Preboot", "VM", "Update"): continue
            out.append({"id": f"mac-{n}-{du.total}", "root": p + "/", "label": n, "total": du.total,
                        "free": du.free, "removable": True})
        return out
    if os.name != "nt": return []
    import ctypes
    k32 = ctypes.windll.kernel32
    system = (os.environ.get("SystemDrive") or "C:").upper()[0]
    mask, out = k32.GetLogicalDrives(), []
    for i, letter in enumerate(string.ascii_uppercase):
        if not mask & (1 << i) or letter == system: continue
        root = f"{letter}:\\"
        kind = k32.GetDriveTypeW(root)          # 2 = removable (pendrive), 3 = fixed (external disk too)
        if kind not in (2, 3): continue
        name, serial = ctypes.create_unicode_buffer(261), ctypes.c_ulong(0)
        if not k32.GetVolumeInformationW(root, name, 261, ctypes.byref(serial), None, None, None, 0):
            continue                               # empty card reader etc.
        try: du = shutil.disk_usage(root)
        except OSError: continue
        out.append({"id": f"{serial.value:08X}", "root": root, "label": name.value or "USB drive",
                    "total": du.total, "free": du.free, "removable": kind == 2})
    return out


def eject(root: str) -> bool:
    """Safely remove the drive (same as 'Eject' in File Explorer)."""
    if sys.platform == "darwin":
        try:
            r = subprocess.run(["diskutil", "eject", root.rstrip("/")], capture_output=True, timeout=60)
            return r.returncode == 0
        except Exception:
            return False
    if os.name != "nt": return True
    letter = root[:2]
    ps = f'(New-Object -comObject Shell.Application).Namespace(17).ParseName("{letter}").InvokeVerb("Eject")'
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], timeout=30,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        return False
    import time
    for _ in range(10):
        if not os.path.exists(root): return True
        time.sleep(1)
    return not os.path.exists(root)


# ------------------------------------------------------------------------------------------- scanning
def _tags(fp: str) -> dict:
    try:
        from mutagen.easyid3 import EasyID3
        t = EasyID3(to_win_long_path(fp))
        g = lambda k: (t.get(k) or [""])[0].strip()
        tn = g("tracknumber").split("/")[0].strip()
        return {"artist": g("albumartist") or g("artist"), "title": g("title"), "album": g("album"),
                "track": f"{int(tn):02d}" if tn.isdigit() else ""}
    except Exception:
        return {}


def _walk_mp3(top: str):
    for root, dirs, files in os.walk(top):
        dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS and not d.startswith(".")]
        for f in files:
            if f.lower().endswith(".mp3") and not f.startswith("._"):
                yield os.path.join(root, f)


def song_key(artist: str, title: str) -> tuple:
    return (_norm(artist or ""), _stem_title((title or "") + ".mp3"))


def library_index(lib: str) -> dict:
    """PC library (already sorted Artist/Album/NN - Title.mp3): key -> (path, size). Uses folder names, fast."""
    idx = {}
    if not os.path.isdir(lib): return idx
    for fp in _walk_mp3(lib):
        rel = os.path.relpath(fp, lib).replace("\\", "/").split("/")
        if len(rel) < 2: continue
        k = song_key(rel[0], os.path.splitext(rel[-1])[0])
        if k[1] and k not in idx:
            try: idx[k] = (fp, os.path.getsize(fp))
            except OSError: pass
    return idx


def plan_sync(drive_root: str, lib: str, progress=None) -> dict:
    """Look at the USB and the library and work out everything a sync would do (changes nothing).
    Returns {'organize': [(src, dest)], 'dupes': [(src, dest)], 'untagged': [(src, dest)],
             'to_usb': [(src, dest, size)], 'to_pc': [(src_after_organize, dest, size)], 'folders': {...}}"""
    music = os.path.join(drive_root, USB_MUSIC_FOLDER)
    plan = {"organize": [], "dupes": [], "untagged": [], "to_usb": [], "to_pc": [], "folders": {},
            "usb_songs": 0, "music_root": music}
    usb, taken = {}, set()
    # files already in USB\Music go first, so they win over stray copies elsewhere on the drive
    files = sorted(_walk_mp3(drive_root), key=lambda p: (not os.path.normcase(p).startswith(os.path.normcase(music)), p))
    for n, fp in enumerate(files):
        if progress and n % 50 == 0: progress(n, len(files))
        t = _tags(fp)
        rel = os.path.relpath(fp, music).replace("\\", "/").split("/") if fp.startswith(music) else None
        artist, title = t.get("artist"), t.get("title")
        if not (artist and title) and rel and len(rel) >= 3 and not rel[0].startswith("_"):
            # no tags, but it's already in USB\Music\Artist\Album: leave it where it is
            k = song_key(rel[0], re.sub(r"^\d{1,3}\s*-\s*", "", os.path.splitext(rel[-1])[0]))
            if k in usb:
                plan["dupes"].append((fp, os.path.join(drive_root, "_duplicates", os.path.relpath(fp, drive_root))))
            else:
                taken.add(os.path.normcase(fp)); usb[k] = (fp, os.path.getsize(fp), fp)
            continue
        if artist and title:
            art = sanitize_name(artist, "Unknown Artist")
            alb = sanitize_name(canon_album(t.get("album")) if t.get("album") else "", "Singles")
            if rel and len(rel) >= 3 and _norm(rel[0]) == _norm(art):
                alb = rel[1]                                   # already sorted: keep its album folder
            name = f"{t['track']} - " if t.get("track") else ""
            name = (name + sanitize_name(title, "Unknown"))[:115].rstrip(". ") + ".mp3"
            dest = os.path.join(music, art, alb, name)
            k = song_key(art, title)
        else:
            dest = os.path.join(music, "_Unsorted", os.path.basename(fp)); k = None
        parts = os.path.relpath(fp, drive_root).replace("\\", "/").split("/")
        top = parts[0] if len(parts) > 1 else "(main folder)"
        if os.path.normcase(fp) != os.path.normcase(dest):
            plan["folders"][top] = plan["folders"].get(top, 0) + 1
        if (k and k in usb) or os.path.normcase(dest) in taken:            # a second copy of the same song
            ddest = os.path.join(drive_root, "_duplicates", os.path.relpath(fp, drive_root))
            plan["dupes"].append((fp, ddest)); continue
        taken.add(os.path.normcase(dest))
        if os.path.normcase(fp) != os.path.normcase(dest):
            (plan["organize"] if k else plan["untagged"]).append((fp, dest))
        if k:
            try: usb[k] = (dest, os.path.getsize(fp), fp)
            except OSError: pass
    plan["usb_songs"] = len(usb)
    libi = library_index(lib)
    for k, (fp, size) in libi.items():
        if k not in usb:
            plan["to_usb"].append((fp, os.path.join(music, os.path.relpath(fp, lib)), size))
    for k, (dest, size, orig) in usb.items():
        if k not in libi:
            plan["to_pc"].append((dest, os.path.join(lib, os.path.relpath(dest, music)), size, orig))
    return plan


# ------------------------------------------------------------------------------------------- doing it
def _move(src, dest):
    os.makedirs(to_win_long_path(os.path.dirname(dest)), exist_ok=True)
    if os.path.exists(to_win_long_path(dest)):
        base, ext = os.path.splitext(dest); i = 2
        while os.path.exists(to_win_long_path(f"{base} ({i}){ext}")): i += 1
        dest = f"{base} ({i}){ext}"
    shutil.move(to_win_long_path(src), to_win_long_path(dest))


def _copy(src, dest):
    if os.path.exists(to_win_long_path(dest)): return False
    os.makedirs(to_win_long_path(os.path.dirname(dest)), exist_ok=True)
    tmp = dest + ".part"
    shutil.copyfile(to_win_long_path(src), to_win_long_path(tmp))
    os.replace(to_win_long_path(tmp), to_win_long_path(dest))
    return True


def run_sync(plan: dict, do: dict, drive_root: str, progress=None, stop=None) -> dict:
    """do = {'organize': bool, 'to_usb': bool, 'to_pc': bool}. Stops cleanly if the USB is pulled out."""
    done = {"organized": 0, "dupes": 0, "to_usb": 0, "to_pc": 0, "errors": 0, "removed": False}
    steps = []
    if do.get("organize"):
        steps += [("organized", _move, s, d) for s, d in plan["organize"] + plan["untagged"]]
        steps += [("dupes", _move, s, d) for s, d in plan["dupes"]]
    if do.get("to_usb"):
        free = shutil.disk_usage(drive_root).free - 200_000_000          # leave a little room
        for s, d, size in sorted(plan["to_usb"], key=lambda x: -os.path.getmtime(x[0]) if os.path.exists(x[0]) else 0):
            if size > free: continue                                     # newest first, as much as fits
            free -= size; steps.append(("to_usb", _copy, s, d))
    if do.get("to_pc"):
        # not organizing: copy from where the file is now
        steps += [("to_pc", _copy, s if do.get("organize") else orig, d) for s, d, _, orig in plan["to_pc"]]
    for n, (what, fn, s, d) in enumerate(steps):
        if stop and stop(): break
        if not os.path.exists(drive_root):
            done["removed"] = True; break
        if progress: progress(n, len(steps), what)
        try:
            if fn(s, d) is not False: done[what] += 1
        except Exception:
            if not os.path.exists(drive_root): done["removed"] = True; break
            done["errors"] += 1
    if progress: progress(len(steps), len(steps), "")
    return done


def fits(plan: dict, drive_root: str) -> tuple:
    need = sum(x[2] for x in plan["to_usb"])
    try: free = shutil.disk_usage(drive_root).free
    except OSError: free = 0
    return need <= free - 200_000_000, need, free
