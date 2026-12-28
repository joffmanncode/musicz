import os, re, json, shutil, time, threading, unicodedata, requests
from mutagen.easyid3 import EasyID3
from mutagen.id3 import ID3, TKEY, TBPM, ID3NoHeaderError
from mb_helper import expand_album, lookup_single_track_album
from deezer_helper import deezer_song_album

# Work on any PC / Windows user: slskd's default download folder, and the library folder next to this bot folder.
# New downloads go to LIBRARY_FOLDER. When you swap libraries later, just change this name.
LIBRARY_FOLDER = "music_new"
# On the Raspberry Pi these come from environment variables set by its setup script.
SLSKD_DOWNLOAD_DIR = os.environ.get("SLSKD_DOWNLOAD_DIR") or os.path.join(
    os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "slskd", "downloads")
MUSIC_LIBRARY_DIR = os.environ.get("MUSIC_LIBRARY_DIR") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), LIBRARY_FOLDER)
GETSONGBPM_API_KEY = "YOUR_GETSONGBPM_API_KEY"
GETSONGBPM_BASE = "https://api.getsong.co"  # FIX: the API host, not the website root
TRACKS_FILE = "tracks.txt"
AUTO_COMPLETE_NEW_ALBUMS = True
# Album + track number for a song: 1) the downloaded file's own tags (instant), 2) Deezer (fast, free),
# 3) MusicBrainz (slow, often busy). Set USE_MUSICBRAINZ = False to skip step 3 for single songs.
# Artist / "album:" lines in tracks.txt always use MusicBrainz (it's the one that knows full tracklists).
USE_DEEZER = True
USE_MUSICBRAINZ = True

def lookup_song_album(artist: str, title: str):
    """(album, track_number) or None. Raises LookupError only when every enabled service was unreachable."""
    dz_failed = False
    if USE_DEEZER:
        try:
            found = deezer_song_album(artist, title)
            if found:
                print(f"   Album from Deezer: {found[0]}" + (f" (track {found[1]})" if found[1] else ""))
                return found
        except Exception as e:
            dz_failed = True
            print(f"   Deezer lookup failed ({e}), trying MusicBrainz...")
    if USE_MUSICBRAINZ:
        found = lookup_single_track_album(artist, title)   # may raise LookupError
        if found: print(f"   Album from MusicBrainz: {found[0]}")
        return found
    if dz_failed: raise LookupError("no lookup service reachable")
    return None

# Words that mark a live / remix / bootleg version (whole words only), unless the query itself has them
BAD_WORDS = ("live", "bootleg", "stadium", "arena", "concert", "remix", "medley", "mix", "mixed", "edit", "dub",
             "rework", "reworked", "drumless", "instrumental", "acapella", "beta",
             "cover", "covers", "tribute", "karaoke", "undercover",
             "reconfigured", "r3c0nf1gur3d", "remixed", "remixes", "rmx", "bootlegs",
             "unplugged", "sessions", "rehearsal", "soundboard", "christmas party")
BAD_RE = re.compile(r"\b(" + "|".join(BAD_WORDS) + r")\b")
BAD_LITERALS = ("2006-", "2007-", "vs.", "vs ", "alive 1997", "alive 2007")

def is_clean(q: str, path: str) -> bool:
    ql, pl = q.lower(), path.lower()
    q_words = set(BAD_RE.findall(ql))
    if any(w not in q_words for w in BAD_RE.findall(pl)): return False
    return not any(t in pl and t not in ql for t in BAD_LITERALS)

def to_win_long_path(p: str) -> str:
    ap = os.path.abspath(p)
    return "\\\\?\\" + ap if os.name == "nt" and not ap.startswith("\\\\?\\") else ap

_EDITION_RE = re.compile(
    r"(?i)[\s\-–:]*[\(\[]?\s*(?:the\s+)?(?:original\s+motion\s+picture\s+soundtrack|original\s+soundtrack|ost|"
    r"(?:super\s+)?deluxe(?:\s+edition|\s+version)?|special\s+edition|complete\s+edition|expanded\s+edition|"
    r"\d+(?:st|nd|rd|th)\s+anniversary(?:\s+edition)?|anniversary\s+edition|remaster(?:ed)?(?:\s+\d{4})?(?:\s+version)?|"
    r"bonus\s+track\s+version|cd\s*\d+|disc\s*\d+|disk\s*\d+)\s*[\)\]]?")

def canon_album(name: str) -> str:
    """'TRON Legacy - The Complete Edition (Original Motion Picture Soundtrack)' -> 'TRON Legacy',
    'Random Access Memories (10th Anniversary Edition)' -> 'Random Access Memories'."""
    if not name: return name
    prev, cur = None, name
    while prev != cur:
        prev, cur = cur, _EDITION_RE.sub("", cur)
    cur = re.sub(r"[\s\-–:]+$", "", cur).strip()
    # "2010 - Tron Legacy" / "[2011] Tron Legacy" -> "Tron Legacy"
    cur = re.sub(r"^\s*(?:[\[\(](?:19|20)\d\d[\]\)]\s*[-–.]?|(?:19|20)\d\d\s*[-–.])\s*", "", cur).strip()
    return cur or name

def sanitize_name(name: str, fallback: str) -> str:
    if not name or not name.strip(): return fallback
    c = re.sub(r'[\\/*?:"<>|]', "", name).strip().rstrip(". ")
    return c[:80] if c else fallback

def resolve_local_filepath(r_fn: str):
    parts = [p for p in r_fn.replace("\\", "/").split("/") if p]
    bn, parent = parts[-1], parts[-2] if len(parts) >= 2 else ""
    cand = os.path.join(SLSKD_DOWNLOAD_DIR, parent, bn)
    if os.path.isfile(to_win_long_path(cand)): return cand
    # FIX: don't grab the first file anywhere with the same name ("01 - Intro.mp3" exists everywhere).
    # Prefer a match inside a folder named like the remote parent; otherwise accept only a unique match.
    hits = [os.path.join(root, bn) for root, _, files in os.walk(SLSKD_DOWNLOAD_DIR) if bn in files]
    in_parent = [h for h in hits if os.path.basename(os.path.dirname(h)) == parent]
    if in_parent: return max(in_parent, key=os.path.getmtime)
    if len(hits) == 1: return hits[0]
    if hits: print(f"[!] {len(hits)} files named '{bn}' in downloads, none in '{parent}' — not guessing.")
    return None

def _bpm_get(endpoint: str, params: dict) -> dict:
    r = requests.get(f"{GETSONGBPM_BASE}/{endpoint}/", params={"api_key": GETSONGBPM_API_KEY, **params}, timeout=10)
    r.raise_for_status()
    return r.json()

_COMPILATION_RE = re.compile(r"(?i)\b(best of|greatest|hits|collection|anthology|essential|essentials|"
                             r"now that|various|compilation|ost|soundtrack sampler|vol\.?|volume|mixtape)\b")

def album_from_file_tags(fp: str, q: str, artist: str):
    """Read album + track number from the downloaded MP3's own tags. Ignores compilations, live/remix albums
    and other artists' albums, so a bad uploader tag can't create a junk folder. Returns (album, track) or None."""
    try:
        t = EasyID3(to_win_long_path(fp))
    except Exception:
        return None
    album = (t.get("album") or [""])[0].strip()
    if not album: return None
    aa = (t.get("albumartist") or t.get("artist") or [""])[0]
    if aa and artist and _norm(artist) not in _norm(aa) and _norm(aa) not in _norm(artist): return None
    if "various" in aa.lower() or _COMPILATION_RE.search(album) or not is_clean(q, album): return None
    if canon_album(album) != album: return None   # special/complete/deluxe edition: its track numbers differ
    tn = (t.get("tracknumber") or [""])[0].split("/")[0].strip()
    return album, (f"{int(tn):02d}" if tn.isdigit() else None)

def enrich_metadata(task: dict, fp: str = None) -> dict:
    meta = {"title": task.get("title"), "artist": task.get("artist"), "album": task.get("album"), "track_num": task.get("track_num")}
    meta["from_list"] = bool(task.get("album"))   # album/artist lines already queue every track
    meta["album_from_mb"] = bool(meta["album"])
    if not meta["album"] and fp:
        found = album_from_file_tags(fp, task.get("query") or "", meta["artist"])
        if found:
            meta["album"], meta["track_num"] = found[0], meta.get("track_num") or found[1]
            meta["album_from_mb"] = True   # trusted enough to auto-complete the album
            print(f"   Album from file tags: {found[0]}" + (f" (track {found[1]})" if found[1] else ""))
    if not meta["album"] and (USE_DEEZER or USE_MUSICBRAINZ):
        try:
            found = lookup_song_album(meta["artist"], meta["title"])
            if found:
                meta["album"] = found[0]
                if not meta.get("track_num") and found[1]: meta["track_num"] = found[1]
        except LookupError:
            meta["mb_down"] = True
            print("   Album lookup services down — putting it in _Unsorted (sorted automatically next run).")
        meta["album_from_mb"] = bool(meta["album"])
    elif not meta["album"]:
        meta["mb_down"] = True  # no tags and lookups off -> _Unsorted
    if GETSONGBPM_API_KEY and GETSONGBPM_API_KEY != "YOUR_GETSONGBPM_API_KEY":
        try:
            lookup = f"song:{meta['title']} artist:{meta['artist']}" if meta["title"] and meta["artist"] else task["query"]
            res = _bpm_get("search", {"type": "both", "lookup": lookup})
            hits = res.get("search")
            if isinstance(hits, list) and hits:
                hit = hits[0]
                song = hit
                if not hit.get("tempo") and hit.get("id"):
                    song = _bpm_get("song", {"id": hit["id"]}).get("song", {}) or hit
                if song.get("tempo"): meta["bpm"] = str(song["tempo"])
                if song.get("key_of"): meta["key"] = song["key_of"]
        except Exception as e: print(f"BPM lookup error: {e}")
    return meta

def write_mp3_tags(fp: str, meta: dict):
    lp = to_win_long_path(fp)
    try:
        try: audio = EasyID3(lp)
        except ID3NoHeaderError: audio = EasyID3()
        for k in ("title", "artist", "album"):
            if meta.get(k): audio[k] = meta[k]
        if meta.get("track_num"): audio["tracknumber"] = meta["track_num"]
        audio.save(lp)
        tags = ID3(lp)
        if meta.get("bpm"): tags.add(TBPM(encoding=3, text=meta["bpm"]))
        if meta.get("key"): tags.add(TKEY(encoding=3, text=meta["key"]))
        tags.save(lp)
    except Exception as e: print(f"Tagging error: {e}")

def _norm(s: str) -> str:
    # "Phœnix" == "Phoenix", "Beyoncé" == "Beyonce": fold ligatures/accents before stripping punctuation
    s = s.lower().replace("œ", "oe").replace("æ", "ae").replace("ß", "ss").replace("’", "'")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", s)

def _stem_title(filename: str) -> str:
    """'03 - Digital Love_1734370000.mp3' -> 'digitallove'"""
    stem = os.path.splitext(filename)[0]
    stem = re.sub(r"^\d{1,3}\s*-\s*", "", stem)   # track-number prefix
    stem = re.sub(r"_\d{9,}$", "", stem)           # duplicate timestamp suffix
    return _norm(stem)

def is_already_in_library(task: dict) -> bool:
    ct = _norm(task.get("title") or "")
    if len(ct) < 2: return False
    an = _norm(task.get("artist") or "")
    ad = os.path.join(MUSIC_LIBRARY_DIR, sanitize_name(task.get("artist"), ""))
    albd = os.path.join(ad, sanitize_name(task.get("album"), "")) if task.get("album") else ""
    sr = albd if (albd and os.path.isdir(albd)) else (ad if os.path.isdir(ad) else MUSIC_LIBRARY_DIR)
    q = task.get("query") or ""
    for root, _, files in os.walk(sr):
        for f in files:
            if not f.lower().endswith(".mp3"): continue
            rel = os.path.relpath(os.path.join(root, f), MUSIC_LIBRARY_DIR)
            # FIX: a live/remix copy ("Da Funk / Daftendirekt" from Alive 2007) doesn't count as having the song
            if not is_clean(q, rel): continue
            st = _stem_title(f)
            if an: st = st.replace(an, "")          # "Fresh - Daft Punk" -> "fresh"
            # exact title, or the filename ENDS with the title ("Daft Punk - Homework - 12 - Oh Yeah").
            # Never a loose substring for short titles, so "Emotion" doesn't match "Emotional Rescue".
            if st == ct or st.endswith(ct) or (len(ct) > 8 and ct in st): return True
    return False

def append_new_album_tracks(artist: str, album: str) -> list:
    if not AUTO_COMPLETE_NEW_ALBUMS or album in ("Singles", "_Unsorted", "Unknown Album") or artist == "Unknown Artist": return []
    print(f"\n[+] New album folder '{artist} - {album}'. Checking for remaining tracks...")
    album_tasks = expand_album(album, artist)
    try:
        with open(TRACKS_FILE, "r", encoding="utf-8") as f: existing = {l.strip().lower() for l in f if l.strip()}
    except Exception: existing = set()
    added = []
    with open(TRACKS_FILE, "a", encoding="utf-8") as f:
        for t in album_tasks:
            if t["query"].lower() not in existing and not is_already_in_library(t):
                f.write(f"\n{t['query']}"); existing.add(t["query"].lower()); t["src"] = t["query"]; added.append(t)
    if added: print(f"[+] Appended {len(added)} remaining songs from '{album}' to {TRACKS_FILE}!")
    return added

DISC_DIR_RE = re.compile(r"^(cd|disc|disk|digital media|vinyl|side)\s*[\da-d]+$", re.I)

def clean_folder_album(r_fn: str, artist: str):
    """Best guess at an album name from the uploader's folders, used only when MusicBrainz can't answer.
    'Daft Punk - Album - 1997 - Homework' -> 'Homework', 'Homework (1997)\\Digital Media 01' -> 'Homework'."""
    parts = [p for p in r_fn.replace("\\", "/").split("/") if p][:-1]
    while parts and DISC_DIR_RE.match(parts[-1].strip()): parts.pop()
    if not parts: return None
    name = parts[-1]
    initials = "".join(w[0] for w in (artist or "").split() if w)
    name = re.sub(r"[\[\(][^\]\)]*[\]\)]", " ", name)                        # (1997) [320] [FLAC] (US)
    for junk in filter(None, (artist, initials)):
        name = re.sub(rf"(?i)(^|[\s\-_.]){re.escape(junk)}(?=$|[\s\-_.])", " ", name)
    name = re.sub(r"(?i)\b(album|lp|(19|20)\d\d|320|256|192|v0|mp3|flac|web|cd|ost)\b", " ", name)
    name = re.sub(r"[\s\-_.]+", " ", name).strip(" -_.")
    return name or None

def _match_existing_folder(artist_dir: str, alb: str) -> str:
    """Reuse an existing album folder whose name only differs in case/punctuation."""
    if os.path.isdir(artist_dir):
        for d in os.listdir(artist_dir):
            if _norm(d) == _norm(alb) and os.path.isdir(os.path.join(artist_dir, d)): return d
    return alb

def organize_into_library(fp: str, meta: dict, r_fn: str) -> list:
    # No more guessing from the uploader's folder names ("Undercover, Vol. 2", "All For You  One More Time ...").
    # MusicBrainz down -> _Unsorted; MusicBrainz says it's not on any album -> Singles.
    fallback = "_Unsorted" if meta.get("mb_down") else "Singles"
    art = sanitize_name(meta.get("artist"), "Unknown Artist")
    alb = _match_existing_folder(os.path.join(MUSIC_LIBRARY_DIR, art), sanitize_name(canon_album(meta.get("album")), fallback))
    title = sanitize_name(meta.get("title"), os.path.splitext(os.path.basename(fp))[0])
    prefix = f"{meta['track_num']} - " if meta.get("track_num") else ""
    alb_path = os.path.join(MUSIC_LIBRARY_DIR, art, alb)
    is_new = not os.path.isdir(to_win_long_path(alb_path))
    os.makedirs(to_win_long_path(alb_path), exist_ok=True)
    dest = os.path.join(alb_path, f"{prefix}{title}"[:115].rstrip(". ") + ".mp3")
    if os.path.exists(to_win_long_path(dest)): dest = os.path.join(alb_path, f"{prefix}{title}"[:100].rstrip(". ") + f"_{int(time.time())}.mp3")
    try: shutil.move(to_win_long_path(fp), to_win_long_path(dest)); print(f"Sorted into: {dest}")
    except Exception as e: print(f"Move error: {e}"); return []
    # FIX: only auto-complete albums whose name came from MusicBrainz. A name guessed from the
    # uploader's folder ("Daft Punk - Discovery [320] WEB") would send expand_album off on a bad search.
    if is_new and meta.get("album_from_mb") and not meta.get("from_list"):
        return append_new_album_tracks(art, alb)
    return []


def resort_unsorted():
    """Retry MusicBrainz for songs parked in <Artist>/_Unsorted and move them into their album folder."""
    if not os.path.isdir(MUSIC_LIBRARY_DIR) or not (USE_DEEZER or USE_MUSICBRAINZ): return
    for artist in sorted(os.listdir(MUSIC_LIBRARY_DIR)):
        ud = os.path.join(MUSIC_LIBRARY_DIR, artist, "_Unsorted")
        if not os.path.isdir(ud): continue
        files = [f for f in os.listdir(ud) if f.lower().endswith(".mp3")]
        if not files: continue
        print(f"\n[~] Sorting {len(files)} song(s) in '{artist}/_Unsorted'...")
        for f in files:
            title = re.sub(r"_\d{9,}$", "", re.sub(r"^\d{1,3}\s*-\s*", "", os.path.splitext(f)[0]))
            try:
                found = lookup_song_album(artist, title)
            except LookupError:
                print("   Lookups still down — will try again next run."); return
            if not found: continue
            album, tn = found
            alb = _match_existing_folder(os.path.join(MUSIC_LIBRARY_DIR, artist), sanitize_name(canon_album(album), "Singles"))
            dest_dir = os.path.join(MUSIC_LIBRARY_DIR, artist, alb)
            os.makedirs(to_win_long_path(dest_dir), exist_ok=True)
            dest = os.path.join(dest_dir, (f"{tn} - " if tn else "") + f"{title}.mp3")
            if os.path.exists(to_win_long_path(dest)): continue
            try:
                shutil.move(to_win_long_path(os.path.join(ud, f)), to_win_long_path(dest))
                write_mp3_tags(dest, {"title": title, "artist": artist, "album": album, "track_num": tn})
                print(f"   {f} -> {artist}/{alb}/{os.path.basename(dest)}")
            except Exception as e: print(f"   Couldn't move {f}: {e}")
        try: os.rmdir(to_win_long_path(ud))  # only if now empty
        except OSError: pass


REJECTED_DIR = os.path.join(os.path.dirname(MUSIC_LIBRARY_DIR), os.path.basename(MUSIC_LIBRARY_DIR) + "_rejected")

def tidy_library():
    """Runs at start: merges edition folders into the plain album folder, and moves remix/live albums
    (and leftover duplicates) out of the library into <library>_rejected. Nothing is deleted."""
    if not os.path.isdir(MUSIC_LIBRARY_DIR): return
    moved = rejected = 0
    for artist in sorted(os.listdir(MUSIC_LIBRARY_DIR)):
        ad = os.path.join(MUSIC_LIBRARY_DIR, artist)
        if not os.path.isdir(ad): continue
        for alb in sorted(os.listdir(ad)):
            src_dir = os.path.join(ad, alb)
            if not os.path.isdir(src_dir) or alb in ("_Unsorted", "Singles"): continue
            files = [f for f in os.listdir(src_dir) if f.lower().endswith(".mp3")]
            if not is_clean("", alb):                      # e.g. "TRON Legacy Reconfigured" (remix album)
                for f in files:
                    dst = os.path.join(REJECTED_DIR, artist, alb, f)
                    os.makedirs(to_win_long_path(os.path.dirname(dst)), exist_ok=True)
                    try: shutil.move(to_win_long_path(os.path.join(src_dir, f)), to_win_long_path(dst)); rejected += 1
                    except Exception as e: print(f"   Couldn't move {f}: {e}")
            else:
                target = canon_album(alb)
                if _norm(target) == _norm(alb): continue
                target = _match_existing_folder(ad, sanitize_name(target, alb))
                for f in files:
                    dst = os.path.join(ad, target, f)
                    # same song already in the main folder (with or without a track number) -> duplicate
                    if any(_stem_title(x) == _stem_title(f) for x in (os.listdir(os.path.join(ad, target)) if os.path.isdir(os.path.join(ad, target)) else [])):
                        dst = os.path.join(REJECTED_DIR, artist, alb, f); rejected += 1
                    else:
                        moved += 1
                    os.makedirs(to_win_long_path(os.path.dirname(dst)), exist_ok=True)
                    try: shutil.move(to_win_long_path(os.path.join(src_dir, f)), to_win_long_path(dst))
                    except Exception as e: print(f"   Couldn't move {f}: {e}")
            try: os.rmdir(to_win_long_path(src_dir))
            except OSError: pass
    if moved or rejected:
        print(f"[~] Tidied library: merged {moved} song(s) into their main album folders, "
              f"moved {rejected} remix/duplicate file(s) to {os.path.basename(REJECTED_DIR)}")


# ------------------------------------------------------------- keep the song list to what's still missing
def _done_file() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(TRACKS_FILE)), "done.txt")

def _remove_lines(done_lines: set) -> int:
    """Drop the given lines from the song list; they're appended to done.txt (with the date) instead."""
    if not done_lines: return 0
    try:
        with open(TRACKS_FILE, encoding="utf-8") as f: lines = f.read().splitlines()
    except Exception:
        return 0
    want = {l.strip().lower() for l in done_lines}
    keep, gone = [], []
    for l in lines:
        (gone if l.strip() and l.strip().lower() in want else keep).append(l)
    if not gone: return 0
    keep = [l for l in keep if l.strip()]
    with open(TRACKS_FILE, "w", encoding="utf-8") as f: f.write("\n".join(keep) + ("\n" if keep else ""))
    stamp = time.strftime("%Y-%m-%d")
    with open(_done_file(), "a", encoding="utf-8") as f:
        for l in gone: f.write(f"{stamp} | {l.strip()}\n")
    return len(gone)

def prune_done_lines(tasks: list) -> int:
    """After a run: remove song-list lines whose songs are ALL in the library (a song, a whole album,
    a whole artist). Lines with anything still missing stay."""
    by_src = {}
    for t in tasks:
        if t.get("src"): by_src.setdefault(t["src"], []).append(t)
    done = {src for src, ts in by_src.items() if ts and all(is_already_in_library(t) for t in ts)}
    n = _remove_lines(done)
    if n: print(f"[~] Removed {n} finished line(s) from the song list (kept in done.txt).")
    return n

def prune_downloaded_songs() -> int:
    """Quick, offline: remove 'Artist - Song' lines already in the library. Album/artist lines need a
    lookup, so they're only removed after a run."""
    try:
        with open(TRACKS_FILE, encoding="utf-8") as f: lines = [l.strip() for l in f if l.strip()]
    except Exception:
        return 0
    done = set()
    for l in lines:
        if " - " in l and not re.search(r"\s+-\s+album\s*:", l, re.I) and not re.match(r"^album\s*:", l, re.I):
            art, title = l.split(" - ", 1)
            if is_already_in_library({"query": l, "artist": art.strip(), "title": title.strip(), "album": None}):
                done.add(l)
    return _remove_lines(done)


# ------------------------------------------------------------- songs Soulseek can't find: retry later, then Missing
MAX_TRIES = 3            # runs in a row a song is searched before it goes to the Missing list
_miss_lock = threading.Lock()

def _missing_file() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(TRACKS_FILE)), "missing.json")

def load_missing() -> dict:
    try:
        with open(_missing_file(), encoding="utf-8") as f: return json.load(f)
    except Exception:
        return {}

def _save_missing(d: dict):
    tmp = _missing_file() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _missing_file())

def note_miss(task: dict) -> tuple:
    """A run couldn't get this song. Returns (tries so far, gave_up)."""
    q = task["query"]
    with _miss_lock:
        d = load_missing()
        e = d.get(q.lower()) or {"q": q, "artist": task.get("artist"), "title": task.get("title"),
                                 "album": task.get("album"), "tries": 0}
        e["tries"] = e.get("tries", 0) + 1; e["last"] = time.strftime("%Y-%m-%d %H:%M")
        d[q.lower()] = e; _save_missing(d)
    return e["tries"], e["tries"] >= MAX_TRIES

def clear_miss(q: str):
    with _miss_lock:
        d = load_missing()
        if d.pop(q.lower(), None) is not None: _save_missing(d)

def is_given_up(q: str) -> bool:
    return load_missing().get(q.lower(), {}).get("tries", 0) >= MAX_TRIES

def missing_songs() -> list:
    """Songs that went to the Missing list (tried MAX_TRIES times), newest first."""
    return sorted((e for e in load_missing().values() if e.get("tries", 0) >= MAX_TRIES),
                  key=lambda e: e.get("last", ""), reverse=True)

def retry_miss(q: str):
    """'Try again' button: search for it on the next runs again."""
    with _miss_lock:
        d = load_missing()
        if q.lower() in d: d[q.lower()]["tries"] = 0; _save_missing(d)

def add_bought_file(src: str) -> str:
    """A song bought on Bandcamp/Beatport: copy it in, tag it and sort it like a download.
    Matches it to a Missing song when it can. Returns where it went (or '')."""
    try:
        from mutagen.easyid3 import EasyID3
        tags = EasyID3(src)
        artist, title = (tags.get("artist") or [""])[0], (tags.get("title") or [""])[0]
    except Exception:
        artist = title = ""
    stem = os.path.splitext(os.path.basename(src))[0]
    match = None
    for e in load_missing().values():
        t = _norm(e.get("title") or "")
        if t and (t == _norm(title) or _stem_title(stem).endswith(t)) and \
           (not artist or _norm(e.get("artist") or "") in _norm(artist) or _norm(artist) in _norm(e.get("artist") or "")):
            match = e; break
    if match:
        task = {"query": match["q"], "artist": match["artist"], "title": match["title"], "album": match.get("album")}
    else:
        if not (artist and title) and " - " in stem:
            artist, title = [x.strip() for x in re.sub(r"^\d+\s*[-.]\s*", "", stem).split(" - ", 1)]
        if not (artist and title):
            print(f"[!] Couldn't tell the artist and title of {os.path.basename(src)} — name it 'Artist - Title.mp3'.")
            return ""
        task = {"query": f"{artist} - {title}", "artist": artist, "title": title, "album": None}
    tmp_dir = os.path.join(os.path.dirname(os.path.abspath(TRACKS_FILE)), "bought_tmp")
    os.makedirs(tmp_dir, exist_ok=True)
    tmp = os.path.join(tmp_dir, f"{int(time.time() * 1000)}.mp3")
    shutil.copy2(src, tmp)
    meta = enrich_metadata(task, tmp); meta["from_list"] = True
    write_mp3_tags(tmp, meta)
    organize_into_library(tmp, meta, os.path.basename(src))
    clear_miss(task["query"])
    _remove_lines({task["query"]})
    return task["query"]
