# Quote Relay — Multi-Agent Supplier Quote Review with LangGraph

**A supplier quote review workflow built with LangGraph, with live visibility into parallel work, retries, and recovery.**

A purchasing team can submit 2–20 quotes in a common currency and receive a recommendation, a hold for human review, or a finding that none of the quotes meet the requirements. The dashboard shows the plan, parallel analyst activity, evidence sources, and a review of all three upstream roles. An audit download captures the inputs, outputs, and event history.

## Run locally

Requires Python 3.11 or newer. From the project directory:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install .
quote-relay serve
```

On Windows, activate the environment in PowerShell with the command below, then run the same install and serve commands.

```powershell
.\.venv\Scripts\Activate.ps1
```

Open [http://localhost:8000](http://localhost:8000). Select **Recover from backup**, click **Run workflow**, and watch the execution trace. Offline mode works without an API key.

| Demo scenario | What you'll see | Outcome |
| --- | --- | --- |
| Clean run | Both analysts read their primary evidence | Recommend Q-101 |
| Recover on retry | A simulated HTTP 503 triggers a single retry | Recommend Q-101 |
| Recover from backup | Both delivery calls fail. A validated snapshot supplies the lead times. | Recommend Q-101 |
| Escalate missing evidence | Both delivery calls fail and the snapshot is unavailable | Human review |

In the sample, Acorn Industrial offers the cheapest quote at USD 1,980 with a 21-day lead time. The deadline is 15 days, so the reviewer recommends Northline Packaging at USD 2,190 with a 12-day lead time.

The command line emits the same newline-delimited JSON events and decision as the dashboard:

```bash
quote-relay run --scenario fallback
quote-relay run --scenario blocked
quote-relay run --purchase quote_relay/fixtures/purchase.json
```

## How it works

```mermaid
flowchart TD
    P["Planner"] --> C["Cost analyst"]
    P --> D["Delivery analyst"]
    D --> Q{"Evidence available?"}
    Q -->|Primary, retry, or snapshot| V["Verified delivery result"]
    Q -->|Exhausted| U["Unavailable delivery result"]
    C --> R["Reviewer"]
    V --> R
    U --> R
```

- **Planner** turns the purchase requirements into two assignments and a review standard.
- **Cost analyst** calculates each quote total with `Decimal` using quantity × unit price + freight.
- **Delivery analyst** reads lead times. For a transient source failure it retries once after a short delay, then tries a validated snapshot. If both sources fail, it returns an unavailable result and records why. The cost analyst's result is retained.
- **Reviewer** waits for both analysts through one LangGraph join. It checks the planner's assignments, reconciles cost totals against the inputs, checks coverage and provenance of delivery evidence, then applies the budget and deadline. It ranks eligible quotes by total, then shortest lead time, then quote ID. Missing lead time on an in-budget quote holds the recommendation for review.

The dashboard renders actual LangGraph custom events. Sample delays make branch overlap easy to see. The retry targets only the delivery data read. Source errors, attempts, fallback and provenance appear in the exported audit.

### Optional model mode

Set `OPENAI_API_KEY` in your terminal before launching the server. Set `OPENAI_MODEL` to override the default model, `gpt-4.1-mini`. Select **OpenAI · structured output** in the dashboard, or pass `--mode llm` to the CLI.

All four roles then use structured model responses for the plan, analyst notes, and review. The reviewer can flag a material concern and hold the result. Decimal totals, eligibility, and the recommended supplier ID are computed in code. A handled model error or malformed response records a model fallback event and uses the deterministic assessment. Model mode sends the case and relevant intermediate outputs to your configured OpenAI model.

## Adapt it to a business

1. Open the [sample case](quote_relay/fixtures/purchase.json) and substitute the item, order quantity, currency, budget, max lead time, and supplier quotes. Use decimal strings for money and `null` for an unknown lead time. Paste the result into **Custom purchase JSON**, use the CLI, or submit it through the API.
2. For an internal integration, call `POST /api/run` with `{"scenario":"normal","purchase":{...}}`. The stream emits `event` records followed by a terminal `result` or `error`. Find the request schema at [`/docs`](http://localhost:8000/docs) while the app is running.
3. To connect an ERP or supplier portal, implement the [delivery source adapter](quote_relay/graph.py) and pass it to `run_workflow`. Map transient upstream failures to `TransientDeliveryError`. If you supply a backup, check that it belongs to the same purchase and enforce your organization's freshness policy before accepting it.

This is a local procurement prototype. It compares quotes in one supplied currency and includes only unit price and freight. Normalize currency, taxes, duties, and other commercial terms upstream if your purchase needs them. A recommendation is an input to a purchasing decision. Add authentication, persistence, and request limits before exposing the API to a shared network.

## Verify

```bash
python -m pip install '.[test]'
python -m pytest -q
```

The tests cover parallel execution and join order, all four scenarios, a mismatched backup, missing evidence, the lowest-cost quote missing the deadline, a reviewer escalation, malformed model output, and API input validation. GitHub Actions runs the suite on Python 3.11 and 3.12 when the project is pushed.

## Portfolio

**Suggested repository description**  
LangGraph supplier quote review with parallel analysis, bounded retries, snapshot recovery, and a live audit trace.

**Suggested résumé bullet**  
Built a four-agent LangGraph procurement workflow with parallel quote analysis, bounded retries, snapshot fallback, and a human-review gate. Exposed execution traces and evidence through a FastAPI dashboard and audit export.

For a short walkthrough, run **Recover from backup** first. Point out the cost branch completing while delivery retries, then show the snapshot source and the reviewer’s decision. Switch to **Escalate missing evidence** to demonstrate the same workflow holding the purchase when recovery is exhausted.

## License

MIT. See [LICENSE](LICENSE).
