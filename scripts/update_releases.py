import datetime
import json
import os
import re
import urllib.parse
import urllib.request
from pathlib import Path

DATA_FILE = Path("releases.json")
TMDB_KEY = os.environ.get("TMDB_API_KEY", "").strip()
IMG_BASE = "https://image.tmdb.org/t/p"
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
APPLE_TV_PROVIDER_ID = "350"  # Apple TV+ subscription in TMDB

LANG_MAP = {
    "te": "Telugu",
    "hi": "Hindi",
    "ml": "Malayalam",
    "ta": "Tamil",
    "en": "English",
}


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def tmdb_get(path, params=None):
    query = {"api_key": TMDB_KEY}
    if params:
        query.update(params)
    url = f"https://api.themoviedb.org/3{path}?{urllib.parse.urlencode(query)}"
    req = urllib.request.Request(
        url, headers={"User-Agent": "HarshithsOTTTracker/2.0"}
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_watch_provider(media_type, tmdb_id):
    """Fetch the live Indian flatrate OTT platform from TMDB."""
    try:
        providers = tmdb_get(f"/{media_type}/{tmdb_id}/watch/providers")
        in_data = providers.get("results", {}).get("IN", {})
        flatrate = in_data.get("flatrate", [])
        if flatrate:
            return flatrate[0].get("provider_name")
    except Exception:
        pass
    return None


def resolve_best_match(title, expected_year):
    """Search BOTH movie and TV on TMDB and pick the closest match by year."""
    candidates = []
    for media_type in ("movie", "tv"):
        try:
            results = tmdb_get(
                f"/search/{media_type}",
                {"query": title, "include_adult": "false"},
            ).get("results", [])
            for r in results[:5]:
                date_str = r.get("release_date") or r.get("first_air_date") or ""
                r_year = int(date_str[:4]) if date_str[:4].isdigit() else 0
                year_diff = abs(r_year - expected_year) if (r_year and expected_year) else 99
                score = (year_diff * 1000) - r.get("popularity", 0)
                candidates.append((score, media_type, r["id"], r_year))
        except Exception:
            continue

    if not candidates:
        return None, None
    candidates.sort(key=lambda x: x[0])
    _, best_type, best_id, _ = candidates[0]
    return best_type, best_id


def discover_window(existing_ids, existing_titles, start_date, end_date, label):
    """Discover already-released titles actively streaming on OTT in India."""
    if not TMDB_KEY:
        return []

    discovered = []
    for lang_code, lang_name in LANG_MAP.items():
        for media_type, type_label, date_key, title_key, limit in (
            ("movie", "Movie", "primary_release_date", "title", 8),
            ("tv", "Web Series", "first_air_date", "name", 5),
        ):
            try:
                results = tmdb_get(
                    f"/discover/{media_type}",
                    {
                        "with_original_language": lang_code,
                        "watch_region": "IN",
                        "with_watch_monetization_types": "flatrate",
                        f"{date_key}.gte": start_date,
                        f"{date_key}.lte": end_date,
                        "sort_by": f"{date_key}.desc",
                        "include_adult": "false",
                        "page": 1,
                    },
                ).get("results", [])

                for r in results[:limit]:
                    title = (r.get(title_key) or "").strip()
                    if not title or title.lower() in existing_titles:
                        continue
                    item_id = slugify(title)
                    if item_id in existing_ids:
                        continue

                    platform = get_watch_provider(media_type, r["id"])
                    if not platform:
                        continue

                    rel_date = r.get("release_date") or r.get("first_air_date") or end_date
                    discovered.append(
                        {
                            "id": item_id,
                            "tmdbId": r["id"],
                            "mediaType": media_type,
                            "title": title,
                            "type": type_label,
                            "originalLanguage": lang_name,
                            "platform": platform,
                            "releaseDate": rel_date,
                            "isToday": rel_date == end_date if label == "daily" else False,
                            "poster": "",
                            "backdrop": "",
                            "synopsis": "",
                            "runtime": "",
                            "cast": [],
                        }
                    )
                    existing_ids.add(item_id)
                    existing_titles.add(title.lower())
            except Exception as exc:
                print(f"[{label}] Discover {media_type} failed for {lang_name}: {exc}")

    print(f"[{label}] Discovered {len(discovered)} verified streaming OTT releases.")
    return discovered


def discover_apple_tv(existing_ids, existing_titles, start_date, end_date):
    """Dedicated pass for Apple TV+ Originals & streaming releases in India."""
    if not TMDB_KEY:
        return []

    discovered = []
    for media_type, type_label, date_key, title_key in (
        ("movie", "Movie", "primary_release_date", "title"),
        ("tv", "Web Series", "first_air_date", "name"),
    ):
        try:
            results = tmdb_get(
                f"/discover/{media_type}",
                {
                    "watch_region": "IN",
                    "with_watch_providers": APPLE_TV_PROVIDER_ID,
                    "with_watch_monetization_types": "flatrate",
                    f"{date_key}.gte": start_date,
                    f"{date_key}.lte": end_date,
                    "sort_by": f"{date_key}.desc",
                    "include_adult": "false",
                    "page": 1,
                },
            ).get("results", [])

            for r in results[:10]:
                title = (r.get(title_key) or "").strip()
                if not title or title.lower() in existing_titles:
                    continue
                item_id = slugify(title)
                if item_id in existing_ids:
                    continue

                rel_date = r.get("release_date") or r.get("first_air_date") or end_date
                lang_code = r.get("original_language", "en")
                discovered.append(
                    {
                        "id": item_id,
                        "tmdbId": r["id"],
                        "mediaType": media_type,
                        "title": title,
                        "type": type_label,
                        "originalLanguage": LANG_MAP.get(lang_code, "English"),
                        "platform": "Apple TV+",
                        "releaseDate": rel_date,
                        "isToday": rel_date == end_date,
                        "poster": "",
                        "backdrop": "",
                        "synopsis": "",
                        "runtime": "",
                        "cast": [],
                    }
                )
                existing_ids.add(item_id)
                existing_titles.add(title.lower())
        except Exception as exc:
            print(f"[apple_tv] Discover {media_type} failed: {exc}")

    print(f"[apple_tv] Discovered {len(discovered)} Apple TV+ releases.")
    return discovered


def enrich_and_verify(item):
    """Verify TMDB match (by year across movie+TV), refresh platform, and enrich metadata."""
    if not TMDB_KEY:
        return item

    title = item.get("title", "")
    rel_date = item.get("releaseDate", "")
    expected_year = int(rel_date[:4]) if rel_date[:4].isdigit() else 0

    media_type = item.get("mediaType")
    tmdb_id = item.get("tmdbId")

    if not tmdb_id or not media_type:
        media_type, tmdb_id = resolve_best_match(title, expected_year)
        if not tmdb_id:
            print(f"No TMDB match found for '{title}'")
            return item
        item["tmdbId"] = tmdb_id
        item["mediaType"] = media_type
        item["type"] = "Web Series" if media_type == "tv" else "Movie"

    try:
        details = tmdb_get(
            f"/{media_type}/{tmdb_id}", {"append_to_response": "credits"}
        )

        # Self-heal if stored match year is off by >2 years
        actual_date = details.get("release_date") or details.get("first_air_date") or ""
        actual_year = int(actual_date[:4]) if actual_date[:4].isdigit() else 0
        if expected_year and actual_year and abs(actual_year - expected_year) > 2:
            new_type, new_id = resolve_best_match(title, expected_year)
            if new_id and (new_id != tmdb_id or new_type != media_type):
                media_type, tmdb_id = new_type, new_id
                item["tmdbId"] = tmdb_id
                item["mediaType"] = media_type
                item["type"] = "Web Series" if media_type == "tv" else "Movie"
                details = tmdb_get(
                    f"/{media_type}/{tmdb_id}", {"append_to_response": "credits"}
                )

        if details.get("poster_path"):
            item["poster"] = f"{IMG_BASE}/w500{details['poster_path']}"
        if details.get("backdrop_path"):
            item["backdrop"] = f"{IMG_BASE}/w780{details['backdrop_path']}"
        if details.get("overview"):
            item["synopsis"] = details["overview"].strip()
        if details.get("genres"):
            item["genre"] = [g["name"] for g in details["genres"]]
        if details.get("runtime"):
            item["runtime"] = f"{details['runtime']} min"
        elif details.get("number_of_seasons"):
            item["runtime"] = f"{details['number_of_seasons']} Season(s)"

        live_provider = get_watch_provider(media_type, tmdb_id)
        if live_provider:
            item["platform"] = live_provider

        cast_raw = details.get("credits", {}).get("cast", [])[:8]
        item["cast"] = [
            {
                "name": c.get("name", ""),
                "character": c.get("character", ""),
                "photo": (
                    f"{IMG_BASE}/w185{c['profile_path']}"
                    if c.get("profile_path")
                    else ""
                ),
            }
            for c in cast_raw
        ]
        print(f"Verified & enriched '{title}' ({item['type']} · {item.get('platform')}).")
    except Exception as exc:
        print(f"TMDB verify skipped for '{title}': {exc}")

    return item


def main():
    if not DATA_FILE.exists():
        DATA_FILE.write_text(
            json.dumps({"lastUpdated": "", "todayDate": "", "releases": []}, indent=2),
            encoding="utf-8",
        )

    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    now_ist = datetime.datetime.now(IST)
    today_ist = now_ist.date()
    today_iso = today_ist.isoformat()
    start_30d = (today_ist - datetime.timedelta(days=30)).isoformat()

    releases = [
        r
        for r in data.get("releases", [])
        if r.get("releaseDate", "") <= today_iso
        and r.get("platform", "") not in ("", "OTT")
    ]

    existing_ids = {r.get("id", "") for r in releases}
    existing_titles = {r.get("title", "").strip().lower() for r in releases}

    # 1. Daily pass: exact IST date
    releases.extend(
        discover_window(existing_ids, existing_titles, today_iso, today_iso, "daily")
    )
    # 2. Recent 30-day rolling pass
    releases.extend(
        discover_window(existing_ids, existing_titles, start_30d, today_iso, "recent")
    )
    # 3. Dedicated Apple TV+ pass
    releases.extend(
        discover_apple_tv(existing_ids, existing_titles, start_30d, today_iso)
    )

    # 4. Verify & enrich every item
    for i, item in enumerate(releases):
        item["isToday"] = item.get("releaseDate") == today_iso
        releases[i] = enrich_and_verify(item)

    releases.sort(key=lambda r: r.get("releaseDate", ""), reverse=True)
    data["lastUpdated"] = now_ist.isoformat()
    data["todayDate"] = today_iso
    data["releases"] = releases

    DATA_FILE.write_text(
        json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    today_count = sum(1 for r in releases if r.get("isToday"))
    print(f"Saved {len(releases)} verified OTT releases ({today_count} for today: {today_iso}).")


if __name__ == "__main__":
    main()
