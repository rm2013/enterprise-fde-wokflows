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
from hitl_console.workflows import SiteTriageAdapter
from shared.model_router import route_tier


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
    waiver_action = next(a for a in detail["actions"] if a["field"] == "lien_waiver")
    assert waiver_action["requires_value"] is False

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


def test_no_viable_site_case_is_auto_rejected_and_read_only(console_url):
    _, detail = call(console_url, "/api/cases/site-002")
    assert detail["case"]["status"] == "AUTO_REJECTED"
    assert detail["run"]["decision"] == "NO_VIABLE_PARCELS"
    assert detail["actions"] == []


def test_site_rejection_rows_show_expected_and_observed():
    adapter = SiteTriageAdapter()
    case = next(c for c in adapter.seed_cases() if c.case_id == "site-002")
    finding = adapter.run(case.payload).findings[0]
    assert finding.expected == ">= 10.0 ac, <= 36 mo lease, <= 3.0 mi"
    assert finding.observed == "9 ac, 48 mo lease, 4.0 mi"
    assert "acreage 9 ac < 10.0 ac" in finding.message


def test_draw_financials_are_currency_formatted(console_url):
    _, detail = call(console_url, "/api/cases/draw-003")
    metrics = detail["run"]["metrics"]
    assert metrics["Contract sum"] == "$1,000,000.00"
    assert metrics["Retainage"] == "$11,500.00"
    variance = next(f for f in detail["run"]["findings"] if f["status"] == "VARIANCE")
    assert variance["expected"].startswith("$")
    assert variance["observed"].startswith("$")


def test_sidebar_summary_line_counts_checks(console_url):
    _, cases = call(console_url, "/api/cases")
    by_id = {case["case_id"]: case for case in cases}
    assert by_id["draw-003"]["summary_line"] == "12/14 checks passed • 2 variances"
    assert by_id["fac-001"]["summary_line"] == "3/4 checks passed • 1 missing data"


def test_resolve_actions_use_operational_labels(console_url):
    _, detail = call(console_url, "/api/cases/fac-003")
    labels = [a["label"] for a in detail["actions"] if a["kind"] == "RESOLVE"]
    assert labels == ["Verify & Override Extraction"]

    _, draw_detail = call(console_url, "/api/cases/draw-003")
    draw_labels = [a["label"] for a in draw_detail["actions"] if a["kind"] == "RESOLVE"]
    assert "Request Revised G702 / Override Retainage" in draw_labels


def test_facility_fixture_uses_realistic_clear_height(console_url):
    _, detail = call(console_url, "/api/cases/fac-002")
    assert detail["run"]["metrics"]["Usable clear height (ft)"] == "34"


def test_facility_evidence_has_page_level_citations(console_url):
    _, detail = call(console_url, "/api/cases/fac-003")
    evidence = detail["run"]["evidence"]
    assert {item["page_number"] for item in evidence} == {4, 6, 7, 9}
    assert all(item["source_doc_id"] == "lease-001" for item in evidence)


def test_routing_pill_reports_tier_and_model(console_url):
    _, detail = call(console_url, "/api/cases/fac-003")
    routing = detail["run"]["routing"]
    assert routing["tier"] == "STANDARD"
    assert routing["estimated_tokens"] > 0
    assert routing["model"]


def test_route_tier_boundary_matches_long_context_threshold():
    assert route_tier(99_999) == "STANDARD"
    assert route_tier(100_000) == "LONG_CONTEXT"
    assert route_tier(4_000_000) == "LONG_CONTEXT"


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
