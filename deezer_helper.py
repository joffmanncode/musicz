"""Fast album + track-number lookup for a single song using Deezer's free public API (no account or key).
Used before MusicBrainz, which is slower and often busy."""
import re, time, unicodedata, requests

DZ_BASE = "https://api.deezer.com"
_last_call = [0.0]

def _norm(s: str) -> str:
    s = (s or "").lower().replace("œ", "oe").replace("æ", "ae").replace("ß", "ss").replace("’", "'")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", s)

def _dz_get(path: str, params: dict = None) -> dict:
    wait = 0.15 - (time.time() - _last_call[0])  # Deezer allows ~50 requests / 5 s
    if wait > 0: time.sleep(wait)
    _last_call[0] = time.time()
    r = requests.get(f"{DZ_BASE}/{path}", params=params, timeout=10)
    r.raise_for_status()
    data = r.json()
    if isinstance(data, dict) and data.get("error"):
        raise RuntimeError(f"Deezer error: {data['error']}")
    return data

_SKIP_ALBUM = re.compile(r"(?i)\b(live|remix|remixes|mix|edit|best of|greatest|hits|collection|anthology|"
                         r"essential|essentials|karaoke|tribute|cover|covers|instrumental|acoustic|reconfigured|r3c0nf1gur3d)\b")

def deezer_song_album(artist: str, title: str):
    """Returns (album, track_number) or None. Prefers the original studio album over EPs/singles and
    ignores compilations, live and remix releases. Raises on network errors so callers can fall back."""
    res = _dz_get("search", {"q": f'artist:"{artist}" track:"{title}"', "limit": 25})
    want_t, want_a = _norm(title), _norm(artist)
    seen, cands = set(), []
    for tr in res.get("data", []):
        if _norm(tr.get("title_short") or tr.get("title")) != want_t: continue      # skips "Fresh (Live)" etc.
        if want_a not in _norm((tr.get("artist") or {}).get("name")): continue      # skips covers
        alb = tr.get("album") or {}
        aid = alb.get("id")
        if not aid or aid in seen or _SKIP_ALBUM.search(alb.get("title", "")): continue
        seen.add(aid)
        if len(seen) > 6: break
        try:
            full = _dz_get(f"album/{aid}")
        except Exception:
            continue
        rtype = (full.get("record_type") or "").lower()
        if rtype not in ("album", "ep", "single"): continue                          # skips "compile"
        if want_a not in _norm((full.get("artist") or {}).get("name")): continue      # skips Various Artists
        tracks = (full.get("tracks") or {}).get("data", [])
        pos = next((i + 1 for i, t in enumerate(tracks) if t.get("id") == tr.get("id")), None)
        if pos is None:
            pos = next((i + 1 for i, t in enumerate(tracks) if _norm(t.get("title_short") or t.get("title")) == want_t), None)
        rank = {"album": 0, "ep": 1, "single": 2}[rtype]
        # Deluxe / anniversary editions rank after the plain album
        deluxe = 1 if re.search(r"(?i)deluxe|anniversary|edition|remaster|expanded", full.get("title", "")) else 0
        cands.append((rank, deluxe, full.get("release_date") or "9999", full.get("title"), f"{pos:02d}" if pos else None))
    if not cands: return None
    best = min(cands)
    return best[3], best[4]


# ---------------- Album tracklists and discographies (replaces MusicBrainz for these when it works) -----------
_SKIP_DISCOG = re.compile(r"(?i)\b(live|remix|remixes|remixed|rmx|reconfigured|r3c0nf1gur3d|drumless|instrumentals?|"
                          r"karaoke|tribute|commentary|interview|alive\s+(1997|2007)|greatest|hits|best\s+of|collection|"
                          r"anthology|essentials?|singles|b-sides|[a-z]-sides|rarities|sessions|unplugged|megamix|mix|"
                          r"late\s+night\s+tales|presents|box\s+set)\b")
_DELUXE = re.compile(r"(?i)deluxe|anniversary|edition|remaster|expanded|bonus")

def _album_tasks(album_id: int, artist: str) -> list:
    full = _dz_get(f"album/{album_id}")
    tracks = _dz_get(f"album/{album_id}/tracks", {"limit": 200}).get("data", [])
    title = full.get("title")
    tasks = []
    for n, t in enumerate(tracks, start=1):
        name = (t.get("title_short") or t.get("title") or "").strip()
        if name:
            tasks.append({"query": f"{artist} - {name}", "artist": artist, "album": title, "title": name, "track_num": f"{n:02d}"})
    return tasks

def _find_artist(name: str):
    res = _dz_get("search/artist", {"q": name, "limit": 10}).get("data", [])
    exact = [a for a in res if _norm(a.get("name")) == _norm(name)]
    pick = max(exact or res[:1], key=lambda a: a.get("nb_fan", 0)) if (exact or res) else None
    return pick

def dz_expand_album(album_name: str, artist: str = None) -> list:
    """Tracks of one album (studio version preferred over deluxe/live/remix). [] if not found."""
    q = f'artist:"{artist}" album:"{album_name}"' if artist else f'album:"{album_name}"'
    res = _dz_get("search/album", {"q": q, "limit": 25}).get("data", [])
    want = _norm(album_name)
    cands = []
    for a in res:
        aname = (a.get("artist") or {}).get("name", "")
        if artist and _norm(artist) not in _norm(aname): continue
        if (a.get("record_type") or "").lower() == "compile" or _SKIP_DISCOG.search(a.get("title", "")): continue
        t = _norm(a.get("title"))
        match = 0 if t == want else (1 if want in t or t in want else 2)
        if match == 2: continue
        cands.append((match, 1 if _DELUXE.search(a.get("title", "")) else 0, a))
    if not cands: return []
    best = min(cands, key=lambda c: (c[0], c[1]))[2]
    art = (best.get("artist") or {}).get("name") or artist or "Unknown Artist"
    return _album_tasks(best["id"], art)

def dz_discography(artist_name: str):
    """(canonical artist name, tasks) for the studio albums, or None if Deezer doesn't know the artist.
    Deezer labels compilations, reissues and remix records as 'album' too, so they're filtered out here."""
    a = _find_artist(artist_name)
    if not a: return None
    albums = _dz_get(f"artist/{a['id']}/albums", {"limit": 300}).get("data", [])
    albums = [al for al in albums if (al.get("record_type") or "").lower() == "album"]
    albums.sort(key=lambda al: al.get("release_date") or "9999")
    def key(title):  # "THE E.N.D. (International Version)" -> "theend", "Rules (Deluxe Edition)" -> "rules"
        return _norm(re.sub(r"[\(\[].*?[\)\]]", "", title)) or _norm(title)
    picked, seen_keys = {}, []
    for al in albums:
        title = al.get("title", "")
        k = key(title)
        if _SKIP_DISCOG.search(title):
            seen_keys.append(k); continue
        # a later release whose name starts with an earlier album's name is a reissue:
        # "KID A MNESIA" (Kid A), "OK Computer OKNOTOK", "Absolution XX Anniversary", "Relapse: Refill"
        # ...but a sequel is a real album: "The Marshall Mathers LP2" (only a number added)
        if any(k != sk and k.startswith(sk) and len(sk) >= 4 and not k[len(sk):].isdigit()
               for sk in seen_keys + list(picked)):
            seen_keys.append(k); continue
        rank = (1 if (_DELUXE.search(title) or "(" in title) else 0, len(title))
        if k not in picked or rank < picked[k][0]: picked[k] = (rank, al)
        seen_keys.append(k)
    tasks, kept = [], 0
    for _, al in sorted(picked.values(), key=lambda x: x[1].get("release_date") or "9999"):
        t = _album_tasks(al["id"], a["name"])
        # singles/remix records sold as "albums": mostly remix/edit/version tracks, or tiny
        dirty = sum(1 for x in t if re.search(r"(?i)\b(remix|mix|edit|version|instrumental|live|dub)\b", x["title"]))
        if not t or dirty > len(t) * 0.4:
            print(f"  -- skipped '{al.get('title')}' (singles/remix release)"); continue
        print(f"  -> Album '{al.get('title')}': {len(t)} tracks queued")
        tasks.extend(t); kept += 1
    print(f"Found {kept} studio albums for {a['name']} (Deezer).")
    return a["name"], tasks


# ---------------------------------------------------------- "type anything": artist, album or song?
def search_anything(text: str, limit: int = 8) -> list:
    """Candidates for what the user typed, best first:
    [{"kind": "artist"|"album"|"song", "title", "artist", "line", "exact", "score"}]
    'line' is what goes in the song list. Raises on network errors."""
    text = text.strip()
    want = _norm(text)
    cands = []
    if " - " in text:                                   # "Artist - Album" or "Artist - Song"
        art, rest = [x.strip() for x in text.split(" - ", 1)]
        for al in _dz_get("search/album", {"q": f'artist:"{art}" album:"{rest}"', "limit": 10}).get("data", []):
            a = (al.get("artist") or {}).get("name", "")
            if (al.get("record_type") or "") == "compile" or _norm(art) not in _norm(a): continue
            clean = re.sub(r"\s*[\(\[].*?[\)\]]", "", al.get("title", "")).strip()
            if _norm(clean) == _norm(rest):
                cands.append({"kind": "album", "title": clean, "artist": a, "exact": True, "score": 0,
                              "line": f"{a} - album: {clean}"}); break
        for tr in _dz_get("search", {"q": f'artist:"{art}" track:"{rest}"', "limit": 10}).get("data", []):
            a = (tr.get("artist") or {}).get("name", "")
            t = tr.get("title_short") or tr.get("title") or ""
            if _norm(art) in _norm(a) and _norm(t) == _norm(rest):
                cands.append({"kind": "song", "title": t, "artist": a, "exact": True, "score": tr.get("rank", 0),
                              "line": f"{a} - {t}"}); break
        if not cands:
            cands.append({"kind": "song", "title": rest, "artist": art, "exact": False, "score": 0, "line": text})
        return cands

    for ar in _dz_get("search/artist", {"q": text, "limit": 10}).get("data", []):
        cands.append({"kind": "artist", "title": ar.get("name", ""), "artist": ar.get("name", ""),
                      "exact": _norm(ar.get("name")) == want, "score": ar.get("nb_fan", 0),
                      "line": ar.get("name", "")})
    seen_albums = set()
    for al in _dz_get("search/album", {"q": text, "limit": 15}).get("data", []):
        if (al.get("record_type") or "album") != "album": continue      # no compilations, singles or EPs
        title = re.sub(r"\s*[\(\[].*?[\)\]]", "", al.get("title", "")).strip()
        a = (al.get("artist") or {}).get("name", "")
        k = (_norm(a), _norm(title))
        if k in seen_albums: continue                    # deluxe / remaster versions of the same album
        seen_albums.add(k)
        cands.append({"kind": "album", "title": title, "artist": a, "exact": _norm(title) == want,
                      "score": 0, "line": f"{a} - album: {title}"})
    seen_songs = set()
    for tr in _dz_get("search", {"q": text, "limit": 15}).get("data", []):
        t = tr.get("title_short") or tr.get("title") or ""
        a = (tr.get("artist") or {}).get("name", "")
        k = (_norm(a), _norm(t))
        if k in seen_songs: continue
        seen_songs.add(k)
        cands.append({"kind": "song", "title": t, "artist": a, "exact": _norm(t) == want,
                      "score": tr.get("rank", 0), "line": f"{a} - {t}"})
    exact = [c for c in cands if c["exact"]]
    order = {"artist": 0, "album": 1, "song": 2}
    exact.sort(key=lambda c: (order[c["kind"]], -c["score"]))
    others = [c for c in cands if not c["exact"]]
    return (exact + others)[:limit]


def obvious_choice(cands: list):
    """The one match to add without asking, or None when the user should pick.
    Popularity decides between an artist and a song with the same name (fans vs. song rank):
    'Daft Punk' -> the artist (4.5M fans), 'One More Time' -> Daft Punk's hit, not a tiny band called that.
    When an album name matches anything else too ('Discovery'), the user picks."""
    exact = [c for c in cands if c["exact"]]
    if len(exact) == 1: return exact[0]
    if not exact: return None
    big = [c for c in exact if c["kind"] == "artist" and c["score"] >= 1_000_000]
    if big: return max(big, key=lambda c: c["score"])     # 'Muse', 'Gorillaz': the band, not an album of that name
    albums = [c for c in exact if c["kind"] == "album"]
    if albums:
        return albums[0] if len(albums) == len(exact) == 1 else None
    top = sorted(exact, key=lambda c: -c["score"])
    if top[0]["score"] and top[0]["score"] >= 10 * max(1, top[1]["score"]): return top[0]
    return None
