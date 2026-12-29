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
5. Run the website with `uvicorn app.main:app --host 0.0.0.0 --port 8000`.
6. Run the bot separately with `python -m bot.main`.

Only upload or distribute content you own, are licensed to distribute, or that is public domain. Never commit `.env`, bot tokens, API hashes, or Telegram session strings.

This is the initial project foundation; Telegram-backed download delivery and full admin workflows are staged for subsequent implementation and testing.
