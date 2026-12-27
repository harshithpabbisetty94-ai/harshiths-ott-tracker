import datetime
import json
import os
import urllib.parse
import urllib.request
from pathlib import Path

DATA_FILE = Path("releases.json")
TMDB_KEY = os.environ.get("TMDB_API_KEY", "").strip()
IMG_BASE = "https://image.tmdb.org/t/p"  # w500 poster, w780 backdrop, w185 cast photo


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


def enrich_with_tmdb(item):
    if not TMDB_KEY:
        print("Warning: TMDB_API_KEY secret is missing.")
        return item

    media_type = (
        "tv"
        if item.get("type", "").lower() in ("series", "web series", "tv")
        else "movie"
    )
    title = item.get("title", "")
    year = item.get("releaseDate", "")[:4]

    try:
        search_params = {"query": title, "include_adult": "false"}
        if year.isdigit():
            search_params[
                "first_air_date_year" if media_type == "tv" else "year"
            ] = year

        results = tmdb_get(f"/search/{media_type}", search_params).get("results", [])

        # Fallback: retry without year filter if no exact year match
        if not results and year.isdigit():
            results = tmdb_get(
                f"/search/{media_type}", {"query": title, "include_adult": "false"}
            ).get("results", [])

        if not results:
            print(f"No TMDB match found for '{title}'")
            return item

        tmdb_id = results[0]["id"]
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
            json.dumps({"lastUpdated": "", "releases": []}, indent=2),
            encoding="utf-8",
        )

    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    data["lastUpdated"] = datetime.datetime.now(ist).isoformat()

    for i, item in enumerate(data.get("releases", [])):
        needs_enrich = (
            not item.get("poster")
            or not item.get("cast")
            or not item.get("synopsis")
            or item.get("synopsis") == "Verified OTT release."
        )
        if needs_enrich:
            data["releases"][i] = enrich_with_tmdb(item)

    data["releases"].sort(key=lambda r: r.get("releaseDate", ""), reverse=True)
    DATA_FILE.write_text(
        json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(f"Saved {len(data.get('releases', []))} releases to {DATA_FILE}.")


if __name__ == "__main__":
    main()
