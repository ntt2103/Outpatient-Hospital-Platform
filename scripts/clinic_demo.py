"""Seed a local CNPM instance with synthetic records through its normal API."""

import argparse
import json
import os
import sys
from base64 import b64decode
from datetime import date, timedelta
from http.cookiejar import CookieJar
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener
from uuid import NAMESPACE_URL, uuid4, uuid5

DEMO = "CNPM-DEMO"
SCENARIOS = ("waiting", "in-exam", "waiting-cls", "clinical-done", "free-completed", "cancelled",
             "partial-payment", "lab-amendment", "rx-amendment", "lab-file")
DEMO_PNG = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aYV0AAAAASUVORK5CYII=")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Api:
    def __init__(self, base_url):
        self.base_url = base_url
        self.client = build_opener(NoRedirect, HTTPCookieProcessor(CookieJar()))
        self.csrf = None

    def call(self, method, path, body=None, *, key=None, content_type="application/json"):
        headers = {"Accept": "application/json"}
        if self.csrf:
            headers["X-CSRF-Token"] = self.csrf
        if key:
            headers["Idempotency-Key"] = uuid5(NAMESPACE_URL, f"{DEMO}:{key}").hex
        data = None
        if body is not None:
            headers["Content-Type"] = content_type
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        request = Request(self.base_url + "/api/v1" + path, data=data, headers=headers, method=method)
        try:
            with self.client.open(request, timeout=15) as result:
                return None if result.status == 204 else json.load(result)
        except HTTPError as error:
            try:
                problem = json.load(error)
                message = problem.get("message", "")
            except (ValueError, AttributeError):
                message = ""
            raise ValueError(f"{method} {path} · HTTP {error.code} · {message}") from None

    def login(self, username, password):
        session = self.call("POST", "/auth/login", {"username": username, "password": password})
        self.csrf = session["csrf_token"]
        return session

    def items(self, path):
        page = 1
        separator = "&" if "?" in path else "?"
        while True:
            data = self.call("GET", f"{path}{separator}page={page}&page_size=100")
            yield from data["items"]
            if page * 100 >= data["total"]:
                return
            page += 1

    def action(self, path, row, key=None, **values):
        return self.call("POST", path, {"expected_version": row["version"], **values}, key=key or uuid4().hex)


def demo_catalog(admin):
    catalog = admin.call("GET", "/catalog")

    def entry(collection, code, name, **values):
        existing = next((row for row in catalog[collection] if row["code"] == code), None)
        return existing or admin.call("POST", f"/catalog/{collection}", {"code": code, "name": name, **values}, key=uuid4().hex)

    departments = [entry("departments", f"DEMO-D{i}", name) for i, name in enumerate(
        ("Demo · Ngoại trú", "Demo · Xét nghiệm", "Demo · Thăm dò"), start=1,
    )]
    rooms = [entry("rooms", f"DEMO-R{i}", f"Demo · Phòng khám {i}", department_id=departments[0]["id"],
                   consultation_price=0 if i == 4 else 50000) for i in range(1, 5)]
    services = [entry("services", f"DEMO-S{i}", f"Demo · Dịch vụ {i}", department_id=departments[1 + (i % 2)]["id"],
                      kind="LAB", result_kind=("TEXT", "NUMERIC", "FILE")[(i - 1) % 3],
                      current_price=0 if i == 9 else 20000, active=i != 10) for i in range(1, 11)]
    medications = [entry("medications", f"DEMO-M{i}", f"Demo · Thuốc giả {i}", strength="Mẫu",
                         form="Mẫu", dispensing_unit="Đơn vị mẫu", active=i != 10) for i in range(1, 11)]
    return departments, rooms, services, medications


def demo_staff(admin, base_url, password, departments, rooms):
    department = [row["id"] for row in departments]
    specs = {
        "reception": (["RECEPTION"], None),
        "doctor-a": (["DOCTOR"], department[0]), "doctor-b": (["DOCTOR"], department[0]),
        "doctor-c": (["DOCTOR"], department[0]),
        "tech-a": (["CLS"], department[1]), "approver-a": (["CLS", "CLS_CONFIRM"], department[1]),
        "tech-b": (["CLS"], department[2]), "approver-b": (["CLS", "CLS_CONFIRM"], department[2]),
        "cash-a": (["CASHIER"], None), "cash-b": (["CASHIER"], None), "manager": (["MANAGER"], None),
        "locked": (["RECEPTION"], None),
    }
    existing = {row["username"]: row for row in admin.items("/users")}
    temporary = password + "-temp"
    clients = {}
    for alias, (roles, department_id) in specs.items():
        username = f"demo-{alias}"
        account = existing.get(username) or admin.call("POST", "/users", {
            "username": username, "display_name": f"Demo · {alias}", "roles": roles,
            "department_id": department_id, "temporary_password": temporary,
        }, key=uuid4().hex)
        if alias == "locked":
            if account["active"]:
                admin.call("PATCH", f"/users/{account['id']}", {"active": False, "expected_version": account["version"]})
            continue
        client = Api(base_url)
        if account["must_change_password"]:
            client.login(username, temporary)
            client.call("POST", "/auth/change-password", {"current_password": temporary, "new_password": password})
        client.login(username, password)
        clients[alias] = client

    manager = clients["manager"]
    doctors = {row["display_name"]: row for row in manager.call("GET", "/catalog")["doctors"]}
    for name, selection in (("doctor-a", rooms[:2] + rooms[3:]), ("doctor-b", rooms[1:3])):
        doctor = doctors[f"Demo · {name}"]
        expected = sorted((room["id"] for room in selection), key=int)
        if doctor["room_ids"] != expected:
            manager.call("PUT", f"/doctors/{doctor['id']}/rooms", {"room_ids": expected, "expected_version": doctor["version"]})
    return clients, doctors["Demo · doctor-a"]


def demo_patients(reception, count, prefix):
    existing = {row["full_name"]: row for row in reception.items("/patients?" + urlencode({"q": f"{prefix} BN"}))}
    output = []
    for index in range(1, count + 1):
        name = f"{prefix} BN {index:04d}"
        patient = existing.get(name)
        if not patient:
            patient = reception.call("POST", "/patients", {
                "full_name": name, "dob": (date(1970, 1, 1) + timedelta(days=13 * index)).isoformat(),
                "gender": "UNKNOWN", "external_id": None if index % 4 == 0 else f"{prefix}-{index:04d}",
                "phone": "0900000000" if index % 7 == 0 else None,
            }, key=f"{prefix}-patient-{index}")
        output.append(patient)
    return output


def receive(reception, patient, room, doctor, scenario):
    reason = f"Kịch bản mô phỏng · {scenario}"
    for visit in reception.items(f"/patients/{patient['id']}/encounters"):
        if visit.get("reason") == reason:
            return visit
    return reception.call("POST", "/encounters", {"patient_id": patient["id"], "room_id": room["id"],
                          "doctor_id": doctor["id"], "reason": reason}, key=scenario)


def confirm_clinical(doctor, path, visit, scenario):
    record = doctor.call("GET", f"{path}/medical-record")
    if not record["current"]:
        if not record["draft"] or not record["draft"]["exam_notes"]:
            record = doctor.call("PUT", f"{path}/medical-record", {
                "expected_version": record["version"], "symptoms": "Dữ liệu giả phục vụ demo",
                "exam_notes": "Nội dung khám giả lập",
                "diagnoses": [{"description": "Chẩn đoán mô phỏng", "is_primary": True}],
                "conclusion": "Hồ sơ mô phỏng đã được rà soát", "disposition": "COMPLETED",
            })
        doctor.action(f"/medical-records/{record['id']}/confirm", record)
    results = doctor.call("GET", f"{path}/medical-record")["effective_results"]
    return doctor.action(f"{path}/clinical-complete", visit, scenario + "-clinical-complete",
                         result_version_ids=[row["id"] for row in results], review_note="Rà soát dữ liệu mô phỏng")


def demo_lab(clients, path, service, scenario):
    doctor, technician, approver = (clients[role] for role in ("doctor-a", "tech-b", "approver-b"))
    rows = list(doctor.items(f"{path}/service-orders"))
    order = rows[0] if rows else doctor.call("POST", f"{path}/service-orders", {"items": [{"service_id": service["id"]}]},
                                            key=scenario + "-order")
    if order["status"] == "DRAFT":
        encounter = doctor.call("GET", path)
        order = doctor.action(f"/service-orders/{order['id']}/submit", order, scenario + "-order-submit",
                              expected_encounter_version=encounter["version"])
    if scenario == "waiting-cls":
        return
    item = order["items"][0]
    item_path = f"/service-order-items/{item['id']}"
    if item["status"] == "PENDING":
        technician.action(f"{item_path}/accept", item, scenario + "-accept")
    entry = technician.call("GET", f"{item_path}/results")
    if not entry["items"]:
        technician.action(f"{item_path}/results", entry["item"], text_value="Kết quả CLS mô phỏng")
        entry = technician.call("GET", f"{item_path}/results")
    if not entry["effective_result"]:
        draft = entry["items"][0]
        result_path = f"/results/{draft['id']}"
        if service["result_kind"] == "FILE" and not draft["attachments"]:
            boundary = "cnpm-demo-result-upload"
            payload = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"expected_version\"\r\n\r\n{draft['version']}\r\n"
                       f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"DEMO-ket-qua.png\"\r\n"
                       "Content-Type: image/png\r\n\r\n").encode() + DEMO_PNG + f"\r\n--{boundary}--\r\n".encode()
            draft = technician.call("POST", f"{result_path}/attachments", payload, key=scenario + "-upload",
                                    content_type=f"multipart/form-data; boundary={boundary}")
            entry = technician.call("GET", f"{item_path}/results")
        if entry["item"]["status"] != "AWAITING_APPROVAL":
            draft = technician.action(f"{result_path}/submit", draft, scenario + "-submit",
                                      expected_item_version=entry["item"]["version"])
        pending = approver.call("GET", item_path)
        approver.action(f"{result_path}/confirm", draft, scenario + "-confirm", expected_item_version=pending["version"])
    entry = approver.call("GET", f"{item_path}/results")
    if scenario == "lab-amendment" and len(entry["items"]) == 1:
        signed = entry["effective_result"]
        approver.action(f"/lab/results/{signed['id']}/amendments", signed, reason="Điều chỉnh kết quả mô phỏng")


def demo_prescription(doctor, path, medication):
    rows = list(doctor.items(f"{path}/prescriptions"))
    if len(rows) > 1:
        return
    rx = rows[0] if rows else doctor.call("POST", f"{path}/prescriptions", {"items": [{
        "medication_id": medication["id"], "dose": "Mẫu", "route": "Mẫu", "frequency": "Mẫu", "duration_days": 1,
        "quantity": 1, "instructions": "Dữ liệu giả dùng khi trình diễn",
    }]}, key="rx-amendment-draft")
    rx_path = f"/prescriptions/{rx['id']}"
    if rx["status"] == "DRAFT":
        rx = doctor.action(f"{rx_path}/confirm", rx)
    if rx["status"] == "CONFIRMED":
        rx = doctor.action(f"{rx_path}/handover", rx)
    if rx["status"] == "HANDED_OVER":
        doctor.action(f"{rx_path}/amendments", rx, reason="Tạo bản thay thế để trình diễn")


def demo_visits(clients, patients, rooms, doctor_row, services, medication):
    reception, doctor, cashier = (clients[role] for role in ("reception", "doctor-a", "cash-a"))
    results = {}
    for patient, scenario in zip(patients, SCENARIOS, strict=False):
        visit = receive(reception, patient, rooms[3 if scenario == "free-completed" else 0], doctor_row, scenario)
        path = f"/encounters/{visit['id']}"
        if scenario == "cancelled" and visit["status"] == "WAITING":
            reception.action(f"{path}/cancel", visit, scenario + "-cancel", reason="Hủy lượt mô phỏng")
        elif scenario not in {"waiting", "cancelled"} and visit["status"] == "WAITING":
            doctor.action(f"{path}/start", visit, scenario + "-start")
        visit = doctor.call("GET", path)
        if scenario in {"clinical-done", "free-completed"} and visit["status"] == "IN_EXAM":
            confirm_clinical(doctor, path, visit, scenario)
        if scenario in {"waiting-cls", "lab-amendment", "lab-file"} and visit["status"] in {"IN_EXAM", "WAITING_CLS"}:
            demo_lab(clients, path, services[2 if scenario == "lab-file" else 0], scenario)
        if scenario == "rx-amendment" and visit["status"] == "IN_EXAM":
            demo_prescription(doctor, path, medication)
        if scenario == "partial-payment" and visit["status"] == "IN_EXAM":
            billing = cashier.call("GET", f"{path}/billing")
            if not billing["payments"]:
                cashier.call("POST", f"{path}/payments", {
                    "amount": 20000, "method": "CASH", "expected_financial_version": billing["financial"]["financial_version"],
                }, key=scenario + "-payment")
            if not billing["reconciliation_issues"]:
                cashier.call("POST", f"{path}/reconciliation-issues", {"kind": "OTHER", "reason": "Vấn đề mô phỏng"}, key=scenario + "-issue")
        results[scenario] = doctor.call("GET", path)["status"]
    return results


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Tạo dữ liệu bệnh viện giả trên môi trường CNPM cục bộ.")
    parser.add_argument("--url", required=True, help="URL ứng dụng demo riêng, ví dụ http://127.0.0.1:18090")
    parser.add_argument("--benchmark", action="store_true", help="Chỉ tạo dữ liệu danh mục/tài khoản và 1.000 bệnh nhân benchmark")
    args = parser.parse_args()
    url = urlsplit(args.url)
    if url.scheme != "http" or url.hostname not in {"127.0.0.1", "localhost", "::1"} or not url.port or url.path not in ("", "/"):
        parser.error("Dùng địa chỉ HTTP có cổng trên máy cục bộ.")
    if url.username or url.password or url.query or url.fragment:
        parser.error("Nhập URL gốc của ứng dụng cục bộ.")
    password = os.environ.get("CLINIC_DEMO_PASSWORD", "")
    admin_password = os.environ.get("CLINIC_ADMIN_PASSWORD", "")
    if not admin_password or not 12 <= len(password) <= 120:
        parser.error("Đặt CLINIC_ADMIN_PASSWORD và CLINIC_DEMO_PASSWORD dài 12–120 ký tự.")
    base_url = args.url.rstrip("/")
    admin = Api(base_url)
    try:
        admin.login("admin", admin_password)
        departments, rooms, services, medications = demo_catalog(admin)
        clients, doctor = demo_staff(admin, base_url, password, departments, rooms)
        patients = demo_patients(clients["reception"], 1000 if args.benchmark else 30, "CNPM-BENCH" if args.benchmark else DEMO)
        print(f"Đã xác minh {len(patients)} hồ sơ bệnh nhân mô phỏng.")
        if not args.benchmark:
            for scenario, state in demo_visits(clients, patients, rooms, doctor, services, medications[0]).items():
                print(f"{scenario} · {state}")
    except (ValueError, OSError) as error:
        parser.exit(1, f"Không hoàn thành seed demo · {error}\n")


if __name__ == "__main__":
    main()
