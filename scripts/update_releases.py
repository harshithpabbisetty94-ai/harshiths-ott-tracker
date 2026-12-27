import datetime
import json
import os
import re
import urllib.parse
import urllib.request
from pathlib import Path

DATA_FILE = Path("releases.json")
TMDB_KEY = os.environ.get("TMDB_API_KEY", "").strip()
IMG_BASE = "https://image.tmdb.org/t/p"  # w500 poster, w780 backdrop, w185 cast photo
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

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
        url, headers={"User-Agent": "HarshithsOTTTracker/1.0"}
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_watch_provider(media_type, tmdb_id):
    """Return confirmed Indian subscription OTT platform, or None if not streaming."""
    try:
        providers = tmdb_get(f"/{media_type}/{tmdb_id}/watch/providers")
        in_data = providers.get("results", {}).get("IN", {})
        flatrate = in_data.get("flatrate", [])
        if flatrate:
            return flatrate[0].get("provider_name")
    except Exception:
        pass
    return None


def discover_window(existing_ids, existing_titles, start_date, end_date, label):
    """Discover already-released titles actively streaming on OTT in India."""
    if not TMDB_KEY:
        return []

    discovered = []

    for lang_code, lang_name in LANG_MAP.items():
        # Movies
        try:
            movies = tmdb_get(
                "/discover/movie",
                {
                    "with_original_language": lang_code,
                    "watch_region": "IN",
                    "with_watch_monetization_types": "flatrate",
                    "primary_release_date.gte": start_date,
                    "primary_release_date.lte": end_date,
                    "sort_by": "primary_release_date.desc",
                    "include_adult": "false",
                    "page": 1,
                },
            ).get("results", [])

            for m in movies[:8]:
                title = (m.get("title") or "").strip()
                if not title or title.lower() in existing_titles:
                    continue
                item_id = slugify(title)
                if item_id in existing_ids:
                    continue

                platform = get_watch_provider("movie", m["id"])
                if not platform:
                    continue

                rel_date = m.get("release_date") or end_date
                discovered.append(
                    {
                        "id": item_id,
                        "tmdbId": m["id"],
                        "title": title,
                        "type": "Movie",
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
            print(f"[{label}] Discover OTT movies failed for {lang_name}: {exc}")

        # Web Series / TV
        try:
            shows = tmdb_get(
                "/discover/tv",
                {
                    "with_original_language": lang_code,
                    "watch_region": "IN",
                    "with_watch_monetization_types": "flatrate",
                    "first_air_date.gte": start_date,
                    "first_air_date.lte": end_date,
                    "sort_by": "first_air_date.desc",
                    "include_adult": "false",
                    "page": 1,
                },
            ).get("results", [])

            for s in shows[:5]:
                title = (s.get("name") or "").strip()
                if not title or title.lower() in existing_titles:
                    continue
                item_id = slugify(title)
                if item_id in existing_ids:
                    continue

                platform = get_watch_provider("tv", s["id"])
                if not platform:
                    continue

                rel_date = s.get("first_air_date") or end_date
                discovered.append(
                    {
                        "id": item_id,
                        "tmdbId": s["id"],
                        "title": title,
                        "type": "Web Series",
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
            print(f"[{label}] Discover OTT TV failed for {lang_name}: {exc}")

    print(f"[{label}] Discovered {len(discovered)} verified streaming OTT releases.")
    return discovered


def enrich_with_tmdb(item):
    if not TMDB_KEY:
        return item

    media_type = (
        "tv"
        if item.get("type", "").lower() in ("series", "web series", "tv")
        else "movie"
    )
    title = item.get("title", "")
    year = item.get("releaseDate", "")[:4]

    try:
        tmdb_id = item.get("tmdbId")
        if not tmdb_id:
            search_params = {"query": title, "include_adult": "false"}
            if year.isdigit():
                search_params[
                    "first_air_date_year" if media_type == "tv" else "year"
                ] = year
            results = tmdb_get(f"/search/{media_type}", search_params).get(
                "results", []
            )
            if not results and year.isdigit():
                results = tmdb_get(
                    f"/search/{media_type}",
                    {"query": title, "include_adult": "false"},
                ).get("results", [])
            if not results:
                print(f"No TMDB match found for '{title}'")
                return item
            tmdb_id = results[0]["id"]
            item["tmdbId"] = tmdb_id

        details = tmdb_get(
            f"/{media_type}/{tmdb_id}", {"append_to_response": "credits"}
        )

        if details.get("poster_path"):
            item["poster"] = f"{IMG_BASE}/w500{details['poster_path']}"
        if details.get("backdrop_path"):
            item["backdrop"] = f"{IMG_BASE}/w780{details['backdrop_path']}"
        if details.get("overview"):
            item["synopsis"] = details["overview"].strip()
        if details.get("tagline"):
            item["tagline"] = details["tagline"].strip()
        if details.get("genres"):
            item["genre"] = [g["name"] for g in details["genres"]]
        if details.get("runtime"):
            item["runtime"] = f"{details['runtime']} min"
        elif details.get("number_of_seasons"):
            item["runtime"] = f"{details['number_of_seasons']} Season(s)"

        if not item.get("platform") or item.get("platform") == "OTT":
            provider = get_watch_provider(media_type, tmdb_id)
            if provider:
                item["platform"] = provider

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
        print(f"Enriched '{title}' successfully.")
    except Exception as exc:
        print(f"TMDB enrich skipped for '{title}': {exc}")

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

    # Keep only already-released titles with a confirmed Indian OTT platform
    releases = [
        r
        for r in data.get("releases", [])
        if r.get("releaseDate", "") <= today_iso
        and r.get("platform", "") not in ("", "OTT")
    ]

    existing_ids = {r.get("id", "") for r in releases}
    existing_titles = {r.get("title", "").strip().lower() for r in releases}

    # 1. Daily pass: check specifically for today's IST drops
    releases.extend(
        discover_window(existing_ids, existing_titles, today_iso, today_iso, "daily")
    )

    # 2. Weekly/recent pass: backfill last 30 days of verified OTT releases
    releases.extend(
        discover_window(existing_ids, existing_titles, start_30d, today_iso, "recent")
    )

    # 3. Enrich any missing posters, cast, or synopsis + sync isToday flag
    for i, item in enumerate(releases):
        item["isToday"] = item.get("releaseDate") == today_iso
        needs_enrich = (
            not item.get("poster")
            or not item.get("cast")
            or not item.get("synopsis")
        )
        if needs_enrich:
            releases[i] = enrich_with_tmdb(item)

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
