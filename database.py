import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DB_PATH = Path(__file__).resolve().parent / "coffee.db"
PRIMARY_ADMIN_EMAIL = "vadim.farbatyuk@gmail.com"

DEFAULT_PROFILE: dict[str, Any] = {
    "acidity": 5.0,
    "bitterness": 5.0,
    "roast": 5.0,
    "method": "V60",
    "decaf": False,
}

VALID_ROLES = {"user", "editor", "admin"}
VALID_STATUSES = {"draft", "pending_review", "published", "rejected", "archived"}
VALID_METHODS = {"V60", "Аеропрес", "Еспресо"}
VALID_SPECIES = {"Арабіка", "Робуста"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    cols = [r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db() -> None:
    with get_connection() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                profile_json TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user'
            )
            """
        )
        _ensure_column(conn, "users", "role", "TEXT NOT NULL DEFAULT 'user'")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS interactions (
                user_id INTEGER NOT NULL,
                item_id TEXT NOT NULL,
                rating INTEGER,
                is_favorite INTEGER NOT NULL DEFAULT 0,
                is_dislike INTEGER NOT NULL DEFAULT 0,
                saved_recipe TEXT,
                PRIMARY KEY (user_id, item_id),
                FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS saved_recipes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                item_id TEXT NOT NULL,
                recipe_label TEXT NOT NULL,
                method TEXT NOT NULL DEFAULT 'V60',
                created_at TEXT NOT NULL,
                UNIQUE (user_id, recipe_label),
                FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS catalog_items (
                id TEXT PRIMARY KEY,
                data_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'published',
                updated_at TEXT NOT NULL,
                updated_by TEXT NOT NULL DEFAULT 'system',
                created_by_id INTEGER,
                created_by_email TEXT NOT NULL DEFAULT 'system',
                review_comment TEXT NOT NULL DEFAULT ''
            )
            """
        )
        _ensure_column(conn, "catalog_items", "created_by_id", "INTEGER")
        _ensure_column(conn, "catalog_items", "created_by_email", "TEXT NOT NULL DEFAULT 'system'")
        _ensure_column(conn, "catalog_items", "review_comment", "TEXT NOT NULL DEFAULT ''")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS catalog_audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id TEXT NOT NULL,
                item_name TEXT NOT NULL,
                action TEXT NOT NULL,
                actor_id INTEGER,
                actor_email TEXT NOT NULL,
                actor_role TEXT NOT NULL,
                details TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )

        legacy_rows = conn.execute(
            "SELECT user_id, item_id, saved_recipe FROM interactions WHERE saved_recipe IS NOT NULL AND TRIM(saved_recipe) != ''"
        ).fetchall()
        for r in legacy_rows:
            label = str(r["saved_recipe"]).strip()
            method = label.split(" · ")[1].strip() if " · " in label else "V60"
            conn.execute(
                """
                INSERT OR IGNORE INTO saved_recipes (user_id, item_id, recipe_label, method, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (r["user_id"], str(r["item_id"]), label, method, _now_iso()),
            )

        conn.commit()


def seed_catalog_if_empty(default_items: list[dict[str, Any]]) -> None:
    with get_connection() as conn:
        count = conn.execute("SELECT COUNT(*) AS cnt FROM catalog_items").fetchone()["cnt"]
        if count == 0 and default_items:
            now = _now_iso()
            for item in default_items:
                item_id = str(item["id"])
                status = item.get("status") if item.get("status") in VALID_STATUSES else "published"
                conn.execute(
                    """
                    INSERT OR IGNORE INTO catalog_items
                        (id, data_json, status, updated_at, updated_by, created_by_id, created_by_email, review_comment)
                    VALUES (?, ?, ?, ?, ?, NULL, 'system', '')
                    """,
                    (item_id, json.dumps(item, ensure_ascii=False), status, now, "seed"),
                )
            conn.commit()


def validate_catalog_ranges(item: dict[str, Any]) -> list[str]:
    """Перевіряє коректність діапазонів числових та довідникових полів (незалежно від статусу)."""
    errors: list[str] = []

    scale_fields = [
        ("acidity", "Кислотність"),
        ("bitterness", "Гіркота"),
        ("roast_level", "Обсмаження"),
        ("body", "Тіло"),
        ("aroma", "Аромат"),
    ]
    for key, label in scale_fields:
        val = item.get(key)
        if val is not None:
            try:
                num = float(val)
            except (TypeError, ValueError):
                errors.append(f"{label} має бути числом від 0 до 10")
                continue
            if not (0.0 <= num <= 10.0):
                errors.append(f"{label} має бути в межах 0–10 (вказано {num:g})")

    price = item.get("price")
    if price is not None:
        try:
            p_num = float(price)
            if p_num <= 0 or p_num > 100000:
                errors.append(f"Ціна має бути в межах 1–100 000 ₴ (вказано {p_num:g})")
        except (TypeError, ValueError):
            errors.append("Ціна має бути коректним числом")

    popularity = item.get("popularity")
    if popularity is not None:
        try:
            pop_num = float(popularity)
            if not (0.0 <= pop_num <= 100.0):
                errors.append("Популярність має бути в межах 0–100")
        except (TypeError, ValueError):
            errors.append("Популярність має бути числом")

    species = str(item.get("species") or "").strip()
    if species and species not in VALID_SPECIES:
        errors.append(f"Невідомий вид зерна: {species}")

    methods = item.get("methods")
    if methods is not None:
        if not isinstance(methods, list):
            errors.append("Методи заварювання мають бути списком")
        else:
            invalid_m = [m for m in methods if m not in VALID_METHODS]
            if invalid_m:
                errors.append(f"Непідтримувані методи: {', '.join(map(str, invalid_m))}")

    return errors


def get_missing_required_fields(item: dict[str, Any]) -> list[str]:
    missing: list[str] = []
    if not str(item.get("name") or "").strip():
        missing.append("Назва лоту")
    if not str(item.get("origin") or item.get("country") or "").strip():
        missing.append("Походження / Країна")
    methods = item.get("methods") or []
    if not isinstance(methods, list) or len(methods) == 0:
        missing.append("Метод заварювання")
    has_taste = (
        item.get("acidity") is not None
        and item.get("bitterness") is not None
        and (item.get("roast_level") is not None or item.get("roast") is not None)
    )
    if not has_taste:
        missing.append("Смакові характеристики (кислотність / гіркота / обсмаження)")
    return missing


def has_taste_profile(item: dict[str, Any]) -> bool:
    acidity = item.get("acidity")
    bitterness = item.get("bitterness")
    roast = item.get("roast_level") if item.get("roast_level") is not None else item.get("roast")
    return acidity is not None and bitterness is not None and roast is not None


def _hydrate_catalog_row(r: sqlite3.Row) -> dict[str, Any]:
    data = json.loads(r["data_json"])
    data["id"] = str(r["id"])
    data["status"] = r["status"]
    data["updated_at"] = r["updated_at"]
    data["updated_by"] = r["updated_by"]
    data["created_by_id"] = r["created_by_id"]
    data["created_by_email"] = r["created_by_email"] or "system"
    data["review_comment"] = r["review_comment"] or ""
    data["missing_fields"] = get_missing_required_fields(data)
    data["has_taste"] = has_taste_profile(data)
    return data


def list_catalog_records(include_non_published: bool = False) -> list[dict[str, Any]]:
    with get_connection() as conn:
        if include_non_published:
            rows = conn.execute(
                """
                SELECT id, data_json, status, updated_at, updated_by, created_by_id, created_by_email, review_comment
                FROM catalog_items
                ORDER BY
                    CASE status
                        WHEN 'pending_review' THEN 0
                        WHEN 'rejected' THEN 1
                        WHEN 'draft' THEN 2
                        WHEN 'published' THEN 3
                        ELSE 4
                    END,
                    rowid DESC
                """
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, data_json, status, updated_at, updated_by, created_by_id, created_by_email, review_comment
                FROM catalog_items
                WHERE status = 'published'
                ORDER BY rowid ASC
                """
            ).fetchall()

    return [_hydrate_catalog_row(r) for r in rows]


def get_catalog_record(item_id: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT id, data_json, status, updated_at, updated_by, created_by_id, created_by_email, review_comment
            FROM catalog_items
            WHERE id = ?
            """,
            (str(item_id),),
        ).fetchone()
        if not row:
            return None
        return _hydrate_catalog_row(row)


def _log_audit(
    conn: sqlite3.Connection,
    item_id: str,
    item_name: str,
    action: str,
    actor: dict[str, Any] | None,
    details: str,
) -> None:
    actor_id = actor.get("id") if actor else None
    actor_email = (actor.get("email") if actor else None) or "system"
    actor_role = (actor.get("role") if actor else None) or "system"
    conn.execute(
        """
        INSERT INTO catalog_audit_log
            (item_id, item_name, action, actor_id, actor_email, actor_role, details, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (str(item_id), item_name, action, actor_id, actor_email, actor_role, details, _now_iso()),
    )


def _is_item_owner(existing: sqlite3.Row, actor: dict[str, Any]) -> bool:
    actor_id = actor.get("id")
    actor_email = str(actor.get("email") or "").strip().lower()
    if existing["created_by_id"] is not None and actor_id is not None:
        return int(existing["created_by_id"]) == int(actor_id)
    owner_email = str(existing["created_by_email"] or "").strip().lower()
    return bool(actor_email and owner_email and owner_email == actor_email)


def upsert_catalog_item(
    item_data: dict[str, Any],
    status: str = "draft",
    actor: dict[str, Any] | None = None,
    action_override: str | None = None,
    review_comment: str | None = None,
) -> dict[str, Any]:
    actor_role = (actor.get("role") if actor else None) or "admin"
    norm_status = status if status in VALID_STATUSES else "draft"

    # Editors cannot directly publish, reject, or archive; submitting sends to admin moderation ('pending_review')
    if actor_role == "editor":
        if norm_status == "published":
            norm_status = "pending_review"
        elif norm_status in {"archived", "rejected"}:
            raise ValueError("Редактор не може відхиляти чи архівувати позиції — це право має лише адміністратор.")

    # Always validate numeric & reference ranges (even for drafts!)
    range_errors = validate_catalog_ranges(item_data)
    if range_errors:
        raise ValueError("Помилка валідації: " + "; ".join(range_errors))

    item_id = str(item_data.get("id") or "").strip()
    if not item_id:
        slug = "".join(ch.lower() if ch.isalnum() else "-" for ch in str(item_data.get("name") or "lot")).strip("-")
        item_id = f"{slug or 'lot'}-{int(datetime.now(timezone.utc).timestamp())}"

    clean_item = dict(item_data)
    clean_item["id"] = item_id
    clean_item["status"] = norm_status

    missing = get_missing_required_fields(clean_item)
    if norm_status in {"published", "pending_review"} and missing:
        verb = "опублікувати" if norm_status == "published" else "відправити на перевірку"
        raise ValueError(f"Неможливо {verb} позицію. Не заповнено: {', '.join(missing)}")

    now = _now_iso()
    actor_id = actor.get("id") if actor else None
    actor_label = (actor.get("email") if actor else None) or "editor"

    with get_connection() as conn:
        existing = conn.execute(
            "SELECT status, created_by_id, created_by_email, review_comment FROM catalog_items WHERE id = ?",
            (item_id,),
        ).fetchone()

        if existing:
            if actor_role == "editor":
                if not _is_item_owner(existing, actor or {}):
                    raise ValueError("Редактор може змінювати лише власні чернетки та пропозиції.")
                if existing["status"] in {"published", "archived"}:
                    raise ValueError("Опубліковану або архівну позицію може змінювати лише адміністратор.")

            owner_id = existing["created_by_id"] if existing["created_by_id"] is not None else actor_id
            owner_email = existing["created_by_email"] if existing["created_by_email"] not in (None, "", "system") else actor_label
            final_comment = review_comment if review_comment is not None else (existing["review_comment"] or "")
        else:
            owner_id = actor_id
            owner_email = actor_label
            final_comment = review_comment if review_comment is not None else ""

        if norm_status in {"pending_review", "published"} and review_comment is None:
            final_comment = ""

        clean_item["created_by_id"] = owner_id
        clean_item["created_by_email"] = owner_email
        clean_item["review_comment"] = final_comment

        conn.execute(
            """
            INSERT INTO catalog_items
                (id, data_json, status, updated_at, updated_by, created_by_id, created_by_email, review_comment)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                data_json = excluded.data_json,
                status = excluded.status,
                updated_at = excluded.updated_at,
                updated_by = excluded.updated_by,
                created_by_id = excluded.created_by_id,
                created_by_email = excluded.created_by_email,
                review_comment = excluded.review_comment
            """,
            (
                item_id,
                json.dumps(clean_item, ensure_ascii=False),
                norm_status,
                now,
                actor_label,
                owner_id,
                owner_email,
                final_comment,
            ),
        )
        default_action = (
            "submit_review"
            if norm_status == "pending_review"
            else (
                "publish"
                if norm_status == "published"
                else ("reject" if norm_status == "rejected" else ("update" if existing else "create_draft"))
            )
        )
        action = action_override or default_action
        details = f"Статус: {norm_status}"
        if final_comment:
            details += f" · Коментар: {final_comment}"
        if missing:
            details += f"; незаповнені поля: {', '.join(missing)}"
        _log_audit(
            conn,
            item_id=item_id,
            item_name=str(clean_item.get("name") or item_id),
            action=action,
            actor=actor,
            details=details,
        )
        conn.commit()

    record = get_catalog_record(item_id)
    assert record is not None
    return record


def set_catalog_item_status(
    item_id: str,
    new_status: str,
    actor: dict[str, Any] | None = None,
    review_comment: str | None = None,
) -> dict[str, Any]:
    if new_status not in VALID_STATUSES:
        raise ValueError("Некоректний статус позиції")
    actor_role = (actor.get("role") if actor else None) or "admin"
    current = get_catalog_record(item_id)
    if not current:
        raise ValueError("Позицію каталогу не знайдено")

    if actor_role == "editor":
        is_owner = (
            (current.get("created_by_id") is not None and actor and current.get("created_by_id") == actor.get("id"))
            or (actor and str(current.get("created_by_email") or "").lower() == str(actor.get("email") or "").lower())
        )
        if not is_owner:
            raise ValueError("Редактор може керувати статусом лише власних позицій.")
        if new_status not in {"draft", "pending_review"}:
            raise ValueError("Схвалювати, відхиляти або архівувати позиції може лише адміністратор.")
        if current.get("status") in {"published", "archived"}:
            raise ValueError("Опубліковану або архівну позицію може змінювати лише адміністратор.")

    updated = dict(current)
    updated["status"] = new_status
    action_map = {
        "published": "publish",
        "archived": "archive",
        "rejected": "reject",
        "pending_review": "submit_review",
        "draft": "return_to_draft" if review_comment else "draft",
    }
    return upsert_catalog_item(
        updated,
        status=new_status,
        actor=actor,
        action_override=action_map.get(new_status, new_status),
        review_comment=review_comment,
    )


def get_audit_log(limit: int = 50) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, item_id, item_name, action, actor_id, actor_email, actor_role, details, created_at
            FROM catalog_audit_log
            ORDER BY id DESC
            LIMIT ?
            """,
            (max(1, min(200, int(limit))),),
        ).fetchall()
    return [dict(r) for r in rows]


def get_user_by_id(user_id: int) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT id, email, name, password_hash, profile_json, role FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "email": row["email"],
            "name": row["name"],
            "password_hash": row["password_hash"],
            "profile": json.loads(row["profile_json"]),
            "role": row["role"] if row["role"] in VALID_ROLES else "user",
        }


def get_user_by_email(email: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT id, email, name, password_hash, profile_json, role FROM users WHERE email = ?",
            (email.strip().lower(),),
        ).fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "email": row["email"],
            "name": row["name"],
            "password_hash": row["password_hash"],
            "profile": json.loads(row["profile_json"]),
            "role": row["role"] if row["role"] in VALID_ROLES else "user",
        }


def create_user(email: str, name: str, password_hash: str, role: str = "user") -> dict[str, Any]:
    norm_email = email.strip().lower()
    clean_name = name.strip() or norm_email.split("@")[0]
    norm_role = role if role in VALID_ROLES else "user"
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO users (email, name, password_hash, profile_json, role) VALUES (?, ?, ?, ?, ?)",
            (norm_email, clean_name, password_hash, json.dumps(DEFAULT_PROFILE), norm_role),
        )
        conn.commit()
    user = get_user_by_email(norm_email)
    assert user is not None
    return user


def list_users_for_admin(
    search_query: str = "",
    role_filter: str = "all",
    limit: int = 50,
) -> dict[str, Any]:
    q = str(search_query or "").strip().lower()
    rf = str(role_filter or "all").strip().lower()
    safe_limit = max(1, min(200, int(limit)))

    where_clauses: list[str] = []
    params: list[Any] = []

    if rf in VALID_ROLES:
        where_clauses.append("role = ?")
        params.append(rf)

    if q:
        where_clauses.append("(LOWER(email) LIKE ? OR LOWER(name) LIKE ? OR CAST(id AS TEXT) = ?)")
        like_pat = f"%{q}%"
        params.extend([like_pat, like_pat, q])

    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

    with get_connection() as conn:
        total_all = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()["cnt"]
        total_matched = conn.execute(
            f"SELECT COUNT(*) AS cnt FROM users {where_sql}",
            params,
        ).fetchone()["cnt"]
        rows = conn.execute(
            f"""
            SELECT id, email, name, role
            FROM users
            {where_sql}
            ORDER BY
                CASE role WHEN 'admin' THEN 0 WHEN 'editor' THEN 1 ELSE 2 END,
                id ASC
            LIMIT ?
            """,
            [*params, safe_limit],
        ).fetchall()

    items = [
        {
            "id": r["id"],
            "email": r["email"],
            "name": r["name"],
            "role": r["role"] if r["role"] in VALID_ROLES else "user",
            "is_primary_admin": str(r["email"]).strip().lower() == PRIMARY_ADMIN_EMAIL,
        }
        for r in rows
    ]
    return {
        "items": items,
        "total_all": int(total_all),
        "total_matched": int(total_matched),
        "limit": safe_limit,
    }


def set_user_role(target_user_id: int, new_role: str, actor: dict[str, Any] | None = None) -> dict[str, Any]:
    if new_role not in VALID_ROLES:
        raise ValueError("Недопустима роль")
    if actor and int(actor.get("id", -1)) == int(target_user_id):
        raise ValueError("Адміністратор не може змінювати власну роль.")
    with get_connection() as conn:
        target = conn.execute("SELECT id, email, name, role FROM users WHERE id = ?", (target_user_id,)).fetchone()
        if not target:
            raise ValueError("Користувача не знайдено")
        if str(target["email"]).strip().lower() == PRIMARY_ADMIN_EMAIL and new_role != "admin":
            raise ValueError("Неможливо понизити роль головного адміністратора.")
        old_role = target["role"]
        conn.execute("UPDATE users SET role = ? WHERE id = ?", (new_role, target_user_id))
        _log_audit(
            conn,
            item_id=f"user-{target_user_id}",
            item_name=target["email"],
            action="role_change",
            actor=actor,
            details=f"Роль змінено: {old_role} → {new_role}",
        )
        conn.commit()
    return get_user_state(target_user_id)


def update_user_profile(user_id: int, profile: dict[str, Any]) -> None:
    with get_connection() as conn:
        conn.execute(
            "UPDATE users SET profile_json = ? WHERE id = ?",
            (json.dumps(profile), user_id),
        )
        conn.commit()


def get_user_state(user_id: int) -> dict[str, Any]:
    with get_connection() as conn:
        user_row = conn.execute(
            "SELECT id, email, name, profile_json, role FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if not user_row:
            raise ValueError(f"User {user_id} not found")
        rows = conn.execute(
            """
            SELECT item_id, rating, is_favorite, is_dislike, saved_recipe
            FROM interactions
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchall()
        rec_rows = conn.execute(
            """
            SELECT item_id, recipe_label, method, created_at
            FROM saved_recipes
            WHERE user_id = ?
            ORDER BY id DESC
            """,
            (user_id,),
        ).fetchall()

    ratings: dict[str, int] = {}
    favorites: list[str] = []
    dislikes: list[str] = []
    saved_recipes: list[str] = []
    saved_recipe_details: list[dict[str, Any]] = []

    for r in rows:
        item_id = str(r["item_id"])
        if r["rating"] is not None:
            ratings[item_id] = int(r["rating"])
        if r["is_favorite"]:
            favorites.append(item_id)
        if r["is_dislike"]:
            dislikes.append(item_id)
        if r["saved_recipe"] and str(r["saved_recipe"]).strip() not in saved_recipes:
            label = str(r["saved_recipe"]).strip()
            saved_recipes.append(label)
            saved_recipe_details.append({"item_id": item_id, "label": label})

    for rr in rec_rows:
        label = str(rr["recipe_label"]).strip()
        if label and label not in saved_recipes:
            saved_recipes.append(label)
        if label and not any(d["label"] == label for d in saved_recipe_details):
            saved_recipe_details.append(
                {
                    "item_id": str(rr["item_id"]),
                    "label": label,
                    "method": rr["method"],
                    "created_at": rr["created_at"],
                }
            )

    role_val = user_row["role"] if user_row["role"] in VALID_ROLES else "user"
    return {
        "user": {
            "id": user_row["id"],
            "email": user_row["email"],
            "name": user_row["name"],
            "role": role_val,
        },
        "role": role_val,
        "profile": json.loads(user_row["profile_json"]),
        "ratings": ratings,
        "favorites": favorites,
        "dislikes": dislikes,
        "saved_recipes": saved_recipes,
        "savedRecipes": saved_recipes,
        "saved_recipe_details": saved_recipe_details,
    }


def save_interaction(
    user_id: int,
    item_id: str,
    rating: int | None = None,
    toggle_favorite: bool = False,
    toggle_dislike: bool = False,
    saved_recipe: str | None = None,
) -> dict[str, Any]:
    clean_item_id = str(item_id)
    with get_connection() as conn:
        existing = conn.execute(
            """
            SELECT rating, is_favorite, is_dislike, saved_recipe
            FROM interactions
            WHERE user_id = ? AND item_id = ?
            """,
            (user_id, clean_item_id),
        ).fetchone()

        cur_rating = existing["rating"] if existing else None
        cur_fav = int(existing["is_favorite"]) if existing else 0
        cur_dis = int(existing["is_dislike"]) if existing else 0
        cur_rec = existing["saved_recipe"] if existing else None

        if rating is not None:
            cur_rating = rating
        if toggle_favorite:
            cur_fav = 0 if cur_fav else 1
        if toggle_dislike:
            cur_dis = 0 if cur_dis else 1
            if cur_dis == 1:
                cur_fav = 0

        if saved_recipe is not None:
            clean_label = saved_recipe.strip()
            if clean_label:
                exists_rec = conn.execute(
                    "SELECT id FROM saved_recipes WHERE user_id = ? AND recipe_label = ?",
                    (user_id, clean_label),
                ).fetchone()
                if exists_rec:
                    conn.execute(
                        "DELETE FROM saved_recipes WHERE id = ?",
                        (exists_rec["id"],),
                    )
                    if cur_rec == clean_label:
                        cur_rec = None
                else:
                    method = clean_label.split(" · ")[1].strip() if " · " in clean_label else "V60"
                    conn.execute(
                        """
                        INSERT INTO saved_recipes (user_id, item_id, recipe_label, method, created_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (user_id, clean_item_id, clean_label, method, _now_iso()),
                    )
                    cur_rec = clean_label

        conn.execute(
            """
            INSERT INTO interactions (user_id, item_id, rating, is_favorite, is_dislike, saved_recipe)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, item_id) DO UPDATE SET
                rating = excluded.rating,
                is_favorite = excluded.is_favorite,
                is_dislike = excluded.is_dislike,
                saved_recipe = excluded.saved_recipe
            """,
            (user_id, clean_item_id, cur_rating, cur_fav, cur_dis, cur_rec),
        )
        conn.commit()

    return get_user_state(user_id)
