import psycopg
from fastapi.testclient import TestClient

from app.core import API_PREFIX, settings
from app.main import app


def test_live_reports_process_status_without_database(monkeypatch):
    monkeypatch.setenv("CLINIC_DATABASE_URL", "postgresql+psycopg://127.0.0.1:1/clinic")
    with TestClient(app, base_url=f"http://testserver{API_PREFIX}/") as client:
        assert client.get("health/live").json() == {"status": "ok"}


def test_ready_checks_migration_and_upload_storage(database, monkeypatch, tmp_path):
    with TestClient(app, base_url=f"http://testserver{API_PREFIX}/") as client:
        assert client.get("health/ready").status_code == 200
        assert list(settings.files_dir.iterdir()) == []

        blocked_path = tmp_path / "file-instead-of-directory"
        blocked_path.touch()
        monkeypatch.setattr(settings, "files_dir", blocked_path)
        assert client.get("health/ready").status_code == 503
        assert client.get("health/live").status_code == 200

        with psycopg.connect(database) as conn:
            conn.execute("DELETE FROM alembic_version")
        response = client.get("health/ready")
        assert response.status_code == 503
        assert response.json()["code"] == "SCHEMA_NOT_READY"
