import logging
import re
from datetime import datetime, timezone
from uuid import uuid4

import httpx
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters

from app.config import settings
from app.database import titles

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
            "Send a video/document to upload. I'll find matching TMDB titles and posters for your approval.\n"
            "/stats - catalogue statistics\n/cancel - cancel pending upload\n"
            "For TV episodes, confirm the series, then season and episode."
        )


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
    return (int(m.group(1) or m.group(3)), int(m.group(2) or m.group(4))) if m else (None, None)


async def tmdb_search(query):
    if not settings.tmdb_api_key:
        raise RuntimeError("TMDB_API_KEY is not configured in Koyeb.")
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.get(f"{TMDB}/search/multi", params={
            "api_key": settings.tmdb_api_key, "query": query, "include_adult": "false"
        })
        response.raise_for_status()
        data = response.json()
    return [x for x in data.get("results", []) if x.get("media_type") in ("movie", "tv")][:6]


async def save_media(update, context):
    msg, user, chat = update.effective_message, update.effective_user, update.effective_chat
    if not msg or not user or not chat:
        log.info("Ignoring media update without an effective user, message, or chat.")
        return
    if not is_admin(user.id):
        return await msg.reply_text("Not authorized.")
    if not settings.storage_channel_id:
        return await msg.reply_text("Configure STORAGE_CHANNEL_ID first.")
    media = msg.document or msg.video or (msg.photo[-1] if msg.photo else None)
    if not media:
        return
    try:
        copied = await context.bot.copy_message(
            chat_id=int(settings.storage_channel_id), from_chat_id=chat.id, message_id=msg.message_id
        )
        filename = getattr(media, "file_name", None) or f"telegram-file-{copied.message_id}"
        pending = {
            "channel_message_id": copied.message_id, "file_name": filename,
            "file_unique_id": media.file_unique_id, "file_id": media.file_id,
            "quality": guess_quality(filename),
        }
        context.user_data["pending_media"] = pending
        # Strip common release/quality tags while preserving the likely title and year.
        query = re.sub(r"\[[^]]*\]|\([^)]*(?:1080p|720p|x26[45]|bluray|web.?dl)[^)]*\)", " ", filename, flags=re.I)
        query = re.sub(r"\.(mkv|mp4|avi|mov|m4v|webm)$", " ", query, flags=re.I)
        query = re.sub(r"\b(2160p|1080p|720p|480p|360p|x264|x265|hevc|h264|h265|hdrip|webrip|web.?dl|bluray|aac|dts|esubs|proper|repack)\b", " ", query, flags=re.I)
        query = re.sub(r"[._]+", " ", query)
        query = re.sub(r"\s+", " ", query).strip(" -_")
        context.user_data["tmdb_matches"] = []
        try:
            matches = await tmdb_search(query)
        except Exception as exc:
            log.exception("TMDB search failed")
            return await msg.reply_text(f"File copied to storage, but TMDB search failed: {exc}\nYou can enter metadata manually with /manual.")
        if not matches:
            return await msg.reply_text("File copied to storage, but no reliable TMDB match was found. Send a more specific title, or use /manual.")
        context.user_data["tmdb_matches"] = matches
        await msg.reply_text(f"File copied to storage. I found {len(matches)} possible matches for:\n{query}\nChoose the correct title below.")
        for idx, item in enumerate(matches):
            media_type = item.get("media_type")
            title = item.get("title") if media_type == "movie" else item.get("name")
            year = (item.get("release_date") or item.get("first_air_date") or "")[:4]
            overview = (item.get("overview") or "No description available.")[:650]
            label = "Movie" if media_type == "movie" else "TV Series"
            caption = f"{title} ({year or 'year unknown'})\n{label} · TMDB ID {item['id']}\n\n{overview}"
            keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("Confirm this match", callback_data=f"tmdb:{idx}")]])
            poster = item.get("poster_path")
            if poster:
                await context.bot.send_photo(chat_id=chat.id, photo=IMAGE + poster, caption=caption, reply_markup=keyboard)
            else:
                await msg.reply_text(caption, reply_markup=keyboard)
        await msg.reply_text("Use /cancel to cancel this upload.")
    except Exception:
        log.exception("Telegram storage or metadata search failed")
        await msg.reply_text("Storage failed. Check STORAGE_CHANNEL_ID and bot posting permissions.")


async def choose_match(update, context):
    query = update.callback_query
    if not query or not query.from_user:
        return
    if not is_admin(query.from_user.id):
        return await query.answer("Not authorized.", show_alert=True)
    await query.answer()
    try:
        idx = int(query.data.split(":")[1])
        item = context.user_data["tmdb_matches"][idx]
        pending = context.user_data["pending_media"]
    except (KeyError, IndexError, ValueError):
        return await query.message.reply_text("This selection expired. Please send the file again.")
    media_type = item.get("media_type")
    name = item.get("title") if media_type == "movie" else item.get("name")
    date = item.get("release_date") or item.get("first_air_date") or ""
    poster = IMAGE + item["poster_path"] if item.get("poster_path") else ""
    season, episode = guess_episode(pending["file_name"])
    if media_type == "tv":
        context.user_data["awaiting_episode"] = {"item": item}
        suggestion = f" I detected S{season:02d}E{episode:02d}; send that to confirm or enter the correct episode." if season is not None else ""
        await query.message.reply_text(
            f"Selected series: {name} ({date[:4] or 'year unknown'}).\\n"
            "Confirm the season and episode by sending S01E02." + suggestion
        )
        return
    await publish_selected(query.message, context, item)


async def publish_selected(message, context, item, season=None, episode=None):
    pending = context.user_data.get("pending_media")
    if not pending:
        return await message.reply_text("Pending file not found. Please send it again.")
    media_type = item.get("media_type")
    name = item.get("title") if media_type == "movie" else item.get("name")
    date = item.get("release_date") or item.get("first_air_date") or ""
    tmdb_id = int(item["id"])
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
        "poster_url": (IMAGE + item["poster_path"]) if item.get("poster_path") else "",
        "description": item.get("overview", ""), "tmdb_id": tmdb_id,
        "tmdb_type": media_type, "active": True, "updated_at": now,
    }
    existing = await titles.find_one({"tmdb_id": tmdb_id, "active": {"$ne": False}})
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


async def receive_episode(update, context):
    msg, user = update.effective_message, update.effective_user
    if not msg or not msg.text or not user or not is_admin(user.id):
        return
    pending = context.user_data.get("awaiting_episode")
    if not pending:
        return
    match = re.search(r"(?:S(\d{1,2})\s*E(\d{1,3})|Season\s*(\d{1,2})\s*Episode\s*(\d{1,3}))", msg.text, re.I)
    if not match:
        return await msg.reply_text("Please send the season and episode like S01E02.")
    season, episode = int(match.group(1) or match.group(3)), int(match.group(2) or match.group(4))
    await publish_selected(msg, context, pending["item"], season, episode)


async def manual(update, context):
    msg, user = update.effective_message, update.effective_user
    if not msg or not user or not is_admin(user.id):
        return
    if not context.user_data.get("pending_media"):
        return await msg.reply_text("Send a media file first.")
    context.user_data.pop("awaiting_episode", None)
    await msg.reply_text("Manual fallback: send Title | Category | Year | Quality")


async def save_manual_metadata(update, context):
    msg, user = update.effective_message, update.effective_user
    if not msg or not msg.text or not user or not is_admin(user.id):
        return
    pending = context.user_data.get("pending_media")
    if not pending:
        return
    parts = [x.strip() for x in msg.text.split("|")]
    if len(parts) < 4:
        return
    title, category, year, quality = parts[:4]
    now = datetime.now(timezone.utc)
    variant = {
        "id": str(uuid4()), "quality": quality or pending["quality"], "file_name": pending["file_name"],
        "storage_chat_id": int(settings.storage_channel_id), "storage_message_id": pending["channel_message_id"],
        "telegram_file_id": pending["file_id"], "file_unique_id": pending["file_unique_id"], "created_at": now,
    }
    existing = await titles.find_one({"title": {"$regex": f"^{re.escape(title)}$", "$options": "i"}, "active": {"$ne": False}})
    if existing:
        await titles.update_one({"_id": existing["_id"]}, {"$push": {"variants": variant}, "$set": {"category": category, "year": year, "updated_at": now}})
    else:
        await titles.insert_one({"title": title, "category": category, "year": year, "poster_url": "", "description": "", "variants": [variant], "active": True, "created_at": now, "updated_at": now, "source": "telegram"})
    context.user_data.pop("pending_media", None)
    await msg.reply_text(f"Manually indexed {title}. It is now listed in the website and Mini App catalogue.")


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
    telegram_app.add_handler(CommandHandler("cancel", cancel))
    telegram_app.add_handler(CommandHandler("manual", manual))
    telegram_app.add_handler(CallbackQueryHandler(choose_match, pattern=r"^tmdb:\d+$"))
    telegram_app.add_handler(MessageHandler(filters.Document.ALL | filters.VIDEO | filters.PHOTO, save_media))
    telegram_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, receive_episode), group=0)
    telegram_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, save_manual_metadata), group=1)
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
