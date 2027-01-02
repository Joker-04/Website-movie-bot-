import logging
import re
from difflib import SequenceMatcher
from datetime import datetime, timezone
from uuid import uuid4
import asyncio
from types import SimpleNamespace

import httpx
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, WebAppInfo
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters

from app.config import settings
from app.database import titles, index_state, index_reviews
from bot.metadata_enrichment import enrich_selected_metadata
from bot.text_cleaner import clean_caption

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)
TMDB = "https://api.themoviedb.org/3"
IMAGE = "https://image.tmdb.org/t/p/w500"


def is_admin(uid):
    return bool(settings.admin_ids) and uid in settings.admin_ids


async def start(update, context):
    msg = update.effective_message
    if not msg:
        return
    rows = [[InlineKeyboardButton("Browse MovieEra", web_app=WebAppInfo(url=settings.mini_app_url))]] if settings.mini_app_url else []
    await msg.reply_text(
        "MovieEra is online.\nSend a movie or episode file here to index it (admin only).",
        reply_markup=InlineKeyboardMarkup(rows) if rows else None,
    )


async def help_command(update, context):
    if update.effective_message:
        await update.effective_message.reply_text(
            "Send a video/document to upload. I'll search TMDB first, then IMDb, TVmaze and OMDb for titles and posters.\n"
            "/stats - catalogue statistics\n/cancel - cancel pending upload\n"
            "/index - show indexing instructions\n/index_status - show new-post indexing totals\n"
            "/index_review - list uncertain matches\n"
            "/clean_status - show caption-cleaning settings\n"
            "/clean_preview - reply to a caption to preview cleaning\n"
            "For TV episodes, confirm the series, then season and episode."
        )


async def clean_status(update, context):
    msg, user = update.effective_message, update.effective_user
    if not msg or not user:
        return
    if not is_admin(user.id):
        return await msg.reply_text("Not authorized.")
    await msg.reply_text(
        "MovieEra caption cleaning is " + ("ON" if settings.text_clean_enabled else "OFF") + "\n"
        f"Remove links: {'ON' if settings.text_remove_urls else 'OFF'}\n"
        f"Remove @usernames: {'ON' if settings.text_remove_usernames else 'OFF'}\n"
        f"Remove emojis: {'ON' if settings.text_remove_emojis else 'OFF'}\n"
        f"Custom blocked words: {len(settings.text_remove_words)}\n"
        f"Replacement rules: {len(settings.text_replace_rules)}\n"
        "Settings are controlled by Koyeb environment variables."
    )


async def clean_preview(update, context):
    msg, user = update.effective_message, update.effective_user
    if not msg or not user:
        return
    if not is_admin(user.id):
        return await msg.reply_text("Not authorized.")
    target = msg.reply_to_message
    if not target:
        return await msg.reply_text("Reply to a message containing a caption or text with /clean_preview.")
    original = target.caption or target.text or ""
    if not original:
        return await msg.reply_text("The replied message has no caption or text.")
    cleaned = clean_caption(original)
    await msg.reply_text("CLEANED CAPTION PREVIEW\n\n" + (cleaned or "[Caption will be empty]")[:3900])


async def stats(update, context):
    msg, user = update.effective_message, update.effective_user
    if not msg or not user:
        return
    if not is_admin(user.id):
        return await msg.reply_text("Not authorized.")
    count = await titles.count_documents({"active": {"$ne": False}})
    await msg.reply_text(f"Active catalogue entries: {count}")


async def cancel(update, context):
    if not update.effective_message or not update.effective_user:
        return
    if not is_admin(update.effective_user.id):
        return await update.effective_message.reply_text("Not authorized.")
    for key in ("pending_media", "tmdb_matches", "awaiting_episode"):
        context.user_data.pop(key, None)
    await update.effective_message.reply_text("Pending indexing cancelled. The copied storage message remains in the channel.")


def guess_quality(name):
    match = re.search(r"(2160p|4k|1080p|720p|480p|360p)", name, re.I)
    return match.group(1).upper() if match and match.group(1).lower() == "4k" else (match.group(1) if match else "Original")


def guess_episode(name):
    m = re.search(r"(?:S(\d{1,2})\s*E(\d{1,3})|Season[ ._-]*(\d{1,2})[ ._-]*Episode[ ._-]*(\d{1,3}))", name, re.I)
    if m:
        return int(m.group(1) or m.group(3)), int(m.group(2) or m.group(4))
    season_only = re.search(r"(?:\bS(\d{1,2})\b|\bSeason[ ._-]*(\d{1,2})\b)", name, re.I)
    return (int(season_only.group(1) or season_only.group(2)), None) if season_only else (None, None)


def clean_filename_for_tmdb(filename):
    """Extract a searchable title and year from noisy Telegram media filenames.

    Underscores are separators, not word characters: normalize them before
    applying word-boundary filters so tags like _1080p_ are always removed.
    """
    name = str(filename or "").strip()

    # Remove a leading Telegram/uploader handle and begin at the next segment.
    # Examples: @channel_Akhanda_2021_1080p.mkv -> Akhanda ...
    #           @channel.Akhanda.2021.1080p.mkv -> Akhanda ...
    name = re.sub(r"^\s*@[^\s_.-]+(?:[_.-]+|\s+)", "", name)

    # Remove known leading uploader labels.
    name = re.sub(
        r"^\s*(?:Clipmate\s*Movies|ClipmateMovies|Clipmate|Movies4u|Movies\s*Hub)\s*[-_.:|]*\s*",
        "",
        name,
        flags=re.I,
    )

    # Drop extension, then turn filename separators into spaces BEFORE filtering.
    name = re.sub(r"\.(?:mkv|mp4|avi|mov|m4v|webm|mpeg|mpg|ts|wmv|flv)$", "", name, flags=re.I)
    name = re.sub(r"[_ .]+", " ", name)
    name = re.sub(r"[|+•,:;]+", " ", name)
    name = re.sub(r"\s+", " ", name).strip()

    # Keep the year separately for provider-side filtering.
    year_match = re.search(r"(?<!\d)(?:19\d{2}|20\d{2})(?!\d)", name)
    year = year_match.group(0) if year_match else None

    # Remove season / episode identifiers, but not ordinary title words.
    name = re.sub(r"\bS\s*\d{1,2}\s*E\s*\d{1,3}\b", " ", name, flags=re.I)
    name = re.sub(r"\bSeason\s*\d{1,2}(?:\s*Episode\s*\d{1,3})?\b", " ", name, flags=re.I)
    name = re.sub(r"\b\d{1,2}\s*x\s*\d{1,3}\b", " ", name, flags=re.I)

    # Remove bracketed release notes and common resolution/source/codec/audio tags.
    name = re.sub(r"\[[^]]*\]|\([^)]*\)|\{[^}]*\}", " ", name)
    tags = (
        r"2160p|1080p|720p|576p|540p|480p|360p|240p|4k|8k|"
        r"uhd|fhd|hd|sd|"
        r"x264|x265|h264|h265|hevc|av1|10bit|8bit|"
        r"hdrip|webrip|web\s*dl|bluray|blu\s*ray|brrip|dvdrip|"
        r"aac|dts|ddp?\d?(?:\.\d)?|ac3|esubs?|subs?|"
        r"proper|repack|rerip|limited|extended|hq|hdtc|hdcam|hdcamrip|camrip|tc|ts|"
        r"bollywood|hollywood|hindi|english|tamil|telugu|malayalam|kannada|"
        r"dual\s*audio|multi\s*audio|dubbed|dub|org|original|"
        r"movie|film|web\s*series|series|season|episode|"
        r"nf|amzn|dsnp|amazon|netflix|"
        r"combined|chtv|hdtv|pdtv|ds4k|web\s*telecast|telecast|rip|dd"
    )
    name = re.sub(rf"\b(?:{tags})\b", " ", name, flags=re.I)

    # Remove the release year and remaining standalone release numbers.
    if year:
        name = re.sub(rf"(?<!\d){re.escape(year)}(?!\d)", " ", name)
    name = re.sub(r"\b\d+\b", " ", name)
    name = re.sub(r"[^A-Za-z0-9]+", " ", name)
    name = re.sub(r"\s+", " ", name).strip()
    return name, year


def extract_clean_search_title(filename, caption=""):
    """Clean filename and caption before extracting the metadata search query."""
    cleaned_filename = clean_caption(str(filename or ""))
    query, year = clean_filename_for_tmdb(cleaned_filename)

    # A generic Telegram fallback filename is not a useful title; try the caption.
    generic = not query or re.fullmatch(r"(?:telegram file|file|video)\\s*\\d*", query, re.I)
    if generic and caption:
        cleaned_caption = clean_caption(caption)
        caption_query, caption_year = clean_filename_for_tmdb(cleaned_caption)
        if caption_query:
            return caption_query, caption_year or year
    return query, year

async def tmdb_search(query, year=None):
    if not settings.tmdb_api_key:
        raise RuntimeError("TMDB_API_KEY is not configured in Koyeb.")
    if not query:
        return []
    async with httpx.AsyncClient(timeout=25) as client:
        requests = [
            ("multi", {"query": query, "include_adult": "false"}),
            ("movie", {"query": query, "include_adult": "false", **({"year": year} if year else {})}),
            ("tv", {"query": query, "include_adult": "false", **({"first_air_date_year": year} if year else {})}),
        ]
        combined, seen = [], set()
        for endpoint, params in requests:
            response = await client.get(
                f"{TMDB}/search/{endpoint}",
                params={"api_key": settings.tmdb_api_key, **params},
            )
            response.raise_for_status()
            for item in response.json().get("results", []):
                media_type = item.get("media_type") or ("movie" if endpoint == "movie" else "tv" if endpoint == "tv" else None)
                if media_type not in ("movie", "tv"):
                    continue
                key = (media_type, item.get("id"))
                if key in seen:
                    continue
                seen.add(key)
                item["media_type"] = media_type
                combined.append(item)
    if year:
        exact = [
            item for item in combined
            if (item.get("release_date") or item.get("first_air_date") or "").startswith(year)
        ]
        if exact:
            combined = exact + [item for item in combined if item not in exact]
    return combined[:6]


def title_search_variants(query):
    """Create conservative fallback queries from noisy release filenames."""
    variants = []
    cleaned = re.sub(r"\b(DD|DUB|DUBBED|ORG|ORIGINAL|HQ|HDTC|HDCAM|CAMRIP|TC|TS)\b", " ", query, flags=re.I)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .-_")
    candidates = [cleaned, re.sub(r"\b(OPEN\s+WORLD)\b", " ", cleaned, flags=re.I)]
    # Try trailing title words when a filename contains an unknown uploader label.
    words_for_suffix = re.sub(r"\s+", " ", cleaned).strip().split()
    if len(words_for_suffix) > 1:
        candidates.extend(" ".join(words_for_suffix[n:]) for n in range(1, min(3, len(words_for_suffix))))
    # If a filename still contains descriptive release text, try progressively shorter
    # leading title phrases. Results are still presented for manual confirmation.
    words = re.sub(r"\s+", " ", candidates[-1]).strip().split()
    if len(words) > 1:
        candidates.extend(" ".join(words[:n]) for n in range(len(words) - 1, 0, -1))
    for candidate in candidates:
        candidate = re.sub(r"\s+", " ", candidate).strip(" .-_")
        if candidate and candidate.casefold() not in {v.casefold() for v in variants}:
            variants.append(candidate)
    return variants


async def imdb_scraper_search(query, year=None):
    """Search the user's self-hosted IMDb Scraper API and normalize its results."""
    if not settings.imdb_scraper_url or not query:
        return []
    results = []
    seen = set()
    async with httpx.AsyncClient(timeout=30) as client:
        for kind in ("movie", "tv"):
            response = await client.get(
                f"{settings.imdb_scraper_url}/search",
                params={"query": query, "type": kind},
            )
            response.raise_for_status()
            for item in (response.json().get("results") or []):
                imdb_id = item.get("id")
                raw_type = str(item.get("type") or kind).lower()
                media_type = "tv" if raw_type in ("tv", "series", "tvseries", "tvminiseries") or item.get("is_series") else "movie"
                if not imdb_id or str(imdb_id) in seen:
                    continue
                seen.add(str(imdb_id))
                item_year = str(item.get("year") or "")
                image = item.get("image") or {}
                results.append({
                    "provider": "IMDb",
                    "id": str(imdb_id),
                    "external_id": str(imdb_id),
                    "media_type": media_type,
                    "title": item.get("title") or query,
                    "name": item.get("title") or query,
                    "release_date": item_year,
                    "first_air_date": item_year,
                    "overview": item.get("plot") or "",
                    "poster_url": image.get("link") or "",
                    "imdb_rating": (item.get("rating") or {}).get("value"),
                })
    if year:
        exact = [item for item in results if (item.get("release_date") or "").startswith(str(year))]
        results = exact + [item for item in results if item not in exact]
    return results[:6]


async def tvmaze_search(query):
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.get("https://api.tvmaze.com/search/shows", params={"q": query})
        response.raise_for_status()
        results = []
        for row in response.json()[:6]:
            show = row.get("show") or {}
            image = show.get("image") or {}
            results.append({
                "provider": "TVmaze", "id": show.get("id"), "media_type": "tv",
                "name": show.get("name") or query, "first_air_date": show.get("premiered") or "",
                "overview": re.sub(r"<[^>]+>", "", show.get("summary") or ""),
                "poster_url": image.get("original") or image.get("medium") or "",
                "external_id": (show.get("externals") or {}).get("imdb"),
            })
        return results


async def omdb_search(query):
    if not settings.omdb_api_key:
        return []
    results, seen = [], set()
    async with httpx.AsyncClient(timeout=20) as client:
        for kind in ("movie", "series"):
            response = await client.get("https://www.omdbapi.com/", params={"apikey": settings.omdb_api_key, "s": query, "type": kind})
            response.raise_for_status()
            payload = response.json()
            if payload.get("Response") != "True":
                continue
            for item in payload.get("Search", [])[:6]:
                imdb_id = item.get("imdbID")
                if not imdb_id or imdb_id in seen:
                    continue
                seen.add(imdb_id)
                item_year = (item.get("Year") or "")[:4]
                results.append({
                    "provider": "OMDb", "id": imdb_id, "external_id": imdb_id,
                    "media_type": "tv" if item.get("Type") == "series" else "movie",
                    "title": item.get("Title"), "name": item.get("Title"),
                    "release_date": item_year, "first_air_date": item_year,
                    "overview": "Metadata supplied by OMDb.",
                    "poster_url": item.get("Poster") if item.get("Poster") not in (None, "N/A") else "",
                })
    return results[:12]

async def search_metadata(query, year=None):
    """Search all providers and merge candidates using title/year/type plus IMDb IDs."""
    variants = title_search_variants(query) or [query]
    searches = [
        ("TMDB", lambda q: tmdb_search(q, year)),
        ("IMDb", lambda q: imdb_scraper_search(q, year)),
        ("TVmaze", lambda q: tvmaze_search(q)),
        ("OMDb", lambda q: omdb_search(q)),
    ]
    gathered, successful = [], []
    for provider_name, search_func in searches:
        found_for_provider = []
        for candidate in variants:
            try:
                for result in await search_func(candidate) or []:
                    item = dict(result)
                    item.setdefault('provider', provider_name)
                    found_for_provider.append(item)
            except Exception:
                log.exception('%s search failed for %r', provider_name, candidate)
        if found_for_provider:
            successful.append(provider_name)
            gathered.extend(found_for_provider)
    if not gathered:
        return [], 'TMDB / IMDb Scraper / TVmaze / OMDb'
    def norm(value):
        return re.sub(r'[^a-z0-9]+', ' ', str(value or '').casefold()).strip()
    parents = list(range(len(gathered)))
    def find(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i
    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb: parents[rb] = ra
    title_owner, imdb_owner = {}, {}
    for i, item in enumerate(gathered):
        kind = item.get('media_type') or 'movie'
        name = item.get('title') if kind == 'movie' else item.get('name')
        date = item.get('release_date') or item.get('first_air_date') or ''
        title_key = (norm(name), str(date)[:4], kind)
        if title_key[0]:
            if title_key in title_owner: union(i, title_owner[title_key])
            else: title_owner[title_key] = i
        imdb = str(item.get('external_id') or item.get('imdb_id') or '')
        if imdb.startswith('tt'):
            key = (imdb, kind)
            if key in imdb_owner: union(i, imdb_owner[key])
            else: imdb_owner[key] = i
    groups = {}
    for i, item in enumerate(gathered): groups.setdefault(find(i), []).append(item)
    priority = {'TMDB': 0, 'IMDb': 1, 'OMDb': 2, 'TVmaze': 3}
    merged = []
    for records in groups.values():
        providers = sorted({r.get('provider', 'Unknown') for r in records})
        records.sort(key=lambda r: (priority.get(r.get('provider'), 9), not bool(r.get('poster_path') or r.get('poster_url')), not bool(r.get('overview'))))
        canonical = dict(records[0])
        canonical['matched_providers'] = providers
        canonical['provider_count'] = len(providers)
        for field in ('poster_url', 'poster_path', 'overview', 'external_id', 'imdb_id'):
            if not canonical.get(field): canonical[field] = next((r.get(field) for r in records if r.get(field)), None)
        imdb = next((str(r.get('external_id') or r.get('imdb_id')) for r in records if str(r.get('external_id') or r.get('imdb_id') or '').startswith('tt')), None)
        if imdb: canonical['imdb_id'] = imdb; canonical['external_id'] = imdb
        tmdb_record = next((r for r in records if r.get('provider') == 'TMDB'), None)
        if tmdb_record and str(tmdb_record.get('id', '')).isdigit(): canonical['tmdb_id'] = int(tmdb_record['id'])
        merged.append(canonical)
    merged.sort(key=lambda item: (item.get('provider_count', 1), metadata_match_score(query, item), bool(item.get('poster_path') or item.get('poster_url'))), reverse=True)
    return merged[:12], ' + '.join(successful)

def metadata_match_score(filename_title, item):
    """Score title similarity and reject conflicting release years."""
    expected, filename_year = clean_filename_for_tmdb(filename_title)
    candidate = item.get("title") if item.get("media_type") == "movie" else item.get("name")
    if not expected or not candidate:
        return 0.0
    normalize = lambda value: re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()
    left, right = normalize(expected), normalize(candidate)
    if not left or not right:
        return 0.0
    score = SequenceMatcher(None, left, right).ratio()
    left_tokens, right_tokens = set(left.split()), set(right.split())
    if left_tokens and right_tokens:
        overlap = len(left_tokens & right_tokens) / len(left_tokens | right_tokens)
        score = max(score, overlap)
    result_date = item.get("release_date") or item.get("first_air_date") or ""
    result_year = str(result_date)[:4]
    if filename_year and result_year and filename_year != result_year:
        return 0.0
    if filename_year and not result_year:
        return min(score, 0.89)
    return score


def get_confident_metadata_match(filename_title, matches):
    """Auto-select a unique near-exact result independently verified by 2+ providers."""
    scored = sorted(
        ((metadata_match_score(filename_title, item), item) for item in matches),
        key=lambda pair: pair[0], reverse=True,
    )
    if not scored or scored[0][0] < 0.94:
        return None
    if len(scored) > 1 and scored[1][0] >= scored[0][0] - 0.02:
        return None
    item = scored[0][1]
    if int(item.get("provider_count", 1)) < 2:
        return None
    if not (item.get("poster_url") or item.get("poster_path")):
        return None
    return item

async def save_media(update, context):
    msg, user, chat = update.effective_message, update.effective_user, update.effective_chat
    # Channel posts have no effective_user; they are handled by the channel-post indexer.
    if not msg or not user or not chat:
        return
    if not is_admin(user.id):
        return await msg.reply_text("Not authorized.")
    if not settings.storage_channel_id:
        return await msg.reply_text("Configure STORAGE_CHANNEL_ID first.")
    media = msg.document or msg.video or (msg.photo[-1] if msg.photo else None)
    if not media:
        return
    try:
        cleaned_caption = clean_caption(msg.caption or "")
        copy_options = {}
        if msg.caption is not None:
            copy_options["caption"] = cleaned_caption[:1024]
        copied = await context.bot.copy_message(
            chat_id=int(settings.storage_channel_id),
            from_chat_id=chat.id,
            message_id=msg.message_id,
            **copy_options,
        )
        filename = getattr(media, "file_name", None) or f"telegram-file-{copied.message_id}"
        pending = {
            "channel_message_id": copied.message_id, "file_name": filename,
            "file_unique_id": media.file_unique_id, "file_id": media.file_id,
            "quality": guess_quality(filename),
        }
        context.user_data["pending_media"] = pending
        # Clean both filename and caption before any metadata provider is queried.
        query, year = extract_clean_search_title(filename, cleaned_caption)
        context.user_data["tmdb_matches"] = []
        if not query:
            return await msg.reply_text(
                "File copied to storage, but its filename does not contain a searchable title. "
                "Please upload a file with the movie or series name in its filename."
            )
        matches, provider = await search_metadata(query, year)
        if not matches:
            return await msg.reply_text(
                f'File copied to storage, but no match was found for "{query}" on IMDb Scraper, TMDB, TVmaze, or OMDb. '
                "Try a cleaner filename. Manual title entry is disabled."
            )
        context.user_data["tmdb_matches"] = matches
        context.user_data["tmdb_match_index"] = 0
        context.user_data["match_provider"] = provider

        best_match = get_confident_metadata_match(query, matches)
        if best_match:
            season, episode = guess_episode(filename)
            matched_title = best_match.get("title") if best_match.get("media_type") == "movie" else best_match.get("name")
            await msg.reply_text(
                f'High-confidence match found: {matched_title}. '
                "Poster and metadata found; publishing this file automatically."
            )
            return await publish_selected(msg, context, best_match, season, episode)

        await msg.reply_text(
            f'{provider} found {len(matches)} possible matches for "{query}". '
            "No single high-confidence match was found, so please review one result at a time."
        )
        await show_tmdb_match(msg, context, 0)
    except Exception:
        log.exception("Telegram storage or metadata search failed")
        await msg.reply_text("Storage failed. Check STORAGE_CHANNEL_ID and bot posting permissions.")


async def show_tmdb_match(message, context, index, edit=False):
    matches = context.user_data.get("tmdb_matches", [])
    if not matches or index < 0 or index >= len(matches):
        return
    item = matches[index]
    media_type = item.get("media_type")
    title = item.get("title") if media_type == "movie" else item.get("name")
    date = item.get("release_date") or item.get("first_air_date") or ""
    year = date[:4] or "year unknown"
    label = "Movie" if media_type == "movie" else "TV Series"
    overview = (item.get("overview") or "No description available.")[:650]
    provider = item.get("provider", "TMDB")
    identifier = item.get("id") or item.get("external_id") or "N/A"
    caption = (
        f"Match {index + 1} of {len(matches)}\n"
        f"{title} ({year})\n{label} · {provider} ID {identifier}\n\n{overview}"
    )
    navigation = []
    if index > 0:
        navigation.append(InlineKeyboardButton("⬅️ Previous", callback_data=f"tmdb:previous:{index - 1}"))
    if index + 1 < len(matches):
        navigation.append(InlineKeyboardButton("Next match ➡️", callback_data=f"tmdb:next:{index + 1}"))
    buttons = [navigation, [InlineKeyboardButton("✅ Confirm this match", callback_data=f"tmdb:confirm:{index}")]] if navigation else [[InlineKeyboardButton("✅ Confirm this match", callback_data=f"tmdb:confirm:{index}")]]
    keyboard = InlineKeyboardMarkup(buttons)
    poster = item.get("poster_path")
    poster_url = item.get("poster_url") or ((IMAGE + poster) if poster else "")
    if edit:
        if getattr(message, "photo", None):
            if poster_url:
                await message.edit_media(
                    media=InputMediaPhoto(media=poster_url, caption=caption),
                    reply_markup=keyboard,
                )
            else:
                await message.edit_caption(caption=caption, reply_markup=keyboard)
        else:
            await message.edit_text(caption, reply_markup=keyboard)
    elif poster_url:
        await message.reply_photo(photo=poster_url, caption=caption, reply_markup=keyboard)
    else:
        await message.reply_text(caption, reply_markup=keyboard)


async def choose_match(update, context):
    query = update.callback_query
    if not query or not query.from_user:
        return
    if not is_admin(query.from_user.id):
        return await query.answer("Not authorized.", show_alert=True)
    try:
        _, action, raw_index = query.data.split(":")
        index = int(raw_index)
        matches = context.user_data["tmdb_matches"]
        pending = context.user_data["pending_media"]
        item = matches[index]
    except (KeyError, IndexError, ValueError):
        await query.answer("This selection expired. Please send the file again.", show_alert=True)
        return
    if action in ("next", "previous"):
        context.user_data["tmdb_match_index"] = index
        await query.answer(f"Showing match {index + 1} of {len(matches)}")
        return await show_tmdb_match(query.message, context, index, edit=True)
    if action != "confirm":
        return await query.answer("Unknown selection.", show_alert=True)
    await query.answer("Match confirmed. Publishing to MovieEra…")
    season, episode = guess_episode(pending["file_name"])
    await publish_selected(query.message, context, item, season, episode)


async def publish_selected(message, context, item, season=None, episode=None):
    pending = context.user_data.get("pending_media")
    if not pending:
        return await message.reply_text("Pending file not found. Please send it again.")
    metadata = await enrich_selected_metadata(item)
    media_type = item.get("media_type")
    name = item.get("title") if media_type == "movie" else item.get("name")
    date = item.get("release_date") or item.get("first_air_date") or metadata.get("release_date") or metadata.get("first_air_date") or ""
    provider = metadata.get("provider") or item.get("provider", "TMDB")
    tmdb_id = metadata.get("tmdb_id") or item.get("tmdb_id")
    tmdb_id = int(tmdb_id) if str(tmdb_id or "").isdigit() else None
    category = "Movie" if media_type == "movie" else "TV Series"
    now = datetime.now(timezone.utc)
    variant = {
        "id": str(uuid4()), "quality": pending["quality"], "file_name": pending["file_name"],
        "storage_chat_id": int(settings.storage_channel_id),
        "storage_message_id": pending["channel_message_id"],
        "telegram_file_id": pending["file_id"], "file_unique_id": pending["file_unique_id"],
        "season": season, "episode": episode, "created_at": now,
    }
    values = {
        "title": name, "category": category, "year": date[:4],
        "poster_url": metadata.get("poster_url") or item.get("poster_url") or ((IMAGE + item["poster_path"]) if item.get("poster_path") else ""),
        "backdrop_url": metadata.get("backdrop_url", ""),
        "description": metadata.get("synopsis") or item.get("overview", ""), "provider": provider,
        "metadata": metadata,
        "external_id": item.get("external_id") or (str(item.get("id")) if provider != "TMDB" and item.get("id") else None),
        "tmdb_id": tmdb_id, "tmdb_type": media_type, "active": True, "updated_at": now,
    }
    if tmdb_id:
        existing = await titles.find_one({"tmdb_id": tmdb_id, "active": {"$ne": False}})
    elif values.get("external_id"):
        existing = await titles.find_one({
            "provider": provider,
            "external_id": values["external_id"],
            "active": {"$ne": False},
        })
    else:
        existing = None
    if existing:
        await titles.update_one({"_id": existing["_id"]}, {"$push": {"variants": variant}, "$set": values})
        result = f"Added {pending['quality']} file to existing {category}: {name}."
    else:
        values.update({"variants": [variant], "created_at": now, "source": "telegram"})
        await titles.insert_one(values)
        result = f"Published {category}: {name} ({date[:4] or 'year unknown'})."
    for key in ("pending_media", "tmdb_matches", "awaiting_episode"):
        context.user_data.pop(key, None)
    if season is not None:
        result += f"\nSeason {season:02d}, Episode {episode:02d}."
    await message.reply_text(result + "\nPoster and metadata are now available on the website and Mini App catalogue.")


# Bot-API-only indexing: channel_post updates cover new posts, not old channel history.
async def index_command(update, context):
    msg, user = update.effective_message, update.effective_user
    if not msg or not user:
        return
    if not is_admin(user.id):
        return await msg.reply_text("Not authorized.")
    await msg.reply_text(
        "MovieEra is configured to use the Telegram Bot API only; no String Session is required.\n\n"
        "The bot can automatically index new video posts made in the storage channel after it is added as an administrator.\n"
        "Telegram's Bot API cannot browse old channel history. To index existing files, re-post or forward them into the storage channel, "
        "or send them to this admin bot. Existing old messages cannot be bulk-read automatically without a user session."
    )


async def index_status_command(update, context):
    msg, user = update.effective_message, update.effective_user
    if not msg or not user:
        return
    if not is_admin(user.id):
        return await msg.reply_text("Not authorized.")
    state = await index_state.find_one({"_id": "storage_bulk_index"}) or {}
    pending = await index_reviews.count_documents({"status": "pending"})
    await msg.reply_text(
        "Bot-API indexing status\n"
        f"New channel files processed: {state.get('scanned', 0)}\n"
        f"Published: {state.get('published', 0)}\n"
        f"Needs metadata review: {pending}\n"
        f"Duplicates skipped: {state.get('duplicates', 0)}"
    )


async def index_storage_channel_post(update, context):
    message = update.channel_post
    if not message or not settings.storage_channel_id:
        return
    if str(message.chat_id) != str(settings.storage_channel_id):
        return
    media = message.document or message.video
    if not media:
        return
    filename = getattr(media, "file_name", None) or f"telegram-file-{message.message_id}"
    mime = str(getattr(media, "mime_type", "") or "")
    if not (mime.startswith("video/") or filename.lower().endswith(
        (".mkv", ".mp4", ".avi", ".mov", ".m4v", ".webm", ".mpeg", ".mpg", ".ts")
    )):
        return
    chat_id, message_id = int(message.chat_id), int(message.message_id)
    already_indexed = await titles.find_one({
        "variants.storage_chat_id": chat_id,
        "variants.storage_message_id": message_id,
    }, {"_id": 1})
    already_reviewed = await index_reviews.find_one(
        {"storage_chat_id": chat_id, "storage_message_id": message_id}, {"_id": 1}
    )
    if already_indexed or already_reviewed:
        await index_state.update_one(
            {"_id": "storage_bulk_index"}, {"$inc": {"duplicates": 1}}, upsert=True
        )
        return
    try:
        # Storage-channel indexing follows the same clean-before-search pipeline.
        cleaned_caption = clean_caption(message.caption or "")
        query, year = extract_clean_search_title(filename, cleaned_caption)
        if not query:
            await index_reviews.insert_one({
                "storage_chat_id": chat_id, "storage_message_id": message_id,
                "file_name": filename, "reason": "No searchable title in filename",
                "matches": [], "status": "pending", "created_at": datetime.now(timezone.utc),
            })
            await index_state.update_one(
                {"_id": "storage_bulk_index"}, {"$inc": {"scanned": 1, "review": 1}}, upsert=True
            )
            return
        matches, provider = await search_metadata(query, year)
        best = get_confident_metadata_match(query, matches)
        if best:
            await publish_bulk_variant(message, filename, best, chat_id)
            await index_state.update_one(
                {"_id": "storage_bulk_index"}, {"$inc": {"scanned": 1, "published": 1}}, upsert=True
            )
        else:
            await index_reviews.insert_one({
                "storage_chat_id": chat_id, "storage_message_id": message_id,
                "file_name": filename, "query": query, "provider": provider,
                "matches": matches[:6], "reason": "No unique high-confidence match with poster",
                "status": "pending", "created_at": datetime.now(timezone.utc),
            })
            await index_state.update_one(
                {"_id": "storage_bulk_index"}, {"$inc": {"scanned": 1, "review": 1}}, upsert=True
            )
    except Exception:
        log.exception("Could not index new storage channel post %s", message_id)
        await index_state.update_one(
            {"_id": "storage_bulk_index"}, {"$inc": {"errors": 1}}, upsert=True
        )


async def publish_bulk_variant(message, filename, item, chat_id):
    season, episode = guess_episode(filename)
    metadata = await enrich_selected_metadata(item)
    media_type = item.get("media_type")
    name = item.get("title") if media_type == "movie" else item.get("name")
    date = item.get("release_date") or item.get("first_air_date") or metadata.get("release_date") or metadata.get("first_air_date") or ""
    provider = metadata.get("provider") or item.get("provider", "TMDB")
    tmdb_id = metadata.get("tmdb_id") or item.get("tmdb_id")
    tmdb_id = int(tmdb_id) if str(tmdb_id or "").isdigit() else None
    category = "Movie" if media_type == "movie" else "TV Series"
    now = datetime.now(timezone.utc)
    document = getattr(message, "document", None)
    video = getattr(message, "video", None)
    telegram_file = document or video
    file_id = str(getattr(telegram_file, "file_id", "") or "")
    file_unique_id = str(getattr(telegram_file, "file_unique_id", "") or "")
    variant = {
        "id": str(uuid4()), "quality": guess_quality(filename), "file_name": filename,
        "storage_chat_id": int(chat_id), "storage_message_id": int(message.message_id),
        "telegram_file_id": file_id, "file_unique_id": file_unique_id,
        "season": season, "episode": episode, "created_at": now,
    }
    values = {
        "title": name, "category": category, "year": date[:4],
        "poster_url": metadata.get("poster_url") or item.get("poster_url") or ((IMAGE + item["poster_path"]) if item.get("poster_path") else ""),
        "backdrop_url": metadata.get("backdrop_url", ""),
        "description": metadata.get("synopsis") or item.get("overview", ""), "provider": provider,
        "metadata": metadata,
        "external_id": item.get("external_id") or (str(item.get("id")) if provider != "TMDB" and item.get("id") else None),
        "tmdb_id": tmdb_id, "tmdb_type": media_type, "active": True, "updated_at": now,
    }
    if tmdb_id:
        existing = await titles.find_one({"tmdb_id": tmdb_id, "active": {"$ne": False}})
    elif values.get("external_id"):
        existing = await titles.find_one({"provider": provider, "external_id": values["external_id"], "active": {"$ne": False}})
    else:
        existing = None
    if existing:
        await titles.update_one(
            {"_id": existing["_id"], "variants.storage_message_id": {"$ne": int(message.message_id)}},
            {"$push": {"variants": variant}, "$set": values},
        )
    else:
        values.update({"variants": [variant], "created_at": now, "source": "telegram"})
        await titles.insert_one(values)


async def index_pause_command(update, context):
    if update.effective_message and update.effective_user and is_admin(update.effective_user.id):
        await update.effective_message.reply_text("There is no background history scan in Bot-API-only mode.")


async def index_resume_command(update, context):
    if update.effective_message and update.effective_user and is_admin(update.effective_user.id):
        await update.effective_message.reply_text("New storage channel posts are indexed automatically; no scan needs resuming.")


async def index_review_command(update, context):
    msg, user = update.effective_message, update.effective_user
    if not msg or not user:
        return
    if not is_admin(user.id):
        return await msg.reply_text("Not authorized.")
    cursor = index_reviews.find({"status": "pending"}).sort("created_at", 1).limit(10)
    rows = await cursor.to_list(10)
    if not rows:
        return await msg.reply_text("No files are waiting for metadata review.")
    lines = ["Files needing review (first 10):"]
    for row in rows:
        options = row.get("matches") or []
        names = [
            (item.get("title") if item.get("media_type") == "movie" else item.get("name")) or "Unknown"
            for item in options[:3]
        ]
        lines.append(f"\n• {row.get('file_name')}\n  Suggestions: {', '.join(names) if names else 'No metadata match'}")
    await msg.reply_text("\n".join(lines)[:4000])


telegram_app = None


async def start_bot():
    global telegram_app
    if not settings.bot_token:
        raise RuntimeError("BOT_TOKEN is required for the combined website + bot service.")
    if not settings.admin_ids:
        raise RuntimeError("Set BOT_ADMIN_IDS to your numeric Telegram user ID.")
    telegram_app = Application.builder().token(settings.bot_token).build()
    telegram_app.add_handler(CommandHandler("start", start))
    telegram_app.add_handler(CommandHandler("help", help_command))
    telegram_app.add_handler(CommandHandler("stats", stats))
    telegram_app.add_handler(CommandHandler("clean_status", clean_status))
    telegram_app.add_handler(CommandHandler("clean_preview", clean_preview))
    telegram_app.add_handler(CommandHandler("cancel", cancel))
    telegram_app.add_handler(CommandHandler("index", index_command))
    telegram_app.add_handler(CommandHandler("index_status", index_status_command))
    telegram_app.add_handler(CommandHandler("index_pause", index_pause_command))
    telegram_app.add_handler(CommandHandler("index_resume", index_resume_command))
    telegram_app.add_handler(CommandHandler("index_review", index_review_command))
    telegram_app.add_handler(CallbackQueryHandler(choose_match, pattern=r"^tmdb:(?:confirm|next|previous):\d+$"))
    telegram_app.add_handler(MessageHandler(filters.ChatType.CHANNEL & (filters.Document.ALL | filters.VIDEO), index_storage_channel_post))
    telegram_app.add_handler(MessageHandler(filters.Document.ALL | filters.VIDEO | filters.PHOTO, save_media))
    await telegram_app.initialize()
    await telegram_app.updater.start_polling(drop_pending_updates=True)
    await telegram_app.start()
    log.info("MovieEra Telegram bot polling started.")


async def stop_bot():
    global telegram_app
    if telegram_app is None:
        return
    if telegram_app.updater and telegram_app.updater.running:
        await telegram_app.updater.stop()
    if telegram_app.running:
        await telegram_app.stop()
    await telegram_app.shutdown()
    telegram_app = None
    log.info("MovieEra Telegram bot stopped.")
