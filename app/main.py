from contextlib import asynccontextmanager
from datetime import datetime, timezone
from hashlib import sha256
import hmac
import json
from urllib.parse import parse_qsl
from secrets import compare_digest
from fastapi import FastAPI, Request, HTTPException, Depends, Form
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.responses import RedirectResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from bson import ObjectId
from app.config import settings
from app.database import titles, download_events
from bot.main import start_bot, stop_bot

security = HTTPBasic()

def require_admin(credentials: HTTPBasicCredentials = Depends(security)):
    user_ok = compare_digest(credentials.username, settings.admin_username)
    pass_ok = compare_digest(credentials.password, settings.admin_password)
    if not (user_ok and pass_ok) or settings.admin_password == "change-this-password":
        raise HTTPException(status_code=401, detail="Invalid admin credentials or default password is still configured.", headers={"WWW-Authenticate": "Basic"})
    return credentials.username

@asynccontextmanager
async def lifespan(app):
    await titles.create_index("title")
    await titles.create_index("category")
    await download_events.create_index("created_at")
    await start_bot()
    try:
        yield
    finally:
        await stop_bot()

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

@app.get("/admin")
async def admin_dashboard(request: Request, username: str = Depends(require_admin)):
    total = await titles.count_documents({})
    active = await titles.count_documents({"active": {"$ne": False}})
    downloads = await download_events.count_documents({})
    recent = await titles.find({}).sort("created_at", -1).to_list(100)
    return templates.TemplateResponse("admin.html", {"request": request, "items": recent, "total": total, "active": active, "downloads": downloads, "app_name": settings.app_name})

@app.post("/admin/titles/create")
async def admin_create_title(username: str = Depends(require_admin), title: str = Form(...), category: str = Form("Movie"), year: str = Form(""), poster_url: str = Form(""), description: str = Form("")):
    title = title.strip()
    if not title:
        raise HTTPException(400, "Title is required")
    now = datetime.now(timezone.utc)
    await titles.insert_one({"title": title, "category": category.strip() or "Movie", "year": year.strip(), "poster_url": poster_url.strip(), "description": description.strip(), "variants": [], "active": True, "created_at": now, "updated_at": now, "source": "admin"})
    return RedirectResponse("/admin", status_code=303)

@app.post("/admin/titles/{title_id}/delete")
async def admin_delete_title(title_id: str, username: str = Depends(require_admin)):
    if not ObjectId.is_valid(title_id):
        raise HTTPException(404, "Not found")
    await titles.update_one({"_id": ObjectId(title_id)}, {"$set": {"active": False, "updated_at": datetime.now(timezone.utc)}})
    return RedirectResponse("/admin", status_code=303)


def verify_telegram_init_data(init_data: str):
    """Validate Telegram Mini App initData using the official Web App HMAC scheme."""
    if not settings.bot_token or not init_data:
        raise HTTPException(401, "Telegram authentication data is missing.")
    values = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = values.pop("hash", "")
    if not received_hash:
        raise HTTPException(401, "Invalid Telegram authentication data.")
    data_check_string = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
    secret_key = hmac.new(b"WebAppData", settings.bot_token.encode(), sha256).digest()
    calculated_hash = hmac.new(secret_key, data_check_string.encode(), sha256).hexdigest()
    if not hmac.compare_digest(calculated_hash, received_hash):
        raise HTTPException(401, "Telegram authentication check failed.")
    try:
        auth_date = int(values.get("auth_date", "0"))
        if abs(int(datetime.now(timezone.utc).timestamp()) - auth_date) > 86400:
            raise HTTPException(401, "Telegram authentication data has expired.")
        user = json.loads(values.get("user", "{}"))
    except (ValueError, json.JSONDecodeError):
        raise HTTPException(401, "Telegram user data is invalid.")
    return user


@app.get("/miniapp", response_class=HTMLResponse)
async def mini_app():
    from pathlib import Path
    return HTMLResponse(Path("app/templates/miniapp.html").read_text(encoding="utf-8"))


@app.get("/api/catalog")
async def api_catalog(q: str = "", category: str = ""):
    query = {"active": {"$ne": False}}
    if q.strip():
        query["title"] = {"$regex": q.strip(), "$options": "i"}
    if category.strip():
        query["category"] = category.strip()
    docs = await titles.find(query, {"title": 1, "category": 1, "year": 1, "poster_url": 1, "description": 1}).sort("created_at", -1).to_list(100)
    categories = await titles.distinct("category", {"active": {"$ne": False}})
    return {
        "items": [{
            "id": str(item["_id"]),
            "title": item.get("title", ""),
            "category": item.get("category", "Other"),
            "year": item.get("year", ""),
            "poster_url": item.get("poster_url", ""),
            "description": item.get("description", ""),
        } for item in docs],
        "categories": sorted([c for c in categories if c]),
    }


@app.get("/api/title/{title_id}")
async def api_title(title_id: str):
    if not ObjectId.is_valid(title_id):
        raise HTTPException(404, "Not found")
    item = await titles.find_one({"_id": ObjectId(title_id), "active": {"$ne": False}})
    if not item:
        raise HTTPException(404, "Not found")
    return {
        "id": str(item["_id"]),
        "title": item.get("title", ""),
        "category": item.get("category", "Other"),
        "year": item.get("year", ""),
        "poster_url": item.get("poster_url", ""),
        "description": item.get("description", ""),
        "variants": [{
            "id": v.get("id", ""),
            "quality": v.get("quality", "Original"),
            "file_name": v.get("file_name", "File"),
        } for v in item.get("variants", [])],
        "download_delivery_enabled": False,
    }


@app.post("/api/telegram/verify")
async def api_telegram_verify(request: Request):
    payload = await request.json()
    user = verify_telegram_init_data(str(payload.get("initData", "")))
    return {"ok": True, "user": {
        "id": user.get("id"),
        "first_name": user.get("first_name", ""),
        "username": user.get("username", ""),
        "photo_url": user.get("photo_url", ""),
    }}

@app.get("/health")
async def health():
    return {"status": "ok"}

@app.get("/download/{title_id}/{variant_id}")
async def download(title_id: str, variant_id: str):
    if not ObjectId.is_valid(title_id):
        raise HTTPException(404, "Not found")
    item = await titles.find_one({"_id": ObjectId(title_id), "active": {"$ne": False}})
    if not item:
        raise HTTPException(404, "Not found")
    variant = next((v for v in item.get("variants", []) if v.get("id") == variant_id), None)
    if not variant:
        raise HTTPException(404, "Download option not found")
    # Secure Telegram file delivery is a separate integration step.
    raise HTTPException(501, "Telegram download delivery is not configured yet.")
