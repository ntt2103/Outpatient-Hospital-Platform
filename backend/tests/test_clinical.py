import os
from base64 import b64decode
from dataclasses import replace
from datetime import date
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from psycopg import sql
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app import cls_results
from app.core import API_PREFIX, engine
from app.identity import passwords
from app.main import app
from app.models import Department, Doctor, DoctorRoom, Medication, Patient, Room, Service, User, UserRole
from app.seed import initialize

PASSWORD = "Password for clinic QA only"
TEST_PNG = b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aYV0AAAAASUVORK5CYII="
)


@pytest.fixture
def isolated_clinic(monkeypatch, tmp_path):
    admin_dsn = os.getenv("CLINIC_TEST_ADMIN_DSN")
    if not admin_dsn:
        pytest.skip("Cần CLINIC_TEST_ADMIN_DSN để tạo database kiểm thử riêng.")
    name = f"cnpm_clinical_{uuid4().hex[:12]}"
    with psycopg.connect(admin_dsn, autocommit=True) as control:
        control.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            url = make_url(admin_dsn).set(drivername="postgresql+psycopg", database=name)
            monkeypatch.setenv("CLINIC_DATABASE_URL", url.render_as_string(hide_password=False))
            monkeypatch.setattr(cls_results, "settings", replace(cls_results.settings, files_dir=tmp_path))
            engine.cache_clear()
            config = Config(Path(__file__).resolve().parents[1] / "alembic.ini")
            command.upgrade(config, "head")
            with Session(engine()) as db:
                initialize(db, PASSWORD)
                yield seed_scenario(db)
        finally:
            engine().dispose()
            engine.cache_clear()
            control.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def seed_scenario(db):
    clinic = Department(code="OP-QA", name="Khoa ngoại trú thử")
    laboratory = Department(code="LAB-QA", name="Khoa CLS thử")
    db.add_all([clinic, laboratory])
    db.flush()
    room = Room(code="R-QA", name="Phòng khám thử", department_id=clinic.id, consultation_price=50000)
    patient = Patient(code="BN-QA", full_name="Người thử", name_key="nguoi thu", dob=date(1990, 1, 1), gender="UNKNOWN")
    medication = Medication(code="MED-QA", name="Thuốc giả lập", strength="Mẫu", form="Mẫu")
    numeric = Service(
        code="CLS-NUM-QA", name="Dịch vụ số thử", department_id=laboratory.id,
        current_price=30000, kind="LAB", result_kind="NUMERIC", default_unit="đơn vị thử",
    )
    textual = Service(
        code="CLS-TXT-QA", name="Dịch vụ văn bản thử", department_id=laboratory.id,
        current_price=20000, kind="LAB", result_kind="TEXT",
    )
    db.add_all([room, patient, medication, numeric, textual])
    password_hash = passwords.hash(PASSWORD)
    roles = {
        "doctor_test": (clinic.id, ("DOCTOR",)),
        "other_doctor": (clinic.id, ("DOCTOR",)),
        "desk_test": (None, ("RECEPTION",)),
        "technician_test": (laboratory.id, ("CLS",)),
        "confirm_test": (laboratory.id, ("CLS", "CLS_CONFIRM")),
        "other_cls": (clinic.id, ("CLS", "CLS_CONFIRM")),
        "cashier_test": (None, ("CASHIER",)),
    }
    users = {}
    for username, (department_id, codes) in roles.items():
        user = User(username=username, display_name=username, department_id=department_id, password_hash=password_hash)
        db.add(user)
        db.flush()
        users[username] = user
        db.add_all([UserRole(user_id=user.id, role_code=role) for role in codes])
    doctor = Doctor(user_id=users["doctor_test"].id, code="BS-QA")
    db.add(doctor)
    db.flush()
    db.add(DoctorRoom(doctor_id=doctor.id, room_id=room.id))
    result = {
        "patient_id": patient.id, "room_id": room.id, "doctor_id": doctor.id,
        "medication_id": medication.id, "numeric_id": numeric.id, "textual_id": textual.id,
        "other_department_id": clinic.id,
    }
    db.commit()
    return result


def client_for(username, password=PASSWORD):
    client = TestClient(app, base_url=f"http://testserver{API_PREFIX}/", headers={"X-Clinic-ID-Format": "number"})
    response = client.post("auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    return client


def expect(client, method, path, expected=200, **kwargs):
    response = client.request(method, path, **kwargs)
    assert response.status_code == expected, response.text
    return response.json()


def ask(client, path, entity, expected=200, *, key=None, **data):
    return expect(
        client, "POST", path, expected, json={"expected_version": entity["version"], **data},
        headers={"Idempotency-Key": key or uuid4().hex},
    )


def review_result(technician, reviewer, item, draft):
    path = f"results/{draft['id']}"
    submitted = ask(technician, f"{path}/submit", draft, key=uuid4().hex,
                    expected_item_version=expect(technician, "GET", item)["version"])
    return ask(reviewer, f"{path}/confirm", submitted, key=uuid4().hex,
               expected_item_version=expect(reviewer, "GET", item)["version"])


def start_encounter(desk, doctor, ids):
    encounter = expect(
        desk, "POST", "encounters", 201,
        json={field: ids[field] for field in ("patient_id", "room_id", "doctor_id")} | {"reason": "Lượt thử"},
        headers={"Idempotency-Key": "qa-encounter-001"},
    )
    path = f"encounters/{encounter['id']}"
    return path, ask(doctor, f"{path}/start", encounter, key="qa-start-001")


def confirm_medical_and_prescription(doctor, path, medication_id):
    data = {
        "expected_version": 0, "symptoms": "Triệu chứng giả lập", "exam_notes": "Khám thử",
        "diagnoses": [{"description": "Chẩn đoán giả lập", "is_primary": True}],
        "conclusion": "Kết luận mô phỏng", "disposition": "COMPLETED", "vitals": {"spo2_percent": 100},
    }
    record = expect(doctor, "PUT", f"{path}/medical-record", json=data)
    expect(doctor, "PUT", f"{path}/medical-record", 409, json=data)
    medical = f"medical-records/{record['id']}"
    unsigned = record
    record_key = uuid4().hex
    record = ask(doctor, f"{medical}/confirm", unsigned, key=record_key)
    assert ask(doctor, f"{medical}/confirm", unsigned, key=record_key) == record
    assert ask(doctor, f"{medical}/confirm", record, 409, key=record_key)["code"] == "IDEMPOTENCY_KEY_REUSED"
    revised = ask(doctor, f"{medical}/revise", record, reason="Bổ sung ghi chú giả lập")
    assert revised["draft"]["version_no"] == 2
    assert revised["current"]["version_no"] == 1
    discard = f"medical-record-versions/{revised['draft']['id']}/discard"
    ask(doctor, discard, record, 409, reason="Từ bản đã cũ")
    discarded = ask(doctor, discard, revised, reason="Giữ bản đã xác nhận")
    assert discarded["draft"] is None and discarded["current"]["version_no"] == 1
    assert discarded["history"][0]["status"] == "DISCARDED"
    assert discarded["history"][0]["discard_reason"] == "Giữ bản đã xác nhận"
    revised = ask(doctor, f"{medical}/revise", discarded, reason="Tạo bản bổ sung khác")
    signed = ask(doctor, f"{medical}/confirm", revised)
    assert [row["status"] for row in signed["history"]] == ["CONFIRMED", "DISCARDED", "SUPERSEDED"]
    assert signed["current"]["supersedes_id"] == signed["history"][2]["id"]
    assert signed["current"]["vitals"] == {"spo2_percent": 100}

    line = {
        "medication_id": medication_id, "dose": "Dữ liệu thử", "route": "Dữ liệu thử",
        "frequency": "Dữ liệu thử", "duration_days": 2, "quantity": 1,
    }
    endpoint = f"{path}/prescriptions"
    headers = {"Idempotency-Key": "qa-prescription-invalid-001"}
    for field in ("quantity", "duration_days"):
        expect(doctor, "POST", endpoint, 422, json={"items": [{**line, field: 0}]}, headers=headers)
    duplicate = expect(doctor, "POST", endpoint, 422, json={"items": [line, line]}, headers=headers)
    assert "items.1.line_note" in duplicate["field_errors"]
    headers = {"Idempotency-Key": "qa-prescription-create-001"}
    prescription = expect(doctor, "POST", endpoint, 201, json={"items": []}, headers=headers)
    assert expect(doctor, "POST", endpoint, 201, json={"items": []}, headers=headers) == prescription
    expect(doctor, "POST", endpoint, 409, json={"items": []}, headers={"Idempotency-Key": "qa-other-draft-001"})
    rx = f"prescriptions/{prescription['id']}"
    ask(doctor, f"{rx}/confirm", prescription, 422)
    items = [line, {**line, "line_note": "Dòng thứ hai theo kịch bản kiểm thử"}]
    prescription = expect(doctor, "PATCH", rx, json={"expected_version": prescription["version"], "items": items})
    draft_document = expect(doctor, "GET", f"{rx}/print")
    assert draft_document["snapshot_status"] == "UNSIGNED" and draft_document["revision_no"] == 1
    confirm_key = uuid4().hex
    expect(doctor, "POST", f"{rx}/confirm", 422, json={"expected_version": prescription["version"]})
    before_confirm = prescription
    prescription = ask(doctor, f"{rx}/confirm", before_confirm, key=confirm_key)
    assert ask(doctor, f"{rx}/confirm", before_confirm, key=confirm_key) == prescription
    assert ask(doctor, f"{rx}/confirm", prescription, 409, key=confirm_key)["code"] == "IDEMPOTENCY_KEY_REUSED"
    operation = expect(doctor, "GET", f"operations/prescriptions.confirm:{prescription['id']}/requests/{confirm_key}")
    assert operation["resource_id"] == prescription["id"] and operation["response_status"] == 200
    assert prescription["items"][0]["duration_days"] == 2
    document = expect(doctor, "GET", f"{rx}/print")
    assert document["snapshot_status"] == "RECORDED" and document["status"] == "CONFIRMED"
    assert document["doctor_name"] == "doctor_test" and document["patient_code"] == "BN-QA"
    with Session(engine()) as db:
        db.get(Medication, medication_id).name = "Đã đổi tên danh mục"
        db.commit()
    assert expect(doctor, "GET", f"{rx}/print") == document
    handed_over = ask(doctor, f"{rx}/handover", prescription)
    assert handed_over["handed_over_by"] == prescription["confirmed_by"]
    replacement_key = uuid4().hex
    replacement = ask(doctor, f"{rx}/replace", handed_over, 201, key=replacement_key, reason="Thay đơn thử")
    assert ask(doctor, f"{rx}/replace", handed_over, 201, key=replacement_key, reason="Thay đơn thử") == replacement
    assert expect(doctor, "GET", rx)["status"] == "HANDED_OVER"
    new_path = f"prescriptions/{replacement['id']}"
    new_rx = ask(doctor, f"{new_path}/confirm", replacement)
    assert new_rx["replaces_id"] == handed_over["id"]
    assert new_rx["revision_no"] == 2
    assert len(new_rx["items"]) == 2
    assert expect(doctor, "GET", rx)["status"] == "SUPERSEDED"
    assert expect(doctor, "GET", f"{rx}/print")["status"] == "SUPERSEDED"


def test_left_early_clinical_draft_accepts_missing_diagnoses_with_documented_reason(isolated_clinic):
    doctor = client_for("doctor_test")
    path, _ = start_encounter(client_for("desk_test"), doctor, isolated_clinic)
    endpoint = f"{path}/medical-record"
    initial = expect(doctor, "GET", endpoint)
    assert initial["id"] is not None and initial["draft"] is None
    draft = {
        "expected_version": initial["version"], "disposition": "LEFT_EARLY",
        "conclusion": "Bệnh nhân rời khu khám trước khi khám và chưa được chẩn đoán.",
    }
    expect(doctor, "PUT", endpoint, 422, json={**draft, "vitals": {"spo2_percent": 101}})
    record = expect(doctor, "PUT", endpoint, json=draft)
    expect(doctor, "PUT", endpoint, 409, json=draft)
    confirm = f"medical-records/{record['id']}/confirm"
    assert "no_diagnosis_reason" in ask(doctor, confirm, record, 422)["field_errors"]
    record = expect(doctor, "PUT", endpoint, json={
        **draft, "expected_version": record["version"], "no_diagnosis_reason": "Chưa tiến hành thăm khám",
        "allergy_status": "HAS_ALLERGIES",
    })
    assert "allergy_notes" in ask(doctor, confirm, record, 422)["field_errors"]
    record = expect(doctor, "PUT", endpoint, json={
        **draft, "expected_version": record["version"], "no_diagnosis_reason": "Chưa tiến hành thăm khám",
        "allergy_status": "UNKNOWN", "vitals": {"spo2_percent": 0},
    })
    confirmed = ask(doctor, confirm, record)["current"]
    assert confirmed["diagnoses"] == [] and confirmed["disposition"] == "LEFT_EARLY"
    assert confirmed["vitals"] == {"spo2_percent": 0}


def test_clinical_confirmation_signs_exact_draft_and_rolls_back_when_blocked(isolated_clinic):
    doctor = client_for("doctor_test")
    path, visit = start_encounter(client_for("desk_test"), doctor, isolated_clinic)
    record = expect(doctor, "PUT", f"{path}/medical-record/draft", json={
        "disposition": "LEFT_EARLY", "conclusion": "Rời trước khi thăm khám",
        "no_diagnosis_reason": "Bệnh nhân quyết định về trước",
    })
    order = expect(doctor, "POST", f"{path}/service-orders", 201, json={"items": []}, headers={"Idempotency-Key": uuid4().hex})
    endpoint = f"{path}/clinical-confirmation"
    key = {"Idempotency-Key": uuid4().hex}
    payload = {"expected_encounter_version": visit["version"], "draft_version_id": record["draft"]["id"], "result_version_ids": []}
    expect(doctor, "POST", endpoint, 422, json={**payload, "no_change_review": True}, headers=key)
    expect(doctor, "POST", endpoint, 409, json=payload, headers=key)
    unchanged = expect(doctor, "GET", f"{path}/medical-record")
    assert unchanged["current"] is None and unchanged["draft"]["id"] == record["draft"]["id"]
    ask(doctor, f"service-orders/{order['id']}/cancel", order, reason="Bỏ phiếu nháp", key=uuid4().hex)
    visit = expect(doctor, "GET", path)
    payload["expected_encounter_version"] = visit["version"]
    closed = expect(doctor, "POST", endpoint, json=payload, headers=key)
    assert closed["status"] == "CLINICAL_DONE"
    confirmed = expect(doctor, "GET", f"{path}/medical-record")
    assert confirmed["current"]["id"] == record["draft"]["id"]
    assert len(confirmed["history"]) == 1
    amend_path = f"{path}/medical-record/amendments"
    amend_key = {"Idempotency-Key": uuid4().hex}
    amend = {"expected_encounter_version": closed["version"], "reason": "Bổ sung quan sát sau kiểm thử"}
    expect(doctor, "POST", amend_path, 409, json={**amend, "expected_encounter_version": closed["version"] - 1}, headers=amend_key)
    amended = expect(doctor, "POST", amend_path, json=amend, headers=amend_key)
    assert expect(doctor, "POST", amend_path, json=amend, headers=amend_key) == amended
    assert amended["draft"]["supersedes_id"] == confirmed["current"]["id"]
    assert expect(doctor, "GET", path)["needs_clinical_review"]
    versions = expect(doctor, "GET", f"{path}/medical-record/versions?page=2&page_size=1")
    assert versions["total"] == 2 and versions["items"][0]["id"] == confirmed["current"]["id"]


def test_clinical_versioning_cls_scope_attachments_and_closing(isolated_clinic):
    ids = isolated_clinic
    doctor = client_for("doctor_test")
    colleague = client_for("other_doctor")
    desk = client_for("desk_test")
    tech = client_for("technician_test")
    confirmer = client_for("confirm_test")
    other_department = client_for("other_cls")
    cashier = client_for("cashier_test")
    path, encounter = start_encounter(desk, doctor, ids)

    expect(desk, "GET", f"{path}/medical-record", 403)
    expect(colleague, "GET", f"{path}/medical-record", 404)
    confirm_medical_and_prescription(doctor, path, ids["medication_id"])
    history_path = f"patients/{ids['patient_id']}/clinical-history"
    expect(desk, "GET", history_path, 403)
    expect(cashier, "GET", history_path, 403)
    expect(colleague, "GET", history_path, 404)
    assert expect(doctor, "GET", history_path)["items"][0]["record"]["conclusion"] == "Kết luận mô phỏng"
    orders = f"{path}/service-orders"
    empty = expect(doctor, "POST", orders, 201, json={"items": []}, headers={"Idempotency-Key": "qa-empty-order"})
    ask(doctor, f"service-orders/{empty['id']}/submit", empty, 422, key="qa-submit-empty")
    ask(doctor, f"service-orders/{empty['id']}/cancel", empty, reason="Hủy phiếu trống", key=uuid4().hex)

    ordered = expect(
        doctor, "POST", orders, 201, json={"items": [
            {"service_id": ids["numeric_id"]}, {"service_id": ids["textual_id"]},
        ]}, headers={"Idempotency-Key": "qa-create-order"},
    )
    order_path = f"service-orders/{ordered['id']}"
    expect(tech, "GET", order_path, 404)
    assert expect(cashier, "GET", f"{path}/charges")["total"] == 1
    encounter_version = expect(doctor, "GET", path)["version"]
    stale = ask(doctor, f"{order_path}/submit", ordered, 409, key="qa-submit-order",
                expected_encounter_version=encounter_version - 1)
    assert stale["code"] == "VERSION_CONFLICT"
    assert expect(cashier, "GET", f"{path}/charges")["total"] == 1
    submitted = ask(doctor, f"{order_path}/submit", ordered, key="qa-submit-order", expected_encounter_version=encounter_version)
    assert ask(doctor, f"{order_path}/submit", ordered, key="qa-submit-order", expected_encounter_version=encounter_version) == submitted
    numeric, textual = submitted["items"]
    charges = {
        row["service_item_id"]: row for row in expect(cashier, "GET", f"{path}/charges")["items"]
    }
    assert set(charges) == {None, numeric["id"], textual["id"]}
    assert charges[numeric["id"]]["original_unit_price"] == 30000
    assert charges[textual["id"]]["original_unit_price"] == 20000
    item = f"service-order-items/{numeric['id']}"
    expect(other_department, "GET", item, 404)
    assert expect(other_department, "GET", "service-order-items")["total"] == 0
    assert expect(tech, "GET", "service-order-items?status=PENDING&q=D%E1%BB%8Bch")["total"] == 2
    with Session(engine()) as db:
        service = db.get(Service, ids["numeric_id"])
        service.name, service.current_price = "Tên danh mục đổi sau khi gửi", 70000
        service.result_kind = "TEXT"
        db.commit()
    snapshot = expect(tech, "GET", item)["service"]
    assert snapshot["name"] == "Dịch vụ số thử" and snapshot["result_kind"] == "NUMERIC"
    info_key = uuid4().hex
    pending = ask(tech, f"{item}/request-info", numeric, key=info_key, reason="Thiếu ghi chú thử")
    assert ask(tech, f"{item}/request-info", numeric, key=info_key, reason="Thiếu ghi chú thử") == pending
    supplied = ask(doctor, f"{item}/supplement", pending, note="Bổ sung ghi chú thử")
    accepted = ask(tech, f"{item}/accept", supplied, key="qa-accept-item")
    assert accepted["charge_id"] == charges[numeric["id"]]["id"]
    assert ask(tech, f"{item}/accept", supplied, key="qa-accept-item")["charge_id"] == accepted["charge_id"]
    assert ask(tech, f"{item}/accept", accepted, 409, key="qa-accept-again")["code"] == "INVALID_STATE"

    lab_item = f"lab/items/{numeric['id']}"
    draft = expect(tech, "PUT", f"{lab_item}/result-draft", json={})
    assert expect(tech, "PUT", f"{lab_item}/result-draft", 409, json={})["code"] == "VERSION_CONFLICT"
    assert expect(tech, "GET", lab_item)["status"] == "IN_PROGRESS"
    assert expect(tech, "GET", item)["status"] == "RESULT_DRAFT"
    result_path = f"results/{draft['id']}"
    assert expect(doctor, "GET", f"{item}/results")["items"] == []
    item_version = expect(tech, "GET", item)["version"]
    ask(tech, f"{result_path}/confirm", draft, 403, key=uuid4().hex, expected_item_version=item_version)
    ask(confirmer, f"{result_path}/confirm", draft, 409, key=uuid4().hex, expected_item_version=item_version)
    ask(tech, f"{result_path}/submit", draft, 422, key=uuid4().hex, expected_item_version=item_version)
    expect(tech, "PATCH", result_path, 422, json={"expected_version": draft["version"], "numeric_value": 1.23, "unit": "đơn vị thử"})
    expect(tech, "PATCH", result_path, 422, json={"expected_version": draft["version"], "numeric_value": "0.0000000"})
    assert expect(tech, "PATCH", result_path, 422, json={
        "expected_version": draft["version"], "numeric_value": "0", "unit": "đơn vị không khớp",
    })["code"] == "RESULT_UNIT_MISMATCH"
    with Session(engine()) as db:
        db.get(Service, ids["numeric_id"]).default_unit = "đơn vị mới trong danh mục"
        db.commit()
    draft = expect(
        tech, "PUT", f"{lab_item}/result-draft",
        json={"expected_version": draft["version"], "numeric_value": "0.000001", "interpretation": "Diễn giải kiểm thử"},
    )
    assert draft["unit"] == "đơn vị thử" and draft["interpretation"] == "Diễn giải kiểm thử"
    expect(
        tech, "POST", f"{result_path}/attachments", 422, data={"expected_version": str(draft["version"])},
        headers={"Idempotency-Key": uuid4().hex},
        files={"file": ("khong-phai-anh.png", b"bad format", "image/png")},
    )
    expect(
        tech, "POST", f"{result_path}/attachments", 413, data={"expected_version": str(draft["version"])},
        headers={"Idempotency-Key": uuid4().hex}, files={"file": ("lon.pdf", b"0" * (10 * 1024 * 1024 + 1), "application/pdf")},
    )
    upload = {
        "data": {"expected_version": str(draft["version"])}, "headers": {"Idempotency-Key": uuid4().hex},
        "files": {"file": ("anh-thu.png", TEST_PNG, "image/png")},
    }
    attached = expect(tech, "POST", f"{result_path}/attachments", 201, **upload)
    assert expect(tech, "POST", f"{result_path}/attachments", 201, **upload) == attached
    expect(tech, "POST", f"{result_path}/attachments", 409, **{
        **upload, "files": {"file": ("anh-khac.png", TEST_PNG, "image/png")},
    })
    file_id = attached["attachments"][0]["id"]
    file_path = f"attachments/{file_id}"
    expect(doctor, "GET", file_path, 404)
    removed = expect(tech, "POST", f"lab/attachments/{file_id}/remove",
                     json={"expected_result_version": attached["version"], "reason": "Đổi tệp đính kèm thử"},
                     headers={"Idempotency-Key": uuid4().hex})
    assert removed["attachments"] == []
    expect(tech, "GET", file_path, 404)
    upload["data"]["expected_version"] = str(removed["version"])
    upload["headers"]["Idempotency-Key"] = uuid4().hex
    attached = expect(tech, "POST", f"{result_path}/attachments", 201, **upload)
    file_id = attached["attachments"][0]["id"]
    file_path = f"attachments/{file_id}"
    canonical_upload = f"lab/{result_path}/attachments"
    version = attached["version"]
    for index in range(4):
        file_request = {
            "data": {"expected_result_version": str(version)}, "headers": {"Idempotency-Key": uuid4().hex},
            "files": {"file": (f"anh-{index}.png", TEST_PNG, "image/png")},
        }
        metadata = expect(tech, "POST", canonical_upload, 201, **file_request)
        assert metadata["result_id"] == attached["id"] and metadata["result_version"] == version + 1
        assert metadata["file_name"] == f"anh-{index}.png" and metadata["size_bytes"] == len(TEST_PNG)
        assert expect(tech, "POST", canonical_upload, 201, **file_request) == metadata
        version = metadata["result_version"]
    expect(tech, "POST", canonical_upload, 409, data={"expected_result_version": str(version)},
           headers={"Idempotency-Key": uuid4().hex}, files={"file": ("anh-thu-sau.png", TEST_PNG, "image/png")})
    attached = expect(tech, "GET", f"lab/items/{numeric['id']}/results")["items"][0]
    assert attached["version"] == version and len(attached["attachments"]) == 5
    item_version = expect(tech, "GET", item)["version"]
    submit_key = uuid4().hex
    submit = f"{lab_item}/result-submit"
    args = {"result_id": str(attached["id"]), "expected_item_version": item_version}
    ask(tech, f"lab/items/{textual['id']}/result-submit", attached, 404, **args)
    waiting = ask(tech, submit, attached, key=submit_key, **args)
    assert ask(tech, submit, attached, key=submit_key, **args) == waiting
    pending_item = expect(confirmer, "GET", item)
    assert pending_item["status"] == "AWAITING_APPROVAL"
    expect(tech, "PATCH", result_path, 409, json={"expected_version": waiting["version"], "text_value": "Thử sửa khi chờ duyệt"})
    returned = ask(confirmer, f"{result_path}/return", waiting, key=uuid4().hex,
                   expected_item_version=pending_item["version"], reason="Kiểm tra lại đơn vị đo")
    assert returned["return_reason"] == "Kiểm tra lại đơn vị đo"
    assert ask(confirmer, f"{result_path}/confirm", waiting, 409, key=uuid4().hex,
               expected_item_version=pending_item["version"])["code"] == "VERSION_CONFLICT"
    effective = review_result(tech, confirmer, item, returned)
    assert effective["numeric_value"] == "0.000001"
    expect(other_department, "GET", history_path, 404)
    scoped_history = expect(tech, "GET", history_path)["items"][0]
    assert scoped_history["record"] is None and scoped_history["id"] == encounter["id"]
    assert [row["id"] for row in scoped_history["results"]] == [effective["id"]]
    assert doctor.get(file_path).content == TEST_PNG
    expect(cashier, "GET", file_path, 403)
    original_time = expect(tech, "GET", item)["first_confirmed_at"]
    assert expect(doctor, "GET", order_path)["status"] == "ACTIVE"
    updated_encounter = expect(doctor, "GET", path)
    ask(doctor, f"{path}/resume", updated_encounter, 409)

    revision_key = uuid4().hex
    revision = ask(confirmer, f"{result_path}/revise", effective, 201, key=revision_key, reason="Điều chỉnh kết quả thử")
    assert ask(confirmer, f"{result_path}/revise", effective, 201, key=revision_key, reason="Điều chỉnh kết quả thử") == revision
    amending = expect(confirmer, "GET", "lab/items?status=AMENDING")
    assert amending["total"] == amending["counts"]["AMENDING"] == 1
    assert amending["items"][0]["status"] == "AMENDING" and amending["items"][0]["effective_result"]["id"] == effective["id"]
    assert revision["interpretation"] == "Diễn giải kiểm thử"
    assert revision["attachments"][0]["id"] != file_id
    assert confirmer.get(f"attachments/{revision['attachments'][0]['id']}").content == TEST_PNG
    assert expect(doctor, "GET", f"{item}/results")["effective_result"]["id"] == effective["id"]
    awaiting_history = expect(confirmer, "GET", f"{lab_item}/results?page=2&page_size=1")
    assert awaiting_history["total"] == 2 and awaiting_history["page"] == 2 and awaiting_history["page_size"] == 1
    assert [entry["id"] for entry in awaiting_history["items"]] == [effective["id"]]
    assert awaiting_history["draft"]["id"] == revision["id"]
    doctor_history = expect(doctor, "GET", f"{lab_item}/results?page=2&page_size=1")
    assert doctor_history["total"] == 1 and not doctor_history["items"] and doctor_history["draft"] is None
    assert doctor_history["effective_result"]["id"] == effective["id"]
    revision_path = f"results/{revision['id']}"
    superseding_result = review_result(confirmer, confirmer, item, revision)
    assert expect(confirmer, "GET", lab_item)["status"] == "COMPLETED"
    assert expect(confirmer, "GET", "lab/items?status=COMPLETED")["total"] == 1
    assert [row["status"] for row in expect(confirmer, "GET", f"{item}/results")["items"]] == [
        "CONFIRMED", "SUPERSEDED",
    ]
    legacy_page = expect(doctor, "GET", f"{item}/results?page=2&page_size=1")
    assert [entry["id"] for entry in legacy_page["items"]] == [effective["id"]]
    assert legacy_page["latest_confirmed_result_id"] == superseding_result["id"]
    assert legacy_page["effective_result"]["id"] == superseding_result["id"]
    withdrawn = ask(confirmer, f"{revision_path}/withdraw", superseding_result, reason="Thu hồi bản kết quả thử")
    assert expect(doctor, "GET", item)["result_withdrawn"]
    assert doctor.get(file_path).content == TEST_PNG
    assert expect(doctor, "GET", f"{item}/results")["effective_result"] is None
    replacement_results = expect(confirmer, "GET", f"{lab_item}/results")
    assert withdrawn["status"] == "REVOKED" and replacement_results["item"]["status"] == "IN_PROGRESS"
    revision = replacement_results["items"][0]
    assert revision["supersedes_id"] == withdrawn["id"] and revision["numeric_value"] is None
    revision = expect(confirmer, "PUT", f"{lab_item}/result-draft",
                      json={"expected_version": revision["version"], "numeric_value": "0.000002"})
    revision = review_result(confirmer, confirmer, item, revision)
    assert expect(doctor, "GET", f"{item}/results")["effective_result"]["id"] == revision["id"]
    assert expect(tech, "GET", item)["first_confirmed_at"] == original_time
    ask(doctor, f"service-order-items/{textual['id']}/cancel", textual, reason="Hủy mục thử")
    assert expect(doctor, "GET", order_path)["status"] == "COMPLETED"

    resumed = expect(doctor, "GET", path)
    assert resumed["status"] == "IN_EXAM"
    assert resumed["needs_clinical_review"] is True
    close_clinical = f"{path}/clinical-complete"
    stale = ask(doctor, close_clinical, resumed, 409, key=uuid4().hex, result_version_ids=[effective["id"]])
    assert stale["code"] == "RESULT_VERSION_CHANGED"
    assert ask(doctor, close_clinical, resumed, 422, key=uuid4().hex,
               result_version_ids=[revision["id"]])["code"] == "CLINICAL_REVIEW_NOTE_REQUIRED"
    finished = ask(doctor, close_clinical, resumed, key=uuid4().hex,
                   result_version_ids=[revision["id"]], review_note="Đã xem bản hiện hành và giữ kết luận")
    assert finished["needs_clinical_review"] is False
    record = expect(doctor, "GET", f"{path}/medical-record")
    assert not record["review_tasks"] and record["current"]["result_version_ids"] == [revision["id"]]
    assert record["current"]["review_note"] == "Đã xem bản hiện hành và giữ kết luận"
    ask(doctor, f"{path}/complete", finished, 409, key=uuid4().hex)
    amounts = expect(cashier, "GET", f"{path}/charges")["items"]
    assert sorted(row["unit_price"] for row in amounts if row["status"] == "ACTIVE") == [30000, 50000]
    assert next(row for row in amounts if row["id"] == accepted["charge_id"]) == charges[numeric["id"]]
    assert next(row for row in amounts if row["id"] == charges[textual["id"]]["id"])["status"] == "CANCELLED"
    payment = ask(cashier, f"{path}/payments", finished, 201, key="qa-payments-overall", amount=80000, method="CASH")
    closed = expect(doctor, "GET", path)
    assert closed["version"] == payment["encounter_version"]
    assert closed["status"] == "COMPLETED"
    assert ask(doctor, f"{path}/complete", closed, key=uuid4().hex)["completed_at"] == closed["completed_at"]
    rx = expect(doctor, "GET", f"{path}/prescriptions")["items"][0]
    replacement = ask(doctor, f"prescriptions/{rx['id']}/amendments", rx, 201,
                      reason="Rà lại đơn đã chốt", expected_encounter_version=closed["version"])
    reopened_rx = expect(doctor, "GET", path)
    assert reopened_rx["status"] == "IN_EXAM" and reopened_rx["first_completed_at"] == closed["completed_at"]
    discarded = ask(doctor, f"prescriptions/{replacement['id']}/cancel", replacement, reason="Bỏ đề xuất thay thế")
    assert discarded["status"] == "DISCARDED" and discarded["terminal_reason"] == "Bỏ đề xuất thay thế"
    still_effective = expect(doctor, "GET", f"prescriptions/{rx['id']}")
    assert still_effective["status"] == "CONFIRMED"
    finished_again = ask(doctor, close_clinical, reopened_rx, key=uuid4().hex,
                         result_version_ids=[revision["id"]], review_note="Giữ đơn và kết luận đã ghi")
    assert finished_again["status"] == "COMPLETED"
    cancelled = ask(doctor, f"prescriptions/{rx['id']}/cancel", still_effective, reason="Hủy đơn trong kịch bản kiểm thử")
    assert cancelled["status"] == "CANCELLED" and expect(doctor, "GET", path)["needs_clinical_review"] is True
    assert expect(doctor, "GET", f"prescriptions/{rx['id']}/print")["snapshot_status"] == "RECORDED"
    in_review = ask(confirmer, f"lab/results/{revision['id']}/amendments", revision, 201, reason="Chuẩn bị bản sửa tiếp theo")
    awaiting = ask(confirmer, f"results/{in_review['id']}/submit", in_review,
                   expected_item_version=expect(confirmer, "GET", item)["version"])
    old_item_version = expect(confirmer, "GET", item)["version"]
    effective_version = expect(confirmer, "GET", f"{lab_item}/results")["effective_result"]
    ask(confirmer, f"lab/results/{revision['id']}/revoke", effective_version, reason="Kiểm thử mở lại khi thu hồi")
    reopened_item = expect(confirmer, "GET", f"{lab_item}/results")
    assert reopened_item["effective_result"] is None and reopened_item["item"]["status"] == "IN_PROGRESS"
    replacement = reopened_item["items"][0]
    assert replacement["id"] == awaiting["id"] and replacement["version"] > awaiting["version"]
    stale = ask(confirmer, f"lab/results/{awaiting['id']}/confirm", awaiting, 409, expected_item_version=old_item_version)
    assert stale["code"] == "VERSION_CONFLICT"
    reopened = expect(doctor, "GET", path)
    assert reopened["status"] == "WAITING_CLS" and reopened["needs_clinical_review"] is True
    assert reopened["completed_at"] is None and reopened["clinical_completed_at"] is None
    assert reopened["first_completed_at"] == closed["completed_at"]
    timeline = f"{path}/timeline?from={encounter['queue_date']}&to={encounter['queue_date']}"
    assert expect(doctor, "GET", timeline)["items"][0]["reason"] == "Chuẩn bị bản sửa tiếp theo"
    assert expect(desk, "GET", timeline)["items"][0]["reason"] is None
    assert expect(desk, "GET", f"audit-logs?encounter_id={encounter['id']}&target_type=encounter")["items"][0]["reason"] is None
    reviewed = expect(doctor, "GET", f"{path}/medical-record")
    assert reviewed["current"]["result_version_ids"] == [revision["id"]]
    assert {entry["cause_type"] for entry in reviewed["review_tasks"]} == {"PRESCRIPTION_CHANGE", "RESULT_WITHDRAWN"}
    audits = expect(doctor, "GET", f"audit-logs?encounter_id={encounter['id']}&page_size=100")["items"]
    assert {"medical_record", "prescription", "service_order", "service_item", "result"}.issubset(
        {entry["target_type"] for entry in audits},
    )


def test_cls_repeat_requires_reason_for_active_items_from_other_orders(isolated_clinic):
    ids = isolated_clinic
    doctor = client_for("doctor_test")
    cashier = client_for("cashier_test")
    path, _ = start_encounter(client_for("desk_test"), doctor, ids)
    body = {"service_id": ids["textual_id"]}
    endpoint = f"{path}/service-orders"
    expect(doctor, "POST", endpoint, 422, json={"items": [body, body]}, headers={"Idempotency-Key": uuid4().hex})
    first = expect(doctor, "POST", endpoint, 201, json={"items": [body]}, headers={"Idempotency-Key": uuid4().hex})
    ask(doctor, f"service-orders/{first['id']}/submit", first, key=uuid4().hex)
    repeat = expect(doctor, "POST", endpoint, 201, json={"items": [body]}, headers={"Idempotency-Key": uuid4().hex})
    repeat_path = f"service-orders/{repeat['id']}"
    assert ask(doctor, f"{repeat_path}/submit", repeat, 409, key=uuid4().hex)["code"] == "REPEAT_REASON_REQUIRED"
    assert expect(cashier, "GET", f"{path}/charges")["total"] == 2
    reason = "Lặp lại theo chỉ định của bác sĩ"
    review = expect(doctor, "PATCH", repeat_path, json={
        "expected_version": repeat["version"], "items": [{**body, "repeat_reason": reason}],
    })
    sent = ask(doctor, f"{repeat_path}/submit", review, key=uuid4().hex)
    assert sent["items"][0]["repeat_reason"] == reason
    assert expect(cashier, "GET", f"{path}/charges")["total"] == 3


def test_cls_cancel_after_payment_opens_issue_without_voiding_charge(isolated_clinic):
    ids = isolated_clinic
    doctor = client_for("doctor_test")
    desk = client_for("desk_test")
    cashier = client_for("cashier_test")
    path, _ = start_encounter(desk, doctor, ids)
    order = expect(
        doctor, "POST", f"{path}/service-orders", 201,
        json={"items": [{"service_id": ids["textual_id"]}]},
        headers={"Idempotency-Key": "qa-order-cancel-paid"},
    )
    draft_item = order["items"][0]
    draft_path = f"service-order-items/{draft_item['id']}/cancel"
    draft_key = uuid4().hex
    dropped = ask(doctor, draft_path, draft_item, key=draft_key, reason="Bỏ mục nháp để kiểm thử")
    assert ask(doctor, draft_path, draft_item, key=draft_key, reason="Bỏ mục nháp để kiểm thử") == dropped
    order = expect(
        doctor, "POST", f"{path}/service-orders", 201,
        json={"items": [{"service_id": ids["textual_id"]}]},
        headers={"Idempotency-Key": uuid4().hex},
    )
    order = ask(doctor, f"service-orders/{order['id']}/submit", order, key="qa-submit-cancel-paid")
    encounter = expect(cashier, "GET", path)
    ask(cashier, f"{path}/payments", encounter, 201, key="qa-pay-cancel-item", amount=70000, method="CASH")

    item = order["items"][0]
    cancel_path = f"service-order-items/{item['id']}/cancel"
    cancel_key = uuid4().hex
    cancelled = ask(doctor, cancel_path, item, key=cancel_key, reason="Bỏ dịch vụ chưa thực hiện")
    assert ask(doctor, cancel_path, item, key=cancel_key, reason="Bỏ dịch vụ chưa thực hiện") == cancelled
    assert cancelled["status"] == "CANCELLED"
    billing = expect(cashier, "GET", f"{path}/billing")
    charge = next(row for row in billing["charges"] if row["service_item_id"] == item["id"])
    issue, = billing["reconciliation_issues"]
    assert charge["status"] == "ACTIVE"
    assert issue["status"] == "OPEN"
    assert issue["id"] == cancelled["reconciliation_issue_id"]
    assert issue["charge_id"] == charge["id"]


@pytest.mark.parametrize("account_change", ["deactivated", "role_removed", "department_changed"])
def test_cls_takeover_retains_assignment_history_draft_and_fee(isolated_clinic, account_change):
    ids = isolated_clinic
    admin = client_for("admin")
    doctor = client_for("doctor_test")
    cashier = client_for("cashier_test")
    former = client_for("technician_test")
    replacement = client_for("confirm_test")
    other_department = client_for("other_cls")
    path, encounter = start_encounter(client_for("desk_test"), doctor, ids)
    order = expect(
        doctor, "POST", f"{path}/service-orders", 201, json={"items": [{"service_id": ids["textual_id"]}]},
        headers={"Idempotency-Key": "qa-create-takeover-order"},
    )
    submitted = ask(doctor, f"service-orders/{order['id']}/submit", order, key="qa-submit-takeover-order")
    item = f"service-order-items/{submitted['items'][0]['id']}"
    accepted = ask(former, f"{item}/accept", submitted["items"][0], key="qa-accept-takeover-item")
    previous = accepted["assigned_to"]
    state = accepted
    if account_change != "role_removed":
        draft = ask(former, f"{item}/results", accepted, 201, text_value="Bản nháp thử")
        state = expect(replacement, "GET", item)

    def take_over(client, versioned_state, status=200):
        return ask(client, f"{item}/takeover", versioned_state, status, reason="Thay người xử lý để tiếp tục mục thử")

    assert state["assignee_available"] is True
    take_over(former, state, 403)
    take_over(other_department, state, 404)
    assert take_over(replacement, state, 409)["code"] == "ASSIGNEE_AVAILABLE"
    if account_change == "deactivated":
        expect(admin, "PATCH", f"users/{previous}", json={"expected_version": 1, "active": False})
    elif account_change == "role_removed":
        expect(admin, "PUT", f"users/{previous}/roles", json={"expected_version": 1, "roles": []})
    else:
        expect(admin, "PATCH", f"users/{previous}", json={
            "expected_version": 1, "department_id": ids["other_department_id"],
        })
    assert expect(replacement, "GET", item)["assignee_available"] is False

    takeover = take_over(replacement, state)
    assert takeover["assigned_to"] != previous
    assert takeover["assignee_available"] is True
    assert takeover["status"] == state["status"]
    assert takeover["accepted_at"] == accepted["accepted_at"]
    assert take_over(replacement, state, 409)["code"] == "VERSION_CONFLICT"
    if account_change == "role_removed":
        amended = ask(replacement, f"{item}/results", takeover, 201, text_value="Kết quả sau bàn giao")
    else:
        amended = expect(replacement, "PATCH", f"results/{draft['id']}", json={
            "expected_version": draft["version"], "text_value": "Kết quả sau bàn giao",
        })
        assert amended["author_id"] == previous
    assert review_result(replacement, replacement, item, amended)["status"] == "CONFIRMED"
    charges = expect(cashier, "GET", f"{path}/charges")["items"]
    assert sorted(row["unit_price"] for row in charges) == [20000, 50000]
    events = expect(doctor, "GET", f"audit-logs?encounter_id={encounter['id']}")["items"]
    event = next(row for row in events if row["action"] == "SERVICE_ITEM_TAKEN_OVER")
    assert event["before"]["assigned_to"] == previous
    assert event["after"]["assigned_to"] == takeover["assigned_to"]
    assert event["reason"] == "Thay người xử lý để tiếp tục mục thử"


def test_cls_reassignment_checks_department_and_retains_draft_author(isolated_clinic):
    doctor = client_for("doctor_test")
    technician = client_for("technician_test")
    approver = client_for("confirm_test")
    foreign = client_for("other_cls")
    path, _ = start_encounter(client_for("desk_test"), doctor, isolated_clinic)
    order = expect(doctor, "POST", f"{path}/service-orders", 201,
                   json={"items": [{"service_id": isolated_clinic["textual_id"]}]}, headers={"Idempotency-Key": uuid4().hex})
    ordered = ask(doctor, f"service-orders/{order['id']}/submit", order, key=uuid4().hex)["items"][0]
    item = f"lab/items/{ordered['id']}"
    accepted = ask(technician, f"{item}/accept", ordered, key=uuid4().hex)
    draft = ask(technician, f"service-order-items/{ordered['id']}/results", accepted, 201, text_value="Nháp của người đầu")
    current = expect(approver, "GET", item)
    assignee = next(row for row in expect(approver, "GET", f"{item}/assignees")["items"] if row["id"] != accepted["assigned_to"])
    args = {"reason": "Chuyển cho người cùng khoa", "assigned_to": assignee["id"]}
    key = uuid4().hex
    ask(technician, f"{item}/reassign", current, 403, key=key, **args)
    ask(foreign, f"{item}/reassign", current, 404, key=key, **args)
    other_id = expect(foreign, "GET", "auth/me")["id"]
    ask(approver, f"{item}/reassign", current, 422, key=key, **{**args, "assigned_to": other_id})
    reassigned = ask(approver, f"{item}/reassign", current, key=key, **args)
    assert ask(approver, f"{item}/reassign", current, key=key, **args) == reassigned
    assert expect(approver, "GET", f"lab/items?assigned_to={assignee['id']}")["total"] == 1
    payload = {"expected_version": draft["version"], "text_value": "Tiếp tục nháp"}
    expect(technician, "PATCH", f"results/{draft['id']}", 403, json=payload)
    assert expect(approver, "PATCH", f"results/{draft['id']}", json=payload)["author_id"] == draft["author_id"]


def test_cls_reviewer_can_approve_but_cannot_receive_or_enter_results(isolated_clinic):
    admin = client_for("admin")
    doctor = client_for("doctor_test")
    tech = client_for("technician_test")
    department = next(row for row in expect(admin, "GET", "catalog")["departments"] if row["code"] == "LAB-QA")
    user = {"username": "reviewer_only", "display_name": "Người duyệt thử", "roles": ["CLS_CONFIRM"],
            "temporary_password": PASSWORD}
    headers = {"Idempotency-Key": uuid4().hex}
    expect(admin, "POST", "users", 422, json=user, headers=headers)
    created = expect(admin, "POST", "users", 201, json={**user, "department_id": department["id"]}, headers=headers)
    assert created["roles"] == ["CLS_CONFIRM"]
    changing = client_for(user["username"])
    new_password = "qa-reviewer-new-password-only"
    response = changing.post("auth/change-password", json={"current_password": PASSWORD, "new_password": new_password})
    assert response.status_code == 204
    reviewer = client_for(user["username"], new_password)

    path, _ = start_encounter(client_for("desk_test"), doctor, isolated_clinic)
    order = expect(doctor, "POST", f"{path}/service-orders", 201,
                   json={"items": [{"service_id": isolated_clinic["textual_id"]}]}, headers={"Idempotency-Key": uuid4().hex})
    ordered = ask(doctor, f"service-orders/{order['id']}/submit", order)["items"][0]
    item = f"lab/items/{ordered['id']}"
    assert expect(reviewer, "GET", item)["status"] == "PENDING"
    ask(reviewer, f"{item}/accept", ordered, 403)
    accepted = ask(tech, f"{item}/accept", ordered)
    expect(reviewer, "PUT", f"{item}/result-draft", 403, json={"text_value": "Không có quyền nhập"})
    draft = expect(tech, "PUT", f"{item}/result-draft", json={"text_value": "Kết quả mô phỏng"})
    effective = review_result(tech, reviewer, item, draft)
    amended = ask(reviewer, f"lab/results/{effective['id']}/amendments", effective, 201, reason="Kiểm tra lại mẫu")
    assert expect(reviewer, "GET", item)["assigned_to"] == accepted["assigned_to"]
    args = {"expected_version": amended["version"], "text_value": "Kết quả điều chỉnh mô phỏng"}
    expect(reviewer, "PUT", f"{item}/result-draft", 403, json=args)
    assert expect(tech, "PUT", f"{item}/result-draft", json=args)["id"] == amended["id"]


def test_cls_discard_retains_confirmed_result_and_draft_history(isolated_clinic):
    doctor = client_for("doctor_test")
    technician = client_for("technician_test")
    approver = client_for("confirm_test")
    path, _ = start_encounter(client_for("desk_test"), doctor, isolated_clinic)
    order = expect(doctor, "POST", f"{path}/service-orders", 201,
                   json={"items": [{"service_id": isolated_clinic["textual_id"]}]}, headers={"Idempotency-Key": uuid4().hex})
    ordered = ask(doctor, f"service-orders/{order['id']}/submit", order, key=uuid4().hex)["items"][0]
    item = f"service-order-items/{ordered['id']}"
    accepted = ask(technician, f"{item}/accept", ordered, key=uuid4().hex)
    draft_key = uuid4().hex
    first = ask(technician, f"{item}/results", accepted, 201, key=draft_key, text_value="Nháp cần bỏ")
    assert ask(technician, f"{item}/results", accepted, 201, key=draft_key, text_value="Nháp cần bỏ") == first
    conflict = ask(technician, f"{item}/results", accepted, 409, key=draft_key, text_value="Đổi nội dung nháp")
    assert conflict["code"] == "IDEMPOTENCY_KEY_REUSED"
    action = f"lab/results/{first['id']}/discard"
    ask(approver, action, first, 403, key=uuid4().hex, reason="Bỏ nháp của người khác")
    discarded = ask(technician, action, first, key=uuid4().hex, reason="Bắt đầu bản nháp khác")
    assert discarded["status"] == "DISCARDED" and discarded["discard_reason"] == "Bắt đầu bản nháp khác"
    current = expect(technician, "GET", item)
    assert current["status"] == "IN_PROGRESS"
    result = ask(technician, f"{item}/results", current, 201, text_value="Nháp cần duyệt")
    effective = review_result(technician, approver, item, result)
    revised = ask(approver, f"lab/results/{effective['id']}/amendments", effective, 201, reason="Rà soát bản nháp")
    revision_path = f"lab/results/{revised['id']}/discard"
    ask(technician, revision_path, revised, 403, key=uuid4().hex, reason="Bỏ nháp sửa không có quyền")
    discarded = ask(approver, revision_path, revised, key=uuid4().hex, reason="Giữ kết quả đã ký")
    assert discarded["status"] == "DISCARDED"
    records = expect(approver, "GET", f"{item}/results")
    assert [entry["status"] for entry in records["items"]] == ["DISCARDED", "CONFIRMED", "DISCARDED"]
    visible = expect(doctor, "GET", f"lab/items/{ordered['id']}/results")
    assert [entry["id"] for entry in visible["items"]] == [effective["id"]]
    encounter = expect(doctor, "GET", path)
    assert encounter["status"] == "IN_EXAM" and encounter["needs_clinical_review"]


def test_cls_cancels_sent_order_atomically_and_only_reviewer_ends_accepted_item(isolated_clinic):
    doctor = client_for("doctor_test")
    technician = client_for("technician_test")
    approver = client_for("confirm_test")
    cashier = client_for("cashier_test")
    path, _ = start_encounter(client_for("desk_test"), doctor, isolated_clinic)
    items = [{"service_id": isolated_clinic[name]} for name in ("numeric_id", "textual_id")]

    def create_order():
        draft = expect(doctor, "POST", f"{path}/service-orders", 201, json={"items": items}, headers={"Idempotency-Key": uuid4().hex})
        return ask(doctor, f"service-orders/{draft['id']}/submit", draft, key=uuid4().hex)

    first = create_order()
    cancel = f"service-orders/{first['id']}/cancel"
    key = uuid4().hex
    closed = ask(doctor, cancel, first, key=key, reason="Hủy phiếu chưa nhận")
    assert ask(doctor, cancel, first, key=key, reason="Hủy phiếu chưa nhận") == closed
    assert closed["status"] == "CANCELLED" and all(line["status"] == "CANCELLED" for line in closed["items"])
    assert expect(cashier, "GET", f"{path}/billing")["financial"]["total"] == 50000

    second = create_order()
    selected, remaining = second["items"]
    item = f"service-order-items/{selected['id']}"
    accepted = ask(technician, f"{item}/accept", selected, key=uuid4().hex)
    first_draft = ask(technician, f"{item}/results", accepted, 201)
    ask(doctor, f"service-orders/{second['id']}/cancel", second, 409, key=uuid4().hex, reason="Thử hủy cả phiếu")
    assert expect(doctor, "GET", f"lab/items/{remaining['id']}")["status"] == "PENDING"
    accepted = expect(technician, "GET", item)
    action = f"lab/items/{selected['id']}/cancel"
    ask(doctor, action, accepted, 409, key=uuid4().hex, reason="Thử hủy thường sau nhận")
    ask(technician, action, accepted, 403, key=uuid4().hex, reason="Thử kết thúc thiếu quyền", mode="UNPERFORMABLE")
    visit = expect(cashier, "GET", path)
    ask(cashier, f"{path}/payments", visit, 201, key=uuid4().hex, amount=50000, method="CASH")
    cancelled = ask(approver, action, accepted, key=uuid4().hex, reason="Không thực hiện được mẫu thử", mode="UNPERFORMABLE")
    assert cancelled["status"] == "CANCELLED" and cancelled["reconciliation_required"] is True
    assert expect(approver, "GET", f"{item}/results")["items"][0]["status"] == "DISCARDED"
    assert expect(approver, "GET", f"results/{first_draft['id']}/attachments")["items"] == []
    ledger = expect(cashier, "GET", f"{path}/billing")
    assert next(line for line in ledger["charges"] if line["service_item_id"] == selected["id"])["status"] == "ACTIVE"
