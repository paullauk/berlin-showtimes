"""Kinokiez scraper.

Crawls berlin.de/kino (all films A-Z, then each film page) and writes
data/showtimes.json for the static site. Polite: one request at a time
with a short pause. Run daily (see .github/workflows/scrape.yml).
"""
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

BASE = "https://www.berlin.de/kino/_bin/"
LETTERS = ["%23", "2", "4"] + [chr(c) for c in range(ord("A"), ord("Z") + 1)]
OUT = Path(__file__).resolve().parent.parent / "site" / "data" / "showtimes.json"
PAUSE = 0.3
HEADERS = {"User-Agent": "Kinokiez/0.1 (personal Berlin showtime finder)"}

session = requests.Session()
session.headers.update(HEADERS)


def get(url):
    last = ""
    for attempt in range(3):
        try:
            r = session.get(url, timeout=30)
            if r.status_code == 200:
                return BeautifulSoup(r.text, "html.parser")
            last = f"HTTP {r.status_code}"
        except requests.RequestException as e:
            last = repr(e)
        print(f"retry {attempt + 1} {url} -> {last}", file=sys.stderr)
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"failed: {url} ({last})")


def film_ids():
    ids = {}
    for letter in LETTERS:
        soup = get(BASE + "azfilm.php/" + letter)
        # main A-Z list uses relative links; the sidebar uses absolute ones
        for a in soup.select('a[href^="filmdetail.php/"]'):
            m = re.search(r"(\d+)", a["href"])
            if m:
                ids[m.group(1)] = a.get_text(strip=True)
        time.sleep(PAUSE)
    return ids


def parse_film(fid):
    soup = get(f"{BASE}filmdetail.php/{fid}/")
    h1 = soup.find("h1")
    meta = soup.find("meta", attrs={"name": "description"})
    film = {
        "id": fid,
        "title": h1.get_text(strip=True) if h1 else "",
        "desc": meta["content"] if meta else "",
    }
    for dt in soup.select(".article-attributes dt"):
        dd = dt.find_next_sibling("dd")
        if dd and "website" in dt.get_text().lower():
            link = dd.find("a", href=True)
            if link:
                film["web"] = link["href"]
        elif dd:
            key = dt.get_text(strip=True).rstrip(":")
            film[key] = dd.get_text(" ", strip=True).replace("\xa0", " ").strip()

    shows = []
    for li in soup.select(".modul-accordion li"):
        trig = li.select_one(".js-accordion__trigger")
        if not trig:
            continue
        info = trig.select_one(".info")
        district = info.get_text(strip=True).strip("()") if info else ""
        if info:
            info.extract()
        name = trig.get_text(strip=True)
        link = li.select_one('a[href*="kinodetail.php"]')
        cid = re.search(r"(\d+)", link["href"]).group(1) if link else ""
        for tr in li.select("tbody tr"):
            tds = tr.find_all("td")
            if len(tds) < 2:
                continue
            day = tds[0].get_text(strip=True).split(", ")[-1]  # 13.11.26
            for t in tds[1].get_text(strip=True).split(","):
                m = re.match(r"(\d{1,2}:\d{2})\s*(?:\(([^)]+)\))?", t.strip())
                if m:
                    shows.append([cid, name, district, day, m.group(1), m.group(2) or ""])
    film["shows"] = shows
    return film


def parse_cinema(cid):
    soup = get(f"{BASE}kinodetail.php/{cid}")
    box = soup.select_one(".article-attributes")
    txt = lambda sel: (box.select_one(sel).get_text(" ", strip=True) if box and box.select_one(sel) else "")
    prices = ""
    if box:
        for h in box.find_all("h2"):
            if "Preise" in h.get_text():
                nxt = h.find_next_sibling()
                if nxt:
                    for br in nxt.find_all("br"):
                        br.replace_with("\n")
                    prices = "\n".join(l.strip() for l in nxt.get_text().split("\n") if l.strip())[:1200]
    tel = ""
    for dd in (box.find_all("dd") if box else []):
        t = dd.get_text(" ", strip=True)
        if "Telefon" in t:
            tel = t.replace("Telefon:", "").strip()
    stops = list(dict.fromkeys(a.get_text(strip=True) for a in soup.select('a[href*="vbb.de/fahrinfo"]')))[:2]
    return {"street": txt(".street-address"), "zip": txt(".postal-code"), "tel": tel, "prices": prices, "stops": stops}


def main():
    ids = film_ids()
    print(f"{len(ids)} films", file=sys.stderr)
    films, cinemas = [], {}
    keep = ["id", "title", "desc", "web", "Genre", "Regie", "Länge", "Land", "Jahr", "Filmstart", "FSK"]
    for fid in ids:
        try:
            f = parse_film(fid)
        except Exception as e:  # keep going on single-page failures
            print(f"skip {fid}: {e}", file=sys.stderr)
            continue
        time.sleep(PAUSE)
        # compact: group times per cinema and day -> [cid, "13.11.26", "14:00 OV,16:00"]
        # berlin.de sometimes puts the language in the title, e.g. "Naza (OmU)"
        tag = re.search(r"\s*\(((?:OV|OmU|Om\w*U|DF\w*)[^)]*)\)\s*$", f["title"])
        title_flag = tag.group(1) if tag else ""
        if tag:
            f["title"] = f["title"][: tag.start()]
        grouped = {}
        for cid, name, district, day, t, flag in f["shows"]:
            flag = flag or title_flag
            if district == "Umland":  # Berlin only
                continue
            cinemas[cid] = [name, district]
            grouped.setdefault((cid, day), []).append(f"{t} {flag}".strip())
        if not grouped:
            continue
        out = {k: f[k] for k in keep if f.get(k)}
        if out.get("desc") and len(out["desc"]) > 200:
            out["desc"] = out["desc"][:200].rsplit(" ", 1)[0] + "…"
        out["s"] = [[cid, day, ",".join(ts)] for (cid, day), ts in grouped.items()]
        films.append(out)
    info = {}
    for cid in cinemas:
        try:
            info[cid] = parse_cinema(cid)
        except Exception as e:
            print(f"skip cinema {cid}: {e}", file=sys.stderr)
        time.sleep(PAUSE)
    # safety: if berlin.de blocked us or changed its layout, keep yesterday's data
    if len(films) < 30:
        print(f"only {len(films)} films found, not overwriting {OUT}", file=sys.stderr)
        sys.exit(1)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    payload = {"updated": datetime.now(timezone.utc).isoformat(), "cinemas": cinemas, "cinemaInfo": info, "films": films}
    OUT.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    print(f"wrote {len(films)} films to {OUT}", file=sys.stderr)


if __name__ == "__main__":
    main()
