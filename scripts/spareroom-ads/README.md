# SpareRoom ad analyser

Standalone tools for comparing your SpareRoom ads with another advertiser's, from public pages only. No app, Supabase or API keys needed.

- `spareroom_scraper.py`: the SpareRoom scraper extracted from `scripts/OGSCRPAPER.py` with the app dependencies removed, plus extra fields for comparison (title and description stats, topics mentioned, photo count, upgrade badges, ad ref, posted/updated and last-active text, video tour). `OGSCRPAPER.py` is unchanged.
- `analyse_ads.py`: scrapes both sides, optionally measures where each side ranks in SpareRoom searches, and writes a report.

## Run

```bash
pip install requests beautifulsoup4

python scripts/spareroom-ads/analyse_ads.py \
  --mine   https://www.spareroom.co.uk/u12345678 \
  --theirs https://www.spareroom.co.uk/u87654321 \
  --search E14 --search "Canary Wharf"
```

- `--mine` / `--theirs`: profile URLs (`/u123...` or `/pro/Name`) or single ad URLs; repeat the flag for several.
- `--search`: a postcode/area or a full SpareRoom search URL. Use the searches your renters would run.
- `--search-pages` (default 5), `--max-pages` (default 10), `--max-ads` (default 60).
- `--from-dir <dir>`: rebuild the report from a previous run without fetching.

Output goes to `spareroom-analysis-YYYYMMDD-HHMM/` (gitignored): `report.md`, `ads.csv`, `ads.json`, `search_positions.csv`.

## Reading the report

Findings are ranked by how likely they are to explain the gap. Search position comes first: SpareRoom orders results mostly by recency of posting/renewal plus paid upgrades, so an ad that sits on page 3 gets few enquiries however good it is. Run it on several days to see how often the other advertiser renews.

Enquiry counts, response rates and what anyone pays SpareRoom are not public. The report shows likely causes; change one thing at a time to confirm.

Requests are spaced 1.5s apart. If SpareRoom serves a captcha, the run stops on that page rather than reporting it as empty.
