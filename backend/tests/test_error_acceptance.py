from uuid import uuid4

from test_workflow import API, action, call, patient_data, receive, setup_clinic, signin


def assert_error(response, expected_status, expected_code, fields=None):
    assert response.status_code == expected_status, response.text
    body = response.json()
    assert body["code"] == expected_code
    assert body["message"]
    assert body["correlation_id"] == response.headers["X-Request-ID"]
    if fields is not None:
        assert body["field_errors"] == fields


def test_validation_errors_identify_the_field_and_how_to_correct_it(database):
    with signin("admin") as admin:
        _, room, doctor = setup_clinic(admin)
    with signin("testing-reception") as reception, signin("testing-cashier") as cashier, signin("testing-doctor") as provider:
        key = {"Idempotency-Key": uuid4().hex}
        patient = patient_data()
        incomplete = dict(patient)
        del incomplete["full_name"]
        assert_error(reception.post(f"{API}/patients", json=incomplete, headers=key), 422, "INVALID_INPUT",
                     {"full_name": "Trường này bắt buộc nhập."})
        assert_error(reception.post(f"{API}/patients", json={**patient, "dob": "15/06/2001"}, headers=key), 422,
                     "INVALID_INPUT", {"dob": "Nhập ngày theo định dạng YYYY-MM-DD."})
        assert_error(reception.post(f"{API}/patients", content="{", headers={**key, "Content-Type": "application/json"}),
                     422, "INVALID_INPUT", {"body": "Nội dung gửi lên không đúng định dạng JSON."})

        registered = call(reception, "POST", "/patients", patient, 201)
        encounter = receive(reception, room, doctor, registered, uuid4().hex)
        payment = f"{API}/encounters/{encounter['id']}/payments"
        financial = call(cashier, "GET", f"/encounters/{encounter['id']}/billing")["financial"]
        payload = {"amount": 1, "method": "CASH", "expected_financial_version": financial["financial_version"]}
        assert_error(cashier.post(payment, json={**payload, "amount": 0}, headers=key), 422, "INVALID_INPUT",
                     {"amount": "Nhập giá trị lớn hơn 0."})
        assert_error(cashier.post(payment, json={**payload, "amount": 1.5}, headers=key), 422, "INVALID_INPUT",
                     {"amount": "Nhập một số nguyên."})
        assert_error(provider.post(payment, json=payload, headers=key), 403, "FORBIDDEN")

        started = action(provider, encounter, "start", key=uuid4().hex)
        start = f"{API}/encounters/{encounter['id']}/start"
        assert_error(provider.post(start, json={"expected_version": encounter["version"]}, headers=key), 409,
                     "VERSION_CONFLICT")
        assert_error(provider.post(start, json={"expected_version": started["version"]}, headers=key), 409,
                     "INVALID_STATE")
        assert call(cashier, "GET", f"/encounters/{encounter['id']}/billing")["payments"] == []
