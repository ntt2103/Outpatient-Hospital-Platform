import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from psycopg.conninfo import make_conninfo
from sqlalchemy import URL
from sqlalchemy.orm import Session

from app.core import engine
from app.seed import initialize

TEST_PASSWORD = "clinic-test-password-only"


@pytest.fixture
def database(monkeypatch, tmp_path):
    admin_dsn = os.getenv("CLINIC_TEST_ADMIN_DSN")
    if not admin_dsn:
        pytest.skip("CLINIC_TEST_ADMIN_DSN is required for isolated PostgreSQL tests")
    name = f"cnpm_test_{uuid4().hex[:12]}"
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        test_dsn = make_conninfo(admin_dsn, dbname=name)
        settings = psycopg.conninfo.conninfo_to_dict(test_dsn)
        url = URL.create(
            "postgresql+psycopg",
            username=settings["user"],
            password=settings.get("password"),
            host=settings.get("host"),
            port=int(settings.get("port", "5432")),
            database=name,
        )
        monkeypatch.setenv("CLINIC_DATABASE_URL", url.render_as_string(hide_password=False))
        from app.core import settings as config

        monkeypatch.setattr(type(config), "__setattr__", object.__setattr__)
        monkeypatch.setattr(config, "files_dir", tmp_path / "files")
        engine.cache_clear()
        try:
            command.upgrade(Config(str(Path(__file__).resolve().parents[1] / "alembic.ini")), "head")
            with Session(engine()) as db:
                initialize(db, TEST_PASSWORD)
            yield test_dsn
        finally:
            engine().dispose()
            engine.cache_clear()
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
