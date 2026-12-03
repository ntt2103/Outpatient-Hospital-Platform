from contextlib import ExitStack
from uuid import uuid4

from conftest import TEST_PASSWORD
from fastapi.testclient import TestClient
from test_clinical import PASSWORD, TEST_PNG, ask, client_for, expect, review_result
from test_clinical import isolated_clinic as isolated_clinic
from test_workflow import signin, staff

from app.core import API_PREFIX
from app.main import app


def post(client, path, data, status=201):
    return expect(client, "POST", path, status, json=data, headers={"Idempotency-Key": uuid4().hex})


def create_visit(desk, ids):
    return post(desk, "encounters", {**{key: ids[key] for key in ("patient_id", "room_id", "doctor_id")},
                                     "reason": "Lượt kiểm thử phân quyền"})


def deny_read(client, path, status):
    response = client.get(path)
    assert response.status_code == status, (path, response.text)
    assert response.headers["content-type"].startswith("application/json")
    error = response.json()
    assert set(error) == {"code", "message", "field_errors", "correlation_id"}
    assert error["correlation_id"] == response.headers["X-Request-ID"]
    assert "Dữ liệu chuyên môn kiểm thử" not in response.text
    assert "attachment-scope-qa.png" not in response.text


def test_role_scope_state_and_protected_documents(isolated_clinic):
    ids = isolated_clinic
    with ExitStack() as stack:
        admin = stack.enter_context(client_for("admin"))
        with signin("admin", PASSWORD) as provisioning_admin:
            staff(provisioning_admin, "permissions-manager", ["MANAGER"])
        manager = stack.enter_context(client_for("permissions-manager", TEST_PASSWORD))
        doctor = stack.enter_context(client_for("doctor_test"))
        other_doctor = stack.enter_context(client_for("other_doctor"))
        desk = stack.enter_context(client_for("desk_test"))
        technician = stack.enter_context(client_for("technician_test"))
        reviewer = stack.enter_context(client_for("confirm_test"))
        foreign_lab = stack.enter_context(client_for("other_cls"))
        cashier = stack.enter_context(client_for("cashier_test"))
        guest = stack.enter_context(TestClient(app, base_url=f"http://testserver{API_PREFIX}/"))

        encounter = create_visit(desk, ids)
        visit = f"encounters/{encounter['id']}"
        rx_input = {"items": [{"medication_id": ids["medication_id"], "dose": "Dữ liệu chuyên môn kiểm thử",
                               "route": "Uống", "frequency": "1 lần", "duration_days": 1, "quantity": 1}]}
        post(doctor, f"{visit}/prescriptions", rx_input, 409)
        expect(doctor, "PUT", f"{visit}/medical-record", 409, json={"expected_version": 0})
        ask(desk, f"{visit}/start", encounter, 403)
        ask(other_doctor, f"{visit}/start", encounter, 404)
        encounter = ask(doctor, f"{visit}/start", encounter)
        stale = {"expected_version": 0, "symptoms": "Dữ liệu chuyên môn kiểm thử"}
        expect(manager, "PUT", f"{visit}/medical-record", 403, json=stale)
        prescription = post(doctor, f"{visit}/prescriptions", rx_input)
        prescription = ask(doctor, f"prescriptions/{prescription['id']}/confirm", prescription)
        rx_print = f"prescriptions/{prescription['id']}/print"
        assert expect(doctor, "GET", rx_print)["status"] == "CONFIRMED"

        order = post(doctor, f"{visit}/service-orders", {"items": [{"service_id": ids["textual_id"]}]})
        order = ask(doctor, f"service-orders/{order['id']}/submit", order)
        item, = order["items"]
        item_path = f"lab/items/{item['id']}"
        ask(foreign_lab, f"{item_path}/accept", item, 404)
        ask(admin, f"{item_path}/accept", item, 403)
        item = ask(technician, f"{item_path}/accept", item)
        result = expect(technician, "PUT", f"{item_path}/result-draft", json={"text_value": "Dữ liệu chuyên môn kiểm thử"})
        result_path = f"lab/results/{result['id']}"
        attached = expect(
            technician, "POST", f"{result_path}/attachments", 201,
            data={"expected_result_version": result["version"]}, files={"file": ("attachment-scope-qa.png", TEST_PNG, "image/png")},
            headers={"Idempotency-Key": uuid4().hex},
        )
        attachment = f"lab/attachments/{attached['id']}/download"
        assert technician.get(attachment).content == TEST_PNG
        deny_read(doctor, attachment, 404)
        deny_read(doctor, f"results/{result['id']}/attachments", 404)
        result["version"] = attached["result_version"]
        version = expect(technician, "GET", item_path)["version"]
        ask(technician, f"{result_path}/confirm", result, 403, expected_item_version=version)
        ask(reviewer, f"{result_path}/confirm", result, 409, expected_item_version=version)
        review_result(technician, reviewer, item_path, result)
        download = doctor.get(attachment)
        assert download.status_code == 200 and download.content == TEST_PNG
        assert "no-store" in download.headers["Cache-Control"]

        visit_data = expect(cashier, "GET", visit)
        payment_body = {"amount": 10000, "method": "CASH", "expected_version": visit_data["version"]}
        post(manager, f"{visit}/payments", payment_body, 403)
        payment = post(cashier, f"{visit}/payments", payment_body)
        receipt = f"payments/{payment['id']}/print"
        assert expect(cashier, "GET", receipt)["amount"] == 10000
        assert expect(manager, "GET", receipt)["amount"] == 10000

        for client, clinical_status, attachment_status in (
            (desk, 403, 403), (cashier, 403, 403), (admin, 403, 403), (manager, 403, 403),
            (other_doctor, 404, 404), (foreign_lab, 403, 404), (guest, 401, 401),
        ):
            for path in (f"{visit}/medical-record", f"{visit}/medical-record/versions", f"{visit}/prescriptions", rx_print):
                deny_read(client, path, clinical_status)
            for path in (attachment, f"attachments/{attached['id']}", f"results/{result['id']}/attachments"):
                deny_read(client, path, attachment_status)
        for client in (desk, admin, doctor, other_doctor, technician, reviewer, foreign_lab):
            deny_read(client, receipt, 403)
        deny_read(guest, receipt, 401)

        deny_read(admin, f"audit-logs?encounter_id={encounter['id']}", 403)
        deny_read(other_doctor, f"audit-logs?encounter_id={encounter['id']}", 404)
        deny_read(other_doctor, visit, 404)
        for client in (desk, cashier, manager):
            audit = expect(client, "GET", f"audit-logs?encounter_id={encounter['id']}")
            assert {entry["target_type"] for entry in audit["items"]}.isdisjoint({"medical_record", "prescription", "result"})

        reviewer_data = expect(reviewer, "GET", "auth/me")
        expect(admin, "PATCH", f"admin/users/{reviewer_data['id']}",
               json={"expected_version": reviewer_data["version"], "roles": ["CLS"]})
        deny_read(reviewer, attachment, 401)


def test_cannot_link_charge_to_another_encounter(isolated_clinic):
    with client_for("desk_test") as desk, client_for("cashier_test") as cashier:
        first = create_visit(desk, isolated_clinic)
        new_patient = post(desk, "patients", {"full_name": "Bệnh nhân khác", "dob": "2000-01-04", "gender": "UNKNOWN"})
        second = create_visit(desk, {**isolated_clinic, "patient_id": new_patient["id"]})
        other_charge, = expect(cashier, "GET", f"encounters/{first['id']}/charges")["items"]
        path = f"encounters/{second['id']}/reconciliation-issues"
        payload = {"kind": "FEE_ERROR", "reason": "Kiểm tra liên kết trước khi đối chiếu", "charge_id": other_charge["id"]}
        assert post(cashier, path, payload, 409)["code"] == "ISSUE_LINK"
        assert expect(cashier, "GET", path)["total"] == 0
        assert expect(cashier, "GET", f"encounters/{first['id']}/reconciliation-issues")["total"] == 0
