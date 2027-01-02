import os
from dotenv import load_dotenv
load_dotenv()

class Settings:
    app_name = os.getenv("APP_NAME", "MovieHub")
    mongodb_uri = os.getenv("MONGODB_URI", "mongodb://localhost:27017")
    mongodb_database = os.getenv("MONGODB_DATABASE", "moviehub")
    bot_token = os.getenv("BOT_TOKEN", "")
    telegram_api_id = int(os.getenv("TELEGRAM_API_ID", "0") or "0")
    telegram_api_hash = os.getenv("TELEGRAM_API_HASH", "")
    telegram_session_string = os.getenv("TELEGRAM_SESSION_STRING", "")
    mini_app_url = os.getenv("MINI_APP_URL", "")
    tmdb_api_key = os.getenv("TMDB_API_KEY", "")
    imdb_scraper_url = os.getenv("IMDB_SCRAPER_URL", "").rstrip("/")
    omdb_api_key = os.getenv("OMDB_API_KEY", "")
    storage_channel_id = os.getenv("STORAGE_CHANNEL_ID", "")
    admin_ids = {int(x.strip()) for x in os.getenv("BOT_ADMIN_IDS", "").split(",") if x.strip()}
    admin_username = os.getenv("ADMIN_USERNAME", "admin")
    admin_password = os.getenv("ADMIN_PASSWORD", "change-this-password")
    session_secret = os.getenv("SESSION_SECRET", "change-this-long-random-secret")

    # Telegram caption text-cleaning options (comma-separated words, old=new rules).
    text_clean_enabled = os.getenv("TEXT_CLEAN_ENABLED", "true").lower() in ("1", "true", "yes", "on")
    text_remove_urls = os.getenv("TEXT_REMOVE_URLS", "true").lower() in ("1", "true", "yes", "on")
    text_remove_usernames = os.getenv("TEXT_REMOVE_USERNAMES", "true").lower() in ("1", "true", "yes", "on")
    text_remove_emojis = os.getenv("TEXT_REMOVE_EMOJIS", "true").lower() in ("1", "true", "yes", "on")
    text_remove_words = [x.strip() for x in os.getenv("TEXT_REMOVE_WORDS", "").split(",") if x.strip()]
    text_replace_rules = [x.strip() for x in os.getenv("TEXT_REPLACE_RULES", "").split(";") if "=" in x]

settings = Settings()
