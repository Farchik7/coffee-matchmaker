import hashlib
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from database import (
    DB_PATH,
    DEFAULT_PROFILE,
    PRIMARY_ADMIN_EMAIL,
    create_user,
    get_audit_log,
    get_user_by_email,
    get_user_by_id,
    get_user_state,
    init_db,
    list_catalog_records,
    list_users_for_admin,
    save_interaction,
    seed_catalog_if_empty,
    set_catalog_item_status,
    set_user_role,
    update_user_profile,
    upsert_catalog_item,
)
from ml_engine import evaluate_profiles, rank_catalog

BASE_DIR = Path(__file__).resolve().parent
CATALOG_PATH = BASE_DIR / "catalog.json"
INDEX_PATH = BASE_DIR / "index.html"


def load_seed_catalog() -> list[dict[str, Any]]:
    if CATALOG_PATH.exists():
        data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
        if isinstance(data, list) and data:
            return data
    return []


def load_catalog(include_non_published: bool = False) -> list[dict[str, Any]]:
    records = list_catalog_records(include_non_published=include_non_published)
    if records:
        return records
    return load_seed_catalog()


def hash_password(password: str) -> str:
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


def _require_actor(actor_id: int | None, allowed_roles: set[str]) -> dict[str, Any]:
    if actor_id is None:
        raise HTTPException(status_code=401, detail="Потрібна авторизація")
    actor = get_user_by_id(actor_id)
    if not actor:
        raise HTTPException(status_code=404, detail="Користувача не знайдено")
    if actor.get("role") not in allowed_roles:
        raise HTTPException(status_code=403, detail="Недостатньо прав для цієї дії")
    return actor


app = FastAPI(title="Coffee Matchmaker API", version="1.3.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def on_startup() -> None:
    init_db()
    seed_catalog_if_empty(load_seed_catalog())

    admin_email = PRIMARY_ADMIN_EMAIL
    admin_hash = hash_password("admin")
    existing = get_user_by_email(admin_email)
    if not existing:
        user = create_user(
            email=admin_email,
            name="Вадим",
            password_hash=admin_hash,
            role="admin",
        )
        update_user_profile(user["id"], DEFAULT_PROFILE)
    else:
        from database import get_connection
        with get_connection() as conn:
            conn.execute(
                "UPDATE users SET role = 'admin', password_hash = ? WHERE email = ?",
                (admin_hash, admin_email),
            )
            conn.commit()


class AuthPayload(BaseModel):
    email: str
    password: str
    name: str | None = None
    role: str | None = None


class ProfilePayload(BaseModel):
    user_id: int
    acidity: float = Field(ge=0, le=10)
    bitterness: float = Field(ge=0, le=10)
    roast: float = Field(ge=0, le=10)
    method: str = "V60"
    decaf: bool = False


class InteractionPayload(BaseModel):
    user_id: int
    item_id: str
    rating: int | None = Field(default=None, ge=1, le=5)
    toggle_favorite: bool = False
    toggle_dislike: bool = False
    saved_recipe: str | None = None


class RecommendPayload(BaseModel):
    user_id: int | None = None
    profile: dict[str, Any] | None = None
    ratings: dict[str, int] = {}
    dislikes: list[str] = []
    fallback_mode: bool = False


class CatalogUpsertPayload(BaseModel):
    actor_id: int
    id: str | None = None
    name: str = ""
    origin: str = ""
    notes: str = ""
    species: str = "Арабіка"
    roast_level: float | None = Field(default=None, ge=0, le=10)
    acidity: float | None = Field(default=None, ge=0, le=10)
    bitterness: float | None = Field(default=None, ge=0, le=10)
    body: float | None = Field(default=7.0, ge=0, le=10)
    aroma: float | None = Field(default=7.5, ge=0, le=10)
    methods: list[str] = []
    decaf: bool = False
    popularity: float = Field(default=80.0, ge=0, le=100)
    price: float | None = Field(default=None, gt=0, le=100000)
    description: str = ""
    recipes: dict[str, Any] | None = None
    status: str = "draft"


class CatalogStatusPayload(BaseModel):
    actor_id: int
    status: str
    review_comment: str | None = None


class RoleChangePayload(BaseModel):
    actor_id: int
    role: str


@app.get("/")
def serve_frontend():
    if INDEX_PATH.exists():
        return FileResponse(INDEX_PATH)
    return {"message": "Coffee Matchmaker API is running. Open /docs for Swagger UI."}


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "db_initialized": DB_PATH.exists()}


@app.get("/api/catalog")
def get_catalog(include_all: bool = False) -> dict[str, Any]:
    items = load_catalog(include_non_published=include_all)
    return {"count": len(items), "items": items}


@app.get("/api/ml/metrics")
def ml_metrics() -> dict[str, Any]:
    return evaluate_profiles(load_catalog(include_non_published=False))


@app.post("/api/auth/register")
def register(payload: AuthPayload) -> dict[str, Any]:
    if not payload.email or not payload.password:
        raise HTTPException(status_code=400, detail="Email і пароль обов'язкові")
    if get_user_by_email(payload.email):
        raise HTTPException(status_code=409, detail="Користувач з таким email уже існує")
    requested_role = payload.role if payload.role in {"user", "editor"} else "user"
    user = create_user(
        email=payload.email,
        name=payload.name or "",
        password_hash=hash_password(payload.password),
        role=requested_role,
    )
    return get_user_state(user["id"])


@app.post("/api/auth/login")
def login(payload: AuthPayload) -> dict[str, Any]:
    user = get_user_by_email(payload.email)
    if not user or user["password_hash"] != hash_password(payload.password):
        raise HTTPException(status_code=401, detail="Невірний email або пароль")
    return get_user_state(user["id"])


@app.get("/api/users/{user_id}")
def user_state(user_id: int) -> dict[str, Any]:
    try:
        return get_user_state(user_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.post("/api/profile")
def save_profile(payload: ProfilePayload) -> dict[str, Any]:
    profile_data = {
        "acidity": payload.acidity,
        "bitterness": payload.bitterness,
        "roast": payload.roast,
        "method": payload.method,
        "decaf": payload.decaf,
    }
    update_user_profile(payload.user_id, profile_data)
    return get_user_state(payload.user_id)


@app.post("/api/interact")
def interact(payload: InteractionPayload) -> dict[str, Any]:
    return save_interaction(
        user_id=payload.user_id,
        item_id=payload.item_id,
        rating=payload.rating,
        toggle_favorite=payload.toggle_favorite,
        toggle_dislike=payload.toggle_dislike,
        saved_recipe=payload.saved_recipe,
    )


@app.post("/api/recommend")
def recommend(payload: RecommendPayload) -> dict[str, Any]:
    catalog = load_catalog(include_non_published=False)
    profile = dict(DEFAULT_PROFILE)
    ratings = dict(payload.ratings or {})
    dislikes = list(payload.dislikes or [])

    if payload.user_id is not None:
        try:
            u_state = get_user_state(payload.user_id)
            profile.update(u_state["profile"])
            ratings = {**u_state["ratings"], **ratings}
            dislikes = list(dict.fromkeys([*u_state["dislikes"], *dislikes]))
        except ValueError:
            pass

    if payload.profile:
        profile.update(payload.profile)

    ranked = rank_catalog(
        catalog=catalog,
        profile=profile,
        ratings=ratings,
        dislikes=dislikes,
        fallback_mode=payload.fallback_mode,
    )
    return {"profile": profile, "items": ranked}


@app.get("/api/admin/workspace")
def admin_workspace(
    actor_id: int,
    limit: int = 60,
    user_q: str = "",
    user_role: str = "all",
    user_limit: int = 50,
) -> dict[str, Any]:
    actor = _require_actor(actor_id, {"editor", "admin"})
    all_items = load_catalog(include_non_published=True)
    if actor["role"] == "editor":
        actor_email = str(actor.get("email") or "").strip().lower()
        items = [
            it for it in all_items
            if (it.get("created_by_id") is not None and int(it["created_by_id"]) == int(actor["id"]))
            or str(it.get("created_by_email") or "").strip().lower() == actor_email
        ]
    else:
        items = all_items

    users_page = (
        list_users_for_admin(search_query=user_q, role_filter=user_role, limit=user_limit)
        if actor["role"] == "admin"
        else {"items": [], "total_all": 0, "total_matched": 0, "limit": user_limit}
    )
    audit = get_audit_log(limit=limit) if actor["role"] == "admin" else []
    dictionaries = {
        "origins": sorted(
            {str(x.get("origin") or x.get("country") or "").strip() for x in all_items if str(x.get("origin") or x.get("country") or "").strip()}
            | {"Ефіопія", "Кенія", "Колумбія", "Бразилія", "Перу", "Гватемала", "Коста-Рика", "Італія (купаж)"}
        ),
        "species": ["Арабіка", "Робуста"],
        "methods": ["V60", "Аеропрес", "Еспресо"],
        "notes_presets": [
            "Жасмин, бергамот, персик",
            "Чорна смородина, грейпфрут",
            "Червоне яблуко, карамель, молочний шоколад",
            "Лісовий горіх, какао, нуга",
            "Темний шоколад, апельсинова цедра, спеції",
        ],
        "roast_presets": [
            {"label": "Світле (3.5)", "value": 3.5},
            {"label": "Середнє (5.0)", "value": 5.0},
            {"label": "Середньо-темне (6.5)", "value": 6.5},
            {"label": "Темне (8.5)", "value": 8.5},
        ],
    }
    return {
        "actor": {"id": actor["id"], "email": actor["email"], "name": actor["name"], "role": actor["role"]},
        "items": items,
        "users": users_page["items"],
        "users_meta": {
            "total_all": users_page["total_all"],
            "total_matched": users_page["total_matched"],
            "limit": users_page["limit"],
        },
        "audit_log": audit,
        "dictionaries": dictionaries,
    }


@app.get("/api/admin/users")
def admin_search_users(
    actor_id: int,
    q: str = "",
    role: str = "all",
    limit: int = 50,
) -> dict[str, Any]:
    _require_actor(actor_id, {"admin"})
    return list_users_for_admin(search_query=q, role_filter=role, limit=limit)


@app.post("/api/admin/catalog")
def admin_upsert_catalog(payload: CatalogUpsertPayload) -> dict[str, Any]:
    actor = _require_actor(payload.actor_id, {"editor", "admin"})
    item_dict: dict[str, Any] = {
        "id": payload.id,
        "name": payload.name.strip(),
        "origin": payload.origin.strip(),
        "notes": payload.notes.strip(),
        "species": payload.species.strip() or "Арабіка",
        "roast_level": payload.roast_level,
        "acidity": payload.acidity,
        "bitterness": payload.bitterness,
        "body": payload.body,
        "aroma": payload.aroma,
        "methods": payload.methods or [],
        "decaf": bool(payload.decaf),
        "popularity": float(payload.popularity),
        "description": payload.description.strip(),
    }
    if payload.price is not None:
        item_dict["price"] = float(payload.price)
    if payload.recipes:
        item_dict["recipes"] = payload.recipes
    try:
        saved = upsert_catalog_item(item_dict, status=payload.status, actor=actor)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"item": saved}


@app.post("/api/admin/catalog/{item_id}/status")
def admin_change_status(item_id: str, payload: CatalogStatusPayload) -> dict[str, Any]:
    actor = _require_actor(payload.actor_id, {"editor", "admin"})
    try:
        updated = set_catalog_item_status(
            item_id=item_id,
            new_status=payload.status,
            actor=actor,
            review_comment=payload.review_comment,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"item": updated}


@app.post("/api/admin/users/{target_user_id}/role")
def admin_change_role(target_user_id: int, payload: RoleChangePayload) -> dict[str, Any]:
    actor = _require_actor(payload.actor_id, {"admin"})
    try:
        updated_user = set_user_role(target_user_id=target_user_id, new_role=payload.role, actor=actor)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"user": updated_user["user"]}
