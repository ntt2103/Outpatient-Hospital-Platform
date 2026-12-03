import multiprocessing
from contextlib import contextmanager
from threading import Event
from uuid import uuid4

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
from test_clinical import client_for, expect, start_encounter
from test_clinical import isolated_clinic as isolated_clinic

from app.core import engine
from app.models import AuditLog, Idempotency, Payment


def payment_worker(sender, endpoint, payload, key, crash_at):
    from sqlalchemy import event

    # The test process stops this separate application worker only after it reports
    # that the payment, audit and replay record have all been flushed to PostgreSQL.
    pending = None
    wait_for_termination = Event()

    def stop_here():
        sender.send(pending)
        wait_for_termination.wait(60)
        raise RuntimeError("The payment QA worker was not terminated by the test")

    with client_for("cashier_test") as cashier:
        @event.listens_for(Session, "before_commit")
        def capture_uncommitted_payment(db):
            nonlocal pending
            row = db.scalar(select(Payment).where(Payment.request_key == key))
            if row is None:
                return
            audit_id = db.scalar(select(AuditLog.id).where(AuditLog.action == "RECORD_PAYMENT", AuditLog.target_id == row.id))
            saved = db.get(Idempotency, (row.cashier_id, f"payment:{row.encounter_id}", key))
            assert audit_id and saved.response["id"] == row.id and saved.response_status == 201
            pending = (row.id, db.execute(text("SELECT pg_backend_pid()")).scalar_one())
            if crash_at == "before_commit":
                stop_here()

        @event.listens_for(Session, "after_commit")
        def capture_committed_payment(db):
            if pending is not None and crash_at == "after_commit":
                stop_here()

        cashier.post(endpoint, json=payload, headers={"Idempotency-Key": key})


@contextmanager
def worker_at_commit_boundary(endpoint, payload, key, crash_at):
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    with receiver, sender:
        process = context.Process(target=payment_worker, args=(sender, endpoint, payload, key, crash_at))
        process.start()
        try:
            sender.close()
            assert receiver.poll(30), f"Payment worker did not reach {crash_at} (exit code {process.exitcode})"
            yield receiver.recv()
        finally:
            if process.is_alive():
                process.kill()
            process.join(10)
            assert process.exitcode is not None and process.exitcode != 0
            process.close()


def payment_counts(encounter_id, key, worker_database_pid):
    with Session(engine()) as db:
        observer_pid = db.execute(text("SELECT pg_backend_pid()")).scalar_one()
        assert observer_pid != worker_database_pid
        return (
            db.scalar(select(func.count(Payment.id)).where(Payment.encounter_id == encounter_id)),
            db.scalar(select(func.count(AuditLog.id)).where(
                AuditLog.encounter_id == encounter_id, AuditLog.action == "RECORD_PAYMENT",
            )),
            db.scalar(select(func.count(Idempotency.key)).where(Idempotency.key == key)),
        )


def test_payment_worker_death_at_commit_boundary_does_not_lose_or_repeat_writes(isolated_clinic):
    with client_for("desk_test") as desk, client_for("doctor_test") as doctor, client_for("cashier_test") as cashier:
        path, encounter = start_encounter(desk, doctor, isolated_clinic)
        endpoint = f"{path}/payments"
        baseline = expect(cashier, "GET", f"{path}/billing")
        payload = {"expected_financial_version": baseline["financial"]["financial_version"],
                   "amount": 45000, "method": "CASH"}
        key = uuid4().hex
        receipt_lookup = f"operations/payments.create:{encounter['id']}/requests/{key}"

        with worker_at_commit_boundary(endpoint, payload, key, "before_commit") as (_, worker_pid):
            assert payment_counts(encounter["id"], key, worker_pid) == (0, 0, 0)
        assert payment_counts(encounter["id"], key, worker_pid) == (0, 0, 0)
        assert expect(cashier, "GET", f"{path}/billing") == baseline
        expect(cashier, "GET", receipt_lookup, 404)

        with worker_at_commit_boundary(endpoint, payload, key, "after_commit") as (payment_id, worker_pid):
            assert payment_counts(encounter["id"], key, worker_pid) == (1, 1, 1)
        saved = expect(cashier, "GET", receipt_lookup)
        assert saved["status"] == "SUCCEEDED" and saved["resource_id"] == payment_id
        replay = cashier.post(endpoint, json=payload, headers={"Idempotency-Key": key})
        assert replay.status_code == 201 and replay.headers["Idempotency-Replayed"] == "true"
        assert replay.json()["id"] == payment_id
        ledger = expect(cashier, "GET", f"{path}/billing")
        assert ledger["financial"]["balance"] == baseline["financial"]["balance"] - payload["amount"]
        assert payment_counts(encounter["id"], key, worker_pid) == (1, 1, 1)
