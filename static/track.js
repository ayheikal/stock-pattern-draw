(() => {
  const $ = (id) => document.getElementById(id);
  const state = { result: null, sortKey: "bullEdge", sortDir: -1, poll: null };
  const escapeHtml = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const pct = (v, signed = true) => (v == null ? "—" : `${signed && v > 0 ? "+" : ""}${v.toFixed(2)}%`);
  const share = (v) => (v == null ? "—" : `${v.toFixed(1)}%`);
  const cls = (v) => (v == null ? "" : v > 0 ? "up" : v < 0 ? "down" : "");
  const BIAS_CLS = { Bullish: "bullish", "Mildly bullish": "bullish", Neutral: "", "Mildly bearish": "bearish", Bearish: "bearish" };
  const EDGE_PP = 2; // colour threshold for the detailed table
  const MIN_SIGNALS = 30, MIN_EDGE = 3;
  // +1 / -1 when a hit rate beats / trails the base rate by more than luck explains, else 0.
  // The chart page gets the same rule from the server (pattern_verdict in app/backtest.py): change both together.
  function significance(rate, base, n) {
    if (rate == null || base == null || !n || n < MIN_SIGNALS) return 0;
    const p = base / 100, se = Math.sqrt((p * (1 - p)) / n) * 100, edge = rate - base;
    return edge >= MIN_EDGE && edge >= 2 * se ? 1 : edge <= -MIN_EDGE && edge <= -2 * se ? -1 : 0;
  }

  function setStatus(msg, isError = false) {
    const el = $("status");
    el.hidden = !msg;
    el.innerHTML = msg || "";
    el.classList.toggle("error", isError);
  }

  const params = () => new URLSearchParams({ universe: $("universe").value, interval: $("interval").value, range: $("range").value });

  async function loadUniverses() {
    const u = await (await fetch("/api/universes")).json();
    $("universe").innerHTML = Object.entries(u).map(([k, v]) => `<option value="${k}">${escapeHtml(v.label)} (${v.count})</option>`).join("");
    try {
      const saved = JSON.parse(localStorage.getItem("track") || "{}");
      for (const k of ["universe", "interval", "range"]) if (saved[k]) $(k).value = saved[k];
    } catch (_) {}
    // a link can pick the watchlist (e.g. /track?universe=egx_top from Pick a trade); it wins over the saved choice
    const q = new URLSearchParams(location.search);
    for (const k of ["universe", "interval", "range"]) {
      if (q.get(k) && [...$(k).options].some((o) => o.value === q.get(k))) $(k).value = q.get(k);
    }
  }

  async function load() {
    try { localStorage.setItem("track", JSON.stringify({ universe: $("universe").value, interval: $("interval").value, range: $("range").value })); } catch (_) {}
    clearTimeout(state.poll);
    try {
      const res = await fetch(`/api/backtest?${params()}`);
      const body = await res.json();
      if (!res.ok) throw new Error(body.detail || `Request failed (${res.status})`);
      const running = body.status.running;
      $("run").disabled = running;
      $("run").textContent = body.result ? "Re-run" : "Run";
      state.result = body.result;
      render();
      if (running) {
        setStatus("Replaying the outlook over history… this takes about a minute for 30+ symbols.");
        state.poll = setTimeout(load, 3000);
      } else if (body.status.error) {
        setStatus(`The last run failed: ${escapeHtml(body.status.error)}`, true);
      } else if (body.result && body.result.rangeMissing) {
        setStatus("This saved result was made before periods existed, so it only has <b>All history</b>. Press <b>Re-run</b> to get the 6 month to 5 year views.");
      } else {
        setStatus(body.result ? "" : "No track record yet for this watchlist. Press <b>Run</b> to replay the outlook over its history (about a minute).");
      }
    } catch (err) {
      setStatus(escapeHtml(err.message), true);
    }
  }

  async function run() {
    $("run").disabled = true;
    try {
      const res = await fetch(`/api/backtest/run?${params()}`, { method: "POST" });
      if (!res.ok) throw new Error((await res.json()).detail || `Request failed (${res.status})`);
    } catch (err) {
      setStatus(escapeHtml(err.message), true);
    }
    load();
  }

  // Pool several buckets: weighted by signal count.
  function pool(buckets) {
    const n = buckets.reduce((a, b) => a + b.n, 0);
    const w = (k) => (n ? buckets.reduce((a, b) => a + (b[k] ?? 0) * b.n, 0) / n : null);
    const hasNet = buckets.some((b) => b.avgRNet != null); // results saved before costs were added have none
    return { n, asExpected: w("asExpected"), avgRet: w("avgRet"), targetFirst: w("targetFirst"), stopFirst: w("stopFirst"),
             avgR: w("avgR"), avgRNet: hasNet ? w("avgRNet") : null };
  }

  function verdict(o) {
    const bull = pool(o.buckets.filter((b) => BIAS_CLS[b.bias] === "bullish"));
    const bear = pool(o.buckets.filter((b) => BIAS_CLS[b.bias] === "bearish"));
    const baseUp = o.upShare, baseDown = 100 - o.upShare;
    const line = (label, p, base, word) => {
      if (!p.n) return "";
      const edge = p.asExpected - base;
      const sig = significance(p.asExpected, base, p.n);
      const tone = sig > 0 ? "good" : sig < 0 ? "bad" : "flat";
      const says = tone === "good" ? `a real but modest edge (+${edge.toFixed(1)} pts)` : tone === "bad" ? `worse than chance (${edge.toFixed(1)} pts)`
        : Math.abs(edge) < MIN_EDGE ? "no reliable edge" : `no reliable edge (a ${edge > 0 ? "+" : ""}${edge.toFixed(1)} pt gap is within luck for ${p.n.toLocaleString()} signals)`;
      return `<li class="${tone}"><b>${label} signals:</b> price ${word} after ${share(p.asExpected)} of them, vs ${share(base)} of all weeks, so <b>${says}</b>. `
        + `The trade plan hit its target first ${share(p.targetFirst)} of the time and its stop first ${share(p.stopFirst)}, averaging ${p.avgR >= 0 ? "+" : ""}${p.avgR.toFixed(2)} R per trade`
        + (p.avgRNet != null ? `, or <b class="${p.avgRNet > 0 ? "up" : "down"}">${p.avgRNet >= 0 ? "+" : ""}${p.avgRNet.toFixed(2)} R after costs</b>` : "") + `.</li>`;
    };
    return `<h2>Verdict</h2><ul>${line("Bullish", bull, baseUp, "rose")}${line("Bearish", bear, baseDown, "fell")}</ul>
      <p class="muted small">"R" is the result in units of the risk taken (entry to stop): +1 R means you made what you risked, −1 R means the stop was hit.</p>`;
  }

  function symbolRows(r) {
    return Object.entries(r.perSymbol).map(([sym, s]) => {
      const bull = pool(s.buckets.filter((b) => BIAS_CLS[b.bias] === "bullish"));
      const bear = pool(s.buckets.filter((b) => BIAS_CLS[b.bias] === "bearish"));
      return { symbol: sym, query: s.query, name: s.name, n: s.n, bullN: bull.n, bullUp: bull.asExpected, bullAvg: bull.avgRet,
               bullEdge: bull.n && s.upShare != null ? bull.asExpected - s.upShare : null,
               bearN: bear.n, bearDown: bear.asExpected, baseUp: s.upShare };
    });
  }

  // Plain verdict on a symbol's bullish signals (see significance(): a few lucky signals don't count).
  const VERDICTS = {
    useful: { label: "Useful", order: 0 },
    misleading: { label: "Misleading", order: 1 },
    unclear: { label: "Unclear", order: 2 },
    none: { label: "No edge", order: 3 },
    few: { label: "Not enough data", order: 4 },
  };

  function symbolVerdict(s) {
    if (!s.bullN || s.bullN < MIN_SIGNALS || s.baseUp == null) {
      const n = s.bullN || 0;
      return { key: "few", text: `Only ${n} bullish signal${n === 1 ? "" : "s"} in this period, too few to judge.` };
    }
    const edge = s.bullEdge;
    const sig = significance(s.bullUp, s.baseUp, s.bullN);
    const said = `When the chart said bullish, the price rose ${s.bullUp.toFixed(0)}% of the time`;
    const normal = `a normal week (${s.baseUp.toFixed(0)}%)`;
    if (sig > 0) return { key: "useful", text: `${said}, clearly more than ${normal}. Worth paying attention to.` };
    if (sig < 0) return { key: "misleading", text: `${said}, less than ${normal}. Don't buy on bullish signals here.` };
    if (Math.abs(edge) >= MIN_EDGE) {
      return { key: "unclear", text: `${said}, vs ${normal}. That gap could still be luck with only ${s.bullN} signals, so don't rely on it either way.` };
    }
    return { key: "none", text: `${said}, about the same as ${normal}. The signal doesn't help here.` };
  }

  // Same verdicts as for symbols, judged on how often price moved the way the pattern points.
  function patternVerdict(p) {
    if (p.asExpected == null || p.baseRate == null) return null; // neutral patterns point nowhere
    if (p.n < MIN_SIGNALS) return "few";
    const sig = significance(p.asExpected, p.baseRate, p.n);
    return sig > 0 ? "useful" : sig < 0 ? "misleading" : Math.abs(p.asExpected - p.baseRate) >= MIN_EDGE ? "unclear" : "none";
  }

  // Success: target reached before the stop. Results saved before this have no trades.
  function successCells(p) {
    if (!p.trades) return `<td class="num muted">—</td><td class="num muted">—</td>`;
    const tip = `${p.trades.toLocaleString()} trades · average ${p.avgR >= 0 ? "+" : ""}${p.avgR.toFixed(2)} R`;
    return `<td class="num" title="${tip}"><b>${share(p.targetFirst)}</b> <span class="muted small">of ${p.trades.toLocaleString()}</span></td>
      <td class="num" title="${tip}">${share(p.stopFirst)}</td>`;
  }

  // The By pattern and By indicator signal tables: key is "patterns" or "signals", id the matching element prefix.
  function renderPatterns(r, key = "patterns", id = "pattern", none = "No completed patterns in this period.") {
    const list = r[key];
    $(`${id}sMissing`).hidden = !!list;
    $(`${id}sWrap`).hidden = !list;
    if (!list) return;
    $(`${id}Note`).textContent = `price change over the ${r.horizon}`;
    const rows = list.map((p) => ({ ...p, v: patternVerdict(p) }));
    const order = (v) => (v ? VERDICTS[v].order : 5);
    rows.sort((a, b) => order(a.v) - order(b.v) || b.n - a.n);
    const edge = (p) => (p.asExpected == null || p.baseRate == null ? null : p.asExpected - p.baseRate);
    $(`${id}s`).querySelector("tbody").innerHTML = rows.length ? rows.map((p) => `
      <tr class="${p.small ? "small-n" : ""}">
        <td>${escapeHtml(p.name)} <span class="tag ${p.direction}">${p.direction}</span></td>
        <td class="num">${p.n.toLocaleString()}</td>
        <td class="num">${share(p.asExpected)}</td>
        <td class="num">${share(p.baseRate)}</td>
        <td class="num ${p.v === "useful" ? "up" : p.v === "misleading" ? "down" : p.v === "unclear" ? "unproven" : ""}">${edge(p) == null ? "—" : `${edge(p) > 0 ? "+" : ""}${edge(p).toFixed(1)} pts`}</td>
        <td class="num ${cls(p.avgRet)}">${pct(p.avgRet)}</td>
        ${key === "patterns" ? successCells(p) : ""}
        <td>${p.v ? `<span class="verdict-pill ${p.v}">${VERDICTS[p.v].label}</span>` : '<span class="muted small">points neither way</span>'}</td>
      </tr>`).join("") : `<tr><td colspan="${key === "patterns" ? 9 : 7}" class="muted">${none}</td></tr>`;
  }

  function renderSimple(rows) {
    const list = rows.map((s) => ({ ...s, v: symbolVerdict(s) }));
    list.sort((a, b) => VERDICTS[a.v.key].order - VERDICTS[b.v.key].order || Math.abs(b.bullEdge ?? 0) - Math.abs(a.bullEdge ?? 0));
    const allFew = list.length && list.every((s) => s.v.key === "few");
    $("fewHint").hidden = !allFew;
    $("simple").querySelector("tbody").innerHTML = list.map((s) => `
      <tr data-symbol="${escapeHtml(s.query)}">
        <td><div class="sym">${escapeHtml(s.query)}</div><div class="muted small">${escapeHtml(s.name)}</div></td>
        <td><span class="verdict-pill ${s.v.key}">${VERDICTS[s.v.key].label}</span><div class="plain">${escapeHtml(s.v.text)}</div></td>
      </tr>`).join("");
  }

  function setDetails(show) {
    $("detailsWrap").hidden = !show;
    $("simpleWrap").hidden = show;
    $("toggleDetails").textContent = show ? "Show simple view" : "Show details";
    try { localStorage.setItem("trackDetails", show ? "1" : ""); } catch (_) {}
  }

  function render() {
    const r = state.result;
    $("report").hidden = !r;
    if (!r) { $("meta").textContent = ""; return; }
    const o = r.overall;
    const since = r.since || Object.values(r.perSymbol).map((s) => s.from).sort()[0];
    $("meta").textContent = `${r.symbols} symbols · ${o.n.toLocaleString()} signals since ${since} · run ${new Date(r.generatedAt).toLocaleString()} (${r.seconds}s)`
      + (r.feePct != null ? ` · costs ${r.feePct}% per trade` : " · made before costs were counted: Re-run to include them")
      + (r.minAdtv ? ` · only when the stock traded ${(r.minAdtv / 1e6).toLocaleString()}M+ a day` : "")
      + (r.skipped.length ? ` · skipped: ${r.skipped.join(", ")}` : "");
    $("win").textContent = r.window;
    $("horizonNote").textContent = `price change over the ${r.horizon}`;
    $("verdict").innerHTML = verdict(o);

    const row = (b) => `
      <tr class="${b.small ? "small-n" : ""}">
        <td><span class="bias ${BIAS_CLS[b.bias]}">${escapeHtml(b.bias)}</span>${b.small && b.n ? ' <span class="muted small" title="Fewer than 30 signals">few</span>' : ""}</td>
        <td class="num">${b.n.toLocaleString()}</td>
        <td class="num ${cls(b.avgRet)}">${pct(b.avgRet)}</td>
        <td class="num ${cls(b.excess)}">${pct(b.excess)}</td>
        <td class="num">${share(b.asExpected)}</td>
        <td class="num">${share(b.targetFirst)}</td>
        <td class="num">${share(b.stopFirst)}</td>
        <td class="num ${cls(b.avgR)}">${b.avgR == null ? "—" : `${b.avgR > 0 ? "+" : ""}${b.avgR.toFixed(2)}`}</td>
        <td class="num ${cls(b.avgRNet)}">${b.avgRNet == null ? "—" : `${b.avgRNet > 0 ? "+" : ""}${b.avgRNet.toFixed(2)}`}</td>
      </tr>`;
    $("buckets").querySelector("tbody").innerHTML = o.buckets.map(row).join("") + `
      <tr class="baseline"><td>Any week (baseline)</td><td class="num">${o.n.toLocaleString()}</td><td class="num ${cls(o.baseline)}">${pct(o.baseline)}</td>
        <td class="num">—</td><td class="num" title="Share of all samples that rose">${share(o.upShare)} rose</td><td class="num">—</td><td class="num">—</td><td class="num">—</td><td class="num">—</td></tr>`;

    renderPatterns(r);
    renderPatterns(r, "signals", "signal", "No indicator signals in this period.");
    const rows = symbolRows(r);
    renderSimple(rows);
    const k = state.sortKey;
    rows.sort((a, b) => (a[k] == null ? 1 : b[k] == null ? -1 : (typeof a[k] === "string" ? a[k].localeCompare(b[k]) : a[k] - b[k]) * state.sortDir));
    document.querySelectorAll("#symbols th").forEach((th) => {
      th.classList.toggle("sorted", th.dataset.k === k);
      th.dataset.dir = th.dataset.k === k ? (state.sortDir > 0 ? "▲" : "▼") : "";
    });
    const edgeCls = (v, base, n) => {
      const sig = significance(v, base, n);
      if (sig) return sig > 0 ? "up" : "down";
      return v != null && base != null && Math.abs(v - base) >= MIN_EDGE ? "unproven" : "";
    };
    $("symbols").querySelector("tbody").innerHTML = rows.map((s) => `
      <tr data-symbol="${escapeHtml(s.query)}">
        <td><div class="sym">${escapeHtml(s.query)}</div><div class="muted small">${escapeHtml(s.name)}</div></td>
        <td class="num">${s.n}</td>
        <td class="num">${s.bullN}</td>
        <td class="num">${share(s.bullUp)}</td>
        <td class="num ${edgeCls(s.bullUp, s.baseUp, s.bullN)}" title="${s.bullN < MIN_SIGNALS ? "Fewer than 30 signals" : ""}">${s.bullEdge == null ? "—" : `${s.bullEdge > 0 ? "+" : ""}${s.bullEdge.toFixed(1)} pts`}</td>
        <td class="num ${cls(s.bullAvg)}">${pct(s.bullAvg)}</td>
        <td class="num">${s.bearN}</td>
        <td class="num ${edgeCls(s.bearDown, s.baseUp == null ? null : 100 - s.baseUp, s.bearN)}">${share(s.bearDown)}</td>
        <td class="num">${share(s.baseUp)}</td>
      </tr>`).join("");
  }

  // --- Do the picks beat the market? (app/picks.py) ---
  const PICK_PILL = { works: "useful", faded: "unclear", unproven: "none", hurts: "misleading", few: "few" };
  const pp = (v) => (v == null ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(2)}%`);
  const tCls = (s) => (s.verdict === "works" ? "up" : s.verdict === "hurts" ? "down" : s.verdict === "faded" ? "unproven" : "");

  async function loadPicks() {
    clearTimeout(state.picksPoll);
    const uni = $("universe").value;
    try {
      const res = await fetch(`/api/picks/backtest?${new URLSearchParams({ universe: uni })}`);
      const body = await res.json();
      if (!res.ok) throw new Error(body.detail || `Request failed (${res.status})`);
      const running = body.status.running;
      $("picksRun").disabled = running;
      $("picksRun").textContent = body.result ? "Re-run" : "Run";
      renderPicks(body.result, body.rankedBy);
      const st = $("picksStatus");
      st.classList.remove("error");
      if (running) {
        st.hidden = false;
        st.innerHTML = "Ranking the watchlist month by month over 10 years… a minute or two.";
        state.picksPoll = setTimeout(loadPicks, 4000);
      } else if (body.status.error) {
        st.hidden = false;
        st.classList.add("error");
        st.innerHTML = `The last run failed: ${escapeHtml(body.status.error)}`;
      } else {
        st.hidden = !!body.result;
        st.innerHTML = body.result ? "" : "Not tested yet for this watchlist. Press <b>Run</b> (best on <i>EGX: most traded stocks</i>, the list whose verdict can order the buy list).";
      }
    } catch (err) {
      $("picksStatus").hidden = false;
      $("picksStatus").classList.add("error");
      $("picksStatus").textContent = err.message;
    }
  }

  function renderPicks(r, rankedBy) {
    $("picksBody").hidden = !r;
    $("picksMeta").textContent = r ? `${r.symbols} stocks · ${r.months} months from ${r.since} to ${r.to} · about ${r.stocksPerMonth} ranked a month · costs ${r.feePct}% per trade · run ${new Date(r.generatedAt).toLocaleString()}` : "";
    if (!r) return;
    const works = r.scores.filter((s) => s.verdict === "works");
    const best = [...r.scores].filter((s) => s.netPct != null).sort((a, b) => b.netPct - a.netPct)[0];
    const lead = rankedBy
      ? `<li class="good"><b>${escapeHtml(rankedBy.label)}</b> passed: the buy list is ordered by it within each call.</li>`
      : works.length
        ? `<li class="good"><b>${works.map((s) => escapeHtml(s.label)).join(", ")}</b> passed on this watchlist. Only a pass on <i>EGX: most traded stocks</i> orders the buy list.</li>`
        : `<li class="flat"><b>No score passed.</b> None picked stocks that beat the average stock by more than luck explains, after costs, lately too. The buy list stays ordered by the strength of the call, which says nothing about which buy will rise most.${best ? ` Closest: ${escapeHtml(best.label)} at ${pp(best.netPct)} a month (luck check ${best.t == null ? "—" : best.t.toFixed(1)}; 2 or more needed).` : ""}</li>`;
    $("picksVerdict").innerHTML = `<h2>Verdict</h2><ul>${lead}
      <li class="flat">For scale: the average stock made <b>${pp(r.avgStock.pct)}</b> a month (${r.avgStock.cagr == null ? "—" : `${r.avgStock.cagr > 0 ? "+" : ""}${r.avgStock.cagr}%`} a year) and
        ${escapeHtml(r.benchmark.label)} <b>${pp(r.bench.pct)}</b> (${r.bench.cagr == null ? "—" : `${r.bench.cagr > 0 ? "+" : ""}${r.bench.cagr}%`} a year)${r.universe.startsWith("egx") ? ", in pounds: much of that is the pound losing value" : ""}.
        Today's watchlist flatters the average stock too: stocks that faded away aren't in it.</li></ul>`;
    $("picksTable").querySelector("tbody").innerHTML = r.scores.map((s) => `
      <tr>
        <td><b>${escapeHtml(s.label)}</b><div class="plain">${escapeHtml(s.about)}</div></td>
        <td class="num">${s.months}</td>
        <td class="num ${cls(s.topPct)}">${pp(s.topPct)}</td>
        <td class="num ${cls(s.bottomPct)}">${pp(s.bottomPct)}</td>
        <td class="num ${tCls(s)}"><b>${pp(s.netPct)}</b></td>
        <td class="num">${s.t == null ? "—" : s.t.toFixed(1)}</td>
        <td class="num">${s.beatPct == null ? "—" : `${s.beatPct}%`}</td>
        <td class="num">${s.turnoverPct == null ? "—" : `${s.turnoverPct}%`}</td>
        <td class="num ${cls(s.top5NetPct)}">${pp(s.top5NetPct)}</td>
        <td class="num ${cls(s.recent.netPct)}">${pp(s.recent.netPct)}</td>
        <td><span class="verdict-pill ${PICK_PILL[s.verdict]}">${escapeHtml(s.verdictLabel)}</span><div class="plain">${escapeHtml(s.verdictText)}</div></td>
      </tr>`).join("");
    const years = [...new Set(r.scores.flatMap((s) => Object.keys(s.byYear)))].sort();
    $("picksYears").querySelector("thead").innerHTML = `<tr><th>Rank by</th>${years.map((y) => `<th class="num">${y}</th>`).join("")}</tr>`;
    $("picksYears").querySelector("tbody").innerHTML = r.scores.map((s) => `<tr><td>${escapeHtml(s.label)}</td>${years.map((y) =>
      `<td class="num ${cls(s.byYear[y])}">${pp(s.byYear[y])}</td>`).join("")}</tr>`).join("");
  }

  async function runPicks() {
    $("picksRun").disabled = true;
    try {
      const res = await fetch(`/api/picks/backtest/run?${new URLSearchParams({ universe: $("universe").value })}`, { method: "POST" });
      if (!res.ok) throw new Error((await res.json()).detail || `Request failed (${res.status})`);
    } catch (err) {
      $("picksStatus").hidden = false;
      $("picksStatus").textContent = err.message;
    }
    loadPicks();
  }

  // --- Live record of the buy list (app/pick_log.py) + fundamentals saved (app/snapshots.py) ---
  const CALL_PILL = { "strong-buy": "useful", buy: "useful", add: "useful" };
  const PLAN_PILL = { target: "target", stop: "stop", timeout: "time" };
  const PLAN_LABEL = { target: "Target first", stop: "Stop first", timeout: "Neither in 3 months" };

  function horizonCell(h) {
    if (!h) return '<td class="num muted">open</td>';
    return `<td class="num ${cls(h.retPct)}">${pp(h.retPct)}<span class="vs">${escapeHtml(state.logBench)} ${pp(h.benchPct)}</span></td>`;
  }

  async function loadPickLog(url = "/api/picks/log", opts) {
    try {
      const res = await fetch(url, opts);
      const d = await res.json();
      if (!res.ok) throw new Error(d.detail || `Request failed (${res.status})`);
      renderPickLog(d);
    } catch (err) {
      $("pickLogVerdict").innerHTML = `<p class="error">${escapeHtml(err.message)}</p>`;
    }
  }

  function renderPickLog(d) {
    state.logBench = d.benchmark;
    $("pickAuto").checked = !!d.auto.on;
    $("pickAutoNote").textContent = d.lastAuto ? `last: after the ${d.lastAuto} session` : "";
    $("pickLogNote").textContent = d.total ? `${d.total} call${d.total === 1 ? "" : "s"} since ${d.since} · ${d.open} still open` : "";
    const lines = d.horizons.map((h) => {
      if (!h.n) return `<li class="flat"><b>After ${h.label}:</b> no call is that old yet.</li>`;
      const tone = h.netPct == null ? "flat" : h.n < 30 ? "flat" : h.netPct > 0 ? "good" : "bad";
      return `<li class="${tone}"><b>After ${h.label}</b> (${h.n} call${h.n === 1 ? "" : "s"}): average ${pp(h.retPct)} vs ${escapeHtml(d.benchmark)} ${pp(h.benchPct)}, `
        + `so <b>${pp(h.excessPct)}</b> ahead, or <b>${pp(h.netPct)}</b> after costs (${d.costPct}% a round trip). Beat ${escapeHtml(d.benchmark)} in ${h.beatPct ?? "—"}% of calls.`
        + (h.n < 30 ? " <span class=\"muted\">Too few calls to judge yet: 30 or more are needed.</span>" : "") + "</li>";
    });
    const p = d.plan;
    if (p.n) lines.push(`<li class="flat"><b>Plans:</b> target first ${p.targetPct}%, stop first ${p.stopPct}%, neither within 3 months ${p.timeoutPct}% · average ${p.avgR >= 0 ? "+" : ""}${p.avgR.toFixed(2)} R (${p.n} settled).</li>`);
    $("pickLogVerdict").innerHTML = d.total ? `<ul>${lines.join("")}</ul>` + (d.lastError ? `<p class="muted small">Last problem: ${escapeHtml(d.lastError)}</p>` : "")
      : `<p class="muted">Nothing logged yet. Calls are written down the next time a daily buy list is built${d.auto.on ? ", or after the next EGX session" : ""}.</p>`;
    $("pickLogTable").hidden = !d.picks.length;
    $("pickLogTable").querySelector("tbody").innerHTML = d.picks.map((x) => `
      <tr data-symbol="${escapeHtml(x.symbol)}">
        <td>${escapeHtml(x.date)}</td>
        <td><div class="sym">${escapeHtml(x.symbol)}</div><div class="muted small">${escapeHtml(x.name)}</div></td>
        <td><span class="verdict-pill ${CALL_PILL[x.call] || "neutral"}">${escapeHtml(x.callLabel)}</span> <span class="muted small">#${x.rank} of ${x.of}</span></td>
        <td class="muted">${escapeHtml(x.source)}</td>
        <td class="num">${x.base == null ? "—" : x.base.toLocaleString(undefined, { maximumFractionDigits: 2 })}</td>
        ${horizonCell(x.results["1m"])}
        ${horizonCell(x.results["3m"])}
        <td>${x.plan ? `<span class="verdict-pill ${PLAN_PILL[x.plan.outcome]}">${PLAN_LABEL[x.plan.outcome]}</span>` : x.stop && x.target ? '<span class="muted small">open</span>' : '<span class="muted small">no plan</span>'}</td>
      </tr>`).join("");
    const s = d.snapshots;
    $("snapshotsLine").innerHTML = s.count
      ? `<b>Fundamentals saved:</b> the EGX company figures were copied after ${s.count} session${s.count === 1 ? "" : "s"} (${escapeHtml(s.first)} to ${escapeHtml(s.last)}, ${s.sizeKB} KB). `
        + "After about a year there's enough history to test value and profitability the way the scores above are tested. "
        + "These can't be fetched again: set an extra backup folder in <a href=\"/profile\">My profile → Backup</a> to keep a copy off this computer."
        + (s.lastError ? ` <span class="muted">Last try failed: ${escapeHtml(s.lastError)}</span>` : "")
      : "<b>Fundamentals saved:</b> none yet. The EGX company figures are copied after every session while the app is running, so value and profitability can be tested once a year of them has built up."
        + (s.lastError ? ` <span class="muted">Last try failed: ${escapeHtml(s.lastError)}</span>` : "");
  }

  $("picksRun").addEventListener("click", runPicks);
  $("pickLogScore").addEventListener("click", async () => {
    $("pickLogScore").disabled = true;
    await loadPickLog("/api/picks/log/score", { method: "POST" });
    $("pickLogScore").disabled = false;
  });
  $("pickAuto").addEventListener("change", async () => {
    await fetch("/api/picks/log/auto", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ on: $("pickAuto").checked }) });
    loadPickLog();
  });
  $("pickLogTable").querySelector("tbody").addEventListener("click", (e) => {
    const tr = e.target.closest("tr[data-symbol]");
    if (tr) location.href = `/decide?${new URLSearchParams({ symbol: tr.dataset.symbol })}`;
  });

  $("run").addEventListener("click", run);
  $("universe").addEventListener("change", loadPicks);
  $("universe").addEventListener("change", load);
  $("interval").addEventListener("change", load);
  $("range").addEventListener("change", load);
  document.querySelector("#symbols thead").addEventListener("click", (e) => {
    const th = e.target.closest("th[data-k]");
    if (!th) return;
    state.sortDir = state.sortKey === th.dataset.k ? -state.sortDir : th.dataset.k === "symbol" ? 1 : -1;
    state.sortKey = th.dataset.k;
    render();
  });
  $("toggleDetails").addEventListener("click", () => setDetails($("detailsWrap").hidden));
  try { setDetails(!!localStorage.getItem("trackDetails")); } catch (_) {}
  document.querySelector("#report").addEventListener("click", (e) => {
    const tr = e.target.closest("#symbols tr[data-symbol], #simple tr[data-symbol]");
    if (tr) location.href = `/?${new URLSearchParams({ symbol: tr.dataset.symbol, interval: $("interval").value, period: $("interval").value === "1wk" ? "5y" : "1y" })}`;
  });

  const root = document.documentElement;
  try { const t = localStorage.getItem("theme"); if (t) root.dataset.theme = t; } catch (_) {}
  $("theme").addEventListener("click", () => {
    const dark = root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
    root.dataset.theme = dark ? "light" : "dark";
    try { localStorage.setItem("theme", root.dataset.theme); } catch (_) {}
  });

  loadUniverses().then(() => { load(); loadPicks(); });
  loadPickLog();
})();
