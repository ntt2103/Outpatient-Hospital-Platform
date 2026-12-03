"""Read-only checks of identifier uniqueness and same-encounter references."""

import json

from sqlalchemy import text

from app.core import engine

PUBLIC_CODES = (
    "patients", "encounters", "prescriptions", "service_orders", "payments", "refunds", "payment_corrections",
    "departments", "rooms", "doctors", "services", "medications",
)

REFERENCE_CHECKS = {
    "unvalidated_foreign_keys": """
        SELECT count(*) FROM pg_constraint
        WHERE contype = 'f' AND NOT convalidated AND connamespace = 'public'::regnamespace
    """,
    "invalid_encounter_parent": """
        SELECT count(*) FROM encounters e
        LEFT JOIN patients p ON p.id = e.patient_id
        LEFT JOIN rooms r ON r.id = e.room_id
        LEFT JOIN doctors d ON d.id = e.doctor_id
        WHERE p.id IS NULL OR r.id IS NULL OR d.id IS NULL
    """,
    "invalid_result_attachment": """
        SELECT count(*) FROM result_attachments a LEFT JOIN service_results r ON r.id = a.result_id
        WHERE r.id IS NULL
    """,
    "invalid_order_item_result": """
        SELECT count(*) FROM service_results r
        LEFT JOIN service_order_items i ON i.id = r.item_id
        LEFT JOIN service_orders o ON o.id = i.order_id
        LEFT JOIN encounters e ON e.id = o.encounter_id
        LEFT JOIN service_results previous ON previous.id = r.supersedes_id
        WHERE e.id IS NULL OR (r.supersedes_id IS NOT NULL AND previous.item_id IS DISTINCT FROM r.item_id)
    """,
    "invalid_record_result_reference": """
        SELECT count(*) FROM medical_record_result_refs ref
        LEFT JOIN medical_record_versions v ON v.id = ref.record_version_id
        LEFT JOIN medical_records m ON m.id = v.record_id
        LEFT JOIN service_results r ON r.id = ref.result_version_id
        LEFT JOIN service_order_items i ON i.id = r.item_id
        LEFT JOIN service_orders o ON o.id = i.order_id
        WHERE m.id IS NULL OR o.encounter_id IS DISTINCT FROM m.encounter_id
    """,
    "invalid_review_task_reference": """
        SELECT count(*) FROM clinical_review_tasks t
        LEFT JOIN service_order_items i ON i.id = t.item_id
        LEFT JOIN service_orders o ON o.id = i.order_id
        LEFT JOIN service_results r ON r.id = t.target_result_id
        WHERE (t.item_id IS NOT NULL AND o.encounter_id IS DISTINCT FROM t.encounter_id)
           OR (t.target_result_id IS NOT NULL AND (r.id IS NULL OR r.item_id IS DISTINCT FROM t.item_id))
    """,
    "invalid_prescription_predecessor": """
        SELECT count(*) FROM prescriptions p LEFT JOIN prescriptions previous ON previous.id = p.replaces_id
        WHERE p.replaces_id IS NOT NULL AND previous.encounter_id IS DISTINCT FROM p.encounter_id
    """,
    "invalid_charge_source": """
        SELECT count(*) FROM charges c
        LEFT JOIN service_order_items i ON i.id = c.service_item_id
        LEFT JOIN service_orders o ON o.id = i.order_id
        WHERE c.source_kind = 'CLS' AND o.encounter_id IS DISTINCT FROM c.encounter_id
    """,
    "invalid_issue_reference": """
        SELECT count(*) FROM reconciliation_issues i
        LEFT JOIN charges c ON c.id = i.charge_id
        LEFT JOIN payments p ON p.id = i.payment_id
        LEFT JOIN service_order_items s ON s.id = i.service_item_id
        LEFT JOIN service_orders o ON o.id = s.order_id
        WHERE (i.charge_id IS NOT NULL AND c.encounter_id IS DISTINCT FROM i.encounter_id)
           OR (i.payment_id IS NOT NULL AND p.encounter_id IS DISTINCT FROM i.encounter_id)
           OR (i.service_item_id IS NOT NULL AND o.encounter_id IS DISTINCT FROM i.encounter_id)
    """,
    "invalid_adjustment_reference": """
        SELECT count(*) FROM charge_adjustments a
        LEFT JOIN reconciliation_issues i ON i.id = a.issue_id
        LEFT JOIN charges c ON c.id = a.charge_id
        LEFT JOIN charge_adjustments previous ON previous.id = a.reverses_adjustment_id
        WHERE i.encounter_id IS DISTINCT FROM a.encounter_id OR c.encounter_id IS DISTINCT FROM a.encounter_id
           OR (a.reverses_adjustment_id IS NOT NULL AND previous.charge_id IS DISTINCT FROM a.charge_id)
    """,
    "invalid_refund_reference": """
        SELECT count(*) FROM refunds r
        LEFT JOIN reconciliation_issues i ON i.id = r.issue_id
        LEFT JOIN payments p ON p.id = r.payment_id
        WHERE i.encounter_id IS DISTINCT FROM r.encounter_id OR p.encounter_id IS DISTINCT FROM r.encounter_id
    """,
    "invalid_correction_reference": """
        SELECT count(*) FROM payment_corrections c
        LEFT JOIN reconciliation_issues i ON i.id = c.issue_id
        LEFT JOIN payments source ON source.id = c.root_payment_id
        LEFT JOIN refunds r ON c.target_type = 'REFUND' AND r.id = c.target_id
        LEFT JOIN payment_corrections previous ON c.target_type = 'CORRECTION' AND previous.id = c.target_id
        WHERE i.encounter_id IS DISTINCT FROM c.encounter_id OR source.encounter_id IS DISTINCT FROM c.encounter_id
           OR (c.target_type = 'PAYMENT' AND c.target_id IS DISTINCT FROM c.root_payment_id)
           OR (c.target_type = 'REFUND' AND r.payment_id IS DISTINCT FROM c.root_payment_id)
           OR (c.target_type = 'CORRECTION' AND (previous.root_payment_id IS DISTINCT FROM c.root_payment_id
                                                OR previous.encounter_id IS DISTINCT FROM c.encounter_id))
    """,
    "correction_cycles": """
        WITH RECURSIVE chain(origin, target_type, target_id) AS (
            SELECT id, target_type, target_id FROM payment_corrections
            UNION ALL
            SELECT chain.origin, p.target_type, p.target_id FROM chain
            JOIN payment_corrections p ON chain.target_type = 'CORRECTION' AND p.id = chain.target_id
        ) CYCLE target_type, target_id SET is_cycle USING path
        SELECT count(DISTINCT origin) FROM chain WHERE is_cycle
    """,
    "duplicate_queue_numbers": """
        SELECT count(*) FROM (
            SELECT room_id, queue_date, queue_no FROM encounters GROUP BY room_id, queue_date, queue_no HAVING count(*) > 1
        ) duplicates
    """,
    "duplicate_charge_sources": """
        SELECT count(*) FROM (
            SELECT source_event_id FROM charges GROUP BY source_event_id HAVING count(*) > 1
            UNION ALL
            SELECT service_item_id::text FROM charges WHERE service_item_id IS NOT NULL
            GROUP BY service_item_id HAVING count(*) > 1
        ) duplicates
    """,
}


def check_integrity(connection):
    checks = {name: connection.scalar(text(query)) for name, query in REFERENCE_CHECKS.items()}
    checks.update({
        f"duplicate_{table}_codes": connection.scalar(text(
            f"SELECT count(*) FROM (SELECT code FROM {table} GROUP BY code HAVING count(*) > 1) duplicates"
        ))
        for table in PUBLIC_CODES
    })
    return checks


def main():
    with engine().connect() as connection:
        connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        checks = check_integrity(connection)
    print(json.dumps(checks, indent=2))
    return int(any(checks.values()))


if __name__ == "__main__":
    raise SystemExit(main())
