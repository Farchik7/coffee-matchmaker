import sys
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

# Додаємо корінь проєкту в sys.path
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import database
import main


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """Піднімає FastAPI TestClient на окремій тимчасовій БД SQLite."""
    test_db = tmp_path / "test_coffee.db"
    monkeypatch.setattr(database, "DB_PATH", test_db)
    monkeypatch.setattr(main, "DB_PATH", test_db)

    with TestClient(main.app) as test_client:
        yield test_client
