import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(autouse=True)
def quiet_worker_env(monkeypatch):
    """By default the app starts without the worker, so tickets stay as the test left them.

    Tests that want the worker set WORKER_ENABLED=1 themselves. The LLM never
    fails at random, so any test that does run the worker is deterministic.
    """
    monkeypatch.setenv("WORKER_ENABLED", "0")
    monkeypatch.setenv("LLM_FAILURE_RATE", "0")


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = str(tmp_path / "test.db")
    monkeypatch.setenv("DB_PATH", path)
    return path


@pytest.fixture
def client(db_path):
    with TestClient(app) as test_client:  # `with` runs startup, i.e. init_db()
        yield test_client


def assert_error_shape(response, code: str) -> None:
    error = response.json()["error"]
    assert error["code"] == code
    assert isinstance(error["message"], str) and error["message"]
