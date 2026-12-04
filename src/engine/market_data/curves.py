"""Yield-curve representation and validation (no interpolation, no discounting).

A :class:`YieldCurve` is a set of observed nodes for one currency and one
valuation date. Each node gives either a zero rate or a discount factor at an
explicit maturity *date*.

Design decisions (documented ASSUMPTIONS)
-----------------------------------------
* **Nodes are keyed by maturity date, not by tenor.** Turning a tenor ("3M")
  into a date needs calendar and business-day rules, which arrive in Phase 4.
  Explicit dates give an unambiguous, total ordering now.
* **Ordering is canonical.** Nodes are stored sorted by maturity, whatever
  order they were supplied in, so equal input gives an equal curve.
* **Duplicate and conflicting nodes are both rejected, with different
  messages.** A duplicate (same maturity, same value) and a conflict (same
  maturity, different values) both point to an upstream data problem. Picking
  one silently would hide it.
* **Every node must mature strictly after the valuation date.** A zero rate
  at t = 0 is undefined, and a discount factor there is trivially 1.
* **At least one node is required.** How many nodes interpolation needs,
  which method it uses and whether extrapolation is allowed are Phase 6
  decisions.
* Zero-rate curves need an explicit rate unit, compounding and day count.
  Discount-factor curves need a day count (for the time axis used later) and
  must not carry a unit or compounding.
* Discount factors must be > 0. They are NOT required to be <= 1 or
  monotonically decreasing, because both fail legitimately under negative rates.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import Enum, unique
from typing import Final, Never, NoReturn

from engine.bonds.conventions import DayCountConvention
from engine.bonds.models import validate_currency
from engine.common.exceptions import MarketDataValidationError, ValidationIssue
from engine.common.validation import (
    IssueCollector,
    attempt,
    check_instance,
    check_mapping_keys,
    check_plain_date,
    check_policy_decimal,
    parse_date,
    parse_decimal,
    parse_enum,
    prefix_issues,
)
from engine.market_data.models import (
    Compounding,
    ValueUnit,
    canonical_decimal,
    check_rate_bound,
    check_rate_unit,
    check_reference_id,
    require_mapping,
)


@unique
class CurveValueType(Enum):
    ZERO_RATE = "ZERO_RATE"
    DISCOUNT_FACTOR = "DISCOUNT_FACTOR"


@dataclass(frozen=True, slots=True)
class CurveNode:
    """One curve point.

    Whether ``value`` is valid depends on the curve type, so the curve checks it.
    """

    maturity: date
    value: Decimal

    def __post_init__(self) -> None:
        issues = IssueCollector(MarketDataValidationError)
        check_plain_date(self.maturity, "maturity", issues)
        check_policy_decimal(self.value, "value", issues)
        issues.raise_if_any()


def _unhandled_value_type(value_type: Never) -> NoReturn:
    raise MarketDataValidationError(
        [ValidationIssue("value_type", f"{value_type!r} has no validation rules")]
    )


@dataclass(frozen=True, slots=True)
class YieldCurve:
    curve_id: str
    currency: str
    valuation_date: date
    value_type: CurveValueType
    day_count: DayCountConvention
    source: str
    nodes: tuple[CurveNode, ...]
    unit: ValueUnit | None = None
    compounding: Compounding | None = None

    def __post_init__(self) -> None:
        issues = IssueCollector(MarketDataValidationError)
        check_reference_id(self.curve_id, "curve_id", issues)
        validate_currency(self.currency, issues)
        valuation_ok = check_plain_date(self.valuation_date, "valuation_date", issues)
        check_instance(self.day_count, DayCountConvention, "day_count", issues)
        check_reference_id(self.source, "source", issues)
        nodes = self._check_node_container(issues)
        if check_instance(self.value_type, CurveValueType, "value_type", issues) and nodes:
            self._check_nodes(nodes, valuation_ok, issues)
        issues.raise_if_any()
        # Canonical ordering (the instance is frozen, hence object.__setattr__).
        object.__setattr__(self, "nodes", tuple(sorted(nodes, key=lambda node: node.maturity)))

    def _check_node_container(self, issues: IssueCollector) -> tuple[CurveNode, ...]:
        if not isinstance(self.nodes, (tuple, list)):
            issues.add("nodes", f"must be a sequence of CurveNode, got {type(self.nodes).__name__}")
            return ()
        if not self.nodes:
            issues.add("nodes", "at least one node is required")
            return ()
        bad = [i for i, node in enumerate(self.nodes) if not isinstance(node, CurveNode)]
        for i in bad:
            issues.add(f"nodes[{i}]", "must be a CurveNode")
        return () if bad else tuple(self.nodes)

    def _check_nodes(
        self, nodes: tuple[CurveNode, ...], valuation_ok: bool, issues: IssueCollector
    ) -> None:
        unit_ok = self._check_curve_terms(issues)
        for i, node in enumerate(nodes):
            if valuation_ok and node.maturity <= self.valuation_date:
                issues.add(
                    f"nodes[{i}].maturity",
                    f"must be after the valuation date {self.valuation_date.isoformat()}, "
                    f"got {node.maturity.isoformat()}",
                )
            if self.value_type is CurveValueType.DISCOUNT_FACTOR and node.value <= 0:
                issues.add(
                    f"nodes[{i}].value", f"a discount factor must be positive, got {node.value}"
                )
            elif self.value_type is CurveValueType.ZERO_RATE and unit_ok:
                check_rate_bound(node.value, self.unit, f"nodes[{i}].value", issues)  # type: ignore[arg-type]
        self._check_unique_maturities(nodes, issues)

    def _check_curve_terms(self, issues: IssueCollector) -> bool:
        match self.value_type:
            case CurveValueType.ZERO_RATE:
                unit_ok = check_rate_unit(self.unit, "unit", issues)
                if self.compounding is None:
                    issues.add("compounding", "is required for a zero-rate curve (never assumed)")
                else:
                    check_instance(self.compounding, Compounding, "compounding", issues)
                return unit_ok
            case CurveValueType.DISCOUNT_FACTOR:
                for field in ("unit", "compounding"):
                    if getattr(self, field) is not None:
                        issues.add(field, "must be omitted for a discount-factor curve")
                return False
            case unhandled:
                _unhandled_value_type(unhandled)

    @staticmethod
    def _check_unique_maturities(nodes: tuple[CurveNode, ...], issues: IssueCollector) -> None:
        by_maturity: dict[date, list[CurveNode]] = defaultdict(list)
        for node in nodes:
            by_maturity[node.maturity].append(node)
        for maturity in sorted(by_maturity):
            group = by_maturity[maturity]
            if len(group) == 1:
                continue
            values = sorted({canonical_decimal(node.value) for node in group})
            if len(values) == 1:
                issues.add("nodes", f"duplicate node for maturity {maturity.isoformat()}")
            else:
                issues.add(
                    "nodes",
                    f"conflicting nodes for maturity {maturity.isoformat()}: {', '.join(values)}",
                )

    @property
    def key(self) -> str:
        return self.curve_id

    def to_dict(self, *, canonical: bool = False) -> dict[str, object]:
        data: dict[str, object] = {
            "curve_id": self.curve_id,
            "currency": self.currency,
            "valuation_date": self.valuation_date.isoformat(),
            "value_type": self.value_type.name,
            "day_count": self.day_count.name,
            "source": self.source,
            "nodes": [
                {
                    "maturity": node.maturity.isoformat(),
                    "value": canonical_decimal(node.value) if canonical else str(node.value),
                }
                for node in self.nodes
            ],
        }
        if self.unit is not None:
            data["unit"] = self.unit.name
        if self.compounding is not None:
            data["compounding"] = self.compounding.name
        return data


_CURVE_REQUIRED: Final = frozenset(
    {"curve_id", "currency", "valuation_date", "value_type", "day_count", "source", "nodes"}
)
_CURVE_OPTIONAL: Final = frozenset({"unit", "compounding"})
_NODE_REQUIRED: Final = frozenset({"maturity", "value"})


def parse_yield_curve(raw: object) -> YieldCurve:
    """Parse one curve from untrusted input. Node order in the input does not matter."""
    data = require_mapping(raw, "curve")
    issues = IssueCollector(MarketDataValidationError)
    check_mapping_keys(data, _CURVE_REQUIRED, _CURVE_OPTIONAL, issues)
    nodes = _parse_nodes(data.get("nodes"), issues) if "nodes" in data else None
    values = {
        "valuation_date": parse_date(data, "valuation_date", issues),
        "value_type": parse_enum(CurveValueType, data, "value_type", issues),
        "day_count": parse_enum(DayCountConvention, data, "day_count", issues),
        "unit": parse_enum(ValueUnit, data, "unit", issues),
        "compounding": parse_enum(Compounding, data, "compounding", issues),
    }
    reported = issues.fields
    curve = attempt(
        lambda: YieldCurve(
            curve_id=data.get("curve_id"),  # type: ignore[arg-type]
            currency=data.get("currency"),  # type: ignore[arg-type]
            source=data.get("source"),  # type: ignore[arg-type]
            nodes=nodes,  # type: ignore[arg-type]
            **values,  # type: ignore[arg-type]
        ),
        issues,
        # Node-level parse problems were already reported under nodes[i].*
        skip=reported | ({"nodes"} if nodes is None else frozenset()),
    )
    issues.raise_if_any()
    if curve is None:  # pragma: no cover - raise_if_any() raises whenever curve is None
        raise AssertionError("unreachable")
    return curve


def _parse_nodes(raw_nodes: object, issues: IssueCollector) -> tuple[CurveNode, ...] | None:
    if not isinstance(raw_nodes, Sequence) or isinstance(raw_nodes, (str, bytes)):
        issues.add("nodes", f"must be a list of nodes, got {type(raw_nodes).__name__}")
        return None
    parsed: list[CurveNode] = []
    failed = False
    for i, raw_node in enumerate(raw_nodes):
        node_issues = IssueCollector(MarketDataValidationError)
        if not isinstance(raw_node, Mapping):
            issues.add(f"nodes[{i}]", f"must be a mapping, got {type(raw_node).__name__}")
            failed = True
            continue
        check_mapping_keys(raw_node, _NODE_REQUIRED, (), node_issues)
        maturity = parse_date(raw_node, "maturity", node_issues)
        value = parse_decimal(raw_node, "value", node_issues)
        try:
            node_issues.raise_if_any()
            parsed.append(CurveNode(maturity, value))  # type: ignore[arg-type]
        except MarketDataValidationError as exc:
            issues.extend(prefix_issues(exc.issues, f"nodes[{i}]."))
            failed = True
    return None if failed else tuple(parsed)
