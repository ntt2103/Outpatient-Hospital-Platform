from datetime import timedelta

from conftest import TEST_PASSWORD
from fastapi.testclient import TestClient

from app import identity
from app.core import API_PREFIX, now
from app.main import app


def test_login_rate_limit_counts_failures_and_recovers_after_retry_after(database, monkeypatch):
    started = now()
    monkeypatch.setattr(identity, "now", lambda: started)
    path = f"{API_PREFIX}/auth/login"
    with TestClient(app, client=("192.0.2.30", 4000)) as client:
        valid = {"username": "admin", "password": TEST_PASSWORD}
        invalid = {"username": "admin", "password": "Sai mật khẩu thử"}
        for _ in range(5):
            assert client.post(path, json=valid).status_code == 200
        for _ in range(5):
            result = client.post(path, json=invalid)
            assert result.status_code == 401 and result.json()["code"] == "LOGIN_FAILED"
        refused = client.post(path, json=valid)
        assert refused.status_code == 429
        assert refused.headers["Retry-After"] == "900"
        started += timedelta(minutes=14)
        assert client.post(path, json=valid).headers["Retry-After"] == "60"
        started += timedelta(minutes=1)
        assert client.post(path, json=valid).status_code == 200


def test_login_rate_limit_combines_failures_for_one_ip_across_usernames(database):
    path = f"{API_PREFIX}/auth/login"
    with TestClient(app, client=("192.0.2.30", 4000)) as client:
        for index in range(30):
            reply = client.post(path, json={"username": f"unknown-{index}", "password": "Sai mật khẩu"})
            assert reply.status_code == 401
        blocked = client.post(path, json={"username": "admin", "password": TEST_PASSWORD})
        assert blocked.status_code == 429 and 0 < int(blocked.headers["Retry-After"]) <= 900
    with TestClient(app, client=("192.0.2.31", 4000)) as other_address:
        assert other_address.post(path, json={"username": "admin", "password": TEST_PASSWORD}).status_code == 200
