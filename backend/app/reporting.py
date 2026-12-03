from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Annotated, Literal

import psycopg
from fastapi import APIRouter, Query
from psycopg.rows import dict_row
from sqlalchemy import func, select, text

from app.billing import financial_rows
from app.core import LOCAL_TZ, Db, Paging, Problem, local_day, settings
from app.identity import Current, need

router = APIRouter(tags=["reporting"])

COUNT_FIELDS = (
    "visits", "completed", "waiting", "wait_samples", "cls_items", "cls_confirmed",
    "cls_cancelled", "turnaround_samples", "revenue",
)

LOCAL_SNAPSHOT = text("""
    SELECT source_id, statement_timestamp() AS observed_at,
           (SELECT coalesce(jsonb_agg(to_jsonb(d)), '[]'::jsonb)
            FROM public.clinic_outpatient_daily d
            WHERE report_date BETWEEN :start AND :end) AS rows,
           (SELECT coalesce(jsonb_object_agg(to_char(report_date, 'YYYY-MM-DD'), revision), '{}'::jsonb)
            FROM public.analytics_dirty_days
            WHERE report_date BETWEEN :start AND :end) AS revisions
    FROM public.analytics_dataset
    WHERE id = 1
""")

FINANCE_ACTIVITY = text("""
    WITH RECURSIVE period_corrections AS (
        SELECT id, target_type, target_id, delta_amount, approved_at
        FROM payment_corrections WHERE approved_at >= :start_at AND approved_at < :end_at
    ), target_chain AS (
        SELECT id AS correction_id, target_type, target_id FROM period_corrections
        UNION ALL
        SELECT t.correction_id, c.target_type, c.target_id
        FROM target_chain t JOIN payment_corrections c ON c.id = t.target_id
        WHERE t.target_type = 'CORRECTION'
    ), entries AS (
        SELECT paid_at AS occurred_at, 'PAYMENT' AS kind, method, amount
        FROM payments WHERE paid_at >= :start_at AND paid_at < :end_at
        UNION ALL
        SELECT recorded_at, 'REFUND', method, amount
        FROM refunds WHERE recorded_at >= :start_at AND recorded_at < :end_at
        UNION ALL
        SELECT c.approved_at, 'CORRECTION', coalesce(p.method, f.method), c.delta_amount
        FROM period_corrections c JOIN target_chain t ON t.correction_id = c.id
        LEFT JOIN payments p ON t.target_type = 'PAYMENT' AND p.id = t.target_id
        LEFT JOIN refunds f ON t.target_type = 'REFUND' AND f.id = t.target_id
        WHERE t.target_type IN ('PAYMENT', 'REFUND')
    )
    SELECT (occurred_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date AS report_date,
           coalesce(sum(amount) FILTER (WHERE kind = 'PAYMENT'), 0) AS gross_paid,
           coalesce(sum(amount) FILTER (WHERE kind = 'REFUND'), 0) AS refunded_total,
           coalesce(sum(amount) FILTER (WHERE kind = 'CORRECTION' AND amount > 0), 0) AS corrections_up,
           coalesce(sum(-amount) FILTER (WHERE kind = 'CORRECTION' AND amount < 0), 0) AS corrections_down
    FROM entries WHERE CAST(:method AS text) IS NULL OR method = :method
    GROUP BY report_date ORDER BY report_date
""")
FINANCE_FIELDS = ("gross_paid", "refunded_total", "corrections_up", "corrections_down")

OPERATIONS_SCOPE = """
    WITH scoped_visits AS NOT MATERIALIZED (
        SELECT id, code, room_id, doctor_id, status, checked_in_at, first_completed_at
        FROM encounters
        WHERE (CAST(:room_id AS bigint) IS NULL OR room_id = :room_id)
          AND (CAST(:doctor_id AS bigint) IS NULL OR doctor_id = :doctor_id)
    ), active_visits AS NOT MATERIALIZED (
        SELECT * FROM scoped_visits
        WHERE :include_overdue OR (checked_in_at >= :start_at AND checked_in_at < :end_at)
    ), open_issues AS NOT MATERIALIZED (
        SELECT i.id, i.kind, i.created_at, e.id AS encounter_id, e.code AS encounter_code
        FROM reconciliation_issues i JOIN active_visits e ON i.encounter_id = e.id
        WHERE i.status = 'OPEN'
    )
"""

OPERATIONS_SUMMARY = text(OPERATIONS_SCOPE + """
    , work AS (
        SELECT status, count(*) AS total FROM active_visits
        WHERE status IN ('RECEIVED','WAITING','IN_EXAM','WAITING_CLS','CLINICAL_DONE')
        GROUP BY status
    ), lab AS (
        SELECT d.id AS department_id, d.name AS department_name, count(*) AS pending,
               count(*) FILTER (WHERE i.status = 'AWAITING_REVIEW') AS awaiting_approval
        FROM service_order_items i
        JOIN service_orders o ON o.id = i.order_id
        JOIN active_visits e ON e.id = o.encounter_id
        JOIN services s ON s.id = i.service_id
        JOIN departments d ON d.id = coalesce(i.department_snapshot_id, s.department_id)
        WHERE o.sent_at IS NOT NULL AND o.cancelled_at IS NULL
          AND i.status <> 'CANCELLED'
          AND (i.status <> 'CONFIRMED' OR EXISTS (
              SELECT 1 FROM service_results r WHERE r.item_id = i.id AND r.status = 'DRAFT'
          ))
        GROUP BY d.id
    )
    SELECT statement_timestamp() AS observed_at,
           (SELECT count(*) FROM scoped_visits WHERE checked_in_at >= :start_at AND checked_in_at < :end_at) AS visits,
           (SELECT count(*) FROM scoped_visits WHERE checked_in_at >= :start_at AND checked_in_at < :end_at
              AND status = 'CANCELLED') AS cancelled,
           (SELECT count(*) FROM scoped_visits WHERE first_completed_at >= :start_at AND first_completed_at < :end_at)
               AS first_completed,
           (SELECT coalesce(jsonb_object_agg(status, total), '{}'::jsonb) FROM work) AS current_work,
           (SELECT coalesce(jsonb_agg(to_jsonb(lab) ORDER BY department_name, department_id), '[]'::jsonb) FROM lab) AS lab,
           (SELECT count(*) FROM open_issues) AS open_issues
""")

OPERATIONS_ISSUES = text(OPERATIONS_SCOPE + """
    , page AS (
        SELECT * FROM open_issues ORDER BY created_at DESC, id DESC LIMIT :limit OFFSET :offset
    )
    SELECT (SELECT count(*) FROM open_issues) AS total,
           (SELECT coalesce(jsonb_agg(to_jsonb(page) ORDER BY created_at DESC, id DESC), '[]'::jsonb) FROM page) AS items
""")


def report_range(start, end):
    end = end or local_day()
    start = start or end
    if start > end or (end - start).days >= 366 or end == date.max:
        raise Problem(422, "INVALID_REPORT_RANGE", "Chọn khoảng báo cáo từ 1 đến 366 ngày.")
    return start, end, {
        "start_at": datetime.combine(start, time.min, LOCAL_TZ),
        "end_at": datetime.combine(end + timedelta(days=1), time.min, LOCAL_TZ),
    }


@router.get("/reports/operations")
def operations_report(
    db: Db, actor: Current, paging: Paging,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
    room_id: Annotated[int | None, Query(gt=0)] = None,
    doctor_id: Annotated[int | None, Query(gt=0)] = None,
    include_overdue: bool = False, detail: Literal["issues"] | None = None,
):
    need(actor, "MANAGER")
    start, end, params = report_range(start, end)
    params.update(room_id=room_id, doctor_id=doctor_id, include_overdue=include_overdue)
    if detail == "issues":
        row = db.execute(OPERATIONS_ISSUES, {
            **params, "limit": paging.page_size, "offset": (paging.page - 1) * paging.page_size,
        }).mappings().one()
        return paging.pack(row["items"], row["total"])
    row = db.execute(OPERATIONS_SUMMARY, params).mappings().one()
    return {"from": start, "to": end, "include_overdue": include_overdue, **row}


def finance_metrics(row):
    values = {key: int(row.get(key, 0)) for key in FINANCE_FIELDS}
    corrected = values["corrections_up"] - values["corrections_down"]
    return {
        **values, "correction_total": corrected,
        "net_recorded": values["gross_paid"] - values["refunded_total"] + corrected,
    }


@router.get("/reports/finance")
def finance_report(
    db: Db, actor: Current, start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None, method: Literal["CASH", "TRANSFER"] | None = None,
):
    need(actor, "CASHIER", "MANAGER")
    start, end, params = report_range(start, end)
    rows = db.execute(FINANCE_ACTIVITY, {**params, "method": method}).mappings()
    by_date = {row["report_date"]: finance_metrics(row) for row in rows}
    days = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
    totals = finance_metrics({key: sum(row[key] for row in by_date.values()) for key in FINANCE_FIELDS})
    accounts = financial_rows().subquery()
    balance = accounts.c.base_total + accounts.c.adjustment_total - (
        accounts.c.gross_paid - accounts.c.refunded_total + accounts.c.correction_total
    )
    due, refunds_due = db.execute(select(
        func.coalesce(func.sum(func.greatest(balance, 0)), 0),
        func.coalesce(func.sum(func.greatest(-balance, 0)), 0),
    )).one()
    return {
        "from": start, "to": end, "method": method, "totals": totals,
        "days": [{"report_date": day, **by_date.get(day, finance_metrics({}))} for day in days],
        "outstanding": {"amount_due": int(due), "refund_due": int(refunds_due)},
    }


def metrics(rows):
    totals = {field: sum(row[field] for row in rows) for field in COUNT_FIELDS}
    for name, samples, seconds in (
        ("average_wait_minutes", "wait_samples", "wait_seconds"),
        ("average_turnaround_minutes", "turnaround_samples", "turnaround_seconds"),
    ):
        count = totals[samples]
        totals[name] = round(float(sum(row[seconds] for row in rows)) / (60 * count), 1) if count else None
    return totals


def by_day(rows, start, end):
    groups = defaultdict(list)
    for row in rows:
        groups[str(row["report_date"])].append(row)
    days = (start + timedelta(days=offset) for offset in range((end - start).days + 1))
    return [{"report_date": day, **metrics(groups[day.isoformat()])} for day in days]


def by_department(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["department_code"]].append(row)
    return [
        {
            "department_code": code,
            "department_name": group[0]["department_name"],
            **metrics(group),
        }
        for code, group in sorted(groups.items())
    ]


def historical_dw(connection, start, end):
    try:
        with connection.transaction():
            days = connection.execute("""
                SELECT report_date, sum(arrival_count)::bigint AS arrival_count
                FROM mart.outpatient_arrivals_daily
                WHERE report_date BETWEEN %s AND %s
                GROUP BY report_date
                ORDER BY report_date
            """, (start, end)).fetchall()
    except psycopg.Error:
        return {"status": "UNAVAILABLE", "last_success_at": None, "days": []}

    last_success_at = None
    try:
        with connection.transaction():
            health = connection.execute("""
                SELECT last_success_at FROM mart.pipeline_health
                WHERE pipeline_name = 'hospital_batch'
            """).fetchone()
            last_success_at = health["last_success_at"] if health else None
    except psycopg.Error:
        # Older snapshots may expose the arrivals mart without the batch health view.
        pass
    return {"status": "AVAILABLE", "last_success_at": last_success_at, "days": days}


def cnpm_dw(connection, source_id, revisions, start, end):
    try:
        with connection.transaction():
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            refresh = connection.execute("""
                SELECT last_success_at FROM cnpm_analytics.refreshes WHERE source_id = %s
            """, (source_id,)).fetchone()
            if refresh is None:
                return {"status": "NOT_SYNCED", "last_success_at": None, "days": []}
            checkpoints = connection.execute("""
                SELECT report_date, revision FROM cnpm_analytics.day_revisions
                WHERE source_id = %s AND report_date BETWEEN %s AND %s
            """, (source_id, start, end)).fetchall()
            rows = connection.execute("""
                SELECT * FROM cnpm_analytics.outpatient_daily
                WHERE source_id = %s AND report_date BETWEEN %s AND %s
            """, (source_id, start, end)).fetchall()
    except (psycopg.errors.InvalidSchemaName, psycopg.errors.UndefinedTable):
        return {"status": "NOT_SYNCED", "last_success_at": None, "days": []}
    except psycopg.Error:
        return {"status": "UNAVAILABLE", "last_success_at": None, "days": []}

    published = {row["report_date"].isoformat(): row["revision"] for row in checkpoints}
    return {
        "status": "AVAILABLE" if revisions == published else "STALE",
        "last_success_at": refresh["last_success_at"],
        "days": by_day(rows, start, end),
    }


def warehouse_snapshot(dsn, source_id, revisions, start, end):
    if not dsn:
        return {"status": "DISABLED", "historical": None, "cnpm": None}
    try:
        with psycopg.connect(
            dsn, connect_timeout=2, options="-c statement_timeout=1500 -c default_transaction_read_only=on",
            row_factory=dict_row,
        ) as connection:
            historical = historical_dw(connection, start, end)
            cnpm = cnpm_dw(connection, source_id, revisions, start, end)
    except psycopg.Error:
        return {"status": "UNAVAILABLE", "historical": None, "cnpm": None}

    available = historical["status"] == "AVAILABLE" or cnpm["status"] in {"AVAILABLE", "STALE"}
    return {"status": "AVAILABLE" if available else "UNAVAILABLE", "historical": historical, "cnpm": cnpm}


@router.get("/reports/outpatient-summary")
def outpatient_summary(db: Db, actor: Current, start: date | None = None, end: date | None = None):
    need(actor, "MANAGER")
    end = end or local_day()
    start = start or date.fromordinal(max(1, end.toordinal() - 6))
    if start > end or (end - start).days >= 366:
        raise Problem(422, "INVALID_REPORT_RANGE", "Chọn khoảng báo cáo từ 1 đến 366 ngày.")

    snapshot = db.execute(LOCAL_SNAPSHOT, {"start": start, "end": end}).mappings().one()
    rows = snapshot["rows"]
    return {
        "start": start,
        "end": end,
        "observed_at": snapshot["observed_at"],
        "totals": metrics(rows),
        "days": by_day(rows, start, end),
        "departments": by_department(rows),
        "dw": warehouse_snapshot(settings.dw_read_dsn, snapshot["source_id"], snapshot["revisions"], start, end),
    }
