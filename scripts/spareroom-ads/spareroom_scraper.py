"""
Standalone SpareRoom scraper.

Extracted from scripts/OGSCRPAPER.py with every app dependency removed: no
Supabase, no SCRAPER_API_KEY, no tenant or landlord ids. It reads public
SpareRoom pages only and returns plain dicts, so it can be imported by any
script (see analyse_ads.py) or run on its own:

    python scripts/spareroom-ads/spareroom_scraper.py <profile-or-ad-url> [...] > ads.json

OGSCRPAPER.py is left untouched because the deploy ships it on its own; the
parsing here is a copy of its helpers plus extra fields that matter for
comparing ads (text stats, upgrade badges, ad age, advertiser activity).

Requires: requests, beautifulsoup4 (already in requirements.txt).
"""

import json
import re
import sys
import time
from urllib.parse import parse_qs, unquote, urlparse

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://www.spareroom.co.uk"
REQUEST_DELAY_SECONDS = 1.5  # be polite: one request every 1.5s

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-GB,en;q=0.9",
    "Referer": "https://www.spareroom.co.uk/",
    "Upgrade-Insecure-Requests": "1",
}

PROFILE_PATH_RE = re.compile(r"^/(u\d+|pro/[\w-]+)/?$")
PHOTO_RE = re.compile(
    r"^https://photos2\.spareroom\.co\.uk/images/flatshare/listings/large/[0-9]+/[0-9]+/[0-9]+\.jpg$"
)
EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF⭐⬆✅❌]"
)

# Words SpareRoom (or its markup) uses for paid placement / upgraded ads. Matched
# against card and page class names and visible badge text, case-insensitive.
UPGRADE_MARKERS = (
    "featured", "bold", "boost", "boosted", "premium", "highlight",
    "upgraded", "early bird", "early-bird", "earlybird", "sponsored", "top ad",
)
BLOCKED_PAGE_MARKERS = (
    "captcha", "unusual traffic", "are you a robot", "access denied",
    "temporarily blocked", "cf-browser-verification", "just a moment...",
)


class BlockedError(RuntimeError):
    """SpareRoom served a captcha/interstitial instead of the page."""


_session = None


def session():
    global _session
    if _session is None:
        _session = requests.Session()
        _session.headers.update(HEADERS)
        try:
            _session.get(BASE_URL, timeout=10)  # warm up cookies
        except Exception:
            pass
    return _session


_last_request_at = 0.0


def fetch(url, max_attempts=4, timeout=15):
    """GET with polite spacing and retry on transient 429/5xx."""
    global _last_request_at
    last_exc = None
    for attempt in range(1, max_attempts + 1):
        wait = REQUEST_DELAY_SECONDS - (time.time() - _last_request_at)
        if wait > 0:
            time.sleep(wait)
        _last_request_at = time.time()
        try:
            resp = session().get(url, timeout=timeout)
            if resp.status_code in (429, 502, 503, 504):
                time.sleep(2 ** attempt)
                continue
            resp.raise_for_status()
            resp.encoding = "utf-8"
            low = resp.text.lower()
            if any(m in low for m in BLOCKED_PAGE_MARKERS) and "listing-card" not in low and "feature-list" not in low:
                raise BlockedError(f"Blocked/interstitial page served for {url}")
            return resp.text
        except BlockedError:
            raise
        except requests.RequestException as e:
            last_exc = e
            time.sleep(2 ** attempt)
    raise last_exc or requests.HTTPError(f"Exhausted retries for {url}")


def soup_of(html):
    return BeautifulSoup(html, "html.parser")


# ---------------------------------------------------------------------------
# URLs
# ---------------------------------------------------------------------------

def canonical_url(url):
    """Point m./bare/http SpareRoom hosts at https://www.spareroom.co.uk (m. serves different markup)."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host == "spareroom.co.uk" or host.endswith(".spareroom.co.uk"):
        return parsed._replace(scheme="https", netloc="www.spareroom.co.uk").geturl()
    return url


def classify_url(url):
    """('profile', url) | ('listing', url) | ('search', url) | ('unknown', url)."""
    if not url:
        return ("unknown", url)
    url = canonical_url(url.strip())
    parsed = urlparse(url)
    if PROFILE_PATH_RE.match(parsed.path):
        return ("profile", url)
    if "flatshare_detail.pl" in parsed.path or re.match(r"^/flatshare/(?:[\w-]+/)*\d+/?$", parsed.path):
        return ("listing", url)
    if parsed.path.rstrip("/") in ("/flatshare", "/flatshare/search.pl") or "search_id" in parsed.query:
        return ("search", url)
    return ("unknown", url)


def advert_id(url):
    """Stable advert id from either URL shape (flatshare_id=123 or /flatshare/london/x/123)."""
    if not url:
        return None
    m = re.search(r"[?&]flatshare_id=(\d+)", url)
    if m:
        return m.group(1)
    m = re.search(r"/(\d+)/?$", url.split("#", 1)[0].split("?", 1)[0])
    return m.group(1) if m else None


def absolute(href):
    return href if href.startswith("http") else BASE_URL + href


# ---------------------------------------------------------------------------
# Cards (profile pages and search results)
# ---------------------------------------------------------------------------

def _card_container(a):
    """Nearest ancestor that represents the whole result card."""
    node = a
    for _ in range(6):
        node = node.parent
        if node is None:
            break
        if node.name in ("article", "li"):
            return node
    return a.parent


def _upgrade_markers(node):
    """Upgrade/featured markers found in class names and short badge texts of a card."""
    found = set()
    if node is None:
        return []
    classes = []
    for el in [node] + node.find_all(True):
        classes.extend(el.get("class") or [])
    class_blob = " ".join(classes).lower()
    for m in UPGRADE_MARKERS:
        if m.replace(" ", "-") in class_blob or m.replace(" ", "") in class_blob:
            found.add(m)
    for el in node.find_all(["span", "strong", "em", "mark", "div", "p"]):
        t = el.get_text(" ", strip=True).lower()
        if 0 < len(t) <= 25:
            for m in UPGRADE_MARKERS:
                if m in t:
                    found.add(m)
    return sorted(found)


def extract_cards(html):
    """Ordered result cards on a profile or search page.

    Each: {position, url, advert_id, card_title, card_price_text, badges, is_new}
    """
    soup = soup_of(html)
    anchors = soup.find_all("a", class_="listing-card__link")
    if not anchors:
        anchors = [a for a in soup.find_all("a", href=True) if "flatshare_detail.pl" in a["href"]
                   or re.search(r"/flatshare/(?:[\w-]+/)+\d+/?$", a["href"].split("?")[0])]
    cards, seen = [], set()
    for a in anchors:
        url = absolute(a["href"]) if a.get("href") else None
        aid = advert_id(url)
        if not aid or aid in seen:
            continue
        seen.add(aid)
        box = _card_container(a)
        text = box.get_text(" ", strip=True) if box else ""
        price = re.search(r"£\s?[\d,]+(?:\.\d{2})?\s*(?:pcm|pw|per week|per month)?", text, re.I)
        title_el = box.find(["h2", "h3", "h4"]) if box else None
        cards.append({
            "position": len(cards) + 1,
            "url": url.split("&search_id=")[0],
            "advert_id": aid,
            "card_title": title_el.get_text(" ", strip=True) if title_el else None,
            "card_price_text": price.group(0) if price else None,
            "badges": _upgrade_markers(box),
            "is_new": bool(re.search(r"\bnew( today)?\b", text, re.I)),
        })
    return cards


def walk_pages(url, max_pages=10, page_size=10):
    """Walk ?offset= pagination. Returns cards with an absolute position across pages."""
    out, prev_ids = [], set()
    for page in range(max_pages):
        offset = page * page_size
        page_url = f"{url}{'&' if '?' in url else '?'}offset={offset}"
        cards = extract_cards(fetch(page_url))
        ids = {c["advert_id"] for c in cards}
        if not cards or ids == prev_ids:
            break
        for c in cards:
            c["page"] = page + 1
            c["position"] = len(out) + 1
            out.append(c)
        prev_ids = ids
    return out


def profile_ad_urls(url, max_pages=10):
    """All advert URLs for a profile, or the ad plus its 'More from advertiser' sidebar."""
    kind, url = classify_url(url)
    if kind == "profile":
        return [c["url"] for c in walk_pages(url, max_pages=max_pages)]
    if kind == "listing":
        soup = soup_of(fetch(url))
        urls = [url]
        for box in soup.find_all("div", class_="listing-sidebar-box"):
            title = box.find("h3", class_="listing-sidebar-box__title")
            if title and "more from" in title.get_text(" ", strip=True).lower():
                for li in box.select("li.listing-sidebar-box__list-item"):
                    a = li.find("a", href=True)
                    if a:
                        urls.append(absolute(a["href"]))
        return list(dict.fromkeys(urls))
    raise ValueError(f"Not a SpareRoom profile or ad URL: {url}")


# ---------------------------------------------------------------------------
# Listing detail parsing (helpers copied from OGSCRPAPER.py)
# ---------------------------------------------------------------------------

def clean_text(text):
    if not text or text == "N/A":
        return None
    text = re.sub(r"\s+", " ", text.strip())
    return re.sub(r"<[^>]+>", "", text) or None


def rich_text(elem):
    if not elem:
        return None
    for br in elem.find_all("br"):
        br.replace_with("\n")
    return elem.get_text().strip() or None


def price_pcm(text):
    """'£950 pcm' -> 950, '£220 pw' -> 953."""
    if not text:
        return None
    m = re.search(r"£?\s?(\d+(?:,\d+)*(?:\.\d{2})?)", str(text))
    if not m:
        return None
    value = float(m.group(1).replace(",", ""))
    low = text.lower()
    if "pw" in low or "per week" in low:
        value = value * 52 / 12
    return int(round(value))


def money(text):
    m = re.search(r"£\s*([0-9][0-9,]*)(?:\.\d{2})?", str(text or ""))
    return int(m.group(1).replace(",", "")) if m else None


def room_type(text):
    t = (text or "").strip().lower()
    for key, label in (("en-suite", "ensuite"), ("ensuite", "ensuite"), ("en suite", "ensuite"),
                       ("single", "single"), ("double", "double"), ("studio", "studio")):
        if key in t:
            return label
    return t or None


def room_options(soup, max_rooms=6):
    rooms = []
    dl = soup.select_one("section.feature--price_room_only dl.feature-list")
    if not dl:
        return rooms
    dts = dl.find_all("dt", class_="feature-list__key")
    dds = dl.find_all("dd", class_="feature-list__value")
    for i, (dt, dd) in enumerate(zip(dts, dds), start=1):
        if i > max_rooms:
            break
        p_text = dt.get_text(" ", strip=True)
        rooms.append({
            "room_index": i,
            "price_pcm": price_pcm(p_text) or money(p_text),
            "room_type": room_type(dd.get_text(" ", strip=True)),
        })
    return rooms


def feature_list(soup):
    features = {}
    for dl in soup.find_all("dl", class_="feature-list"):
        for k, v in zip(dl.find_all("dt", class_="feature-list__key"),
                        dl.find_all("dd", class_="feature-list__value")):
            key = clean_text(k.get_text())
            val = clean_text(v.get_text())
            if v.find("span", class_="tick"):
                val = "Yes"
            elif v.find("span", class_="cross"):
                val = "No"
            if key:
                features[key] = val
    return features


def photos(soup):
    urls = []
    for sel in ("dl.photo-gallery__main-image-wrapper", "div.photo-gallery__thumbnails"):
        box = soup.select_one(sel)
        if box:
            for a in box.find_all("a", href=PHOTO_RE):
                if a["href"] not in urls:
                    urls.append(a["href"])
    if not urls:  # markup fallback: any large listing photo on the page
        for a in soup.find_all("a", href=PHOTO_RE):
            if a["href"] not in urls:
                urls.append(a["href"])
    return urls


def coordinates(soup):
    for script in soup.find_all("script"):
        s = script.string or ""
        lat = re.search(r'latitude["\s]*:["\s]*"?([0-9.-]+)"?', s)
        lon = re.search(r'longitude["\s]*:["\s]*"?([0-9.-]+)"?', s)
        if lat and lon:
            try:
                return round(float(lat.group(1)), 6), round(float(lon.group(1)), 6)
            except ValueError:
                pass
    return None, None


def description_of(soup):
    for finder in (lambda: soup.find("p", class_="detaildesc"),
                   lambda: soup.find("div", class_="feature__description-body")):
        el = finder()
        if el:
            return rich_text(el)
    return None


def text_stats(text):
    text = text or ""
    words = re.findall(r"[A-Za-z0-9£']+", text)
    letters = [c for c in text if c.isalpha()]
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return {
        "chars": len(text),
        "words": len(words),
        "lines": len(lines),
        "emoji_count": len(EMOJI_RE.findall(text)),
        "bullet_lines": sum(1 for ln in lines if re.match(r"^\s*([-*•✓✔➤►]|\d+[.)]|\W)", ln)),
        "caps_ratio": round(sum(c.isupper() for c in letters) / len(letters), 3) if letters else 0,
        "exclamations": text.count("!"),
    }


# What renters search for or scan for. Presence in the ad text is recorded
# per topic so the analysis can show what the stronger ads talk about.
TOPICS = {
    "bills": r"bills? (are )?inc|all bills|including bills|bills included",
    "wifi": r"wi-?fi|broadband|internet|fibre",
    "transport": r"station|tube|dlr|overground|elizabeth line|bus|walk|minutes? (to|from)",
    "cleaner": r"cleaner|cleaning",
    "furnished": r"furnished|bed|wardrobe|desk",
    "professionals": r"professional|working|young professionals",
    "couples": r"couples?",
    "short_let": r"short[- ]?(term|let)|flexible",
    "no_deposit": r"no deposit|zero deposit|deposit free",
    "council_tax": r"council tax",
    "viewing": r"view(ing)?|video tour|virtual",
    "availability_now": r"available (now|immediately|today)|move in (now|today|immediately)",
    "kitchen": r"kitchen",
    "garden": r"garden|patio|balcony|terrace",
    "gym_shops": r"gym|supermarket|shops|tesco|sainsbury|lidl|aldi|waitrose|restaurant",
    "security": r"secure|safe|cctv",
}


def topics_in(text):
    low = (text or "").lower()
    return {k: bool(re.search(p, low)) for k, p in TOPICS.items()}


def page_signals(html, soup):
    """Public signals outside the structured feature list: ad age, activity, upgrades."""
    text = soup.get_text(" ", strip=True)
    sig = {}
    m = re.search(r"Ad ref#?\s*:?\s*(\d+)", text, re.I)
    sig["ad_ref"] = m.group(1) if m else None
    for key, pattern in (
        ("posted_text", r"((?:Date )?posted[^.|]{0,40}?(?:\d{1,2}[/ ]\w+[/ ]\d{2,4}|today|yesterday|\d+ (?:days?|hours?|weeks?) ago))"),
        ("updated_text", r"((?:Last )?(?:updated|renewed|refreshed)[^.|]{0,40}?(?:\d{1,2}[/ ]\w+[/ ]\d{2,4}|today|yesterday|\d+ (?:days?|hours?|weeks?) ago))"),
        ("last_active_text", r"((?:Last )?(?:active|online)[^.|]{0,30}?(?:now|today|yesterday|\d+ (?:minutes?|hours?|days?|weeks?) ago))"),
        ("response_text", r"((?:Usually )?(?:replies|responds)[^.|]{0,40})"),
        ("advertiser_type", r"\b(Live[- ]in landlord|Live[- ]out landlord|Agent|Current (?:flatmate|tenant)|Former (?:flatmate|tenant))\b"),
        ("views_text", r"(\d[\d,]*\s+(?:views?|people viewed|interested))"),
    ):
        m = re.search(pattern, text, re.I)
        sig[key] = m.group(1).strip() if m else None
    sig["has_video"] = bool(re.search(r"video tour|youtube\.com|vimeo\.com|video_id|virtual tour", html, re.I))
    sig["has_floorplan"] = bool(re.search(r"floor ?plan", html, re.I))
    sig["verified"] = bool(re.search(r"\bverified\b", text, re.I))
    sig["page_badges"] = _upgrade_markers(soup.find("main") or soup.body)
    sig["accepting"] = "not currently accepting applications" not in html
    return sig


def scrape_ad(url):
    """Parse one public advert into a flat dict. Never raises; sets 'error' on failure."""
    url = canonical_url(url)
    row = {"url": url, "advert_id": advert_id(url), "error": None}
    try:
        html = fetch(url)
    except Exception as e:
        row["error"] = f"{e.__class__.__name__}: {e}"
        return row
    soup = soup_of(html)

    rooms = room_options(soup)
    room_prices = [r["price_pcm"] for r in rooms if r.get("price_pcm")]
    features = feature_list(soup)

    title_el = soup.find("h1") or soup.find("h2") or soup.find("title")
    title = clean_text(title_el.get_text()) if title_el else None
    desc = description_of(soup)
    photo_urls = photos(soup)
    lat, lon = coordinates(soup)

    kf = soup.find("ul", class_="key-features")
    kf_items = [li.get_text(" ", strip=True) for li in kf.find_all("li", class_="key-features__feature")] if kf else []
    whole = any("to rent" in i.lower() for i in kf_items[:1]) or any(
        "whole property" in h.get_text(" ", strip=True).lower() for h in soup.select("h3.feature__heading"))

    price = min(room_prices) if room_prices else None
    if price is None:
        for h in soup.select("h3.feature__heading"):
            price = price_pcm(h.get_text(" ", strip=True))
            if price:
                break
    deposit = features.get("Deposit") or features.get("Security deposit")

    agent = soup.find("strong", class_="profile-photo__name")
    row.update({
        "title": title,
        "advertiser": clean_text(agent.get_text()) if agent else None,
        "property_kind": (kf_items[0] if kf_items else None),
        "location": kf_items[1] if len(kf_items) > 1 else None,
        "postcode_area": kf_items[2] if len(kf_items) > 2 else None,
        "latitude": lat,
        "longitude": lon,
        "whole_property": whole,
        "room_count": len(rooms) or 1,
        "room_types": ",".join(r["room_type"] or "?" for r in rooms) or None,
        "price_pcm": price,
        "max_price_pcm": max(room_prices) if room_prices else price,
        "deposit": money(deposit) if deposit else None,
        "available": features.get("Available"),
        "min_term": features.get("Minimum term"),
        "max_term": features.get("Maximum term"),
        "bills_included": features.get("Bills included?"),
        "furnishings": features.get("Furnishings"),
        "broadband": features.get("Broadband included"),
        "parking": features.get("Parking"),
        "garden": features.get("Garden/patio"),
        "housemates": features.get("# housemates"),
        "total_rooms": features.get("Total # rooms"),
        "couples_ok": features.get("Couples OK?"),
        "smoking_ok": features.get("Smoking OK?"),
        "pets_ok": features.get("Pets OK?"),
        "occupation_wanted": features.get("Occupation"),
        "references": features.get("References?"),
        "min_age": features.get("Min age"),
        "max_age": features.get("Max age"),
        "gender_wanted": features.get("Gender"),
        "photo_count": len(photo_urls),
        "first_photo_url": photo_urls[0] if photo_urls else None,
        "title_chars": len(title or ""),
        "title_has_price": bool(re.search(r"£\s?\d", title or "")),
        "title_has_bills": bool(re.search(r"bills", title or "", re.I)),
        "title_has_transport": bool(re.search(TOPICS["transport"], title or "", re.I)),
        "title_emoji_count": len(EMOJI_RE.findall(title or "")),
        "description": desc,
        "feature_fields_filled": sum(1 for v in features.values() if v),
    })
    row.update({f"desc_{k}": v for k, v in text_stats(desc).items()})
    row.update({f"mentions_{k}": v for k, v in topics_in(f"{title or ''}\n{desc or ''}").items()})
    row.update(page_signals(html, soup))
    return row


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    ads = []
    for u in sys.argv[1:]:
        for ad_url in profile_ad_urls(u):
            print(f"scraping {ad_url}", file=sys.stderr)
            ads.append(scrape_ad(ad_url))
    json.dump(ads, sys.stdout, indent=2, ensure_ascii=False)
