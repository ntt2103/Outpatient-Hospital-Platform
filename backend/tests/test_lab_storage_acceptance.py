import os
from errno import ENOSPC
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_clinical import TEST_PNG, ask, client_for, expect, review_result, start_encounter
from test_clinical import isolated_clinic as isolated_clinic

from app import cls_results
from app.core import engine
from app.models import (
    Attachment,
    AuditLog,
    ClinicalReviewTask,
    Encounter,
    Idempotency,
    Result,
    ServiceItem,
    StatusEvent,
)


@pytest.fixture
def lab_draft(isolated_clinic):
    doctor = client_for("doctor_test")
    technician = client_for("technician_test")
    reviewer = client_for("confirm_test")
    path, encounter = start_encounter(client_for("desk_test"), doctor, isolated_clinic)
    order = expect(doctor, "POST", f"{path}/service-orders", 201,
                   json={"items": [{"service_id": isolated_clinic["textual_id"]}]},
                   headers={"Idempotency-Key": uuid4().hex})
    ordered = ask(doctor, f"service-orders/{order['id']}/submit", order)["items"][0]
    item = f"lab/items/{ordered['id']}"
    ask(technician, f"{item}/accept", ordered)
    draft = expect(technician, "PUT", f"{item}/result-draft", json={"text_value": "Kết quả QA"})
    return technician, reviewer, encounter["id"], item, draft


def persisted_state(encounter_id, item_id, request_key):
    with Session(engine()) as db:
        encounter = db.get(Encounter, encounter_id)
        item = db.get(ServiceItem, item_id)
        versions = db.scalars(select(Result).where(Result.item_id == item_id).order_by(Result.id)).all()
        attachments = db.scalars(select(Attachment.storage_key).order_by(Attachment.storage_key)).all()
        audit = db.scalars(select(AuditLog.id).where(AuditLog.encounter_id == encounter_id).order_by(AuditLog.id)).all()
        events = db.scalars(select(StatusEvent.id).where(StatusEvent.encounter_id == encounter_id).order_by(StatusEvent.id)).all()
        reviews = db.scalars(select(ClinicalReviewTask.id).where(ClinicalReviewTask.encounter_id == encounter_id)).all()
        request_ids = db.scalars(select(Idempotency.key).where(Idempotency.key == request_key)).all()
        return {
            "encounter": (encounter.version, encounter.status, encounter.needs_clinical_review),
            "item": (item.version, item.status, item.assigned_to),
            "results": [(row.id, row.version, row.status) for row in versions],
            "attachments": attachments,
            "audit": audit,
            "events": events,
            "reviews": reviews,
            "requests": request_ids,
        }


def upload(technician, draft, name, key, status=201):
    return expect(technician, "POST", f"lab/results/{draft['id']}/attachments", status,
                  data={"expected_result_version": str(draft["version"])}, headers={"Idempotency-Key": key},
                  files={"file": (name, TEST_PNG, "image/png")})


def reject_file_replace_after(monkeypatch, successful_writes):
    written_paths = []

    def replace(source, target):
        if len(written_paths) == successful_writes:
            raise OSError(ENOSPC, "QA volume is full")
        os.replace(source, target)
        written_paths.append(target)

    file_os = SimpleNamespace(fsync=os.fsync, replace=replace, unlink=os.unlink)
    monkeypatch.setattr(cls_results, "os", file_os)
    return written_paths


def test_lab_storage_error_rolls_back_upload_and_releases_request_key(lab_draft, monkeypatch):
    technician, _, encounter_id, _, draft = lab_draft
    key = uuid4().hex
    before = persisted_state(encounter_id, draft["item_id"], key)
    with monkeypatch.context() as disk:
        reject_file_replace_after(disk, 0)
        problem = upload(technician, draft, "qa-upload.png", key, 503)

    assert problem["code"] == "FILE_STORAGE_UNAVAILABLE"
    assert persisted_state(encounter_id, draft["item_id"], key) == before
    assert not list(cls_results.settings.files_dir.iterdir())
    attachment = upload(technician, draft, "qa-upload.png", key)
    assert upload(technician, draft, "qa-upload.png", key) == attachment
    assert technician.get(f"lab/attachments/{attachment['id']}/download").content == TEST_PNG


def test_lab_storage_error_removes_partial_copies_and_keeps_confirmed_result(lab_draft, monkeypatch):
    technician, reviewer, encounter_id, item, draft = lab_draft
    first = upload(technician, draft, "qa-first.png", uuid4().hex)
    second = upload(technician, draft | {"version": first["result_version"]}, "qa-second.png", uuid4().hex)
    confirmed = review_result(technician, reviewer, item, draft | {"version": second["result_version"]})
    before_files = {path.name for path in cls_results.settings.files_dir.iterdir()}
    key = uuid4().hex
    before = persisted_state(encounter_id, draft["item_id"], key)
    amend_path = f"lab/results/{confirmed['id']}/amendments"
    reason = "Kiểm thử lỗi khi sao chép tệp thứ hai"
    with monkeypatch.context() as disk:
        copies = reject_file_replace_after(disk, 1)
        problem = ask(reviewer, amend_path, confirmed, 503, key=key, reason=reason)

    assert problem["code"] == "FILE_STORAGE_UNAVAILABLE"
    assert len(copies) == 1
    assert {path.name for path in cls_results.settings.files_dir.iterdir()} == before_files
    assert persisted_state(encounter_id, draft["item_id"], key) == before
    for attachment in (first, second):
        assert reviewer.get(f"lab/attachments/{attachment['id']}/download").content == TEST_PNG

    amendment = ask(reviewer, amend_path, confirmed, 201, key=key, reason=reason)
    assert len(amendment["attachments"]) == 2
    assert {row["id"] for row in amendment["attachments"]}.isdisjoint({first["id"], second["id"]})


def test_lab_database_rejection_after_file_install_removes_uncommitted_blob(lab_draft):
    technician, _, encounter_id, _, draft = lab_draft
    key = uuid4().hex
    before = persisted_state(encounter_id, draft["item_id"], key)
    with engine().begin() as db:
        db.exec_driver_sql("""
            CREATE FUNCTION reject_qa_attachment() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                RAISE check_violation USING MESSAGE = 'QA rejects attachment at commit';
            END;
            $$
        """)
        db.exec_driver_sql("""
            CREATE CONSTRAINT TRIGGER qa_reject_attachment_at_commit
            AFTER INSERT ON result_attachments DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW EXECUTE FUNCTION reject_qa_attachment()
        """)
    assert upload(technician, draft, "qa-rejected.png", key, 500)["code"] == "DATABASE_ERROR"
    assert persisted_state(encounter_id, draft["item_id"], key) == before
    assert not list(cls_results.settings.files_dir.iterdir())
