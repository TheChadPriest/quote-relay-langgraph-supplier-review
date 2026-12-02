"""Four LangGraph roles with a fan-out, a join, and branch-local recovery."""
import asyncio
import json
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from time import monotonic
from typing import TypedDict

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field, ValidationError

from .agents import AgentEngine
from .contracts import (
    AgentNote,
    BranchResult,
    Plan,
    PurchaseCase,
    QuoteDecision,
    Review,
    ReviewNote,
    RunRequest,
    Source,
)

FIXTURES = Path(__file__).with_name("fixtures")
MAX_ATTEMPTS = 2


class State(TypedDict):
    purchase: PurchaseCase
    plan: Plan
    cost: BranchResult
    delivery: BranchResult
    review: Review


class TransientDeliveryError(Exception):
    """An upstream delivery service is temporarily unavailable."""


class SnapshotUnavailable(Exception):
    """No valid backup evidence is available for the current case."""


class DeliverySnapshot(BaseModel):
    origin: str = Field(min_length=1)
    delivery_days: dict[str, int] = Field(min_length=1)


def sample_purchase() -> PurchaseCase:
    return PurchaseCase.model_validate_json((FIXTURES / "purchase.json").read_text())


class DeliverySource:
    """Adapter boundary for connecting an ERP or supplier portal."""

    def __init__(self, request: RunRequest):
        self.request = request

    async def primary(self, purchase: PurchaseCase, attempt: int) -> dict[str, int | None]:
        if self.request.purchase is None:
            await asyncio.sleep(0.55)
            scenario = self.request.scenario
            if scenario in {"fallback", "blocked"} or (scenario == "retry" and attempt == 1):
                raise TransientDeliveryError("Supplier portal returned a simulated HTTP 503.")
        return {quote.quote_id: quote.lead_days for quote in purchase.quotes}

    async def backup(self, purchase: PurchaseCase) -> dict[str, int]:
        if self.request.purchase is not None or self.request.scenario == "blocked":
            raise SnapshotUnavailable("No delivery snapshot is available for this case.")
        await asyncio.sleep(0.35)
        try:
            raw = await asyncio.to_thread((FIXTURES / "delivery_snapshot.json").read_text)
            snapshot = DeliverySnapshot.model_validate_json(raw, strict=True)
        except (OSError, ValidationError) as exc:
            raise SnapshotUnavailable("The delivery snapshot could not be read or validated.") from exc
        expected_ids = {quote.quote_id for quote in purchase.quotes}
        days = snapshot.delivery_days
        if days.keys() != expected_ids or any(not 1 <= day <= 3650 for day in days.values()):
            raise SnapshotUnavailable("The delivery snapshot does not match the quote set.")
        return days


def cost_facts(purchase: PurchaseCase) -> dict[str, str]:
    return {
        quote.quote_id: str(quote.unit_price * purchase.quantity + quote.freight)
        for quote in purchase.quotes
    }


def provisional_review(state: State) -> Review:
    purchase, cost, delivery = state["purchase"], state["cost"], state["delivery"]
    expected_costs = cost_facts(purchase)
    cost_verified = cost.source == "primary" and cost.facts == expected_costs
    delivery_verified = (
        delivery.source != "unavailable"
        and delivery.facts.keys() <= expected_costs.keys()
        and all(day is None or (type(day) is int and 1 <= day <= 3650) for day in delivery.facts.values())
    )
    plan_verified = all(value.strip() for value in state["plan"].model_dump().values())
    rows = []
    for quote in purchase.quotes:
        total = Decimal(expected_costs[quote.quote_id])
        lead_days = delivery.facts.get(quote.quote_id) if delivery_verified else None
        reasons = []
        if total > purchase.budget:
            reasons.append("Above budget")
        if isinstance(lead_days, int) and lead_days > purchase.max_lead_days:
            reasons.append("Misses delivery deadline")
        status = "excluded" if reasons else "eligible"
        if lead_days is None:
            reasons.append("Lead time unknown")
            if status == "eligible":
                status = "unverified"
        rows.append(QuoteDecision(
            quote_id=quote.quote_id, supplier=quote.supplier, total=total,
            lead_days=lead_days, status=status, reasons=reasons,
        ))

    eligible = [row for row in rows if row.status == "eligible"]
    leading = min(eligible, key=lambda row: (row.total, row.lead_days, row.quote_id), default=None)
    blockers = []
    if not plan_verified:
        blockers.append("The planner left a required assignment or review standard blank.")
    if not cost_verified:
        blockers.append("The cost analyst’s totals did not reconcile with the submitted quotes.")
    if not delivery_verified:
        blockers.append("Delivery evidence is unavailable or invalid.")
    if any(row.status == "unverified" for row in rows):
        blockers.append("At least one in-budget quote has unverified lead time.")
    if blockers:
        disposition = "human_review"
        summary = "Escalate this purchase for human review."
    elif leading:
        disposition = "recommend"
        summary = f"{leading.supplier} ({leading.quote_id}) is the lowest-cost quote that meets the budget and delivery deadline."
    else:
        disposition = "no_eligible_quote"
        summary = "No quote meets both the budget and delivery deadline."

    return Review(
        disposition=disposition,
        recommended_id=leading.quote_id if leading and not blockers else None,
        leading_id=leading.quote_id if leading else None,
        summary=summary,
        reasons=blockers,
        quotes=rows,
        agent_review=ReviewNote(
            planner=(
                "Both analyst assignments and the review standard are present."
                if plan_verified else "A required planning field is blank."
            ),
            cost=(
                "All quote totals reconcile with quantity, unit price and freight."
                if cost_verified else "The cost output failed reconciliation."
            ),
            delivery=(
                f"Checked delivery evidence from the {delivery.source} source after {delivery.attempts} attempt(s)."
                if delivery_verified else "Delivery evidence could not be verified."
            ),
            summary=summary,
            concerns=[],
        ),
    )


def build_graph(request: RunRequest, engine: AgentEngine, source: DeliverySource):
    start = monotonic()

    def emit(node: str, state: str, message: str, **details):
        get_stream_writer()({
            "type": "event", "node": node, "state": state, "message": message,
            "elapsed_ms": round((monotonic() - start) * 1000), **details,
        })

    async def draft(role, payload, baseline):
        result, degraded = await engine.draft(role, payload, baseline)
        if degraded:
            emit(role, "model_fallback", "Model output unavailable. Used the deterministic assessment.")
        return result

    async def planner(state: State):
        purchase = state["purchase"]
        emit("planner", "running", "Preparing the purchase review.")
        baseline = Plan(
            objective=f"Compare {len(purchase.quotes)} quotes for {purchase.quantity:,} {purchase.item}.",
            cost_assignment=f"Compute quoted total per supplier in {purchase.currency}: quantity × unit price + freight.",
            delivery_assignment=f"Verify supplier lead time against the {purchase.max_lead_days}-day limit.",
            review_standard=f"Apply the {purchase.currency} {purchase.budget} budget and delivery limit, then rank eligible quotes by total.",
        )
        if request.purchase is None:
            await asyncio.sleep(0.25)
        plan = await draft("planner", purchase.model_dump(mode="json"), baseline)
        emit("planner", "complete", "Assigned cost and delivery analysis.")
        return {"plan": plan}

    async def cost_analyst(state: State):
        purchase = state["purchase"]
        emit("cost", "running", "Calculating quote totals.")
        facts = cost_facts(purchase)
        if request.purchase is None:
            await asyncio.sleep(0.8)
        cheapest = min(facts, key=lambda quote_id: (Decimal(facts[quote_id]), quote_id))
        note = await draft("cost", {
            "assignment": state["plan"].cost_assignment, "currency": purchase.currency, "totals": facts,
        }, AgentNote(observation=f"{cheapest} has the lowest quoted total at {purchase.currency} {Decimal(facts[cheapest]):,f}."))
        emit("cost", "complete", f"Calculated totals for {len(facts)} quotes.")
        return {"cost": BranchResult(source="primary", attempts=1, facts=facts, observation=note.observation)}

    async def delivery_analyst(state: State):
        purchase = state["purchase"]
        provenance: Source = "primary"
        facts: dict[str, int | None] = {}
        primary_label = "submitted quote data" if request.purchase else "supplier portal"
        for attempt in range(1, MAX_ATTEMPTS + 1):
            emit("delivery", "running" if attempt == 1 else "retrying", f"Reading {primary_label}, attempt {attempt}.", attempt=attempt, source="primary")
            try:
                facts = await source.primary(purchase, attempt)
                break
            except TransientDeliveryError as exc:
                emit("delivery", "failed", str(exc), attempt=attempt, source="primary")
                if attempt < MAX_ATTEMPTS:
                    await asyncio.sleep(0.3)
        else:
            emit("delivery", "fallback", "Primary attempts exhausted. Checking the backup snapshot.", source="snapshot")
            try:
                facts = await source.backup(purchase)
                provenance = "snapshot"
            except SnapshotUnavailable as exc:
                emit("delivery", "failed", str(exc), source="snapshot")
                provenance = "unavailable"

        known = sum(value is not None for value in facts.values())
        note = await draft("delivery", {
            "assignment": state["plan"].delivery_assignment,
            "lead_days": facts, "source": provenance,
        }, AgentNote(observation=f"Found lead-time evidence for {known} of {len(purchase.quotes)} quotes."))
        if provenance == "unavailable":
            status, message = "blocked", "Delivery evidence unavailable. The reviewer will assess the partial results."
        elif provenance == "snapshot":
            status, message = "recovered", f"Recovered {known} lead times from the backup snapshot."
        elif attempt > 1:
            status, message = "recovered", f"The primary retry succeeded and returned {known} lead times."
        else:
            status, message = "complete", f"Read {known} lead times from the primary source."
        emit("delivery", status, message, source=provenance)
        return {"delivery": BranchResult(source=provenance, attempts=attempt, facts=facts, observation=note.observation)}

    async def reviewer(state: State):
        emit("reviewer", "running", "Auditing the planner and both analysts.")
        review = provisional_review(state)
        note = await draft("reviewer", {
            "plan": state["plan"].model_dump(),
            "cost": state["cost"].model_dump(),
            "delivery": state["delivery"].model_dump(),
            "provisional_review": review.model_dump(mode="json"),
        }, review.agent_review)
        review.agent_review = note
        if note.concerns:
            review.disposition = "human_review"
            review.recommended_id = None
            review.summary = "Escalate this purchase for human review."
            review.reasons.append("The reviewing agent raised material concerns about the upstream work.")
        emit("reviewer", "complete", review.summary, disposition=review.disposition)
        return {"review": review}

    graph = StateGraph(State)
    graph.add_node("planner", planner)
    graph.add_node("cost", cost_analyst)
    graph.add_node("delivery", delivery_analyst)
    graph.add_node("reviewer", reviewer)
    graph.add_edge(START, "planner")
    graph.add_edge("planner", "cost")
    graph.add_edge("planner", "delivery")
    graph.add_edge(["cost", "delivery"], "reviewer")
    graph.add_edge("reviewer", END)
    return graph.compile()


async def run_workflow(
    request: RunRequest, *, engine: AgentEngine | None = None, source: DeliverySource | None = None
) -> AsyncIterator[dict]:
    purchase = request.purchase or sample_purchase()
    graph = build_graph(request, engine or AgentEngine(request.mode), source or DeliverySource(request))
    final = None
    async for mode, payload in graph.astream({"purchase": purchase}, stream_mode=["custom", "values"], version="v1"):
        if mode == "custom":
            yield payload
        else:
            final = payload
    if final is None or "review" not in final:
        raise RuntimeError("The workflow ended before the reviewer produced a decision.")
    yield {
        "type": "result", "scenario": request.scenario, "mode": request.mode,
        **{key: value.model_dump(mode="json") for key, value in final.items()},
    }
