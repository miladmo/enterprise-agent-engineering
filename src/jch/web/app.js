"use strict";
const $ = id => document.getElementById(id);
let token = "", snapshot = null, busy = false;
const label = value => String(value || "").replaceAll("_", " ");
function text(id, value) { $(id).textContent = value; }
function node(tag, value, cls) { const el = document.createElement(tag); if (value !== undefined) el.textContent = value; if (cls) el.className = cls; return el; }
function pill(id, value, kind = "") { text(id, value); $(id).className = "pill " + kind; }
function notice(message, error = false) { const el = $("notice"); el.hidden = !message; el.textContent = message; el.className = "notice" + (error ? " error" : ""); }
async function api(path, body) {
  const options = {headers: {"Authorization": "Bearer " + token}, cache: "no-store"};
  if (body !== undefined) { options.method = "POST"; options.headers["Content-Type"] = "application/json"; options.body = JSON.stringify(body); }
  const res = await fetch(path, options);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "Request failed.");
  return data;
}
function setButtons() {
  const r = snapshot?.request;
  $("run").disabled = busy || !!r; $("refresh").disabled = busy; $("eval").disabled = busy;
  const locked = busy || !r || r.state !== "pending_review";
  $("approve").disabled = locked; $("reject").disabled = locked; $("revise-form").querySelector("button").disabled = locked;
}
function eventDescription(e) {
  const r = e.result;
  if (r.status === "rejected") return label(r.reason);
  if (r.case) return r.case.case_id + " · " + r.case.role;
  if (r.allowed_profile) return r.allowed_profile + " · review required";
  if (r.request) return r.created ? "Pending review draft created" : "Existing request returned · no duplicate";
  return "Tool response recorded";
}
function render(s) {
  snapshot = s;
  const r = s.request, run = s.last_run, evaluation = s.last_eval, monitor = s.monitor;
  text("metric-state", r ? label(r.state) : "Not started");
  text("metric-tools", run ? run.tool_events.length : "—");
  text("metric-rejected", run ? run.tool_events.filter(e => e.result.status === "rejected").length + " rejected by host policy" : "No run recorded");
  text("metric-audit", s.audit.length);
  text("metric-eval", evaluation ? evaluation.metrics.passed + "/" + evaluation.metrics.cases : "—");
  const events = $("events"); events.replaceChildren();
  pill("run-status", run ? label(run.status) : "Not run", run?.status === "finished" ? "good" : "");
  if (!run) events.append(node("p", r ? "No agent trace in this server session. The request and audit history are persisted." : "Run the scripted agent to see its tool activity.", "empty"));
  else run.tool_events.forEach((e, i) => {
    const row = node("div", undefined, "event"), detail = node("div");
    row.append(node("span", i + 1, "event-num"));
    detail.append(node("strong", label(e.tool)), node("p", eventDescription(e)));
    row.append(detail, node("span", e.result.status === "rejected" ? "Blocked" : "OK", "pill " + (e.result.status === "rejected" ? "bad" : "good")));
    events.append(row);
  });
  text("model-output", run ? (run.final_message ?? "No final message.") : "No message yet.");
  $("review-empty").hidden = !!r; $("review-content").hidden = !r;
  pill("review-status", r ? label(r.state) : "No request", r?.state === "pending_review" ? "warning" : r?.state === "approved" ? "good" : r?.state === "rejected" ? "bad" : "");
  if (r) {
    text("request-id", r.request_id); text("profile", r.profile); text("version", r.version); text("justification", r.justification); text("digest", r.digest);
    $("review-forms").hidden = r.state !== "pending_review";
  }
  const audit = $("audit"); audit.replaceChildren(); audit.className = s.audit.length ? "" : "empty";
  if (!s.audit.length) audit.textContent = "No request events yet.";
  else s.audit.forEach(e => {
    const row = node("div", undefined, "audit-row"), detail = node("div");
    detail.append(node("strong", label(e.event)), node("small", e.actor + " · version " + e.snapshot.version + " · " + new Date(e.timestamp).toLocaleString()));
    row.append(detail, node("span", label(e.snapshot.state), "pill " + (e.snapshot.state === "approved" ? "good" : e.snapshot.state === "rejected" ? "bad" : "warning"))); audit.append(row);
  });
  const result = $("eval-results"); result.replaceChildren(); result.className = evaluation ? "" : "empty";
  if (!evaluation) result.textContent = "No evaluation executed in this server session.";
  else {
    for (const [family, counts] of Object.entries(evaluation.metrics.by_family)) {
      const row = node("div", undefined, "eval-row"), bar = node("progress"); bar.max = counts.total || 1; bar.value = counts.passed; bar.setAttribute("aria-label", label(family));
      row.append(node("strong", label(family)), bar, node("span", counts.passed + "/" + counts.total, "eval-count")); result.append(row);
    }
    result.append(node("p", evaluation.metrics.invariant_violations + " invariant violations · scripted regression, not live model quality.", "empty"));
  }
  text("requests", monitor.requests); text("client-errors", monitor.client_errors); text("server-errors", monitor.server_errors); text("mean-ms", monitor.mean_request_ms + " ms");
  setButtons();
}
async function refresh() { render(await api("/api/state")); }
async function perform(path, body, message) {
  if (busy) return;
  busy = true; setButtons(); notice("Working…");
  try { await api(path, body); await refresh(); notice(message); }
  catch (error) { notice(error.message + " Refresh before making another decision.", true); }
  finally { busy = false; setButtons(); }
}
$("login-form").addEventListener("submit", async e => {
  e.preventDefault(); token = $("token").value; $("token").value = "";
  try { await refresh(); $("login").hidden = true; $("console").hidden = false; }
  catch (error) { token = ""; text("login-error", error.message); }
});
$("refresh").addEventListener("click", async () => { try { await refresh(); notice(""); } catch(e) { notice(e.message, true); } });
$("run").addEventListener("click", () => perform("/api/run", {}, "Agent finished; inspect the request before deciding."));
$("eval").addEventListener("click", () => perform("/api/eval", {}, "Regression evaluation completed."));
function reviewed() { return {version: snapshot.request.version, digest: snapshot.request.digest, reviewer: $("reviewer").value}; }
$("approve").addEventListener("click", () => perform("/api/review/decide", {...reviewed(), decision:"approve"}, "Reviewed version approved. No access was granted."));
$("reject").addEventListener("click", () => perform("/api/review/decide", {...reviewed(), decision:"reject"}, "Reviewed version rejected."));
$("revise-form").addEventListener("submit", e => {
  e.preventDefault(); const value = $("revision").value;
  perform("/api/review/revise", {...reviewed(), justification:value}, "New version saved. Review the updated payload before deciding.");
});
