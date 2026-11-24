"""Opt-in batch publisher of de-identified clinic aggregates for PostgreSQL DW."""

import argparse
import json
import os
import sys

import psycopg

WAREHOUSE_DDL = """
    CREATE SCHEMA IF NOT EXISTS cnpm_analytics;

    CREATE TABLE IF NOT EXISTS cnpm_analytics.refreshes (
        source_id uuid PRIMARY KEY,
        last_success_at timestamptz NOT NULL,
        days_replaced integer NOT NULL CHECK (days_replaced >= 0),
        days_removed integer NOT NULL CHECK (days_removed >= 0)
    );

    CREATE TABLE IF NOT EXISTS cnpm_analytics.day_revisions (
        source_id uuid NOT NULL REFERENCES cnpm_analytics.refreshes,
        report_date date NOT NULL,
        revision bigint NOT NULL CHECK (revision > 0),
        PRIMARY KEY (source_id, report_date)
    );

    CREATE TABLE IF NOT EXISTS cnpm_analytics.outpatient_daily (
        source_id uuid NOT NULL REFERENCES cnpm_analytics.refreshes,
        report_date date NOT NULL,
        department_code varchar(32) NOT NULL,
        department_name varchar(120) NOT NULL,
        visits bigint NOT NULL,
        completed bigint NOT NULL,
        waiting bigint NOT NULL,
        wait_samples bigint NOT NULL,
        wait_seconds numeric NOT NULL,
        cls_items bigint NOT NULL,
        cls_confirmed bigint NOT NULL,
        cls_cancelled bigint NOT NULL,
        turnaround_samples bigint NOT NULL,
        turnaround_seconds numeric NOT NULL,
        revenue numeric NOT NULL,
        PRIMARY KEY (source_id, report_date, department_code)
    );
"""

READ_DAILY = """
    SELECT report_date, department_code, department_name, visits, completed, waiting,
           wait_samples, wait_seconds, cls_items, cls_confirmed, cls_cancelled,
           turnaround_samples, turnaround_seconds, revenue
    FROM public.clinic_outpatient_daily
    WHERE report_date = ANY(%s::date[])
    ORDER BY report_date, department_code
"""

WRITE_DAILY = """
    INSERT INTO cnpm_analytics.outpatient_daily (
        source_id, report_date, department_code, department_name, visits, completed, waiting,
        wait_samples, wait_seconds, cls_items, cls_confirmed, cls_cancelled,
        turnaround_samples, turnaround_seconds, revenue
    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


def init_warehouse(target_dsn):
    with psycopg.connect(target_dsn, connect_timeout=5) as target:
        target.execute(WAREHOUSE_DDL)


def sync(source_dsn, target_dsn, *, full=False):
    with psycopg.connect(target_dsn, connect_timeout=5) as target:
        locked = target.execute("""
            SELECT pg_try_advisory_xact_lock(hashtextextended('cnpm_analytics.outpatient_daily', 0))
        """).fetchone()[0]
        if not locked:
            raise RuntimeError("Một lượt đồng bộ CNPM đang chạy.")

        with psycopg.connect(source_dsn, connect_timeout=5) as source:
            source.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            source_id = source.execute("""
                SELECT source_id FROM public.analytics_dataset WHERE id = 1
            """).fetchone()[0]
            revisions = dict(source.execute("""
                SELECT report_date, revision FROM public.analytics_dirty_days
            """).fetchall())
            published = dict(target.execute("""
                SELECT report_date, revision FROM cnpm_analytics.day_revisions WHERE source_id = %s
            """, (source_id,)).fetchall())
            changed = sorted(day for day, revision in revisions.items() if full or published.get(day) != revision)
            removed = sorted(published.keys() - revisions.keys())
            rows = source.execute(READ_DAILY, (changed,)).fetchall() if changed else []

        target.execute("""
            INSERT INTO cnpm_analytics.refreshes (source_id, last_success_at, days_replaced, days_removed)
            VALUES (%s, clock_timestamp(), %s, %s) ON CONFLICT (source_id) DO NOTHING
        """, (source_id, len(changed), len(removed)))

        if changed or removed:
            affected = changed + removed
            target.execute("""
                DELETE FROM cnpm_analytics.outpatient_daily
                WHERE source_id = %s AND report_date = ANY(%s::date[])
            """, (source_id, affected))
            target.execute("""
                DELETE FROM cnpm_analytics.day_revisions
                WHERE source_id = %s AND report_date = ANY(%s::date[])
            """, (source_id, affected))
            with target.cursor() as cursor:
                cursor.executemany(WRITE_DAILY, ((source_id, *row) for row in rows))
                cursor.executemany("""
                    INSERT INTO cnpm_analytics.day_revisions (source_id, report_date, revision)
                    VALUES (%s, %s, %s)
                """, ((source_id, day, revisions[day]) for day in changed))

        target.execute("""
            UPDATE cnpm_analytics.refreshes
            SET last_success_at = clock_timestamp(), days_replaced = %s, days_removed = %s
            WHERE source_id = %s
        """, (len(changed), len(removed), source_id))

    return {
        "source_id": source_id,
        "days_replaced": len(changed),
        "days_removed": len(removed),
        "rows_written": len(rows),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Tạo cấu trúc tổng hợp CNPM còn trống trong kho.")
    synchronize = commands.add_parser("sync", help="Đồng bộ số liệu tổng hợp từ CNPM.")
    synchronize.add_argument("--full", action="store_true", help="Tính lại mọi ngày đã đánh dấu trong nguồn.")
    args = parser.parse_args()
    target_dsn = os.getenv("CLINIC_DW_WRITE_DSN")
    source_dsn = os.getenv("CLINIC_ETL_SOURCE_DSN")
    if not target_dsn or (args.command == "sync" and not source_dsn):
        parser.error("Cần cấu hình CLINIC_DW_WRITE_DSN và CLINIC_ETL_SOURCE_DSN khi đồng bộ.")
    try:
        if args.command == "init":
            init_warehouse(target_dsn)
            print("Đã chuẩn bị schema cnpm_analytics.")
        else:
            print(json.dumps(sync(source_dsn, target_dsn, full=args.full)))
    except psycopg.Error as error:
        # Keep connection details and SQL parameters out of batch logs.
        print(f"Đồng bộ thất bại. PostgreSQL: {error.sqlstate or type(error).__name__}.", file=sys.stderr)
        return 1
    except RuntimeError as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
