from uuid import uuid4

import psycopg
from test_workflow import action, call, patient_data, receive, setup_clinic, signin

from app.core import engine
from app.integrity import check_integrity


def test_integrity_detects_foreign_keys_linked_to_the_wrong_encounter(database):
    with signin("admin") as admin:
        department, room, doctor = setup_clinic(admin)
        service = call(admin, "POST", "/catalog/services", {
            "code": "QA-INTEGRITY", "name": "Dịch vụ kiểm liên kết", "department_id": department["id"],
            "kind": "LAB", "result_kind": "TEXT", "current_price": 10000,
        }, 201)
    with signin("testing-reception") as desk, signin("testing-doctor") as provider:
        patient = call(desk, "POST", "/patients", patient_data(), 201)
        other = call(desk, "POST", "/patients", {
            **patient_data(), "full_name": "Hồ sơ mô phỏng khác", "external_id": "QA-INTEGRITY-PATIENT",
        }, 201)
        visit = receive(desk, room, doctor, patient, uuid4().hex)
        unrelated = receive(desk, room, doctor, other, uuid4().hex)
        action(provider, visit, "start", key=uuid4().hex)
        service_order = call(provider, "POST", f"/encounters/{visit['id']}/service-orders", {
            "items": [{"service_id": service["id"]}],
        }, 201, uuid4().hex)
        submitted = call(provider, "POST", f"/service-orders/{service_order['id']}/submit", {
            "expected_version": service_order["version"],
        }, key=uuid4().hex)
        item_id = submitted["items"][0]["id"]
        with engine().connect() as connection:
            assert not any(check_integrity(connection).values())

        # The referenced visit exists, so an ordinary foreign key cannot catch this mismatch.
        with psycopg.connect(database) as connection:
            connection.execute("UPDATE charges SET encounter_id = %s WHERE service_item_id = %s", (unrelated["id"], item_id))
        with engine().connect() as connection:
            assert {key: count for key, count in check_integrity(connection).items() if count} == {"invalid_charge_source": 1}
