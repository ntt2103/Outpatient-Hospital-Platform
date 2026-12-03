import json
import logging
from datetime import datetime, timedelta
from io import StringIO
from uuid import uuid4

from conftest import TEST_PASSWORD
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_clinical import PASSWORD, ask, client_for, expect, start_encounter
from test_clinical import isolated_clinic as isolated_clinic
from test_workflow import signin, staff

from app.core import LOCAL_TZ, engine, now
from app.main import request_logger
from app.models import AuditLog


def mutate(client, method, path, data, status=200):
    start = now()
    response = client.request(method, path, json=data, headers={"Idempotency-Key": uuid4().hex})
    assert response.status_code == status, (path, response.text)
    return response, start


def verify_entry(mutation, actor_id, target_type, target_id, action, *, before, after, reason=None):
    response, start = mutation
    correlation = response.headers["X-Request-ID"]
    with Session(engine()) as db:
        entry = db.scalars(select(AuditLog).where(AuditLog.correlation_id == correlation, AuditLog.action == action)).one()
        assert entry.actor_id == actor_id
        assert (entry.target_type, entry.target_id) == (target_type, target_id)
        assert start - timedelta(seconds=1) <= entry.created_at <= now() + timedelta(seconds=1)
        assert entry.reason == reason
        assert all(entry.before[field] == value for field, value in before.items())
        assert all(entry.after[field] == value for field, value in after.items())
        return entry.id


def test_audit_correlates_administration_clinical_and_billing_mutations(isolated_clinic):
    with client_for("desk_test") as desk, client_for("doctor_test") as doctor, client_for("cashier_test") as cashier:
        desk_id = expect(desk, "GET", "auth/me")["id"]
        doctor_id = expect(doctor, "GET", "auth/me")["id"]
        cashier_id = expect(cashier, "GET", "auth/me")["id"]

        patient_id = isolated_clinic["patient_id"]
        patient_path = f"patients/{patient_id}"
        patient = expect(desk, "GET", patient_path)
        reason = "Đối chiếu hồ sơ giấy của bệnh nhân mô phỏng"
        changed = mutate(desk, "PATCH", patient_path, {"full_name": "Người kiểm thử đã sửa", "reason": reason,
                                                      "expected_version": patient["version"]})
        new_patient = changed[0].json()
        change_id = verify_entry(changed, desk_id, "patient", patient_id, "UPDATE_PATIENT",
                                 before={"full_name": patient["full_name"], "version": patient["version"]},
                                 after={"full_name": new_patient["full_name"], "version": new_patient["version"]}, reason=reason)
        patient_audit = expect(desk, "GET", f"{patient_path}/history")["items"][0]
        assert (patient_audit["id"], patient_audit["target_id"], patient_audit["actor_id"]) == (change_id, patient_id, desk_id)
        assert patient_audit["correlation_id"] == changed[0].headers["X-Request-ID"]
        expect(cashier, "GET", f"{patient_path}/history", 403)

        path, visit = start_encounter(desk, doctor, isolated_clinic)
        record_path = f"{path}/medical-record"
        first = expect(doctor, "PUT", record_path, json={"expected_version": 0, "symptoms": "Thông tin chuyên môn 1"})
        edit = mutate(doctor, "PUT", record_path,
                      {"expected_version": first["version"], "symptoms": "Thông tin chuyên môn 2",
                       "diagnoses": [{"description": "Chẩn đoán giả lập", "is_primary": True}]})
        new_record = edit[0].json()
        record_audit_id = verify_entry(edit, doctor_id, "medical_record", new_record["id"], "MEDICAL_DRAFT_SAVED",
                                       before={"version": first["version"], "version_no": 1},
                                       after={"version": new_record["version"], "version_no": 1, "diagnosis_count": 1})
        date = datetime.fromisoformat(visit["checked_in_at"]).astimezone(LOCAL_TZ).date()
        query = f"audit-logs?encounter_id={visit['id']}&from={date}&to={date}&target_type=medical_record"
        path_with_filters = f"{query}&target_id={new_record['id']}&actor_id={doctor_id}"
        clinical_audit = expect(doctor, "GET", path_with_filters)["items"][0]
        assert clinical_audit["id"] == record_audit_id and clinical_audit["correlation_id"] == edit[0].headers["X-Request-ID"]
        assert expect(doctor, "GET", f"{query}&actor_id={cashier_id}")["total"] == 0
        for client in (desk, cashier):
            assert expect(client, "GET", path_with_filters)["total"] == 0
        assert "Thông tin chuyên môn" not in json.dumps(clinical_audit, ensure_ascii=False)

        amount = 30000
        payment = mutate(cashier, "POST", f"{path}/payments",
                         {"expected_version": visit["version"], "amount": amount, "method": "CASH"}, status=201)
        payment_data = payment[0].json()
        payment_id = verify_entry(payment, cashier_id, "payment", payment_data["id"], "RECORD_PAYMENT",
                                  before={"balance": 50000}, after={"balance": 20000, "amount": amount,
                                                                  "code": payment_data["code"]})
        payment_audit = f"audit-logs?encounter_id={visit['id']}&target_type=payment&target_id={payment_data['id']}"
        assert expect(cashier, "GET", payment_audit)["items"][0]["id"] == payment_id
        assert expect(doctor, "GET", payment_audit)["total"] == 0


def test_audit_tracks_adjustment_refund_correction_and_resolution(isolated_clinic):
    with signin("admin", PASSWORD) as admin:
        staff(admin, "audit-manager", ["MANAGER"])
    with (
        client_for("desk_test") as desk, client_for("doctor_test") as doctor,
        client_for("cashier_test") as cashier, client_for("audit-manager", TEST_PASSWORD) as manager,
    ):
        manager_id = expect(manager, "GET", "auth/me")["id"]
        cashier_id = expect(cashier, "GET", "auth/me")["id"]
        path, visit = start_encounter(desk, doctor, isolated_clinic)
        charge, = expect(cashier, "GET", f"{path}/charges")["items"]
        payment = ask(cashier, f"{path}/payments", visit, 201, amount=50000, method="CASH")
        issue = mutate(cashier, "POST", f"{path}/reconciliation-issues", {
            "kind": "FEE_ERROR", "charge_id": charge["id"], "reason": "Phí khám cần đối chiếu",
        }, 201)[0].json()
        issue_path = f"reconciliation-issues/{issue['id']}"
        financial = expect(cashier, "GET", f"{path}/billing")["financial"]

        adjust = mutate(manager, "POST", f"{issue_path}/adjustments", {
            "charge_id": charge["id"], "delta_amount": -20000, "reason": "Giảm phí đã ghi",
            "expected_financial_version": financial["financial_version"],
        }, 201)
        adjusted = adjust[0].json()
        verify_entry(adjust, manager_id, "charge_adjustment", adjusted["adjustment"]["id"], "APPROVE_CHARGE_ADJUSTMENT",
                     before={"charge_total": 50000, "balance": 0},
                     after={"charge_total": 30000, "balance": -20000, "delta_amount": -20000}, reason="Giảm phí đã ghi")

        refund = mutate(cashier, "POST", f"{issue_path}/refunds", {
            "payment_id": payment["id"], "amount": 20000, "method": "CASH", "reason": "Hoàn phần chênh lệch",
            "expected_financial_version": adjusted["financial"]["financial_version"],
        }, 201)
        refunded = refund[0].json()
        verify_entry(refund, cashier_id, "refund", refunded["refund"]["id"], "RECORD_REFUND",
                     before={"balance": -20000}, after={"balance": 0, "amount": 20000}, reason="Hoàn phần chênh lệch")

        correction = mutate(manager, "POST", f"{issue_path}/payment-corrections", {
            "target_type": "REFUND", "target_id": refunded["refund"]["id"], "amount": 10000,
            "reason": "Sửa số tiền hoàn ghi dư", "evidence_note": "Đã đối chiếu bản ghi tiền mặt mô phỏng",
            "expected_financial_version": refunded["financial"]["financial_version"],
        }, 201)
        corrected = correction[0].json()
        verify_entry(correction, manager_id, "payment_correction", corrected["correction"]["id"], "RECORD_PAYMENT_CORRECTION",
                     before={"balance": 0, "payment_contribution": 30000},
                     after={"balance": -10000, "payment_contribution": 40000, "delta_amount": 10000},
                     reason="Sửa số tiền hoàn ghi dư")

        refunded_remainder = mutate(cashier, "POST", f"{issue_path}/refunds", {
            "payment_id": payment["id"], "amount": 10000, "method": "CASH", "reason": "Hoàn nốt phần còn lại",
            "expected_financial_version": corrected["financial"]["financial_version"],
        }, 201)[0].json()
        resolved = mutate(manager, "POST", f"{issue_path}/resolve", {
            "expected_version": issue["version"], "resolution_note": "Đã đối chiếu chứng từ và quyết toán",
            "expected_financial_version": refunded_remainder["financial"]["financial_version"],
        })
        verify_entry(resolved, manager_id, "reconciliation", issue["id"], "RESOLVE_RECONCILIATION",
                     before={"status": "OPEN"}, after={"status": "RESOLVED"}, reason="Đã đối chiếu chứng từ và quyết toán")


def test_audit_password_state_and_technical_logs_exclude_secrets(isolated_clinic, monkeypatch):
    stream = StringIO()
    monkeypatch.setattr(request_logger, "handlers", [logging.StreamHandler(stream)])
    with client_for("admin") as admin, client_for("desk_test") as desk:
        admin_id = expect(admin, "GET", "auth/me")["id"]
        account = expect(desk, "GET", "auth/me")
        old_session = desk.cookies.get("cnpm_session")
        reset_password = "Mật khẩu tạm chỉ dành cho kiểm thử audit"
        next_password = "Mật khẩu mới chỉ dành cho kiểm thử audit"
        reason = "Xác nhận yêu cầu đặt lại mật khẩu"
        reset_path = f"admin/users/{account['id']}/reset-password"
        body = {"temporary_password": reset_password, "reason": reason, "expected_version": account["version"]}
        denied = mutate(desk, "POST", reset_path, body, status=403)
        with Session(engine()) as db:
            assert db.scalar(select(AuditLog.id).where(AuditLog.correlation_id == denied[0].headers["X-Request-ID"])) is None
        reset = mutate(admin, "POST", reset_path, body)
        reset_audit = verify_entry(reset, admin_id, "user", account["id"], "RESET_PASSWORD",
                                   before={"version": account["version"], "must_change_password": False},
                                   after={"version": account["version"] + 1, "must_change_password": True}, reason=reason)
        expect(desk, "GET", "auth/me", 401)

        with client_for("desk_test", reset_password) as temporary:
            change = mutate(temporary, "POST", "auth/change-password",
                            {"current_password": reset_password, "new_password": next_password}, status=204)
            change_audit = verify_entry(change, account["id"], "user", account["id"], "CHANGE_PASSWORD",
                                        before={"version": account["version"] + 1, "must_change_password": True},
                                        after={"version": account["version"] + 2, "must_change_password": False})
        audit_response = admin.get(f"audit-logs?target_type=user&target_id={account['id']}")
        assert audit_response.status_code == 200
        assert {reset_audit, change_audit} <= {row["id"] for row in audit_response.json()["items"]}
        events = [json.loads(line) for line in stream.getvalue().splitlines()]
        for response in (denied[0], reset[0], change[0]):
            event = next(entry for entry in events if entry["request_id"] == response.headers["X-Request-ID"])
            assert event["status"] == response.status_code and isinstance(event["latency_ms"], (int, float))
        for secret in (PASSWORD, reset_password, next_password, old_session, account["csrf_token"]):
            assert secret
            assert secret not in json.dumps(events, ensure_ascii=False)
            assert secret not in json.dumps(audit_response.json(), ensure_ascii=False)
        assert all(field not in stream.getvalue() for field in ("current_password", "temporary_password", "csrf_token", "new_password"))


def test_audit_result_approval_records_state_reason_and_actor_without_result_text(isolated_clinic):
    with (
        client_for("desk_test") as desk,
        client_for("doctor_test") as doctor,
        client_for("technician_test") as technician,
        client_for("confirm_test") as reviewer,
    ):
        reviewer_id = expect(reviewer, "GET", "auth/me")["id"]
        path, visit = start_encounter(desk, doctor, isolated_clinic)
        order = mutate(doctor, "POST", f"{path}/service-orders", {"items": [{"service_id": isolated_clinic["textual_id"]}]}, 201)
        order_data = order[0].json()
        item, = ask(doctor, f"service-orders/{order_data['id']}/submit", order_data)["items"]
        item_path = f"lab/items/{item['id']}"
        ask(technician, f"{item_path}/accept", item)
        private_text = "Kết quả lâm sàng giả lập dành riêng cho bác sĩ và CLS"
        draft = expect(technician, "PUT", f"{item_path}/result-draft", json={"text_value": private_text})
        result = f"lab/results/{draft['id']}"
        item_version = expect(technician, "GET", item_path)["version"]
        submitted = ask(technician, f"{item_path}/result-submit", draft, result_id=draft["id"], expected_item_version=item_version)
        version = expect(reviewer, "GET", item_path)["version"]
        approval = mutate(reviewer, "POST", f"{result}/confirm", {"expected_version": submitted["version"], "expected_item_version": version})
        approved = approval[0].json()
        approval_id = verify_entry(approval, reviewer_id, "result", draft["id"], "RESULT_CONFIRMED",
                                   before={"status": "DRAFT"}, after={"status": "CONFIRMED", "version": approved["version"]})
        reason = "Kết quả mô phỏng cần đối chiếu lại"
        revoke = mutate(reviewer, "POST", f"{result}/revoke", {"expected_version": approved["version"], "reason": reason})
        revoked = revoke[0].json()
        revoked_id = verify_entry(revoke, reviewer_id, "result", draft["id"], "RESULT_WITHDRAWN",
                                  before={"status": "CONFIRMED"}, after={"status": "WITHDRAWN", "version": revoked["version"]},
                                  reason=reason)
        filtered = f"audit-logs?encounter_id={visit['id']}&target_type=result&target_id={draft['id']}&actor_id={reviewer_id}"
        entries = expect(doctor, "GET", filtered)["items"]
        assert [entry["id"] for entry in entries] == [revoked_id, approval_id]
        assert private_text not in json.dumps(entries, ensure_ascii=False)
        assert expect(desk, "GET", filtered)["total"] == 0
