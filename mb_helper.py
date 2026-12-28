import re, time, requests
import deezer_helper as dz

# FIX: the JSON web service lives under /ws/2 — the bare domain returns HTML pages
MB_BASE = "https://musicbrainz.org/ws/2"
# MusicBrainz asks for an app name + a way to contact you; it throttles anonymous-looking agents harder.
MB_CONTACT = "https://github.com/joffmanncode/musicz"   # MusicBrainz asks apps for a contact; a link, not an email
MB_HEADERS = {"User-Agent": f"musicz ( {MB_CONTACT} )"}


def set_contact(contact: str):
    """The app sets this from the email the user typed (or the GitHub link if they skipped)."""
    global MB_CONTACT
    MB_CONTACT = (contact or "").strip() or "https://github.com/joffmanncode/musicz"
    try:
        import installer
        ver = installer.VERSION
    except Exception:
        ver = "1"
    MB_HEADERS["User-Agent"] = f"musicz/{ver} ( {MB_CONTACT} )"
_last_call = [0.0]

MB_MAX_TRIES = 8      # attempts per lookup before giving up (song then waits in _Unsorted)
MB_RETRY_WAIT = 3     # seconds to wait between attempts

def _mb_get(endpoint: str, params: dict) -> dict:
    """GET with ~1 req/s pacing and retries: MusicBrainz answers 503 when it's busy or we're too fast.
    Waits MB_RETRY_WAIT seconds between attempts (8 tries x 3 s = about 25 s in total) before giving up."""
    for attempt in range(MB_MAX_TRIES):
        last = attempt == MB_MAX_TRIES - 1
        wait = 1.1 - (time.time() - _last_call[0])
        if wait > 0: time.sleep(wait)
        _last_call[0] = time.time()
        try:
            r = requests.get(f"{MB_BASE}/{endpoint}", params={**params, "fmt": "json"}, headers=MB_HEADERS, timeout=15)
        except requests.RequestException:
            if last: raise
            delay = MB_RETRY_WAIT
            print(f"   MusicBrainz not reachable, retry {attempt + 1}/{MB_MAX_TRIES - 1} in {delay}s...")
            time.sleep(delay); continue
        if r.status_code in (429, 502, 503, 504) and not last:
            delay = MB_RETRY_WAIT
            print(f"   MusicBrainz busy ({r.status_code}), retry {attempt + 1}/{MB_MAX_TRIES - 1} in {delay:.0f}s...")
            time.sleep(delay); continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("MusicBrainz unavailable after retries")

def fetch_release_tracks(rg_id: str, fallback_artist: str, fallback_album: str) -> list:
    rel_res = _mb_get("release", {"release-group": rg_id, "inc": "recordings+artist-credits", "limit": 5})
    releases = rel_res.get("releases", [])
    if not releases:
        return []
    # Prefer official releases; among those, the most complete tracklist
    official = [r for r in releases if r.get("status") == "Official"] or releases
    best = max(official, key=lambda r: sum(len(m.get("tracks", [])) for m in r.get("media", [])))
    credits = best.get("artist-credit", [])
    artist = credits[0].get("name") if credits else fallback_artist
    album = best.get("title") or fallback_album
    tasks, n = [], 0
    # FIX: number continuously across discs so disc 2 doesn't produce a second "01 - ..."
    for med in best.get("media", []):
        for trk in med.get("tracks", []):
            title = trk.get("title")
            if title:
                n += 1
                tasks.append({
                    "query": f"{artist} - {title}",
                    "artist": artist,
                    "album": album,
                    "title": title,
                    "track_num": f"{n:02d}",
                })
    return tasks

def expand_album(album_name: str, artist_hint: str = None) -> list:
    print(f"\n=== Looking up album: '{album_name}'" + (f" by '{artist_hint}'" if artist_hint else "") + " ===")
    try:
        tasks = dz.dz_expand_album(album_name, artist_hint)
        if tasks:
            print(f"Found {len(tasks)} tracks on '{tasks[0]['album']}' by {tasks[0]['artist']} (Deezer).")
            return tasks
    except Exception as e:
        print(f"   Deezer album lookup failed ({e}), trying MusicBrainz...")
    q = f'releasegroup:"{album_name}" AND artist:"{artist_hint}"' if artist_hint else f'releasegroup:"{album_name}"'
    try:
        res = _mb_get("release-group", {"query": q, "limit": 1})
        rgs = res.get("release-groups", [])
        if not rgs:
            print(f"Album '{album_name}' not found on MusicBrainz.")
            return []
        rg = rgs[0]
        credits = rg.get("artist-credit", [])
        artist = credits[0].get("name") if credits else (artist_hint or "Unknown Artist")
        tasks = fetch_release_tracks(rg["id"], artist, rg.get("title") or album_name)
        print(f"Found {len(tasks)} tracks on '{rg.get('title')}' by {artist}.")
        return tasks
    except Exception as e:
        print(f"Album lookup error: {e}")
        return []

def expand_artist_discography(artist_name: str) -> list:
    print(f"\n=== Fetching full discography for artist: '{artist_name}' ===")
    try:
        found = dz.dz_discography(artist_name)
        if found and found[1]: return found[1]
    except Exception as e:
        print(f"   Deezer discography lookup failed ({e}), trying MusicBrainz...")
    try:
        res = _mb_get("artist", {"query": f'artist:"{artist_name}"', "limit": 5})
        artists = res.get("artists", [])
        if not artists:
            print(f"Artist '{artist_name}' not found on MusicBrainz.")
            return []
        # FIX: prefer an exact (case-insensitive) name match over the first search hit
        exact = [a for a in artists if a.get("name", "").lower() == artist_name.lower()]
        pick = exact[0] if exact else artists[0]
        aid, canonical = pick["id"], pick["name"]
        rg_res = _mb_get("release-group", {"artist": aid, "type": "album", "limit": 100})
        studio = [
            rg for rg in rg_res.get("release-groups", [])
            if not any(t in rg.get("secondary-types", []) for t in ("Live", "Compilation", "Remix", "DJ-mix", "Mixtape/Street"))
        ]
        studio.sort(key=lambda x: x.get("first-release-date") or "9999")
        print(f"Found {len(studio)} studio albums for {canonical}.")
        all_tasks = []
        for rg in studio:
            album_tasks = fetch_release_tracks(rg["id"], canonical, rg["title"])
            print(f"  -> Album '{rg['title']}': {len(album_tasks)} tracks queued")
            all_tasks.extend(album_tasks)
        return all_tasks
    except Exception as e:
        print(f"Discography lookup error: {e}")
        return []

def build_download_queue(lines: list) -> list:
    tasks = []
    for line in lines:
        start = len(tasks)
        if re.match(r"^album\s*:\s*", line, re.IGNORECASE):
            alb = re.sub(r"^album\s*:\s*", "", line, flags=re.IGNORECASE).strip()
            tasks.extend(expand_album(alb))
        elif re.search(r"\s+-\s+album\s*:\s*", line, re.IGNORECASE):
            art, alb = re.split(r"\s+-\s+album\s*:\s*", line, maxsplit=1, flags=re.IGNORECASE)
            tasks.extend(expand_album(alb.strip(), art.strip()))
        elif " - " in line:
            art, trk = line.split(" - ", 1)
            tasks.append({"query": line, "artist": art.strip(), "album": None, "title": trk.strip(), "track_num": None})
        else:
            tasks.extend(expand_artist_discography(line))
        for t in tasks[start:]: t["src"] = line      # which song-list line this came from
    return tasks

def lookup_single_track_album(artist: str, title: str):
    """Find the album a single track belongs to, avoiding compilations/soundtrack samplers.
    Preference: studio Album (no secondary types) > EP > Single, earliest release date first.
    Returns (album, track_number) or None when nothing suitable is found (track goes to 'Singles').
    Raises LookupError when MusicBrainz can't be reached."""
    mb_q = f'recording:"{title}" AND artist:"{artist}"'
    try:
        res = _mb_get("recording", {"query": mb_q, "limit": 25})
        rank = {"Album": 0, "EP": 1, "Single": 2}
        norm = lambda x: re.sub(r"[^a-z0-9]", "", (x or "").lower())
        cands = []
        for rec in res.get("recordings", []):
            if norm(rec.get("title")) != norm(title):
                continue  # skip "Da Funk (Live)", "Da Funk (Armand Van Helden Remix)" etc.
            credits = rec.get("artist-credit", [])
            if credits and artist.lower() not in (credits[0].get("name") or "").lower():
                continue  # a cover / different artist
            for rel in rec.get("releases", []):
                rg = rel.get("release-group", {})
                ptype, stypes = rg.get("primary-type"), rg.get("secondary-types", [])
                if ptype not in rank or stypes:  # skips Compilation, Live, Soundtrack, Remix, ...
                    continue
                if rel.get("status") not in (None, "Official"):
                    continue
                tn = None
                for med in rel.get("media", []):
                    for trk in med.get("track", []):
                        num = str(trk.get("number") or "")
                        if num.isdigit(): tn = f"{int(num):02d}"
                cands.append((rank[ptype], rel.get("date") or "9999", rg.get("title") or rel.get("title"), tn))
        if cands:
            best = min(cands, key=lambda c: (c[0], c[1]))
            return best[2], best[3]
        return None
    except Exception as e:
        print(f"Single-track album lookup error: {e}")
        raise LookupError("musicbrainz unavailable") from e
