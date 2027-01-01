"""Metafilm-inspired metadata enrichment helpers for MovieEra."""
import logging
import re

import httpx

from app.config import settings

log = logging.getLogger(__name__)
TMDB = "https://api.themoviedb.org/3"
IMAGE = "https://image.tmdb.org/t/p"


async def enrich_selected_metadata(item):
    """Resolve cross-provider IDs and collect rich movie/TV details."""
    media_type = item.get("media_type") or "movie"
    imdb_id = str(item.get("imdb_id") or item.get("external_id") or "")
    tmdb_id = item.get("tmdb_id")
    if not tmdb_id and item.get("provider") == "TMDB" and str(item.get("id", "")).isdigit():
        tmdb_id = int(item["id"])

    result = {
        "media_type": media_type,
        "imdb_id": imdb_id or None,
        "matched_providers": item.get("matched_providers", [item.get("provider", "TMDB")]),
        "provider_count": item.get("provider_count", 1),
        "synopsis": item.get("overview") or "",
    }

    async with httpx.AsyncClient(timeout=20) as client:
        if not tmdb_id and imdb_id.startswith("tt") and settings.tmdb_api_key:
            try:
                response = await client.get(
                    f"{TMDB}/find/{imdb_id}",
                    params={"api_key": settings.tmdb_api_key, "external_source": "imdb_id"},
                )
                response.raise_for_status()
                payload = response.json()
                candidates = payload.get("movie_results" if media_type == "movie" else "tv_results") or []
                if candidates:
                    tmdb_id = candidates[0].get("id")
            except Exception:
                log.exception("IMDb-to-TMDB ID resolution failed for %s", imdb_id)

        if tmdb_id and settings.tmdb_api_key:
            endpoint = "movie" if media_type == "movie" else "tv"
            append = (
                "credits,external_ids,images,videos,release_dates,keywords"
                if media_type == "movie"
                else "credits,external_ids,images,videos,content_ratings,keywords"
            )
            try:
                response = await client.get(
                    f"{TMDB}/{endpoint}/{tmdb_id}",
                    params={
                        "api_key": settings.tmdb_api_key,
                        "append_to_response": append,
                        "include_image_language": "en,null",
                    },
                )
                response.raise_for_status()
                data = response.json()
                external = data.get("external_ids") or {}
                credits = data.get("credits") or {}
                crew = credits.get("crew") or []
                cast = credits.get("cast") or []
                videos = (data.get("videos") or {}).get("results") or []
                trailer = next(
                    (v for v in videos if v.get("site") == "YouTube" and v.get("type") == "Trailer"),
                    None,
                )
                if not trailer:
                    trailer = next(
                        (v for v in videos if v.get("site") == "YouTube" and v.get("type") == "Teaser"),
                        None,
                    )
                result.update({
                    "tmdb_id": data.get("id"),
                    "imdb_id": external.get("imdb_id") or imdb_id or None,
                    "original_title": data.get("original_title") or data.get("original_name"),
                    "tagline": data.get("tagline") or "",
                    "backdrop_url": IMAGE + "/w1280" + data["backdrop_path"] if data.get("backdrop_path") else "",
                    "poster_url": IMAGE + "/w500" + data["poster_path"] if data.get("poster_path") else "",
                    "genres": [g.get("name") for g in data.get("genres", []) if g.get("name")],
                    "runtime": data.get("runtime") or next(iter(data.get("episode_run_time") or []), None),
                    "status": data.get("status"),
                    "original_language": data.get("original_language"),
                    "production_countries": [c.get("name") for c in data.get("production_countries", []) if c.get("name")],
                    "spoken_languages": [l.get("english_name") or l.get("name") for l in data.get("spoken_languages", [])],
                    "rating": data.get("vote_average"),
                    "vote_count": data.get("vote_count"),
                    "cast": [{
                        "name": p.get("name"),
                        "character": p.get("character"),
                        "profile_url": IMAGE + "/w185" + p["profile_path"] if p.get("profile_path") else "",
                    } for p in cast[:20]],
                    "directors": [p.get("name") for p in crew if p.get("job") == "Director"][:5],
                    "creators": [p.get("name") for p in data.get("created_by", []) if p.get("name")],
                    "trailer_url": "https://www.youtube.com/watch?v=" + trailer["key"] if trailer and trailer.get("key") else "",
                    "seasons": [{
                        "season_number": season.get("season_number"),
                        "name": season.get("name"),
                        "episode_count": season.get("episode_count"),
                        "air_date": season.get("air_date"),
                        "poster_url": IMAGE + "/w500" + season["poster_path"] if season.get("poster_path") else "",
                    } for season in data.get("seasons", []) if season.get("season_number", 0) > 0],
                    "provider": "TMDB",
                })
                if media_type == "movie":
                    result["release_date"] = data.get("release_date")
                else:
                    result["first_air_date"] = data.get("first_air_date")
                    result["number_of_seasons"] = data.get("number_of_seasons")
                    result["number_of_episodes"] = data.get("number_of_episodes")
            except Exception:
                log.exception("TMDB detail enrichment failed for ID %s", tmdb_id)

        resolved_imdb = str(result.get("imdb_id") or imdb_id or "")
        if resolved_imdb.startswith("tt") and settings.omdb_api_key:
            try:
                response = await client.get(
                    "https://www.omdbapi.com/",
                    params={"apikey": settings.omdb_api_key, "i": resolved_imdb, "plot": "full"},
                )
                response.raise_for_status()
                data = response.json()
                if data.get("Response") == "True":
                    ratings = {r.get("Source"): r.get("Value") for r in data.get("Ratings", [])}
                    result.update({
                        "imdb_rating": data.get("imdbRating"),
                        "imdb_votes": data.get("imdbVotes"),
                        "rotten_tomatoes_rating": ratings.get("Rotten Tomatoes"),
                        "metacritic_rating": ratings.get("Metacritic"),
                        "awards": data.get("Awards"),
                        "writer": data.get("Writer"),
                        "runtime_text": data.get("Runtime"),
                    })
                    if not result.get("synopsis") and data.get("Plot") not in (None, "N/A"):
                        result["synopsis"] = data.get("Plot")
            except Exception:
                log.exception("OMDb detail enrichment failed for IMDb ID %s", resolved_imdb)

    result["imdb_id"] = result.get("imdb_id") or None
    result["provider"] = "TMDB" if result.get("tmdb_id") else item.get("provider", "IMDb")
    return result
