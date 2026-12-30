# Website Movie Bot

A download-only catalogue website and Telegram admin bot for media you own, are licensed to distribute, or that is in the public domain.

## Stack
- FastAPI website
- MongoDB metadata store
- Telegram channel storage
- Telegram admin bot
- Responsive dark frontend

## Setup
1. Create a MongoDB database and a Telegram storage channel.
2. Add the bot as an administrator with permission to post messages.
3. Copy `.env.example` to `.env` and configure secrets.
4. Install dependencies with `pip install -r requirements.txt`.
5. Run the combined website and bot with `uvicorn app.main:app --host 0.0.0.0 --port 8000`. FastAPI starts Telegram polling in the same process.

Only upload or distribute content you own, are licensed to distribute, or that is public domain. Never commit `.env`, bot tokens, API hashes, or Telegram session strings.

This is the initial project foundation; Telegram-backed download delivery and full admin workflows are staged for subsequent implementation and testing.

## Admin dashboard and bot upload flow
- Open `/admin` on the deployed site; the browser prompts for HTTP Basic credentials.
- Set strong `ADMIN_USERNAME` and `ADMIN_PASSWORD` values. The dashboard refuses the sample default password.
- Set `BOT_ADMIN_IDS` to a comma-separated list of numeric Telegram user IDs. The bot refuses to start if this is empty.
- Add the bot as an administrator in `STORAGE_CHANNEL_ID` with permission to post messages.
- Send a media item to the bot, then reply with metadata in this exact format: `Title | Category | Year | Quality`.
- When the title already exists (case-insensitive exact title match), the new quality is added as a variant; otherwise a new catalogue title is created.
- Supported category labels include Movie, TV Series, Anime, Documentary and Other.

## Current milestone limitations
This commit adds the first admin catalogue dashboard and Telegram media-to-catalogue workflow. The bot copies incoming media into the configured channel and stores the Telegram channel message reference in MongoDB. The public download endpoint is intentionally not enabled yet; Telegram-backed file delivery, robust series/season/episode management, poster metadata lookup, complete edit/variant deletion tools, and detailed analytics still require implementation and testing. Do not advertise downloads as operational until that delivery layer is complete.


## Combined Koyeb website, admin bot and Telegram Mini App
Run one Koyeb Web Service with:
`uvicorn app.main:app --host 0.0.0.0 --port $PORT`

The FastAPI lifespan starts the admin bot polling process in the same service. Keep one Koyeb instance/replica to avoid competing Telegram polling workers.

Configure `MINI_APP_URL=https://YOUR-KOYEB-DOMAIN/miniapp` after the service has a public HTTPS URL. The bot's `/start` reply displays a **Browse MovieEra** Web App button. You can also configure the same HTTPS URL as the bot's Main Mini App in BotFather.

Public user routes:
- `/miniapp` - Telegram Mini App interface
- `/api/catalog` - catalogue search and categories
- `/api/title/{id}` - title details and quality metadata
- `/api/telegram/verify` - validates Telegram Mini App initData

The Mini App validates Telegram initData server-side. Catalogue and title information is intentionally public. Admin upload handlers remain restricted to `BOT_ADMIN_IDS`.

**Not yet complete:** secure Telegram-backed download delivery. The website download route still returns HTTP 501, and the Mini App displays quality options as unavailable until that feature is implemented and tested. Only distribute content you own, are licensed to distribute, or that is public domain.
