import asyncio
import logging
from datetime import datetime, timezone
from uuid import uuid4
from telegram.ext import Application, CommandHandler, MessageHandler, ContextTypes, filters
from app.config import settings
from app.database import titles

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

def is_admin(uid: int) -> bool:
    return bool(settings.admin_ids) and uid in settings.admin_ids

async def start(update, context):
    await update.message.reply_text("MovieHub admin bot is online. Use /help.")

async def help_command(update, context):
    await update.message.reply_text(
        "/start - Start bot\n/help - Commands\n/stats - Catalogue statistics\n/cancel - Cancel pending upload\n\n"
        "To add a file: send the media, then reply with: Title | Category | Year | Quality\n"
        "Example: Sample Film | Movie | 2024 | 1080p"
    )

async def stats(update, context):
    if not is_admin(update.effective_user.id):
        return await update.message.reply_text("Not authorized. Set your Telegram numeric ID in BOT_ADMIN_IDS.")
    count = await titles.count_documents({"active": {"$ne": False}})
    variants = await titles.aggregate([{"$match": {"active": {"$ne": False}}}, {"$project": {"n": {"$size": {"$ifNull": ["$variants", []]}}}}, {"$group": {"_id": None, "n": {"$sum": "$n"}}}]).to_list(1)
    await update.message.reply_text(f"Active titles: {count}\nQuality/file variants: {variants[0]['n'] if variants else 0}")

async def cancel(update, context):
    context.user_data.pop("pending_media", None)
    await update.message.reply_text("Pending upload cancelled. The copied Telegram channel message is not deleted.")

async def save_media(update, context):
    if not is_admin(update.effective_user.id):
        return await update.message.reply_text("Not authorized.")
    if not settings.storage_channel_id:
        return await update.message.reply_text("Configure STORAGE_CHANNEL_ID first.")
    try:
        copied = await context.bot.copy_message(chat_id=int(settings.storage_channel_id), from_chat_id=update.effective_chat.id, message_id=update.message.message_id)
        media = update.message.document or update.message.video or update.message.photo[-1]
        file_name = getattr(media, "file_name", None) or f"telegram-file-{copied.message_id}"
        context.user_data["pending_media"] = {"channel_message_id": copied.message_id, "file_name": file_name, "file_unique_id": media.file_unique_id, "file_id": media.file_id}
        await update.message.reply_text("Copied to storage channel. Now send metadata in this format:\nTitle | Category | Year | Quality\nExample: Sample Film | Movie | 2024 | 1080p\nUse /cancel to cancel indexing.")
    except Exception:
        log.exception("Telegram storage failed")
        await update.message.reply_text("Storage failed. Check the channel ID and bot posting permission.")

async def save_metadata(update, context):
    if not is_admin(update.effective_user.id):
        return
    pending = context.user_data.get("pending_media")
    if not pending:
        return
    parts = [p.strip() for p in update.message.text.split("|")]
    if len(parts) < 4 or not parts[0]:
        return await update.message.reply_text("Please use: Title | Category | Year | Quality")
    title, category, year, quality = parts[:4]
    now = datetime.now(timezone.utc)
    variant = {"id": str(uuid4()), "quality": quality or "Original", "file_name": pending["file_name"], "storage_chat_id": int(settings.storage_channel_id), "storage_message_id": pending["channel_message_id"], "telegram_file_id": pending["file_id"], "file_unique_id": pending["file_unique_id"], "created_at": now}
    existing = await titles.find_one({"title": {"$regex": f"^{__import__('re').escape(title)}$", "$options": "i"}, "active": {"$ne": False}})
    if existing:
        await titles.update_one({"_id": existing["_id"]}, {"$push": {"variants": variant}, "$set": {"updated_at": now, "category": category, "year": year}})
        result = f"Added {quality} as another quality for existing title: {existing['title']}."
    else:
        await titles.insert_one({"title": title, "category": category or "Movie", "year": year, "poster_url": "", "description": "", "variants": [variant], "active": True, "created_at": now, "updated_at": now, "source": "telegram"})
        result = f"Created catalogue title: {title} ({quality})."
    context.user_data.pop("pending_media", None)
    await update.message.reply_text(result + "\nOpen the website admin page to add a poster and description.")

def main():
    if not settings.bot_token:
        raise RuntimeError("BOT_TOKEN is required.")
    if not settings.admin_ids:
        raise RuntimeError("Set BOT_ADMIN_IDS to your numeric Telegram user ID before starting the bot.")
    app = Application.builder().token(settings.bot_token).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(CommandHandler("cancel", cancel))
    app.add_handler(MessageHandler(filters.Document.ALL | filters.VIDEO | filters.PHOTO, save_media))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, save_metadata))
    # Python 3.14 no longer creates a default event loop automatically.
    # Ensure one exists before python-telegram-bot starts polling.
    try:
        asyncio.get_event_loop()
    except RuntimeError:
        asyncio.set_event_loop(asyncio.new_event_loop())
    app.run_polling()

if __name__ == "__main__":
    main()
