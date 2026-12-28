import os, re, time, queue, threading, unicodedata, urllib.parse, webbrowser, slskd_api
try:
    import winsound  # Windows only; on the Raspberry Pi there's simply no beep
except ImportError:
    winsound = None
from mb_helper import build_download_queue
from library_utils import note_miss, clear_miss, is_given_up, MAX_TRIES, is_clean, canon_album, resort_unsorted, tidy_library, prune_done_lines, MUSIC_LIBRARY_DIR, TRACKS_FILE, enrich_metadata, is_already_in_library, organize_into_library, resolve_local_filepath, write_mp3_tags

SLSKD_HOST = os.environ.get("SLSKD_HOST", "http://localhost:5030")
SLSKD_API_KEY = os.environ.get("SLSKD_API_KEY", "r1i2t3a4_my_secret_key_12345")
BLOCKED_LOG_FILE = "blocked_users.txt"
SEARCH_WAIT_SECONDS, USER_COOLDOWN_SECONDS, OPEN_BROWSER_SEARCH = 8, 180, False
GOOD_BITRATE = 256  # kbps; files at or above this rank first
user_last_download, blocked_users, slow_until = {}, set(), {}
STOP = threading.Event()  # set by the app's Stop button
PENDING = queue.Queue()   # song-list lines added while a run is going: they're downloaded next
ON_EVENT = None           # the app sets this to see each song's progress (Waiting/Searching/Downloading %/Done...)

def emit(kind: str, **kw):
    if ON_EVENT:
        try: ON_EVENT(kind, kw)
        except Exception: pass

def emit_queue(tasks: list, lines: list = ()):
    emit("queue", tasks=[(t["query"], t.get("src")) for t in tasks], lines=list(lines))

SLOW_USER_COOLDOWN_SECONDS = 1800  # a user whose transfer timed out isn't tried again for 30 minutes
SKIP_UNCLEAN = True  # True: never download live/remix/edit files unless asked for; the song is retried next run

def notify_user_blocked(user: str, reason: str):
    blocked_users.add(user)
    print(f"\n{'!'*50}\n[ALERT] User '{user}' blocked/rejected: {reason}\n{'!'*50}\n")
    try:
        if winsound: winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        with open(BLOCKED_LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} | {user} | {reason}\n")
    except Exception: pass

def search_text(q: str) -> str:
    """Soulseek matches words literally: "Don’t" (curly quote) finds nothing, "Don't" does. Also drop accents/brackets."""
    q = q.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"').replace("œ", "oe").replace("æ", "ae")
    q = unicodedata.normalize("NFKD", q).encode("ascii", "ignore").decode()
    return re.sub(r"[()\[\]{}\"&,/:!?]", " ", q).replace(" - ", " ").strip()

def is_user_on_cooldown(user: str) -> bool:
    if slow_until.get(user, 0) > time.time(): return True
    return user in blocked_users or (user in user_last_download and (time.time() - user_last_download[user]) < USER_COOLDOWN_SECONDS)

_ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6"}

def _tnorm(x: str) -> str:
    x = x.lower().replace("’", "'").replace("œ", "oe").replace("æ", "ae")
    x = unicodedata.normalize("NFKD", x).encode("ascii", "ignore").decode()
    x = re.sub(r"[\(\[].*?[\)\]]", " ", x)                  # drop "(feat. X)", "(Remastered)", "[320]"
    x = re.sub(r"\b(feat|ft|featuring)\b.*$", " ", x)
    x = re.sub(r"\b(complete|320|kbps|mp3|hq)\b", " ", x)    # scene leftovers like "04-Within.complete"
    x = " ".join(_ROMAN.get(w, w) for w in re.split(r"[^a-z0-9]+", x))   # "Part II" == "Part 2"
    return re.sub(r"[^a-z0-9]", "", x)

def title_match(q: str, path: str) -> int:
    """2 = file name ends with the song title, 1 = contains it, 0 = different song (e.g. 'Part 2' for 'Part I')."""
    if " - " not in q: return 1
    artist, title = q.split(" - ", 1)
    t = _tnorm(title)
    if not t: return 1
    base = _tnorm(os.path.splitext(path.replace("\\", "/").split("/")[-1])[0]).replace(_tnorm(artist), "")
    if base.endswith(t): return 2
    return 1 if t in base else 0

def album_in_path(album: str, path: str) -> bool:
    """True when one of the file's folders is named like the album we want (prefers real album rips
    over compilations, bootlegs and 'Christmas Party '91' style folders)."""
    if not album: return False
    a = _tnorm(canon_album(album))
    return bool(a) and any(a in _tnorm(part) for part in path.replace("\\", "/").split("/")[:-1])

def score_mp3(q: str, resp: dict, f: dict, album: str = None) -> tuple:
    fn = f.get("filename", "").lower()
    br = f.get("bitRate") or 0
    return (is_clean(q, fn), title_match(q, f.get("filename", "")), album_in_path(album, f.get("filename", "")), br >= GOOD_BITRATE, resp.get("hasFreeUploadSlot", False), resp.get("queueLength", 99) == 0,
            len(os.path.basename(fn)) < 90, br, resp.get("uploadSpeed", 0))

def get_candidate_mp3s(q: str, responses: list, album: str = None):
    cands = []
    for r in responses:
        u = r.get("username")
        if not u or is_user_on_cooldown(u) or r.get("queueLength", 0) > 3: continue
        mp3s = [f for f in r.get("files", []) if f.get("filename", "").lower().endswith(".mp3")]
        if SKIP_UNCLEAN: mp3s = [f for f in mp3s if is_clean(q, f["filename"])]
        mp3s = [f for f in mp3s if title_match(q, f["filename"]) > 0]   # never download a different song
        if mp3s:
            best = max(mp3s, key=lambda f: score_mp3(q, r, f, album))
            cands.append((score_mp3(q, r, best, album), u, best))
    cands.sort(key=lambda x: x[0], reverse=True)
    for _, u, best in cands: yield u, best

def cancel_transfer(slskd, user: str, tid):
    if not tid: return
    try: slskd.transfers.cancel_download(user, tid, remove=True); print(f"Cancelled stalled transfer from '{user}'.")
    except Exception as e: print(f"Could not cancel transfer from '{user}': {e}")

def wait_for_download(slskd, user: str, r_fn: str, timeout: int = 180, q: str = None) -> bool:
    dl, tid, last_pct = time.time() + timeout, None, -1
    while time.time() < dl:
        if STOP.is_set():
            cancel_transfer(slskd, user, tid); return False
        try: dls = slskd.transfers.get_downloads(user)
        except Exception: time.sleep(3); continue
        for d in dls.get("directories", []):
            for f in d.get("files", []):
                if f.get("filename") == r_fn:
                    tid = f.get("id") or tid
                    st = f.get("state", "")
                    pct = int(f.get("percentComplete") or 0)
                    if q and pct != last_pct and "InProgress" in st:
                        last_pct = pct; emit("song", q=q, status="Downloading", pct=pct)
                    if "Completed, Succeeded" in st: return True
                    if any(x in st for x in ("Rejected", "Banned", "Denied")): notify_user_blocked(user, st); return False
                    if any(x in st for x in ("Errored", "Cancelled", "TimedOut", "Failed")): print(f"Stopped by '{user}' ({st}), next..."); return False
        time.sleep(3)
    # FIX: on timeout the transfer used to stay queued in slskd and could finish later,
    # leaving an untagged, unsorted file in downloads. Cancel it.
    print(f"Timed out waiting on '{user}' (skipping them for 30 min).")
    slow_until[user] = time.time() + SLOW_USER_COOLDOWN_SECONDS
    cancel_transfer(slskd, user, tid)
    return False

def main():
    STOP.clear()
    os.makedirs(MUSIC_LIBRARY_DIR, exist_ok=True)
    slskd = slskd_api.SlskdClient(host=SLSKD_HOST, api_key=SLSKD_API_KEY)
    tidy_library()
    resort_unsorted()
    first = []
    while True:                                   # lines just added in the app go first
        try: first.append(PENDING.get_nowait())
        except queue.Empty: break
    with open(TRACKS_FILE, "r", encoding="utf-8") as f: file_lines = [l.strip() for l in f if l.strip()]
    seen = set()
    lines = [l for l in first + file_lines if not (l.lower() in seen or seen.add(l.lower()))]
    emit("lookup", lines=lines)
    tasks = build_download_queue(lines)
    emit_queue(tasks, lines)
    idx = 0
    def take_new_lines():
        lines = []
        while True:
            try: lines.append(PENDING.get_nowait())
            except queue.Empty: break
        lines = [l for l in lines if not (l.lower() in seen or seen.add(l.lower()))]   # already queued
        if lines:
            emit("lookup", lines=lines)
            new = build_download_queue(lines)
            emit_queue(new, lines)
            tasks[idx:idx] = new                     # right after the current song
            print(f"\n[+] Added while running: {', '.join(lines)} ({len(new)} song(s) queued next)")

    while idx < len(tasks) or not PENDING.empty():
        take_new_lines()
        if idx >= len(tasks): break
        if STOP.is_set():
            print("\n[Stopped] Download run stopped.")
            emit("stopped")
            prune_done_lines(tasks); return
        task = tasks[idx]; idx += 1; q = task["query"]
        if is_already_in_library(task):
            print(f"[Skipping] Already in library: '{q}'")
            clear_miss(q)
            emit("song", q=q, status="Done", source="Library"); continue
        if is_given_up(q):                       # searched MAX_TRIES runs already: it's on the Missing list
            emit("song", q=q, status="Missing", source="Not on Soulseek"); continue
        print(f"\n--- Processing: '{q}' (Album: {task.get('album') or 'Auto'}) ---")
        emit("song", q=q, status="Searching")
        if OPEN_BROWSER_SEARCH: webbrowser.open(f"https://www.google.com/search?q={urllib.parse.quote_plus(q + ' artist album bpm key')}", new=2)
        try:
            s = slskd.searches.search_text(search_text(q)); sid = s["id"]; STOP.wait(SEARCH_WAIT_SECONDS)
            resps = slskd.searches.search_responses(sid); slskd.searches.stop(sid); slskd.searches.delete(sid)
        except Exception as e:
            print(f"Search error for '{q}': {e}")
            emit("song", q=q, status="Failed", why="search error"); continue   # Soulseek problem, not counted
        done = tried = False
        for u, mp3 in get_candidate_mp3s(q, resps, task.get("album")):
            if STOP.is_set(): break
            tried = True
            r_fn = mp3["filename"]
            try: slskd.transfers.enqueue(username=u, files=[{"filename": r_fn, "size": mp3["size"]}])
            except Exception as e:
                if any(w in str(e) for w in ("403", "Forbidden", "Rejected")): notify_user_blocked(u, str(e))
                else:
                    # 500 from slskd here usually means the peer is offline/unreachable: rest them like a cooldown
                    user_last_download[u] = time.time()
                    print(f"Could not queue from '{u}' (offline/unreachable), trying next...")
                continue
            user_last_download[u] = time.time()
            br = mp3.get("bitRate")
            print(f"Queued from '{u}' (3m cooldown active){f' [{br} kbps]' if br else ''}: {r_fn}")
            emit("song", q=q, status="Downloading", pct=0, source=f"Soulseek · {u}",
                 quality=f"{br} kbps" if br else "MP3")
            if wait_for_download(slskd, u, r_fn, q=q):
                lp = resolve_local_filepath(r_fn)
                if lp:
                    meta = enrich_metadata(task, lp); write_mp3_tags(lp, meta)
                    new_t = organize_into_library(lp, meta, r_fn)
                    if new_t: tasks.extend(new_t); emit_queue(new_t)
                    try: slskd.shares.start_scan(); print("Shared folder rescan triggered.")
                    except Exception: pass
                    done = True; break
        if done: clear_miss(q); emit("song", q=q, status="Done")
        elif STOP.is_set(): emit("song", q=q, status="Waiting", pct=None)
        else:
            n, gave_up = note_miss(task)
            if gave_up:
                print(f"Could not download '{q}' ({n} runs in a row) — moved to the Missing list.")
                emit("song", q=q, status="Missing", source="Not on Soulseek"); emit("missing_changed")
            else:
                print(f"Could not download any eligible .mp3 for: '{q}' — trying again next run ({n}/{MAX_TRIES}).")
                emit("song", q=q, status="Retry later",
                     source=f"{'nobody could send it' if tried else 'nobody has it online'} · try {n}/{MAX_TRIES}")
    resort_unsorted()
    prune_done_lines(tasks)
    try: slskd.shares.start_scan()
    except Exception: pass
    print("\nAll done.")
    emit("finished")

if __name__ == "__main__":
    main()
