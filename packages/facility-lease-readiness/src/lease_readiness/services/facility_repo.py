"""Certified facility specification repository.

Deterministic in-memory store keyed by building id. A missing building is
returned as ``None`` (or raised explicitly by :meth:`require`) so the rules
engine reports ``MISSING_DATA`` instead of inventing a spec.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol

from lease_readiness.models.contracts import FacilitySpec

__all__ = ["FacilityRepository", "InMemoryFacilityRepository"]


class FacilityRepository(Protocol):
    """Read side of the facility system of record."""

    def get(self, building_id: str) -> FacilitySpec | None: ...

    def list_buildings(self) -> list[str]: ...


class InMemoryFacilityRepository:
    """In-memory implementation used by the workflow and its tests."""

    def __init__(self, specs: Iterable[FacilitySpec] = ()) -> None:
        self._specs: dict[str, FacilitySpec] = {}
        for spec in specs:
            self.upsert(spec)

    def upsert(self, spec: FacilitySpec) -> None:
        self._specs[spec.building_id] = spec

    def get(self, building_id: str) -> FacilitySpec | None:
        return self._specs.get(building_id)

    def require(self, building_id: str) -> FacilitySpec:
        spec = self.get(building_id)
        if spec is None:
            raise KeyError(
                f"MISSING_DATA: no certified facility specification for {building_id!r}"
            )
        return spec

    def list_buildings(self) -> list[str]:
        return sorted(self._specs)
