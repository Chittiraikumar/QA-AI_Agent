from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.errors import AppError, LlmAuthError, install_handlers


def _client():
    app = FastAPI()
    install_handlers(app)

    @app.get("/a")
    def a():
        raise AppError("X", "boom", stage="fetch", retryable=True, cycle_id="c1", status_code=409)

    @app.get("/b")
    def b():
        raise LlmAuthError()

    @app.get("/c")
    def c():
        raise RuntimeError("secret detail")

    return TestClient(app, raise_server_exceptions=False)


def test_app_error_shape():
    r = _client().get("/a")
    assert r.status_code == 409
    assert r.json() == {"code": "X", "message": "boom", "stage": "fetch", "retryable": True, "cycle_id": "c1"}


def test_login_required():
    r = _client().get("/b")
    assert r.status_code == 503 and r.json()["code"] == "OLLAMA_UNREACHABLE"


def test_unhandled_hides_details():
    r = _client().get("/c")
    assert r.status_code == 500 and "secret" not in r.text
