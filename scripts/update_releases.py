import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DATA_FILE = Path("releases.json")
TMDB_KEY = os.environ.get("TMDB_API_KEY", "").strip()
IMG_BASE = "https://image.tmdb.org/t/p"
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

RETENTION_DAYS = 90
STALE_HOURS_RECENT = 6
STALE_HOURS_OLD = 24
RECENT_WINDOW_DAYS = 14
RETRY_CODES = {429, 500, 502, 503, 504}

LANG_MAP = {
    "te": "Telugu",
    "hi": "Hindi",
    "ml": "Malayalam",
    "ta": "Tamil",
    "en": "English",
}

CANONICAL_ORDER = [
    "Netflix",
    "Prime Video",
    "JioHotstar",
    "ZEE5",
    "Aha",
    "SonyLIV",
    "Apple TV+",
]

# Fallback provider IDs used only if dynamic lookup misses a platform
FALLBACK_PROVIDER_IDS = {
    "JioHotstar": {122, 2336, 220},
    "Apple TV+": {350},
}

# Track API health so total outages fail loudly instead of faking a fresh timestamp
API_STATS = {"ok": 0, "fail": 0}


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


def make_item_id(title, media_type, tmdb_id):
    slug = slugify(title)
    if slug:
        return slug
    return f"{media_type}-{tmdb_id}"


def is_valid_iso_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return False
    try:
        datetime.date.fromisoformat(value)
        return True
    except ValueError:
        return False


def normalize_platform(raw_name):
    """Map TMDB regional/channel/rebrand variants to clean canonical names."""
    if not raw_name:
        return None
    name = " ".join(str(raw_name).strip().lower().split())

    # Ignore pure rent/buy storefronts (keep subscription flatrate services)
    if name in ("amazon video", "google play movies", "youtube", "apple itunes"):
        return None

    if "netflix" in name:
        return "Netflix"
    if "apple tv" in name:
        return "Apple TV+"
    if any(k in name for k in ("jiohotstar", "hotstar", "jiocinema")):
        return "JioHotstar"
    if "sony liv" in name or "sonyliv" in name:
        return "SonyLIV"
    if "zee5" in name or "zee 5" in name:
        return "ZEE5"
    if re.search(r"\baha\b", name):
        return "Aha"
    if "prime video" in name or "amazon prime" in name:
        return "Prime Video"

    # Keep recognizable extra flatrate services cleanly capitalized (skip Amazon Channel wrappers)
    if "amazon channel" in name or "apple tv channel" in name or "with ads" in name:
        return None
    return str(raw_name).strip()


def logo_preference_rank(raw_name, canonical):
    """Lower rank = cleaner primary app logo."""
    low = " ".join((raw_name or "").lower().split())
    canon_low = canonical.lower()
    if low == canon_low:
        return 0
    if canonical == "Prime Video" and low == "amazon prime video":
        return 0
    if canonical == "SonyLIV" and low == "sony liv":
        return 0
    if canonical == "JioHotstar":
        if "jiohotstar" in low:
            return 0
        if "hotstar" in low:
            return 1
        return 2
    if "channel" in low or "with ads" in low or "standard with ads" in low:
        return 9
    return 3


def tmdb_get(path, params=None, retries=3):
    query = dict(params or {})
    headers = {
        "User-Agent": "HarshithsOTTTracker/4.0",
        "Accept": "application/json",
    }
    # Support both TMDB v3 API key and v4 Bearer token
    if TMDB_KEY.startswith("eyJ") and len(TMDB_KEY) > 60:
        headers["Authorization"] = f"Bearer {TMDB_KEY}"
    else:
        query["api_key"] = TMDB_KEY

    qs = urllib.parse.urlencode(query)
    url = f"https://api.themoviedb.org/3{path}?{qs}" if qs else f"https://api.themoviedb.org/3{path}"

    last_exc = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                API_STATS["ok"] += 1
                return data
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code in RETRY_CODES and attempt < retries - 1:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                wait = float(retry_after) if (retry_after and retry_after.isdigit()) else (1.5 * (2 ** attempt))
                time.sleep(min(wait, 15.0))
                continue
            API_STATS["fail"] += 1
            raise
        except (urllib.error.URLError, TimeoutError) as exc:
            last_exc = exc
            if attempt < retries - 1:
                time.sleep(1.5 * (2 ** attempt))
                continue
            API_STATS["fail"] += 1
            raise
    raise last_exc


def fetch_in_providers():
    """Dynamically resolve Indian OTT provider IDs and official TMDB logo URLs."""
    platform_ids = {p: set(FALLBACK_PROVIDER_IDS.get(p, set())) for p in CANONICAL_ORDER}
    best_logo_meta = {}  # canonical -> (rank, url)

    for endpoint in ("/watch/providers/movie", "/watch/providers/tv"):
        try:
            results = tmdb_get(endpoint, {"watch_region": "IN"}).get("results", [])
        except Exception as exc:
            print(f"[providers] Failed {endpoint}: {exc}")
            continue

        for entry in results:
            raw_name = entry.get("provider_name") or ""
            pid = entry.get("provider_id")
            logo_path = entry.get("logo_path") or ""
            canonical = normalize_platform(raw_name)
            if not canonical or pid is None:
                continue

            if canonical in platform_ids:
                platform_ids[canonical].add(int(pid))

            if logo_path:
                rank = logo_preference_rank(raw_name, canonical)
                prev = best_logo_meta.get(canonical)
                logo_url = f"{IMG_BASE}/w300{logo_path}"
                if prev is None or rank < prev[0]:
                    best_logo_meta[canonical] = (rank, logo_url)

    platform_logos = {k: v[1] for k, v in best_logo_meta.items()}
    print(f"[providers] Resolved {len(platform_logos)} official Indian OTT logos.")
    return platform_ids, platform_logos


def extract_in_flatrate_info(providers_payload):
    """Return (normalized_platforms_list, watch_link) from IN flatrate."""
    in_data = (providers_payload or {}).get("results", {}).get("IN", {})
    watch_link = (in_data.get("link") or "").strip()
    flatrate = in_data.get("flatrate") or []

    found = []
    seen = set()
    for p in flatrate:
        canon = normalize_platform(p.get("provider_name"))
        if canon and canon not in seen:
            found.append(canon)
            seen.add(canon)

    # Sort canonical platforms first in consistent order, then any extras
    order_idx = {name: i for i, name in enumerate(CANONICAL_ORDER)}
    found.sort(key=lambda name: (order_idx.get(name, 99), name.lower()))
    return found, watch_link


def extract_digital_date(release_dates_payload, original_language, today_iso):
    """Prefer IN digital release date (type 4); fallback to global digital for English."""
    results = (release_dates_payload or {}).get("results") or []
    in_dates = []
    global_dates = []

    for country in results:
        cc = (country.get("iso_3166_1") or "").upper()
        for rd in country.get("release_dates") or []:
            if rd.get("type") != 4:
                continue
            d_str = (rd.get("release_date") or "")[:10]
            if not is_valid_iso_date(d_str) or d_str > today_iso:
                continue
            if cc == "IN":
                in_dates.append(d_str)
            else:
                global_dates.append(d_str)

    if in_dates:
        return min(in_dates), "digital_in"
    if original_language == "en" and global_dates:
        return min(global_dates), "digital_global"
    return None, None


def extract_trailer_url(videos_payload, orig_lang_code):
    """Pick the best official YouTube trailer (fallback to teaser)."""
    videos = (videos_payload or {}).get("results") or []
    yt = [v for v in videos if v.get("site") == "YouTube" and v.get("key")]
    if not yt:
        return ""

    def rank(v):
        vtype = (v.get("type") or "").lower()
        is_trailer = 0 if vtype == "trailer" else (1 if vtype == "teaser" else 2)
        is_official = 0 if v.get("official") else 1
        lang_match = 0 if v.get("iso_639_1") in (orig_lang_code, "en") else 1
        return (is_trailer, is_official, lang_match)

    yt.sort(key=rank)
    best = yt[0]
    if (best.get("type") or "").lower() not in ("trailer", "teaser"):
        return ""
    return f"https://www.youtube.com/watch?v={best['key']}"


def merge_candidate(by_key, used_ids, media_type, row, platform_hint, today_iso, has_prior_catalog):
    """Insert or merge a discovered candidate keyed strictly by (mediaType, tmdbId)."""
    tmdb_id = row.get("id")
    if not tmdb_id:
        return False

    orig_lang = row.get("original_language") or ""
    if orig_lang not in LANG_MAP:
        return False

    title = (row.get("title") or row.get("name") or "").strip()
    if not title:
        return False

    rel_date = (row.get("release_date") or row.get("first_air_date") or "")[:10]
    if not is_valid_iso_date(rel_date) or rel_date > today_iso:
        return False

    key = (media_type, int(tmdb_id))
    if key in by_key:
        existing = by_key[key]
        if platform_hint:
            plats = existing.get("platforms") or ([existing["platform"]] if existing.get("platform") else [])
            if platform_hint not in plats:
                plats.append(platform_hint)
                order_idx = {name: i for i, name in enumerate(CANONICAL_ORDER)}
                plats.sort(key=lambda name: (order_idx.get(name, 99), name.lower()))
                existing["platforms"] = plats
                existing["platform"] = plats[0]
        return False

    base_id = make_item_id(title, media_type, tmdb_id)
    item_id = base_id if base_id not in used_ids else f"{base_id}-{media_type}-{tmdb_id}"
    used_ids.add(item_id)

    # Track when an older theatrical movie first appears on Indian OTT after day-1 bootstrap
    first_seen = None
    if has_prior_catalog and media_type == "movie":
        try:
            age_days = (datetime.date.fromisoformat(today_iso) - datetime.date.fromisoformat(rel_date)).days
            if age_days > RECENT_WINDOW_DAYS:
                first_seen = today_iso
        except ValueError:
            pass

    item = {
        "id": item_id,
        "tmdbId": int(tmdb_id),
        "mediaType": media_type,
        "title": title,
        "type": "Web Series" if media_type == "tv" else "Movie",
        "originalLanguage": LANG_MAP[orig_lang],
        "platform": platform_hint or "",
        "platforms": [platform_hint] if platform_hint else [],
        "releaseDate": rel_date,
        "ottDate": first_seen or rel_date,
        "isToday": (first_seen or rel_date) == today_iso,
        "poster": f"{IMG_BASE}/w500{row['poster_path']}" if row.get("poster_path") else "",
        "backdrop": f"{IMG_BASE}/w780{row['backdrop_path']}" if row.get("backdrop_path") else "",
        "synopsis": (row.get("overview") or "").strip(),
        "rating": round(float(row["vote_average"]), 1) if (row.get("vote_count") or 0) > 0 and row.get("vote_average") else None,
        "voteCount": int(row.get("vote_count") or 0),
        "genre": [],
        "runtime": "",
        "trailerUrl": "",
        "watchLink": "",
        "cast": [],
        "source": "discover",
    }
    if first_seen:
        item["firstSeenOnOtt"] = first_seen

    by_key[key] = item
    return True


def discover_all(by_key, used_ids, platform_ids, today_ist, has_prior_catalog):
    """Run digital-movie, per-platform movie, TV premiere, and returning-TV passes."""
    today_iso = today_ist.isoformat()
    start_30d = (today_ist - datetime.timedelta(days=30)).isoformat()
    start_60d = (today_ist - datetime.timedelta(days=60)).isoformat()
    start_90d = (today_ist - datetime.timedelta(days=90)).isoformat()

    added = 0

    # 1. Movies with explicit India digital release dates (type 4) across each target language
    for lang_code in LANG_MAP:
        for page in (1, 2):
            try:
                data = tmdb_get(
                    "/discover/movie",
                    {
                        "region": "IN",
                        "with_release_type": "4",
                        "release_date.gte": start_60d,
                        "release_date.lte": today_iso,
                        "watch_region": "IN",
                        "with_watch_monetization_types": "flatrate",
                        "with_original_language": lang_code,
                        "sort_by": "release_date.desc",
                        "include_adult": "false",
                        "page": page,
                    },
                )
                for row in data.get("results") or []:
                    if merge_candidate(by_key, used_ids, "movie", row, None, today_iso, has_prior_catalog):
                        added += 1
                if page >= int(data.get("total_pages") or 1):
                    break
            except Exception as exc:
                print(f"[digital_movie:{lang_code}:p{page}] {exc}")
                break

    # 2. Dedicated per-platform passes so NO platform gets crowded out
    for plat_name in CANONICAL_ORDER:
        pids = sorted(platform_ids.get(plat_name) or set())
        if not pids:
            continue
        pid_expr = "|".join(str(x) for x in pids)

        # 2a. Movies on this platform (90-day theatrical lookback to catch 4-8 wk OTT windows)
        plat_movie_added = 0
        for page in (1, 2):
            try:
                data = tmdb_get(
                    "/discover/movie",
                    {
                        "watch_region": "IN",
                        "with_watch_providers": pid_expr,
                        "with_watch_monetization_types": "flatrate",
                        "primary_release_date.gte": start_90d,
                        "primary_release_date.lte": today_iso,
                        "sort_by": "primary_release_date.desc",
                        "include_adult": "false",
                        "page": page,
                    },
                )
                for row in data.get("results") or []:
                    if merge_candidate(by_key, used_ids, "movie", row, plat_name, today_iso, has_prior_catalog):
                        plat_movie_added += 1
                        added += 1
                if page >= int(data.get("total_pages") or 1):
                    break
            except Exception as exc:
                print(f"[{plat_name}:movie:p{page}] {exc}")
                break

        # 2b. Brand-new Web Series / TV premieres (60-day lookback)
        plat_tv_added = 0
        for page in (1, 2):
            try:
                data = tmdb_get(
                    "/discover/tv",
                    {
                        "watch_region": "IN",
                        "with_watch_providers": pid_expr,
                        "with_watch_monetization_types": "flatrate",
                        "first_air_date.gte": start_60d,
                        "first_air_date.lte": today_iso,
                        "sort_by": "first_air_date.desc",
                        "include_adult": "false",
                        "page": page,
                    },
                )
                for row in data.get("results") or []:
                    if merge_candidate(by_key, used_ids, "tv", row, plat_name, today_iso, has_prior_catalog):
                        plat_tv_added += 1
                        added += 1
                if page >= int(data.get("total_pages") or 1):
                    break
            except Exception as exc:
                print(f"[{plat_name}:tv_new:p{page}] {exc}")
                break

        # 2c. Returning Seasons / active TV drops (30-day lookback, sorted by popularity)
        try:
            data = tmdb_get(
                "/discover/tv",
                {
                    "watch_region": "IN",
                    "with_watch_providers": pid_expr,
                    "with_watch_monetization_types": "flatrate",
                    "air_date.gte": start_30d,
                    "air_date.lte": today_iso,
                    "timezone": "Asia/Kolkata",
                    "sort_by": "popularity.desc",
                    "include_adult": "false",
                    "page": 1,
                },
            )
            kept = 0
            for row in data.get("results") or []:
                if kept >= 12:
                    break
                if (row.get("original_language") or "") not in LANG_MAP:
                    continue
                kept += 1
                if merge_candidate(by_key, used_ids, "tv", row, plat_name, today_iso, has_prior_catalog):
                    plat_tv_added += 1
                    added += 1
        except Exception as exc:
            print(f"[{plat_name}:tv_returning] {exc}")

        print(f"[{plat_name}] +{plat_movie_added} movie(s), +{plat_tv_added} series")

    print(f"[discover] Added {added} new unique OTT candidates.")


def resolve_best_match(title, expected_year):
    """Search BOTH movie and TV on TMDB and pick the closest match by year."""
    candidates = []
    for media_type in ("movie", "tv"):
        try:
            results = tmdb_get(
                f"/search/{media_type}",
                {"query": title, "include_adult": "false"},
            ).get("results") or []
            for r in results[:5]:
                date_str = r.get("release_date") or r.get("first_air_date") or ""
                r_year = int(date_str[:4]) if date_str[:4].isdigit() else 0
                year_diff = abs(r_year - expected_year) if (r_year and expected_year) else 99
                score = (year_diff * 1000) - float(r.get("popularity") or 0)
                candidates.append((score, media_type, int(r["id"])))
        except Exception:
            continue

    if not candidates:
        return None, None
    candidates.sort(key=lambda x: x[0])
    _, best_type, best_id = candidates[0]
    return best_type, best_id


def clear_enriched_fields(item):
    item["poster"] = ""
    item["backdrop"] = ""
    item["synopsis"] = ""
    item["tagline"] = ""
    item["genre"] = []
    item["runtime"] = ""
    item["rating"] = None
    item["voteCount"] = 0
    item["trailerUrl"] = ""
    item["watchLink"] = ""
    item["cast"] = []
    item.pop("isNewSeason", None)
    item.pop("seasonNumber", None)


def needs_enrichment(item, now_ist, today_ist):
    required_keys = ("poster", "synopsis", "cast", "platforms", "genre", "rating", "trailerUrl", "watchLink")
    if any(k not in item for k in required_keys):
        return True
    if not item.get("platforms") or not item.get("platform"):
        return True
    if not item.get("tmdbId") or not item.get("mediaType"):
        return True
    last_verified_str = item.get("lastVerified") or ""
    if not last_verified_str:
        return True
    try:
        lv = datetime.datetime.fromisoformat(last_verified_str)
        age_hours = (now_ist - lv).total_seconds() / 3600.0
    except ValueError:
        return True

    eff_date = item.get("ottDate") or item.get("releaseDate") or ""
    is_recent = False
    if is_valid_iso_date(eff_date):
        is_recent = (today_ist - datetime.date.fromisoformat(eff_date)).days <= RECENT_WINDOW_DAYS
    return age_hours >= (STALE_HOURS_RECENT if is_recent else STALE_HOURS_OLD)


def enrich_item(item, now_ist, today_iso, platform_logos):
    """Single-call TMDB enrichment with credits, IN watch/providers, videos & release dates."""
    title = item.get("title", "")
    rel_date = item.get("releaseDate", "")
    expected_year = int(rel_date[:4]) if rel_date[:4].isdigit() else 0

    media_type = item.get("mediaType")
    if not media_type:
        media_type = "tv" if (item.get("type") or "").lower() in ("series", "web series", "tv") else "movie"
    tmdb_id = item.get("tmdbId")

    if not tmdb_id:
        media_type, tmdb_id = resolve_best_match(title, expected_year)
        if not tmdb_id:
            print(f"[enrich] No TMDB match for '{title}'")
            return item
        clear_enriched_fields(item)
        item["tmdbId"] = tmdb_id
        item["mediaType"] = media_type
        item["type"] = "Web Series" if media_type == "tv" else "Movie"

    append_parts = "credits,watch/providers,videos,release_dates" if media_type == "movie" else "credits,watch/providers,videos"

    try:
        details = tmdb_get(f"/{media_type}/{tmdb_id}", {"append_to_response": append_parts})

        # Self-heal non-discovered/manual items only if stored match year is wildly off (>2 years)
        actual_date = (details.get("release_date") or details.get("first_air_date") or "")[:10]
        actual_year = int(actual_date[:4]) if actual_date[:4].isdigit() else 0
        if item.get("source") != "discover" and expected_year and actual_year and abs(actual_year - expected_year) > 2:
            new_type, new_id = resolve_best_match(title, expected_year)
            if new_id and (new_id != tmdb_id or new_type != media_type):
                clear_enriched_fields(item)
                media_type, tmdb_id = new_type, new_id
                item["tmdbId"] = tmdb_id
                item["mediaType"] = media_type
                item["type"] = "Web Series" if media_type == "tv" else "Movie"
                append_parts = "credits,watch/providers,videos,release_dates" if media_type == "movie" else "credits,watch/providers,videos"
                details = tmdb_get(f"/{media_type}/{tmdb_id}", {"append_to_response": append_parts})
                actual_date = (details.get("release_date") or details.get("first_air_date") or "")[:10]

        orig_lang = details.get("original_language") or ""
        if orig_lang in LANG_MAP:
            item["originalLanguage"] = LANG_MAP[orig_lang]

        item["poster"] = f"{IMG_BASE}/w500{details['poster_path']}" if details.get("poster_path") else ""
        item["backdrop"] = f"{IMG_BASE}/w780{details['backdrop_path']}" if details.get("backdrop_path") else ""
        item["synopsis"] = (details.get("overview") or "").strip()
        item["tagline"] = (details.get("tagline") or "").strip()
        item["genre"] = [g["name"] for g in (details.get("genres") or []) if g.get("name")]

        vote_count = int(details.get("vote_count") or 0)
        vote_avg = details.get("vote_average")
        item["rating"] = round(float(vote_avg), 1) if (vote_count > 0 and vote_avg) else None
        item["voteCount"] = vote_count

        if media_type == "movie":
            item["runtime"] = f"{details['runtime']} min" if details.get("runtime") else ""
            if is_valid_iso_date(actual_date):
                item["releaseDate"] = actual_date
            dig_date, dig_src = extract_digital_date(details.get("release_dates"), orig_lang, today_iso)
            if dig_date:
                item["ottDate"] = dig_date
                item["ottDateSource"] = dig_src
            else:
                item["ottDate"] = item.get("firstSeenOnOtt") or item.get("releaseDate") or actual_date
        else:
            seasons = details.get("number_of_seasons")
            if seasons:
                item["runtime"] = f"{seasons} Season{'s' if seasons != 1 else ''}"
            last_ep = details.get("last_episode_to_air") or {}
            season_num = last_ep.get("season_number") or 0
            last_air = (last_ep.get("air_date") or details.get("last_air_date") or "")[:10]
            if season_num > 1 and is_valid_iso_date(last_air) and last_air <= today_iso:
                item["isNewSeason"] = True
                item["seasonNumber"] = int(season_num)
                item["ottDate"] = last_air
            else:
                item["isNewSeason"] = False
                item.pop("seasonNumber", None)
                item["ottDate"] = actual_date if is_valid_iso_date(actual_date) else item.get("releaseDate", "")
            if is_valid_iso_date(actual_date):
                item["releaseDate"] = actual_date

        # Refresh all Indian flatrate platforms & logo registry
        prov_payload = details.get("watch/providers") or {}
        live_plats, watch_link = extract_in_flatrate_info(prov_payload)
        if live_plats:
            item["platforms"] = live_plats
            item["platform"] = live_plats[0]
        elif not item.get("platforms") and item.get("platform"):
            norm = normalize_platform(item["platform"])
            if norm:
                item["platforms"] = [norm]
                item["platform"] = norm

        # Capture logo for any newly discovered extra platform
        for p in (prov_payload.get("results", {}).get("IN", {}).get("flatrate") or []):
            canon = normalize_platform(p.get("provider_name"))
            lpath = p.get("logo_path")
            if canon and lpath and canon not in platform_logos:
                platform_logos[canon] = f"{IMG_BASE}/w300{lpath}"

        item["watchLink"] = watch_link
        item["trailerUrl"] = extract_trailer_url(details.get("videos"), orig_lang)

        cast_raw = (details.get("credits") or {}).get("cast") or []
        item["cast"] = [
            {
                "name": c.get("name", ""),
                "character": c.get("character", ""),
                "photo": f"{IMG_BASE}/w185{c['profile_path']}" if c.get("profile_path") else "",
            }
            for c in cast_raw[:10]
            if c.get("name")
        ]

        # Track non-target language flag so we can filter out out-of-scope entries added by mistake
        item["_origLangCode"] = orig_lang
        item["lastVerified"] = now_ist.isoformat()
        print(f"[enrich] '{title}' ({item['type']} · {', '.join(item.get('platforms') or [])} · OTT {item.get('ottDate')})")
    except Exception as exc:
        print(f"[enrich] Skipped '{title}': {exc}")

    return item


def main():
    if not TMDB_KEY:
        print("ERROR: TMDB_API_KEY environment variable is missing.", file=sys.stderr)
        sys.exit(1)

    now_ist = datetime.datetime.now(IST)
    today_ist = now_ist.date()
    today_iso = today_ist.isoformat()
    cutoff_iso = (today_ist - datetime.timedelta(days=RETENTION_DAYS)).isoformat()

    existing_data = {"lastUpdated": "", "todayDate": "", "platformLogos": {}, "releases": []}
    if DATA_FILE.exists():
        try:
            existing_data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            print(f"WARN: Existing {DATA_FILE} unreadable ({exc}), starting clean.")

    raw_existing = existing_data.get("releases") or []
    has_prior_catalog = bool(existing_data.get("lastUpdated")) and len(raw_existing) > 0

    platform_logos = dict(existing_data.get("platformLogos") or {})
    platform_ids, live_logos = fetch_in_providers()
    platform_logos.update(live_logos)

    by_key = {}
    unkeyed = []
    used_ids = set()

    for r in raw_existing:
        eff = (r.get("ottDate") or r.get("releaseDate") or "")[:10]
        if not is_valid_iso_date(eff) or eff > today_iso or eff < cutoff_iso:
            continue

        # Normalize legacy single-platform field into platforms[]
        raw_plats = r.get("platforms") or ([r["platform"]] if r.get("platform") else [])
        norm_plats = []
        for rp in raw_plats:
            np = normalize_platform(rp)
            if np and np not in norm_plats:
                norm_plats.append(np)
        if not norm_plats:
            continue

        r["platforms"] = norm_plats
        r["platform"] = norm_plats[0]
        r.setdefault("ottDate", eff)

        item_id = (r.get("id") or "").strip()
        if item_id:
            used_ids.add(item_id)

        if r.get("tmdbId") and r.get("mediaType"):
            key = (r["mediaType"], int(r["tmdbId"]))
            by_key[key] = r
        else:
            unkeyed.append(r)

    # Discover fresh OTT releases across digital-IN dates + all 7 platforms
    discover_all(by_key, used_ids, platform_ids, today_ist, has_prior_catalog)

    # Fail safely without overwriting releases.json if TMDB could not be reached at all
    if API_STATS["ok"] == 0:
        print("ERROR: All TMDB requests failed; keeping existing releases.json untouched.", file=sys.stderr)
        sys.exit(1)

    # Enrich unkeyed items first, then promote into by_key
    for item in unkeyed:
        enriched = enrich_item(item, now_ist, today_iso, platform_logos)
        if enriched.get("tmdbId") and enriched.get("mediaType"):
            key = (enriched["mediaType"], int(enriched["tmdbId"]))
            if key not in by_key:
                if not enriched.get("id"):
                    enriched["id"] = make_item_id(enriched.get("title", ""), key[0], key[1])
                by_key[key] = enriched
        else:
            # Keep unresolved manual item only if it has a valid platform and date
            if enriched.get("platform") and is_valid_iso_date(enriched.get("releaseDate", "")):
                by_key[("manual", enriched.get("id") or enriched.get("title"))] = enriched

    # Enrich new or stale keyed items
    enriched_count = 0
    for key, item in list(by_key.items()):
        if key[0] == "manual":
            continue
        if needs_enrichment(item, now_ist, today_ist):
            by_key[key] = enrich_item(item, now_ist, today_iso, platform_logos)
            enriched_count += 1

    # Final filter, prune, isToday sync, and clean internal fields
    final_releases = []
    for item in by_key.values():
        orig_code = item.pop("_origLangCode", None)
        if orig_code and orig_code not in LANG_MAP and item.get("source") == "discover":
            continue

        eff_date = (item.get("ottDate") or item.get("releaseDate") or "")[:10]
        if not is_valid_iso_date(eff_date) or eff_date > today_iso or eff_date < cutoff_iso:
            continue
        if not item.get("platforms"):
            continue

        item["ottDate"] = eff_date
        item["isToday"] = eff_date == today_iso
        if not item.get("id"):
            item["id"] = make_item_id(item.get("title", ""), item.get("mediaType", "movie"), item.get("tmdbId", 0))
        final_releases.append(item)

    # Deduplicate any accidental id collisions
    seen_final_ids = set()
    for item in final_releases:
        if item["id"] in seen_final_ids:
            item["id"] = f"{item['id']}-{item.get('mediaType', 'x')}-{item.get('tmdbId', 0)}"
        seen_final_ids.add(item["id"])

    final_releases.sort(
        key=lambda r: (r.get("ottDate") or r.get("releaseDate") or "", float(r.get("rating") or 0), r.get("title") or ""),
        reverse=True,
    )

    out_data = {
        "lastUpdated": now_ist.isoformat(),
        "todayDate": today_iso,
        "platformLogos": platform_logos,
        "releases": final_releases,
    }

    tmp_file = DATA_FILE.with_suffix(".json.tmp")
    tmp_file.write_text(json.dumps(out_data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp_file.replace(DATA_FILE)

    today_count = sum(1 for r in final_releases if r.get("isToday"))
    print(
        f"Saved {len(final_releases)} verified OTT releases "
        f"({today_count} today: {today_iso}, {enriched_count} refreshed, "
        f"{API_STATS['ok']} OK / {API_STATS['fail']} err)."
    )


if __name__ == "__main__":
    main()
