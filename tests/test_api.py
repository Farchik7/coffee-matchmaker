import json
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent


def _login_admin(client):
    res = client.post(
        "/api/auth/login",
        json={"email": "vadim.farbatyuk@gmail.com", "password": "admin"},
    )
    assert res.status_code == 200
    return res.json()


def _register_user(client, email: str, password: str = "pass1234", name: str = "Test User", role: str = "user"):
    res = client.post(
        "/api/auth/register",
        json={"email": email, "password": password, "name": name, "role": role},
    )
    assert res.status_code == 200
    return res.json()

def test_tc19_health_check(client):
    """TC-19: Перевірка працездатності сервісу та ініціалізації SQLite."""
    res = client.get("/api/health")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "ok"
    assert data["db_initialized"] is True


def test_tc01_catalog_seed_and_schema(client):
    """TC-01: Каталог завантажується (20 базових лотів) і має валідні діапазони 0–10."""
    res = client.get("/api/catalog")
    assert res.status_code == 200
    payload = res.json()
    assert payload["count"] == 20
    assert len(payload["items"]) == 20

    for item in payload["items"]:
        assert item["id"]
        assert item["name"]
        assert item["origin"]
        assert 0.0 <= float(item["acidity"]) <= 10.0
        assert 0.0 <= float(item["bitterness"]) <= 10.0
        assert 0.0 <= float(item["roast_level"]) <= 10.0
        assert isinstance(item["methods"], list) and len(item["methods"]) > 0


def test_tc02_duplicate_seed_protection(client):
    """TC-02: Повторний виклик seed_catalog_if_empty не дублює записи в catalog_items."""
    import database

    raw_catalog = json.loads((ROOT_DIR / "catalog.json").read_text(encoding="utf-8"))
    database.seed_catalog_if_empty(raw_catalog)

    res = client.get("/api/catalog")
    assert res.status_code == 200
    assert res.json()["count"] == 20


def test_tc04_reject_invalid_taste_scales_and_price(client):
    """TC-04 & TC-23: Валідація шкал смаку (0–10) та ціни (1–100000) при створенні лоту."""
    admin = _login_admin(client)
    actor_id = admin["user"]["id"]

    bad_acid = client.post(
        "/api/admin/catalog",
        json={
            "actor_id": actor_id,
            "name": "Invalid Acid Lot",
            "origin": "Ефіопія",
            "acidity": 12.5,
            "bitterness": 3.0,
            "roast_level": 4.0,
            "methods": ["V60"],
            "status": "draft",
        },
    )
    assert bad_acid.status_code in (400, 422)

    bad_price = client.post(
        "/api/admin/catalog",
        json={
            "actor_id": actor_id,
            "name": "Invalid Price Lot",
            "origin": "Бразилія",
            "acidity": 4.0,
            "bitterness": 6.0,
            "roast_level": 6.0,
            "price": -50,
            "methods": ["Еспресо"],
            "status": "draft",
        },
    )
    assert bad_price.status_code in (400, 422)


def test_tc22_register_login_and_save_profile(client):
    """TC-22: Реєстрація користувача, вхід і збереження смакового профілю у SQLite."""
    reg = _register_user(client, "qa_student@coffee.ua", "secret123", "Вадим QA")
    user_id = reg["user"]["id"]

    dup = client.post(
        "/api/auth/register",
        json={"email": "qa_student@coffee.ua", "password": "secret123"},
    )
    assert dup.status_code == 409

    prof_res = client.post(
        "/api/profile",
        json={
            "user_id": user_id,
            "acidity": 8.0,
            "bitterness": 2.5,
            "roast": 3.5,
            "method": "V60",
            "decaf": False,
        },
    )
    assert prof_res.status_code == 200
    profile = prof_res.json()["profile"]
    assert profile["acidity"] == 8.0
    assert profile["method"] == "V60"

    login_res = client.post(
        "/api/auth/login",
        json={"email": "qa_student@coffee.ua", "password": "secret123"},
    )
    assert login_res.status_code == 200
    assert login_res.json()["profile"]["acidity"] == 8.0


def test_tc17_and_tc21_interactions_ratings_favorites_and_recipes(client):
    """TC-17 & TC-21: Збереження оцінок, обраного (interactions) та рецептів (saved_recipes)."""
    user = _register_user(client, "barista@coffee.ua", "pass1234", "Бариста")
    user_id = user["user"]["id"]

    r1 = client.post(
        "/api/interact",
        json={
            "user_id": user_id,
            "item_id": "eth-yirgacheffe",
            "rating": 5,
            "toggle_favorite": True,
            "saved_recipe": "Yirgacheffe Worka · V60",
        },
    )
    assert r1.status_code == 200
    state = r1.json()
    assert state["ratings"]["eth-yirgacheffe"] == 5
    assert "eth-yirgacheffe" in state["favorites"]
    assert "Yirgacheffe Worka · V60" in state["saved_recipes"]

    r2 = client.post(
        "/api/interact",
        json={
            "user_id": user_id,
            "item_id": "eth-yirgacheffe",
            "saved_recipe": "Yirgacheffe Worka · V60",
        },
    )
    assert r2.status_code == 200
    assert "Yirgacheffe Worka · V60" not in r2.json()["saved_recipes"]


def test_tc16_and_tc18_fallback_popular_sorting_and_latency(client):
    """TC-16 & TC-18: Резервний режим (fallback_mode) сортує каталог за popularity і відповідає < 500 мс."""
    t0 = time.perf_counter()
    res = client.post(
        "/api/recommend",
        json={"fallback_mode": True},
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000

    assert res.status_code == 200
    items = res.json()["items"]
    assert len(items) == 20
    assert items[0]["matchScore"] is None

    popularities = [item["popularity"] for item in items]
    assert popularities == sorted(popularities, reverse=True)
    assert elapsed_ms < 500


def test_tc20_catalog_decaf_items_present(client):
    """TC-20: Перевірка наявності безкофеїнових лотів (decaf=True) для фільтрації в каталозі."""
    res = client.get("/api/catalog")
    items = res.json()["items"]
    decaf_items = [x for x in items if x["decaf"] is True]
    assert len(decaf_items) >= 2
    assert all(x["decaf"] is True for x in decaf_items)

def test_tc23_and_tc24_rbac_editor_draft_and_admin_moderation(client):
    """TC-23 & TC-24: Редактор не може напряму публікувати (переводить у pending_review), публікує лише адмін."""
    admin = _login_admin(client)
    admin_id = admin["user"]["id"]

    editor = _register_user(client, "editor_test@coffee.ua", "edit1234", "Редактор", role="editor")
    editor_id = editor["user"]["id"]

    regular = _register_user(client, "regular@coffee.ua", "user1234", "Гість", role="user")
    regular_id = regular["user"]["id"]

    forbidden_res = client.post(
        "/api/admin/catalog",
        json={
            "actor_id": regular_id,
            "name": "Unauthorized Coffee",
            "origin": "Кенія",
            "acidity": 7.0,
            "bitterness": 3.0,
            "roast_level": 4.0,
            "methods": ["V60"],
            "status": "draft",
        },
    )
    assert forbidden_res.status_code == 403

    incomplete_draft = client.post(
        "/api/admin/catalog",
        json={
            "actor_id": editor_id,
            "name": "Incomplete Lot",
            "origin": "Перу",
            "methods": ["V60"],
            "status": "draft",
        },
    )
    assert incomplete_draft.status_code == 200
    draft_id = incomplete_draft.json()["item"]["id"]

    submit_incomplete = client.post(
        f"/api/admin/catalog/{draft_id}/status",
        json={"actor_id": editor_id, "status": "pending_review"},
    )
    assert submit_incomplete.status_code == 400

    full_editor_item = client.post(
        "/api/admin/catalog",
        json={
            "actor_id": editor_id,
            "id": draft_id,
            "name": "Peru Specialty Verified",
            "origin": "Перу",
            "notes": "Карамель, груша",
            "acidity": 6.5,
            "bitterness": 3.5,
            "roast_level": 4.5,
            "methods": ["V60"],
            "price": 540,
            "status": "published",
        },
    )
    assert full_editor_item.status_code == 200
    assert full_editor_item.json()["item"]["status"] == "pending_review"

    public_ids = [x["id"] for x in client.get("/api/catalog").json()["items"]]
    assert draft_id not in public_ids

    approve_res = client.post(
        f"/api/admin/catalog/{draft_id}/status",
        json={"actor_id": admin_id, "status": "published"},
    )
    assert approve_res.status_code == 200
    assert approve_res.json()["item"]["status"] == "published"

    public_ids_after = [x["id"] for x in client.get("/api/catalog").json()["items"]]
    assert draft_id in public_ids_after
