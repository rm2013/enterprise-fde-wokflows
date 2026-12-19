"""Standard-library HTTP server for the HITL workflow console.

Provides a JSON API plus static dashboard assets:

``GET  /api/workflows``            registered workflows and case counts
``GET  /api/cases``                dashboard rows
``GET  /api/cases/{id}``           full workflow screen payload
``POST /api/cases/{id}/actions``   RESOLVE / APPROVE / REJECT / REOPEN

Run with ``python -m hitl_console``. No third-party web framework is needed,
so the console deploys anywhere the Python standard library runs.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from hitl_console.models import (
    ActionKind,
    ActionRequest,
    CaseDetail,
    CaseStatus,
    CaseSummary,
    HitlAction,
    WorkflowRun,
    WorkflowSummary,
    WorkflowType,
)
from hitl_console.pdf import render_evidence_pdf
from hitl_console.store import CaseStore
from hitl_console.workflows import WorkflowAdapter, default_adapters

__all__ = ["create_handler", "create_server", "main"]

_STATIC_DIR = Path(__file__).parent / "static"
_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
}


_RESOLVE_LABELS = {
    "confidence": "Verify & Override Extraction",
    "pay_app_retainage": "Request Revised G702 / Override Retainage",
    "lien_waiver": "Request Missing Lien Waiver",
    "certified_panel_amps": "Provide Certified Panel Amps",
    "lease_panel_amps": "Provide Lease Panel Amps",
    "clear_height_ft": "Provide Clear Height",
    "certified_clear_height_ft": "Provide Certified Clear Height",
    "required_clear_height_ft": "Provide Required Clear Height",
}


def _resolve_label(field: str) -> str:
    if field in _RESOLVE_LABELS:
        return _RESOLVE_LABELS[field]
    if field.startswith("line:"):
        _, line_number, attribute = field.split(":", 2)
        return f"Correct G703 line {line_number} {attribute.replace('_', ' ')}"
    return f"Provide {field.replace('_', ' ')}"


def _actions_for(run: WorkflowRun, status: CaseStatus) -> list[HitlAction]:
    if status is CaseStatus.AUTO_REJECTED:
        # Deterministic hard-filter rejections are read-only: there is no
        # human decision to make on a parcel that never reached Stage 2.
        return []
    if status in (CaseStatus.OPEN, CaseStatus.NEEDS_HITL):
        actions = [
            HitlAction(
                action_id=f"resolve:{field}",
                label=_resolve_label(field),
                kind=ActionKind.RESOLVE,
                field=field,
                description=(
                    "Supply the missing or corrected value; the workflow re-runs."
                    if field != "lien_waiver"
                    else "Generate the missing waiver from the prior draw and re-run."
                ),
                requires_value=field != "lien_waiver",
            )
            for field in run.resolve_fields
        ]
        actions.append(
            HitlAction(
                action_id="approve",
                label=run.approve_label,
                kind=ActionKind.APPROVE,
                description="Accept the workflow output.",
            )
        )
        actions.append(
            HitlAction(
                action_id="reject",
                label=run.reject_label,
                kind=ActionKind.REJECT,
                description="Stop the workflow.",
            )
        )
        return actions
    return [
        HitlAction(
            action_id="reopen",
            label="Reopen",
            kind=ActionKind.REOPEN,
            description="Return the case to its recommended status.",
        )
    ]


def _detail(record: Any, adapter: WorkflowAdapter) -> CaseDetail:
    run = adapter.run(record.payload)
    return CaseDetail(case=record, run=run, actions=_actions_for(run, record.status))


def _summary(record: Any, adapter: WorkflowAdapter) -> CaseSummary:
    run = adapter.run(record.payload)
    return CaseSummary(
        case_id=record.case_id,
        workflow_type=record.workflow_type,
        title=record.title,
        status=record.status,
        decision=run.decision,
        summary=run.summary,
        summary_line=run.summary_line,
        updated_at=record.updated_at,
    )


def create_handler(
    store: CaseStore, registry: dict[WorkflowType, WorkflowAdapter]
) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "HitlConsole/0.1"

        # -- routing -----------------------------------------------------
        def do_GET(self) -> None:
            path = urlparse(self.path).path
            try:
                if path in ("/", "/index.html"):
                    self._serve_static("index.html")
                elif path in ("/app.js", "/styles.css"):
                    self._serve_static(path.lstrip("/"))
                elif path == "/api/workflows":
                    counts = Counter(record.workflow_type for record in store.list_cases())
                    self._send_json(
                        200,
                        [
                            WorkflowSummary(
                                workflow_type=workflow_type,
                                case_count=counts[workflow_type],
                            ).model_dump(mode="json")
                            for workflow_type in registry
                        ],
                    )
                elif path == "/api/cases":
                    self._send_json(
                        200,
                        [
                            _summary(record, registry[record.workflow_type]).model_dump(
                                mode="json"
                            )
                            for record in store.list_cases()
                        ],
                    )
                elif path.startswith("/api/cases/") and path.endswith(
                    "/evidence.pdf"
                ):
                    self._serve_evidence_pdf(path)
                elif path.startswith("/api/cases/"):
                    case_id = path.rstrip("/").rsplit("/", 1)[-1]
                    record = store.get(case_id)
                    if record is None:
                        self._send_json(404, {"error": f"case {case_id!r} not found"})
                        return
                    self._send_json(
                        200,
                        _detail(record, registry[record.workflow_type]).model_dump(
                            mode="json"
                        ),
                    )
                else:
                    self._send_json(404, {"error": "not found"})
            except Exception as exc:  # noqa: BLE001 - HTTP boundary must not crash
                self._send_json(500, {"error": str(exc)})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            parts = path.strip("/").split("/")
            if (
                len(parts) != 4
                or parts[0] != "api"
                or parts[1] != "cases"
                or parts[3] != "actions"
            ):
                self._send_json(404, {"error": "not found"})
                return
            case_id = parts[2]
            record = store.get(case_id)
            if record is None:
                self._send_json(404, {"error": f"case {case_id!r} not found"})
                return
            adapter = registry[record.workflow_type]
            try:
                request = ActionRequest.model_validate(self._read_json())
                payload = record.payload
                run: WorkflowRun | None = None
                event_action = request.action.value
                if request.action is ActionKind.RESOLVE:
                    if not request.field:
                        raise ValueError("field is required for RESOLVE")
                    payload = adapter.resolve(record.payload, request.field, request.value)
                    run = adapter.run(payload)
                    status = run.recommended_status
                    detail = (
                        f"{request.field} set to {request.value!r}; "
                        f"workflow re-ran as {run.decision}."
                    )
                elif request.action is ActionKind.VERIFY:
                    if not request.values:
                        raise ValueError("values are required for VERIFY")
                    for field, value in request.values.items():
                        payload = adapter.resolve(payload, field, value)
                    run = adapter.run(payload)
                    status = run.recommended_status
                    event_action = "VERIFIED_CITATION"
                    detail = (
                        f"on Page {request.page_number}"
                        if request.page_number
                        else "ground truth confirmed"
                    )
                elif request.action is ActionKind.APPROVE:
                    status = CaseStatus.APPROVED
                    detail = request.note or "Workflow output accepted."
                elif request.action is ActionKind.REJECT:
                    status = CaseStatus.REJECTED
                    detail = request.note or "Workflow output rejected."
                else:  # REOPEN
                    run = adapter.run(record.payload)
                    status = run.recommended_status
                    detail = "Case reopened at the recommended status."

                updated = store.update(
                    case_id,
                    status=status,
                    payload=(
                        payload
                        if request.action in (ActionKind.RESOLVE, ActionKind.VERIFY)
                        else None
                    ),
                    action=event_action,
                    detail=detail,
                    actor="Lead FDE",
                )
                self._send_json(
                    200, _detail(updated, adapter).model_dump(mode="json")
                )
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json(400, {"error": str(exc)})
            except Exception as exc:  # noqa: BLE001 - HTTP boundary must not crash
                self._send_json(500, {"error": str(exc)})

        # -- helpers -----------------------------------------------------
        def _read_json(self) -> Any:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            return json.loads(raw)

        def _serve_evidence_pdf(self, path: str) -> None:
            """Render one finding's source page as a PDF preview."""
            case_id = path[len("/api/cases/") : -len("/evidence.pdf")].strip("/")
            record = store.get(case_id)
            if record is None:
                self._send_json(404, {"error": f"case {case_id!r} not found"})
                return
            query = parse_qs(urlparse(self.path).query)
            rule_id = (query.get("rule") or [None])[0]
            subject = (query.get("subject") or [None])[0]
            run = registry[record.workflow_type].run(record.payload)
            finding = next(
                (
                    item
                    for item in run.findings
                    if item.rule_id == rule_id
                    and (subject is None or item.subject == subject)
                ),
                None,
            )
            if finding is None or finding.evidence is None:
                self._send_json(
                    404, {"error": "no evidence for the requested finding"}
                )
                return
            body = render_evidence_pdf(finding.evidence)
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Disposition", 'inline; filename="evidence.pdf"')
            self.end_headers()
            self.wfile.write(body)

        def _serve_static(self, name: str) -> None:
            path = _STATIC_DIR / name
            if not path.is_file():
                self._send_json(404, {"error": f"asset {name!r} not found"})
                return
            body = path.read_bytes()
            self.send_response(200)
            self.send_header(
                "Content-Type",
                _CONTENT_TYPES.get(path.suffix, "application/octet-stream"),
            )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status: int, payload: Any) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            """Silence request logging; the console prints its own banner."""

    return Handler


def create_server(
    host: str = "127.0.0.1",
    port: int = 8080,
    *,
    store: CaseStore | None = None,
    registry: dict[WorkflowType, WorkflowAdapter] | None = None,
) -> ThreadingHTTPServer:
    """Build (but do not start) the console server."""
    resolved_store = store or CaseStore.seeded()
    resolved_registry = registry or default_adapters()
    return ThreadingHTTPServer(
        (host, port), create_handler(resolved_store, resolved_registry)
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="HITL workflow console")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args(argv)

    server = create_server(args.host, args.port)
    print(f"HITL console running at http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
