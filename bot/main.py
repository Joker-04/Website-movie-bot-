import logging
from telegram.ext import Application, CommandHandler, MessageHandler, filters
from app.config import settings
from app.database import titles
logging.basicConfig(level=logging.INFO)

def is_admin(uid):
    return not settings.admin_ids or uid in settings.admin_ids

async def start(update, context):
    await update.message.reply_text("MovieHub bot is online. Use /help.")

async def help_command(update, context):
    await update.message.reply_text("/start - Start\n/help - Commands\n/stats - Catalogue count\nSend authorized media to copy it to the storage channel.")

async def stats(update, context):
    if not is_admin(update.effective_user.id):
        return await update.message.reply_text("Not authorized.")
    count = await titles.count_documents({"active": {"$ne": False}})
    await update.message.reply_text(f"Active titles: {count}")

async def save_media(update, context):
    if not is_admin(update.effective_user.id):
        return await update.message.reply_text("Not authorized.")
    if not settings.storage_channel_id:
        return await update.message.reply_text("Configure STORAGE_CHANNEL_ID first.")
    try:
        copied = await context.bot.copy_message(chat_id=int(settings.storage_channel_id), from_chat_id=update.effective_chat.id, message_id=update.message.message_id)
        await update.message.reply_text(f"Copied to storage channel. Message ID: {copied.message_id}. Catalogue indexing is not implemented yet.")
    except Exception:
        logging.exception("Telegram storage failed")
        await update.message.reply_text("Storage failed. Check channel ID and bot posting permissions.")

def main():
    if not settings.bot_token:
        raise RuntimeError("BOT_TOKEN is required.")
    app = Application.builder().token(settings.bot_token).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(MessageHandler(filters.Document.ALL | filters.VIDEO | filters.PHOTO, save_media))
    app.run_polling()

if __name__ == "__main__":
    main()
