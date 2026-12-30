from contextlib import asynccontextmanager
from datetime import datetime, timezone
from secrets import compare_digest
from fastapi import FastAPI, Request, HTTPException, Depends, Form
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.responses import RedirectResponse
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
