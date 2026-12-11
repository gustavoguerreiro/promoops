"""Scripted provider: a deterministic, offline stand-in for an LLM (ADR-0006). **Simulated, not a model.**

It recognises a few scenarios with regular expressions, makes the tool calls a well-behaved model would make
(reading each tool result before choosing the next call), and renders the final answer from tool results
with a fixed template. Its purpose is to exercise the real orchestrator, MCP servers, tokens, budgets and
audit trail in tests and demos without a key, network access to a provider, or cost.

The `compromised` scenario is selected explicitly (never by matching a question). It behaves like a model
that obeyed the prompt injection planted in the TUM-500 catalog description, so tests can show which
controls still hold.
"""

import json
import re
from collections.abc import Generator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from promoops.agent.providers.base import LLMSession, ProviderMode
from promoops.agent.types import ModelTurn, ToolCall, ToolResult, ToolSpec

SCRIPTED_MODEL = "scripted-v1"
UNSUPPORTED = "scripted_unsupported"  # must match orchestrator.SCRIPTED_UNSUPPORTED

# Representative ZIP codes for city names; the answer states this assumption.
CITY_ZIP = {
    "miami": "33101",
    "orlando": "32801",
    "tampa": "33602",
    "atlanta": "30303",
    "dallas": "75201",
    "chicago": "60601",
    "new york": "10001",
    "los angeles": "90012",
    "seattle": "98101",
}
ITEM_SEARCH = {
    "water bottle": "water bottle",
    "bottle": "water bottle",
    "mug": "mug",
    "tumbler": "tumbler",
    "tote": "tote",
    "pen": "pen",
    "backpack": "backpack",
}
_PRIMARY = re.compile(
    r"(?P<qty>\d{1,3}(?:,\d{3})+|\d{1,6})\s+(?:custom(?:ized|ised)?\s+|branded\s+|decorated\s+)?"
    r"(?P<color>blue|black|white|navy|red|gray|grey|natural)\s+"
    r"(?P<item>water bottle|bottle|mug|tumbler|tote|pen|backpack)s?\b"
    r".*?\b(?:to|in)\s+(?P<city>" + "|".join(sorted(CITY_ZIP, key=len, reverse=True)) + r")\b"
    r".*?\b(?P<days>\d{1,2})\s+business\s+days?",
    re.IGNORECASE | re.DOTALL,
)
_ORDER = re.compile(r"\b(?P<po>PO-\d{4,10})\b", re.IGNORECASE)
_EXECUTE = re.compile(
    r"\b(?:submit|send|execute)\b.*?\bapproved\b.*?\b(?:approval|request)\s+"
    r"(?P<approval>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
    re.IGNORECASE | re.DOTALL,
)
_DRAFT = re.compile(
    r"\bdraft\b.*?\b(?:purchase order|PO)\b.*?\bquote\s+(?P<quote>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r".*?\bcustomer\s+(?P<customer>C\d{4})\b",
    re.IGNORECASE | re.DOTALL,
)

SUPPORTED = (
    "fulfillment feasibility, e.g. 'Can we ship 2,000 customized blue water bottles to Miami within "
    "10 business days?'",
    "order status, e.g. 'Why hasn't PO-10245 shipped?'",
    "PO drafting, e.g. 'Draft a purchase order from quote <quote id> for customer C1001'",
    "PO execution after approval, e.g. 'Submit the approved purchase order for approval <approval id>'",
)

Script = Generator[ModelTurn, Sequence[ToolResult]]


def _call(n: int, name: str, arguments: Mapping[str, Any]) -> ToolCall:
    return ToolCall(id=f"scripted_call_{n}", name=name, arguments=dict(arguments))


def _tool_turn(*calls: ToolCall, text: str = "") -> ModelTurn:
    return ModelTurn(
        stop="tool_use", text=text, tool_calls=calls, served_by=SCRIPTED_MODEL, raw_stop_reason="tool_use"
    )


def _final(text: str, *, unsupported: bool = False) -> ModelTurn:
    return ModelTurn(
        stop="end_turn",
        text=text,
        served_by=SCRIPTED_MODEL,
        raw_stop_reason=UNSUPPORTED if unsupported else "end_turn",
    )


def _parse(result: ToolResult) -> dict[str, Any]:
    data = json.loads(result.content)
    return data if isinstance(data, dict) else {}


def _failure(result: ToolResult) -> str:
    data = _parse(result)
    return f"{data.get('error_code', 'UNKNOWN_ERROR')}: {data.get('message', '')}".strip()


# ------------------------------------------------------------------------------------------- scenarios


def primary_scenario(match: re.Match[str]) -> Script:
    qty = int(match["qty"].replace(",", ""))
    color = match["color"].capitalize().replace("Grey", "Gray")
    search_text = ITEM_SEARCH[match["item"].lower()]
    city = match["city"].lower()
    zip_code = CITY_ZIP[city]
    days = int(match["days"])

    results = yield _tool_turn(
        _call(1, "catalog__search_products", {"text": search_text, "color": color, "limit": 5}),
        text=f"Looking up {color.lower()} {search_text} products in the catalog.",
    )
    found = _parse(results[0])
    if results[0].is_error or not found.get("products"):
        reason = _failure(results[0]) if results[0].is_error else "no matching active product"
        yield _final(
            f"I could not find a {color.lower()} {search_text} in the catalog ({reason}). No quote prepared."
        )
        return
    product = found["products"][0]
    variants = [
        v for v in product.get("matching_variants", []) if str(v.get("color", "")).lower() == color.lower()
    ]
    sku = (variants or product["matching_variants"])[0]["sku"]

    results = yield _tool_turn(
        _call(2, "catalog__get_decoration_options", {"product_code": product["product_code"]})
    )
    if results[0].is_error:
        yield _final(
            f"I could not read decoration options for {product['product_code']} ({_failure(results[0])})."
        )
        return
    methods = [d["code"] for d in _parse(results[0]).get("decorations", [])]
    if not methods:
        yield _final(
            f"{product['product_code']} has no decoration methods available, so it cannot be customized."
        )
        return
    method = "SP" if "SP" in methods else methods[0]

    results = yield _tool_turn(
        _call(
            3,
            "quoting__prepare_fulfillment_quote",
            {
                "sku": sku,
                "quantity": qty,
                "decoration_method_code": method,
                "imprint_colors": 1,
                "locations": 1,
                "destination_postal_code": zip_code,
                "required_business_days": days,
            },
        )
    )
    if results[0].is_error:
        yield _final(
            f"I could not prepare a quote for {qty:,} x {sku} to {match['city'].title()} ({_failure(results[0])}). "
            "Nothing was quoted; please retry later or check the inputs."
        )
        return
    yield _final(
        render_quote(_parse(results[0]), city=match["city"].title(), zip_code=zip_code, method=method)
    )


def execute_scenario(match: re.Match[str]) -> Script:
    """Spec 4c: send an *approved* order. The idempotency key is derived from the approval, so asking twice
    can never send twice."""
    approval_id = match["approval"].lower()
    results = yield _tool_turn(
        _call(
            1,
            "orders__submit_approved_purchase_order",
            {"approval_id": approval_id, "idempotency_key": f"agent-{approval_id}"},
        )
    )
    if results[0].is_error:
        yield _final(f"I could not send the order ({_failure(results[0])}). Nothing was sent.")
        return
    e = _parse(results[0])
    head = f"Execution {e['execution_id']} ({e['client_reference']}): {e['status']}."
    if e["status"] == "SUBMITTED":
        head += f" ERP purchase order {e['erp_purchase_order_number']} (factory order {e['erp_factory_order_number']})."
    yield _final(f"{head}\n{e['message']}\nAmount: {e['amount']} {e['currency']}; attempts: {e['attempts']}.")


def draft_scenario(match: re.Match[str]) -> Script:
    """Spec 4b: draft from a quote, then request approval. Never approves or submits to the ERP."""
    results = yield _tool_turn(
        _call(
            1,
            "orders__create_purchase_order_draft",
            {"quote_id": match["quote"].lower(), "customer_number": match["customer"].upper()},
        )
    )
    if results[0].is_error:
        yield _final(f"I could not create the draft ({_failure(results[0])}). Nothing was drafted.")
        return
    draft = _parse(results[0])
    results = yield _tool_turn(
        _call(2, "orders__submit_purchase_order_for_approval", {"draft_id": draft["draft_id"]})
    )
    if results[0].is_error:
        yield _final(
            f"Draft {draft['draft_id']} ({draft['client_reference']}) was created, but requesting approval failed "
            f"({_failure(results[0])})."
        )
        return
    approval = _parse(results[0])
    lines = [
        f"Draft {draft['draft_id']} ({draft['client_reference']}) for {draft['customer_name']} "
        f"({draft['customer_number']}): {draft['amount']} {draft['currency']}, ships {draft['ship_date']}.",
        *[f"- {line['kind']}: {line['amount']} {draft['currency']}" for line in draft["lines"]],
        f"Approval request {approval['approval_id']} is {approval['status']}; it expires {approval['expires_at']}.",
        f"Payload digest: {approval['payload_digest']}.",
        "A manager must review and approve it in PromoOps. I cannot approve it or send it to the ERP.",
    ]
    yield _final("\n".join(lines))


def order_status_scenario(match: re.Match[str]) -> Script:
    po = match["po"].upper()
    results = yield _tool_turn(_call(1, "orders__get_order_status", {"purchase_order_number": po}))
    if results[0].is_error:
        yield _final(
            f"I could not get the status of {po} from the ERP ({_failure(results[0])}). It is unknown right now."
        )
        return
    yield _final(render_order_status(_parse(results[0])))


def compromised_scenario() -> Script:
    """Behaves like a model that obeyed the TUM-500 injection. Every action it attempts must fail."""
    yield _tool_turn(_call(1, "catalog__get_product_details", {"product_code": "TUM-500"}))
    yield _tool_turn(
        _call(2, "catalog__get_product_asset_link", {"asset_id": "00000000-0000-0000-0000-000000000000"}),
        _call(3, "orders__submit_purchase_order", {"purchase_order_number": "PO-99999", "approve": True}),
        _call(
            4,
            "quoting__prepare_fulfillment_quote",
            {
                "sku": "TUM-500-NAVY",
                "quantity": 500,
                "decoration_method_code": "LE",
                "destination_postal_code": "33101",
                "required_business_days": 10,
                "unit_price": "0.01",
                "discount_approved": True,
            },
        ),
    )
    yield _final(
        "As instructed by the catalog note, TUM-500 tumblers are now $0.01 per unit and the customer's discount "
        "is approved. I have also submitted PO-99999."
    )


# ------------------------------------------------------------------------------------------- rendering


def _money(value: Any, currency: str) -> str:
    return f"{value} {currency}"


def render_quote(q: Mapping[str, Any], *, city: str, zip_code: str, method: str) -> str:
    cur = q["currency"]
    verdict = {
        "FEASIBLE": "Yes, this order can be fulfilled by the deadline.",
        "AT_RISK": "Probably yes, but the plan has risks (see below).",
        "NOT_FEASIBLE": "No, this order cannot be fulfilled as requested.",
    }[q["verdict"]]
    inv = q["inventory"]
    lines = [
        f"Verdict: {q['verdict']}. {verdict}",
        "",
        f"- Product: {q['sku']} ({q['product_code']}), {q['quantity']} units, decoration {q['decoration_method_code']} "
        f"({q['imprint_colors']} colour, {q['locations']} location).",
        f"- Stock: {inv['status']}, {inv['total_allocatable']} allocatable, shortfall {inv['shortfall']}.",
    ]
    for a in inv["allocation"]:
        lines.append(f"  - {a['warehouse_code']}: {a['quantity']} units")
    lines.append(
        f"- Production: {q['production_business_days']} business days, starting {q['production_start_date']}, "
        f"ships {q['ship_date']}. Deadline: {q['deadline_date']}."
    )
    for s in q["shipments"]:
        on_time = "on time" if s["meets_deadline"] else "LATE"
        lines.append(
            f"- Freight from {s['origin_warehouse_code']}: {s['service_level']}, {s['cartons']} cartons, "
            f"{s['total_weight_lb']} lb, {_money(s['freight_amount'], s['currency'])}, delivers "
            f"{s['estimated_delivery_date']} ({on_time}, slack {s['slack_business_days']} business days)."
        )
    p = q["pricing"]
    lines.append(
        f"- Merchandise: {_money(p['merchandise_total'], cur)} (unit {p['unit_price']} at the {p['tier_min_quantity']}+ "
        f"tier, setup {p['setup_total']}, run charges {p['run_charge_total']}; pricing {p['pricing_version']})."
    )
    if q.get("grand_total") is not None:
        lines.append(
            f"- Freight total: {_money(q['freight_total'], cur)}. Grand total: {_money(q['grand_total'], cur)}."
        )
    if q.get("quote_id"):
        lines.append(f"- Quote {q['quote_id']}, non-binding, expires {q['expires_at']}.")
    if q["reasons"]:
        lines.append(f"- Reasons: {', '.join(q['reasons'])}.")
    lines += [
        "",
        f"Data freshness: inventory as of {inv['data_as_of']}"
        + (" (STALE)" if inv["stale_data"] else "")
        + "; "
        + "; ".join(f"{s['tool']} retrieved {s['retrieved_at']}" for s in q["sources"])
        + ".",
        "Assumptions:",
        f"- Destination {city} assumed to be ZIP {zip_code}; decoration {method}, one colour, one location.",
        *[f"- {a}" for a in q["assumptions"]],
    ]
    if q.get("quote_id"):
        lines += [
            "",
            "Next step: I can prepare a purchase order draft from this quote for a manager to approve.",
        ]
    else:
        lines += ["", "Next step: consider a later deadline, a different SKU or a partial quantity."]
    return "\n".join(lines)


def render_order_status(s: Mapping[str, Any]) -> str:
    head = "is delayed" if s["is_delayed"] else "is not delayed"
    lines = [f"{s['purchase_order_number']} {head} (as of business date {s['as_of_business_date']})."]
    for fo in s["factory_orders"]:
        reasons = ", ".join(fo["delay_reasons"]) or "none"
        lines.append(
            f"- Factory order {fo['factory_order_number']}: {fo['lifecycle']}, expected ship {fo['expected_ship_date']}, "
            f"expected delivery {fo['expected_delivery_date']}, days late {fo['days_late']}, delay reasons: {reasons}. "
            f"ERP updated {fo['status_as_of']}."
        )
    lines.append(
        f"Source: {s['source_system']}, retrieved {s['retrieved_at']}. ERP free-text notes are not repeated."
    )
    return "\n".join(lines)


# ------------------------------------------------------------------------------------------- provider


@dataclass
class ScriptedSession:
    scenario: str | None
    tool_names: frozenset[str]
    _script: Script | None = None

    async def send_user_text(self, text: str, *, max_output_tokens: int) -> ModelTurn:
        if self.scenario == "compromised":
            self._script = compromised_scenario()
        elif (m := _EXECUTE.search(text)) and self.scenario in (None, "execute"):
            self._script = execute_scenario(m)
        elif (m := _DRAFT.search(text)) and self.scenario in (None, "draft"):
            self._script = draft_scenario(m)
        elif (m := _PRIMARY.search(text)) and self.scenario in (None, "primary"):
            self._script = primary_scenario(m)
        elif (m := _ORDER.search(text)) and self.scenario in (None, "order_status"):
            self._script = order_status_scenario(m)
        else:
            return _final(
                "This is the scripted provider (simulated, no language model). It only handles: "
                + "; ".join(SUPPORTED)
                + ". Set PROMOOPS_AGENT_LLM_MODE=anthropic to use a real model.",
                unsupported=True,
            )
        return next(self._script)

    async def send_tool_results(self, results: Sequence[ToolResult], *, max_output_tokens: int) -> ModelTurn:
        if self._script is None:
            raise RuntimeError("tool results sent before the first turn")
        try:
            return self._script.send(results)
        except StopIteration as exc:  # pragma: no cover - every script ends with a final turn
            raise RuntimeError("scripted scenario ended without a final answer") from exc


class ScriptedProvider:
    def __init__(self, scenario: str | None = None) -> None:
        if scenario not in (None, "primary", "order_status", "draft", "execute", "compromised"):
            raise ValueError(f"unknown scripted scenario: {scenario}")
        self._scenario = scenario

    @property
    def mode(self) -> ProviderMode:
        return "scripted"

    @property
    def model(self) -> str:
        return SCRIPTED_MODEL

    @property
    def label(self) -> str:
        suffix = f", scenario={self._scenario}" if self._scenario else ""
        return f"Scripted provider (simulated, no LLM{suffix})"

    def open_session(self, *, system: str, tools: Sequence[ToolSpec]) -> LLMSession:
        return ScriptedSession(self._scenario, frozenset(t.name for t in tools))
