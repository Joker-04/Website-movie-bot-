from motor.motor_asyncio import AsyncIOMotorClient
from app.config import settings

client = AsyncIOMotorClient(settings.mongodb_uri)
db = client[settings.mongodb_database]
titles = db["titles"]
download_events = db["download_events"]
index_state = db["index_state"]
index_reviews = db["index_reviews"]
