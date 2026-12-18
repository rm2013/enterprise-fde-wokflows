"""Workflow adapters for the HITL console.

Each adapter is a small translation layer between one domain workflow and
the console's normalized :class:`~hitl_console.models.WorkflowRun`:

* ``seed_cases`` provides demo cases,
* ``run`` executes the deterministic engine over a JSON payload,
* ``resolve`` applies a human-supplied value and returns the updated payload.

Adding a workflow means writing one adapter and registering it in
:func:`default_adapters` - the server and UI need no changes.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Protocol

from draw_auditor.models import draw_schemas as draw
from draw_auditor.services.ledger_reconciler import (
    RULE_LIEN_WAIVER_CONTINUITY,
    RULE_LINE_CAP,
    RULE_RETAINAGE_RATE,
    RULE_RETAINAGE_TOTAL,
    reconcile_draw,
)
from lease_readiness.models import contracts as lease
from lease_readiness.services.rules_engine import (
    compute_ev_amps,
    resolve_clear_height_ft,
    resolve_panel_amps,
)
from lease_readiness.workflow.orchestrator import run_readiness_workflow
from site_triage.models import triage_schemas as triage
from site_triage.workflow.triage_pipeline import run_triage_pipeline

from hitl_console.models import (
    CaseEvent,
    CaseRecord,
    CaseStatus,
    FindingView,
    RfiView,
    WorkflowRun,
    WorkflowType,
)

__all__ = [
    "DrawAuditAdapter",
    "FacilityReadinessAdapter",
    "SiteTriageAdapter",
    "WorkflowAdapter",
    "default_adapters",
]


class WorkflowAdapter(Protocol):
    workflow_type: WorkflowType

    def seed_cases(self) -> list[CaseRecord]: ...

    def run(self, payload: dict[str, Any]) -> WorkflowRun: ...

    def resolve(
        self, payload: dict[str, Any], field: str, value: str | None
    ) -> dict[str, Any]: ...


def _now() -> datetime:
    return datetime.now(UTC)


def _fmt(value: Any) -> str:
    if value is None:
        return "missing"
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    return str(value)


def _case(
    case_id: str,
    workflow_type: WorkflowType,
    title: str,
    status: CaseStatus,
    payload: dict[str, Any],
    detail: str,
    now: datetime,
) -> CaseRecord:
    return CaseRecord(
        case_id=case_id,
        workflow_type=workflow_type,
        title=title,
        status=status,
        payload=payload,
        events=[CaseEvent(at=now, actor="system", action="CREATED", detail=detail)],
        created_at=now,
        updated_at=now,
    )


def _finding_view(finding: Any) -> FindingView:
    expected = getattr(finding, "expected", None)
    if expected is None:
        expected = getattr(finding, "required", None)
    observed = getattr(finding, "observed", None)
    return FindingView(
        rule_id=finding.rule_id,
        subject=getattr(finding, "subject", None),
        status=finding.status.value,
        severity=finding.severity.value,
        message=finding.message,
        expected=_fmt(expected) if expected is not None else None,
        observed=_fmt(observed) if observed is not None else None,
    )


def _rfi_view(rfi: Any) -> RfiView:
    return RfiView(
        rfi_id=rfi.rfi_id,
        rule_id=rfi.rule_id,
        subject=rfi.subject,
        question=rfi.question,
        missing_fields=list(rfi.missing_fields),
    )


# ---------------------------------------------------------------------------
# Facility lease readiness
# ---------------------------------------------------------------------------

_FACILITY_FIELD_MAP = {
    "requested_ev_chargers": "chargers",
    "lease_stated_panel_amps": "lease_panel_amps",
    "certified_panel_amps": "certified_panel_amps",
    "clear_height_ft": "clear_height_ft",
    "certified_clear_height_ft": "certified_clear_height_ft",
    "required_clear_height_ft": "required_clear_height_ft",
    "verified_extraction": "confidence",
}


def _lease_citation() -> lease.Citation:
    return lease.Citation(
        source_doc_id="lease-001",
        page_number=4,
        evidence_span="Demo lease excerpt.",
    )


def _lease_evidence(value: Any) -> lease.EvidenceField:
    return lease.EvidenceField(value=value, citation=_lease_citation())


def _facility_facts(payload: dict[str, Any]) -> lease.ExtractedLeaseFacts:
    confidence = payload.get("confidence")
    return lease.ExtractedLeaseFacts(
        lease_id=payload.get("lease_id", "lease-001"),
        requested_ev_chargers=_lease_evidence(payload.get("chargers")),
        lease_stated_panel_amps=_lease_evidence(payload.get("lease_panel_amps")),
        clear_height_ft=_lease_evidence(payload.get("clear_height_ft")),
        required_clear_height_ft=_lease_evidence(payload.get("required_clear_height_ft")),
        extraction_confidence=(
            Decimal(str(confidence)) if confidence not in (None, "") else Decimal("0.95")
        ),
        meta=lease.ExtractionMetadata(
            model="demo-seed",
            extracted_at=_now(),
            document_token_estimate=1200,
        ),
    )


def _facility_spec(payload: dict[str, Any]) -> lease.FacilitySpec:
    return lease.FacilitySpec(
        building_id=payload.get("building_id", "BLDG-7"),
        address="400 Industrial Way",
        certified_panel_amps=lease.SpecField(
            value=payload.get("certified_panel_amps"),
            source_doc_id="facility-spec-bldg-7",
        ),
        certified_clear_height_ft=lease.SpecField(
            value=payload.get("certified_clear_height_ft"),
            source_doc_id="facility-spec-bldg-7",
        ),
    )


class FacilityReadinessAdapter:
    workflow_type = WorkflowType.FACILITY_READINESS

    def seed_cases(self) -> list[CaseRecord]:
        now = _now()
        base = {
            "lease_id": "lease-001",
            "building_id": "BLDG-7",
            "chargers": 4,
            "lease_panel_amps": None,
            "certified_panel_amps": 200,
            "clear_height_ft": 10,
            "required_clear_height_ft": 8,
            "confidence": "0.95",
        }
        return [
            _case(
                "fac-001",
                self.workflow_type,
                "EV readiness - missing panel rating",
                CaseStatus.NEEDS_HITL,
                {**base, "certified_panel_amps": None},
                "Lease requests 4 EV chargers and neither the lease nor the "
                "certified record states a panel rating.",
                now,
            ),
            _case(
                "fac-002",
                self.workflow_type,
                "EV readiness - clean quote",
                CaseStatus.APPROVED,
                base,
                "4 chargers (160 A), certified 200 A panel, 10 ft clear height.",
                now,
            ),
            _case(
                "fac-003",
                self.workflow_type,
                "EV readiness - low confidence extraction",
                CaseStatus.NEEDS_HITL,
                {**base, "confidence": "0.84"},
                "Extraction confidence is below the 0.85 threshold.",
                now,
            ),
        ]

    def run(self, payload: dict[str, Any]) -> WorkflowRun:
        report = run_readiness_workflow(
            _facility_facts(payload), _facility_spec(payload), generated_at=_now()
        )
        recommended = (
            CaseStatus.APPROVED
            if report.decision is lease.ReadinessDecision.READY
            else CaseStatus.NEEDS_HITL
        )
        resolve_fields: list[str] = []
        for rfi in report.rfis:
            for missing in rfi.missing_fields:
                field = _FACILITY_FIELD_MAP.get(missing)
                if field is not None and field not in resolve_fields:
                    resolve_fields.append(field)

        ev_amps = compute_ev_amps(payload.get("chargers"))
        panel_amps = resolve_panel_amps(
            payload.get("lease_panel_amps"), payload.get("certified_panel_amps")
        )
        clear_height = resolve_clear_height_ft(
            payload.get("clear_height_ft"), payload.get("certified_clear_height_ft")
        )
        return WorkflowRun(
            decision=report.decision.value,
            summary=report.summary,
            recommended_status=recommended,
            flags=[flag.value for flag in report.flags],
            findings=[_finding_view(finding) for finding in report.findings],
            rfis=[_rfi_view(rfi) for rfi in report.rfis],
            metrics={
                "EV load (A)": _fmt(ev_amps),
                "Available panel (A)": _fmt(panel_amps),
                "Usable clear height (ft)": _fmt(
                    clear_height - lease.SAFETY_BUFFER_FT
                    if clear_height is not None
                    else None
                ),
                "Extraction confidence": _fmt(payload.get("confidence")),
            },
            resolve_fields=resolve_fields,
        )

    def resolve(
        self, payload: dict[str, Any], field: str, value: str | None
    ) -> dict[str, Any]:
        if field not in set(_FACILITY_FIELD_MAP.values()):
            raise ValueError(f"unknown facility field {field!r}")
        updated = dict(payload)
        updated[field] = None if value in (None, "") else value
        return updated


# ---------------------------------------------------------------------------
# Construction draw audit
# ---------------------------------------------------------------------------


def _draw_citation(doc_id: str) -> draw.Citation:
    return draw.Citation(
        source_doc_id=doc_id,
        page_number=1,
        evidence_span="Demo draw document excerpt.",
    )


def _draw_decimal(value: Any, default: Decimal | None = None) -> Decimal | None:
    if value in (None, ""):
        return default
    return Decimal(str(value))


def _required_draw_decimal(value: Any, label: str) -> Decimal:
    resolved = _draw_decimal(value)
    if resolved is None:
        raise ValueError(f"{label} is required")
    return resolved


def _draw_line(data: dict[str, Any]) -> draw.PayAppLine:
    return draw.PayAppLine(
        line_number=str(data["line_number"]),
        description=data.get("description") or f"Line {data['line_number']}",
        scheduled_value=_draw_decimal(data.get("scheduled_value")),
        previous_billed=_draw_decimal(data.get("previous_billed")),
        current_billed=_draw_decimal(data.get("current_billed")),
        reported_retainage=_draw_decimal(data.get("reported_retainage")),
    )


def _draw_waiver(data: dict[str, Any]) -> draw.LienWaiver:
    return draw.LienWaiver(
        doc_id=data["doc_id"],
        citation=_draw_citation(data["doc_id"]),
        vendor_id=data["vendor_id"],
        waiver_type=draw.WaiverType(data.get("waiver_type", "UNCONDITIONAL_PROGRESS")),
        through_date=date.fromisoformat(data["through_date"]),
        amount=_required_draw_decimal(
            data["amount"], f"lien waiver {data['doc_id']} amount"
        ),
        notarized=bool(data.get("notarized", False)),
    )


def _draw_package(payload: dict[str, Any]) -> draw.DrawPackage:
    contract_sum = _required_draw_decimal(
        payload.get("contract_sum", "1000000"), "contract_sum"
    )
    lines = [_draw_line(item) for item in payload.get("lines", [])]
    totals = [line.total_billed() for line in lines]
    total = (
        sum((value for value in totals if value is not None), Decimal(0))
        if lines and all(value is not None for value in totals)
        else None
    )
    line_retainages = [line.reported_retainage for line in lines]
    retainage = _draw_decimal(payload.get("pay_app_retainage"))
    if retainage is None and lines and all(value is not None for value in line_retainages):
        retainage = sum((value for value in line_retainages if value is not None), Decimal(0))
    previous = Decimal(50000)
    earned = total - retainage if total is not None and retainage is not None else None

    pay_app = draw.PayApplication(
        doc_id="payapp-03",
        citation=_draw_citation("payapp-03"),
        contract_id="C-100",
        application_number=int(payload.get("draw_number", 3)),
        period_end=date(2026, 3, 31),
        contract_sum=contract_sum,
        net_change_orders=Decimal(0),
        contract_sum_to_date=contract_sum,
        total_completed_and_stored=total,
        retainage=retainage,
        total_earned_less_retainage=earned,
        previous_certificates=previous,
        current_payment_due=earned - previous if earned is not None else None,
        balance_to_finish=contract_sum - earned if earned is not None else None,
        lines=lines,
    )
    contract = draw.MasterContract(
        doc_id="contract-01",
        citation=_draw_citation("contract-01"),
        contract_id="C-100",
        project_id="PROJ-1",
        original_contract_sum=contract_sum,
        retainage_rate=_draw_decimal(payload.get("retainage_rate"), Decimal("0.10")),
    )
    sov_lines = [
        draw.SovLine(
            line_number=line.line_number,
            description=line.description,
            scheduled_value=line.scheduled_value,
        )
        for line in lines
        if line.scheduled_value is not None
    ]
    schedule = draw.ScheduleOfValues(
        doc_id="sov-01",
        citation=_draw_citation("sov-01"),
        contract_id="C-100",
        lines=sov_lines,
    )

    prior_payload = payload.get("prior_draw")
    prior: draw.PriorDrawRecord | None = None
    if prior_payload:
        payments = [
            draw.VendorPayment(
                doc_id=item["doc_id"],
                citation=_draw_citation(item["doc_id"]),
                vendor_id=item["vendor_id"],
                amount=_required_draw_decimal(
                    item["amount"], f"prior payment {item['doc_id']} amount"
                ),
                paid_on=date.fromisoformat(item["paid_on"]),
            )
            for item in prior_payload.get("vendor_payments", [])
        ]
        prior = draw.PriorDrawRecord(
            draw_number=int(prior_payload.get("draw_number", 2)),
            period_end=date.fromisoformat(prior_payload["period_end"]),
            vendor_payments=payments,
        )

    return draw.DrawPackage(
        project_id="PROJ-1",
        draw_number=int(payload.get("draw_number", 3)),
        contract=contract,
        schedule_of_values=schedule,
        pay_application=pay_app,
        change_orders=[],
        lien_waivers=[
            _draw_waiver(item) for item in payload.get("lien_waivers", [])
        ],
        prior_draw=prior,
    )


def _draw_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "draw_number": 3,
        "contract_sum": "1000000",
        "retainage_rate": "0.10",
        "lines": [
            {
                "line_number": "01-100",
                "description": "Concrete",
                "scheduled_value": "100000",
                "previous_billed": "80000",
                "current_billed": "15000",
                "reported_retainage": "9500",
            },
            {
                "line_number": "02-200",
                "description": "Electrical",
                "scheduled_value": "50000",
                "previous_billed": "10000",
                "current_billed": "5000",
                "reported_retainage": "1500",
            },
        ],
        "prior_draw": {
            "draw_number": 2,
            "period_end": "2026-02-28",
            "vendor_payments": [
                {
                    "doc_id": "prior-payment-01",
                    "vendor_id": "SUB-1",
                    "amount": "20000",
                    "paid_on": "2026-02-28",
                }
            ],
        },
        "lien_waivers": [
            {
                "doc_id": "waiver-01",
                "vendor_id": "SUB-1",
                "waiver_type": "UNCONDITIONAL_PROGRESS",
                "through_date": "2026-02-28",
                "amount": "20000",
                "notarized": True,
            }
        ],
    }
    payload.update(overrides)
    return payload


class DrawAuditAdapter:
    workflow_type = WorkflowType.DRAW_AUDIT

    def seed_cases(self) -> list[CaseRecord]:
        now = _now()
        overbilled = _draw_payload()
        overbilled["lines"][0]["current_billed"] = "30000"
        retainage_mismatch = _draw_payload(pay_app_retainage="11500")
        return [
            _case(
                "draw-001",
                self.workflow_type,
                "Draw 3 - missing prior lien waiver",
                CaseStatus.NEEDS_HITL,
                _draw_payload(lien_waivers=[]),
                "SUB-1 was paid in Draw 2 but Draw 3 holds no unconditional waiver.",
                now,
            ),
            _case(
                "draw-002",
                self.workflow_type,
                "Draw 3 - overbilling on line 01-100",
                CaseStatus.NEEDS_HITL,
                overbilled,
                "Line 01-100 bills 110,000 against a 100,000 scheduled value.",
                now,
            ),
            _case(
                "draw-003",
                self.workflow_type,
                "Draw 3 - retainage mismatch",
                CaseStatus.NEEDS_HITL,
                retainage_mismatch,
                "G702 retainage 11,500 does not match the 10% contract rate (11,000).",
                now,
            ),
        ]

    def run(self, payload: dict[str, Any]) -> WorkflowRun:
        report = reconcile_draw(_draw_package(payload), generated_at=_now())
        recommended = (
            CaseStatus.APPROVED
            if report.decision is draw.DrawDecision.APPROVED
            else CaseStatus.NEEDS_HITL
        )
        resolve_fields: list[str] = []

        def add(field: str) -> None:
            if field not in resolve_fields:
                resolve_fields.append(field)

        for finding in report.findings:
            actionable = finding.status.value in ("VARIANCE", "MISSING_DATA")
            if not actionable:
                continue
            if finding.rule_id == RULE_LIEN_WAIVER_CONTINUITY:
                add("lien_waiver")
            elif finding.rule_id in (RULE_RETAINAGE_RATE, RULE_RETAINAGE_TOTAL):
                add("pay_app_retainage")
            elif finding.rule_id == RULE_LINE_CAP and finding.subject:
                add(f"line:{finding.subject}:current_billed")

        pay = _draw_package(payload).pay_application
        return WorkflowRun(
            decision=report.decision.value,
            summary=report.summary,
            recommended_status=recommended,
            findings=[_finding_view(finding) for finding in report.findings],
            rfis=[_rfi_view(rfi) for rfi in report.rfis],
            metrics={
                "Contract sum": _fmt(pay.contract_sum),
                "Total billed": _fmt(pay.total_completed_and_stored),
                "Retainage": _fmt(pay.retainage),
                "Current payment due": _fmt(pay.current_payment_due),
            },
            resolve_fields=resolve_fields,
        )

    def resolve(
        self, payload: dict[str, Any], field: str, value: str | None
    ) -> dict[str, Any]:
        updated = deepcopy(payload)
        if field == "lien_waiver":
            prior = updated.get("prior_draw")
            if not prior or not prior.get("vendor_payments"):
                raise ValueError("no prior draw payments to release")
            payments = prior["vendor_payments"]
            vendor = payments[0]["vendor_id"]
            amount = sum((Decimal(str(item["amount"])) for item in payments), Decimal(0))
            waivers = updated.setdefault("lien_waivers", [])
            waivers.append(
                {
                    "doc_id": f"waiver-hitl-{len(waivers) + 1:02d}",
                    "vendor_id": vendor,
                    "waiver_type": "UNCONDITIONAL_PROGRESS",
                    "through_date": prior["period_end"],
                    "amount": str(amount),
                    "notarized": True,
                }
            )
        elif field == "pay_app_retainage":
            updated["pay_app_retainage"] = value
        elif field.startswith("line:"):
            _, line_number, attribute = field.split(":", 2)
            for line in updated.get("lines", []):
                if str(line["line_number"]) == line_number:
                    line[attribute] = value
                    break
            else:
                raise ValueError(f"unknown G703 line {line_number!r}")
        else:
            raise ValueError(f"unknown draw field {field!r}")
        return updated


# ---------------------------------------------------------------------------
# Site grid triage
# ---------------------------------------------------------------------------


def _parcel_input(data: dict[str, Any]) -> triage.ParcelInput:
    return triage.ParcelInput(
        parcel_id=data["parcel_id"],
        acreage=data["acreage"],
        lease_expiration_months=int(data["lease_expiration_months"]),
        distance_to_substation_miles=data["distance_to_substation_miles"],
        estimated_interconnection_months=int(data["estimated_interconnection_months"]),
        water_status=triage.WaterStatus(data.get("water_status", "ADEQUATE")),
        requested_it_load_mw=data.get("requested_it_load_mw"),
        available_substation_capacity_mw=data.get("available_substation_capacity_mw"),
    )


class SiteTriageAdapter:
    workflow_type = WorkflowType.SITE_TRIAGE

    def seed_cases(self) -> list[CaseRecord]:
        now = _now()
        mixed = [
            {
                "parcel_id": "P-1",
                "acreage": "25",
                "lease_expiration_months": 12,
                "distance_to_substation_miles": "1.5",
                "estimated_interconnection_months": 25,
                "water_status": "MORATORIUM",
                "requested_it_load_mw": "40",
                "available_substation_capacity_mw": "25",
            },
            {
                "parcel_id": "P-2",
                "acreage": "12",
                "lease_expiration_months": 12,
                "distance_to_substation_miles": "2.0",
                "estimated_interconnection_months": 12,
                "water_status": "ADEQUATE",
                "requested_it_load_mw": "20",
                "available_substation_capacity_mw": "60",
            },
            {
                "parcel_id": "P-3",
                "acreage": "9",
                "lease_expiration_months": 12,
                "distance_to_substation_miles": "1.0",
                "estimated_interconnection_months": 12,
                "water_status": "ADEQUATE",
                "requested_it_load_mw": "20",
                "available_substation_capacity_mw": "60",
            },
        ]
        all_rejected = [
            {
                "parcel_id": "P-4",
                "acreage": "9",
                "lease_expiration_months": 48,
                "distance_to_substation_miles": "4.0",
                "estimated_interconnection_months": 12,
                "water_status": "ADEQUATE",
                "requested_it_load_mw": "20",
                "available_substation_capacity_mw": "60",
            }
        ]
        return [
            _case(
                "site-001",
                self.workflow_type,
                "Parcel shortlist - mixed batch",
                CaseStatus.APPROVED,
                {"parcels": mixed},
                "Two parcels pass the DuckDB hard filter; one is too small.",
                now,
            ),
            _case(
                "site-002",
                self.workflow_type,
                "Parcel shortlist - nothing viable",
                CaseStatus.NEEDS_HITL,
                {"parcels": all_rejected},
                "Every candidate fails acreage, lease-term or distance limits.",
                now,
            ),
        ]

    def run(self, payload: dict[str, Any]) -> WorkflowRun:
        parcels = [_parcel_input(item) for item in payload.get("parcels", [])]
        report = run_triage_pipeline(parcels, generated_at=_now())
        counts = report.counts_by_classification
        decision = "SHORTLIST_READY" if report.passed_hard_filters else "NO_VIABLE_PARCELS"
        recommended = (
            CaseStatus.APPROVED
            if report.passed_hard_filters
            else CaseStatus.NEEDS_HITL
        )
        flags = sorted(
            {flag.value for assessment in report.assessments for flag in assessment.flags}
        )
        return WorkflowRun(
            decision=decision,
            summary=(
                f"{report.total_parcels} parcel(s), {report.passed_hard_filters} passed "
                "the DuckDB hard filter."
            ),
            recommended_status=recommended,
            flags=flags,
            findings=[
                FindingView(
                    rule_id="PARCEL-CLASSIFICATION",
                    subject=assessment.parcel_id,
                    status=assessment.classification.value,
                    severity="INFO" if assessment.passed_hard_filters else "WARNING",
                    message=assessment.reason,
                    observed=(
                        f"microgrid {_fmt(assessment.microgrid_bridge_mw)} MW"
                        if assessment.microgrid_bridge_mw
                        else None
                    ),
                )
                for assessment in report.assessments
            ],
            metrics={
                "Parcels": str(report.total_parcels),
                "Passed hard filter": str(report.passed_hard_filters),
                "Turnkey DC": str(counts[triage.SiteClassification.TURNKEY_DC]),
                "Powered shell": str(counts[triage.SiteClassification.POWERED_SHELL]),
                "Infill hub": str(
                    counts[triage.SiteClassification.INFILL_FULFILLMENT_HUB]
                ),
                "Rejected": str(counts[triage.SiteClassification.REJECT]),
            },
        )

    def resolve(
        self, payload: dict[str, Any], field: str, value: str | None
    ) -> dict[str, Any]:
        raise ValueError("site triage has no resolvable fields; approve or reject the shortlist")


def default_adapters() -> dict[WorkflowType, WorkflowAdapter]:
    """Registry of every workflow the console can serve."""
    adapters: list[WorkflowAdapter] = [
        FacilityReadinessAdapter(),
        DrawAuditAdapter(),
        SiteTriageAdapter(),
    ]
    return {adapter.workflow_type: adapter for adapter in adapters}
