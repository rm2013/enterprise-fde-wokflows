"""Deterministic reconciliation of a construction draw package.

Pure logic only: no network, no LLM, no ambient state. Every monetary
comparison is exact :class:`decimal.Decimal` arithmetic with at most one
cent (``MONEY_TOLERANCE``) of slack, and anything that cannot be interpreted
deterministically is reported as ``MISSING_DATA`` with a structured RFI
rather than guessed.

Checks
------
* **G702 certificate identities** - lines 1, 3, 4, 6, 8 and 9 must agree
  with the contract and with each other.
* **G703 line caps** - ``previous_billed + current_billed`` must not exceed
  ``scheduled_value + approved change orders`` for the line.
* **Retainage** - G702 retainage must equal line 4 times the contract rate
  and must equal the sum of the G703 line retainage, within one cent.
* **Cross-draw lien waiver continuity** - every subcontractor paid in
  Draw N-1 must be released by a notarized UNCONDITIONAL lien waiver that
  covers those payments through the prior period end before Draw N can be
  approved.
* **Change orders** - net approved orders must match G702 line 2; pending
  orders are surfaced but excluded.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal

from draw_auditor.models.draw_schemas import (
    MISSING_DATA,
    MONEY_TOLERANCE,
    ChangeOrderStatus,
    DrawDecision,
    DrawPackage,
    Finding,
    LienWaiver,
    ReconciliationReport,
    ReconciliationStatus,
    RequestForInformation,
    RuleBasis,
    RuleCheck,
    Severity,
    SourceSpan,
    SovLine,
    VendorPayment,
)

__all__ = [
    "RULE_BALANCE_TO_FINISH",
    "RULE_CHANGE_ORDER_NET",
    "RULE_CHANGE_ORDER_PENDING",
    "RULE_CHANGE_ORDER_UNKNOWN_LINE",
    "RULE_CONTRACT_SUM",
    "RULE_CONTRACT_TO_DATE",
    "RULE_CURRENT_PAYMENT_DUE",
    "RULE_EARNED_LESS_RETAINAGE",
    "RULE_LIEN_WAIVER_CONTINUITY",
    "RULE_LINE_CAP",
    "RULE_NO_LINES",
    "RULE_RETAINAGE_RATE",
    "RULE_RETAINAGE_TOTAL",
    "RULE_SOV_MATCH",
    "RULE_TOTAL_COMPLETED",
    "check_change_orders",
    "check_lien_waiver_continuity",
    "check_line_caps",
    "check_pay_app_arithmetic",
    "check_retainage",
    "decide_draw",
    "reconcile_draw",
]

# G702 certificate identities
RULE_CONTRACT_SUM = "G702-LINE1-CONTRACT-SUM"
RULE_CHANGE_ORDER_NET = "G702-LINE2-NET-CHANGE-ORDERS"
RULE_CONTRACT_TO_DATE = "G702-LINE3-CONTRACT-TO-DATE"
RULE_TOTAL_COMPLETED = "G702-LINE4-TOTAL-COMPLETED"
RULE_EARNED_LESS_RETAINAGE = "G702-LINE6-EARNED-LESS-RETAINAGE"
RULE_CURRENT_PAYMENT_DUE = "G702-LINE8-CURRENT-DUE"
RULE_BALANCE_TO_FINISH = "G702-LINE9-BALANCE-TO-FINISH"

# G703 continuation-sheet checks
RULE_SOV_MATCH = "G703-SOV-MATCH"
RULE_LINE_CAP = "G703-LINE-CAP"
RULE_NO_LINES = "G703-NO-LINES"

# Retainage
RULE_RETAINAGE_RATE = "G702-RETAINAGE-RATE"
RULE_RETAINAGE_TOTAL = "G702-RETAINAGE-TOTAL"

# Supporting documents
RULE_CHANGE_ORDER_PENDING = "CO-PENDING"
RULE_CHANGE_ORDER_UNKNOWN_LINE = "CO-UNKNOWN-LINE"
RULE_LIEN_WAIVER_CONTINUITY = "LIEN-WAIVER-CONTINUITY"

_BLOCKING_STATUSES = (ReconciliationStatus.VARIANCE, ReconciliationStatus.MISSING_DATA)
_CENT = Decimal("0.01")


# ---------------------------------------------------------------------------
# Exact numeric helpers
# ---------------------------------------------------------------------------


def _cents(value: Decimal) -> Decimal:
    """Round to whole cents with commercial (half-up) rounding."""
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def _fmt(value: object) -> str:
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    return str(value)


def _sum_complete(values: list[Decimal | None]) -> Decimal | None:
    if not values or any(value is None for value in values):
        return None
    return sum((value for value in values if value is not None), Decimal(0))


def _diff_complete(left: Decimal | None, right: Decimal | None) -> Decimal | None:
    if left is None or right is None:
        return None
    return left - right


def _missing_labels(pairs: list[tuple[str, object | None]]) -> list[str]:
    return [label for label, value in pairs if value is None]


def _basis(rule_id: str, source: object) -> RuleBasis:
    span = None
    citation = getattr(source, "citation", None)
    if citation is not None:
        span = SourceSpan.from_citation(citation)
    return RuleBasis(rule_id=rule_id, source_span=span)


def _merge(*checks: RuleCheck) -> RuleCheck:
    return RuleCheck(
        findings=[finding for check in checks for finding in check.findings],
        rfis=[rfi for check in checks for rfi in check.rfis],
    )


# ---------------------------------------------------------------------------
# Generic finding builders
# ---------------------------------------------------------------------------


def _matched_check(
    *,
    rule_id: str,
    subject: str | None,
    message: str,
    expected: object | None,
    observed: object | None,
    basis: RuleBasis,
) -> RuleCheck:
    return RuleCheck(
        findings=[
            Finding(
                rule_id=rule_id,
                subject=subject,
                status=ReconciliationStatus.MATCHED,
                severity=Severity.INFO,
                message=message,
                expected=expected,
                observed=observed,
                basis=basis,
            )
        ]
    )


def _variance_check(
    *,
    rule_id: str,
    subject: str | None,
    message: str,
    expected: object | None = None,
    observed: object | None = None,
    basis: RuleBasis,
    severity: Severity = Severity.BLOCKER,
) -> RuleCheck:
    return RuleCheck(
        findings=[
            Finding(
                rule_id=rule_id,
                subject=subject,
                status=ReconciliationStatus.VARIANCE,
                severity=severity,
                message=message,
                expected=expected,
                observed=observed,
                basis=basis,
            )
        ]
    )


def _missing_check(
    *,
    rule_id: str,
    subject: str | None,
    index: int,
    missing_fields: list[str],
    question: str,
    basis: RuleBasis,
    severity: Severity = Severity.BLOCKER,
) -> RuleCheck:
    finding = Finding(
        rule_id=rule_id,
        subject=subject,
        status=ReconciliationStatus.MISSING_DATA,
        severity=severity,
        message=(
            f"{MISSING_DATA}: cannot evaluate {rule_id} for {subject or 'draw'}: "
            f"{', '.join(missing_fields)} missing"
        ),
        basis=basis,
    )
    rfi = RequestForInformation(
        rfi_id=f"RFI-{rule_id}-{index:02d}",
        rule_id=rule_id,
        subject=subject,
        question=question,
        missing_fields=missing_fields,
        severity=severity,
        basis=basis,
    )
    return RuleCheck(findings=[finding], rfis=[rfi])


def _not_applicable_check(
    *, rule_id: str, subject: str | None, message: str, basis: RuleBasis
) -> RuleCheck:
    return RuleCheck(
        findings=[
            Finding(
                rule_id=rule_id,
                subject=subject,
                status=ReconciliationStatus.NOT_APPLICABLE,
                severity=Severity.INFO,
                message=message,
                basis=basis,
            )
        ]
    )


def _compare(
    *,
    rule_id: str,
    subject: str | None,
    index: int,
    reported: Decimal | None,
    expected: Decimal | None,
    reported_label: str,
    expected_label: str,
    question: str,
    basis: RuleBasis,
    severity: Severity = Severity.BLOCKER,
    missing_fields: list[str] | None = None,
    tolerance: Decimal = Decimal(0),
) -> RuleCheck:
    """Compare one reported decimal against a deterministically derived one."""
    if reported is None or expected is None:
        absent = missing_fields or _missing_labels(
            [(reported_label, reported), (expected_label, expected)]
        )
        if not absent:
            absent = [reported_label, expected_label]
        return _missing_check(
            rule_id=rule_id,
            subject=subject,
            index=index,
            missing_fields=absent,
            question=question,
            basis=basis,
            severity=severity,
        )
    if abs(reported - expected) <= tolerance:
        operator = "==" if tolerance == 0 else f"~= (tolerance {_fmt(tolerance)})"
        return _matched_check(
            rule_id=rule_id,
            subject=subject,
            message=(
                f"{rule_id} matched for {subject or 'draw'}: "
                f"{reported_label}={_fmt(reported)} {operator} {expected_label}={_fmt(expected)}"
            ),
            expected=expected,
            observed=reported,
            basis=basis,
        )
    return _variance_check(
        rule_id=rule_id,
        subject=subject,
        message=(
            f"{rule_id} variance for {subject or 'draw'}: "
            f"{reported_label}={_fmt(reported)} != {expected_label}={_fmt(expected)}"
        ),
        expected=expected,
        observed=reported,
        basis=basis,
        severity=severity,
    )


# ---------------------------------------------------------------------------
# G702 certificate arithmetic
# ---------------------------------------------------------------------------


def check_pay_app_arithmetic(package: DrawPackage) -> RuleCheck:
    """Verify the internal G702 certificate identities."""
    pay = package.pay_application
    contract = package.contract
    checks: list[RuleCheck] = []

    def pay_basis(rule_id: str) -> RuleBasis:
        return _basis(rule_id, pay)

    checks.append(
        _compare(
            rule_id=RULE_CONTRACT_SUM,
            subject=None,
            index=0,
            reported=pay.contract_sum,
            expected=contract.original_contract_sum,
            reported_label="G702 line 1 contract sum",
            expected_label="executed contract sum",
            question="What is the executed original contract sum?",
            basis=_basis(RULE_CONTRACT_SUM, contract),
            tolerance=MONEY_TOLERANCE,
        )
    )

    checks.append(
        _compare(
            rule_id=RULE_CONTRACT_TO_DATE,
            subject=None,
            index=0,
            reported=pay.contract_sum_to_date,
            expected=_sum_complete([pay.contract_sum, pay.net_change_orders]),
            reported_label="G702 line 3 contract sum to date",
            expected_label="line 1 + line 2",
            missing_fields=_missing_labels(
                [
                    ("G702 line 3", pay.contract_sum_to_date),
                    ("G702 line 1", pay.contract_sum),
                    ("G702 line 2", pay.net_change_orders),
                ]
            ),
            question="What is the contract sum to date, including approved change orders?",
            basis=pay_basis(RULE_CONTRACT_TO_DATE),
            tolerance=MONEY_TOLERANCE,
        )
    )

    line_totals = [line.total_billed() for line in pay.lines]
    checks.append(
        _compare(
            rule_id=RULE_TOTAL_COMPLETED,
            subject=None,
            index=0,
            reported=pay.total_completed_and_stored,
            expected=_sum_complete(line_totals),
            reported_label="G702 line 4 total completed and stored",
            expected_label="sum of G703 previous + current billed",
            missing_fields=(
                ["pay_application.lines"]
                if not pay.lines
                else _missing_labels(
                    [
                        ("G702 line 4", pay.total_completed_and_stored),
                        ("G703 line components", _sum_complete(line_totals)),
                    ]
                )
            ),
            question=(
                "Provide the G703 continuation sheet so total completed and stored "
                "can be verified against the certificate."
            ),
            basis=pay_basis(RULE_TOTAL_COMPLETED),
            tolerance=MONEY_TOLERANCE,
        )
    )

    checks.append(
        _compare(
            rule_id=RULE_EARNED_LESS_RETAINAGE,
            subject=None,
            index=0,
            reported=pay.total_earned_less_retainage,
            expected=_diff_complete(pay.total_completed_and_stored, pay.retainage),
            reported_label="G702 line 6 total earned less retainage",
            expected_label="line 4 - line 5",
            missing_fields=_missing_labels(
                [
                    ("G702 line 6", pay.total_earned_less_retainage),
                    ("G702 line 4", pay.total_completed_and_stored),
                    ("G702 line 5", pay.retainage),
                ]
            ),
            question="What are the total completed and stored amounts and retainage?",
            basis=pay_basis(RULE_EARNED_LESS_RETAINAGE),
            tolerance=MONEY_TOLERANCE,
        )
    )

    checks.append(
        _compare(
            rule_id=RULE_CURRENT_PAYMENT_DUE,
            subject=None,
            index=0,
            reported=pay.current_payment_due,
            expected=_diff_complete(pay.total_earned_less_retainage, pay.previous_certificates),
            reported_label="G702 line 8 current payment due",
            expected_label="line 6 - line 7",
            missing_fields=_missing_labels(
                [
                    ("G702 line 8", pay.current_payment_due),
                    ("G702 line 6", pay.total_earned_less_retainage),
                    ("G702 line 7", pay.previous_certificates),
                ]
            ),
            question="What was previously certified and what is earned this period?",
            basis=pay_basis(RULE_CURRENT_PAYMENT_DUE),
            tolerance=MONEY_TOLERANCE,
        )
    )

    checks.append(
        _compare(
            rule_id=RULE_BALANCE_TO_FINISH,
            subject=None,
            index=0,
            reported=pay.balance_to_finish,
            expected=_diff_complete(pay.contract_sum_to_date, pay.total_earned_less_retainage),
            reported_label="G702 line 9 balance to finish",
            expected_label="line 3 - line 6",
            missing_fields=_missing_labels(
                [
                    ("G702 line 9", pay.balance_to_finish),
                    ("G702 line 3", pay.contract_sum_to_date),
                    ("G702 line 6", pay.total_earned_less_retainage),
                ]
            ),
            question="What is the remaining contract balance including retainage?",
            basis=pay_basis(RULE_BALANCE_TO_FINISH),
            tolerance=MONEY_TOLERANCE,
        )
    )

    return _merge(*checks)


# ---------------------------------------------------------------------------
# Change orders
# ---------------------------------------------------------------------------


def _approved_line_adjustments(package: DrawPackage) -> dict[str, Decimal]:
    adjustments: dict[str, Decimal] = {}
    for order in package.change_orders:
        if order.status is ChangeOrderStatus.APPROVED and order.sov_line_number is not None:
            adjustments[order.sov_line_number] = (
                adjustments.get(order.sov_line_number, Decimal(0)) + order.amount
            )
    return adjustments


def check_change_orders(package: DrawPackage) -> RuleCheck:
    """Net approved change orders into line 2 and flag unresolved orders."""
    pay = package.pay_application
    checks: list[RuleCheck] = []
    approved_total = sum(
        (
            order.amount
            for order in package.change_orders
            if order.status is ChangeOrderStatus.APPROVED
        ),
        Decimal(0),
    )
    checks.append(
        _compare(
            rule_id=RULE_CHANGE_ORDER_NET,
            subject=None,
            index=0,
            reported=pay.net_change_orders,
            expected=approved_total,
            reported_label="G702 line 2 net change orders",
            expected_label="sum of approved change orders",
            question="Provide the approved change orders that adjust the contract sum.",
            basis=_basis(RULE_CHANGE_ORDER_NET, pay),
            tolerance=MONEY_TOLERANCE,
        )
    )

    sov_line_numbers = {line.line_number for line in package.schedule_of_values.lines}
    for order in package.change_orders:
        if order.status is ChangeOrderStatus.PENDING:
            checks.append(
                RuleCheck(
                    findings=[
                        Finding(
                            rule_id=RULE_CHANGE_ORDER_PENDING,
                            subject=order.change_order_number,
                            status=ReconciliationStatus.PENDING,
                            severity=Severity.WARNING,
                            message=(
                                f"Change order {order.change_order_number} is pending; "
                                "its amount is excluded from the certified contract sum."
                            ),
                            observed=order.amount,
                            basis=_basis(RULE_CHANGE_ORDER_PENDING, order),
                        )
                    ]
                )
            )
        if (
            order.status is ChangeOrderStatus.APPROVED
            and order.sov_line_number is not None
            and order.sov_line_number not in sov_line_numbers
        ):
            checks.append(
                _variance_check(
                    rule_id=RULE_CHANGE_ORDER_UNKNOWN_LINE,
                    subject=order.change_order_number,
                    message=(
                        f"{RULE_CHANGE_ORDER_UNKNOWN_LINE} variance: approved change order "
                        f"{order.change_order_number} targets SOV line "
                        f"{order.sov_line_number!r}, which does not exist."
                    ),
                    observed=order.sov_line_number,
                    basis=_basis(RULE_CHANGE_ORDER_UNKNOWN_LINE, order),
                )
            )
    return _merge(*checks)


# ---------------------------------------------------------------------------
# G703 line caps
# ---------------------------------------------------------------------------


def check_line_caps(package: DrawPackage) -> RuleCheck:
    """Enforce ``previous_billed + current_billed <= scheduled + approved COs``."""
    pay = package.pay_application
    sov_index: dict[str, SovLine] = {
        line.line_number: line for line in package.schedule_of_values.lines
    }
    adjustments = _approved_line_adjustments(package)
    checks: list[RuleCheck] = []

    for index, line in enumerate(pay.lines):
        subject = line.line_number
        basis = _basis(RULE_LINE_CAP, pay)
        sov_line = sov_index.get(line.line_number)
        if sov_line is None:
            checks.append(
                _variance_check(
                    rule_id=RULE_SOV_MATCH,
                    subject=subject,
                    message=(
                        f"{RULE_SOV_MATCH} variance: G703 line {subject} is billed but "
                        "does not exist in the schedule of values."
                    ),
                    observed=line.scheduled_value,
                    basis=_basis(RULE_SOV_MATCH, pay),
                )
            )
        else:
            checks.append(
                _compare(
                    rule_id=RULE_SOV_MATCH,
                    subject=subject,
                    index=index,
                    reported=line.scheduled_value,
                    expected=sov_line.scheduled_value,
                    reported_label="G703 scheduled value",
                    expected_label="SOV scheduled value",
                    question=f"What is the SOV scheduled value for line {subject}?",
                    basis=_basis(RULE_SOV_MATCH, pay),
                    tolerance=MONEY_TOLERANCE,
                )
            )

        billed = line.total_billed()
        approved = adjustments.get(subject, Decimal(0))
        cap = line.scheduled_value + approved if line.scheduled_value is not None else None
        if billed is None or cap is None:
            checks.append(
                _missing_check(
                    rule_id=RULE_LINE_CAP,
                    subject=subject,
                    index=index,
                    missing_fields=_missing_labels(
                        [
                            ("previous_billed + current_billed", billed),
                            ("scheduled_value", line.scheduled_value),
                        ]
                    )
                    or ["scheduled_value"],
                    question=(
                        f"What are the scheduled value, previous billed and current "
                        f"billed amounts for line {subject}?"
                    ),
                    basis=basis,
                )
            )
        elif billed > cap + MONEY_TOLERANCE:
            checks.append(
                _variance_check(
                    rule_id=RULE_LINE_CAP,
                    subject=subject,
                    message=(
                        f"{RULE_LINE_CAP} variance for line {subject}: "
                        f"previous_billed + current_billed = {_fmt(billed)} exceeds "
                        f"scheduled_value {_fmt(line.scheduled_value)} + approved "
                        f"change orders {_fmt(approved)} = {_fmt(cap)}."
                    ),
                    expected=cap,
                    observed=billed,
                    basis=basis,
                )
            )
        else:
            checks.append(
                _matched_check(
                    rule_id=RULE_LINE_CAP,
                    subject=subject,
                    message=(
                        f"{RULE_LINE_CAP} matched for line {subject}: billed "
                        f"{_fmt(billed)} <= cap {_fmt(cap)}."
                    ),
                    expected=cap,
                    observed=billed,
                    basis=basis,
                )
            )

    return _merge(*checks)


# ---------------------------------------------------------------------------
# Retainage
# ---------------------------------------------------------------------------


def check_retainage(package: DrawPackage) -> RuleCheck:
    """Verify G702 retainage against the contract rate and the G703 sum."""
    pay = package.pay_application
    contract = package.contract
    checks: list[RuleCheck] = []

    rate = contract.retainage_rate
    expected_rate_retainage = (
        _cents(pay.total_completed_and_stored * rate)
        if rate is not None and pay.total_completed_and_stored is not None
        else None
    )
    checks.append(
        _compare(
            rule_id=RULE_RETAINAGE_RATE,
            subject="G702 line 5",
            index=0,
            reported=pay.retainage,
            expected=expected_rate_retainage,
            reported_label="G702 line 5 retainage",
            expected_label=(
                f"line 4 x retainage rate {_fmt(rate)}" if rate is not None else "retainage"
            ),
            missing_fields=_missing_labels(
                [
                    ("G702 line 5", pay.retainage),
                    ("contract retainage_rate", rate),
                    ("G702 line 4", pay.total_completed_and_stored),
                ]
            ),
            question=(
                "What retainage rate does the contract specify, and what retainage "
                "was withheld on the pay application?"
            ),
            basis=_basis(RULE_RETAINAGE_RATE, contract),
            tolerance=MONEY_TOLERANCE,
        )
    )

    line_retainages = [line.reported_retainage for line in pay.lines]
    checks.append(
        _compare(
            rule_id=RULE_RETAINAGE_TOTAL,
            subject="G702 line 5",
            index=0,
            reported=pay.retainage,
            expected=_sum_complete(line_retainages),
            reported_label="G702 line 5 retainage",
            expected_label="sum of G703 line retainage",
            missing_fields=(
                ["pay_application.lines"]
                if not pay.lines
                else _missing_labels(
                    [
                        ("G702 line 5", pay.retainage),
                        ("G703 line retainage", _sum_complete(line_retainages)),
                    ]
                )
            ),
            question="Provide the retainage withheld on each G703 line.",
            basis=_basis(RULE_RETAINAGE_TOTAL, pay),
            tolerance=MONEY_TOLERANCE,
        )
    )
    return _merge(*checks)


# ---------------------------------------------------------------------------
# Cross-draw lien waiver continuity
# ---------------------------------------------------------------------------


def check_lien_waiver_continuity(package: DrawPackage) -> RuleCheck:
    """Require a notarized UNCONDITIONAL waiver for every vendor paid in Draw N-1.

    The waiver must cover the prior-draw payments for that vendor and be
    through at least the later of the prior period end and the payment date,
    otherwise Draw N cannot be approved.
    """
    prior = package.prior_draw
    rule_id = RULE_LIEN_WAIVER_CONTINUITY
    if prior is None or not prior.vendor_payments:
        return _not_applicable_check(
            rule_id=rule_id,
            subject=None,
            message="No prior draw payments require lien-waiver continuity.",
            basis=RuleBasis(rule_id=rule_id),
        )

    paid_by_vendor: dict[str, Decimal] = {}
    required_through: dict[str, date] = {}
    first_payment: dict[str, VendorPayment] = {}
    for payment in prior.vendor_payments:
        vendor = payment.vendor_id
        paid_by_vendor[vendor] = paid_by_vendor.get(vendor, Decimal(0)) + payment.amount
        through = max(prior.period_end, payment.paid_on)
        required_through[vendor] = max(required_through.get(vendor, through), through)
        first_payment.setdefault(vendor, payment)

    waivers_by_vendor: dict[str, list[LienWaiver]] = {}
    for waiver in package.lien_waivers:
        waivers_by_vendor.setdefault(waiver.vendor_id, []).append(waiver)

    checks: list[RuleCheck] = []
    for index, vendor in enumerate(sorted(paid_by_vendor)):
        paid = paid_by_vendor[vendor]
        through = required_through[vendor]
        vendor_waivers = waivers_by_vendor.get(vendor, [])
        qualifying = [
            waiver
            for waiver in vendor_waivers
            if waiver.notarized and waiver.waiver_type.is_unconditional
        ]

        if not qualifying:
            if not vendor_waivers:
                checks.append(
                    _missing_check(
                        rule_id=rule_id,
                        subject=vendor,
                        index=index,
                        missing_fields=[f"lien_waiver:{vendor}"],
                        question=(
                            f"Provide the notarized UNCONDITIONAL lien waiver for "
                            f"{vendor}, paid {_fmt(paid)} in draw {prior.draw_number}."
                        ),
                        basis=_basis(rule_id, first_payment[vendor]),
                    )
                )
            else:
                reasons: list[str] = []
                if not any(waiver.notarized for waiver in vendor_waivers):
                    reasons.append("notarization")
                if not any(
                    waiver.waiver_type.is_unconditional for waiver in vendor_waivers
                ):
                    reasons.append("UNCONDITIONAL release")
                checks.append(
                    _variance_check(
                        rule_id=rule_id,
                        subject=vendor,
                        message=(
                            f"{rule_id} variance: {vendor} was paid {_fmt(paid)} in "
                            f"draw {prior.draw_number} but its waiver(s) lack "
                            f"{', '.join(reasons)}."
                        ),
                        expected="notarized UNCONDITIONAL lien waiver",
                        observed=", ".join(waiver.waiver_type.value for waiver in vendor_waivers),
                        basis=_basis(rule_id, vendor_waivers[0]),
                    )
                )
            continue

        covered = sum((waiver.amount for waiver in qualifying), Decimal(0))
        latest_through = max(waiver.through_date for waiver in qualifying)
        basis = _basis(rule_id, qualifying[0])
        if covered + MONEY_TOLERANCE < paid:
            checks.append(
                _variance_check(
                    rule_id=rule_id,
                    subject=vendor,
                    message=(
                        f"{rule_id} variance: {vendor} was paid {_fmt(paid)} in draw "
                        f"{prior.draw_number} but its notarized UNCONDITIONAL "
                        f"waiver(s) release only {_fmt(covered)}."
                    ),
                    expected=paid,
                    observed=covered,
                    basis=basis,
                )
            )
        elif latest_through < through:
            checks.append(
                _variance_check(
                    rule_id=rule_id,
                    subject=vendor,
                    message=(
                        f"{rule_id} variance: {vendor}'s waiver is through "
                        f"{latest_through} but draw {prior.draw_number} payments "
                        f"require coverage through {through}."
                    ),
                    expected=through.isoformat(),
                    observed=latest_through.isoformat(),
                    basis=basis,
                )
            )
        else:
            checks.append(
                _matched_check(
                    rule_id=rule_id,
                    subject=vendor,
                    message=(
                        f"{rule_id} matched for {vendor}: notarized UNCONDITIONAL "
                        f"waiver releases {_fmt(covered)} through {latest_through}."
                    ),
                    expected=paid,
                    observed=covered,
                    basis=basis,
                )
            )
    return _merge(*checks)


# ---------------------------------------------------------------------------
# Decision and report
# ---------------------------------------------------------------------------


def decide_draw(findings: list[Finding]) -> DrawDecision:
    """Map findings to a decision.

    A known failure dominates missing data: an unsatisfied blocker means the
    draw is rejected regardless of what else is unknown.
    """
    blocking = [
        finding
        for finding in findings
        if finding.severity is Severity.BLOCKER and finding.status in _BLOCKING_STATUSES
    ]
    if any(finding.status is ReconciliationStatus.VARIANCE for finding in blocking):
        return DrawDecision.REJECTED
    if blocking:
        return DrawDecision.HOLD_FOR_RFI
    return DrawDecision.APPROVED


def _summary(findings: list[Finding]) -> str:
    counts = Counter(finding.status for finding in findings)
    return (
        f"{len(findings)} check(s): "
        f"{counts[ReconciliationStatus.MATCHED]} matched, "
        f"{counts[ReconciliationStatus.VARIANCE]} variance, "
        f"{counts[ReconciliationStatus.MISSING_DATA]} missing data, "
        f"{counts[ReconciliationStatus.PENDING]} pending, "
        f"{counts[ReconciliationStatus.NOT_APPLICABLE]} not applicable"
    )


def _no_lines_check(package: DrawPackage) -> RuleCheck:
    basis = _basis(RULE_NO_LINES, package.pay_application)
    return RuleCheck(
        findings=[
            Finding(
                rule_id=RULE_NO_LINES,
                status=ReconciliationStatus.MISSING_DATA,
                severity=Severity.BLOCKER,
                message=(
                    f"{MISSING_DATA}: the pay application contains no G703 continuation lines"
                ),
                basis=basis,
            )
        ],
        rfis=[
            RequestForInformation(
                rfi_id=f"RFI-{RULE_NO_LINES}-00",
                rule_id=RULE_NO_LINES,
                question="Provide the G703 continuation sheet for this draw.",
                missing_fields=["pay_application.lines"],
                basis=basis,
            )
        ],
    )


def reconcile_draw(
    package: DrawPackage, *, generated_at: datetime | None = None
) -> ReconciliationReport:
    """Run every deterministic check and assemble the auditable report."""
    checks = [
        check_pay_app_arithmetic(package),
        check_change_orders(package),
        check_line_caps(package),
        check_retainage(package),
        check_lien_waiver_continuity(package),
    ]
    if not package.pay_application.lines:
        checks.append(_no_lines_check(package))

    merged = _merge(*checks)
    decision = decide_draw(merged.findings)
    return ReconciliationReport(
        project_id=package.project_id,
        draw_number=package.draw_number,
        application_number=package.pay_application.application_number,
        decision=decision,
        summary=_summary(merged.findings),
        findings=merged.findings,
        rfis=merged.rfis,
        generated_at=generated_at or datetime.now(UTC),
    )
