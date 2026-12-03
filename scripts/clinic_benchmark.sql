\set ON_ERROR_STOP on
BEGIN;

CREATE TEMP TABLE benchmark_cases ON COMMIT DROP AS
SELECT p.id AS patient_id, p.code AS patient_code, p.full_name, p.dob,
       r.id AS room_id, r.name AS room_name, r.consultation_price,
       dr.doctor_id, provider.id AS doctor_user_id,
       trim(right(p.full_name, 4)) || '-' || slot.number AS suffix, slot.number AS slot,
       right(p.full_name, 4)::integer AS queue_no,
       date '2025-06-01' + (slot.number - 1) AS queue_date,
       timestamptz '2025-06-01 09:00:00+07' + (slot.number - 1) * interval '1 day'
           + right(p.full_name, 4)::integer * interval '1 second' AS checked_in,
       s.id AS service_id, s.name AS service_name, s.department_id, s.current_price AS service_price,
       tech.id AS technician, approver.id AS approver, cashier.id AS cashier, manager.id AS manager
FROM patients p
CROSS JOIN (VALUES (1, 'DEMO-R1', 'demo-doctor-a'), (2, 'DEMO-R2', 'demo-doctor-a'), (3, 'DEMO-R3', 'demo-doctor-b'))
    AS slot(number, room_code, username)
JOIN rooms r ON r.code = slot.room_code AND r.active
JOIN users provider ON provider.username = slot.username AND provider.active
JOIN doctors d ON d.user_id = provider.id
JOIN doctor_rooms dr ON dr.doctor_id = d.id AND dr.room_id = r.id AND dr.active
JOIN services s ON s.code = 'DEMO-S1' AND s.active AND s.result_kind = 'TEXT'
JOIN users tech ON tech.username = 'demo-tech-b' AND tech.department_id = s.department_id AND tech.active
JOIN users approver ON approver.username = 'demo-approver-b' AND approver.department_id = s.department_id AND approver.active
JOIN users cashier ON cashier.username = 'demo-cash-a' AND cashier.active
JOIN users manager ON manager.username = 'demo-manager' AND manager.active
WHERE p.full_name ~ '^CNPM-BENCH BN [0-9]{4}$';

DO $$ BEGIN
    IF (SELECT count(*) FROM benchmark_cases) <> 3000
       OR EXISTS (SELECT 1 FROM patients WHERE full_name !~ '^CNPM-BENCH BN [0-9]{4}$')
       OR EXISTS (SELECT 1 FROM encounters WHERE code NOT LIKE 'BENCH-%' AND reason NOT LIKE 'Benchmark sample %') THEN
        RAISE EXCEPTION 'Use the dedicated database created by clinic_demo.py --benchmark before running this fixture.';
    END IF;
END $$;

INSERT INTO encounters (code, patient_id, doctor_id, room_id, status, queue_date, queue_no, reason, checked_in_at,
                        started_at, clinical_completed_at, completed_at, first_completed_at)
SELECT 'BENCH-' || suffix, patient_id, doctor_id, room_id,
       CASE slot WHEN 1 THEN 'COMPLETED' WHEN 2 THEN 'CLINICAL_DONE' ELSE 'IN_EXAM' END,
       queue_date, queue_no, 'Benchmark synthetic visit', checked_in, checked_in + interval '1 minute',
       CASE WHEN slot <> 3 THEN checked_in + interval '20 minutes' END,
       CASE WHEN slot = 1 THEN checked_in + interval '25 minutes' END,
       CASE WHEN slot = 1 THEN checked_in + interval '25 minutes' END
FROM benchmark_cases ON CONFLICT (code) DO NOTHING;

INSERT INTO queue_counters (room_id, queue_date, last_number)
SELECT room_id, queue_date, max(queue_no) FROM benchmark_cases GROUP BY room_id, queue_date
ON CONFLICT (room_id, queue_date) DO UPDATE SET last_number = greatest(queue_counters.last_number, EXCLUDED.last_number);

CREATE TEMP TABLE benchmark_visits ON COMMIT DROP AS
SELECT b.*, e.id AS encounter_id FROM benchmark_cases b JOIN encounters e ON e.code = 'BENCH-' || b.suffix;

INSERT INTO service_orders (code, encounter_id, ordered_by, notes, sent_at, report_date)
SELECT 'BENCH-CLS-' || suffix, encounter_id, doctor_user_id, 'Benchmark synthetic order', checked_in + interval '2 minutes', queue_date
FROM benchmark_visits ON CONFLICT (code) DO NOTHING;

INSERT INTO service_order_items (order_id, service_id, service_name_snapshot, result_kind_snapshot, department_snapshot_id,
                                 status, assigned_to, accepted_at, first_confirmed_at, note)
SELECT o.id, b.service_id, b.service_name, 'TEXT', b.department_id, 'CONFIRMED', b.technician,
       b.checked_in + interval '4 minutes', b.checked_in + interval '10 minutes', ''
FROM benchmark_visits b JOIN service_orders o ON o.code = 'BENCH-CLS-' || b.suffix
WHERE NOT EXISTS (SELECT 1 FROM service_order_items i WHERE i.order_id = o.id AND i.service_id = b.service_id);

CREATE TEMP TABLE benchmark_items ON COMMIT DROP AS
SELECT b.*, i.id AS item_id FROM benchmark_visits b
JOIN service_orders o ON o.code = 'BENCH-CLS-' || b.suffix JOIN service_order_items i ON i.order_id = o.id;

INSERT INTO service_results (item_id, version_no, status, text_value, author_id, confirmed_at, confirmed_by)
SELECT item_id, 1, 'CONFIRMED', 'Benchmark synthetic result', technician, checked_in + interval '10 minutes', approver
FROM benchmark_items ON CONFLICT (item_id, version_no) DO NOTHING;

INSERT INTO medical_records (encounter_id)
SELECT encounter_id FROM benchmark_visits ON CONFLICT (encounter_id) DO NOTHING;

INSERT INTO medical_record_versions (record_id, version_no, status, symptoms, exam_notes, diagnoses, conclusion,
                                     disposition, author_id, confirmed_by, confirmed_at)
SELECT r.id, 1, 'CONFIRMED', 'Benchmark history', 'Benchmark synthetic exam',
       '[{"description":"Benchmark synthetic diagnosis","is_primary":true}]'::jsonb, 'Benchmark synthetic conclusion',
       'COMPLETED', b.doctor_user_id, b.doctor_user_id, b.checked_in + interval '17 minutes'
FROM benchmark_items b JOIN medical_records r ON r.encounter_id = b.encounter_id WHERE b.slot <> 3
ON CONFLICT (record_id, version_no) DO NOTHING;

INSERT INTO medical_record_result_refs (record_version_id, result_version_id)
SELECT v.id, s.id FROM benchmark_items b JOIN medical_records r ON r.encounter_id = b.encounter_id
JOIN medical_record_versions v ON v.record_id = r.id AND v.version_no = 1
JOIN service_results s ON s.item_id = b.item_id AND s.version_no = 1 ON CONFLICT DO NOTHING;

INSERT INTO charges (encounter_id, source_event_id, source_kind, service_item_id, description, original_unit_price, unit_price)
SELECT encounter_id, 'BENCH-CONSULT-' || suffix, 'CONSULTATION', NULL, room_name, consultation_price, consultation_price FROM benchmark_items
UNION ALL
SELECT encounter_id, 'BENCH-SERVICE-' || suffix, 'CLS', item_id, service_name, service_price, service_price FROM benchmark_items
ON CONFLICT (source_event_id) DO NOTHING;

INSERT INTO payments (encounter_id, code, amount, method, cashier_id, paid_at, request_key, document_snapshot)
SELECT b.encounter_id, 'BENCH-PAY-' || b.suffix, b.consultation_price + b.service_price, 'CASH', b.cashier,
       b.checked_in + interval '23 minutes', 'benchmark-payment-' || b.suffix,
       jsonb_build_object('clinic_name','Demo clinic','encounter_code','BENCH-' || b.suffix,'code','BENCH-PAY-' || b.suffix,
                          'patient_code',b.patient_code,'patient_name',b.full_name,'patient_dob',b.dob,'cashier','Demo cashier',
                          'paid_at',b.checked_in + interval '23 minutes','amount',b.consultation_price + b.service_price,
                          'method','CASH','snapshot_status','RECORDED','balance_before',b.consultation_price + b.service_price,'balance_after',0)
FROM benchmark_items b WHERE slot = 1 ON CONFLICT (code) DO NOTHING;

CREATE TEMP TABLE benchmark_finance ON COMMIT DROP AS
SELECT b.*, p.id AS payment_id, p.code AS payment_code, c.id AS charge_id,
       jsonb_build_object('clinic_name','Demo clinic','encounter_code','BENCH-' || b.suffix,'patient_code', b.patient_code,
                          'patient_name',b.full_name,'patient_dob',b.dob) AS subject
FROM benchmark_items b JOIN payments p ON p.code = 'BENCH-PAY-' || b.suffix
JOIN charges c ON c.source_event_id = 'BENCH-SERVICE-' || b.suffix WHERE b.slot = 1 AND b.queue_no <= 30;

INSERT INTO reconciliation_issues (encounter_id, charge_id, payment_id, service_item_id, kind, reason, opened_by, created_at)
SELECT encounter_id, charge_id, payment_id, item_id, 'FEE_ERROR', 'Benchmark synthetic reconciliation', manager,
       checked_in + interval '23 minutes 10 seconds'
FROM benchmark_finance b WHERE NOT EXISTS (
    SELECT 1 FROM reconciliation_issues i WHERE i.encounter_id = b.encounter_id AND i.reason = 'Benchmark synthetic reconciliation'
);

CREATE TEMP TABLE benchmark_issues ON COMMIT DROP AS
SELECT b.*, i.id AS issue_id FROM benchmark_finance b JOIN reconciliation_issues i ON i.encounter_id = b.encounter_id
    AND i.reason = 'Benchmark synthetic reconciliation';

INSERT INTO charge_adjustments (encounter_id, issue_id, charge_id, delta_amount, approved_by, reason, created_at)
SELECT encounter_id, issue_id, charge_id, changes.delta, manager, 'Benchmark synthetic adjustment', checked_in + changes.delay
FROM benchmark_issues b CROSS JOIN (VALUES (-10000, interval '23 minutes 20 seconds'), (1000, interval '24 minutes 30 seconds'))
    AS changes(delta, delay)
WHERE NOT EXISTS (SELECT 1 FROM charge_adjustments a WHERE a.issue_id = b.issue_id AND a.delta_amount = changes.delta);

INSERT INTO refunds (encounter_id, issue_id, payment_id, code, amount, method, recorded_by, recorded_at, reason, request_key, document_snapshot)
SELECT encounter_id, issue_id, payment_id, 'BENCH-REF-' || suffix, 10000, 'CASH', cashier,
       checked_in + interval '23 minutes 30 seconds', 'Benchmark synthetic refund', 'benchmark-refund-' || suffix,
       subject || jsonb_build_object('code','BENCH-REF-' || suffix,'payment_code',payment_code,'amount',10000,'method','CASH',
                                     'recorded_at',checked_in + interval '23 minutes 30 seconds','recorded_by','Demo cashier',
                                     'balance_before',-10000,'balance_after',0,'reason','Benchmark synthetic refund')
FROM benchmark_issues ON CONFLICT (code) DO NOTHING;

INSERT INTO payment_corrections (encounter_id, issue_id, root_payment_id, code, target_type, target_id, amount, delta_amount,
                                 reason, evidence_note, approved_by, approved_at, request_key, document_snapshot)
SELECT b.encounter_id, b.issue_id, b.payment_id, 'BENCH-EDIT-' || b.suffix, 'REFUND', r.id, 1000, 1000,
       'Benchmark synthetic correction', 'Benchmark supplied evidence', b.manager, b.checked_in + interval '24 minutes',
       'benchmark-correction-' || b.suffix,
       b.subject || jsonb_build_object('code','BENCH-EDIT-' || b.suffix,'root_payment_code',b.payment_code,'target_code',r.code,
                                       'target_type','REFUND','amount',1000,'delta_amount',1000,'approved_at',b.checked_in + interval '24 minutes',
                                       'approved_by','Demo manager','balance_before',0,'balance_after',-1000,
                                       'reason','Benchmark synthetic correction','evidence_note','Benchmark supplied evidence')
FROM benchmark_issues b JOIN refunds r ON r.code = 'BENCH-REF-' || b.suffix ON CONFLICT (code) DO NOTHING;

UPDATE reconciliation_issues i SET status = 'RESOLVED', resolved_at = b.checked_in + interval '24 minutes 45 seconds',
    resolved_by = b.manager, resolution_note = 'Benchmark synthetic reconciliation resolved'
FROM benchmark_issues b WHERE i.id = b.issue_id AND i.status = 'OPEN';

INSERT INTO status_history (encounter_id, actor_id, from_status, to_status, created_at)
SELECT b.encounter_id, b.doctor_user_id, events.previous, events.status, b.checked_in + events.delay
FROM benchmark_visits b CROSS JOIN (VALUES (NULL::text,'WAITING',interval '0 minutes',3),
    ('WAITING','IN_EXAM',interval '1 minute',3), ('IN_EXAM','CLINICAL_DONE',interval '20 minutes',2),
    ('CLINICAL_DONE','COMPLETED',interval '25 minutes',1)) AS events(previous,status,delay,last_slot)
WHERE b.slot <= events.last_slot AND NOT EXISTS (
    SELECT 1 FROM status_history h WHERE h.encounter_id = b.encounter_id AND h.to_status = events.status
);

INSERT INTO analytics_dirty_days (report_date, revision)
SELECT DISTINCT queue_date, 1 FROM benchmark_visits ON CONFLICT (report_date) DO NOTHING;

DO $$ BEGIN
    IF (SELECT count(*) FROM benchmark_items) <> 3000
       OR (SELECT count(*) FROM charges WHERE source_event_id LIKE 'BENCH-%') <> 6000
       OR (SELECT count(*) FROM service_results s JOIN benchmark_items b ON b.item_id = s.item_id) <> 3000
       OR (SELECT count(*) FROM benchmark_issues) <> 30 THEN
        RAISE EXCEPTION 'Benchmark fixture counts do not match expected volumes.';
    END IF;
END $$;
COMMIT;

SELECT (SELECT count(*) FROM patients WHERE full_name LIKE 'CNPM-BENCH BN %') AS patients,
       (SELECT count(*) FROM encounters WHERE code LIKE 'BENCH-%') AS visits,
       (SELECT count(*) FROM charges WHERE source_event_id LIKE 'BENCH-%') AS charges,
       (SELECT count(*) FROM service_results) AS results;
