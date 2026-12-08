/* 借贷池份额奖励台前端：原生 JS，无外部依赖，离线可用。 */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

let data = null; // 最近一次 /api/state 响应 {state, view}

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
}

function fmtInt(value) {
  if (value === null || value === undefined) return "–";
  return Number(value).toLocaleString("en-US");
}

function fmtPct(part, total) {
  if (!total) return "0.00%";
  return ((Number(part) / Number(total)) * 100).toFixed(2) + "%";
}

let toastTimer = null;
function toast(message, kind = "info") {
  const el = $("#toast");
  el.textContent = message;
  el.className = `toast show ${kind === "error" ? "error" : kind === "success" ? "success" : ""}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = "toast"; }, 4200);
}

async function api(path, payload) {
  const opts = { method: "POST", headers: { "Content-Type": "application/json" } };
  if (payload !== undefined) opts.body = JSON.stringify(payload);
  let resp;
  try {
    resp = await fetch(path, opts);
  } catch (networkErr) {
    throw new Error("无法连接服务器（请确认 Flask 服务已启动）");
  }
  let body = null;
  try { body = await resp.json(); } catch (_) { /* 非 JSON */ }
  if (!resp.ok || !body || body.ok === false) {
    const msg = body?.error?.message || `请求失败（HTTP ${resp.status}）`;
    const err = new Error(msg);
    err.status = resp.status;
    throw err;
  }
  return body;
}

async function refresh() {
  const resp = await fetch("/api/state");
  data = await resp.json();
  render();
  setHealth(true);
  return data;
}

function setHealth(ok) {
  const pill = $("#health-pill");
  $("#health-text").textContent = ok ? "服务在线 · 数据已持久化" : "服务离线";
  pill.classList.toggle("ok", !!ok);
  pill.classList.toggle("err", !ok);
}

/* ------------------------------------------------------------------ 渲染 */

function render() {
  if (!data) return;
  const view = data.view;
  $("#head-value").textContent = fmtInt(view.head);
  $("#total-shares").textContent = `合计 ${fmtInt(view.total_shares)}`;
  renderPeriods(view);
  renderBalances(view);
  renderEvents(view);
  renderClaims(view);
}

function periodStatus(p) {
  if (p.sealed) {
    if (p.total_weight === 0) {
      return '<span class="badge badge-red">已封账 · 总权重为 0，不发奖</span>';
    }
    return '<span class="badge badge-green">已封账 · 应领额已公布</span>';
  }
  if (p.can_seal) {
    return '<span class="badge badge-blue">块高已到止块 · 可封账</span>';
  }
  return `<span class="badge badge-amber">核算中 · 距止块 ${fmtInt(p.blocks_to_end)} 块</span>`;
}

function renderPeriods(view) {
  const grid = $("#periods-grid");
  grid.innerHTML = view.periods.map(renderPeriodCard).join("");
}

function renderPeriodCard(p) {
  const cardClass = p.sealed ? "sealed" : p.can_seal ? "ready" : "locked";
  const addresses = Object.keys(p.weights).sort(
    (a, b) => p.weights[b] - p.weights[a] || (a < b ? -1 : a > b ? 1 : 0)
  );

  const rows = addresses.map((addr) => {
    const w = p.weights[addr] || 0;
    const claimed = p.claimed[addr];
    let rewardCell;
    let actionCell;
    if (!p.sealed) {
      rewardCell = `<span class="muted">试算 ${fmtInt(p.preview_alloc[addr] ?? 0)}</span>`;
      actionCell = '<span class="claim-state none">封账后开放</span>';
    } else {
      const amount = p.allocations[addr] || 0;
      rewardCell = `<strong>${fmtInt(amount)}</strong>`;
      if (claimed) {
        actionCell = `<span class="claim-state done">✓ 已领取 · 块 ${fmtInt(claimed.block)}</span>`;
      } else if (amount > 0) {
        actionCell = `<button type="button" class="btn btn-success btn-sm" data-claim="${p.id}" data-address="${esc(addr)}">领取 ${fmtInt(amount)}</button>`;
      } else {
        actionCell = '<span class="claim-state none">应领 0 · 无需领取</span>';
      }
    }
    return `<tr>
      <td class="addr">${esc(addr)}</td>
      <td class="num">${fmtInt(w)}</td>
      <td class="num muted">${fmtPct(w, p.total_weight)}</td>
      <td class="num">${rewardCell}</td>
      <td>${actionCell}</td>
    </tr>`;
  }).join("");

  const footerTotal = p.sealed
    ? `<tfoot><tr><td>合计</td><td class="num">${fmtInt(p.total_weight)}</td><td class="num">100%</td><td class="num">${fmtInt(p.total_allocated)}</td><td></td></tr></tfoot>`
    : `<tfoot><tr><td>合计</td><td class="num">${fmtInt(p.total_weight)}</td><td class="num">100%</td><td class="num">试算 ${fmtInt(p.preview_total)}</td><td></td></tr></tfoot>`;

  const sealAction = p.sealed
    ? `<span class="period-note">封账于块高 ${fmtInt(p.sealed_at)}；${Object.keys(p.claimed).length} 个地址已领取</span>`
    : `<button type="button" class="btn btn-primary" data-seal="${p.id}" ${p.can_seal ? "" : "disabled"}>
         ${p.can_seal ? `封账 ${p.id.toUpperCase()} 并公布应领额` : `到达块 ${fmtInt(p.end)} 后可封账`}
       </button>`;

  const zeroNote = p.sealed && p.total_weight === 0
    ? `<p class="period-note" style="color:var(--red)">本期所有地址权重之和为 0，按规则不发奖、不产生领取记录。</p>`
    : "";

  return `<article class="card period-card ${cardClass}" id="card-${p.id}">
    <div class="period-head">
      <div class="period-title">
        <h3>${esc(p.name)} <code>${p.id}</code></h3>
        <div class="period-range">区间 [${fmtInt(p.start)}, ${fmtInt(p.end)}) · 含起不含止</div>
        <div class="period-reward">奖励总额 <b>${fmtInt(p.reward)}</b> 最小单位</div>
      </div>
      ${periodStatus(p)}
    </div>
    <div class="period-actions">${sealAction}</div>
    ${zeroNote}
    <div class="table-wrap">
      <table class="data-table">
        <thead><tr><th>地址</th><th class="num">权重（块末份额之和）</th><th class="num">权重占比</th><th class="num">应领 / 试算</th><th>领取</th></tr></thead>
        <tbody>${rows || '<tr class="empty-row"><td colspan="5">暂无地址与份额</td></tr>'}</tbody>
        ${footerTotal}
      </table>
    </div>
  </article>`;
}

function renderBalances(view) {
  const tbody = $("#balances-table tbody");
  if (!view.balances.length) {
    tbody.innerHTML = '<tr class="empty-row"><td colspan="3">份额从零开始，请先录入存入</td></tr>';
    return;
  }
  tbody.innerHTML = view.balances
    .map((b, i) => `<tr>
      <td class="muted">${i + 1}</td>
      <td class="addr">${esc(b.address)}</td>
      <td class="num">${fmtInt(b.shares)}</td>
    </tr>`)
    .join("");
}

const TYPE_LABEL = { deposit: ["存入", "type-deposit"], withdraw: ["取回", "type-withdraw"], transfer: ["转让", "type-transfer"] };

function eventCounterpart(ev) {
  if (ev.type === "transfer") {
    return `<span class="addr">${esc(ev.address)}</span> → <span class="addr">${esc(ev.to || "")}</span>`;
  }
  return `<span class="addr">${esc(ev.address)}</span>`;
}

function renderEvents(view) {
  const events = [...view.events].reverse();
  $("#events-count").textContent = `${view.events.length} 笔`;
  const tbody = $("#events-table tbody");
  if (!events.length) {
    tbody.innerHTML = '<tr class="empty-row"><td colspan="6">暂无事件：推进块高后录入第一笔存入</td></tr>';
    return;
  }
  const shown = events.slice(0, 500);
  tbody.innerHTML = shown
    .map((ev) => {
      const [label, cls] = TYPE_LABEL[ev.type] || [ev.type, ""];
      return `<tr>
        <td class="muted">${ev.seq}</td>
        <td class="num">${fmtInt(ev.block)}</td>
        <td><span class="type-badge ${cls}">${label}</span></td>
        <td>${eventCounterpart(ev)}</td>
        <td class="num">${fmtInt(ev.amount)}</td>
        <td class="muted">${esc(ev.note || "")}</td>
      </tr>`;
    })
    .join("") + (events.length > 500 ? `<tr class="empty-row"><td colspan="6">仅显示最新 500 笔，共 ${events.length} 笔</td></tr>` : "");
}

function renderClaims(view) {
  const claims = [...view.claims].reverse();
  const tbody = $("#claims-table tbody");
  if (!claims.length) {
    tbody.innerHTML = '<tr class="empty-row"><td colspan="5">还没有领取记录（封账后在奖励期卡片中领取）</td></tr>';
    return;
  }
  tbody.innerHTML = claims
    .map((c) => `<tr>
      <td class="muted">${c.seq}</td>
      <td><span class="badge badge-blue">${esc(c.period_id.toUpperCase())}</span></td>
      <td class="addr">${esc(c.address)}</td>
      <td class="num"><strong>${fmtInt(c.amount)}</strong></td>
      <td class="num">${fmtInt(c.block)}</td>
    </tr>`)
    .join("");
}

function syncSetupForm(state) {
  const [p1, p2] = state.periods;
  const form = $("#setup-form");
  form.p1_start.value = p1.start;
  form.p1_end.value = p1.end;
  form.p1_reward.value = p1.reward;
  form.p2_end.value = p2.end;
  form.p2_reward.value = p2.reward;
  $("#p2_start_display").value = p2.start;
}

/* ------------------------------------------------------------------ 动作绑定 */

function bindActions() {
  // 块高推进
  $("#advance-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const to = $("#advance-to").value.trim();
    try {
      const body = await api("/api/advance", to ? { to } : { step: 1 });
      $("#advance-to").value = "";
      await refresh();
      toast(`块高已推进到 ${fmtInt(body.head)}`, "success");
    } catch (err) { toast(err.message, "error"); }
  });

  $("#advance-one").addEventListener("click", () => advanceBy(1));
  $("#advance-ten").addEventListener("click", () => advanceBy(10));

  async function advanceBy(step) {
    try {
      const body = await api("/api/advance", { step });
      await refresh();
      toast(`块高 +${step} → ${fmtInt(body.head)}`, "success");
    } catch (err) { toast(err.message, "error"); }
  }

  // 期间设置
  $("#setup-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.currentTarget;
    const payload = {
      p1_start: f.p1_start.value.trim(),
      p1_end: f.p1_end.value.trim(),
      p1_reward: f.p1_reward.value.trim(),
      p2_end: f.p2_end.value.trim(),
      p2_reward: f.p2_reward.value.trim(),
    };
    if (!window.confirm("应用新设置将清空当前全部账目（份额 / 流水 / 封账 / 领取），确定继续？")) return;
    try {
      const body = await api("/api/setup", payload);
      syncSetupForm(body.state);
      await refresh();
      toast("已按新的两个相邻奖励期重建空白账本", "success");
    } catch (err) { toast(err.message, "error"); }
  });

  $("#load-sample-btn").addEventListener("click", async () => {
    if (!window.confirm("载入合成样例会覆盖当前账目，确定？")) return;
    try {
      const body = await api("/api/sample", {});
      syncSetupForm(body.state);
      await refresh();
      toast("合成样例已载入：5 个地址、13 笔事件、块高 300，两期均可封账", "success");
    } catch (err) { toast(err.message, "error"); }
  });

  $("#reset-blank-btn").addEventListener("click", async () => {
    if (!window.confirm("重置为空白账本（保留默认两期设置，清空所有数据），确定？")) return;
    try {
      const body = await api("/api/reset", {});
      syncSetupForm(body.state);
      await refresh();
      toast("已重置为空白账本：份额从零、块高 0", "success");
    } catch (err) { toast(err.message, "error"); }
  });

  // 操作页签
  $$(".op-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      $$(".op-tab").forEach((t) => t.classList.toggle("active", t === tab));
      const name = tab.dataset.tab;
      $("#op-deposit-form").classList.toggle("hidden", name !== "deposit");
      $("#op-withdraw-form").classList.toggle("hidden", name !== "withdraw");
      $("#op-transfer-form").classList.toggle("hidden", name !== "transfer");
    });
  });

  bindOpForm("#op-deposit-form", "/api/ops/deposit", (f) => ({
    address: f.address.value.trim(), amount: f.amount.value.trim(),
  }), "存入已登记");
  bindOpForm("#op-withdraw-form", "/api/ops/withdraw", (f) => ({
    address: f.address.value.trim(), amount: f.amount.value.trim(),
  }), "取回已登记");
  bindOpForm("#op-transfer-form", "/api/ops/transfer", (f) => ({
    from: f.from.value.trim(), to: f.to.value.trim(), amount: f.amount.value.trim(),
  }), "转让已登记");

  function bindOpForm(selector, url, buildPayload, okMsg) {
    $(selector).addEventListener("submit", async (e) => {
      e.preventDefault();
      const form = e.currentTarget;
      try {
        const body = await api(url, buildPayload(form));
        form.reset();
        await refresh();
        toast(`${okMsg}（块高 ${fmtInt(body.event.block)}）`, "success");
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  // 封账 / 领取（事件委托，按钮在重渲染后依然有效）
  document.addEventListener("click", async (e) => {
    const sealBtn = e.target.closest("[data-seal]");
    if (sealBtn) {
      const pid = sealBtn.dataset.seal;
      if (!window.confirm(`确认封账 ${pid.toUpperCase()}？封账后权重与应领额将锁定并开放领取。`)) return;
      sealBtn.disabled = true;
      try {
        const body = await api(`/api/periods/${pid}/seal`, {});
        await refresh();
        const p = body.period;
        toast(
          p.total_weight === 0
            ? `${pid.toUpperCase()} 封账完成：总权重为 0，本期不发奖`
            : `${pid.toUpperCase()} 封账成功：总权重 ${fmtInt(p.total_weight)}，分出 ${fmtInt(p.total_allocated)}，已开放领取`,
          "success"
        );
      } catch (err) {
        sealBtn.disabled = false;
        toast(err.message, "error");
      }
      return;
    }

    const claimBtn = e.target.closest("[data-claim]");
    if (claimBtn) {
      const pid = claimBtn.dataset.claim;
      const addr = claimBtn.dataset.address;
      claimBtn.disabled = true;
      try {
        const body = await api(`/api/periods/${pid}/claim`, { address: addr });
        await refresh();
        toast(`${addr} 领取 ${pid.toUpperCase()} 奖励 ${fmtInt(body.claim.amount)} 成功（块高 ${fmtInt(body.claim.block)}）`, "success");
      } catch (err) {
        claimBtn.disabled = false;
        toast(err.message, "error");
      }
    }
  });
}

/* ------------------------------------------------------------------ boot */

document.addEventListener("DOMContentLoaded", async () => {
  bindActions();
  try {
    await refresh();
    if (data) syncSetupForm(data.state);
  } catch (err) {
    setHealth(false);
    $("#periods-grid").innerHTML =
      '<div class="card loading-card">数据加载失败：' + esc(err.message) + '<br>请确认后端服务已启动。</div>';
  }
  try {
    const h = await fetch("/healthz").then((r) => r.json());
    setHealth(!!h.ok);
  } catch (_) { setHealth(false); }
});
