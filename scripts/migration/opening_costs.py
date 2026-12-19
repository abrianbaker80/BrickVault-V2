"""An owner-declared cost layer for a specific, independently verified V1 opening."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import re

from history import CACHE
from snapshot import decode, digest, encode, fingerprint
from values import require, uuid_string


def _mills(text):
    require(isinstance(text, str) and re.fullmatch(r"(?:0|[1-9][0-9]{0,5})\.[0-9]{3}", text))
    value = int(text.replace(".", ""))
    require(value > 0)
    return value


def _usd(mills):
    return f"{mills // 1000}.{mills % 1000:03d}"


@dataclass(frozen=True, kw_only=True)
class OpeningDecision:
    """Use an independently retained digest for the exact approved declaration."""

    data: bytes
    expected_sha256: str

    def read(self):
        fingerprint(self.expected_sha256)
        require(type(self.data) is bytes and sha256(self.data).hexdigest() == self.expected_sha256)
        decision = decode(self.data)
        require(isinstance(decision, dict) and encode(decision).encode() == self.data)
        require(decision.keys() == {"format", "installation", "snapshot", "input_sha256", "plan_sha256",
                                    "scope", "unit_cost", "currency", "eligible_sha256",
                                    "declared_units", "declared_amount"})
        require(decision["format"] == "listed-opening-cost-1" and decision["currency"] == "USD")
        require(decision["scope"] in ("parts", "all_listed"))
        for field in ("installation", "snapshot"):
            uuid_string(decision[field])
        for field in ("input_sha256", "plan_sha256", "eligible_sha256"):
            fingerprint(decision[field])
        quantity = decision["declared_units"]
        require(type(quantity) is int and quantity > 0)
        require(decision["declared_amount"] == _usd(_mills(decision["unit_cost"]) * quantity))
        return decision


def _scope(plan, scope):
    require(scope in ("parts", "all_listed"))
    header, = plan["runs"]
    original = {k: v for k, v in header.items() if k != "plan_sha256"}
    require(header["plan_sha256"] == digest(dict(plan, runs=[original])))
    lots = {r["source"]: r["fact"] for r in plan["sources"] if r["stream"] == "inventory_items"}
    bindings = Counter(lot["bl_inventory_id"] for lot in lots.values())
    eligible, excluded = {}, Counter()
    for key, lot in lots.items():
        listing, units = lot["bl_inventory_id"], lot["quantity"]
        if units == 0:
            continue
        if scope == "parts" and lot["item_type"] != "PART":
            excluded["other_item_type"] += units
        elif listing is None:
            excluded["unbound"] += units
        elif bindings[listing] != 1:
            excluded["ambiguous_binding"] += units
        else:
            eligible[key] = listing
    require(eligible)
    return header, lots, eligible, excluded


def _proposal(selection, scope, unit_cost):
    header, lots, eligible, _ = selection
    targets = sorted([key, listing, lots[key]["quantity"]] for key, listing in eligible.items())
    units = sum(row[2] for row in targets)
    return dict(format="listed-opening-cost-1", installation=header["installation"], snapshot=header["snapshot"],
                input_sha256=header["input_sha256"], plan_sha256=header["plan_sha256"],
                scope=scope, unit_cost=unit_cost, currency="USD", eligible_sha256=digest(targets),
                declared_units=units, declared_amount=_usd(_mills(unit_cost) * units))


def proposed_decision(plan, *, scope, unit_cost):
    """Create a review candidate only. Approval and the trusted digest stay outside the input."""
    return encode(_proposal(_scope(plan, scope), scope, unit_cost)).encode()


def cost_report(plan, decision):
    """Allocate once per opening position, without changing a source cost, price, claim or receipt."""
    require(type(decision) is OpeningDecision)
    approved = decision.read()
    selection = _scope(plan, approved["scope"])
    require(approved == _proposal(selection, approved["scope"], approved["unit_cost"]))
    header, lots, eligible, excluded = selection
    rate = _mills(approved["unit_cost"])
    captured = datetime.fromisoformat(header["evidence"]["captured_at"])
    cached = {r["fact"]["bl_inventory_id"]: r["fact"]
              for r in plan["sources"] if r["stream"] == CACHE}
    observations, prior = Counter(), Counter()
    for key, listing in eligible.items():
        lot = lots[key]
        if listing not in cached:
            state = "missing"
        elif datetime.fromisoformat(cached[listing]["last_refreshed_at"]) > captured:
            state = "after_capture"
        else:
            state = "same" if cached[listing]["quantity"] == lot["quantity"] else "different"
        observations[state] += lot["quantity"]
        prior["unknown" if lot["money"]["cost_per_unit"] is None else "recorded"] += lot["quantity"]

    positions, balances, seen = [], Counter(), set()
    declared = unknown = unlocated = 0
    for position in sorted(plan["positions"], key=lambda p: p["position_id"]):
        row = {k: position[k] for k in ("position_id", "lot", "placement", "location_id", "quantity")}
        key, units = row["lot"], row["quantity"]
        require(key in lots and row["position_id"] not in seen and type(units) is int and units > 0)
        seen.add(row["position_id"])
        balances[key] += units
        legacy = lots[key]["money"]["cost_per_unit"]
        if key in eligible:
            declared += units
            if row["placement"] is None:
                unlocated += units
            row.update(basis="owner_declared", unit_cost=approved["unit_cost"], extended_cost=_usd(rate * units))
        else:
            if legacy is None:
                unknown += units
            row.update(basis="source_only", unit_cost=None, extended_cost=None)
        positions.append(dict(row, legacy_unit_cost=legacy))
    require(all(balances[key] == lot["quantity"] for key, lot in lots.items()))
    total = header["controls"]["stock"]["recorded_units"]
    require(declared == approved["declared_units"] and declared + sum(excluded.values()) == total)
    controls = dict(recorded_units=total, declared_lots=len(eligible), declared_units=declared,
                    declared_amount=_usd(rate * declared), source_only_units=total - declared,
                    unknown_units=unknown, excluded_units=dict(excluded), legacy_units=dict(prior),
                    cache_comparison_units=dict(observations), unresolved_placement_units=unlocated)
    return dict(input_sha256=header["input_sha256"], plan_sha256=header["plan_sha256"],
                decision_sha256=decision.expected_sha256, scope=approved["scope"], currency="USD",
                unit_cost=approved["unit_cost"], positions=positions, positions_sha256=digest(positions),
                controls=controls, live_visibility_verified=False, posting_allowed=False, promotion_allowed=False,
                opening_allowed=False, replay_allowed=False, publish_allowed=False)


def cost_summary(report):
    """Only compact controls and digests belong in the operator report."""
    fields = {"input_sha256", "plan_sha256", "decision_sha256", "scope", "currency", "unit_cost",
              "positions_sha256", "controls", "live_visibility_verified", "posting_allowed",
              "promotion_allowed", "publish_allowed", "opening_allowed", "replay_allowed"}
    require(isinstance(report, dict) and report.keys() == fields | {"positions"})
    require(all(report[k] is False for k in fields if k.endswith("_allowed") or k == "live_visibility_verified"))
    return {key: report[key] for key in sorted(fields)}
