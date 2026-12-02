const byId = (id) => document.getElementById(id);
const form = byId("run-form");
const dataset = byId("dataset");
const scenario = byId("scenario");
const mode = byId("mode");
const runButton = byId("run");
const download = byId("download");
const error = byId("error");
const events = byId("events");
const nodes = [...document.querySelectorAll("[data-node]")];

const names = { planner: "Planner", cost: "Cost analyst", delivery: "Delivery analyst", reviewer: "Reviewer" };
const statuses = {
  running: "Running", complete: "Complete", failed: "Failed", retrying: "Retrying",
  fallback: "Using backup", recovered: "Recovered", blocked: "Blocked", model_fallback: "Model fallback",
};
const scenarios = {
  normal: "Both analysts use the primary evidence.",
  retry: "The first portal request fails. The second succeeds.",
  fallback: "Both portal attempts fail. The delivery analyst checks the saved snapshot.",
  blocked: "The portal and snapshot are unavailable. The reviewer escalates the decision.",
};
const decisions = { recommend: "Recommended", human_review: "Human review", no_eligible_quote: "No eligible quote" };
const assessments = { eligible: "Eligible", excluded: "Excluded", unverified: "Unverified" };

let report;
let trace;

function element(tag, content, className) {
  const item = document.createElement(tag);
  if (content !== undefined) item.textContent = content;
  if (className) item.className = className;
  return item;
}

function showError(message) {
  error.textContent = message;
  error.hidden = false;
}

function money(value, currency) {
  return new Intl.NumberFormat(undefined, {
    style: "currency", currency, currencyDisplay: "code", maximumFractionDigits: 4,
  }).format(value);
}

function updateControls() {
  const custom = dataset.value === "custom";
  byId("json-field").hidden = !custom;
  byId("sample-summary").hidden = custom;
  scenario.disabled = custom;
  byId("scenario-help").textContent = custom ? "Custom cases use the submitted lead times." : scenarios[scenario.value];
  byId("mode-help").textContent = mode.value === "llm"
    ? "Sends the supplied case and agent outputs to the configured OpenAI model."
    : "Runs locally without an API key.";
}

function reset() {
  report = undefined;
  trace = [];
  events.replaceChildren();
  byId("event-count").textContent = "0 events";
  byId("report").hidden = true;
  download.hidden = true;
  error.hidden = true;
  byId("trace-empty").hidden = false;
  byId("trace-empty").textContent = "Waiting for the planner…";
  for (const node of nodes) {
    delete node.dataset.status;
    node.querySelector(".node-state").textContent = "Waiting";
  }
}

function renderEvent(entry) {
  trace.push(entry);
  byId("trace-empty").hidden = true;
  byId("event-count").textContent = `${trace.length} ${trace.length === 1 ? "event" : "events"}`;
  const row = element("li", undefined, "event");
  const message = element("span", entry.message, "message");
  if (entry.source) message.append(element("span", ` · ${entry.source}`, "source"));
  row.append(
    element("time", `${(entry.elapsed_ms / 1000).toFixed(2)}s`),
    element("span", names[entry.node]),
    element("span", statuses[entry.state], `state ${entry.state}`),
    message,
  );
  events.append(row);
  const node = nodes.find((item) => item.dataset.node === entry.node);
  if (node && entry.state !== "model_fallback") {
    node.dataset.status = entry.state;
    node.querySelector(".node-state").textContent = statuses[entry.state];
  }
}

function labeled(label, value) {
  const row = element("p");
  row.append(element("strong", label), document.createTextNode(value));
  return row;
}

function renderReport(result) {
  report = result;
  const { review, purchase, plan, cost, delivery } = result;
  byId("summary").textContent = review.summary;
  byId("verdict").textContent = decisions[review.disposition];
  const reviewer = review.agent_review;
  const notes = [...review.reasons, ...reviewer.concerns];
  byId("reasons").replaceChildren(...notes.map((message) => element("li", message)));
  byId("reasons").hidden = notes.length === 0;

  byId("quotes").replaceChildren(...review.quotes.map((quote) => {
    const row = element("tr");
    const supplier = element("td", quote.supplier);
    supplier.append(element("small", quote.quote_id));
    const status = review.recommended_id === quote.quote_id ? "Recommended" : assessments[quote.status];
    const assessment = element("td", status);
    if (quote.reasons.length) assessment.append(element("small", quote.reasons.join(" · ")));
    row.append(
      supplier,
      element("td", money(quote.total, purchase.currency)),
      element("td", quote.lead_days === null ? "Unknown" : `${quote.lead_days} days`),
      assessment,
    );
    return row;
  }));
  const reviews = [labeled("Planner", reviewer.planner), labeled("Cost analyst", reviewer.cost), labeled("Delivery analyst", reviewer.delivery)];
  if (reviewer.summary !== review.summary) reviews.push(labeled("Reviewer notes", reviewer.summary));
  byId("assessments").replaceChildren(...reviews);
  byId("upstream").replaceChildren(
    labeled("Objective", plan.objective), labeled("Cost assignment", plan.cost_assignment),
    labeled("Delivery assignment", plan.delivery_assignment), labeled("Review standard", plan.review_standard),
    labeled("Cost observation", cost.observation), labeled("Delivery observation", delivery.observation),
  );
  byId("report").hidden = false;
  byId("run-status").textContent = "Finished";
  download.hidden = false;
}

async function readRun(response) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = "";
  function handle(line) {
    if (!line.trim()) return;
    const record = JSON.parse(line);
    if (record.type === "event") renderEvent(record);
    if (record.type === "result") renderReport(record);
    if (record.type === "error") throw new Error(record.message);
  }
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      const lines = (pending + value).split("\n");
      pending = lines.pop();
      lines.forEach(handle);
    }
    handle(pending);
    if (!report) throw new Error("The stream ended before a final decision arrived.");
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const payload = { mode: mode.value, scenario: scenario.value };
  if (dataset.value === "custom") {
    payload.scenario = "normal";
    try {
      payload.purchase = JSON.parse(byId("purchase").value);
      if (!payload.purchase || typeof payload.purchase !== "object" || Array.isArray(payload.purchase)) {
        throw new Error("Expected a purchase object.");
      }
    } catch {
      showError("Enter a valid purchase JSON object.");
      return;
    }
  }
  reset();
  const controls = [runButton, scenario, dataset, mode, byId("purchase")];
  controls.forEach((control) => { control.disabled = true; });
  byId("run-status").textContent = "Running";
  try {
    const response = await fetch("/api/run", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
    });
    if (!response.ok) {
      const { detail } = await response.json();
      const message = Array.isArray(detail)
        ? detail.map((item) => `${item.loc.slice(1).join(".")}: ${item.msg}`).join(" ")
        : detail;
      throw new Error(message || "The review could not start.");
    }
    await readRun(response);
  } catch (problem) {
    showError(problem.message);
    byId("run-status").textContent = "Stopped";
    if (!trace.length) byId("trace-empty").textContent = "The workflow did not start.";
  } finally {
    controls.forEach((control) => { control.disabled = false; });
    updateControls();
  }
});

for (const control of [dataset, scenario, mode]) control.addEventListener("change", updateControls);
download.addEventListener("click", () => {
  const data = new Blob([JSON.stringify({ ...report, trace }, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(data);
  const link = document.createElement("a");
  link.href = url;
  link.download = "quote-relay-audit.json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});

try {
  const response = await fetch("/api/sample");
  if (!response.ok) throw new Error("Sample unavailable.");
  const { purchase, llm_available: llmAvailable } = await response.json();
  byId("purchase").value = JSON.stringify(purchase, null, 2);
  for (const [label, value] of Object.entries({
    Quantity: purchase.quantity.toLocaleString(),
    Budget: money(purchase.budget, purchase.currency),
    "Lead-time limit": `${purchase.max_lead_days} days`,
  })) {
    const row = element("div");
    row.append(element("span", label), element("strong", value));
    byId("sample-summary").append(row);
  }
  mode.options[1].disabled = !llmAvailable;
  runButton.disabled = false;
} catch {
  showError("Could not load the sample. Reload to reconnect to the server.");
}
updateControls();
