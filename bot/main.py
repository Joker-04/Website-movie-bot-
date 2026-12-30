import asyncio
import logging
import re
from datetime import datetime, timezone
from uuid import uuid4

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from telegram.ext import Application, CommandHandler, MessageHandler, filters

from app.config import settings
from app.database import titles

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)


def is_admin(uid: int) -> bool:
    return bool(settings.admin_ids) and uid in settings.admin_ids


def authorized_user(update) -> bool:
    user = update.effective_user
    return user is not None and is_admin(user.id)


async def start(update, context):
    message = update.effective_message
    if message:
        if settings.mini_app_url:
            keyboard = InlineKeyboardMarkup([[
                InlineKeyboardButton("Browse MovieEra", web_app=WebAppInfo(url=settings.mini_app_url))
            ]])
            await message.reply_text(
                "Welcome to MovieEra. Browse the catalogue using the button below.\n\n"
                "Admin uploads are restricted to authorized administrators.",
                reply_markup=keyboard,
            )
        else:
            await message.reply_text(
                "MovieEra bot is online. The Mini App launch URL is not configured yet. Use /help."
            )


async def help_command(update, context):
    message = update.effective_message
    if not message:
        return
    await message.reply_text(
        "/start - Start bot\n/help - Commands\n/stats - Catalogue statistics\n/cancel - Cancel pending upload\n\n"
        "To add a file: send the media, then send: Title | Category | Year | Quality\n"
        "Example: Sample Film | Movie | 2024 | 1080p"
    )


async def stats(update, context):
    message = update.effective_message
    if not message or not update.effective_user:
        return
    if not authorized_user(update):
        return await message.reply_text("Not authorized. Set your Telegram numeric ID in BOT_ADMIN_IDS.")
    count = await titles.count_documents({"active": {"$ne": False}})
    variants = await titles.aggregate([
        {"$match": {"active": {"$ne": False}}},
        {"$project": {"n": {"$size": {"$ifNull": ["$variants", []]}}}},
        {"$group": {"_id": None, "n": {"$sum": "$n"}}},
    ]).to_list(1)
    await message.reply_text(f"Active titles: {count}\nQuality/file variants: {variants[0]['n'] if variants else 0}")


async def cancel(update, context):
    message = update.effective_message
    if not message or not update.effective_user:
        return
    if not authorized_user(update):
        return await message.reply_text("Not authorized.")
    context.user_data.pop("pending_media", None)
    await message.reply_text("Pending upload cancelled. The copied Telegram channel message is not deleted.")


async def save_media(update, context):
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not message or not user or not chat:
        log.info("Ignoring media update without an effective user, message, or chat.")
        return
    if not is_admin(user.id):
        return await message.reply_text("Not authorized.")
    if not settings.storage_channel_id:
        return await message.reply_text("Configure STORAGE_CHANNEL_ID first.")

    media = message.document or message.video or (message.photo[-1] if message.photo else None)
    if media is None:
        return

    try:
        copied = await context.bot.copy_message(
            chat_id=int(settings.storage_channel_id),
            from_chat_id=chat.id,
            message_id=message.message_id,
        )
        file_name = getattr(media, "file_name", None) or f"telegram-file-{copied.message_id}"
        context.user_data["pending_media"] = {
            "channel_message_id": copied.message_id,
            "file_name": file_name,
            "file_unique_id": media.file_unique_id,
            "file_id": media.file_id,
        }
        await message.reply_text(
            "Copied to storage channel. Now send metadata in this format:\n"
            "Title | Category | Year | Quality\n"
            "Example: Sample Film | Movie | 2024 | 1080p\n"
            "Use /cancel to cancel indexing."
        )
    except Exception:
        log.exception("Telegram storage failed")
        await message.reply_text("Storage failed. Check the channel ID and bot posting permission.")


async def save_metadata(update, context):
    message = update.effective_message
    user = update.effective_user
    if not message or not message.text or not user:
        return
    if not is_admin(user.id):
        return
    pending = context.user_data.get("pending_media")
    if not pending:
        return

    parts = [p.strip() for p in message.text.split("|")]
    if len(parts) < 4 or not parts[0]:
        return await message.reply_text("Please use: Title | Category | Year | Quality")

    title, category, year, quality = parts[:4]
    now = datetime.now(timezone.utc)
    variant = {
        "id": str(uuid4()),
        "quality": quality or "Original",
        "file_name": pending["file_name"],
        "storage_chat_id": int(settings.storage_channel_id),
        "storage_message_id": pending["channel_message_id"],
        "telegram_file_id": pending["file_id"],
        "file_unique_id": pending["file_unique_id"],
        "created_at": now,
    }
    existing = await titles.find_one({
        "title": {"$regex": f"^{re.escape(title)}$", "$options": "i"},
        "active": {"$ne": False},
    })
    if existing:
        await titles.update_one(
            {"_id": existing["_id"]},
            {"$push": {"variants": variant}, "$set": {"updated_at": now, "category": category, "year": year}},
        )
        result = f"Added {quality} as another quality for existing title: {existing['title']}."
    else:
        await titles.insert_one({
            "title": title,
            "category": category or "Movie",
            "year": year,
            "poster_url": "",
            "description": "",
            "variants": [variant],
            "active": True,
            "created_at": now,
            "updated_at": now,
            "source": "telegram",
        })
        result = f"Created catalogue title: {title} ({quality})."

    context.user_data.pop("pending_media", None)
    await message.reply_text(result + "\nOpen the website admin page to add a poster and description.")


telegram_app = None


async def start_bot():
    """Start Telegram polling inside the FastAPI process/event loop."""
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
    telegram_app.add_handler(MessageHandler(filters.Document.ALL | filters.VIDEO | filters.PHOTO, save_media))
    telegram_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, save_metadata))

    await telegram_app.initialize()
    await telegram_app.updater.start_polling(drop_pending_updates=True)
    await telegram_app.start()
    log.info("MovieEra Telegram bot polling started.")


async def stop_bot():
    """Stop Telegram polling cleanly when FastAPI shuts down."""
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
