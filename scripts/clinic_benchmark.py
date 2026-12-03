"""Measure local API round trips with the dedicated synthetic fixture."""

import argparse
import json
import math
import os
import platform
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from time import perf_counter
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from clinic_demo import Api


def login(url, password, role):
    api = Api(url)
    api.login(f"demo-{role}", password)
    return api


def checked(condition, message):
    if not condition:
        raise ValueError(message)


def background(api, task, encounter_id, stop):
    while not stop.is_set():
        if task == "queue":
            api.call("GET", "/encounters?on_date=2025-06-03")
        elif task == "patient":
            api.call("GET", "/patients?q=CNPM-BENCH")
        elif task == "billing":
            api.call("GET", f"/encounters/{encounter_id}/billing")
        else:
            path = f"/encounters/{encounter_id}/medical-record"
            record = api.call("GET", path)
            api.call("PUT", path, {"expected_version": record["version"], "symptoms": "Benchmark background draft"})
        stop.wait(0.15)


def timed(callback):
    start = perf_counter()
    result = callback()
    return (perf_counter() - start) * 1000, result


def sample_stats(samples, limit, criterion="all"):
    measures = sorted(samples)
    percentile = measures[math.ceil(0.95 * len(measures)) - 1]
    return {
        "count": len(samples), "nearest_rank_p95_ms": round(percentile, 2), "max_ms": round(measures[-1], 2),
        "threshold_ms": limit, "threshold_met": (percentile if criterion == "p95" else measures[-1]) <= limit,
        "samples_ms": [round(value, 2) for value in samples],
    }


def run(url, password):
    reception, doctor, cashier = (login(url, password, role) for role in ("reception", "doctor-a", "cash-a"))
    patients = sorted(reception.items("/patients?q=CNPM-BENCH"), key=lambda row: row["full_name"])
    checked(len(patients) == 1000, "Expected 1,000 benchmark patients in the dedicated project")
    catalog = reception.call("GET", "/catalog")
    room = next(row for row in catalog["rooms"] if row["code"] == "DEMO-R4")
    provider = next(row for row in catalog["doctors"] if row["display_name"] == "Demo · doctor-a")
    remaining = {row["patient"]["id"] for row in reception.items(f"/encounters?room_id={room['id']}")}
    intake_patients = [row for row in patients if row["id"] not in remaining][:55]
    checked(len(intake_patients) == 55, "Need 55 unused benchmark patients for intake samples")

    finance_visits = []
    draft_visits = []
    for patient in patients[:35]:
        visits = list(reception.items(f"/patients/{patient['id']}/encounters"))
        slot_one = next(row for row in visits if row["code"].endswith("-1") and row["code"].startswith("BENCH-"))
        slot_three = next(row for row in visits if row["code"].endswith("-3") and row["code"].startswith("BENCH-"))
        finance_visits.append(slot_one["id"])
        draft_visits.append(slot_three["id"])

    workers = []
    for task, username, visits in (("queue", "reception", draft_visits), ("patient", "reception", draft_visits),
                                  ("billing", "cash-a", finance_visits), ("draft", "doctor-b", draft_visits)):
        workers.extend((login(url, password, username), task, visit) for visit in visits[:5])

    query_samples, intake_samples, draft_samples, finance_samples = [], [], [], []
    run_label = uuid4().hex
    stop = Event()
    with ThreadPoolExecutor(max_workers=20) as pool:
        jobs = [pool.submit(background, *worker, stop) for worker in workers]
        try:
            for index, patient in enumerate(patients[:35]):
                path = "/patients?" + urlencode({"q": patient["full_name"]})
                latency, data = timed(lambda: reception.call("GET", path))
                checked(data["total"] == 1 and data["items"][0]["id"] == patient["id"], "Patient search returned a different patient")
                if index >= 5:
                    query_samples.append(latency)

            created = []
            for index, patient in enumerate(intake_patients):
                payload = {"patient_id": patient["id"], "room_id": room["id"], "doctor_id": provider["id"],
                           "reason": f"Benchmark sample {run_label}-{index}"}
                latency, visit = timed(lambda: reception.call("POST", "/encounters", payload, key=f"{run_label}-{index}"))
                checked(visit["patient"]["id"] == patient["id"] and visit["status"] == "WAITING", "Intake created the wrong visit")
                created.append(visit)
                if index >= 5:
                    intake_samples.append(latency)
            checked(len({row["code"] for row in created}) == 55, "Duplicate intake codes")
            checked(len({(row["queue_date"], row["queue_no"]) for row in created}) == 55, "Duplicate queue numbers")

            for index, visit in enumerate(created[:25]):
                path = f"/encounters/{visit['id']}"
                doctor.action(f"{path}/start", visit, f"{run_label}-{index}-start")
                record = doctor.call("GET", f"{path}/medical-record")
                content = f"Benchmark sample draft {index}"
                latency, saved = timed(lambda: doctor.call("PUT", f"{path}/medical-record", {
                    "expected_version": record["version"], "symptoms": content,
                }))
                current = doctor.call("GET", f"{path}/medical-record")
                checked(current["draft"]["symptoms"] == content and current["version"] == saved["version"], "Draft read-back failed")
                if index >= 5:
                    draft_samples.append(latency)

            for index, encounter_id in enumerate(finance_visits[-5:] + finance_visits[:30]):
                latency, ledger = timed(lambda: cashier.call("GET", f"/encounters/{encounter_id}/billing"))
                summary = ledger["financial"]
                if index >= 5:
                    checked((summary["billed_total"], summary["net_paid"], summary["balance"]) == (61000, 61000, 0),
                            "Complex benchmark ledger does not match the fixture totals")
                    checked(len(ledger["refunds"]) == len(ledger["payment_corrections"]) == 1, "Missing benchmark refund or correction")
                    finance_samples.append(latency)
        finally:
            stop.set()
        for job in jobs:
            job.result()

    return {
        "NFR-CH-01": sample_stats(query_samples, 2000, "p95"),
        "NFR-CH-02": sample_stats(intake_samples, 3000),
        "NFR-CH-03": sample_stats(draft_samples, 3000),
        "NFR-CH-04": sample_stats(finance_samples, 2000),
    }


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Đo HTTP trên project benchmark với dữ liệu giả.")
    parser.add_argument("--url", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--environment", default="", help="Thông tin CPU, RAM và bản triển khai dùng khi đo")
    args = parser.parse_args()
    url = urlsplit(args.url)
    if (url.scheme != "http" or url.hostname not in {"127.0.0.1", "localhost", "::1"} or not url.port
        or url.username or url.password or url.query or url.fragment or url.path not in ("", "/")):
        parser.error("Chọn URL gốc cục bộ của project benchmark.")
    password = os.environ.get("CLINIC_DEMO_PASSWORD")
    if not password:
        parser.error("Cần đặt CLINIC_DEMO_PASSWORD theo tài khoản benchmark.")
    report = {
        "measured_at_utc": datetime.now(timezone.utc).isoformat(), "client_os": platform.platform(),
        "host_logical_cpus": os.cpu_count(), "background_sessions": 20, "warmup_per_case": 5,
        "environment": args.environment,
        "measures": run(args.url.rstrip("/"), password),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("Đã ghi kết quả benchmark HTTP.")


if __name__ == "__main__":
    main()
