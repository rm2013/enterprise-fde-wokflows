"""Guardrail tests for the construction draw schemas, binder and reconciliation.

Covers the required scenarios - missing prior lien waivers, overbilling caps,
retainage mismatches and a clean ERP approval - plus binder XML packing,
long-context routing and the audit graph's approval gate.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from xml.etree import ElementTree

import pytest
from draw_auditor.ingest.binder_assembler import assemble_binder, render_binder_xml
from draw_auditor.models.draw_schemas import (
    ChangeOrder,
    ChangeOrderStatus,
    Citation,
    DrawDecision,
    DrawDocType,
    DrawDocument,
    DrawPackage,
    LienWaiver,
    MasterContract,
    PayApplication,
    PayAppLine,
    PriorDrawRecord,
    ReconciliationStatus,
    ScheduleOfValues,
    SovLine,
    VendorPayment,
    WaiverType,
)
from draw_auditor.services.ledger_reconciler import (
    RULE_LIEN_WAIVER_CONTINUITY,
    RULE_LINE_CAP,
    RULE_RETAINAGE_RATE,
    RULE_RETAINAGE_TOTAL,
    check_line_caps,
    check_retainage,
    reconcile_draw,
)
from draw_auditor.workflow.draw_audit_graph import (
    ApprovalAction,
    AuditStage,
    run_draw_audit,
)
from pydantic import ValidationError

PERIOD_END = date(2026, 3, 31)
PRIOR_PERIOD_END = date(2026, 2, 28)
GENERATED_AT = datetime(2026, 3, 31, 18, 0, tzinfo=UTC)
_UNSET = object()


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def D(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def cents(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def citation(doc_id: str, page: int = 1, span: str = "Verbatim source text.") -> Citation:
    return Citation(source_doc_id=doc_id, page_number=page, evidence_span=span)


def make_contract(
    *,
    doc_id: str = "contract-01",
    contract_id: str = "C-100",
    original: Any = "1000000",
    rate: Any = "0.10",
) -> MasterContract:
    return MasterContract(
        doc_id=doc_id,
        citation=citation(doc_id),
        contract_id=contract_id,
        project_id="PROJ-1",
        original_contract_sum=D(original),
        retainage_rate=D(rate),
    )


def make_sov_line(
    line_number: str = "01-100", *, description: str = "Concrete", scheduled: Any = "100000"
) -> SovLine:
    return SovLine(line_number=line_number, description=description, scheduled_value=D(scheduled))


def make_sov(
    lines: list[SovLine] | None = None,
    *,
    doc_id: str = "sov-01",
    contract_id: str = "C-100",
) -> ScheduleOfValues:
    return ScheduleOfValues(
        doc_id=doc_id,
        citation=citation(doc_id),
        contract_id=contract_id,
        lines=(
            [
                make_sov_line("01-100", scheduled="100000"),
                make_sov_line("02-200", description="Electrical", scheduled="50000"),
            ]
            if lines is None
            else lines
        ),
    )


def make_line(
    line_number: str = "01-100",
    *,
    scheduled: Any = "100000",
    previous: Any = "80000",
    current: Any = "15000",
    retainage: Any = _UNSET,
    rate: Any = "0.10",
) -> PayAppLine:
    total = None
    if D(previous) is not None and D(current) is not None:
        total = D(previous) + D(current)
    rate_d = D(rate)
    if retainage is _UNSET:
        retainage_value = cents(total * rate_d) if total is not None and rate_d is not None else None
    else:
        retainage_value = D(retainage)
    return PayAppLine(
        line_number=line_number,
        description=f"Line {line_number}",
        scheduled_value=D(scheduled),
        previous_billed=D(previous),
        current_billed=D(current),
        reported_retainage=retainage_value,
    )


def default_lines() -> list[PayAppLine]:
    return [
        make_line(),
        make_line("02-200", scheduled="50000", previous="10000", current="5000"),
    ]


def make_pay_app(
    lines: list[PayAppLine] | None = None, *, doc_id: str = "payapp-03", **overrides: Any
) -> PayApplication:
    lines = default_lines() if lines is None else lines
    totals = [line.total_billed() for line in lines]
    retainages = [line.reported_retainage for line in lines]
    total = (
        sum((value for value in totals if value is not None), Decimal(0))
        if lines and all(value is not None for value in totals)
        else None
    )
    retained = (
        sum((value for value in retainages if value is not None), Decimal(0))
        if lines and all(value is not None for value in retainages)
        else None
    )
    earned = total - retained if total is not None and retained is not None else None
    previous = Decimal(50000)
    values: dict[str, Any] = {
        "doc_id": doc_id,
        "citation": citation(doc_id),
        "contract_id": "C-100",
        "application_number": 3,
        "period_end": PERIOD_END,
        "contract_sum": Decimal(1000000),
        "net_change_orders": Decimal(0),
        "contract_sum_to_date": Decimal(1000000),
        "total_completed_and_stored": total,
        "retainage": retained,
        "total_earned_less_retainage": earned,
        "previous_certificates": previous,
        "current_payment_due": earned - previous if earned is not None else None,
        "balance_to_finish": Decimal(1000000) - earned if earned is not None else None,
        "lines": lines,
    }
    values.update(overrides)
    return PayApplication(**values)


def make_co(
    *,
    doc_id: str = "co-01",
    number: str = "CO-1",
    amount: Any = "5000",
    status: ChangeOrderStatus = ChangeOrderStatus.APPROVED,
    line_number: str | None = None,
) -> ChangeOrder:
    return ChangeOrder(
        doc_id=doc_id,
        citation=citation(doc_id),
        change_order_number=number,
        description="Change order",
        amount=D(amount),
        status=status,
        approved_on=date(2026, 3, 1) if status is ChangeOrderStatus.APPROVED else None,
        sov_line_number=line_number,
    )


def make_waiver(
    *,
    doc_id: str = "waiver-01",
    vendor: str = "SUB-1",
    amount: Any = "20000",
    through: date = PRIOR_PERIOD_END,
    waiver_type: WaiverType = WaiverType.UNCONDITIONAL_PROGRESS,
    notarized: bool = True,
) -> LienWaiver:
    return LienWaiver(
        doc_id=doc_id,
        citation=citation(doc_id),
        vendor_id=vendor,
        waiver_type=waiver_type,
        through_date=through,
        amount=D(amount),
        notarized=notarized,
    )


def make_prior_payment(
    *,
    doc_id: str = "prior-payment-01",
    vendor: str = "SUB-1",
    amount: Any = "20000",
    paid_on: date = PRIOR_PERIOD_END,
) -> VendorPayment:
    return VendorPayment(
        doc_id=doc_id,
        citation=citation(doc_id),
        vendor_id=vendor,
        amount=D(amount),
        paid_on=paid_on,
    )


def make_prior_draw(
    *, draw_number: int = 2, payments: list[VendorPayment] | None = None
) -> PriorDrawRecord:
    return PriorDrawRecord(
        draw_number=draw_number,
        period_end=PRIOR_PERIOD_END,
        vendor_payments=[make_prior_payment()] if payments is None else payments,
    )


def make_package(
    *,
    contract: MasterContract | None = None,
    sov: ScheduleOfValues | None = None,
    pay_app: PayApplication | None = None,
    change_orders: list[ChangeOrder] | None = None,
    lien_waivers: list[LienWaiver] | None = None,
    prior_draw: PriorDrawRecord | None = None,
) -> DrawPackage:
    return DrawPackage(
        project_id="PROJ-1",
        draw_number=3,
        contract=make_contract() if contract is None else contract,
        schedule_of_values=make_sov() if sov is None else sov,
        pay_application=make_pay_app() if pay_app is None else pay_app,
        change_orders=[] if change_orders is None else change_orders,
        lien_waivers=[] if lien_waivers is None else lien_waivers,
        prior_draw=prior_draw,
    )


def only(findings: Any, rule_id: str, subject: str | None = None):
    matches = [
        finding
        for finding in findings
        if finding.rule_id == rule_id and (subject is None or finding.subject == subject)
    ]
    assert len(matches) == 1, f"expected exactly one {rule_id} finding, got {matches}"
    return matches[0]


# ---------------------------------------------------------------------------
# Clean approval
# ---------------------------------------------------------------------------


def test_clean_erp_draw_is_approved():
    report = reconcile_draw(make_package(), generated_at=GENERATED_AT)
    assert report.decision is DrawDecision.APPROVED
    assert report.rfis == []
    assert "matched" in report.summary
    assert report.project_id == "PROJ-1"
    assert report.application_number == 3
    # A clean draw with no prior draw has no continuity requirement.
    assert only(report.findings, RULE_LIEN_WAIVER_CONTINUITY).status is (
        ReconciliationStatus.NOT_APPLICABLE
    )


# ---------------------------------------------------------------------------
# Cross-draw lien waiver continuity
# ---------------------------------------------------------------------------


def test_missing_prior_lien_waiver_blocks_approval():
    report = reconcile_draw(
        make_package(prior_draw=make_prior_draw()), generated_at=GENERATED_AT
    )
    assert report.decision is DrawDecision.HOLD_FOR_RFI
    finding = only(report.findings, RULE_LIEN_WAIVER_CONTINUITY, "SUB-1")
    assert finding.status is ReconciliationStatus.MISSING_DATA
    assert finding.expected is None and finding.observed is None
    assert any(rfi.rule_id == RULE_LIEN_WAIVER_CONTINUITY for rfi in report.rfis)


@pytest.mark.parametrize(
    ("notarized", "waiver_type", "reason"),
    [
        (False, WaiverType.UNCONDITIONAL_PROGRESS, "notarization"),
        (True, WaiverType.CONDITIONAL_PROGRESS, "UNCONDITIONAL"),
    ],
)
def test_prior_waiver_must_be_notarized_and_unconditional(
    notarized: bool, waiver_type: WaiverType, reason: str
):
    report = reconcile_draw(
        make_package(
            prior_draw=make_prior_draw(),
            lien_waivers=[
                make_waiver(notarized=notarized, waiver_type=waiver_type)
            ],
        ),
        generated_at=GENERATED_AT,
    )
    assert report.decision is DrawDecision.REJECTED
    finding = only(report.findings, RULE_LIEN_WAIVER_CONTINUITY, "SUB-1")
    assert finding.status is ReconciliationStatus.VARIANCE
    assert reason in finding.message


def test_prior_waiver_must_cover_prior_payments():
    report = reconcile_draw(
        make_package(
            prior_draw=make_prior_draw(), lien_waivers=[make_waiver(amount="10000")]
        ),
        generated_at=GENERATED_AT,
    )
    assert report.decision is DrawDecision.REJECTED
    finding = only(report.findings, RULE_LIEN_WAIVER_CONTINUITY, "SUB-1")
    assert finding.status is ReconciliationStatus.VARIANCE
    assert finding.expected == Decimal(20000)
    assert finding.observed == Decimal(10000)


def test_prior_waiver_must_cover_prior_period():
    report = reconcile_draw(
        make_package(
            prior_draw=make_prior_draw(),
            lien_waivers=[make_waiver(through=date(2026, 1, 31))],
        ),
        generated_at=GENERATED_AT,
    )
    assert report.decision is DrawDecision.REJECTED
    finding = only(report.findings, RULE_LIEN_WAIVER_CONTINUITY, "SUB-1")
    assert finding.status is ReconciliationStatus.VARIANCE
    assert "through" in finding.message


def test_valid_prior_waiver_allows_approval():
    report = reconcile_draw(
        make_package(
            prior_draw=make_prior_draw(), lien_waivers=[make_waiver(amount="20000")]
        ),
        generated_at=GENERATED_AT,
    )
    assert report.decision is DrawDecision.APPROVED
    finding = only(report.findings, RULE_LIEN_WAIVER_CONTINUITY, "SUB-1")
    assert finding.status is ReconciliationStatus.MATCHED


# ---------------------------------------------------------------------------
# Overbilling caps
# ---------------------------------------------------------------------------


def test_overbilling_cap_is_enforced():
    overbilled = make_line(previous="80000", current="30000")
    check = check_line_caps(make_package(pay_app=make_pay_app([overbilled])))
    finding = only(check.findings, RULE_LINE_CAP, "01-100")
    assert finding.status is ReconciliationStatus.VARIANCE
    assert finding.expected == Decimal(100000)
    assert finding.observed == Decimal(110000)
    report = reconcile_draw(
        make_package(pay_app=make_pay_app([overbilled])), generated_at=GENERATED_AT
    )
    assert report.decision is DrawDecision.REJECTED


def test_approved_change_order_raises_the_cap():
    overbilled = make_line(previous="80000", current="30000")
    package = make_package(
        pay_app=make_pay_app([overbilled]),
        change_orders=[make_co(amount="20000", line_number="01-100")],
    )
    check = check_line_caps(package)
    finding = only(check.findings, RULE_LINE_CAP, "01-100")
    assert finding.status is ReconciliationStatus.MATCHED
    assert finding.expected == Decimal(120000)
    assert finding.observed == Decimal(110000)


def test_one_cent_over_the_cap_is_tolerated():
    at_cap = make_line(previous="80000", current="20000.01")
    check = check_line_caps(make_package(pay_app=make_pay_app([at_cap])))
    finding = only(check.findings, RULE_LINE_CAP, "01-100")
    assert finding.status is ReconciliationStatus.MATCHED


# ---------------------------------------------------------------------------
# Retainage
# ---------------------------------------------------------------------------


def test_retainage_rate_mismatch_is_rejected():
    report = reconcile_draw(
        make_package(pay_app=make_pay_app(retainage=Decimal(11500))),
        generated_at=GENERATED_AT,
    )
    assert report.decision is DrawDecision.REJECTED
    finding = only(report.findings, RULE_RETAINAGE_RATE)
    assert finding.status is ReconciliationStatus.VARIANCE
    assert finding.expected == Decimal(11000)
    assert finding.observed == Decimal(11500)


def test_retainage_within_one_cent_matches():
    check = check_retainage(
        make_package(pay_app=make_pay_app(retainage=Decimal("11000.01")))
    )
    assert only(check.findings, RULE_RETAINAGE_RATE).status is ReconciliationStatus.MATCHED
    assert only(check.findings, RULE_RETAINAGE_TOTAL).status is ReconciliationStatus.MATCHED


def test_retainage_line_sum_mismatch():
    lines = [make_line(retainage="9000"), make_line("02-200", scheduled="50000", previous="10000", current="5000")]
    check = check_retainage(
        make_package(pay_app=make_pay_app(lines, retainage=Decimal(11000)))
    )
    assert only(check.findings, RULE_RETAINAGE_RATE).status is ReconciliationStatus.MATCHED
    finding = only(check.findings, RULE_RETAINAGE_TOTAL)
    assert finding.status is ReconciliationStatus.VARIANCE
    assert finding.expected == Decimal(10500)


# ---------------------------------------------------------------------------
# Binder XML packing and long-context routing
# ---------------------------------------------------------------------------


def binder_doc(
    doc_id: str,
    doc_type: DrawDocType,
    *,
    text: str = "document text",
    page_count: int = 1,
) -> DrawDocument:
    return DrawDocument(
        doc_id=doc_id,
        doc_type=doc_type,
        title=f"{doc_type.value} {doc_id}",
        page_count=page_count,
        text=text,
    )


def test_binder_packs_documents_into_xml_tags():
    binder = assemble_binder(
        [
            binder_doc("payapp-03", DrawDocType.PAY_APPLICATION, text="Pay app <data> & more", page_count=4),
            binder_doc("contract-01", DrawDocType.MASTER_CONTRACT, text="Contract terms", page_count=12),
        ],
        project_id="PROJ-1",
        draw_number=3,
        required_doc_types=(),
    )
    root = ElementTree.fromstring(render_binder_xml(binder))
    documents = root.findall(".//document")
    assert [
        (element.get("id"), element.get("type"), element.get("page"))
        for element in documents
    ] == [
        ("contract-01", "MASTER_CONTRACT", "12"),
        ("payapp-03", "PAY_APPLICATION", "4"),
    ]
    assert documents[0].text.strip() == "Contract terms"
    assert documents[1].text.strip() == "Pay app <data> & more"


def test_binder_routes_100k_tokens_to_long_context():
    big = assemble_binder(
        [binder_doc("contract-01", DrawDocType.MASTER_CONTRACT, text="x" * 400_000)],
        project_id="PROJ-1",
        draw_number=3,
        required_doc_types=(),
    )
    assert big.total_token_estimate == 100_000
    assert big.route_tier == "LONG_CONTEXT"

    small = assemble_binder(
        [binder_doc("contract-01", DrawDocType.MASTER_CONTRACT, text="x" * 399_996)],
        project_id="PROJ-1",
        draw_number=3,
        required_doc_types=(),
    )
    assert small.total_token_estimate == 99_999
    assert small.route_tier == "STANDARD"


# ---------------------------------------------------------------------------
# Audit graph
# ---------------------------------------------------------------------------


def test_audit_graph_runs_ingest_reconcile_gate_and_approves():
    documents = [
        binder_doc("contract-01", DrawDocType.MASTER_CONTRACT),
        binder_doc("sov-01", DrawDocType.SCHEDULE_OF_VALUES),
        binder_doc("payapp-03", DrawDocType.PAY_APPLICATION),
    ]
    result = run_draw_audit(make_package(), documents, generated_at=GENERATED_AT)
    assert result.stages == (AuditStage.INGEST, AuditStage.RECONCILE, AuditStage.GATE)
    assert result.binder is not None and result.binder.is_complete
    assert result.action is ApprovalAction.APPROVE


def test_audit_graph_holds_an_incomplete_binder():
    result = run_draw_audit(
        make_package(),
        [binder_doc("contract-01", DrawDocType.MASTER_CONTRACT)],
        generated_at=GENERATED_AT,
    )
    assert result.report.decision is DrawDecision.APPROVED
    assert result.action is ApprovalAction.HOLD_FOR_BINDER


def test_draw_package_rejects_a_prior_draw_that_is_not_earlier():
    with pytest.raises(ValidationError):
        make_package(prior_draw=make_prior_draw(draw_number=3))
