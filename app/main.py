from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from bson import ObjectId
from app.config import settings
from app.database import titles, download_events

@asynccontextmanager
async def lifespan(app):
    await titles.create_index("title")
    await titles.create_index("category")
    await download_events.create_index("created_at")
    yield

app = FastAPI(title=settings.app_name, lifespan=lifespan)
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="app/templates")

@app.get("/")
async def home(request: Request, q: str = "", category: str = ""):
    query = {"active": {"$ne": False}}
    if q:
        query["title"] = {"$regex": q, "$options": "i"}
    if category:
        query["category"] = category
    items = await titles.find(query).sort("created_at", -1).to_list(100)
    categories = await titles.distinct("category", {"active": {"$ne": False}})
    return templates.TemplateResponse("index.html", {"request": request, "items": items, "categories": categories, "q": q, "app_name": settings.app_name})

@app.get("/title/{title_id}")
async def detail(request: Request, title_id: str):
    if not ObjectId.is_valid(title_id):
        raise HTTPException(404, "Not found")
    item = await titles.find_one({"_id": ObjectId(title_id), "active": {"$ne": False}})
    if not item:
        raise HTTPException(404, "Not found")
    return templates.TemplateResponse("detail.html", {"request": request, "item": item, "app_name": settings.app_name})

@app.get("/health")
async def health():
    return {"status": "ok"}

@app.get("/download/{title_id}/{variant_id}")
async def download(title_id: str, variant_id: str):
    raise HTTPException(501, "Telegram download delivery is not configured yet.")
