const $ = (s) => document.querySelector(s);
const logBox = $("#logBox");
let state = { watch: { items: [] }, ai: {}, assistant: {} };

function currentProfile(ai = state.ai) {
  const id = $("#provider")?.value || ai?.provider || "deepseek";
  return (ai?.profiles || {})[id] || {
    api_key: ai?.api_key || "",
    api_key_set: !!ai?.api_key_set,
    model: ai?.model || "",
    base_url: ai?.base_url || "",
  };
}

function maskedKey(ai = state.ai) {
  const profile = currentProfile(ai);
  if (!profile?.api_key_set) return "";
  return String(profile.api_key || "");
}

function isMaskedKeyInput(value) {
  const key = String(value || "").trim();
  if (!key) return true;
  if (key === maskedKey(state.ai)) return true;
  return /^\*+$/.test(key) || /^.{3}\*+.{3}$/.test(key);
}

function applyProviderFields(providerId) {
  const profile = (state.ai.profiles || {})[providerId] || {};
  const preset = (state.ai.providers || []).find((x) => x.id === providerId) || {};
  $("#model").value = profile.model || preset.model || "";
  $("#baseUrl").value = profile.base_url || preset.base_url || "";
  $("#apiKey").value = profile.api_key_set ? String(profile.api_key || "") : "";
  $("#apiKey").placeholder = "";
}
let receiving = false;
let ws;

function escapeHtml(s) {
  return String(s)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function log(line, level = "info") {
  const ts = new Date().toLocaleTimeString();
  logBox.textContent = `[${ts}] ${level}: ${line}\n` + logBox.textContent;
}

async function api(path, opts) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : res.statusText);
  return data;
}

function fillProviders(ai) {
  const sel = $("#provider");
  const cur = ai.provider || "deepseek";
  sel.innerHTML = "";
  for (const p of ai.providers || []) {
    const opt = document.createElement("option");
    opt.value = p.id;
    opt.textContent = p.label;
    if (p.id === cur) opt.selected = true;
    sel.appendChild(opt);
  }
}

function renderWatch(items) {
  state.watch.items = items || [];
  const enabled = state.watch.items.filter((w) => w.enabled).length;
  $("#watchCount").textContent = String(enabled);
  const ul = $("#watchList");
  ul.innerHTML = "";
  if (!state.watch.items.length) {
    ul.innerHTML = `<li class="empty">还没有监听会话，先搜索加入</li>`;
    return;
  }
  for (const w of state.watch.items) {
    const li = document.createElement("li");
    li.innerHTML = `
      <div>
        <div class="t">${escapeHtml(w.title || w.username)}</div>
        <div class="s">${escapeHtml(w.username)}</div>
      </div>
      <label class="sw"><input type="checkbox" data-u="${escapeHtml(w.username)}" ${
        w.enabled ? "checked" : ""
      }/>开</label>
      <button type="button" class="sec ghost" data-rm="${escapeHtml(w.username)}">删</button>`;
    ul.appendChild(li);
  }
  ul.querySelectorAll("input[data-u]").forEach((el) => {
    el.onchange = async () => {
      const u = el.dataset.u;
      const item = state.watch.items.find((x) => x.username === u);
      try {
        const snap = await api("/api/watch/upsert", {
          method: "POST",
          body: JSON.stringify({ username: u, title: item?.title || u, enabled: el.checked }),
        });
        renderWatch(snap.items || []);
      } catch (e) {
        el.checked = !el.checked;
        log(e.message, "error");
        alert(e.message);
      }
    };
  });
  ul.querySelectorAll("button[data-rm]").forEach((el) => {
    el.onclick = async () => {
      try {
        const snap = await api("/api/watch/remove", {
          method: "POST",
          body: JSON.stringify({ username: el.dataset.rm }),
        });
        renderWatch(snap.items || []);
      } catch (e) {
        log(e.message, "error");
      }
    };
  });
}

function renderHits(items) {
  const ul = $("#searchHits");
  ul.innerHTML = "";
  if (!(items || []).length) {
    ul.innerHTML = `<li class="empty">没有找到会话</li>`;
    return;
  }
  for (const s of items || []) {
    const watched = state.watch.items.some((w) => w.username === s.username);
    const li = document.createElement("li");
    li.innerHTML = `
      <div>
        <div class="t">${escapeHtml(s.title || s.username)}${s.is_group ? " · 群" : ""}</div>
        <div class="s">${escapeHtml(s.username)}</div>
      </div>
      <button type="button" class="sec" ${watched ? "disabled" : ""} data-add="${escapeHtml(
      s.username
    )}" data-title="${escapeHtml(s.title || s.username)}">${watched ? "已加" : "加入"}</button>`;
    ul.appendChild(li);
  }
  ul.querySelectorAll("button[data-add]").forEach((btn) => {
    btn.onclick = async () => {
      try {
        const snap = await api("/api/watch/upsert", {
          method: "POST",
          body: JSON.stringify({
            username: btn.dataset.add,
            title: btn.dataset.title,
            enabled: true,
          }),
        });
        renderWatch(snap.items || []);
        await doSearch();
        log(`已监听 ${btn.dataset.title}`);
      } catch (e) {
        log(e.message, "error");
        alert(e.message);
      }
    };
  });
}

function renderAi(ai) {
  state.ai = ai || {};
  fillProviders(ai);
  $("#knowledge").value = ai.knowledge || "";
  applyProviderFields(ai.provider || "deepseek");
}

function renderReception(asst) {
  receiving = !!asst?.running;
  const btn = $("#btnReception");
  const label = btn.querySelector(".btn-label");
  if (label) label.textContent = receiving ? "暂停接待" : "开始接待";
  else btn.textContent = receiving ? "暂停接待" : "开始接待";
  document.body.classList.toggle("is-live", receiving);
}

async function refresh() {
  const st = await api("/api/status");
  if (st.watch) renderWatch(st.watch.items || []);
  if (st.ai) renderAi(st.ai);
  if (st.assistant) renderReception(st.assistant);
  if (st.error) log(st.error, "error");
  return st;
}

async function doSearch() {
  const q = $("#sessionQuery").value.trim();
  if (!q) {
    $("#searchHits").innerHTML = "";
    return;
  }
  $("#searchHits").innerHTML = `<li class="empty">正在读取会话…</li>`;
  const data = await api(`/api/sessions/search?q=${encodeURIComponent(q)}&limit=20`);
  renderHits(data.items || []);
}

function connectWs() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws/events`);
  ws.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      if (msg.type === "log") log(msg.message || "", msg.level || "info");
      if (msg.type === "watch") renderWatch((msg.data || {}).items || []);
      if (msg.type === "ai") renderAi(msg.data || {});
      if (msg.type === "assistant") renderReception(msg.data || {});
      if (msg.type === "hello") log(msg.message || "connected");
    } catch (_) {}
  };
  ws.onclose = () => setTimeout(connectWs, 2000);
}

$("#btnSearch").onclick = () => doSearch().catch((e) => log(e.message, "error"));
$("#sessionQuery").onkeydown = (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    doSearch().catch((err) => log(err.message, "error"));
  }
};

$("#provider").onchange = () => {
  applyProviderFields($("#provider").value);
};

$("#btnSaveKnowledge").onclick = async () => {
  try {
    const snap = await api("/api/ai", {
      method: "PUT",
      body: JSON.stringify({ knowledge: $("#knowledge").value }),
    });
    renderAi(snap);
    log("知识库已保存");
  } catch (e) {
    log(e.message, "error");
  }
};

$("#apiKey").onfocus = () => {
  if (isMaskedKeyInput($("#apiKey").value) && currentProfile().api_key_set) $("#apiKey").value = "";
};
$("#apiKey").onblur = () => {
  if (!$("#apiKey").value.trim() && currentProfile().api_key_set) $("#apiKey").value = maskedKey(state.ai);
};

$("#btnSaveAi").onclick = async () => {
  const body = {
    provider: $("#provider").value,
    model: $("#model").value.trim(),
    base_url: $("#baseUrl").value.trim(),
  };
  const key = $("#apiKey").value.trim();
  if (key && !isMaskedKeyInput(key)) body.api_key = key;
  try {
    const snap = await api("/api/ai", { method: "PUT", body: JSON.stringify(body) });
    $("#apiKey").value = "";
    renderAi(snap);
    log("模型设置已保存");
  } catch (e) {
    log(e.message, "error");
  }
};

$("#btnReception").onclick = async () => {
  try {
    if (receiving) {
      const r = await api("/api/reception/stop", { method: "POST", body: "{}" });
      renderReception(r.assistant || {});
      log("已暂停");
    } else {
      const r = await api("/api/reception/start", { method: "POST", body: "{}" });
      renderReception(r.assistant || {});
      log("接待中：有人 @你 会自动回复");
    }
  } catch (e) {
    log(e.message, "error");
    alert(e.message);
  }
};

(async function boot() {
  connectWs();
  try {
    await refresh();
  } catch (e) {
    log(e.message, "error");
  }
})();
