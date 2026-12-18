"""Thread-safe in-memory case store for the HITL console.

Deliberately simple: the console is a review surface, not a system of
record. Swap this class for an ERP-backed repository without touching the
server or the workflow adapters.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from threading import Lock
from typing import Any

from hitl_console.models import CaseEvent, CaseRecord, CaseStatus
from hitl_console.workflows import default_adapters

__all__ = ["CaseStore"]


class CaseStore:
    def __init__(
        self,
        cases: Iterable[CaseRecord] = (),
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._lock = Lock()
        self._clock = clock or (lambda: datetime.now(UTC))
        self._cases: dict[str, CaseRecord] = {case.case_id: case for case in cases}

    @classmethod
    def seeded(cls, *, clock: Callable[[], datetime] | None = None) -> CaseStore:
        """Build the demo store from every registered workflow's seed cases."""
        cases = [
            case
            for adapter in default_adapters().values()
            for case in adapter.seed_cases()
        ]
        return cls(cases, clock=clock)

    def list_cases(self) -> list[CaseRecord]:
        with self._lock:
            return sorted(
                self._cases.values(),
                key=lambda case: (case.updated_at, case.case_id),
                reverse=True,
            )

    def get(self, case_id: str) -> CaseRecord | None:
        with self._lock:
            return self._cases.get(case_id)

    def update(
        self,
        case_id: str,
        *,
        status: CaseStatus | None = None,
        payload: dict[str, Any] | None = None,
        action: str | None = None,
        detail: str | None = None,
        actor: str = "human",
    ) -> CaseRecord:
        with self._lock:
            record = self._cases.get(case_id)
            if record is None:
                raise KeyError(case_id)
            now = self._clock()
            events = list(record.events)
            if action is not None:
                events.append(
                    CaseEvent(at=now, actor=actor, action=action, detail=detail or action)
                )
            updated = record.model_copy(
                update={
                    "status": status if status is not None else record.status,
                    "payload": payload if payload is not None else record.payload,
                    "events": events,
                    "updated_at": now,
                }
            )
            self._cases[case_id] = updated
            return updated
