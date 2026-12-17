// ClaimDesk UI. Element ids differ between UI versions, so each index.html provides window.CD_IDS.
"use strict";
const IDS = window.CD_IDS;
const API_KEY = "demo-key";
const el = (name) => document.getElementById(IDS[name]);
const money = (n) => "₹" + Number(n).toLocaleString("en-IN");

async function call(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: { "Content-Type": "application/json", "X-API-Key": API_KEY },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = res.status === 204 ? null : await res.json();
  if (!res.ok) {
    const d = data && data.detail;
    const msg = Array.isArray(d) ? "Please check: " + d.map((e) => e.loc[e.loc.length - 1]).join(", ") : d || "Request failed";
    throw new Error(msg);
  }
  return data;
}

async function lookup() {
  const out = el("policyDetails");
  const number = el("lookupInput").value.trim();
  if (!number) { out.textContent = "Enter a policy number"; return; }
  try {
    const p = await call("GET", "/api/policies/" + encodeURIComponent(number));
    out.textContent = `${p.holder} · ${p.status} · Coverage ${money(p.coverage_limit)} · Deductible ${money(p.deductible)}`;
  } catch (e) {
    out.textContent = e.message;
  }
}

async function submitClaim(ev) {
  ev.preventDefault();
  const out = el("claimResult");
  const fields = {
    policy_number: el("claimPolicy").value.trim(),
    amount: el("claimAmount").value,
    incident_date: el("claimDate").value,
    category: el("claimCategory").value,
    description: el("claimDescription").value.trim(),
  };
  const missing = Object.entries(fields).filter(([, v]) => !v).map(([k]) => k.replace("_", " "));
  if (missing.length) { out.textContent = "Please fill in: " + missing.join(", "); return; }
  try {
    const c = await call("POST", "/api/claims", { ...fields, amount: Number(fields.amount) });
    out.textContent = `Claim ${c.id} ${c.status} · Estimated payout ${money(c.payout_estimate)}`;
    await refreshClaims();
  } catch (e) {
    out.textContent = e.message;
  }
}

async function refreshClaims() {
  const filter = el("statusFilter");
  const q = filter && filter.value ? "?status=" + encodeURIComponent(filter.value) : "";
  const data = await call("GET", "/api/claims" + q);
  const body = el("claimsTable").querySelector("tbody");
  body.replaceChildren();
  for (const c of data.items) {
    const tr = document.createElement("tr");
    for (const v of [c.id, c.policy_number, money(c.amount), c.status, money(c.payout_estimate)]) {
      const td = document.createElement("td");
      td.textContent = v;
      tr.append(td);
    }
    const action = document.createElement("td");
    if (c.status === "submitted") {
      const b = document.createElement("button");
      b.type = "button";
      b.className = IDS.withdrawClass;
      b.textContent = IDS.withdrawText;
      b.addEventListener("click", async () => { await call("DELETE", "/api/claims/" + c.id); await refreshClaims(); });
      action.append(b);
    }
    tr.append(action);
    body.append(tr);
  }
  el("claimsCount").textContent = `${data.total} claim(s)`;
}

document.addEventListener("DOMContentLoaded", () => {
  el("lookupButton").addEventListener("click", lookup);
  el("claimForm").addEventListener("submit", submitClaim);
  const filter = el("statusFilter");
  if (filter) filter.addEventListener("change", refreshClaims);
  refreshClaims();
});
