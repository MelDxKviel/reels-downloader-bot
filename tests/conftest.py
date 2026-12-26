import pytest
import pytest_asyncio

from src.services.database import DatabaseService


@pytest.fixture(autouse=True)
def isolate_cookie_storage(monkeypatch, tmp_path_factory):
    """Do not read or overwrite a developer's saved sessions in tests."""
    monkeypatch.setattr(
        "src.services.cookies.MANAGED_DIR", tmp_path_factory.getbasetemp() / "empty-cookies"
    )
    monkeypatch.setattr("src.services.cookies.INSTA_COOKIES_FILE", None)
    monkeypatch.setattr("src.services.cookies.YT_COOKIES_FILE", None)


@pytest_asyncio.fixture
async def db_service():
    """In-memory SQLite database service for tests."""
    service = DatabaseService("sqlite+aiosqlite:///:memory:")
    await service.init_db()
    yield service
    await service.close()
