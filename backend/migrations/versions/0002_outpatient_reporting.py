"""Aggregate outpatient activity for the manager view and later batch export."""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "INSERT INTO public.analytics_dataset (id, source_id) "
        "VALUES (1, gen_random_uuid()::text) ON CONFLICT (id) DO NOTHING"
    )
    op.execute("""
        CREATE VIEW public.clinic_outpatient_daily AS
        WITH activity AS (
            SELECT e.queue_date AS report_date, r.department_id,
                   count(*) AS visits,
                   count(*) FILTER (WHERE e.status = 'COMPLETED') AS completed,
                   count(*) FILTER (WHERE e.status = 'WAITING') AS waiting,
                   count(*) FILTER (WHERE e.started_at >= e.checked_in_at) AS wait_samples,
                   coalesce(sum(extract(epoch FROM e.started_at - e.checked_in_at))
                       FILTER (WHERE e.started_at >= e.checked_in_at), 0) AS wait_seconds,
                   0 AS cls_items, 0 AS cls_confirmed, 0 AS cls_cancelled,
                   0 AS turnaround_samples, 0 AS turnaround_seconds, 0 AS revenue
            FROM public.encounters e
            JOIN public.rooms r ON r.id = e.room_id
            WHERE e.status <> 'CANCELLED'
            GROUP BY e.queue_date, r.department_id
            UNION ALL
            SELECT o.report_date, s.department_id,
                   0, 0, 0, 0, 0,
                   count(*), count(res.id),
                   count(*) FILTER (WHERE i.status = 'CANCELLED'),
                   count(*) FILTER (WHERE i.first_confirmed_at >= i.accepted_at),
                   coalesce(sum(extract(epoch FROM i.first_confirmed_at - i.accepted_at))
                       FILTER (WHERE i.first_confirmed_at >= i.accepted_at), 0), 0
            FROM public.service_orders o
            JOIN public.service_order_items i ON i.order_id = o.id
            JOIN public.services s ON s.id = i.service_id
            LEFT JOIN public.service_results res ON res.item_id = i.id AND res.status = 'CONFIRMED'
            WHERE o.report_date IS NOT NULL AND i.status <> 'DRAFT'
            GROUP BY o.report_date, s.department_id
            UNION ALL
            SELECT (p.paid_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date, r.department_id,
                   0, 0, 0, 0, 0, 0, 0, 0, 0, 0, sum(p.amount)
            FROM public.payments p
            JOIN public.encounters e ON e.id = p.encounter_id
            JOIN public.rooms r ON r.id = e.room_id
            GROUP BY (p.paid_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date, r.department_id
        )
        SELECT a.report_date, d.code AS department_code, d.name AS department_name,
               sum(a.visits)::bigint AS visits, sum(a.completed)::bigint AS completed,
               sum(a.waiting)::bigint AS waiting, sum(a.wait_samples)::bigint AS wait_samples,
               sum(a.wait_seconds) AS wait_seconds,
               sum(a.cls_items)::bigint AS cls_items, sum(a.cls_confirmed)::bigint AS cls_confirmed,
               sum(a.cls_cancelled)::bigint AS cls_cancelled,
               sum(a.turnaround_samples)::bigint AS turnaround_samples,
               sum(a.turnaround_seconds) AS turnaround_seconds,
               sum(a.revenue) AS revenue
        FROM activity a
        JOIN public.departments d ON d.id = a.department_id
        GROUP BY a.report_date, d.code, d.name
    """)


def downgrade() -> None:
    op.execute("DROP VIEW public.clinic_outpatient_daily")
    # Keep the source identity across a downgrade and upgrade of the reporting schema.
