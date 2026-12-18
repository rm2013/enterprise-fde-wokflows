"""End-to-end tests for the HITL console HTTP API."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from typing import Any

import pytest
from hitl_console.server import create_server
from hitl_console.store import CaseStore


@pytest.fixture()
def console_url():
    server = create_server("127.0.0.1", 0, store=CaseStore.seeded())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def call(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
) -> tuple[int, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data else {}
    request = urllib.request.Request(
        base_url + path, data=data, method=method, headers=headers
    )
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def test_dashboard_assets_are_served(console_url):
    with urllib.request.urlopen(console_url + "/") as response:
        html = response.read().decode("utf-8")
        assert response.status == 200
    assert "HITL Workflow Console" in html
    with urllib.request.urlopen(console_url + "/app.js") as response:
        assert response.status == 200


def test_workflow_registry_endpoint(console_url):
    status, workflows = call(console_url, "/api/workflows")
    assert status == 200
    assert {workflow["workflow_type"] for workflow in workflows} == {
        "FACILITY_READINESS",
        "DRAW_AUDIT",
        "SITE_TRIAGE",
    }


def test_case_list_covers_all_three_workflows(console_url):
    status, cases = call(console_url, "/api/cases")
    assert status == 200
    assert len(cases) == 8
    assert {case["workflow_type"] for case in cases} == {
        "FACILITY_READINESS",
        "DRAW_AUDIT",
        "SITE_TRIAGE",
    }


def test_facility_missing_panel_resolution_flips_to_approved(console_url):
    status, detail = call(console_url, "/api/cases/fac-001")
    assert status == 200
    assert detail["case"]["status"] == "NEEDS_HITL"
    assert detail["run"]["decision"] == "NEEDS_FIELD_RFI"
    fields = [
        action["field"] for action in detail["actions"] if action["kind"] == "RESOLVE"
    ]
    assert "certified_panel_amps" in fields

    status, updated = call(
        console_url,
        "/api/cases/fac-001/actions",
        method="POST",
        body={
            "action": "RESOLVE",
            "field": "certified_panel_amps",
            "value": "250",
        },
    )
    assert status == 200
    assert updated["case"]["status"] == "APPROVED"
    assert updated["run"]["decision"] == "READY"


def test_draw_missing_prior_waiver_resolution_flips_to_approved(console_url):
    status, detail = call(console_url, "/api/cases/draw-001")
    assert status == 200
    assert detail["run"]["decision"] == "HOLD_FOR_RFI"
    assert "lien_waiver" in detail["run"]["resolve_fields"]

    status, updated = call(
        console_url,
        "/api/cases/draw-001/actions",
        method="POST",
        body={"action": "RESOLVE", "field": "lien_waiver"},
    )
    assert status == 200
    assert updated["case"]["status"] == "APPROVED"
    assert updated["run"]["decision"] == "APPROVED"


def test_overbilling_case_offers_line_fix(console_url):
    _, detail = call(console_url, "/api/cases/draw-002")
    assert detail["run"]["decision"] == "REJECTED"
    assert "line:01-100:current_billed" in detail["run"]["resolve_fields"]

    status, updated = call(
        console_url,
        "/api/cases/draw-002/actions",
        method="POST",
        body={
            "action": "RESOLVE",
            "field": "line:01-100:current_billed",
            "value": "15000",
        },
    )
    assert status == 200
    assert updated["case"]["status"] == "APPROVED"


def test_retainage_mismatch_offers_pay_app_fix(console_url):
    _, detail = call(console_url, "/api/cases/draw-003")
    assert "pay_app_retainage" in detail["run"]["resolve_fields"]

    status, updated = call(
        console_url,
        "/api/cases/draw-003/actions",
        method="POST",
        body={"action": "RESOLVE", "field": "pay_app_retainage", "value": "11000"},
    )
    assert status == 200
    assert updated["case"]["status"] == "APPROVED"


def test_human_reject_is_recorded(console_url):
    status, updated = call(
        console_url,
        "/api/cases/fac-002/actions",
        method="POST",
        body={"action": "REJECT", "note": "Panel derating not acceptable"},
    )
    assert status == 200
    assert updated["case"]["status"] == "REJECTED"
    assert updated["case"]["events"][-1]["action"] == "REJECT"
    assert "derating" in updated["case"]["events"][-1]["detail"]


def test_site_triage_case_exposes_funnel_metrics(console_url):
    _, detail = call(console_url, "/api/cases/site-001")
    assert detail["run"]["metrics"]["Parcels"] == "3"
    assert detail["run"]["metrics"]["Passed hard filter"] == "2"


def test_unknown_case_returns_404(console_url):
    status, body = call(console_url, "/api/cases/does-not-exist")
    assert status == 404
    assert "error" in body


def test_unknown_resolution_field_returns_400(console_url):
    status, body = call(
        console_url,
        "/api/cases/fac-001/actions",
        method="POST",
        body={"action": "RESOLVE", "field": "nonsense", "value": "1"},
    )
    assert status == 400
    assert "error" in body
