"""
Compare your SpareRoom ads against another advertiser's, using public pages only.

    python scripts/spareroom-ads/analyse_ads.py \
        --mine   https://www.spareroom.co.uk/u12345678 \
        --theirs https://www.spareroom.co.uk/u87654321 \
        --search E14 --search "https://www.spareroom.co.uk/flatshare/?search_id=...&mode=list"

--mine / --theirs take profile URLs or single ad URLs (repeatable).
--search takes a postcode/area or a full SpareRoom search URL (repeatable). Each
search is walked page by page to record where each side's ads rank and which
cards carry upgrade badges. This is usually the biggest single explanation:
an ad renters never scroll to gets no enquiries, however good it is.

Writes to --out (default ./spareroom-analysis-YYYYMMDD-HHMM):
  ads.json / ads.csv        every field scraped from every ad
  search_positions.csv      rank of every card in every search walked
  report.md                 side-by-side comparison and ranked findings

Re-run the report without hitting SpareRoom: --from-dir <previous out dir>.
Run it on a few different days to see who renews/bumps ads (ad ref, posted /
updated text and search position move when an ad is refreshed).
"""

import argparse
import csv
import json
import os
import statistics
import sys
from datetime import datetime
from urllib.parse import urlencode

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import spareroom_scraper as sr  # noqa: E402

SIDES = ("mine", "theirs")


# ---------------------------------------------------------------------------
# Collect
# ---------------------------------------------------------------------------

def search_url(term):
    kind, url = sr.classify_url(term)
    if kind == "search":
        return url
    return f"{sr.BASE_URL}/flatshare/?" + urlencode({
        "search": term, "miles_from_max": "1", "search_type": "offered", "action": "search",
    })


def collect(args):
    ads = []
    for side in SIDES:
        for src in getattr(args, side) or []:
            print(f"[{side}] listing ads on {src}", file=sys.stderr)
            try:
                urls = sr.profile_ad_urls(src, max_pages=args.max_pages)
            except Exception as e:
                print(f"   could not read {src}: {e}", file=sys.stderr)
                continue
            print(f"   {len(urls)} ad(s)", file=sys.stderr)
            for u in urls[: args.max_ads]:
                print(f"   scraping {u}", file=sys.stderr)
                row = sr.scrape_ad(u)
                row["side"] = side
                row["source"] = src
                ads.append(row)

    positions = []
    for term in args.search or []:
        url = search_url(term)
        print(f"[search] {term}", file=sys.stderr)
        try:
            cards = sr.walk_pages(url, max_pages=args.search_pages)
        except Exception as e:
            print(f"   could not read search {url}: {e}", file=sys.stderr)
            continue
        print(f"   {len(cards)} result cards", file=sys.stderr)
        for c in cards:
            c["search"] = term
            c["badges"] = ",".join(c["badges"])
            positions.append(c)
    return ads, positions


def tag_positions(ads, positions):
    owner = {a["advert_id"]: a["side"] for a in ads if a.get("advert_id")}
    for p in positions:
        p["side"] = owner.get(p["advert_id"], "other")
    return positions


# ---------------------------------------------------------------------------
# Stats helpers
# ---------------------------------------------------------------------------

def ok(rows):
    return [r for r in rows if not r.get("error")]


def num(v):
    try:
        return float(str(v).replace(",", "").split()[0])
    except (TypeError, ValueError, IndexError):
        return None


def median(rows, key):
    vals = [num(r.get(key)) for r in rows]
    vals = [v for v in vals if v is not None]
    return statistics.median(vals) if vals else None


def rate(rows, pred):
    rows = list(rows)
    return sum(1 for r in rows if pred(r)) / len(rows) if rows else None


def yes(key):
    return lambda r: str(r.get(key) or "").strip().lower() in ("yes", "true", "1")


def truthy(key):
    return lambda r: bool(r.get(key))


def available_now(r):
    a = str(r.get("available") or "").lower()
    return a.startswith("now") or "now" == a.strip()


def fmt(v, kind="num"):
    if v is None:
        return "n/a"
    if kind == "pct":
        return f"{v * 100:.0f}%"
    if kind == "money":
        return f"£{v:,.0f}"
    return f"{v:g}" if isinstance(v, float) else str(v)


# (label, function(rows) -> value, format, higher_is_better or None, why it matters)
METRICS = [
    ("Ads live", lambda r: len(r), "num", True,
     "More live ads means more chances to appear in different searches and filters."),
    ("Median price (pcm, cheapest room)", lambda r: median(r, "price_pcm"), "money", False,
     "Search results are filtered and compared on price first."),
    ("Median deposit", lambda r: median(r, "deposit"), "money", False,
     "A lower or no deposit removes the biggest upfront barrier."),
    ("Bills included", lambda r: rate(r, yes("bills_included")), "pct", True,
     "'Bills included' is a search filter and a headline renters scan for."),
    ("Available now", lambda r: rate(r, available_now), "pct", True,
     "Most renters search for an immediate move."),
    ("Median photos", lambda r: median(r, "photo_count"), "num", True,
     "Ads with more photos get clicked and shortlisted more."),
    ("Has video / virtual tour", lambda r: rate(r, truthy("has_video")), "pct", True,
     "Cuts no-show viewings and builds trust before enquiry."),
    ("Median title length (chars)", lambda r: median(r, "title_chars"), "num", None,
     "The title is the only text on the search card."),
    ("Title mentions price", lambda r: rate(r, truthy("title_has_price")), "pct", True, ""),
    ("Title mentions bills", lambda r: rate(r, truthy("title_has_bills")), "pct", True, ""),
    ("Title mentions station/transport", lambda r: rate(r, truthy("title_has_transport")), "pct", True, ""),
    ("Median description words", lambda r: median(r, "desc_words"), "num", None,
     "Too short reads as low effort; too long goes unread. Structure matters more."),
    ("Median description lines/paragraphs", lambda r: median(r, "desc_lines"), "num", True,
     "Short scannable lines beat one block of text."),
    ("Median bullet-style lines", lambda r: median(r, "desc_bullet_lines"), "num", True, ""),
    ("Median emoji in description", lambda r: median(r, "desc_emoji_count"), "num", None, ""),
    ("Feature fields filled", lambda r: median(r, "feature_fields_filled"), "num", True,
     "Every empty field is a filter the ad can drop out of."),
    ("Couples OK", lambda r: rate(r, yes("couples_ok")), "pct", True,
     "Opens the ad to couple searches."),
    ("Pets OK", lambda r: rate(r, yes("pets_ok")), "pct", True, ""),
    ("No minimum term / short lets", lambda r: rate(r, lambda x: not x.get("min_term") or "none" in str(x.get("min_term")).lower()), "pct", True, ""),
    ("Upgrade badge on ad page", lambda r: rate(r, truthy("page_badges")), "pct", True,
     "Paid upgrades (bold/featured/early-bird) buy position and visibility."),
]
METRICS += [
    (f"Mentions {topic.replace('_', ' ')}", (lambda t: lambda r: rate(r, truthy(f"mentions_{t}")))(topic), "pct", True, "")
    for topic in sr.TOPICS
]


def search_summary(positions):
    out = {}
    for term in sorted({p["search"] for p in positions}):
        rows = [p for p in positions if p["search"] == term]
        total = len(rows)
        s = {"total_cards": total}
        for side in SIDES:
            mine = [p for p in rows if p["side"] == side]
            s[side] = {
                "count": len(mine),
                "best_position": min((p["position"] for p in mine), default=None),
                "median_position": statistics.median([p["position"] for p in mine]) if mine else None,
                "on_page_1": sum(1 for p in mine if p.get("page") == 1),
                "with_badge": sum(1 for p in mine if p.get("badges")),
                "marked_new": sum(1 for p in mine if p.get("is_new")),
            }
        others = [p for p in rows if p["side"] == "other"]
        s["other_badged_on_page_1"] = sum(1 for p in others if p.get("page") == 1 and p.get("badges"))
        out[term] = s
    return out


# ---------------------------------------------------------------------------
# Findings
# ---------------------------------------------------------------------------

def findings(mine, theirs, searches):
    """Ranked list of (weight, headline, detail). Higher weight = more likely to explain the gap."""
    out = []

    for term, s in searches.items():
        m, t = s["mine"], s["theirs"]
        if t["count"] and (not m["count"] or (t["best_position"] or 999) < (m["best_position"] or 999)):
            out.append((100, f"They rank higher in the '{term}' search",
                        f"Their best ad sits at #{t['best_position']} (median #{fmt(t['median_position'])}, "
                        f"{t['on_page_1']} on page 1); yours: "
                        + (f"best #{m['best_position']}, median #{fmt(m['median_position'])}, {m['on_page_1']} on page 1."
                           if m["count"] else "none of your ads appeared in the pages walked.")
                        + " SpareRoom orders results largely by how recently an ad was posted or renewed, plus paid upgrades. "
                          "Renew/refresh ads more often and check whether they pay for upgrades (next finding)."))
        if t["with_badge"] > m["with_badge"]:
            out.append((95, f"Their cards carry upgrade badges in '{term}'",
                        f"{t['with_badge']} of their {t['count']} cards show an upgrade marker vs {m['with_badge']} of yours. "
                        "Upgraded ads are highlighted and shown to more renters (including early-bird access)."))
        if t["marked_new"] > m["marked_new"]:
            out.append((80, f"Their ads look fresher in '{term}'",
                        f"{t['marked_new']} of their cards are marked new vs {m['marked_new']} of yours: they re-post or renew more often."))

    def cmp(label, mv, tv, better_high, weight, kind, advice):
        if mv is None or tv is None or mv == tv:
            return
        theirs_better = (tv > mv) if better_high else (tv < mv)
        if theirs_better:
            out.append((weight, label, f"Theirs: {fmt(tv, kind)}, yours: {fmt(mv, kind)}. {advice}"))

    cmp("They are cheaper", median(mine, "price_pcm"), median(theirs, "price_pcm"), False, 70, "money",
        "Compare like for like (same room type and area) in ads.csv before cutting rent; "
        "a lower price is also a filter threshold (e.g. under £1,000).")
    cmp("Lower deposits", median(mine, "deposit"), median(theirs, "deposit"), False, 50, "money", "")
    cmp("More often bills included", rate(mine, yes("bills_included")), rate(theirs, yes("bills_included")), True, 65, "pct",
        "Bills included is a search filter; ads without it are hidden from renters who tick it.")
    cmp("More often available now", rate(mine, available_now), rate(theirs, available_now), True, 55, "pct", "")
    cmp("More photos", median(mine, "photo_count"), median(theirs, "photo_count"), True, 60, "num",
        "Aim for 8+ bright photos with the room as the first image.")
    cmp("More often a video tour", rate(mine, truthy("has_video")), rate(theirs, truthy("has_video")), True, 35, "pct", "")
    cmp("Price in the title more often", rate(mine, truthy("title_has_price")), rate(theirs, truthy("title_has_price")), True, 40, "pct",
        "The title is the only copy on the search card.")
    cmp("Bills in the title more often", rate(mine, truthy("title_has_bills")), rate(theirs, truthy("title_has_bills")), True, 40, "pct", "")
    cmp("Station/transport in the title more often", rate(mine, truthy("title_has_transport")), rate(theirs, truthy("title_has_transport")), True, 40, "pct", "")
    cmp("More structured descriptions", median(mine, "desc_lines"), median(theirs, "desc_lines"), True, 30, "num",
        "Break the description into short lines: room, house, location, who you want, how to view.")
    cmp("More feature fields filled", median(mine, "feature_fields_filled"), median(theirs, "feature_fields_filled"), True, 45, "num",
        "Empty fields drop the ad out of filtered searches.")
    cmp("Accept couples more often", rate(mine, yes("couples_ok")), rate(theirs, yes("couples_ok")), True, 30, "pct", "")
    cmp("Accept pets more often", rate(mine, yes("pets_ok")), rate(theirs, yes("pets_ok")), True, 20, "pct", "")
    cmp("More live ads", len(mine), len(theirs), True, 45, "num",
        "Each ad is a separate entry point; rooms in the same house can be listed separately.")
    cmp("Upgrade badges on ad pages", rate(mine, truthy("page_badges")), rate(theirs, truthy("page_badges")), True, 90, "pct",
        "Suggests they pay for upgraded ads.")

    for topic in sr.TOPICS:
        mv, tv = rate(mine, truthy(f"mentions_{topic}")), rate(theirs, truthy(f"mentions_{topic}"))
        if mv is not None and tv is not None and tv - mv >= 0.34:
            out.append((25, f"They mention {topic.replace('_', ' ')} far more",
                        f"{fmt(tv, 'pct')} of their ads vs {fmt(mv, 'pct')} of yours."))

    return sorted(out, key=lambda f: -f[0])


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def write_csv(path, rows):
    if not rows:
        return
    keys = []
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        for r in rows:
            w.writerow({k: (",".join(v) if isinstance(v, list) else v) for k, v in r.items()})


def report(ads, positions):
    mine = ok([a for a in ads if a["side"] == "mine"])
    theirs = ok([a for a in ads if a["side"] == "theirs"])
    errors = [a for a in ads if a.get("error")]
    searches = search_summary(positions)
    L = [f"# SpareRoom ad comparison ({datetime.now():%d %b %Y %H:%M})", ""]
    L.append(f"Ads read: **{len(mine)} yours**, **{len(theirs)} theirs**"
             + (f", {len(errors)} failed (see ads.csv `error`)." if errors else "."))
    L.append("")
    L.append("Public pages only. Enquiry counts, response rates and what they pay SpareRoom are not visible, "
             "so treat this as the likely reasons, then test them by changing one thing at a time.")
    L.append("")

    L += ["## Most likely reasons, strongest first", ""]
    fs = findings(mine, theirs, searches)
    if fs:
        for i, (_, head, detail) in enumerate(fs, 1):
            L.append(f"{i}. **{head}.** {detail}")
    else:
        L.append("No clear gap on the measured signals. Compare titles and first photos by eye (below), "
                 "and run the search walk on several days.")
    L.append("")

    if searches:
        L += ["## Search visibility", "",
              "| Search | Cards walked | Yours (best / median / page 1 / badged) | Theirs (best / median / page 1 / badged) |",
              "|---|---|---|---|"]
        for term, s in searches.items():
            def cell(d):
                return (f"{d['count']} ads: #{fmt(d['best_position'])} / #{fmt(d['median_position'])} / "
                        f"{d['on_page_1']} / {d['with_badge']}") if d["count"] else "not found"
            L.append(f"| {term} | {s['total_cards']} | {cell(s['mine'])} | {cell(s['theirs'])} |")
        L.append("")

    L += ["## Side by side", "", "| Signal | Yours | Theirs | Why it matters |", "|---|---|---|---|"]
    for label, fn, kind, _better, why in METRICS:
        L.append(f"| {label} | {fmt(fn(mine), kind)} | {fmt(fn(theirs), kind)} | {why} |")
    L.append("")

    for side, rows in (("Their", theirs), ("Your", mine)):
        L += [f"## {side} ads", "", "| Title | Price | Photos | Bills | Available | Posted / updated | Badges |",
              "|---|---|---|---|---|---|---|"]
        for a in sorted(rows, key=lambda r: num(r.get("price_pcm")) or 0):
            when = a.get("updated_text") or a.get("posted_text") or ""
            L.append(f"| [{(a.get('title') or '?')[:70]}]({a['url']}) | {fmt(num(a.get('price_pcm')), 'money')} | "
                     f"{a.get('photo_count')} | {a.get('bills_included') or ''} | {a.get('available') or ''} | "
                     f"{when} | {', '.join(a.get('page_badges') or [])} |")
        L.append("")

    if theirs:
        best = theirs[0]
        L += ["## One of their descriptions, for reference", "", f"**{best.get('title')}**", "", "```",
              (best.get("description") or "")[:2500], "```", ""]
    return "\n".join(L)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--mine", action="append", help="your profile or ad URL (repeatable)")
    p.add_argument("--theirs", action="append", help="their profile or ad URL (repeatable)")
    p.add_argument("--search", action="append", help="postcode/area or search URL to measure ranking (repeatable)")
    p.add_argument("--max-pages", type=int, default=10, help="profile pages to walk (10 ads each)")
    p.add_argument("--max-ads", type=int, default=60, help="cap on ads scraped per profile")
    p.add_argument("--search-pages", type=int, default=5, help="search result pages to walk per search")
    p.add_argument("--out", help="output directory")
    p.add_argument("--from-dir", help="rebuild the report from a previous run's ads.json/search_positions.csv")
    args = p.parse_args()

    if args.from_dir:
        out = args.out or args.from_dir
        with open(os.path.join(args.from_dir, "ads.json"), encoding="utf-8") as f:
            ads = json.load(f)
        pos_path = os.path.join(args.from_dir, "search_positions.json")
        positions = json.load(open(pos_path, encoding="utf-8")) if os.path.exists(pos_path) else []
    else:
        if not args.mine or not args.theirs:
            p.error("--mine and --theirs are required (or use --from-dir)")
        out = args.out or f"spareroom-analysis-{datetime.now():%Y%m%d-%H%M}"
        ads, positions = collect(args)

    positions = tag_positions(ads, positions)
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "ads.json"), "w", encoding="utf-8") as f:
        json.dump(ads, f, indent=2, ensure_ascii=False)
    with open(os.path.join(out, "search_positions.json"), "w", encoding="utf-8") as f:
        json.dump(positions, f, indent=2, ensure_ascii=False)
    write_csv(os.path.join(out, "ads.csv"), [{k: v for k, v in a.items() if k != "description"} for a in ads])
    write_csv(os.path.join(out, "search_positions.csv"), positions)
    md = report(ads, positions)
    with open(os.path.join(out, "report.md"), "w", encoding="utf-8") as f:
        f.write(md)
    print(md)
    print(f"\nSaved to {os.path.abspath(out)}", file=sys.stderr)


if __name__ == "__main__":
    main()
