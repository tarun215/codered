(() => {
  "use strict";

  const App = {
    runId: null,
    state: null,
    log: null,
    health: null,
    artifacts: [],
    selectedFunction: null,
    mode: "before",
    mismatchOnly: true,
    cobolSource: null,
    cobolRunId: null,
    pollTimer: null,
    pollFailures: 0,
    modalFiles: { cobol: null, input: null },
    busy: false,
  };

  const $ = (id) => document.getElementById(id);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

  const escapeHtml = (value) =>
    String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");

  const escapeAttr = escapeHtml;
  const pct = (value) => (value == null ? "—" : `${Number(value).toFixed(1)}%`);
  const human = (value) =>
    String(value == null ? "" : value)
      .replace(/[-_]/g, " ")
      .replace(/\b\w/g, (char) => char.toUpperCase());

  const STATUS_LABEL = {
    queued: "Queued",
    running: "Running",
    complete: "Complete",
    error: "Error",
  };

  const CATEGORY_LABEL = {
    seed: "sample",
    rounding: "rounding",
    date: "date",
    boundary: "boundary",
    error: "error path",
  };

  // ---------------------------------------------------------------- api --
  async function api(path, options = {}) {
    const response = await fetch(path, options);
    const contentType = response.headers.get("content-type") || "";
    const body = contentType.includes("application/json") ? await response.json() : await response.text();
    if (!response.ok) {
      const detail = body && body.detail ? body.detail : body;
      throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    }
    return body;
  }

  function toast(message, kind = "") {
    const element = $("toast");
    element.textContent = message;
    element.className = `toast show ${kind}`.trim();
    window.clearTimeout(toast.timer);
    toast.timer = window.setTimeout(() => {
      element.className = "toast";
    }, 4200);
  }

  function setBusy(value, label) {
    App.busy = value;
    const veil = $("loading-veil");
    veil.hidden = !value;
    if (label) veil.querySelector("p").textContent = label;
  }

  // ------------------------------------------------------------ lifetime --
  async function init() {
    bindEvents();
    renderStepperPlaceholder();
    try {
      App.health = await api("/api/health");
      renderHealth();
    } catch (error) {
      renderBanner("error", "Cannot reach the verifier API", error.message);
    }

    const params = new URLSearchParams(window.location.search);
    const runParam = params.get("run");
    const saved = sessionStorage.getItem("trace.runId");
    try {
      if (runParam) {
        await loadRun(runParam);
      } else if (saved) {
        await loadRun(saved);
      } else {
        await startRun(null, true);
      }
    } catch (error) {
      if (saved) {
        sessionStorage.removeItem("trace.runId");
        try {
          await startRun(null, true);
          return;
        } catch (startError) {
          renderBanner("error", "Could not start a verification", startError.message);
          return;
        }
      }
      renderBanner("error", "Could not start a verification", error.message);
    }
  }

  function renderHealth() {
    const health = App.health;
    if (!health) return;
    const runtime = health.cobol || {};
    const gemini = health.gemini || {};
    const runtimeChip = $("runtime-chip");
    const geminiChip = $("gemini-chip");

    const runtimeGood = runtime.selected === "docker" || runtime.selected === "native";
    runtimeChip.className = `status-chip ${runtimeGood ? "good" : "warn"}`;
    runtimeChip.title = runtime.detail || "";
    runtimeChip.querySelector("span").textContent = runtime.label || "GnuCOBOL";

    const live = gemini.mode === "live";
    geminiChip.className = `status-chip ${live ? "good" : "warn"}`;
    geminiChip.title = live
      ? `Live Gemini · ${gemini.model}`
      : "No GEMINI_API_KEY detected. Bundled sample answers come from a pre-seeded fixture.";
    geminiChip.querySelector("span").textContent = live
      ? `Gemini · ${gemini.model}`
      : "Gemini · offline fixture";
  }

  // --------------------------------------------------------------- runs --
  async function loadRun(runId) {
    const state = await api(`/api/runs/${encodeURIComponent(runId)}`);
    App.runId = state.id;
    App.state = state;
    App.log = null;
    App.artifacts = [];
    sessionStorage.setItem("trace.runId", state.id);
    App.pollFailures = 0;
    if (window.history && window.history.replaceState) {
      const url = new URL(window.location.href);
      url.searchParams.set("run", state.id);
      window.history.replaceState({}, "", url);
    }
    render();
    startPolling();
  }

  async function tick() {
    if (!App.runId) return;
    try {
      const state = await api(`/api/runs/${encodeURIComponent(App.runId)}`);
      App.state = state;
      App.pollFailures = 0;
      render();
      if (state.status === "complete" || state.status === "error") {
        stopPolling();
        await loadSupport();
      }
    } catch (error) {
      App.pollFailures += 1;
      if (App.pollFailures >= 5) {
        stopPolling();
        renderBanner("error", "Lost contact with the verifier", error.message);
      }
    }
  }

  function startPolling() {
    stopPolling();
    if (!App.state || App.state.status === "complete" || App.state.status === "error") {
      loadSupport();
      return;
    }
    App.pollTimer = window.setInterval(tick, 650);
  }

  function stopPolling() {
    if (App.pollTimer) window.clearInterval(App.pollTimer);
    App.pollTimer = null;
  }

  async function loadSupport() {
    if (!App.runId) return;
    try {
      const [log, artifacts, health] = await Promise.all([
        api(`/api/runs/${encodeURIComponent(App.runId)}/log`),
        api(`/api/runs/${encodeURIComponent(App.runId)}/artifacts`),
        api("/api/health"),
      ]);
      App.log = log;
      App.artifacts = artifacts.files || [];
      App.health = health;
      renderHealth();
      renderAudit();
    } catch (error) {
      // Support data is secondary; never replace the primary run view with this error.
      console.warn("support data unavailable", error);
    }
  }

  async function startRun(files, inject) {
    const form = new FormData();
    if (files && files.cobol) form.append("cobol", files.cobol);
    if (files && files.input) form.append("sample_input", files.input);
    form.append("inject_mismatch", inject ? "true" : "false");
    const created = await api("/api/runs", { method: "POST", body: form });
    App.runId = created.id;
    App.state = null;
    App.log = null;
    App.artifacts = [];
    App.mode = "before";
    App.selectedFunction = null;
    App.cobolSource = null;
    sessionStorage.setItem("trace.runId", created.id);
    if (window.history && window.history.replaceState) {
      const url = new URL(window.location.href);
      url.searchParams.set("run", created.id);
      window.history.replaceState({}, "", url);
    }
    $("warning-banner").hidden = true;
    $("error-banner").hidden = true;
    toast("Verification queued. Running the COBOL oracle…", "good");
    await loadRun(created.id);
  }

  // -------------------------------------------------------------- render --
  function render() {
    const state = App.state;
    if (!state) return;
    renderBanners();
    renderRunStrip();
    renderStepper();
    renderHero();
    renderFunctions();
    renderEvidence();
    renderCode();
    renderRules();
    renderEdges();
    renderAudit();
  }

  function renderBanners() {
    const state = App.state;
    const warnings = [];
    if (state.warning) warnings.push(state.warning);
    if (state.runtime && state.runtime.warning) warnings.push(state.runtime.warning);
    if (warnings.length) {
      renderBanner(
        "warning",
        state.status === "complete" ? "Degraded / fallback conditions" : "Runtime notice",
        warnings.filter((item, index) => warnings.indexOf(item) === index).join(" "),
      );
    } else {
      $("warning-banner").hidden = true;
    }

    if (state.error) {
      const message = typeof state.error === "string" ? state.error : state.error.message;
      const attempts = state.gemini && state.gemini.calls ? state.gemini.calls.flatMap((call) => call.attempts || []) : [];
      const failed = attempts.filter((attempt) => !attempt.ok);
      const detail = failed.length
        ? `${message} Last provider failure: HTTP ${failed[failed.length - 1].status || "unknown"} · ${failed[failed.length - 1].error || ""}`
        : message;
      renderBanner("error", "Verification stopped", detail);
    } else {
      $("error-banner").hidden = true;
    }
  }

  function renderBanner(kind, title, text) {
    const element = $(`${kind}-banner`);
    element.innerHTML = `<strong>${escapeHtml(title)}</strong>${escapeHtml(text)}`;
    element.hidden = false;
  }

  function renderRunStrip() {
    const state = App.state;
    const source = state.source || {};
    $("cobol-filename").textContent = source.cobol_name || "module.cob";
    $("cobol-meta").textContent = `${source.is_sample ? "bundled synthetic" : "uploaded"} · ${source.cobol_lines || 0} lines`;
    $("input-filename").textContent = source.input_name || "input.dat";
    $("input-meta").textContent = `fixed width · ${source.input_records || 0} records`;
    const inject = !!(state.config && state.config.inject_mismatch);
    $("fault-pill").hidden = !inject;
    $("run-id").textContent = state.id;
    $("btn-rerun").disabled = state.status === "queued" || state.status === "running";
    const auditLink = $("btn-audit-link");
    auditLink.hidden = state.status !== "complete";
    auditLink.dataset.run = state.id;
    const statusText = STATUS_LABEL[state.status] || state.status;
    document.title = `${state.overall && state.overall.verdict ? state.overall.verdict + " · " : ""}TRACE`;
    const stepperProgress = $("stepper-progress");
    if (stepperProgress) stepperProgress.textContent = `${statusText} · ${state.progress || 0}%`;
  }

  function renderStepperPlaceholder() {
    $("stepper").innerHTML = "";
  }

  function renderStepper() {
    const state = App.state;
    if (!state || !state.steps) return;
    const container = $("stepper");
    container.innerHTML = state.steps
      .map((step, index) => {
        const status = step.status || "pending";
        const glyph =
          status === "done" ? "✓" : status === "error" ? "×" : status === "skipped" ? "–" : String(index + 1).padStart(2, "0");
        const detail = step.detail || (status === "pending" ? "Waiting" : "");
        return `
          <div class="step ${escapeAttr(status)}" title="${escapeAttr(detail)}">
            <span class="step-dot">${glyph}</span>
            <span class="step-copy">
              <strong>${escapeHtml(step.label)}</strong>
              <small>${escapeHtml(detail)}</small>
            </span>
          </div>`;
      })
      .join("");
    $("progress-bar").style.width = `${state.progress || 0}%`;
  }

  function renderHero() {
    const state = App.state;
    const overall = state.overall || {};
    const total = overall.total || 0;
    const verified = overall.verified || 0;
    const failed = overall.failed || 0;
    const untested = overall.untested || 0;
    const orbit = $("verdict-orbit");
    orbit.classList.toggle("running", state.status === "queued" || state.status === "running");
    orbit.classList.toggle("failed", overall.verdict === "Failed");

    const ring = $("orbit-ring");
    const pctValue = total ? Math.round((verified / total) * 100) : state.progress || 0;
    ring.style.setProperty("--pct", String(pctValue));
    $("hero-count").textContent = total ? `${verified}/${total}` : "…";
    $("hero-verdict").textContent =
      state.status === "error" ? "Stopped" : total ? overall.verdict : STATUS_LABEL[state.status] || "Running";
    $("orbit-caption").textContent = total
      ? `${verified} verified · ${failed} failed · ${untested} untested. ${overall.verdict_note || ""}`.trim()
      : orbitCaptionFor(state);
  }

  function orbitCaptionFor(state) {
    const step = (state.steps || []).find((item) => item.status === "running");
    if (step) return step.detail || step.label;
    if (state.status === "error") return (state.error && state.error.message) || "The run stopped before verdicts.";
    return "Every function gets Verified, Failed or Untested.";
  }

  function renderFunctions() {
    const state = App.state;
    const verdicts = state.verdicts || [];
    const translated = (state.translation && state.translation.functions) || [];
    const items = verdicts.length
      ? verdicts
      : translated.map((fn) => ({ ...fn, verdict: "pending", reason: "Not evaluated yet" }));
    $("function-count").textContent = String(items.length);

    const list = $("function-list");
    if (!items.length) {
      list.innerHTML = `
        <div class="skeleton-row"></div>
        <div class="skeleton-row"></div>
        <div class="skeleton-row"></div>`;
      return;
    }

    list.innerHTML = items
      .map((item) => {
        const verdict = String(item.verdict || "pending");
        const normalised = verdict === "Verified" ? "verified" : verdict === "Failed" ? "failed" : verdict === "Untested" ? "untested" : "";
        const lines = item.source_lines ? `COBOL ${item.source_lines[0]}–${item.source_lines[1]}` : "source tag";
        const glyph = normalised === "verified" ? "✓" : normalised === "failed" ? "×" : normalised === "untested" ? "!" : "·";
        const selected = App.selectedFunction === item.name ? " active" : "";
        return `
          <button type="button" class="fn-item${selected}" data-function="${escapeAttr(item.name)}" title="${escapeAttr(item.reason || "")}">
            <span class="fn-state ${normalised}">${glyph}</span>
            <span class="fn-copy">
              <strong>${escapeHtml(item.name)}</strong>
              <small>${escapeHtml(lines)} · ${escapeHtml(item.display_name || "")}</small>
            </span>
            <span class="fn-verdict ${normalised}">${escapeHtml(normalised === "pending" ? "…" : verdict)}</span>
          </button>`;
      })
      .join("");

    const summary = $("review-summary");
    const review = state.review || {};
    if (review.decisions && Object.keys(review.decisions).length) {
      summary.hidden = false;
      const status = String(review.status || "pending");
      $("review-status").textContent = human(status);
      const decided = verdicts.filter((item) => (review.decisions || {})[item.name]).length;
      $("review-detail").textContent = `${decided} of ${verdicts.length || 0} functions reviewed`;
    } else {
      summary.hidden = true;
    }
  }

  function attemptList() {
    return (App.state && App.state.attempts) || [];
  }

  function evidenceFor(mode) {
    const attempts = attemptList();
    if (!attempts.length) return null;
    if (mode === "before") return attempts[0].comparison || null;
    return (App.state && App.state.comparison) || attempts[attempts.length - 1].comparison || null;
  }

  function renderEvidence() {
    const state = App.state;
    const attempts = attemptList();
    const hasEvidence = attempts.length > 0 && evidenceFor("after");
    $("evidence-empty").hidden = hasEvidence;
    $("evidence-content").hidden = !hasEvidence;
    if (!hasEvidence) return;

    $("evidence-title").textContent = state.status === "complete" ? "Field-level proof" : "Live differential";
    const finalSummary = (state.comparison && state.comparison.summary) || {};
    $("evidence-sub").textContent =
      `COBOL oracle vs translated Python · ${finalSummary.records_compared || 0} records · ` +
      `${finalSummary.fields_compared || 0} field comparisons.`;

    const evidence = evidenceFor(App.mode) || {};
    const summary = evidence.summary || {};
    const mismatches = evidence.mismatches || [];
    const repairCount = (state.overall && state.overall.repair_cycles) || 0;

    $("evidence-metrics").innerHTML = [
      metric("Records matched", `${summary.records_matched ?? 0}/${summary.records_compared ?? 0}`, "identical output rows", summary.records_matched === summary.records_compared ? "good" : "warn"),
      metric("Field pass rate", pct(summary.field_pass_rate), `${summary.field_mismatches ?? 0} byte-level mismatches`, (summary.field_mismatches ?? 0) === 0 ? "good" : "bad"),
      metric("Repair cycles", String(repairCount), `bounded at ${(state.config && state.config.max_repairs) || 3}`, repairCount ? "warn" : ""),
      metric("Test records", String(summary.records_compared ?? 0), `${(state.edge_cases && state.edge_cases.edge_count) || 0} generated edges`, ""),
    ].join("");

    renderRepairProof();
    renderAttemptStrip();

    const modeButtons = $$("#evidence-mode button");
    modeButtons.forEach((button) => {
      button.classList.toggle("active", button.dataset.mode === App.mode);
      button.setAttribute("aria-pressed", button.dataset.mode === App.mode ? "true" : "false");
      const disabled = button.dataset.mode === "after" && attempts.length < 2;
      button.disabled = disabled;
      button.title = disabled ? "The first repair attempt has not completed yet." : "";
    });

    renderDiff(mismatches, evidence);
  }

  function metric(label, value, note, kind) {
    return `
      <div class="metric ${kind || ""}">
        <span class="metric-label">${escapeHtml(label)}</span>
        <strong>${escapeHtml(value)}</strong>
        <small>${escapeHtml(note)}</small>
      </div>`;
  }

  function renderRepairProof() {
    const state = App.state;
    const attempts = attemptList();
    const container = $("repair-proof");
    if (!attempts.length) {
      container.hidden = true;
      return;
    }
    const first = attempts[0];
    const last = attempts[attempts.length - 1];
    const injected = first.fault_injected;
    container.hidden = false;
    if (injected) {
      const cleaned = last.field_mismatches === 0;
      const faultNote = String(first.fault_note || "ROUND_HALF_UP replaced with banker's rounding").replace(
        /^injected demo fault:\s*/i,
        "",
      );
      container.className = `repair-proof ${cleaned ? "good" : ""}`;
      container.innerHTML = `
        <span class="repair-arrow">⇄</span>
        <span><b>Injected demo fault:</b> ${escapeHtml(faultNote)}
        <span class="repair-arrow">→</span> ${cleaned ? `repaired in ${last.number} cycle(s); ${first.field_mismatches} field mismatches → 0.` : `${last.field_mismatches} field mismatches remain after ${last.number} repair cycle(s).`}</span>`;
    } else {
      container.className = "repair-proof good";
      container.innerHTML = `<span class="repair-arrow">✓</span><span><b>Fault injection is off.</b> The first translation was executed exactly as returned by Gemini.</span>`;
    }
  }

  function renderAttemptStrip() {
    const attempts = attemptList();
    const strip = $("attempt-strip");
    if (!attempts.length) {
      strip.innerHTML = "";
      return;
    }
    strip.innerHTML = attempts
      .map((attempt, index) => {
        const clean = attempt.field_mismatches === 0;
        const active =
          (App.mode === "before" && index === 0) ||
          (App.mode === "after" && index === attempts.length - 1);
        const label = attempt.kind === "initial" ? "attempt 0" : `repair ${attempt.number}`;
        return `
          <button type="button" class="attempt-pill ${clean ? "clean" : ""} ${active ? "active" : ""}"
            data-attempt-index="${index}" title="${escapeAttr(attempt.change_summary || attempt.fault_note || "")}">
            <span class="mini-dot"></span>${escapeHtml(label)} · ${attempt.field_mismatches} mismatch${attempt.field_mismatches === 1 ? "" : "es"}
          </button>`;
      })
      .join("");
  }

  function renderDiff(mismatches, evidence) {
    const state = App.state;
    const finalComparison = state.comparison || {};
    const recordMap = new Map();
    (finalComparison.records || []).forEach((record) => recordMap.set(record.index, record));

    const body = $("diff-body");
    const empty = $("diff-empty");
    const wrap = $("diff-wrap");

    let rows = [];
    if (App.mismatchOnly || App.mode === "before") {
      rows = (mismatches || []).map((mismatch) => ({
        record: mismatch.index,
        input_id: mismatch.input_id,
        field: mismatch.field,
        pic: mismatch.pic,
        expected: mismatch.cobol_display,
        actual: mismatch.python_display,
        function: mismatch.function,
        rule: mismatch.rule_id,
        status: "mismatch",
      }));
    } else {
      (finalComparison.records || []).forEach((record) => {
        record.fields.forEach((field) => {
          rows.push({
            record: record.index,
            input_id: record.input_id,
            field: field.name,
            pic: field.pic,
            expected: field.expected_display,
            actual: field.actual_display,
            function: (state.verdicts || []).find((fn) => (fn.verdict_fields || []).includes(field.name))?.name || "—",
            rule: "",
            status: field.status,
          });
        });
      });
    }

    $("diff-count").textContent = rows.length
      ? `${rows.length} field${rows.length === 1 ? "" : "s"} shown`
      : "all comparisons match";
    wrap.hidden = false;
    empty.hidden = rows.length !== 0;

    if (!rows.length) {
      body.innerHTML = "";
      const summary = (evidence && evidence.summary) || {};
      empty.innerHTML = `
        <span class="success-glyph">✓</span>
        <strong>Byte-for-byte match</strong>
        <p>All ${summary.fields_compared || 0} field comparisons agree with the COBOL run. Nothing to repair.</p>`;
      return;
    }

    body.innerHTML = rows
      .map((row) => {
        const record = recordMap.get(row.record);
        const canOpen = !!record;
        return `
          <tr>
            <td class="rec-num">${canOpen ? `<button type="button" class="raw-row-link" data-record-index="${row.record}">#${row.record}</button>` : `#${row.record}`}</td>
            <td class="input-id">${escapeHtml(row.input_id || "—")}</td>
            <td><span class="field-name">${escapeHtml(row.field)}</span><span class="pic-tag">${escapeHtml(row.pic || "")}</span></td>
            <td class="val expected">${escapeHtml(row.expected)}</td>
            <td class="val ${row.status === "mismatch" ? "actual" : "expected"}">${escapeHtml(row.actual)}</td>
            <td><span class="fn-chip">${escapeHtml(row.function || "—")}</span>${row.rule ? `<span class="rule-chip">${escapeHtml(row.rule)}</span>` : ""}</td>
          </tr>`;
      })
      .join("");
  }

  function renderCode() {
    const state = App.state;
    const functions = (state.verdicts && state.verdicts.length ? state.verdicts : (state.translation && state.translation.functions) || []);
    if (!App.selectedFunction && functions.length) {
      App.selectedFunction = functions[0].name;
    }
    const fn = functions.find((item) => item.name === App.selectedFunction);
    const title = $("code-title");
    const sub = $("code-sub");
    const badges = $("code-badges");
    const reviewCard = $("review-card");

    if (!fn) {
      title.textContent = "Choose a function";
      sub.textContent = "Each translated function carries its source COBOL line tags.";
      badges.innerHTML = "";
      reviewCard.hidden = true;
      return;
    }

    title.textContent = fn.name;
    sub.textContent = fn.description || "Translated function.";
    const verdict = fn.verdict || "Pending";
    const normalised = verdict === "Verified" ? "verified" : verdict === "Failed" ? "failed" : verdict === "Untested" ? "untested" : "";
    const decimal = (state.translation && state.translation.decimal_check) || {};
    badges.innerHTML = [
      `<span class="badge ${normalised}">${escapeHtml(verdict)}</span>`,
      `<span class="badge">COBOL ${escapeHtml((fn.source_lines || []).join("–"))}</span>`,
      `<span class="badge">${(fn.rule_ids || []).map((id) => escapeHtml(id)).join(" · ")}</span>`,
      `<span class="badge ${decimal.ok ? "verified" : "failed"}">Decimal check ${decimal.ok ? "passed" : "failed"}</span>`,
      `<span class="badge">${fn.records_covered || 0}/${fn.records_total || 0} records</span>`,
    ].join("");

    reviewCard.hidden = false;
    $("review-function-name").textContent = `${fn.name} · ${verdict}`;
    $("review-hint").textContent = fn.reason || "Accept the machine evidence, edit the Python, or reject the function.";
    const decision = (state.review && state.review.decisions && state.review.decisions[fn.name]) || null;
    $$(".review-buttons .btn").forEach((button) => {
      button.disabled = state.status !== "complete" || App.busy;
    });
    if (decision && decision.status) {
      $("review-hint").textContent = `${human(decision.status)} by ${decision.reviewer || "reviewer"}${decision.notes ? ` · ${decision.notes}` : ""}`;
    }

    const cobolPane = $("cobol-code");
    const pythonPane = $("python-code");
    const lineTag = $("cobol-line-tag");
    const sourceLines = fn.source_lines || [];

    if (App.cobolSource) {
      cobolPane.innerHTML = renderSource(App.cobolSource, sourceLines[0], sourceLines[1], "hl");
      lineTag.textContent = sourceLines.length ? `lines ${sourceLines[0]}–${sourceLines[1]}` : "—";
      scrollToHighlight(cobolPane);
    } else {
      cobolPane.innerHTML = `<code>Loading COBOL source…</code>`;
      ensureCobolSource().then(() => {
        if (App.selectedFunction === fn.name) renderCode();
      }).catch((error) => {
        cobolPane.innerHTML = `<code>${escapeHtml(error.message)}</code>`;
      });
    }

    const module = (state.translation && state.translation.module_code) || "";
    const pyLines = fn.python_lines || [];
    pythonPane.innerHTML = module
      ? renderSource(module, pyLines[0], pyLines[1], "py-hl")
      : `<code>Waiting for the translated module…</code>`;
    if (module) scrollToHighlight(pythonPane);
  }

  async function ensureCobolSource() {
    if (App.cobolSource && App.cobolRunId === App.runId) return;
    const response = await fetch(`/api/runs/${encodeURIComponent(App.runId)}/artifacts/input.cob`);
    if (!response.ok) throw new Error("Could not load the uploaded COBOL source.");
    App.cobolSource = await response.text();
    App.cobolRunId = App.runId;
  }

  function renderSource(text, start, end, highlightClass) {
    return text
      .split("\n")
      .map((line, index) => {
        const number = index + 1;
        const highlighted = start && end && number >= start && number <= end ? ` ${highlightClass}` : "";
        return `<span class="code-line${highlighted}"><span class="ln">${number}</span>${escapeHtml(line) || " "}</span>`;
      })
      .join("");
  }

  function scrollToHighlight(pane) {
    window.requestAnimationFrame(() => {
      const highlight = pane.querySelector(".hl, .py-hl");
      if (!highlight) return;
      const paneRect = pane.getBoundingClientRect();
      const highlightRect = highlight.getBoundingClientRect();
      pane.scrollTop = Math.max(0, pane.scrollTop + highlightRect.top - paneRect.top - 48);
    });
  }

  function renderRules() {
    const state = App.state;
    const rules = state.rules || [];
    $("rules-count").textContent = String(rules.length);
    const grid = $("rule-grid");
    if (!rules.length) {
      grid.innerHTML = `<div class="empty-diff" style="grid-column:1/-1;min-height:180px"><strong>Waiting for rule extraction</strong><p>Gemini maps each COBOL paragraph to line-numbered business rules.</p></div>`;
      return;
    }
    grid.innerHTML = rules
      .map((rule) => {
        const lines = Array.isArray(rule.cobol_lines) ? `${rule.cobol_lines[0]}–${rule.cobol_lines[1]}` : "";
        const fn = (state.verdicts || []).find((item) => item.name === rule.python_function);
        return `
          <button type="button" class="rule-card" data-rule-function="${escapeAttr(rule.python_function || (fn && fn.name) || "")}">
            <div class="rule-top">
              <span class="rule-id">${escapeHtml(rule.id || "R")}</span>
              <span class="rule-lines">COBOL ${escapeHtml(lines)} · ${escapeHtml(rule.paragraph || "")}</span>
            </div>
            <h3>${escapeHtml(rule.title || "")}</h3>
            <p>${escapeHtml(rule.description || "")}</p>
            <div class="rule-foot">
              ${(rule.affected_fields || []).map((field) => `<span class="field-tag">${escapeHtml(field)}</span>`).join("")}
              <span class="conf-tag">conf ${Number(rule.confidence || 0).toFixed(2)}</span>
            </div>
          </button>`;
      })
      .join("");
  }

  function renderEdges() {
    const state = App.state;
    const cases = state.test_cases || [];
    const meta = state.edge_cases || {};
    $("edges-count").textContent = String((meta.edge_count || cases.filter((item) => item.source === "edge").length) || 0);

    const summary = meta.summary || {};
    $("edge-summary").innerHTML = [
      ["Generated edges", meta.edge_count ?? 0],
      ["Rounding", summary.rounding ?? 0],
      ["Date / calendar", summary.date ?? 0],
      ["Boundary / error", (summary.boundary ?? 0) + (summary.error ?? 0)],
    ]
      .map(([label, value]) => `<div class="edge-stat"><strong>${escapeHtml(value)}</strong><span>${escapeHtml(label)}</span></div>`)
      .join("");

    const body = $("edge-body");
    if (!cases.length) {
      body.innerHTML = `<tr><td colspan="5" style="color:var(--muted)">Edge records are generated after translation.</td></tr>`;
      return;
    }
    const ordered = [...cases].sort((a, b) => (a.source === "edge" ? -1 : 1) - (b.source === "edge" ? -1 : 1));
    body.innerHTML = ordered
      .map(
        (item) => `
        <tr data-edge-id="${escapeAttr(item.id)}">
          <td><span class="edge-label">${escapeHtml(item.label || item.id)}</span><span class="edge-id">${escapeHtml(item.input_id || "")} · ${escapeHtml(item.id)}</span></td>
          <td><span class="category-chip ${escapeAttr(item.category || "seed")}">${escapeHtml(CATEGORY_LABEL[item.category] || item.category || "sample")}</span></td>
          <td>${escapeHtml(item.rationale || "")}</td>
          <td class="pic-list">${(item.derived_from || []).map((ref) => escapeHtml(ref)).join("<br>") || "uploaded sample record"}</td>
          <td><button type="button" class="row-button" data-edge-toggle="${escapeAttr(item.id)}">input</button></td>
        </tr>
        <tr class="edge-detail-row" id="edge-detail-${escapeAttr(item.id)}" hidden>
          <td colspan="5"><span class="record-key">80-byte record</span><span class="record-line">${escapeHtml(item.record || "")}</span></td>
        </tr>`,
      )
      .join("");
  }

  function renderAudit() {
    const state = App.state;
    if (!state) return;
    const baseline = state.baseline || null;
    const verified = (state.comparison && state.comparison.summary) || {};
    const evalMeta = state.evaluation || {};
    $("artifact-run-id").textContent = state.id;

    const cards = [];
    cards.push(`
      <div class="eval-card baseline">
        <div class="eval-head">
          <div><span class="section-kicker">Prompt profile A</span><h3>Generic baseline</h3></div>
          <span class="eval-verdict ${baseline && baseline.verdict === "Pass" ? "pass" : "fail"}">${escapeHtml(baseline ? baseline.verdict : "pending")}</span>
        </div>
        <div class="eval-big"><strong>${baseline && baseline.summary ? pct(baseline.summary.field_pass_rate) : "—"}</strong><span>field agreement</span></div>
        <div class="bar"><span style="width:${baseline && baseline.summary ? Math.min(100, baseline.summary.field_pass_rate) : 0}%"></span></div>
        <div class="eval-detail">
          ${baseline && baseline.summary ? `${baseline.summary.records_matched}/${baseline.summary.records_compared} records matched · ${baseline.summary.field_mismatches} field mismatches` : escapeHtml((baseline && baseline.error) || "Waiting for the baseline translation.")}
          <br>No rule extraction, no Decimal mandate, no generated edges and no repair.
          ${baseline && baseline.inspection ? `<br><b>${(baseline.inspection.float_violations || []).length} float</b> static violations detected.` : ""}
        </div>
      </div>`);

    cards.push(`
      <div class="eval-card verified">
        <div class="eval-head">
          <div><span class="section-kicker">Prompt profile B</span><h3>Verified pipeline</h3></div>
          <span class="eval-verdict ${verified.field_mismatches === 0 ? "pass" : "fail"}">${verified.field_mismatches === 0 ? "pass" : "pending"}</span>
        </div>
        <div class="eval-big"><strong>${pct(verified.field_pass_rate)}</strong><span>field agreement</span></div>
        <div class="bar"><span style="width:${Math.min(100, verified.field_pass_rate || 0)}%"></span></div>
        <div class="eval-detail">
          ${verified.records_matched || 0}/${verified.records_compared || 0} records matched · ${verified.field_mismatches || 0} field mismatches
          <br>Rules with source lines + Decimal-only translation + ${(state.edge_cases && state.edge_cases.edge_count) || 0} generated edges + COBOL oracle + ${(state.overall && state.overall.repair_cycles) || 0} repair cycle(s).
        </div>
      </div>`);

    $("eval-grid").innerHTML = cards.join("");
    const delta = evalMeta.delta;
    $("eval-delta").innerHTML = `
      <div class="delta-strip">
        <span>Verified pipeline minus generic baseline (field agreement)</span>
        <strong>${delta == null ? "—" : `${delta >= 0 ? "+" : ""}${Number(delta).toFixed(1)} pts`}</strong>
      </div>`;

    const calls = (state.gemini && state.gemini.calls) || [];
    $("cache-count").textContent = String((App.health && App.health.gemini && App.health.gemini.cache_entries) || 0);
    $("gemini-calls").innerHTML = calls.length
      ? calls
          .map((call) => {
            const attempts = (call.attempts || []).length;
            const failedAttempts = (call.attempts || []).filter((attempt) => !attempt.ok).length;
            return `
              <div class="mini-row">
                <span><strong>${escapeHtml(call.kind)}</strong><br><span class="mini-origin">${escapeHtml(call.origin || "unknown")}${call.cache_hit ? " · cache hit" : ""}</span></span>
                <span class="mini-origin">${attempts ? `${attempts} try${attempts === 1 ? "" : "ies"}${failedAttempts ? ` · ${failedAttempts} failed` : ""}` : "fixture"}</span>
              </div>`;
          })
          .join("")
      : `<div class="mini-row"><span>No Gemini calls recorded yet.</span></div>`;

    const events = (App.log && App.log.events) || [];
    $("event-log").innerHTML = events.length
      ? events
          .slice(-14)
          .reverse()
          .map((event) => {
            const time = String(event.ts || "").slice(11, 19);
            const detail = summariseEvent(event.data);
            return `<div class="mini-row"><span><span class="log-time">${escapeHtml(time)}</span><span class="log-event">${escapeHtml(event.event)}</span></span><span class="mini-origin">${detail ? `· ${escapeHtml(detail)}` : ""}</span></div>`;
          })
          .join("")
      : `<div class="mini-row"><span>Run events appear after the pipeline starts.</span></div>`;
    const logLink = $("raw-log-link");
    if (logLink) logLink.href = `/api/runs/${encodeURIComponent(state.id)}/log`;

    const files = App.artifacts.filter((file) => !file.path.startsWith("prompts/") && !file.path.startsWith("responses/"));
    const promptFiles = App.artifacts.filter((file) => file.path.startsWith("prompts/") || file.path.startsWith("responses/"));
    $("artifact-links").innerHTML = (files.length ? files : promptFiles)
      .slice(0, 40)
      .map(
        (file) =>
          `<a class="artifact-link" href="/api/runs/${encodeURIComponent(state.id)}/artifacts/${file.path
            .split("/")
            .map(encodeURIComponent)
            .join("/")}" target="_blank" rel="noopener">${escapeHtml(file.path)} <span class="mini-origin">${formatBytes(file.size)}</span></a>`,
      )
      .join("") || `<span class="muted" style="font-size:9px">Artifacts appear when the run completes.</span>`;
  }

  function summariseEvent(data) {
    if (!data || typeof data !== "object") return "";
    if (data.message) return String(data.message).slice(0, 90);
    if (data.note) return String(data.note).slice(0, 90);
    if (data.action && data.function) return `${data.action} ${data.function}`;
    if (data.overall) return `${data.overall.verified} verified / ${data.overall.failed} failed`;
    if (data.path) return String(data.path).split(/[\\/]/).slice(-2).join("/");
    return Object.keys(data).slice(0, 3).join(", ");
  }

  function formatBytes(value) {
    const size = Number(value || 0);
    if (size < 1024) return `${size} B`;
    if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
    return `${(size / (1024 * 1024)).toFixed(1)} MB`;
  }

  // ------------------------------------------------------------- actions --
  function selectFunction(name, switchTab = true) {
    App.selectedFunction = name;
    renderFunctions();
    renderCode();
    if (switchTab) activateTab("code");
    const pane = document.querySelector(".evidence-panel");
    if (pane && switchTab) pane.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function activateTab(name) {
    $$(".tab").forEach((tab) => {
      const active = tab.dataset.tab === name;
      tab.classList.toggle("active", active);
      tab.setAttribute("aria-selected", active ? "true" : "false");
    });
    $$(".tab-body").forEach((body) => {
      body.classList.toggle("active", body.id === `tab-${name}`);
    });
    if (name === "audit" && !App.log) loadSupport();
    if (name === "code") {
      window.requestAnimationFrame(() => {
        scrollToHighlight($("cobol-code"));
        scrollToHighlight($("python-code"));
      });
    }
  }

  function openRecordDrawer(index) {
    const records = (App.state && App.state.comparison && App.state.comparison.records) || [];
    const testCases = (App.state && App.state.test_cases) || [];
    const record = records.find((item) => item.index === index);
    if (!record) return;
    const testCase = testCases.find((item) => item.id === record.case_id) || testCases[index - 1];
    $("record-drawer").hidden = false;
    $("record-drawer-title").textContent = `Record #${record.index} · ${record.input_id || "input"}`;
    $("record-drawer-body").innerHTML = `
      <div class="record-key">Generated input record</div>
      <span class="record-line">${escapeHtml((testCase && testCase.record) || "")}</span>
      <div class="record-key">COBOL oracle output · 90 bytes</div>
      <span class="record-line">${escapeHtml(record.cobol_raw || "")}</span>
      <div class="record-key">Python translation output · 90 bytes</div>
      <span class="record-line">${escapeHtml(record.python_raw || "")}</span>
      ${
        record.mismatched_fields && record.mismatched_fields.length
          ? `<div class="record-key">Mismatched fields</div><span class="record-line">${escapeHtml(record.mismatched_fields.join(", "))}</span>`
          : `<div class="record-key">Status</div><span class="record-line">all compared fields match</span>`
      }`;
  }

  async function sendReview(action, editedCode) {
    if (!App.runId || !App.state) return;
    setBusy(true, action === "edit" ? "Re-running the edited function against COBOL…" : "Recording review decision…");
    try {
      const payload = {
        action,
        function_name: App.selectedFunction,
        edited_code: editedCode || null,
        reviewer: $("reviewer-name").value.trim() || "Reviewer",
        notes: $("review-note").value.trim(),
      };
      App.state = await api(`/api/runs/${encodeURIComponent(App.runId)}/review`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      render();
      await loadSupport();
      toast(
        action === "reject"
          ? `Rejected ${payload.function_name}.`
          : action === "edit"
            ? `Edited ${payload.function_name} and re-verified all records.`
            : `Accepted ${payload.function_name}.`,
        action === "reject" ? "error" : "good",
      );
    } catch (error) {
      toast(error.message, "error");
    } finally {
      setBusy(false);
      if (App.state) render();
    }
  }

  function openEditModal() {
    const state = App.state;
    if (!state) return;
    const functions = (state.translation && state.translation.functions) || [];
    const fn = functions.find((item) => item.name === App.selectedFunction);
    if (!fn) {
      toast("Select a function first.", "error");
      return;
    }
    const module = state.translation.module_code || "";
    const span = fn.python_lines || [];
    let source = "";
    if (span.length === 2) {
      source = module.split("\n").slice(span[0] - 1, span[1]).join("\n");
    } else {
      const lines = module.split("\n");
      const start = lines.findIndex((line) => new RegExp(`^def\\s+${fn.name}\\s*\\(`).test(line));
      if (start >= 0) {
        let end = lines.length;
        for (let index = start + 1; index < lines.length; index += 1) {
          if (/^def\s+/.test(lines[index])) {
            end = index;
            break;
          }
        }
        source = lines.slice(start, end).join("\n");
      }
    }
    $("edit-title").textContent = `Edit ${fn.name}`;
    $("edit-code").value = source;
    $("edit-modal").showModal();
  }

  function openRunModal() {
    App.modalFiles = { cobol: null, input: null };
    $("cobol-file").value = "";
    $("sample-file").value = "";
    $("cobol-file-name").textContent = "interest_tax.cob · bundled sample";
    $("input-file-name").textContent = "sample_input.dat · bundled sample";
    const state = App.state;
    $("inject-toggle").checked = !state || state.config.inject_mismatch !== false;
    $("run-modal").showModal();
  }

  // --------------------------------------------------------------- events --
  function bindEvents() {
    $("btn-new-run").addEventListener("click", openRunModal);
    $("btn-load-sample").addEventListener("click", () => {
      App.modalFiles = { cobol: null, input: null };
      $("cobol-file").value = "";
      $("sample-file").value = "";
      $("cobol-file-name").textContent = "interest_tax.cob · bundled sample";
      $("input-file-name").textContent = "sample_input.dat · bundled sample";
      toast("Bundled sample selected.", "good");
    });

    $("btn-rerun").addEventListener("click", async () => {
      const inject = !App.state || App.state.config.inject_mismatch !== false;
      setBusy(true, "Starting a fresh verification…");
      try {
        await startRun(null, inject);
      } catch (error) {
        toast(error.message, "error");
      } finally {
        setBusy(false);
      }
    });

    $("btn-audit-link").addEventListener("click", (event) => {
      event.preventDefault();
      activateTab("audit");
      document.querySelector(".evidence-panel").scrollIntoView({ behavior: "smooth", block: "start" });
    });

    $("modal-close").addEventListener("click", () => $("run-modal").close());
    $("edit-close").addEventListener("click", () => $("edit-modal").close());
    $("edit-cancel").addEventListener("click", () => $("edit-modal").close());

    $("run-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      $("run-modal").close();
      setBusy(true, "Uploading and starting the verification…");
      try {
        await startRun(App.modalFiles, $("inject-toggle").checked);
      } catch (error) {
        toast(error.message, "error");
      } finally {
        setBusy(false);
      }
    });

    $("cobol-file").addEventListener("change", (event) => {
      const file = event.target.files[0];
      if (!file) return;
      App.modalFiles.cobol = file;
      $("cobol-file-name").textContent = `${file.name} · ${formatBytes(file.size)}`;
    });
    $("sample-file").addEventListener("change", (event) => {
      const file = event.target.files[0];
      if (!file) return;
      App.modalFiles.input = file;
      $("input-file-name").textContent = `${file.name} · ${formatBytes(file.size)}`;
    });

    [["cobol-drop", "cobol-file"], ["input-drop", "sample-file"]].forEach(([zoneId, inputId]) => {
      const zone = $(zoneId);
      zone.addEventListener("dragover", (event) => {
        event.preventDefault();
        zone.classList.add("dragging");
      });
      zone.addEventListener("dragleave", () => zone.classList.remove("dragging"));
      zone.addEventListener("drop", (event) => {
        event.preventDefault();
        zone.classList.remove("dragging");
        const file = event.dataTransfer.files[0];
        if (!file) return;
        $(inputId).files = event.dataTransfer.files;
        $(inputId).dispatchEvent(new Event("change"));
      });
    });

    $$(".tab").forEach((tab) => {
      tab.addEventListener("click", () => activateTab(tab.dataset.tab));
    });

    $("function-list").addEventListener("click", (event) => {
      const button = event.target.closest("[data-function]");
      if (!button) return;
      selectFunction(button.dataset.function);
    });

    $("rule-grid").addEventListener("click", (event) => {
      const card = event.target.closest("[data-rule-function]");
      if (!card) return;
      const name = card.dataset.ruleFunction;
      if (name) selectFunction(name);
    });

    $("btn-edit-function").addEventListener("click", openEditModal);
    $("edit-save").addEventListener("click", async () => {
      const code = $("edit-code").value;
      if (!code.trim()) {
        toast("The replacement function cannot be empty.", "error");
        return;
      }
      $("edit-modal").close();
      await sendReview("edit", code);
    });

    $$("[data-review]").forEach((button) => {
      button.addEventListener("click", () => sendReview(button.dataset.review, null));
    });

    $("evidence-mode").addEventListener("click", (event) => {
      const button = event.target.closest("[data-mode]");
      if (!button || button.disabled) return;
      App.mode = button.dataset.mode;
      renderEvidence();
    });

    $("attempt-strip").addEventListener("click", (event) => {
      const pill = event.target.closest("[data-attempt-index]");
      if (!pill) return;
      const index = Number(pill.dataset.attemptIndex);
      App.mode = index === 0 ? "before" : "after";
      renderEvidence();
    });

    $("mismatch-only").addEventListener("change", (event) => {
      App.mismatchOnly = event.target.checked;
      renderEvidence();
    });

    $("diff-body").addEventListener("click", (event) => {
      const button = event.target.closest("[data-record-index]");
      if (!button) return;
      openRecordDrawer(Number(button.dataset.recordIndex));
    });

    $("record-drawer-close").addEventListener("click", () => {
      $("record-drawer").hidden = true;
    });

    $("edge-body").addEventListener("click", (event) => {
      const button = event.target.closest("[data-edge-toggle]");
      if (!button) return;
      const row = document.getElementById(`edge-detail-${button.dataset.edgeToggle}`);
      if (row) row.hidden = !row.hidden;
    });
  }

  document.addEventListener("DOMContentLoaded", init);
})();
