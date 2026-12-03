import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from io import StringIO
from uuid import uuid4

import psycopg
import pytest
from conftest import TEST_PASSWORD
from fastapi.testclient import TestClient

from app import billing, payment_corrections
from app.main import app, request_logger

API = "/api/v1"
TEMPORARY_PASSWORD = "Temporary password for QA only"


def call(client, method, path, payload=None, status=200, key=None):
    if method == "POST" and (path == "/patients" or path.startswith("/catalog/")) and key is None:
        key = uuid4().hex
    headers = {"Idempotency-Key": key} if key else None
    response = client.request(method, API + path, json=payload, headers=headers)
    assert response.status_code == status, (path, response.status_code, response.text)
    return response.json() if response.content else None


def signin(name, password=TEST_PASSWORD):
    client = TestClient(app, headers={"X-Clinic-ID-Format": "number"})
    session = call(client, "POST", "/auth/login", {"username": name, "password": password})
    client.headers["X-CSRF-Token"] = session["csrf_token"]
    return client


def create_staff(admin, username, roles, department=None, *, key=None):
    return call(
        admin,
        "POST",
        "/users",
        {
            "username": username,
            "display_name": username,
            "temporary_password": TEMPORARY_PASSWORD,
            "department_id": department,
            "roles": roles,
        },
        201,
        key or uuid4().hex,
    )


def staff(admin, username, roles, department=None):
    account = create_staff(admin, username, roles, department)
    with signin(username, TEMPORARY_PASSWORD) as user:
        call(user, "POST", "/auth/change-password", {
            "current_password": TEMPORARY_PASSWORD, "new_password": TEST_PASSWORD,
        }, 204)
    return next(row for row in call(admin, "GET", "/users")["items"] if row["id"] == account["id"])


def assign_rooms(admin, doctor_id, *rooms):
    doctor = next(row for row in call(admin, "GET", "/catalog")["doctors"] if row["id"] == doctor_id)
    with signin("testing-assignment-manager") as manager:
        return call(manager, "PUT", f"/doctors/{doctor_id}/rooms", {
            "room_ids": [room["id"] for room in rooms], "expected_version": doctor["version"],
        })


def setup_clinic(admin, *, consultation_price=100000):
    department = call(admin, "POST", "/catalog/departments", {"code": "CHK", "name": "Khoa kiểm thử"}, 201)
    room = call(
        admin,
        "POST",
        "/catalog/rooms",
        {
            "code": "P-01",
            "name": "Phòng 01",
            "department_id": department["id"],
            "consultation_price": consultation_price,
        },
        201,
    )
    staff(admin, "testing-reception", ["RECEPTION"])
    staff(admin, "testing-doctor", ["DOCTOR"], department["id"])
    staff(admin, "testing-cashier", ["CASHIER"])
    staff(admin, "testing-assignment-manager", ["MANAGER"])
    doctor = call(admin, "GET", "/catalog")["doctors"][0]
    assign_rooms(admin, doctor["id"], room)
    return department, room, doctor


def patient_data():
    return {
        "full_name": "Bệnh nhân kiểm thử",
        "gender": "UNKNOWN",
        "dob": "2001-06-15",
        "external_id": "SYNTH-1",
    }


def receive(reception, room, doctor, patient, key, status=201):
    return call(
        reception,
        "POST",
        "/encounters",
        {
            "patient_id": patient["id"],
            "room_id": room["id"],
            "doctor_id": doctor["id"],
            "reason": "Kịch bản kiểm thử",
        },
        status,
        key,
    )


def action(client, encounter, name, status=200, key=None, **fields):
    return call(
        client,
        "POST",
        f"/encounters/{encounter['id']}/{name}",
        {"expected_version": encounter["version"], **fields},
        status,
        key or (uuid4().hex if name in {"reassign", "queue", "resume"} else None),
    )


def test_empty_install_and_role_changes(database):
    with TestClient(app) as anonymous:
        call(anonymous, "GET", "/health")
        call(anonymous, "GET", "/auth/me", status=401)
    with signin("admin") as admin:
        assert call(admin, "GET", "/catalog") == {
            "departments": [],
            "rooms": [],
            "services": [],
            "medications": [],
            "doctors": [],
        }
        admin_users = call(admin, "GET", "/admin/users")
        assert admin_users["total"] == 1
        only_admin = admin_users["items"][0]
        call(admin, "PATCH", f"/admin/users/{only_admin['id']}", {"expected_version": only_admin["version"], "roles": []}, 409)
        call(admin, "GET", "/encounters", status=403)
        call(admin, "GET", "/patients", status=403)
        key = uuid4().hex
        account = create_staff(admin, "idempotency-staff", ["RECEPTION"], key=key)
        assert create_staff(admin, "idempotency-staff", ["RECEPTION"], key=key) == account
        duplicate = call(admin, "POST", "/users", {
            "username": "idempotency-staff", "display_name": "idempotency-staff", "roles": ["RECEPTION"],
            "temporary_password": "Different temporary password for QA only",
        }, 409, key)
        assert duplicate["code"] == "IDEMPOTENCY_KEY_REUSED"
        user = staff(admin, "testing-reception", ["RECEPTION"])
        with signin("testing-reception") as reception:
            assert call(reception, "GET", "/patients")["total"] == 0
            assert call(reception, "GET", "/encounters")["total"] == 0
            csrf = reception.headers.pop("X-CSRF-Token")
            call(reception, "POST", "/patients", patient_data(), 403)
            reception.headers["X-CSRF-Token"] = csrf
            call(
                admin, "PUT", f"/users/{user['id']}/roles", {"expected_version": user["version"], "roles": []}
            )
            call(reception, "GET", "/patients", status=401)
        department_input = {"code": "QA-CLS-TEAM", "name": "Khoa mô phỏng"}
        catalog_key = uuid4().hex
        department = call(admin, "POST", "/catalog/departments", department_input, 201, catalog_key)
        assert call(admin, "POST", "/catalog/departments", department_input, 201, catalog_key) == department
        conflict = call(admin, "POST", "/catalog/departments", {**department_input, "name": "Đổi tên"}, 409, catalog_key)
        assert conflict["code"] == "IDEMPOTENCY_KEY_REUSED"
        updated = next(row for row in call(admin, "GET", "/admin/users")["items"] if row["id"] == user["id"])
        updated = call(admin, "PATCH", f"/admin/users/{user['id']}", {
            "expected_version": updated["version"], "roles": ["CLS_CONFIRM"], "department_id": department["id"],
        })
        assert updated["roles"] == ["CLS_CONFIRM"] and updated["department_id"] == department["id"]
        assert {row["action"] for row in call(admin, "GET", "/audit-logs")["items"]}.issuperset(
            {"LOGIN", "CREATE_USER", "ASSIGN_ROLES"},
        )
        filtered = call(admin, "GET", f"/audit-logs?target_type=user&target_id={user['id']}")
        assert filtered["total"] and all(row["target_id"] == user["id"] for row in filtered["items"])
        author = next(row["actor_id"] for row in filtered["items"] if row["action"] == "CREATE_USER")
        own = call(admin, "GET", f"/audit-logs?target_id={user['id']}&actor_id={author}")
        assert own["total"] and all(row["actor_id"] == author for row in own["items"])
        assert call(admin, "GET", "/audit-logs?from=2000-01-01&to=2000-01-01")["total"] == 0
        call(admin, "GET", "/audit-logs?from=2000-01-01&to=2000-04-01", status=422)
        with pytest.raises(psycopg.errors.CheckViolation), psycopg.connect(database) as db:
            db.execute("UPDATE audit_logs SET action = 'ALTERED'")
        with pytest.raises(psycopg.errors.CheckViolation), psycopg.connect(database) as db:
            db.execute("TRUNCATE status_history")


def test_request_logs_only_include_route_metadata(database, monkeypatch):
    buffer = StringIO()
    monkeypatch.setattr(request_logger, "handlers", [logging.StreamHandler(buffer)])
    with signin("admin") as admin:
        distinctive_query = "synthetic-private-query"
        response = admin.get(f"{API}/patients?q={distinctive_query}")
        assert response.status_code == 403
    lines = buffer.getvalue().splitlines()
    entry = next(json.loads(line) for line in lines if response.headers["X-Request-ID"] in line)
    assert entry["route"] == "/patients" and entry["status"] == 403
    assert isinstance(entry["actor_id"], int) and entry["latency_ms"] >= 0
    assert distinctive_query not in buffer.getvalue() and TEST_PASSWORD not in buffer.getvalue()


def test_default_api_keeps_bigint_identifiers_exact(database):
    with signin("admin") as admin:
        staff(admin, "testing-reception", ["RECEPTION"])
    large_id = 9007199254740993
    with psycopg.connect(database) as db:
        db.execute("SELECT setval(pg_get_serial_sequence('patients', 'id'), %s, false)", (large_id,))
    with signin("testing-reception") as desk:
        del desk.headers["X-Clinic-ID-Format"]
        key = uuid4().hex
        patient = call(desk, "POST", "/patients", patient_data(), 201, key)
        assert patient["id"] == str(large_id)
        assert type(patient["version"]) is int
        assert call(desk, "POST", "/patients", patient_data(), 201, key) == patient
        path = f"/patients/{patient['id']}"
        assert call(desk, "GET", path)["id"] == str(large_id)
        desk.headers["X-Clinic-ID-Format"] = "number"
        assert call(desk, "GET", path)["id"] == large_id


def test_temporary_password_blocks_business_and_reset_revokes_sessions(database):
    username = "temporary-reception"
    reset_password = "  Mat khau tam moi QA  "
    with signin("admin") as admin:
        account = create_staff(admin, username, ["RECEPTION"])
        assert account["must_change_password"] is True
        with signin(username, TEMPORARY_PASSWORD) as session, signin(username, TEMPORARY_PASSWORD) as other_session:
            assert call(session, "GET", "/auth/me")["must_change_password"] is True
            assert call(session, "GET", "/patients", status=403)["code"] == "PASSWORD_CHANGE_REQUIRED"
            payload = {"current_password": TEMPORARY_PASSWORD, "new_password": TEST_PASSWORD}
            call(session, "POST", "/auth/change-password", {**payload, "current_password": "Sai"}, 422)
            call(session, "POST", "/auth/change-password", payload, 204)
            call(other_session, "GET", "/auth/me", status=401)

        with signin(username) as session:
            assert call(session, "GET", "/auth/me")["must_change_password"] is False
            call(session, "GET", "/patients")
            path = f"/users/{account['id']}/reset-password"
            reset = {
                "expected_version": account["version"] + 1, "temporary_password": reset_password,
                "reason": "Tài khoản yêu cầu đặt lại mật khẩu",
            }
            key = uuid4().hex
            assert call(session, "POST", path, reset, 403, key)["code"] == "FORBIDDEN"
            result = call(admin, "POST", path, reset, key=key)
            assert call(admin, "POST", path, reset, key=key) == result
            assert call(admin, "POST", path, {**reset, "reason": "Thay đổi lý do"}, 409, key)["code"] == "IDEMPOTENCY_KEY_REUSED"
            call(session, "GET", "/auth/me", status=401)

        with signin(username, reset_password) as session:
            assert call(session, "GET", "/auth/me")["must_change_password"] is True
        assert all(reset_password not in str(row) for row in call(admin, "GET", "/audit-logs")["items"])


def test_patient_duplicate_rules_contacts_and_identity_history(database):
    with signin("admin") as admin:
        staff(admin, "testing-reception", ["RECEPTION"])
    with signin("testing-reception") as desk:
        first_data = {
            **patient_data(), "full_name": "Đặng Minh Anh", "external_id": "ID - A12 3", "phone": "+84 (912) 345 678",
            "contact_name": "Người liên hệ mô phỏng", "contact_phone": "0912-999-888", "contact_relationship": "Người thân",
        }
        key = uuid4().hex
        patient = call(desk, "POST", "/patients", first_data, 201, key)
        assert call(desk, "POST", "/patients", first_data, 201, key) == patient
        assert patient["external_id"] == "ID-A123" and patient["contact_phone"] == "0912999888"
        other = {**first_data, "full_name": "Người dùng chung số", "dob": "2004-04-30", "external_id": "ID-OTHER"}
        assert call(desk, "POST", "/patients", other, 201)["phone"] == patient["phone"]
        similar = {**first_data, "full_name": "dang minh anh", "external_id": "ID-SIMILAR", "phone": None}
        assert call(desk, "POST", "/patients", similar, 409)["code"] == "POSSIBLE_DUPLICATE"
        reason = "Đã đối chiếu giấy tờ của hai người"
        overridden = call(desk, "POST", "/patients", {**similar, "duplicate_override_reason": reason}, 201)
        audit = call(desk, "GET", f"/patients/{overridden['id']}/history")["items"][0]
        assert audit["reason"] == reason and audit["after"]["candidate_ids"] == [patient["id"]]
        duplicate_path = f"/patients/{overridden['id']}"
        changed = call(desk, "PATCH", duplicate_path, {"expected_version": overridden["version"], "contact_phone": None})
        assert changed["contact_phone"] is None and changed["address"] == overridden["address"]
        assert changed["full_name"] == overridden["full_name"] and changed["external_id"] == overridden["external_id"]
        for field in ("full_name", "dob", "gender"):
            invalid = call(desk, "PATCH", duplicate_path, {"expected_version": changed["version"], field: None}, 422)
            assert field in invalid["field_errors"]
        assert call(desk, "PATCH", duplicate_path, {"expected_version": changed["version"]}) == changed
        duplicate_id = {**similar, "external_id": "ID   - a123", "duplicate_override_reason": reason}
        assert call(desk, "POST", "/patients", duplicate_id, 409)["code"] == "DUPLICATE_EXTERNAL_ID"
        assert call(desk, "GET", "/patients?q=%2B84912345678&dob=2001-06-15")["total"] == 1

        edit = {
            "full_name": "Đặng Minh An", "dob": patient["dob"], "gender": patient["gender"],
            "phone": patient["phone"], "external_id": patient["external_id"], "expected_version": patient["version"],
        }
        path = f"/patients/{patient['id']}"
        assert call(desk, "PATCH", path, edit, 422)["code"] == "PATIENT_EDIT_REASON_REQUIRED"
        saved = call(desk, "PATCH", path, {**edit, "reason": "Đối chiếu lại cách ghi họ tên"})
        assert saved["contact_name"] == patient["contact_name"]
        call(desk, "PATCH", path, {**edit, "reason": "Thử ghi từ phiên bản cũ"}, 409)
        latest = call(desk, "GET", f"{path}/history")["items"][0]
        assert latest["before"]["full_name"] == patient["full_name"] and latest["after"]["full_name"] == saved["full_name"]


def test_reception_and_doctor_scope(database):
    with signin("admin") as admin:
        department, room, doctor = setup_clinic(admin)
        staff(admin, "testing-other", ["DOCTOR"], department["id"])
    with (
        signin("testing-reception") as reception,
        signin("testing-doctor") as provider,
        signin("testing-other") as other,
    ):
        call(reception, "POST", "/patients", {"full_name": "Thiếu dữ liệu"}, 422)
        patient = call(reception, "POST", "/patients", patient_data(), 201)
        assert call(reception, "GET", "/patients?q=benh%20nhan")["total"] == 1
        conflict = call(reception, "POST", "/patients", patient_data(), 409)
        assert conflict["code"] == "DUPLICATE_EXTERNAL_ID"
        conflict = call(reception, "POST", "/patients", {**patient_data(), "external_id": "SYNTH-2"}, 409)
        assert conflict["code"] == "POSSIBLE_DUPLICATE"
        key = uuid4().hex
        first = receive(reception, room, doctor, patient, key)
        assert receive(reception, room, doctor, patient, key) == first
        assert first["status"] == "WAITING"
        with psycopg.connect(database) as db:
            db.execute("UPDATE encounters SET status = 'RECEIVED' WHERE id = %s", (first["id"],))
        queue_key = uuid4().hex
        queued = action(reception, first, "queue", key=queue_key)
        assert queued["status"] == "WAITING"
        assert action(reception, first, "queue", key=queue_key) == queued
        first = queued
        assert receive(reception, room, doctor, patient, uuid4().hex, 409)["code"] == "ACTIVE_ENCOUNTER_EXISTS"
        call(other, "GET", f"/encounters/{first['id']}", status=404)
        call(other, "GET", f"/patients/{patient['id']}", status=404)
        yesterday = date.fromisoformat(first["queue_date"]) - timedelta(days=1)
        with psycopg.connect(database) as db:
            db.execute("UPDATE encounters SET queue_date = %s, checked_in_at = checked_in_at - interval '1 day' WHERE id = %s",
                       (yesterday, first["id"]))
        filters = f"room_id={room['id']}&doctor_id={doctor['id']}&status=WAITING"
        assert call(provider, "GET", f"/queues?{filters}")["items"][0]["id"] == first["id"]
        assert call(provider, "GET", f"/queues?{filters}&include_overdue=false")["total"] == 0
        assert call(other, "GET", f"/queues?{filters}")["total"] == 0
        assert call(provider, "GET", f"/encounters?on_date={first['queue_date']}&include_overdue=true")["total"] == 1
        assert call(provider, "GET", f"/encounters?date={first['queue_date']}&status=WAITING")["total"] == 1
        action(reception, first, "queue", 409)
        action(provider, first, "resume", 409)
        key = uuid4().hex
        started = action(provider, first, "start", key=key)
        assert started["status"] == "IN_EXAM" and started["financial"]["total"] == 100000
        assert action(provider, first, "start", key=key) == started
        resume_key = uuid4().hex
        assert action(provider, started, "resume", key=resume_key) == started
        assert action(provider, started, "resume", key=resume_key) == started
        action(reception, started, "cancel", 409, key=uuid4().hex, reason="Thử hủy lúc khám")
        assert call(reception, "GET", f"/patients/{patient['id']}/encounters")["total"] == 1
        patient_visits = f"/patients/{patient['id']}/encounters"
        assert call(reception, "GET", f"{patient_visits}?status=IN_EXAM&from={yesterday}&to={yesterday}")["total"] == 1
        assert call(reception, "GET", f"{patient_visits}?status=IN_EXAM&from={first['queue_date']}")["total"] == 0
        assert call(reception, "GET", f"{patient_visits}?status=COMPLETED")["total"] == 0
        assert call(reception, "GET", f"{patient_visits}?from=2030-01-02&to=2030-01-01", status=422)["code"] == "INVALID_DATE_RANGE"


def test_intake_prices_are_snapshotted_and_moving_or_cancelling_updates_the_same_charge(database):
    with signin("admin") as admin:
        department, first_room, doctor = setup_clinic(admin)
        staff(admin, "testing-manager", ["MANAGER"])
        second_room = call(admin, "POST", "/catalog/rooms", {
            "code": "P-02", "name": "Phòng 02", "department_id": department["id"], "consultation_price": 150000,
        }, 201)
        assign_rooms(admin, doctor["id"], first_room, second_room)
    with signin("testing-reception") as desk, signin("testing-cashier") as cashier, signin("testing-manager") as manager:
        patient = call(desk, "POST", "/patients", patient_data(), 201)
        first = receive(desk, first_room, doctor, patient, uuid4().hex)
        room_payload = {field: first_room[field] for field in ("code", "name", "department_id", "consultation_price")}
        room_payload.update(active=False, expected_version=first_room["version"])
        edit_room = f"/catalog/rooms/{first_room['id']}"
        assert call(manager, "PATCH", edit_room, room_payload, 409)["code"] == "ROOM_HAS_OPEN_VISITS"
        path = f"/encounters/{first['id']}"
        charge, = call(cashier, "GET", f"{path}/charges")["items"]
        assert charge["unit_price"] == 100000
        move = {"room_id": second_room["id"], "expected_version": first["version"], "change_reason": "Đổi phòng"}
        changed = call(desk, "PATCH", path, move)
        assert call(desk, "PATCH", path, move, 409)["code"] == "VERSION_CONFLICT"
        assert (changed["code"], changed["id"], changed["queue_date"]) == (first["code"], first["id"], first["queue_date"])
        assert changed["doctor"]["id"] == doctor["id"] and changed["reason"] == first["reason"]
        changed = call(desk, "PATCH", path, {"reason": "Cập nhật lý do tái khám", "expected_version": changed["version"],
                                            "change_reason": "Hỏi lại bệnh nhân"})
        assert changed["reason"] == "Cập nhật lý do tái khám" and changed["room"]["id"] == second_room["id"]
        updated, = call(cashier, "GET", f"{path}/charges")["items"]
        assert updated["id"] == charge["id"] and updated["source_event_id"] == charge["source_event_id"]
        assert updated["original_unit_price"] == 100000 and updated["unit_price"] == 150000
        assert call(manager, "PATCH", edit_room, room_payload)["active"] is False

        cancelled = action(desk, changed, "cancel", key=uuid4().hex, reason="Bệnh nhân hẹn quay lại")
        assert cancelled["status"] == "CANCELLED"
        ledger = call(cashier, "GET", f"{path}/billing")
        assert ledger["charges"][0]["status"] == "CANCELLED" and ledger["financial"]["total"] == 0

        next_visit = receive(desk, second_room, doctor, patient, uuid4().hex)
        assert next_visit["queue_no"] == changed["queue_no"] + 1
        paid = call(cashier, "POST", f"/encounters/{next_visit['id']}/payments", {
            "amount": 150000, "method": "CASH", "expected_version": next_visit["version"],
        }, 201, uuid4().hex)
        next_visit["version"] = paid["encounter_version"]
        assert call(desk, "PATCH", f"/encounters/{next_visit['id']}", {
            "room_id": first_room["id"], "expected_version": next_visit["version"], "change_reason": "Đổi phòng",
        }, 409)["code"] == "PAYMENT_EXISTS"
        reason = "Bệnh nhân hoãn khám"
        assert action(desk, next_visit, "cancel", 409, key=uuid4().hex, reason=reason)["code"] == "PAYMENT_EXISTS"
        early = action(manager, next_visit, "cancel", 409, key=uuid4().hex, reason=reason)
        assert early["code"] == "CANCELLATION_NOT_SETTLED"

        path = f"/encounters/{next_visit['id']}"
        charge = call(manager, "GET", f"{path}/charges")["items"][0]
        issue = call(manager, "POST", f"{path}/reconciliation-issues", {
            "kind": "ENCOUNTER_CANCEL", "reason": reason, "charge_id": charge["id"],
        }, 201, uuid4().hex)
        issue_path = f"/reconciliation-issues/{issue['id']}"
        version = call(manager, "GET", f"{path}/financial-summary")["financial_version"]
        adjusted = call(manager, "POST", f"{issue_path}/adjustments", {
            "expected_financial_version": version, "charge_id": charge["id"], "delta_amount": -150000, "reason": reason,
        }, 201, uuid4().hex)
        refund = call(cashier, "POST", f"{issue_path}/refunds", {
            "expected_financial_version": adjusted["financial"]["financial_version"],
            "payment_id": paid["id"], "amount": 150000, "method": "CASH", "reason": "Đã trả lại khoản thu trước",
        }, 201, uuid4().hex)
        call(manager, "POST", f"{issue_path}/resolve", {
            "expected_version": issue["version"], "expected_financial_version": refund["financial"]["financial_version"],
            "resolution_note": "Đã hoàn tất hoàn phí để hủy lượt",
        }, 200, uuid4().hex)
        settled = call(manager, "GET", path)
        key = uuid4().hex
        cancelled = action(manager, settled, "cancel", key=key, reason=reason)
        assert cancelled["status"] == "CANCELLED"
        assert action(manager, settled, "cancel", key=key, reason=reason) == cancelled
        ledger = call(manager, "GET", f"{path}/billing")
        assert ledger["charges"][0]["status"] == "ACTIVE"
        assert len(ledger["payments"]) == len(ledger["refunds"]) == 1


def test_payment_concurrency_and_reconciliation(database):
    with signin("admin") as admin:
        _, room, doctor = setup_clinic(admin)
        staff(admin, "testing-manager", ["MANAGER"])
    with signin("testing-reception") as reception, signin("testing-doctor") as provider:
        patient = call(reception, "POST", "/patients", patient_data(), 201)
        visit = receive(reception, room, doctor, patient, uuid4().hex)
        visit = action(provider, visit, "start", key=uuid4().hex)
    path = f"/encounters/{visit['id']}/payments"
    body = {"expected_version": visit["version"], "amount": 65000, "method": "CASH"}
    key = uuid4().hex
    with signin("testing-cashier") as cashier, signin("testing-cashier") as cashier2, signin("testing-manager") as manager:
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(
                pool.map(
                    lambda pair: pair[0].post(API + path, json=body, headers={"Idempotency-Key": pair[1]}),
                    [(cashier, key), (cashier2, uuid4().hex)],
                )
            )
        assert sorted(response.status_code for response in responses) == [201, 409]
        winner = next(response.json() for response in responses if response.status_code == 201)
        winning_key = (
            responses[0].request.headers["Idempotency-Key"]
            if responses[0].is_success
            else responses[1].request.headers["Idempotency-Key"]
        )
        assert call(cashier, "POST", path, body, 201, winning_key) == winner
        replay = cashier.post(API + path, json=body, headers={"Idempotency-Key": winning_key})
        assert replay.status_code == 201 and replay.headers["Idempotency-Replayed"] == "true"
        operation = replay.headers["Idempotency-Operation"]
        assert operation == f"payments.create:{visit['id']}"
        lookup = f"/operations/{operation}/requests/{winning_key}"
        saved = call(cashier, "GET", lookup)
        assert saved["status"] == "SUCCEEDED" and saved["response_status"] == 201 and saved["resource_id"] == winner["id"]
        assert "response" not in saved
        call(manager, "GET", lookup, status=404)
        conflict = call(cashier, "POST", path, {**body, "amount": 40000}, 409, winning_key)
        assert conflict["code"] == "IDEMPOTENCY_KEY_REUSED"
        receipt_path = f"/payments/{winner['id']}/print"
        receipt = call(cashier, "GET", receipt_path)
        assert receipt["patient_name"] == patient["full_name"] and receipt["snapshot_status"] == "RECORDED"
        assert (receipt["billed_total"], receipt["balance_before"], receipt["balance_after"]) == (100000, 100000, 35000)
        assert [line["amount"] for line in receipt["charges"]] == [100000]
        with signin("testing-reception") as reception:
            call(reception, "GET", receipt_path, status=403)
            call(reception, "PATCH", f"/patients/{patient['id']}", {
                **patient_data(), "full_name": "Tên bệnh nhân đã cập nhật", "expected_version": patient["version"],
                "reason": "Chỉnh họ tên theo hồ sơ giả lập",
            })
        assert call(manager, "GET", receipt_path) == receipt
        snapshot = call(cashier, "GET", f"/encounters/{visit['id']}/billing")
        assert snapshot["financial"]["balance"] == 35000 and len(snapshot["payments"]) == 1
        charge = snapshot["charges"][0]
        adjust_path = f"/charges/{charge['id']}/adjust"
        adjust_payload = {"expected_version": charge["version"], "reason": "Đề nghị kiểm tra khoản phí",
                          "unit_price": 90000, "quantity": 1}
        adjust_key = uuid4().hex
        changed = call(cashier, "POST", adjust_path, adjust_payload, key=adjust_key)
        assert call(cashier, "POST", adjust_path, adjust_payload, key=adjust_key) == changed
        assert changed["charge"]["amount"] == 100000 and changed["issue"]["status"] == "OPEN"
        call(cashier, "GET", f"/encounters/{visit['id']}/medical-record", status=403)
        issue = changed["issue"]
        visit = call(cashier, "GET", f"/encounters/{visit['id']}")
        assert "reason" not in visit and "phone" not in visit["patient"]
        route = f"/reconciliation-issues/{issue['id']}/resolve"
        resolution = {"expected_version": issue["version"], "resolution_note": "Đã đối chiếu và giữ số tiền ghi sổ"}
        resolve_key = uuid4().hex
        call(cashier, "POST", route, resolution, 403, resolve_key)
        assert call(manager, "POST", route, resolution, 409, resolve_key)["code"] == "BALANCE_NOT_SETTLED"
        listing = call(manager, "GET", "/reconciliation-issues?status=OPEN&kind=FEE_ERROR")
        assert [row["id"] for row in listing["items"]] == [issue["id"]]
        params = f"room_id={room['id']}&doctor_id={doctor['id']}"
        operations = call(manager, "GET", f"/reports/operations?{params}")
        assert operations["visits"] == 1 and operations["current_work"] == {"IN_EXAM": 1}
        assert operations["open_issues"] == 1 and operations["first_completed"] == 0
        assert call(manager, "GET", f"/reports/operations?detail=issues&{params}")["items"][0]["id"] == issue["id"]
        assert call(manager, "GET", "/reports/operations?room_id=999999")["visits"] == 0
        old_range = "from=2000-01-01&to=2000-01-01"
        assert call(manager, "GET", f"/reports/operations?{old_range}")["current_work"] == {}
        outstanding = call(manager, "GET", f"/reports/operations?{old_range}&include_overdue=true")
        assert outstanding["visits"] == 0 and outstanding["current_work"] == {"IN_EXAM": 1}
        call(cashier, "GET", "/reports/operations", status=403)
        call(cashier, "GET", "/reports/outpatient-summary", status=403)
        assert call(cashier, "GET", "/reports/finance")["totals"]["gross_paid"] == 65000
        paid = call(
            cashier,
            "POST",
            path,
            {**body, "amount": 35000, "expected_version": visit["version"]},
            201,
            uuid4().hex,
        )
        assert paid["financial"]["status"] == "PAID" and paid["financial"]["balance"] == 0
        assert paid["financial"]["reconciliation_required"] is True
        resolved = call(manager, "POST", route, resolution, 200, resolve_key)
        assert resolved["status"] == "RESOLVED"
        assert call(manager, "POST", route, resolution, 200, resolve_key) == resolved


@pytest.mark.parametrize("consultation_price", [0, 100000])
def test_issue_reopens_completed_visit_and_preserves_clinical_confirmation(database, consultation_price):
    with signin("admin") as admin:
        _, room, doctor = setup_clinic(admin, consultation_price=consultation_price)
        staff(admin, "testing-manager", ["MANAGER"])
    with signin("testing-reception") as desk, signin("testing-doctor") as provider, signin("testing-manager") as manager:
        patient = call(desk, "POST", "/patients", patient_data(), 201)
        visit = receive(desk, room, doctor, patient, uuid4().hex)
        path = f"/encounters/{visit['id']}"
        if consultation_price:
            with signin("testing-cashier") as cashier:
                call(cashier, "POST", f"{path}/payments", {
                    "amount": consultation_price, "method": "CASH", "expected_version": visit["version"],
                }, 201, uuid4().hex)
                visit = call(provider, "GET", path)
                assert visit["status"] == "WAITING"
        visit = action(provider, visit, "start", key=uuid4().hex)
        record = call(provider, "PUT", f"{path}/medical-record", {
            "expected_version": 0, "symptoms": "Ghi nhận thử", "exam_notes": "Ghi nhận thử",
            "diagnoses": [{"description": "Chẩn đoán mô phỏng", "is_primary": True}],
            "conclusion": "Kết luận mô phỏng", "disposition": "COMPLETED",
        })
        call(provider, "POST", f"/medical-records/{record['id']}/confirm", {"expected_version": record["version"]}, key=uuid4().hex)
        visit = call(provider, "GET", path)
        closed = action(provider, visit, "clinical-complete", key=uuid4().hex)
        assert closed["status"] == "COMPLETED" and closed["completed_at"] == closed["first_completed_at"]
        complete_key = uuid4().hex
        assert action(manager, closed, "complete", key=complete_key)["completed_at"] == closed["completed_at"]
        history = call(provider, "GET", f"{path}/status-history")
        completion, = [event for event in history["items"] if event["to_status"] == "COMPLETED"]
        started = next(event for event in history["items"] if event["to_status"] == "IN_EXAM")
        assert started["actor_type"] == "USER" and started["triggered_by"] is None
        assert completion["actor_type"] == "SYSTEM" and completion["triggered_by"] > 0 and completion["actor"] == started["actor"]
        command = {"kind": "FEE_ERROR", "reason": "Kiểm lại phí miễn thu"}
        key = uuid4().hex
        issue = call(manager, "POST", f"{path}/reconciliation-issues", command, 201, key)
        assert call(manager, "POST", f"{path}/reconciliation-issues", command, 201, key) == issue
        reopened = call(manager, "GET", path)
        assert reopened["status"] == "CLINICAL_DONE" and reopened["completed_at"] is None
        assert reopened["clinical_completed_at"] == closed["clinical_completed_at"]
        assert action(provider, reopened, "complete", 409, key=uuid4().hex)["code"] == "CLOSE_BLOCKED"


def test_transfer_reference_warning_requires_override_after_normalization(database):
    with signin("admin") as admin:
        _, room, doctor = setup_clinic(admin)
    with signin("testing-reception") as desk, signin("testing-doctor") as provider, signin("testing-cashier") as cashier:
        patient = call(desk, "POST", "/patients", patient_data(), 201)
        visit = receive(desk, room, doctor, patient, uuid4().hex)
        visit = action(provider, visit, "start", key=uuid4().hex)
        path = f"/encounters/{visit['id']}"
        financial = call(cashier, "GET", f"{path}/financial-summary")
        body = {"method": "TRANSFER", "amount": 20000, "expected_financial_version": financial["financial_version"]}
        missing = call(cashier, "POST", f"{path}/payments", body, 422, uuid4().hex)
        assert missing["code"] == "TRANSFER_REFERENCE_REQUIRED"
        first = call(cashier, "POST", f"{path}/payments", {**body, "reference": "  ref    A12  "}, 201, uuid4().hex)
        duplicate = {**body, "reference": "REF a12", "expected_financial_version": first["financial"]["financial_version"]}
        warning = call(cashier, "POST", f"{path}/payments", duplicate, 409, uuid4().hex)
        assert warning["code"] == "TRANSFER_REFERENCE_DUPLICATE" and warning["details"] == [first["code"]]
        call(cashier, "POST", f"{path}/payments", {**duplicate, "override_reason": " "}, 409, uuid4().hex)
        override = {**duplicate, "override_reason": "Đối chiếu chứng từ bổ sung"}
        key = uuid4().hex
        followup = call(cashier, "POST", f"{path}/payments", override, 201, key)
        assert call(cashier, "POST", f"{path}/payments", override, 201, key) == followup
        assert followup["financial"]["gross_paid"] == 40000


def test_manager_adjusts_fees_after_payment_and_offsets_without_changing_original_charge(database):
    with signin("admin") as admin:
        _, room, doctor = setup_clinic(admin)
        staff(admin, "testing-manager", ["MANAGER"])
    with (
        signin("testing-reception") as desk, signin("testing-doctor") as provider,
        signin("testing-cashier") as cashier, signin("testing-manager") as manager,
    ):
        patient = call(desk, "POST", "/patients", patient_data(), 201)
        visit = receive(desk, room, doctor, patient, uuid4().hex)
        visit = action(provider, visit, "start", key=uuid4().hex)
        path = f"/encounters/{visit['id']}"
        charge = call(cashier, "GET", f"{path}/charges")["items"][0]
        payment = call(cashier, "POST", f"{path}/payments", {
            "method": "CASH", "amount": 100000, "expected_version": visit["version"],
        }, 201, uuid4().hex)
        issue = call(manager, "POST", f"{path}/reconciliation-issues", {
            "kind": "FEE_ERROR", "reason": "Kiểm tra lại phí", "charge_id": charge["id"],
        }, 201, uuid4().hex)
        adjustment_path = f"/reconciliation-issues/{issue['id']}/adjustments"
        summary = call(manager, "GET", f"{path}/financial-summary")
        assert summary["financial_version"] > payment["financial"]["financial_version"]
        payload = {
            "expected_financial_version": summary["financial_version"], "charge_id": charge["id"],
            "delta_amount": -35000, "reason": "Giảm phí đã đối chiếu",
        }
        call(cashier, "POST", adjustment_path, payload, 403, uuid4().hex)
        assert call(manager, "POST", adjustment_path, {**payload, "delta_amount": -120000}, 422, uuid4().hex)["code"] == "CHARGE_TOTAL_OUT_OF_RANGE"
        key = uuid4().hex
        entry = call(manager, "POST", adjustment_path, payload, 201, key)
        assert call(manager, "POST", adjustment_path, payload, 201, key) == entry
        assert call(manager, "POST", adjustment_path, payload, 409, uuid4().hex)["code"] == "VERSION_CONFLICT"
        assert entry["financial"]["refund_due"] == 35000 and entry["financial"]["status"] == "REFUND_DUE"
        reversal = {
            **payload, "delta_amount": 35000, "reverses_adjustment_id": entry["adjustment"]["id"],
            "expected_financial_version": entry["financial"]["financial_version"],
        }
        call(manager, "POST", adjustment_path, {**reversal, "delta_amount": 36000}, 409, uuid4().hex)
        call(manager, "POST", adjustment_path, reversal, 201, uuid4().hex)
        ledger = call(manager, "GET", f"{path}/billing")
        assert ledger["charges"] == [charge]
        assert [row["delta_amount"] for row in ledger["adjustments"]] == [-35000, 35000]
        assert ledger["financial"]["balance"] == 0


def test_refunds_reduce_original_contribution_and_keep_a_print_snapshot(database):
    with signin("admin") as admin:
        _, room, doctor = setup_clinic(admin)
        staff(admin, "testing-manager", ["MANAGER"])
    with (
        signin("testing-reception") as desk, signin("testing-doctor") as provider,
        signin("testing-cashier") as cashier, signin("testing-manager") as manager,
    ):
        patient = call(desk, "POST", "/patients", patient_data(), 201)
        visit = receive(desk, room, doctor, patient, uuid4().hex)
        visit = action(provider, visit, "start", key=uuid4().hex)
        path = f"/encounters/{visit['id']}"
        charge = call(cashier, "GET", f"{path}/charges")["items"][0]
        first = call(cashier, "POST", f"{path}/payments", {
            "amount": 40000, "method": "TRANSFER", "reference": "REF 104", "expected_version": visit["version"],
        }, 201, uuid4().hex)
        second = call(cashier, "POST", f"{path}/payments", {
            "amount": 60000, "method": "CASH", "expected_version": first["encounter_version"],
        }, 201, uuid4().hex)
        issue = call(cashier, "POST", f"{path}/reconciliation-issues", {
            "kind": "FEE_ERROR", "reason": "Miễn một phần phí", "charge_id": charge["id"],
        }, 201, uuid4().hex)
        issue_path = f"/reconciliation-issues/{issue['id']}"
        snapshot = call(manager, "GET", f"{path}/financial-summary")
        adjusted = call(manager, "POST", f"{issue_path}/adjustments", {
            "expected_financial_version": snapshot["financial_version"], "charge_id": charge["id"],
            "delta_amount": -80000, "reason": "Giảm phí đã duyệt",
        }, 201, uuid4().hex)
        payload = {
            "expected_financial_version": adjusted["financial"]["financial_version"], "payment_id": first["id"],
            "amount": 40000, "method": "TRANSFER", "reference": "ref    104", "reason": "Đã chuyển khoản hoàn phí",
        }
        refund_path = f"{issue_path}/refunds"
        call(manager, "POST", refund_path, payload, 403, uuid4().hex)
        for amount, error in ((80001, "REFUND_EXCEEDS_DUE"), (40001, "REFUND_EXCEEDS_PAYMENT")):
            assert call(cashier, "POST", refund_path, {**payload, "amount": amount}, 409, uuid4().hex)["code"] == error
        assert call(cashier, "POST", refund_path, payload, 409, uuid4().hex)["details"] == [first["code"]]
        payload["reference"] = "HT REF 01"
        key = uuid4().hex
        refund = call(cashier, "POST", refund_path, payload, 201, key)
        assert call(cashier, "POST", refund_path, payload, 201, key) == refund
        assert refund["financial"]["net_paid"] == 60000 and refund["financial"]["refund_due"] == 40000
        first_doc = call(cashier, "GET", f"/refunds/{refund['refund']['id']}/print")
        assert first_doc["payment_code"] == first["code"]
        assert first_doc["patient_name"] == patient["full_name"] and first_doc["balance_after"] == -40000
        call(desk, "GET", f"/refunds/{refund['refund']['id']}/print", status=403)

        second_refund = {
            **payload, "payment_id": second["id"], "reference": " ht  ref 01 ",
            "expected_financial_version": refund["financial"]["financial_version"],
        }
        duplicate = call(cashier, "POST", refund_path, second_refund, 409, uuid4().hex)
        assert duplicate["details"] == [refund["refund"]["code"]]
        call(cashier, "POST", refund_path, {**second_refund, "method": "CASH", "reference": None}, 201, uuid4().hex)
        ledger = call(manager, "GET", f"{path}/billing")
        assert ledger["financial"]["balance"] == 0 and ledger["financial"]["refunded_total"] == 80000
        assert {row["id"]: row["contribution"] for row in ledger["payments"]} == {first["id"]: 0, second["id"]: 20000}
        assert call(manager, "GET", f"/refunds/{refund['refund']['id']}/print") == first_doc


def test_finance_reports_payment_and_correction_in_different_local_days(database, monkeypatch):
    with signin("admin") as admin:
        _, room, doctor = setup_clinic(admin)
        staff(admin, "testing-manager", ["MANAGER"])
    with signin("testing-reception") as desk, signin("testing-cashier") as cashier, signin("testing-manager") as manager:
        patient = call(desk, "POST", "/patients", patient_data(), 201)
        visit = receive(desk, room, doctor, patient, uuid4().hex)
        endpoint = f"/encounters/{visit['id']}"
        midnight = datetime.fromisoformat("2025-07-01T17:00:00+00:00")
        monkeypatch.setattr(billing, "now", lambda: midnight - timedelta(seconds=1))
        payment = call(cashier, "POST", f"{endpoint}/payments", {
            "amount": 100000, "method": "TRANSFER", "reference": "QA-MIDNIGHT", "expected_version": visit["version"],
        }, 201, uuid4().hex)
        issue = call(manager, "POST", f"{endpoint}/reconciliation-issues", {
            "kind": "RECEIPT_ERROR", "reason": "Kiểm tra kỳ ghi nhận tiền thu",
        }, 201, uuid4().hex)
        version = call(manager, "GET", f"{endpoint}/financial-summary")["financial_version"]
        monkeypatch.setattr(payment_corrections, "now", lambda: midnight)
        call(manager, "POST", f"/reconciliation-issues/{issue['id']}/payment-corrections", {
            "target_type": "PAYMENT", "target_id": payment["id"], "amount": 40000,
            "reason": "Kiểm tra bút toán qua nửa đêm", "evidence_note": "Chứng từ mô phỏng QA-MIDNIGHT",
            "expected_financial_version": version,
        }, 201, uuid4().hex)

        route = "/reports/finance?from=2025-07-01&to=2025-07-02"
        report = call(manager, "GET", route + "&method=TRANSFER")
        first, second = report["days"]
        assert (first["report_date"], first["gross_paid"], first["correction_total"]) == ("2025-07-01", 100000, 0)
        assert (second["report_date"], second["gross_paid"], second["correction_total"]) == ("2025-07-02", 0, -40000)
        assert report["totals"]["net_recorded"] == 60000 and report["outstanding"]["amount_due"] == 40000
        assert call(cashier, "GET", route + "&method=CASH")["totals"]["correction_total"] == 0


def test_corrections_use_signed_target_effect_and_preserve_all_bookkeeping_rows(database):
    with signin("admin") as admin:
        _, room, doctor = setup_clinic(admin)
        staff(admin, "testing-manager", ["MANAGER"])
    with (
        signin("testing-reception") as desk, signin("testing-doctor") as provider,
        signin("testing-cashier") as cashier, signin("testing-manager") as manager,
    ):
        patient = call(desk, "POST", "/patients", patient_data(), 201)
        visit = receive(desk, room, doctor, patient, uuid4().hex)
        visit = action(provider, visit, "start", key=uuid4().hex)
        path = f"/encounters/{visit['id']}"
        payment = call(cashier, "POST", f"{path}/payments", {
            "amount": 100000, "method": "CASH", "expected_version": visit["version"],
        }, 201, uuid4().hex)
        issue = call(manager, "POST", f"{path}/reconciliation-issues", {
            "kind": "RECEIPT_ERROR", "reason": "Kiểm lại khoản thu đã ghi",
        }, 201, uuid4().hex)
        issue_path = f"/reconciliation-issues/{issue['id']}"
        correction_path = f"{issue_path}/payment-corrections"

        def financial_version():
            return call(manager, "GET", f"{path}/financial-summary")["financial_version"]

        payload = {
            "target_type": "PAYMENT", "target_id": payment["id"], "amount": 60000,
            "reason": "Sửa ghi nhận khoản thu thử", "evidence_note": "Đã kiểm tra chứng từ đối chiếu D01",
            "expected_financial_version": financial_version(),
        }
        call(cashier, "POST", correction_path, payload, 403, uuid4().hex)
        call(manager, "POST", correction_path, {**payload, "evidence_note": " "}, 422, uuid4().hex)
        key = uuid4().hex
        wrong = call(manager, "POST", correction_path, payload, 201, key)
        assert call(manager, "POST", correction_path, payload, 201, key) == wrong
        assert wrong["correction"]["delta_amount"] == -60000
        assert wrong["financial"]["balance"] == 60000
        reversal = call(manager, "POST", correction_path, {
            **payload, "target_type": "CORRECTION", "target_id": wrong["correction"]["id"],
            "expected_financial_version": financial_version(),
        }, 201, uuid4().hex)
        assert reversal["correction"]["delta_amount"] == 60000
        assert reversal["financial"]["balance"] == 0
        assert call(manager, "POST", correction_path, {
            **payload, "amount": 45000, "expected_financial_version": financial_version(),
        }, 409, uuid4().hex)["code"] == "CORRECTION_EXCEEDS_TARGET"

        charge = call(manager, "GET", f"{path}/charges")["items"][0]
        call(manager, "POST", f"{issue_path}/adjustments", {
            "expected_financial_version": financial_version(), "charge_id": charge["id"],
            "delta_amount": -100000, "reason": "Loại bỏ phí đã ghi thử",
        }, 201, uuid4().hex)
        refund_payload = {
            "payment_id": payment["id"], "method": "TRANSFER", "reference": "HOAN-DOI-CHIEU",
            "amount": 100000, "reason": "Ghi nhận hoàn thử",
            "expected_financial_version": financial_version(),
        }
        refund = call(cashier, "POST", f"{issue_path}/refunds", refund_payload, 201, uuid4().hex)
        assert call(manager, "POST", correction_path, {
            **payload, "amount": 1, "expected_financial_version": financial_version(),
        }, 409, uuid4().hex)["code"] == "CORRECTION_EXCEEDS_PAYMENT"
        corrected = call(manager, "POST", correction_path, {
            **payload, "target_type": "REFUND", "target_id": refund["refund"]["id"], "amount": 100000,
            "expected_financial_version": financial_version(),
        }, 201, uuid4().hex)
        assert corrected["financial"]["refund_due"] == 100000
        call(cashier, "POST", f"{issue_path}/refunds", {
            **refund_payload, "expected_financial_version": financial_version(), "method": "CASH", "reference": None,
        }, 201, uuid4().hex)
        ledger = call(manager, "GET", f"{path}/billing")
        assert ledger["financial"]["status"] == "NO_PAYMENT_REQUIRED" and ledger["financial"]["refund_due"] == 0
        assert len(ledger["payments"]) == 1 and len(ledger["refunds"]) == 2 and len(ledger["payment_corrections"]) == 3
        assert ledger["payments"][0]["contribution"] == 0
        printed = call(manager, "GET", f"/payment-corrections/{corrected['correction']['id']}/print")
        assert printed["target_code"] == refund["refund"]["code"]
        assert printed["delta_amount"] == 100000 and printed["evidence_note"] == payload["evidence_note"]
        report = call(manager, "GET", "/reports/finance")
        assert call(cashier, "GET", "/reports/finance")["totals"] == report["totals"]
        assert report["totals"] == {
            "gross_paid": 100000, "refunded_total": 200000, "corrections_up": 160000, "corrections_down": 60000,
            "correction_total": 100000, "net_recorded": 0,
        }
        assert report["outstanding"] == {"amount_due": 0, "refund_due": 0}
        transfer = call(manager, "GET", "/reports/finance?method=TRANSFER")
        assert transfer["totals"] == {
            "gross_paid": 0, "refunded_total": 100000, "corrections_up": 100000, "corrections_down": 0,
            "correction_total": 100000, "net_recorded": 0,
        }
        cash = call(manager, "GET", "/reports/finance?method=CASH")
        assert cash["totals"]["corrections_up"] == cash["totals"]["corrections_down"] == 60000
        assert call(manager, "GET", "/reports/finance?from=2001-01-01&to=2001-01-03")["totals"]["gross_paid"] == 0
        with pytest.raises(psycopg.errors.CheckViolation), psycopg.connect(database) as db:
            db.execute("UPDATE payments SET amount = 1 WHERE id = %s", (payment["id"],))


def test_reassign_started_visit_after_doctor_is_locked(database):
    with signin("admin") as admin:
        department, room, first_doctor = setup_clinic(admin)
        replacement_user = staff(admin, "testing-replacement", ["DOCTOR"], department["id"])
        replacement = next(
            doctor
            for doctor in call(admin, "GET", "/catalog")["doctors"]
            if doctor["id"] != first_doctor["id"]
        )
        assign_rooms(admin, replacement["id"], room)
        doctor_user = next(
            user for user in call(admin, "GET", "/users")["items"] if user["username"] == "testing-doctor"
        )
        with signin("testing-reception") as reception, signin("testing-doctor") as provider:
            patient = call(reception, "POST", "/patients", patient_data(), 201)
            visit = receive(reception, room, first_doctor, patient, uuid4().hex)
            visit = action(provider, visit, "start", key=uuid4().hex)
            fields = {
                "doctor_id": replacement["id"],
                "room_id": room["id"],
                "reason": "Bàn giao lượt đang khám",
            }
            action(reception, visit, "reassign", 409, **fields)
            call(
                admin,
                "PATCH",
                f"/users/{doctor_user['id']}",
                {
                    "expected_version": doctor_user["version"],
                    "active": False,
                },
            )
            call(provider, "GET", f"/encounters/{visit['id']}", status=401)
            card = call(reception, "GET", f"/encounters/{visit['id']}")
            assert card["doctor"]["available"] is False
            reassigned = action(reception, card, "reassign", **fields)
            assert reassigned["queue_no"] == visit["queue_no"] and reassigned["status"] == "IN_EXAM"
        with signin(replacement_user["username"]) as new_provider:
            card = call(new_provider, "GET", f"/encounters/{visit['id']}")
            assert card["doctor"]["available"] is True and card["financial"]["total"] == 100000


def test_manager_handoff_revokes_old_doctor_write_scope_and_preserves_record_author(database):
    with signin("admin") as admin:
        department, room, original = setup_clinic(admin)
        staff(admin, "testing-manager", ["MANAGER"])
        staff(admin, "testing-replacement", ["DOCTOR"], department["id"])
        replacement = next(row for row in call(admin, "GET", "/catalog")["doctors"] if row["id"] != original["id"])
    with (
        signin("testing-reception") as desk, signin("testing-doctor") as provider,
        signin("testing-manager") as manager, signin("testing-replacement") as next_provider,
    ):
        patient = call(desk, "POST", "/patients", patient_data(), 201)
        visit = receive(desk, room, original, patient, uuid4().hex)
        visit = action(provider, visit, "start", key=uuid4().hex)
        medical = f"/encounters/{visit['id']}/medical-record"
        record = call(provider, "PUT", medical, {"expected_version": 0, "symptoms": "Triệu chứng thử"})
        args = {"doctor_id": replacement["id"], "reason": "Quản lý bàn giao khi đang khám"}
        key = uuid4().hex
        action(desk, visit, "reassign-doctor", 403, key, **args)
        assert action(manager, visit, "reassign-doctor", 422, key, **args)["code"] == "DOCTOR_UNAVAILABLE"
        with signin("admin") as admin:
            account = next(user for user in call(admin, "GET", "/users")["items"] if user["username"] == "testing-doctor")
            assert account["pending_visits"] == 1
            call(admin, "PUT", f"/doctors/{replacement['id']}/rooms", {"expected_version": replacement["version"], "room_ids": [room["id"]]}, 403)
            assert assign_rooms(admin, replacement["id"], room)["room_ids"] == [room["id"]]
        handed_off = action(manager, visit, "reassign-doctor", 200, key, **args)
        assert action(manager, visit, "reassign-doctor", 200, key, **args) == handed_off
        assert handed_off["status"] == "IN_EXAM" and handed_off["room"] == visit["room"] and handed_off["queue_no"] == visit["queue_no"]
        call(provider, "PUT", medical, {"expected_version": record["version"], "symptoms": "Không có quyền sửa"}, 404)
        former_history = call(provider, "GET", f"/patients/{patient['id']}/clinical-history")
        assert former_history["total"] == 1 and former_history["items"][0]["record"] is None
        current = call(next_provider, "GET", medical)
        assert current["draft"]["author_id"] == record["draft"]["author_id"]
        logged = call(manager, "GET", f"/audit-logs?encounter_id={visit['id']}&target_type=encounter")["items"]
        assert len(logged) == 1 and logged[0]["reason"] == args["reason"]
