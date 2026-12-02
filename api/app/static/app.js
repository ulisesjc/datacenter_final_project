// Minimal client for the orchestrator REST API. Polls /servers every few seconds.
const POLL_MS = 3000;
const $ = (sel) => document.querySelector(sel);
let token = localStorage.getItem("token");
let me = localStorage.getItem("name");
let pollTimer = null;

async function api(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (res.status === 401 && path !== "/login") { logout(); throw new Error("Session expired"); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `${res.status} ${res.statusText}`);
  return data;
}

function show(loggedIn) {
  $("#login-view").hidden = loggedIn;
  $("#app-view").hidden = !loggedIn;
  $("#logout").hidden = !loggedIn;
  $("#whoami").hidden = !loggedIn;
  $("#whoami").textContent = loggedIn ? me : "";
}

function logout() {
  token = me = null;
  localStorage.removeItem("token");
  localStorage.removeItem("name");
  clearInterval(pollTimer);
  show(false);
}

function ago(ts) {
  if (!ts) return "";
  const s = Math.max(0, Math.round(Date.now() / 1000 - ts));
  return s < 60 ? `${s}s ago` : s < 3600 ? `${Math.round(s / 60)}m ago` : `${Math.round(s / 3600)}h ago`;
}

function row(s) {
  const tr = document.createElement("tr");
  const busy = ["STARTING", "PENDING", "STOPPING"].includes(s.status);
  const running = ["READY", "STARTING", "PENDING"].includes(s.status);
  const players = s.status === "READY"
    ? (s.player_count ?? "?") + (s.player_count === 0 && s.idle_shutdown_at
        ? ` <span class="msg">· stops ${new Date(s.idle_shutdown_at * 1000).toLocaleTimeString()}</span>` : "")
    : "";
  tr.innerHTML = `
    <td><strong></strong><div class="msg"></div></td>
    <td><span class="status ${s.status}">${s.status}${busy ? "…" : ""}</span></td>
    <td class="addr">${s.address ? `${s.address} <button class="link copy">copy</button>` : ""}</td>
    <td>${players}</td>
    <td class="owner"></td>
    <td class="actions">
      ${running ? `<button class="stop">Stop</button>` : ""}
      ${["ARCHIVED", "FAILED"].includes(s.status) ? `<button class="primary start">Start</button>` : ""}
      ${!busy ? `<button class="danger del">Delete</button>` : ""}
    </td>`;
  // user-provided text goes in via textContent, never innerHTML
  tr.querySelector("strong").textContent = s.name;
  tr.querySelector(".msg").textContent = s.message || (s.has_archive ? "world saved" : "");
  tr.querySelector(".owner").textContent = s.owner;
  const act = (fn) => async (e) => {
    e.target.disabled = true;
    try { await fn(); await refresh(); } catch (err) { $("#app-error").textContent = err.message; }
    e.target.disabled = false;
  };
  tr.querySelector(".start")?.addEventListener("click", act(() => api("POST", `/servers/${s.id}/start`)));
  tr.querySelector(".stop")?.addEventListener("click", act(() => api("POST", `/servers/${s.id}/stop`)));
  tr.querySelector(".del")?.addEventListener("click", act(async () => {
    if (!confirm(`Delete "${s.name}" and its saved world permanently?`)) return;
    await api("DELETE", `/servers/${s.id}?purge=true`);
  }));
  tr.querySelector(".copy")?.addEventListener("click", () => navigator.clipboard.writeText(s.address));
  return tr;
}

async function refresh() {
  try {
    const servers = await api("GET", "/servers");
    const tbody = $("#servers");
    tbody.replaceChildren(...servers.map(row));
    $("#empty").hidden = servers.length > 0;
    $("#app-error").textContent = "";
  } catch (err) {
    $("#app-error").textContent = err.message;
  }
}

function startPolling() {
  show(true);
  refresh();
  clearInterval(pollTimer);
  pollTimer = setInterval(refresh, POLL_MS);
}

$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  try {
    const data = await api("POST", "/login", { name: f.get("name"), password: f.get("password") });
    token = data.token; me = data.name;
    localStorage.setItem("token", token);
    localStorage.setItem("name", me);
    $("#login-error").textContent = "";
    startPolling();
  } catch (err) {
    $("#login-error").textContent = err.message;
  }
});

$("#create-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = e.target.elements.name;
  try {
    await api("POST", "/servers", { name: input.value });
    input.value = "";
    refresh();
  } catch (err) {
    $("#app-error").textContent = err.message;
  }
});

$("#logout").addEventListener("click", logout);
token ? startPolling() : show(false);
