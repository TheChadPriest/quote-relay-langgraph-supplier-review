import asyncio
import json
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from quote_relay.agents import AgentEngine
from quote_relay.contracts import ReviewNote, RunRequest
from quote_relay.graph import run_workflow, sample_purchase
from quote_relay.web import app


def execute(request, **kwargs):
    async def collect():
        return [record async for record in run_workflow(request, **kwargs)]
    records = asyncio.run(collect())
    return records[:-1], records[-1]


@pytest.mark.parametrize(
    "scenario, source, attempts, failures, disposition",
    [
        ("normal", "primary", 1, 0, "recommend"),
        ("retry", "primary", 2, 1, "recommend"),
        ("fallback", "snapshot", 2, 2, "recommend"),
        ("blocked", "unavailable", 2, 3, "human_review"),
    ],
)
def test_recovery_scenarios(scenario, source, attempts, failures, disposition):
    trace, result = execute(RunRequest(scenario=scenario))
    assert result["delivery"]["source"] == source
    assert result["delivery"]["attempts"] == attempts
    assert result["review"]["disposition"] == disposition
    assert result["review"]["recommended_id"] == ("Q-101" if disposition == "recommend" else None)

    steps = [(entry["node"], entry["state"]) for entry in trace]
    assert steps.count(("delivery", "failed")) == failures
    terminal_delivery = {"normal": "complete", "retry": "recovered", "fallback": "recovered", "blocked": "blocked"}
    assert steps.index(("planner", "complete")) < min(steps.index(("cost", "running")), steps.index(("delivery", "running")))
    assert steps.index(("delivery", "running")) < steps.index(("cost", "complete"))
    assert steps.index(("cost", "running")) < steps.index(("delivery", terminal_delivery[scenario]))
    assert steps.index(("reviewer", "running")) > max(
        steps.index(("cost", "complete")), steps.index(("delivery", terminal_delivery[scenario])),
    )
    assert steps.count(("cost", "running")) == 1
    assert steps.count(("reviewer", "running")) == 1


def test_lowest_cost_supplier_is_excluded_when_it_misses_deadline():
    _, result = execute(RunRequest(scenario="normal", purchase=sample_purchase()))
    quotes = {entry["quote_id"]: entry for entry in result["review"]["quotes"]}
    assert Decimal(quotes["Q-102"]["total"]) < Decimal(quotes["Q-101"]["total"])
    assert quotes["Q-102"]["reasons"] == ["Misses delivery deadline"]
    assert result["review"]["recommended_id"] == "Q-101"


def test_partial_evidence_holds_recommendation():
    purchase = sample_purchase()
    purchase.quotes[1].lead_days = None
    _, result = execute(RunRequest(scenario="normal", purchase=purchase))
    assert result["review"]["disposition"] == "human_review"
    assert result["review"]["leading_id"] == "Q-101"
    assert result["review"]["recommended_id"] is None


def test_every_quote_over_budget_produces_no_eligible_quote():
    purchase = sample_purchase()
    purchase.budget = Decimal("1900")
    _, result = execute(RunRequest(scenario="normal", purchase=purchase))
    assert result["review"]["disposition"] == "no_eligible_quote"


def test_invalid_snapshot_remains_blocked(tmp_path, monkeypatch):
    from quote_relay import graph

    purchase = sample_purchase()
    (tmp_path / "purchase.json").write_text(purchase.model_dump_json(), encoding="utf-8")
    (tmp_path / "delivery_snapshot.json").write_text(
        '{"origin":"fixture","delivery_days":{"Q-101":12}}', encoding="utf-8"
    )
    monkeypatch.setattr(graph, "FIXTURES", tmp_path)
    trace, result = execute(RunRequest(scenario="fallback"))
    assert result["review"]["disposition"] == "human_review"
    assert result["delivery"]["source"] == "unavailable"
    assert any("does not match" in entry["message"] for entry in trace)


def test_reviewer_can_raise_a_concern_but_cannot_select_a_supplier():
    class ConcernEngine:
        async def draft(self, role, payload, baseline):
            if role == "reviewer":
                return ReviewNote(
                    planner="Reviewed", cost="Reviewed", delivery="Reviewed",
                    summary="Prefer a different supplier.", concerns=["Check missing purchase terms."],
                ), False
            return baseline, False

    _, result = execute(
        RunRequest(scenario="normal", purchase=sample_purchase()),
        engine=ConcernEngine(),
    )
    assert result["review"]["disposition"] == "human_review"
    assert result["review"]["recommended_id"] is None


def test_malformed_model_response_uses_offline_assessment(monkeypatch):
    engine = AgentEngine("offline")

    class InvalidModel:
        def with_structured_output(self, *_args, **_kwargs):
            return self

        async def ainvoke(self, _messages):
            return {"unexpected": "shape"}

    monkeypatch.setattr(engine, "model", InvalidModel())
    trace, result = execute(RunRequest(scenario="normal", purchase=sample_purchase()), engine=engine)
    assert {entry["node"] for entry in trace if entry["state"] == "model_fallback"} == {
        "planner", "cost", "delivery", "reviewer",
    }
    assert result["review"]["recommended_id"] == "Q-101"


def test_api_validation_and_stream(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        sample = client.get("/api/sample").json()
        assert sample["llm_available"] is False
        assert client.post("/api/run", json={"mode": "llm"}).status_code == 400
        assert client.post("/api/run", json={"purchase": sample["purchase"]}).status_code == 422
        duplicate = sample_purchase().model_dump(mode="json")
        duplicate["quotes"][1]["quote_id"] = duplicate["quotes"][0]["quote_id"]
        assert client.post("/api/run", json={"scenario": "normal", "purchase": duplicate}).status_code == 422
        response = client.post("/api/run", json={"scenario": "normal", "purchase": sample["purchase"]})
        assert response.headers["content-type"].startswith("application/x-ndjson")
        records = [json.loads(line) for line in response.text.splitlines()]
        assert records[0]["type"] == "event"
        assert records[-1]["review"]["recommended_id"] == "Q-101"
