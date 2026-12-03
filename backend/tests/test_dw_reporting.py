import os
import subprocess
import sys
from datetime import date
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from sqlalchemy.engine import make_url

from app.dw_sync import init_warehouse, sync
from app.reporting import warehouse_snapshot

FIRST = date(2026, 11, 23)
NEXT = date(2026, 11, 24)


@pytest.fixture
def dw_databases():
    admin_dsn = os.getenv("CLINIC_TEST_ADMIN_DSN")
    if not admin_dsn:
        pytest.skip("Cần CLINIC_TEST_ADMIN_DSN để tạo hai database kiểm thử PostgreSQL độc lập.")

    tag = uuid4().hex[:12]
    source_db, warehouse_db = f"cnpm_report_source_{tag}", f"cnpm_report_target_{tag}"
    with psycopg.connect(admin_dsn, autocommit=True) as control:
        created = []
        try:
            for name in (source_db, warehouse_db):
                control.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
                created.append(name)

            migration_url = make_url(admin_dsn).set(drivername="postgresql+psycopg", database=source_db)
            subprocess.run(
                [sys.executable, "-m", "alembic", "upgrade", "head"],
                cwd=Path(__file__).resolve().parents[1],
                env={**os.environ, "CLINIC_DATABASE_URL": migration_url.render_as_string(hide_password=False)},
                check=True,
            )
            yield (
                make_conninfo(admin_dsn, dbname=source_db),
                make_conninfo(admin_dsn, dbname=warehouse_db),
            )
        finally:
            for name in created:
                control.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def source_activity(source_dsn):
    with psycopg.connect(source_dsn) as source:
        source.execute("""
            INSERT INTO departments (id, code, name)
            VALUES (1, 'OP', 'Phòng khám thử'), (2, 'LAB', 'Xét nghiệm thử');
            INSERT INTO rooms (id, department_id, code, name, consultation_price)
            VALUES (1, 1, 'R01', 'Phòng 1', 70000);
            INSERT INTO users (id, username, display_name, password_hash)
            VALUES (1, 'dw_test', 'Tài khoản thử', 'unused-in-dw-test');
            INSERT INTO doctors (id, user_id, code) VALUES (1, 1, 'DR1');
            INSERT INTO patients (id, code, full_name, name_key, dob, gender)
            VALUES (1, 'BN1', 'Người thử', 'nguoi thu', '1990-01-01', 'UNKNOWN');

            INSERT INTO encounters (
                id, code, patient_id, doctor_id, room_id, queue_date, queue_no, status,
                reason, checked_in_at, started_at, clinical_completed_at, completed_at
            ) VALUES
                (1, 'LK1', 1, 1, 1, '2026-11-23', 1, 'COMPLETED', 'Mẫu',
                 '2026-11-23 16:20+00', '2026-11-23 16:35+00',
                 '2026-11-23 16:51+00', '2026-11-23 17:10+00'),
                (2, 'LK2', 1, 1, 1, '2026-11-23', 2, 'WAITING', 'Mẫu',
                 '2026-11-23 16:25+00', NULL, NULL, NULL),
                (3, 'LK3', 1, 1, 1, '2026-11-23', 3, 'CANCELLED', 'Mẫu',
                 '2026-11-23 16:26+00', NULL, NULL, NULL);

            INSERT INTO services (id, code, name, department_id, kind, current_price)
            VALUES (1, 'CLS1', 'Dịch vụ thử', 2, 'LAB', 0), (2, 'CLS2', 'Dịch vụ hủy thử', 2, 'LAB', 0);
            INSERT INTO service_orders (id, code, encounter_id, ordered_by, notes, sent_at, report_date)
            VALUES (1, 'PC1', 1, 1, '', '2026-11-23 16:37+00', '2026-11-23'),
                   (2, 'PC2', 1, 1, '', NULL, NULL);
            INSERT INTO service_order_items (
                id, order_id, service_id, status, note, accepted_at, first_confirmed_at
            ) VALUES (1, 1, 1, 'CONFIRMED', '', '2026-11-23 16:41+00', '2026-11-23 16:49+00'),
                     (2, 1, 2, 'CANCELLED', '', NULL, NULL),
                     (3, 2, 1, 'DRAFT', '', NULL, NULL);
            INSERT INTO service_results (item_id, version_no, status, author_id, confirmed_at)
            VALUES (1, 1, 'CONFIRMED', 1, '2026-11-23 16:49+00');

            INSERT INTO payments (encounter_id, code, amount, method, cashier_id, paid_at)
            VALUES (1, 'PT1', 70000, 'CASH', 1, '2026-11-23 17:01+00');
            INSERT INTO analytics_dirty_days (report_date, revision)
            VALUES ('2026-11-23', 1), ('2026-11-24', 1);
        """)
        return source.execute("SELECT source_id FROM analytics_dataset WHERE id = 1").fetchone()[0]


def test_dw_sync_metrics_repeat_and_retry(dw_databases):
    source_dsn, warehouse_dsn = dw_databases
    source_id = source_activity(source_dsn)

    init_warehouse(warehouse_dsn)
    init_warehouse(warehouse_dsn)
    first_revisions = {FIRST.isoformat(): 1, NEXT.isoformat(): 1}
    before_sync = warehouse_snapshot(warehouse_dsn, source_id, first_revisions, FIRST, NEXT)
    assert before_sync["cnpm"]["status"] == "NOT_SYNCED"

    first = sync(source_dsn, warehouse_dsn)
    assert (first["days_replaced"], first["rows_written"]) == (2, 3)
    assert sync(source_dsn, warehouse_dsn)["rows_written"] == 0

    with psycopg.connect(warehouse_dsn) as warehouse:
        warehouse.execute("""
            CREATE SCHEMA mart;
            CREATE VIEW mart.outpatient_arrivals_daily AS
            SELECT * FROM (
                VALUES (date '2026-11-23', 1, 4), (date '2026-11-23', 2, 8)
            ) AS daily(report_date, department_sk, arrival_count);
            CREATE VIEW mart.pipeline_health AS
            SELECT 'hospital_batch' AS pipeline_name, timestamptz '2026-11-24 00:00+00' AS last_success_at;
        """)
    snapshot = warehouse_snapshot(warehouse_dsn, source_id, first_revisions, FIRST, NEXT)
    assert snapshot["historical"]["days"] == [{"report_date": FIRST, "arrival_count": 12}]
    assert snapshot["historical"]["last_success_at"] is not None
    published = snapshot["cnpm"]
    assert published["status"] == "AVAILABLE"
    first_day, next_day = published["days"]
    assert (first_day["visits"], first_day["completed"], first_day["waiting"]) == (2, 1, 1)
    assert first_day["average_wait_minutes"] == 15
    assert (first_day["cls_items"], first_day["cls_confirmed"], first_day["cls_cancelled"]) == (2, 1, 1)
    assert first_day["average_turnaround_minutes"] == 8
    assert (first_day["revenue"], next_day["revenue"]) == (0, 70_000)

    with psycopg.connect(source_dsn) as source:
        source.execute("""
            UPDATE encounters SET status = 'CANCELLED' WHERE id = 2;
            UPDATE service_results SET status = 'WITHDRAWN' WHERE item_id = 1;
            UPDATE service_order_items SET status = 'IN_PROGRESS' WHERE id = 1;
            UPDATE analytics_dirty_days SET revision = 2 WHERE report_date = '2026-11-23';
        """)
    second_revisions = {FIRST.isoformat(): 2, NEXT.isoformat(): 1}
    with psycopg.connect(warehouse_dsn) as warehouse:
        warehouse.execute("""
            ALTER TABLE cnpm_analytics.outpatient_daily
            ADD CONSTRAINT reject_updated_rows CHECK (visits >= 2) NOT VALID
        """)
    with pytest.raises(psycopg.errors.CheckViolation):
        sync(source_dsn, warehouse_dsn)
    stale = warehouse_snapshot(warehouse_dsn, source_id, second_revisions, FIRST, NEXT)["cnpm"]
    assert stale["status"] == "STALE"
    assert stale["last_success_at"] == published["last_success_at"]
    assert stale["days"] == published["days"]

    with psycopg.connect(warehouse_dsn) as warehouse:
        warehouse.execute("ALTER TABLE cnpm_analytics.outpatient_daily DROP CONSTRAINT reject_updated_rows")
    retried = sync(source_dsn, warehouse_dsn)
    assert (retried["days_replaced"], retried["rows_written"]) == (1, 2)
    refreshed = warehouse_snapshot(warehouse_dsn, source_id, second_revisions, FIRST, NEXT)["cnpm"]
    assert refreshed["status"] == "AVAILABLE"
    changed, unchanged = refreshed["days"]
    assert (changed["visits"], changed["waiting"], changed["cls_confirmed"]) == (1, 0, 0)
    assert changed["average_turnaround_minutes"] == 8
    assert unchanged == next_day
