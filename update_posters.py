"""
Pulls Bella's Letterboxd posters and writes posters.json for the frame.

Why it works this way (checked against live Letterboxd, Dec 2026):
- Profile and list pages no longer contain real poster images. Every <img> is a
  placeholder ("empty-poster"), and posters are loaded later by JavaScript.
- Each film does carry its slug (e.g. "high-and-low") in a data attribute.
- Each film page (/film/<slug>/) has the real poster URL in its JSON-LD block.
So: collect slugs -> open each film page -> grab poster -> ask for 1000x1500.

"recent" mode instead reads her public RSS feed (letterboxd.com/<user>/rss/),
which lists her latest diary entries with poster, star rating and like.
"""

import json
import re
import sys
import time
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup

# ---------------- SETTINGS (edit these) ----------------
USERNAME = "b_rosey_"                  # the part after letterboxd.com/
MODE = "recent"                        # "recent" (latest watches + her ratings), "favorites" or "list"
RECENT_COUNT = 30                      # recent mode: how many recent films to show
LIST_SLUG = "top-20"                   # only used in list mode: letterboxd.com/USERNAME/list/<this>/
MAX_POSTERS = 50                       # safety cap for big lists
# -------------------------------------------------------

BASE = "https://letterboxd.com"
OUTPUT = "posters.json"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

# curl_cffi looks like a real Chrome browser to Cloudflare, which helps when
# Letterboxd blocks GitHub's servers. Fall back to plain requests if missing.
try:
    from curl_cffi import requests as http
    GET_KW = {"impersonate": "chrome"}
except ImportError:  # pragma: no cover
    import requests as http
    GET_KW = {}


def fetch(url, tries=3):
    last = None
    for attempt in range(1, tries + 1):
        try:
            r = http.get(url, headers=HEADERS, timeout=20, **GET_KW)
            if r.status_code == 200:
                return r.text
            last = f"HTTP {r.status_code}"
        except Exception as e:  # network hiccup
            last = str(e)
        time.sleep(3 * attempt)
    raise RuntimeError(f"Could not load {url} ({last})")


def slugs_from(soup_scope):
    """Film slugs, in page order, from any element that names a film."""
    slugs = []
    for el in soup_scope.select("[data-item-slug], [data-film-slug], [data-target-link], [data-item-link]"):
        slug = el.get("data-item-slug") or el.get("data-film-slug")
        if not slug:
            link = el.get("data-target-link") or el.get("data-item-link") or ""
            m = re.search(r"/film/([^/]+)/", link)
            slug = m.group(1) if m else None
        if slug and slug not in slugs:
            slugs.append(slug)
    return slugs


def favorite_slugs():
    soup = BeautifulSoup(fetch(f"{BASE}/{USERNAME}/"), "html.parser")
    section = soup.find("section", id="favourites")
    if not section:
        raise RuntimeError("No Four Favorites section found. Check USERNAME, or that favorites are set.")
    return slugs_from(section)


def list_slugs():
    slugs, page = [], 1
    while len(slugs) < MAX_POSTERS:
        url = f"{BASE}/{USERNAME}/list/{LIST_SLUG}/" + (f"page/{page}/" if page > 1 else "")
        soup = BeautifulSoup(fetch(url), "html.parser")
        ul = soup.find("ul", class_="poster-list")
        if not ul:
            if page == 1:
                raise RuntimeError("List not found. Check USERNAME and LIST_SLUG, and that the list is public.")
            break
        new = [s for s in slugs_from(ul) if s not in slugs]
        if not new:
            break
        slugs += new
        if not soup.select_one(".paginate-nextprev .next, a.next"):
            break
        page += 1
    return slugs[:MAX_POSTERS]


def poster_for(slug):
    html = fetch(f"{BASE}/film/{slug}/")
    title, img = slug, None
    m = re.search(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
    if m:
        raw = re.sub(r"/\*.*?\*/", "", m.group(1), flags=re.S)  # strip CDATA comments
        try:
            data = json.loads(raw)
            img = data.get("image")
            title = data.get("name") or title
        except ValueError:
            pass
    if not img:
        return None
    img = img.split("?")[0]
    img = re.sub(r"-0-\d+-0-\d+-crop", "-0-1000-0-1500-crop", img)  # biggest size
    return {"title": title, "poster": img}


LB_NS = "{https://letterboxd.com}"


def recent_posters():
    """Latest films from her diary feed, newest first, one entry per film."""
    root = ET.fromstring(fetch(f"{BASE}/{USERNAME}/rss/"))
    posters, seen = [], set()
    for item in root.iter("item"):
        film = item.findtext(LB_NS + "filmTitle")
        if not film:  # lists and other non-film activity
            continue
        year = item.findtext(LB_NS + "filmYear") or ""
        key = (film, year)
        if key in seen:  # rewatches: keep only the newest
            continue
        m = re.search(r'src="([^"]+)"', item.findtext("description") or "")
        if not m:
            continue
        seen.add(key)
        rating = item.findtext(LB_NS + "memberRating")
        posters.append({
            "title": film,
            "year": year,
            "rating": float(rating) if rating else None,   # 0.5 to 5.0, None = not rated
            "liked": item.findtext(LB_NS + "memberLike") == "Yes",
            "rewatch": item.findtext(LB_NS + "rewatch") == "Yes",
            "watched": item.findtext(LB_NS + "watchedDate") or "",
            "poster": re.sub(r"-0-\d+-0-\d+-crop", "-0-1000-0-1500-crop", m.group(1).split("?")[0]),
        })
        if len(posters) >= RECENT_COUNT:
            break
    return posters


def her_ratings():
    """{slug: (rating, liked)} from her watched-films pages (rated-10 = 5 stars)."""
    out = {}
    for page in range(1, 40):
        url = f"{BASE}/{USERNAME}/films/" + (f"page/{page}/" if page > 1 else "")
        soup = BeautifulSoup(fetch(url), "html.parser")
        items = soup.select("li.griditem, li.poster-container")
        if not items:
            break
        for li in items:
            el = li.select_one("[data-item-slug], [data-film-slug]")
            if not el:
                continue
            slug = el.get("data-item-slug") or el.get("data-film-slug")
            rated = li.select_one("[class*='rated-']")
            m = re.search(r"rated-(\d+)", " ".join(rated.get("class", []))) if rated else None
            out[slug] = (int(m.group(1)) / 2 if m else None, bool(li.select_one(".like, [class*='liked']")))
        time.sleep(1)
    return out


def write_favorites_board():
    """favorites.json for the Four Favorites board (?view=top4): poster + her rating."""
    slugs = favorite_slugs()
    try:
        ratings = her_ratings()
    except Exception as e:
        print(f"  (ratings unavailable: {e})")
        ratings = {}
    board = []
    for slug in slugs[:4]:
        p = poster_for(slug)
        if p:
            p["rating"], p["liked"] = ratings.get(slug, (None, False))
            board.append(p)
        time.sleep(1)
    if board:
        with open("favorites.json", "w", encoding="utf-8") as f:
            json.dump(board, f, indent=2, ensure_ascii=False)
        print(f"Wrote {len(board)} favorites to favorites.json")


def main():
    if USERNAME == "her_letterboxd_username":
        sys.exit("Set USERNAME at the top of update_posters.py first.")

    if MODE == "recent":
        posters = recent_posters()
        for p in posters:
            print(f"  OK  {p['title']} ({p['rating']})")
        slugs = []
    else:
        slugs = favorite_slugs() if MODE == "favorites" else list_slugs()
        print(f"Found {len(slugs)} films: {', '.join(slugs)}")
        posters = []

    for slug in slugs:
        try:
            p = poster_for(slug)
            if p:
                posters.append(p)
                print(f"  OK  {p['title']}")
        except Exception as e:
            print(f"  SKIP {slug}: {e}")
        time.sleep(1)  # be polite

    if not posters:
        # Keep yesterday's posters on screen; fail so GitHub emails you.
        sys.exit("No posters found. Leaving posters.json unchanged.")

    with open(OUTPUT, "w", encoding="utf-8") as f:
        json.dump(posters, f, indent=2, ensure_ascii=False)
    print(f"Wrote {len(posters)} posters to {OUTPUT}")

    # Always refresh the Four Favorites board too; a failure here doesn't stop the slideshow.
    try:
        write_favorites_board()
    except Exception as e:
        print(f"Favorites board not updated: {e}")


if __name__ == "__main__":
    main()
