from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

from conftest import TEST_PASSWORD
from fastapi.testclient import TestClient

from app import identity
from app.core import API_PREFIX, now
from app.main import app


def test_secure_session_and_csrf_cookies_reissue(database, monkeypatch):
    monkeypatch.setattr(identity, "settings", replace(identity.settings, secure_cookie=True))
    with TestClient(app, base_url=f"https://testserver{API_PREFIX}/") as client:
        logged_in = client.post("auth/login", json={"username": "admin", "password": TEST_PASSWORD})
        assert logged_in.status_code == 200
        session, csrf = [cookie for cookie in logged_in.headers.get_list("set-cookie") if cookie.startswith("__Host-")]
        assert session.startswith("__Host-cnpm_session=")
        assert all(attribute in session for attribute in ("HttpOnly", "Secure", "Path=/", "Max-Age=28800", "SameSite=lax"))
        assert "Domain=" not in session
        assert csrf.startswith("__Host-cnpm_csrf=") and "Secure" in csrf and "HttpOnly" not in csrf
        assert client.cookies.get("__Host-cnpm_session") not in logged_in.text
        token = client.cookies.get("__Host-cnpm_csrf")
        client.headers["X-CSRF-Token"] = token
        client.headers["Idempotency-Key"] = uuid4().hex
        client.cookies.delete("__Host-cnpm_csrf")
        data = {"name": "Khoa mô phỏng", "code": "CSRF-QA"}
        refused = client.post("catalog/departments", json=data)
        assert refused.status_code == 403 and refused.json()["code"] == "CSRF_DENIED"
        assert client.get("auth/csrf").status_code == 204
        assert client.cookies.get("__Host-cnpm_csrf") == token
        assert client.post("catalog/departments", json=data, headers={"Origin": "https://other.example"}).status_code == 403
        assert client.post("catalog/departments", json=data).status_code == 201


def test_polling_does_not_renew_sessions_but_successful_business_mutations_do(database, monkeypatch):
    current = now()
    monkeypatch.setattr(identity, "now", lambda: current)
    with TestClient(app, base_url=f"http://testserver{API_PREFIX}/") as client:
        credentials = {"username": "admin", "password": TEST_PASSWORD}
        assert client.post("auth/login", json=credentials).status_code == 200
        current += timedelta(minutes=20)
        assert client.get("catalog").status_code == 200
        current += timedelta(minutes=11)
        assert client.get("auth/me").status_code == 401

        logged_in = client.post("auth/login", json=credentials)
        assert logged_in.status_code == 200
        client.headers["X-CSRF-Token"] = client.cookies.get("cnpm_csrf")
        client.headers["Idempotency-Key"] = uuid4().hex
        current += timedelta(minutes=20)
        assert client.post("catalog/departments", json={"name": "Khoa hoạt động", "code": "IDLE-QA"}).status_code == 201
        current += timedelta(minutes=15)
        assert client.get("auth/me").status_code == 200
        current += timedelta(minutes=16)
        assert client.get("auth/me").status_code == 401
