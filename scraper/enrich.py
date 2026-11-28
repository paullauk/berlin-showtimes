"""Add TMDB info to site/data/showtimes.json.

For each film: original language, original title, English title, IMDb id.
Matches berlin.de's (German) title + year, and checks the director when
there is more than one candidate. Results are cached in tmdb_cache.json so
each film is only looked up once.

Needs TMDB_API_KEY (v3 key or v4 read token). Without it, does nothing.
This product uses the TMDB API but is not endorsed or certified by TMDB.
"""
import json
import os
import re
import sys
import time
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "site" / "data" / "showtimes.json"
CACHE = Path(__file__).resolve().parent / "tmdb_cache.json"
API = "https://api.themoviedb.org/3"
MISS_RETRY_DAYS = 7  # look again for films we couldn't match

key = os.environ.get("TMDB_API_KEY", "").strip()
s = requests.Session()
if key.startswith("eyJ"):
    s.headers["Authorization"] = f"Bearer {key}"
    auth = {}
else:
    auth = {"api_key": key}


def api(path, **params):
    for attempt in range(3):
        r = s.get(API + path, params={**auth, **params}, timeout=20)
        if r.status_code == 429:
            time.sleep(2 * (attempt + 1))
            continue
        r.raise_for_status()
        return r.json()
    r.raise_for_status()


def norm(t):
    t = unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def surnames(s):
    return {norm(x).split(" ")[-1] for x in re.split(r",|&| und | and ", s or "") if len(norm(x)) > 2}


def year_of(r):
    return int((r.get("release_date") or "0")[:4] or 0)


def details(mid):
    return api(f"/movie/{mid}", language="en-US", append_to_response="credits,external_ids")


def clean(t):
    """'Naza (OmU)', 'Eisenhans (1982)', 'X (Extended Version)', 'Y 3D' -> plain title"""
    t = re.sub(r"(\s*\([^)]*\))+\s*$", "", t)
    t = re.sub(r"\s+(3D|2D)$", "", t)
    return t.strip()


def same_name(a, b):
    return a == b or SequenceMatcher(None, a, b).ratio() >= 0.75  # berlin.de typos: Scorcese, Zviaguintsev


def match(f):
    title, year = clean(f["title"]), int(f.get("Jahr") or 0)
    queries = list(dict.fromkeys([title, title.replace(" - ", ": "), re.split(r" - |: ", title)[0]]))
    seen, cands = set(), []
    for q in queries:
        for params in ([{"year": year}] if year else []) + [{}]:
            for lang in ("de-DE", "en-US"):
                for r in api("/search/movie", query=q, language=lang, include_adult="false", **params)["results"][:5]:
                    if r["id"] not in seen:
                        seen.add(r["id"])
                        cands.append(r)
            if cands:
                break
        if cands:
            break
    if year:
        cands = [r for r in cands if not year_of(r) or abs(year_of(r) - year) <= 1]
    if not cands:
        return None
    want = surnames(f.get("Regie"))
    best, best_score = None, -1
    for r in cands[:4]:
        d = details(r["id"])
        dirs = {norm(c["name"]).split(" ")[-1] for c in d.get("credits", {}).get("crew", []) if c.get("job") == "Director"}
        score = 0
        if want and dirs:
            score += 2 if any(same_name(a, b) for a in want for b in dirs) else -2
        if year and year_of(r) == year:
            score += 1
        if norm(title) in (norm(d.get("title")), norm(d.get("original_title")), norm(r.get("title")), norm(r.get("original_title"))):
            score += 1
        if score > best_score:
            best, best_score = d, score
        time.sleep(0.05)
    # need two signals: director, or exact year + title
    if best is None or best_score < 2:
        return None
    return best


def main():
    if not key:
        print("no TMDB_API_KEY, skipping", file=sys.stderr)
        return
    data = json.loads(DATA.read_text())
    cache = json.loads(CACHE.read_text()) if CACHE.exists() else {}
    langs = {l["iso_639_1"]: l["english_name"] for l in api("/configuration/languages")}
    langs.update({"cn": "Cantonese", "zh": "Chinese", "xx": ""})
    now, looked = int(time.time()), 0
    for f in data["films"]:
        c = cache.get(f["id"])
        if c and (not c.get("miss") or now - c["ts"] < MISS_RETRY_DAYS * 86400):
            continue
        if not f.get("Regie") and not f.get("Jahr"):  # festivals, sneaks, events
            continue
        try:
            d = match(f)
        except requests.RequestException as e:
            print(f"tmdb error {f['title']}: {e}", file=sys.stderr)
            continue
        looked += 1
        if d:
            cache[f["id"]] = {
                "tmdb": d["id"],
                "ol": d.get("original_language", ""),
                "ot": d.get("original_title", ""),
                "en": d.get("title", ""),
                "imdb": (d.get("external_ids") or {}).get("imdb_id") or d.get("imdb_id") or "",
            }
        else:
            cache[f["id"]] = {"miss": True, "ts": now}
            print(f"no match: {f['title']} ({f.get('Jahr', '')})", file=sys.stderr)
    hits = 0
    for f in data["films"]:
        c = cache.get(f["id"]) or {}
        for k in ("tl", "ot", "en", "imdb", "tmdb"):
            f.pop(k, None)
        if c.get("tmdb"):
            hits += 1
            f["tmdb"] = c["tmdb"]
            if langs.get(c["ol"]):
                f["tl"] = langs[c["ol"]]
            for k in ("ot", "en", "imdb"):
                if c.get(k) and not (k != "imdb" and c[k] == f["title"]):
                    f[k] = c[k]
    CACHE.write_text(json.dumps(cache, ensure_ascii=False, indent=0, sort_keys=True))
    DATA.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    print(f"looked up {looked}, matched {hits}/{len(data['films'])} films", file=sys.stderr)


if __name__ == "__main__":
    main()
