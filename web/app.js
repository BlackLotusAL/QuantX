/* QuantX Controller — G2 Silver Halide Gallery × Direction B Precision Table Fusion
 * Zero-lag client-side filtering (0 network round-trips when switching currency or platform).
 */

const CCY_META = {
  CNY: { name: "人民币", sym: "¥" },
  HKD: { name: "港币", sym: "HK$" },
  USD: { name: "美元", sym: "$" },
  USDT: { name: "加密货币", sym: "₮" },
};

const PLATFORM_NAMES = {
  eastmoney: "东方财富",
  ant_fund: "蚂蚁基金",
  za_bank: "众安银行",
  binance: "币安",
  okx: "欧易",
};

const SIDE_LABELS = {
  BUY: "买入",
  SELL: "卖出",
  LONG_OPEN: "开多",
  LONG_CLOSE: "平多",
  SHORT_OPEN: "开空",
  SHORT_CLOSE: "平空",
};

const PLAN_ACTION_META = {
  BUY: { label: "买入", cls: "pill-up" },
  ADD: { label: "加仓", cls: "pill-up" },
  HOLD: { label: "持有", cls: "" },
  TRIM: { label: "减仓", cls: "pill-dn" },
  EXIT: { label: "清仓", cls: "pill-dn" },
};

const PLAN_STATUS_META = {
  PENDING: { label: "待审批", cls: "" },
  ADOPTED: { label: "已采纳", cls: "pill-up" },
  REJECTED: { label: "已驳回", cls: "pill-dn" },
};

const OUTCOME_LABELS = {
  "": "未复盘",
  HIT: "命中 HIT",
  STOPPED: "止损 STOPPED",
  MISSED: "踏空 MISSED",
  AVOIDED: "避险 AVOIDED",
};

const ALLOC_PALETTE = ["#1d4ed8", "#059669", "#0f766e", "#475569", "#d97706", "#6366f1", "#94a3b8"];

const state = {
  view: "portfolio",
  currency: "",
  platform: "",
  search: "",
  showExecs: false,
  theme: localStorage.getItem("qx_theme") || "light",
  sysStatus: null,
  fullOverview: null,
  executions: [],
  execsLoaded: false,
  quantStatus: null,
  plans: [],
  planStatusFilter: "",
  selectedPlanId: "",
  showSnapshot: false,
  portfolioContract: null,
};

const $ = (id) => document.getElementById(id);

function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function fmtNum(valStr, dec = null) {
  if (valStr === null || valStr === undefined || valStr === "") return "—";
  const s = String(valStr).trim();
  const sign = s.startsWith("-") ? "-" : s.startsWith("+") ? "+" : "";
  const body = s.replace(/^[+-]/, "");
  if (!/^\d+(\.\d+)?$/.test(body)) return s;
  let [intP, decP = ""] = body.split(".");
  intP = intP.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  if (dec !== null) decP = decP.padEnd(dec, "0").slice(0, dec);
  return decP ? `${sign}${intP}.${decP}` : `${sign}${intP}`;
}

function fmtSigned(valStr, suffix = "", dec = 2) {
  const n = parseFloat(valStr || "0");
  if (Number.isNaN(n)) return "—";
  const absStr = fmtNum(String(Math.abs(n).toFixed(dec)), dec);
  if (n > 0) return `+${absStr}${suffix}`;
  if (n < 0) return `-${absStr}${suffix}`;
  return `${absStr}${suffix}`;
}

function pnlCls(valStr) {
  const n = parseFloat(valStr || "0");
  if (n > 0) return "up";
  if (n < 0) return "dn";
  return "mut";
}

function accountToPlatform(acct) {
  const a = (acct || "").toLowerCase();
  if (a.startsWith("binance")) return "binance";
  if (a.startsWith("okx")) return "okx";
  return a;
}

function showToast(msg, isErr = false) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.toggle("err", isErr);
  el.classList.remove("hidden");
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.add("hidden"), isErr ? 4200 : 2600);
}

async function apiGet(url) {
  const res = await fetch(url);
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

/* ==================== SUBTLE WEBGL HALIDE SWEEP ==================== */
function initHalideShader() {
  const canvas = $("halide-shader");
  if (!canvas) return;
  const gl = canvas.getContext("webgl", { alpha: true, premultipliedAlpha: false });
  if (!gl) return;

  const vsSrc = "attribute vec2 p; void main(){ gl_Position = vec4(p, 0.0, 1.0); }";
  const fsSrc = `
    precision mediump float;
    uniform vec2 u_res;
    uniform float u_time;
    uniform float u_dark;
    void main() {
      vec2 uv = gl_FragCoord.xy / u_res;
      float beam = exp(-pow((uv.x * 0.8 + uv.y * 0.4 - (0.55 + 0.15 * sin(u_time * 0.22))), 2.0) * 18.0);
      vec3 col = u_dark > 0.5 ? vec3(0.84, 0.90, 0.98) : vec3(1.0);
      gl_FragColor = vec4(col, beam * (u_dark > 0.5 ? 0.12 : 0.22));
    }
  `;
  const compile = (type, src) => {
    const s = gl.createShader(type);
    gl.shaderSource(s, src);
    gl.compileShader(s);
    return s;
  };
  const prog = gl.createProgram();
  gl.attachShader(prog, compile(gl.VERTEX_SHADER, vsSrc));
  gl.attachShader(prog, compile(gl.FRAGMENT_SHADER, fsSrc));
  gl.linkProgram(prog);
  gl.useProgram(prog);

  const buf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, -1, 1, 1, -1, 1, 1]), gl.STATIC_DRAW);
  const loc = gl.getAttribLocation(prog, "p");
  gl.enableVertexAttribArray(loc);
  gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);

  const uRes = gl.getUniformLocation(prog, "u_res");
  const uTime = gl.getUniformLocation(prog, "u_time");
  const uDark = gl.getUniformLocation(prog, "u_dark");

  const resize = () => {
    const r = canvas.parentElement.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) {
      canvas.width = r.width;
      canvas.height = r.height;
      gl.viewport(0, 0, canvas.width, canvas.height);
    }
  };
  resize();
  window.addEventListener("resize", resize);

  const t0 = performance.now();
  const frame = (now) => {
    if (canvas.width > 0) {
      gl.uniform2f(uRes, canvas.width, canvas.height);
      gl.uniform1f(uTime, (now - t0) / 1000);
      gl.uniform1f(uDark, state.theme === "graphite" ? 1.0 : 0.0);
      gl.drawArrays(gl.TRIANGLES, 0, 6);
    }
    requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);
}

/* ==================== THEME & DATA FETCH (ONLY ON LOAD / IMPORT / MUTATION) ==================== */
function applyTheme() {
  const dark = state.theme === "graphite";
  document.body.classList.toggle("theme-graphite", dark);
  $("chk-theme").checked = dark;
}

async function fetchBackendData() {
  try {
    const [sys, ov, qStatus, plansData] = await Promise.all([
      apiGet("/api/system/status"),
      apiGet("/api/pms/overview"),
      apiGet("/api/quant/status").catch(() => null),
      apiGet("/api/plans").catch(() => ({ items: [] })),
    ]);
    state.sysStatus = sys;
    state.fullOverview = ov;
    state.quantStatus = qStatus;
    state.plans = plansData.items || [];
    if (!state.selectedPlanId && state.plans.length) {
      state.selectedPlanId = state.plans[0].id;
    }
    state.execsLoaded = false;

    const dates = (ov.holdings || []).map((h) => h.snapshot_date).filter(Boolean).sort();
    $("as-of-date").textContent = dates.length ? dates[dates.length - 1] : "";

    renderStatus();
    renderPortfolioAll();
    renderPlansView();
    renderQuantView();
  } catch (err) {
    showToast(`加载失败: ${err.message}`, true);
  }
}

async function ensureExecutionsLoaded() {
  if (state.execsLoaded) return;
  try {
    state.executions = await apiGet("/api/pms/executions?limit=500");
    state.execsLoaded = true;
  } catch (err) {
    showToast(`成交流水加载失败: ${err.message}`, true);
  }
}

/* ==================== ZERO-LAG CLIENT-SIDE RENDERING ==================== */
function renderStatus() {
  const q = state.sysStatus?.quant || {};
  const breaker = Boolean(q.circuit_breaker_active);
  const dd = q.daily_drawdown_pct || "0.00";
  const lim = q.kill_switch_limit_pct || "5.00";

  $("breaker-top").classList.toggle("hidden", !breaker);
  $("breaker-top-dd").textContent = `-${dd}% / ${lim}%`;
  $("sig-dot").className = `signal-dot ${breaker ? "brk" : ""}`;
  $("foot-rg-val").textContent = breaker ? `⛔ -${dd}%` : `${dd}% / ${lim}%`;

  $("q-dd-hero").textContent = `${dd}%`;
  $("q-spec-dd").textContent = `${dd}% / ${lim}%`;
  $("q-ft-status").textContent = breaker ? "STOPPED" : (q.freqtrade_status || "OFFLINE");
  $("link-frequi").href = q.freqtrade_url || "http://127.0.0.1:8080";
  $("btn-rg-reset").classList.toggle("hidden", !breaker);

  const ds = parseFloat(q.day_start_equity_usdt || "0");
  const eqEl = $("q-equity-meta");
  if (ds > 0) {
    eqEl.textContent = `${fmtNum(q.day_start_equity_usdt, 2)} → ${fmtNum(q.current_equity_usdt, 2)} USDT`;
    eqEl.classList.remove("hidden");
  } else {
    eqEl.classList.add("hidden");
  }

  const fill = $("q-dd-fill");
  const pct = Math.min(100, (parseFloat(dd) / Math.max(0.01, parseFloat(lim))) * 100);
  fill.style.width = `${pct}%`;
  fill.className = `dd-fill ${breaker ? "brk" : pct >= 60 ? "warn" : ""}`;
}

function getFilteredHoldings() {
  const all = state.fullOverview?.holdings || [];
  const q = state.search.trim().toLowerCase();
  return all.filter((h) => {
    if (state.currency && h.currency !== state.currency) return false;
    if (state.platform && accountToPlatform(h.account) !== state.platform) return false;
    if (q) {
      const hay = `${h.symbol} ${h.asset_name || ""} ${PLATFORM_NAMES[accountToPlatform(h.account)] || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function renderPortfolioAll() {
  renderLeftCurrencyIndex();
  renderAllocationBar();
  renderMainTable();
}

function renderLeftCurrencyIndex() {
  const groupsMap = {};
  for (const g of state.fullOverview?.currency_groups || []) {
    groupsMap[g.currency] = g;
  }

  const activeCcy = state.currency || (groupsMap.CNY ? "CNY" : (state.fullOverview?.currency_groups?.[0]?.currency || "CNY"));
  const activeG = groupsMap[activeCcy];
  const meta = CCY_META[activeCcy] || { name: activeCcy, sym: "" };

  $("cur-hero").innerHTML = activeG
    ? `
      <div class="hero-lbl">${esc(meta.name)}</div>
      <div class="light-num">${esc(meta.sym)}${esc(fmtNum(activeG.total_assets, 2))}</div>
      <div class="hero-pnl ${pnlCls(activeG.cumulative_pnl)}">${esc(fmtSigned(activeG.cumulative_pnl))}</div>
    `
    : `
      <div class="hero-lbl">资产</div>
      <div class="light-num">—</div>
    `;

  const allBtn = `
    <button type="button" class="ci ${!state.currency ? "on" : ""}" data-ccy="">
      <span class="ci-tag">ALL</span>
      <span class="ci-val" style="font-size:14.5px">全部</span>
      <span class="ci-pnl"></span>
    </button>`;

  const rows = ["CNY", "HKD", "USD", "USDT"]
    .map((ccy) => {
      const m = CCY_META[ccy];
      const g = groupsMap[ccy];
      const total = g ? `${m.sym}${fmtNum(g.total_assets, 0)}` : `${m.sym}0`;
      const pnl = g ? g.cumulative_pnl : "0";
      return `
        <button type="button" class="ci ${state.currency === ccy ? "on" : ""}" data-ccy="${ccy}">
          <span class="ci-tag">${ccy}</span>
          <span class="ci-val">${esc(total)}</span>
          <span class="ci-pnl ${pnlCls(pnl)}">${esc(fmtSigned(pnl, "", 0))}</span>
        </button>`;
    })
    .join("");

  const idx = $("cur-index");
  idx.innerHTML = allBtn + rows;
  idx.querySelectorAll(".ci").forEach((btn) => {
    btn.addEventListener("click", () => {
      // Instant client-side filter (0ms!)
      state.currency = btn.dataset.ccy;
      renderPortfolioAll();
    });
  });
}

function renderAllocationBar() {
  const card = $("alloc-card");
  if (state.showExecs) {
    card.classList.add("hidden");
    return;
  }
  const rows = getFilteredHoldings().filter((h) => parseFloat(h.market_value) > 0);
  // Show proportional bar when viewing a single currency (strictly same-currency math, no FX mixing!)
  const ccys = new Set(rows.map((r) => r.currency));
  if (!rows.length || ccys.size !== 1) {
    card.classList.add("hidden");
    return;
  }

  const total = rows.reduce((acc, r) => acc + parseFloat(r.market_value), 0);
  if (total <= 0) {
    card.classList.add("hidden");
    return;
  }

  const sorted = [...rows].sort((a, b) => parseFloat(b.market_value) - parseFloat(a.market_value));
  const top = sorted.slice(0, 6);
  const restVal = sorted.slice(6).reduce((acc, r) => acc + parseFloat(r.market_value), 0);
  const items = top.map((r) => ({
    label: r.asset_name && r.asset_name !== r.symbol ? r.asset_name : r.symbol,
    pct: (parseFloat(r.market_value) / total) * 100,
  }));
  if (restVal > 0) items.push({ label: "其他", pct: (restVal / total) * 100 });

  $("alloc-bar").innerHTML = items
    .map((it, i) => `<div class="alloc-seg" style="width:${it.pct.toFixed(2)}%;background:${ALLOC_PALETTE[i % ALLOC_PALETTE.length]}" title="${esc(it.label)} ${it.pct.toFixed(1)}%"></div>`)
    .join("");

  $("alloc-legend").innerHTML = items
    .map(
      (it, i) =>
        `<span class="al-item"><i class="al-dot" style="background:${ALLOC_PALETTE[i % ALLOC_PALETTE.length]}"></i><span>${esc(it.label)}</span><strong class="mono">${it.pct.toFixed(1)}%</strong></span>`
    )
    .join("");

  card.classList.remove("hidden");
}

function platformHeaderSelectHtml() {
  const opts = [
    ["", "全部平台"],
    ["eastmoney", "东方财富"],
    ["ant_fund", "蚂蚁基金"],
    ["za_bank", "众安银行"],
    ["binance", "币安"],
    ["okx", "欧易"],
  ];
  return `<select class="hdr-select" id="hdr-platform-select" aria-label="按平台筛选">${opts
    .map(([v, lbl]) => `<option value="${v}" ${state.platform === v ? "selected" : ""}>${lbl}</option>`)
    .join("")}</select>`;
}

function renderMainTable() {
  const head = $("tbl-head");
  const body = $("tbl-body");
  $("btn-toggle-execs").classList.toggle("active", state.showExecs);

  if (state.showExecs) {
    const q = state.search.trim().toLowerCase();
    const rows = state.executions.filter((r) => {
      if (state.currency && r.currency !== state.currency) return false;
      if (state.platform && accountToPlatform(r.account) !== state.platform) return false;
      if (q && !`${r.symbol} ${r.account}`.toLowerCase().includes(q)) return false;
      return true;
    });
    $("pms-title").textContent = "成交流水";

    head.innerHTML = `
      <tr>
        <th>时间</th>
        <th>${platformHeaderSelectHtml()}</th>
        <th>标的</th>
        <th>方向</th>
        <th class="num">数量</th>
        <th class="num">成交价</th>
        <th class="num">已实现盈亏</th>
      </tr>`;
    bindPlatformHeaderSelect();

    if (!rows.length) {
      body.innerHTML = `<tr><td colspan="7"><div class="empty-box">暂无记录</div></td></tr>`;
      return;
    }

    body.innerHTML = rows
      .map((r) => {
        const isBuy = r.side.includes("BUY") || r.side.includes("OPEN");
        const pName = PLATFORM_NAMES[accountToPlatform(r.account)] || r.account;
        return `
          <tr>
            <td class="mono mut">${esc(r.traded_at)}</td>
            <td>${esc(pName)}</td>
            <td class="mono" style="font-weight:700">${esc(r.symbol)}</td>
            <td><span class="pill ${isBuy ? "pill-up" : "pill-dn"}">${esc(SIDE_LABELS[r.side] || r.side)}</span></td>
            <td class="num">${esc(fmtNum(r.qty))}</td>
            <td class="num">${esc(fmtNum(r.price))} <span class="mut">${esc(r.currency)}</span></td>
            <td class="num ${pnlCls(r.realized_pnl)}" style="font-weight:600">${esc(fmtSigned(r.realized_pnl))}</td>
          </tr>`;
      })
      .join("");
    return;
  }

  // Holdings Table
  const rows = getFilteredHoldings();
  const showCcyCol = !state.currency;
  const colSpan = showCcyCol ? 7 : 6;
  $("pms-title").textContent = state.currency ? `持仓 · ${state.currency}` : "持仓";

  head.innerHTML = `
    <tr>
      <th>标的</th>
      <th>${platformHeaderSelectHtml()}</th>
      ${showCcyCol ? "<th>币种</th>" : ""}
      <th class="num">数量</th>
      <th class="num">均价 / 市价</th>
      <th class="num">市值</th>
      <th class="num">浮盈亏</th>
    </tr>`;
  bindPlatformHeaderSelect();

  if (!rows.length) {
    body.innerHTML = `
      <tr><td colspan="${colSpan}">
        <div class="empty-box">
          <div>暂无持仓</div>
          <button type="button" class="ink-btn fill" id="btn-empty-import">导入账单</button>
        </div>
      </td></tr>`;
    $("btn-empty-import")?.addEventListener("click", openDrawer);
    return;
  }

  body.innerHTML = rows
    .map((h) => {
      const pName = PLATFORM_NAMES[accountToPlatform(h.account)] || h.account;
      const dispName = h.asset_name || h.symbol;
      const showCode = dispName.toUpperCase() !== h.symbol.toUpperCase();
      const hasCost = parseFloat(h.avg_cost) > 0;
      const hasRef = parseFloat(h.reference_price) > 0;
      const priceHtml =
        hasCost && hasRef
          ? `<span class="mut">${esc(fmtNum(h.avg_cost))}</span> / <strong>${esc(fmtNum(h.reference_price))}</strong>`
          : hasRef
            ? `<strong>${esc(fmtNum(h.reference_price))}</strong>`
            : hasCost
              ? esc(fmtNum(h.avg_cost))
              : `<span class="mut">—</span>`;

      const uCls = pnlCls(h.unrealized_pnl);
      const uNum = parseFloat(h.unrealized_pnl || "0");
      const pnlHtml =
        uNum !== 0
          ? `${esc(fmtSigned(h.unrealized_pnl))} <span style="font-size:12px">(${esc(fmtSigned(h.unrealized_pnl_pct, "%"))})</span>`
          : `<span class="mut">—</span>`;

      return `
        <tr>
          <td>
            <div class="asset-name">${esc(dispName)}</div>
            ${showCode ? `<div class="asset-code">${esc(h.symbol)}</div>` : ""}
          </td>
          <td>${esc(pName)}</td>
          ${showCcyCol ? `<td class="mono mut">${esc(h.currency)}</td>` : ""}
          <td class="num">${esc(fmtNum(h.qty))}</td>
          <td class="num">${priceHtml}</td>
          <td class="num" style="font-weight:700;font-size:15px">${esc(fmtNum(h.market_value, 2))}</td>
          <td class="num ${uCls}" style="font-weight:600">${pnlHtml}</td>
        </tr>`;
    })
    .join("");
}

function bindPlatformHeaderSelect() {
  const sel = $("hdr-platform-select");
  if (!sel) return;
  sel.addEventListener("change", (e) => {
    // 0ms instant client-side filter!
    state.platform = e.target.value;
    renderAllocationBar();
    renderMainTable();
  });
}

/* ==================== VIEW 2: PLANS (P2) ==================== */
function getFilteredPlans() {
  if (!state.planStatusFilter) return state.plans;
  return state.plans.filter((p) => p.status === state.planStatusFilter);
}

async function renderPlansView() {
  document.querySelectorAll("#plan-status-tabs .ptab").forEach((b) => {
    b.classList.toggle("on", b.dataset.status === state.planStatusFilter);
  });
  $("btn-toggle-snapshot").classList.toggle("active", state.showSnapshot);

  const filtered = getFilteredPlans();
  if (filtered.length && !filtered.some((p) => p.id === state.selectedPlanId)) {
    state.selectedPlanId = filtered[0].id;
  }

  // Render left list (0ms client-side)
  const listEl = $("plan-list");
  if (!filtered.length) {
    listEl.innerHTML = `<div class="empty-box" style="padding:28px 8px">暂无计划</div>`;
  } else {
    listEl.innerHTML = filtered
      .map((p) => {
        const act = PLAN_ACTION_META[p.action] || { label: p.action, cls: "" };
        const st = PLAN_STATUS_META[p.status] || { label: p.status, cls: "" };
        const disp = p.asset_name || p.target_symbol;
        return `
          <button type="button" class="pl-row ${p.id === state.selectedPlanId ? "on" : ""}" data-pid="${esc(p.id)}">
            <div class="pl-main">
              <div class="pl-name">${esc(disp)}</div>
              <div class="pl-sub">${esc(p.venue)} · ${esc(p.target_symbol)}</div>
            </div>
            <div class="pl-right">
              <span class="pill ${act.cls}">${esc(act.label)}</span>
              <span class="pl-sub">${esc(st.label)}</span>
            </div>
          </button>`;
      })
      .join("");
    listEl.querySelectorAll(".pl-row").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.selectedPlanId = btn.dataset.pid;
        state.showSnapshot = false;
        renderPlansView();
      });
    });
  }

  const box = $("plan-content");
  if (state.showSnapshot) {
    if (state.portfolioContract === null) {
      try {
        state.portfolioContract = await apiGet("/api/pms/portfolio-snapshot");
      } catch {
        state.portfolioContract = [];
      }
    }
    box.innerHTML = `<pre class="code-plate">${esc(JSON.stringify(state.portfolioContract, null, 2))}</pre>`;
    return;
  }

  const current = filtered.find((p) => p.id === state.selectedPlanId);
  if (!current) {
    box.innerHTML = `
      <div class="empty-box">
        <div>暂无交易计划</div>
        <button type="button" class="ink-btn fill" id="btn-empty-gen-plan">生成计划</button>
      </div>`;
    $("btn-empty-gen-plan")?.addEventListener("click", generatePlansNow);
    return;
  }

  const act = PLAN_ACTION_META[current.action] || { label: current.action, cls: "" };
  const st = PLAN_STATUS_META[current.status] || { label: current.status, cls: "" };
  const disp = current.asset_name || current.target_symbol;
  const posPctStr = `${current.suggested_position_pct > 0 ? "+" : ""}${Number(current.suggested_position_pct).toFixed(1)}%`;

  const renderReasons = (arr) =>
    (arr || [])
      .map((r) => {
        const srcLink = r.source_url
          ? `<a class="pd-src" href="${esc(r.source_url)}" target="_blank" rel="noopener noreferrer">↗ ${esc(r.source_name || "信源")}${r.published_at ? " · " + esc(r.published_at.slice(0, 16).replace("T", " ")) : ""}</a>`
          : r.source_name
            ? `<div class="pd-src mut">${esc(r.source_name)}</div>`
            : "";
        return `<li><div>${esc(r.point)}</div>${srcLink}</li>`;
      })
      .join("");

  const outcomeOpts = Object.entries(OUTCOME_LABELS)
    .map(([v, lbl]) => `<option value="${v}" ${(current.outcome_tag || "") === v ? "selected" : ""}>${lbl}</option>`)
    .join("");

  box.innerHTML = `
    <div class="plan-detail">
      <div class="pd-head">
        <div class="pd-title-wrap">
          <div class="pd-title">
            <span>${esc(disp)}</span>
            <span class="pill ${act.cls}">${esc(act.label)}</span>
            <span class="pill ${st.cls}">${esc(st.label)}</span>
          </div>
          <div class="pd-meta">${esc(current.target_symbol)} · ${esc(current.venue)} · ${esc(current.currency)} · ${esc((current.created_at || "").slice(0, 16).replace("T", " "))}</div>
        </div>
        <button type="button" class="ink-btn sm" id="btn-del-plan">删除</button>
      </div>

      <div class="pd-kpi-grid">
        <div class="pd-kpi">
          <div class="pd-kpi-lbl">参考价</div>
          <div class="pd-kpi-val">${esc(fmtNum(current.reference_price))}</div>
        </div>
        <div class="pd-kpi">
          <div class="pd-kpi-lbl">仓位变化</div>
          <div class="pd-kpi-val ${pnlCls(current.suggested_position_pct)}">${esc(posPctStr)}</div>
        </div>
        <div class="pd-kpi">
          <div class="pd-kpi-lbl">止损价</div>
          <div class="pd-kpi-val dn">${esc(fmtNum(current.stop_loss_price))}</div>
        </div>
        <div class="pd-kpi">
          <div class="pd-kpi-lbl">止盈目标</div>
          <div class="pd-kpi-val up">${esc(fmtNum(current.take_profit_price))}</div>
        </div>
      </div>

      <div class="pd-thesis-grid">
        <div class="pd-box">
          <div class="pd-box-title">看多依据</div>
          <ul class="pd-reasons">${renderReasons(current.bull_reasons)}</ul>
        </div>
        <div class="pd-box">
          <div class="pd-box-title">看空与风险</div>
          <ul class="pd-reasons">${renderReasons(current.bear_reasons)}</ul>
          <div class="pd-inval"><strong>失效条件：</strong>${esc(current.invalidation_condition)}</div>
        </div>
      </div>

      <div class="pd-actions-grid">
        <div class="pd-box">
          <div class="pd-box-title">审批决策</div>
          <div class="pd-form-row">
            <input id="inp-decision-note" type="text" class="text-inp" placeholder="备注" value="${esc(current.decision_note || "")}" />
            <button type="button" class="ink-btn fill sm" id="btn-adopt-plan">采纳</button>
            <button type="button" class="ink-btn danger sm" id="btn-reject-plan">驳回</button>
          </div>
        </div>
        <div class="pd-box">
          <div class="pd-box-title">人工复盘</div>
          <div class="pd-form-row">
            <select id="sel-outcome-tag" class="hdr-select">${outcomeOpts}</select>
            <input id="inp-outcome-note" type="text" class="text-inp" placeholder="复盘总结" value="${esc(current.outcome_note || "")}" />
            <button type="button" class="ink-btn sm" id="btn-save-review">保存</button>
          </div>
        </div>
      </div>
    </div>`;

  $("btn-adopt-plan").addEventListener("click", () => decideCurrentPlan(current.id, "ADOPTED"));
  $("btn-reject-plan").addEventListener("click", () => decideCurrentPlan(current.id, "REJECTED"));
  $("btn-save-review").addEventListener("click", () => reviewCurrentPlan(current.id));
  $("btn-del-plan").addEventListener("click", () => deleteCurrentPlan(current.id));
}

async function generatePlansNow() {
  const btn = $("btn-gen-plan");
  const rawSym = ($("inp-plan-symbol").value || "").trim();
  const symbols = rawSym ? rawSym.split(/[,，\s]+/).filter(Boolean) : null;
  btn.disabled = true;
  btn.textContent = "生成中...";
  try {
    const res = await fetch("/api/plans/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ symbols, max_plans: symbols ? symbols.length : 3 }),
    });
    if (!res.ok) throw new Error(await res.text());
    const data = await res.json();
    if (data.plans?.length) {
      state.selectedPlanId = data.plans[0].id;
      state.planStatusFilter = "";
      state.showSnapshot = false;
    }
    const modeTag = data.mode === "llm" ? "LLM" : "离线规则";
    showToast(`已生成 ${data.generated_count} 条计划（${modeTag}）`, Boolean(data.warning));
    await fetchBackendData();
  } catch (err) {
    showToast(`生成失败: ${err.message}`, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "生成计划";
  }
}

async function decideCurrentPlan(planId, status) {
  const note = ($("inp-decision-note")?.value || "").trim();
  try {
    const res = await fetch(`/api/plans/${encodeURIComponent(planId)}/decision`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status, decision_note: note }),
    });
    if (!res.ok) throw new Error(await res.text());
    const updated = await res.json();
    state.plans = state.plans.map((p) => (p.id === planId ? updated : p));
    showToast(status === "ADOPTED" ? "已采纳计划" : "已驳回计划");
    renderPlansView();
  } catch (err) {
    showToast(err.message, true);
  }
}

async function reviewCurrentPlan(planId) {
  const tag = $("sel-outcome-tag")?.value || null;
  const note = ($("inp-outcome-note")?.value || "").trim();
  try {
    const res = await fetch(`/api/plans/${encodeURIComponent(planId)}/review`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ outcome_tag: tag || null, outcome_note: note }),
    });
    if (!res.ok) throw new Error(await res.text());
    const updated = await res.json();
    state.plans = state.plans.map((p) => (p.id === planId ? updated : p));
    showToast("复盘已保存");
    renderPlansView();
  } catch (err) {
    showToast(err.message, true);
  }
}

async function deleteCurrentPlan(planId) {
  try {
    const res = await fetch(`/api/plans/${encodeURIComponent(planId)}`, { method: "DELETE" });
    if (!res.ok) throw new Error(await res.text());
    state.plans = state.plans.filter((p) => p.id !== planId);
    if (state.selectedPlanId === planId) {
      state.selectedPlanId = state.plans[0]?.id || "";
    }
    showToast("已删除计划");
    renderPlansView();
  } catch (err) {
    showToast(err.message, true);
  }
}

/* ==================== VIEW 3: QUANT (P1) ==================== */
function renderQuantView() {
  const qs = state.quantStatus || {};
  const strats = qs.available_strategies || ["QuantXDemoMomentum5m"];
  const sel = $("sel-eval-strategy");
  const prev = sel.value;
  sel.innerHTML = strats.map((s) => `<option value="${esc(s)}">${esc(s)}</option>`).join("");
  if (prev && strats.includes(prev)) sel.value = prev;

  const runs = qs.eval_runs || [];
  const openPos = qs.open_positions || [];
  let html = "";

  if (openPos.length) {
    html += `
      <table class="dense" style="margin-bottom:14px">
        <thead>
          <tr><th>实时持仓</th><th>方向 / 杠杆</th><th class="num">保证金</th><th class="num">开仓价</th><th class="num">现价</th><th class="num">强平缓冲</th><th class="num">浮盈亏</th></tr>
        </thead>
        <tbody>
          ${openPos
            .map(
              (p) => `
            <tr>
              <td class="mono" style="font-weight:700">${esc(p.pair)}</td>
              <td><span class="pill ${p.is_short ? "pill-dn" : "pill-up"}">${p.is_short ? "空" : "多"} ${esc(p.leverage)}x</span></td>
              <td class="num">${esc(fmtNum(p.stake_amount, 2))}</td>
              <td class="num">${esc(fmtNum(p.open_rate))}</td>
              <td class="num">${esc(fmtNum(p.current_rate))}</td>
              <td class="num">${esc(p.liquidation_buffer_pct)}%</td>
              <td class="num ${pnlCls(p.profit_abs)}" style="font-weight:700">${esc(fmtSigned(p.profit_abs))}</td>
            </tr>`
            )
            .join("")}
        </tbody>
      </table>`;
  }

  if (!runs.length) {
    html += `<div class="empty-box"><div>暂无评测记录</div></div>`;
  } else {
    html += `
      <table class="dense">
        <thead>
          <tr>
            <th>策略</th>
            <th>Gate 1</th>
            <th class="num">Sharpe</th>
            <th class="num">最大回撤</th>
            <th class="num">交易数</th>
            <th>结论</th>
            <th>说明</th>
          </tr>
        </thead>
        <tbody>
          ${runs
            .map((r) => {
              const pass = r.verdict === "PASS";
              const notes = [
                ...(r.report?.gate1?.violations || []),
                ...(r.report?.gate1?.lookahead_flags || []),
                ...(r.report?.gate2?.reasons || []),
              ];
              const detail = notes.length ? notes.join("；") : "可入 Dry-run";
              return `
                <tr>
                  <td class="mono" style="font-weight:700">${esc(r.strategy_name)}</td>
                  <td><span class="pill ${r.gate1_passed ? "pill-up" : "pill-dn"}">${r.gate1_passed ? "通过" : "拦截"}</span></td>
                  <td class="num">${r.oos_sharpe !== null ? Number(r.oos_sharpe).toFixed(2) : "—"}</td>
                  <td class="num">${r.oos_max_dd !== null ? `${Number(r.oos_max_dd).toFixed(2)}%` : "—"}</td>
                  <td class="num">${r.oos_trades !== null ? r.oos_trades : "—"}</td>
                  <td><span class="pill ${pass ? "pill-up" : "pill-dn"}">${esc(r.verdict)}</span></td>
                  <td class="mut">${esc(detail)}</td>
                </tr>`;
            })
            .join("")}
        </tbody>
      </table>`;
  }

  $("quant-body").innerHTML = html;
}

/* ==================== UNIFIED FOLDER IMPORT ==================== */
function openDrawer() {
  $("drawer-backdrop").classList.remove("hidden");
  $("import-drawer").classList.remove("hidden");
}

function closeDrawer() {
  $("drawer-backdrop").classList.add("hidden");
  $("import-drawer").classList.add("hidden");
}

function formatImportLog(data) {
  const lines = [
    `共扫描 ${data.scanned ?? 0} 个文件 | 导入 ${(data.results || []).length} | 跳过 ${(data.skipped || []).length} | 失败 ${(data.errors || []).length}`,
    "",
  ];
  for (const r of data.results || []) {
    lines.push(`[✓] ${PLATFORM_NAMES[r.institution] || r.institution} · ${r.source_file}（成交 +${r.executions_inserted} / 快照 ${r.snapshots_upserted}）`);
  }
  for (const e of data.errors || []) {
    lines.push(`[✕] ${e.file}：${e.error}`);
  }
  return lines.join("\n");
}

async function importLocalFolder() {
  const folderPath = $("inp-folder-path").value.trim();
  if (!folderPath) return showToast("请输入账单文件夹路径", true);
  localStorage.setItem("qx_last_bills_dir", folderPath);

  const btn = $("btn-import-folder");
  const log = $("import-log");
  btn.disabled = true;
  log.classList.remove("hidden");
  log.textContent = `正在扫描导入：${folderPath} ...`;

  try {
    const res = await fetch("/api/pms/import/folder", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        folder_path: folderPath,
        pdf_password: $("inp-pdf-password").value.trim() || null,
        auto_confirm_za_bank: true,
      }),
    });
    if (!res.ok) throw new Error(await res.text());
    const data = await res.json();
    log.textContent = formatImportLog(data);
    showToast(`导入成功 ${(data.results || []).length} 个账单`, (data.errors || []).length > 0);
    await fetchBackendData();
  } catch (err) {
    log.textContent = `[失败] ${err.message}`;
    showToast(err.message, true);
  } finally {
    btn.disabled = false;
  }
}

async function importPickedFolder(files) {
  const valid = Array.from(files || []).filter((f) => /\.(csv|pdf)$/i.test(f.name));
  if (!valid.length) return;
  const log = $("import-log");
  log.classList.remove("hidden");
  log.textContent = `正在解析 ${valid.length} 个账单文件...`;

  const fd = new FormData();
  for (const f of valid) fd.append("files", f, f.webkitRelativePath || f.name);
  const pwd = $("inp-pdf-password").value.trim();
  if (pwd) fd.append("pdf_password", pwd);

  try {
    const res = await fetch("/api/pms/import/files", { method: "POST", body: fd });
    const data = await res.json();
    log.textContent = formatImportLog(data);
    showToast(`导入成功 ${(data.results || []).length} 个账单`, (data.errors || []).length > 0);
    await fetchBackendData();
  } catch (err) {
    log.textContent = `[失败] ${err.message}`;
    showToast(err.message, true);
  }
}

/* ==================== VIEW SWITCH & BOOTSTRAP ==================== */
function switchView(v) {
  state.view = v;
  document.querySelectorAll(".rn-btn").forEach((b) => b.classList.toggle("on", b.dataset.view === v));
  document.querySelectorAll(".view").forEach((el) => el.classList.toggle("on", el.id === `view-${v}`));
  document.querySelectorAll(".cur-pane").forEach((el) => el.classList.toggle("on", el.id === `left-${v}`));

  if (v === "plans") {
    renderPlansView();
  } else if (v === "quant") {
    renderQuantView();
  }
}

document.addEventListener("DOMContentLoaded", () => {
  applyTheme();
  initHalideShader();
  const savedDir = localStorage.getItem("qx_last_bills_dir");
  if (savedDir && $("inp-folder-path")) $("inp-folder-path").value = savedDir;

  $("chk-theme").addEventListener("change", (e) => {
    state.theme = e.target.checked ? "graphite" : "light";
    localStorage.setItem("qx_theme", state.theme);
    applyTheme();
  });

  document.querySelectorAll(".rn-btn").forEach((b) => {
    b.addEventListener("click", () => switchView(b.dataset.view));
  });

  $("foot-rg").addEventListener("click", () => switchView("quant"));
  $("btn-open-import").addEventListener("click", openDrawer);
  $("btn-close-drawer").addEventListener("click", closeDrawer);
  $("drawer-backdrop").addEventListener("click", closeDrawer);

  $("btn-import-folder").addEventListener("click", importLocalFolder);
  $("inp-folder-picker").addEventListener("change", (e) => importPickedFolder(e.target.files));

  $("filter-search").addEventListener("input", (e) => {
    state.search = e.target.value;
    renderAllocationBar();
    renderMainTable();
  });

  $("btn-toggle-execs").addEventListener("click", async () => {
    state.showExecs = !state.showExecs;
    if (state.showExecs) await ensureExecutionsLoaded();
    renderAllocationBar();
    renderMainTable();
  });

  $("btn-sync-ft").addEventListener("click", async () => {
    try {
      const res = await fetch("/api/pms/import/freqtrade-sync", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      if (!res.ok) {
        const err = await res.json();
        showToast(err.detail || "未检测到本地 Freqtrade 数据库", true);
        return;
      }
      const r = await res.json();
      showToast(`已同步量化成交 +${r.executions_inserted} 笔`);
      await fetchBackendData();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  $("btn-gen-plan").addEventListener("click", generatePlansNow);
  $("btn-toggle-snapshot").addEventListener("click", () => {
    state.showSnapshot = !state.showSnapshot;
    if (state.showSnapshot) state.portfolioContract = null;
    renderPlansView();
  });
  document.querySelectorAll("#plan-status-tabs .ptab").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.planStatusFilter = btn.dataset.status;
      state.showSnapshot = false;
      renderPlansView();
    });
  });

  $("btn-run-eval").addEventListener("click", async () => {
    const strat = $("sel-eval-strategy").value;
    const btn = $("btn-run-eval");
    btn.disabled = true;
    try {
      const res = await fetch("/api/quant/eval", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ strategy_name: strat }),
      });
      if (!res.ok) throw new Error(await res.text());
      const r = await res.json();
      showToast(`${r.strategy_name} #${r.trial_index} → ${r.verdict}`, r.verdict !== "PASS");
      await fetchBackendData();
    } catch (err) {
      showToast(`评测失败: ${err.message}`, true);
    } finally {
      btn.disabled = false;
    }
  });

  $("btn-rg-check").addEventListener("click", async () => {
    const res = await fetch("/api/quant/risk/check", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    const data = await res.json();
    showToast(data.online ? `巡检完成：日回撤 ${data.state.daily_drawdown_pct}%` : "Freqtrade 当前离线");
    await fetchBackendData();
  });

  $("btn-rg-kill").addEventListener("click", async () => {
    if (!confirm("确认触发全局熔断？将发送 /stopbuy 与 /forceexit all。")) return;
    await fetch("/api/quant/risk/kill-switch", { method: "POST" });
    showToast("⛔ 已触发全局熔断", true);
    await fetchBackendData();
  });

  $("btn-rg-reset").addEventListener("click", async () => {
    await fetch("/api/quant/risk/reset", { method: "POST" });
    showToast("熔断状态已解除");
    await fetchBackendData();
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") return closeDrawer();
    if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) return;
    if (e.key === "1") switchView("portfolio");
    else if (e.key === "2") switchView("plans");
    else if (e.key === "3") switchView("quant");
    else if (e.key.toLowerCase() === "i") openDrawer();
  });

  fetchBackendData();
});
