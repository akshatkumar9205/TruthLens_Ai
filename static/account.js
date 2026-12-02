// account.js - profile, history, reports and dashboard for TruthLens AI.
// It loads AFTER the main script in index.html, so it can use that script's variables
// (news, result, statusEl, showResult, openAuthModal ...).
(function () {
  "use strict";

  const $ = function (id) { return document.getElementById(id); };
  const loggedIn = function () { return document.body.dataset.authenticated === "1"; };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function button(label, className, onClick) {
    const b = el("button", className, label);
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
  }

  function clip(text, max) {
    text = String(text || "");
    return text.length > max ? text.slice(0, max) + "…" : text;
  }

  function formatDate(iso) {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "";
    return d.toLocaleString(undefined, { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
  }

  function slug(verdict) { return String(verdict || "UNVERIFIED").toLowerCase().replace(/ /g, "-"); }

  function badge(verdict, mini) {
    return el("span", "badge " + (mini ? "mini " : "") + slug(verdict), String(verdict || "UNVERIFIED"));
  }

  let toastTimer = null;
  function toast(message) {
    const t = $("toast");
    t.textContent = message;
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.hidden = true; }, 3500);
  }

  async function api(path, options, quiet) {
    const res = await fetch(path, options);
    let data = {};
    try { data = await res.json(); } catch (_) { /* reply was not JSON */ }
    if (res.status === 401 || data.auth_required) {
      if (!quiet) {
        isAuthenticated = false;
        syncHeaderAuthState(null);
        openAuthModal("login");
      }
      throw new Error(data.error || "Please log in first.");
    }
    if (!res.ok) throw new Error(data.error || "Something went wrong. Please try again.");
    return data;
  }

  function openModal(box) { box.classList.add("open"); }
  function closeModal(box) { box.classList.remove("open"); }

  // ---------- Which result is on screen (needed for "Report a problem") ----------
  let current = null;
  function setCurrent(claim, data) { current = { claim: claim, data: data }; }

  // ---------- Switching between the Analyzer and extra views ----------
  const ACCOUNT_VIEWS = ["history", "dashboard", "reports"];

  function hideAccountViews() {
    ACCOUNT_VIEWS.forEach(function (name) { $(name + "-view").hidden = true; });
  }

  function showView(name) {
    if ($("news-view").classList.contains("open")) $("open-news-btn").click();
    hideAccountViews();
    const analyzer = $("analyzer-view");
    const about = $("about-view");

    if (name === "analyzer") {
      analyzer.classList.remove("hidden-view");
      about.classList.remove("hidden-view");
      window.scrollTo({ top: 0, behavior: "smooth" });
      return;
    }
    if (!loggedIn()) { openAuthModal("login"); return; }

    analyzer.classList.add("hidden-view");
    about.classList.add("hidden-view");
    $(name + "-view").hidden = false;
    window.scrollTo({ top: 0, behavior: "smooth" });
    if (name === "history") setHistoryTab(historyTab);
    if (name === "dashboard") loadDashboard();
    if (name === "reports") loadReports();
  }

  $("open-news-btn").addEventListener("click", hideAccountViews, true);
  document.querySelectorAll(".back-btn").forEach(function (b) {
    b.addEventListener("click", function () { showView(b.dataset.go); });
  });

  // ---------- Profile chip + dropdown menu ----------
  const chip = $("profile-chip");
  const menu = $("profile-menu");
  let profile = { name: "", avatar_url: "" };

  function toggleMenu(open) {
    menu.hidden = !open;
    chip.setAttribute("aria-expanded", String(open));
  }

  chip.addEventListener("click", function (e) { e.stopPropagation(); toggleMenu(menu.hidden); });
  document.addEventListener("click", function (e) {
    if (!menu.hidden && !menu.contains(e.target)) toggleMenu(false);
  });
  menu.addEventListener("click", function (e) {
    const item = e.target.closest("button");
    if (!item) return;
    toggleMenu(false);
    if (item.dataset.go) showView(item.dataset.go);
    if (item.id === "edit-profile-btn") openProfile();
  });

  function renderChip() {
    $("chip-name").textContent = profile.name || "Account";
    const img = $("chip-avatar");
    if (profile.avatar_url && img.getAttribute("src") !== profile.avatar_url) img.src = profile.avatar_url;
    chip.hidden = !loggedIn();
  }

  async function loadProfile() {
    if (!loggedIn()) return;
    try {
      profile = await api("/api/profile", undefined, true);
      renderChip();
    } catch (err) {
      toast(err.message);
    }
  }

  // ---------- Edit profile (name + photo) ----------
  const profileBackdrop = $("profile-backdrop");
  let pendingPhoto = null;
  let removePhoto = false;

  function profileMessage(text, ok) {
    const m = $("profile-msg");
    m.textContent = text;
    m.className = "auth-msg" + (ok ? " ok" : "");
  }

  function openProfile() {
    if (!loggedIn()) { openAuthModal("login"); return; }
    pendingPhoto = null;
    removePhoto = false;
    $("profile-name").value = profile.name || "";
    $("profile-avatar-preview").src = profile.avatar_url || "/api/avatar?doodle=1";
    profileMessage("", false);
    openModal(profileBackdrop);
    $("profile-name").focus();
  }

  function resizeToJpeg(file, size) {
    return new Promise(function (resolve, reject) {
      const url = URL.createObjectURL(file);
      const img = new Image();
      img.onload = function () {
        URL.revokeObjectURL(url);
        const canvas = document.createElement("canvas");
        canvas.width = size;
        canvas.height = size;
        const ctx = canvas.getContext("2d");
        const side = Math.min(img.width, img.height);
        ctx.fillStyle = "#ffffff";
        ctx.fillRect(0, 0, size, size);
        ctx.drawImage(img, (img.width - side) / 2, (img.height - side) / 2, side, side, 0, 0, size, size);
        canvas.toBlob(function (blob) { blob ? resolve(blob) : reject(new Error("no blob")); }, "image/jpeg", 0.85);
      };
      img.onerror = function () { URL.revokeObjectURL(url); reject(new Error("bad image")); };
      img.src = url;
    });
  }

  $("profile-photo-btn").addEventListener("click", function () { $("profile-photo").click(); });

  $("profile-photo").addEventListener("change", async function (e) {
    const file = e.target.files && e.target.files[0];
    e.target.value = "";
    if (!file) return;
    if (!/^image\/(png|jpeg|webp)$/.test(file.type)) {
      profileMessage("Please choose a PNG, JPG or WEBP picture.", false);
      return;
    }
    try {
      pendingPhoto = await resizeToJpeg(file, 128);
      removePhoto = false;
      $("profile-avatar-preview").src = URL.createObjectURL(pendingPhoto);
      profileMessage("", false);
    } catch (_) {
      profileMessage("Could not read that picture. Try another one.", false);
    }
  });

  $("profile-photo-remove").addEventListener("click", function () {
    pendingPhoto = null;
    removePhoto = true;
    $("profile-avatar-preview").src = "/api/avatar?doodle=1";
  });

  $("profile-form").addEventListener("submit", async function (e) {
    e.preventDefault();
    const name = $("profile-name").value.trim();
    if (!name) { profileMessage("Please enter a display name.", false); return; }
    const form = new FormData();
    form.append("name", name);
    if (pendingPhoto) form.append("avatar", pendingPhoto, "avatar.jpg");
    if (removePhoto) form.append("remove_avatar", "1");
    $("profile-save").disabled = true;
    try {
      profile = await api("/api/profile", { method: "POST", body: form });
      renderChip();
      closeModal(profileBackdrop);
      toast("Profile saved.");
    } catch (err) {
      profileMessage(err.message, false);
    } finally {
      $("profile-save").disabled = false;
    }
  });

  $("profile-close").addEventListener("click", function () { closeModal(profileBackdrop); });
  profileBackdrop.addEventListener("click", function (e) { if (e.target === profileBackdrop) closeModal(profileBackdrop); });

  // ---------- Opening a saved check in the analyzer ----------
  function openCheck(item) {
    showView("analyzer");
    news.value = item.claim;
    const data = Object.assign({}, item.result, { history_id: item.id });
    showResult(data);
    setCurrent(item.claim, data);
    statusEl.textContent = 'Showing a saved result. Click "Check this claim" to check again.';
  }

  function contextFromCheck(item) {
    return { check_id: item.id, claim: item.claim, verdict: item.result && item.result.verdict };
  }

  // ---------- History view (two tabs) ----------
  const TYPE_LABELS = { text: "Text", link: "Link", image: "Image" };
  let historyTab = "checks";

  function setHistoryTab(tab) {
    historyTab = tab;
    document.querySelectorAll("#history-view .tab-btn").forEach(function (b) {
      const on = b.dataset.tab === tab;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", String(on));
    });
    $("hist-checks-pane").hidden = tab !== "checks";
    $("hist-news-pane").hidden = tab !== "news";
    if (tab === "checks") loadChecksPane(); else loadNewsPane();
  }

  document.querySelectorAll("#history-view .tab-btn").forEach(function (b) {
    b.addEventListener("click", function () { setHistoryTab(b.dataset.tab); });
  });

  function emptyNote(text) { return el("p", "muted empty-note", text); }

  function checkRow(item) {
    const row = el("div", "row");
    const main = el("div", "row-main");
    const top = el("div", "row-top");
    top.append(
      badge(item.result && item.result.verdict, true),
      el("span", "tag", TYPE_LABELS[item.input_type] || "Text"),
      el("span", "muted", formatDate(item.created_at))
    );
    main.append(top, el("div", "row-text", clip(item.claim, 200)));

    const actions = el("div", "row-actions");
    actions.append(
      button("Open", "secondary small", function () { openCheck(item); }),
      button("Report", "secondary small", function () { openReport(contextFromCheck(item)); }),
      button("Delete", "secondary small danger", async function () {
        try {
          await api("/api/history/checks/" + item.id, { method: "DELETE" });
          loadChecksPane();
          refreshSidebar();
        } catch (err) { toast(err.message); }
      })
    );
    row.append(main, actions);
    return row;
  }

  async function loadChecksPane() {
    const list = $("hist-checks-list");
    list.textContent = "Loading…";
    try {
      const data = await api("/api/history/checks?limit=100");
      list.textContent = "";
      $("hist-checks-count").textContent = data.items.length + " saved check" + (data.items.length === 1 ? "" : "s");
      $("hist-checks-clear").hidden = data.items.length === 0;
      if (!data.items.length) list.append(emptyNote("No saved checks yet. Check a claim and it will appear here."));
      data.items.forEach(function (item) { list.append(checkRow(item)); });
    } catch (err) { list.textContent = err.message; }
  }

  $("hist-checks-clear").addEventListener("click", async function () {
    if (!confirm("Delete ALL of your saved checks? This cannot be undone.")) return;
    try { await api("/api/history/checks", { method: "DELETE" }); loadChecksPane(); refreshSidebar(); }
    catch (err) { toast(err.message); }
  });

  function newsRow(item) {
    const row = el("div", "row");
    const main = el("div", "row-main");
    const top = el("div", "row-top");
    top.append(el("span", "tag", item.source || "News"), el("span", "muted", "Read " + formatDate(item.read_at)));
    const link = el("a", "row-link", item.title);
    link.href = /^https?:\/\//.test(item.link || "") ? item.link : "#";
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.addEventListener("click", function () { recordNewsRead(item); });
    main.append(top, link);

    const actions = el("div", "row-actions");
    actions.append(
      button("Check this headline", "secondary small", function () {
        showView("analyzer");
        news.value = item.title;
        statusEl.textContent = 'Headline loaded. Click "Check this claim" when you are ready.';
        news.focus();
      }),
      button("Remove", "secondary small danger", async function () {
        try { await api("/api/history/news/" + item.id, { method: "DELETE" }); loadNewsPane(); }
        catch (err) { toast(err.message); }
      })
    );
    row.append(main, actions);
    return row;
  }

  async function loadNewsPane() {
    const list = $("hist-news-list");
    list.textContent = "Loading…";
    try {
      const data = await api("/api/history/news?limit=100");
      list.textContent = "";
      $("hist-news-count").textContent = data.items.length + " article" + (data.items.length === 1 ? "" : "s") + " read";
      $("hist-news-clear").hidden = data.items.length === 0;
      if (!data.items.length) list.append(emptyNote("No articles yet. Open a story from the News page and it will appear here."));
      data.items.forEach(function (item) { list.append(newsRow(item)); });
    } catch (err) { list.textContent = err.message; }
  }

  $("hist-news-clear").addEventListener("click", async function () {
    if (!confirm("Delete your whole news history? This cannot be undone.")) return;
    try { await api("/api/history/news", { method: "DELETE" }); loadNewsPane(); }
    catch (err) { toast(err.message); }
  });

  function recordNewsRead(item) {
    if (!loggedIn() || !item || !item.link) return;
    fetch("/api/history/news", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        title: item.title,
        source: item.source || "",
        link: item.link,
        published: item.published || "",
      }),
      keepalive: true,
    }).catch(function () { /* history is a bonus; ignore failures */ });
  }

  // ---------- Recent checks in the side panel ----------
  async function refreshSidebar() {
    const list = $("history-list");
    const empty = $("history-empty");
    const more = $("clear-history");
    more.textContent = "View all history";

    if (!loggedIn()) {
      list.textContent = "";
      empty.textContent = "Log in to see your recent checks.";
      empty.hidden = false;
      more.hidden = true;
      return;
    }
    try {
      const data = await api("/api/history/checks?limit=5", undefined, true);
      list.textContent = "";
      empty.textContent = "Your recent checks will appear here. They are saved to your account.";
      empty.hidden = data.items.length > 0;
      more.hidden = false;
      data.items.forEach(function (item) {
        const row = el("button", "hist-item");
        row.type = "button";
        row.append(badge(item.result && item.result.verdict, true), el("span", "hist-text", clip(item.claim, 90)));
        row.addEventListener("click", function () { openCheck(item); });
        list.append(row);
      });
    } catch (_) { /* keep whatever is shown */ }
  }

  $("clear-history").addEventListener("click", function () { showView("history"); });

  // ---------- Reports ----------
  const reportBackdrop = $("report-backdrop");
  let reportCtx = {};
  let ocrText = "";

  function updateReportFields(prefill) {
    const cat = $("report-category").value;
    $("report-fix-wrap").hidden = !(cat === "image_text" || cat === "link_read");
    $("report-apply-row").hidden = cat !== "image_text";
    if (prefill) {
      $("report-fix").value = reportCtx.prefill || reportCtx.claim || "";
      $("report-apply").checked = cat === "image_text";
    }
  }

  function openReport(ctx) {
    if (!loggedIn()) { openAuthModal("login"); return; }
    reportCtx = ctx || {};
    $("report-category").value = reportCtx.category || "wrong_verdict";
    $("report-comment").value = "";
    $("report-msg").textContent = "";
    $("report-context").textContent = reportCtx.claim
      ? '"' + clip(reportCtx.claim, 220) + '"' + (reportCtx.verdict ? "  ·  verdict shown: " + reportCtx.verdict : "")
      : "No specific claim attached (general report).";
    updateReportFields(true);
    openModal(reportBackdrop);
    $("report-category").focus();
  }

  $("report-category").addEventListener("change", function () { updateReportFields(true); });
  $("report-close").addEventListener("click", function () { closeModal(reportBackdrop); });
  reportBackdrop.addEventListener("click", function (e) { if (e.target === reportBackdrop) closeModal(reportBackdrop); });

  const analyzerReportBtn = $("analyzer-report-btn");
  if (analyzerReportBtn) {
    analyzerReportBtn.addEventListener("click", function () {
      const typed = news.value.trim();
      if (current && current.claim && (!typed || typed === current.claim)) {
        openReport({
          check_id: current.data && current.data.history_id,
          claim: current.claim,
          verdict: current.data && current.data.verdict,
        });
      } else {
        openReport({ claim: typed });
      }
    });
  }

  $("report-form").addEventListener("submit", async function (e) {
    e.preventDefault();
    const msg = $("report-msg");
    msg.className = "auth-msg";
    msg.textContent = "";

    const cat = $("report-category").value;
    const needsFix = cat === "image_text" || cat === "link_read";
    const fixed = needsFix ? $("report-fix").value.trim() : "";
    const original = reportCtx.original_text || reportCtx.claim || "";

    $("report-submit").disabled = true;
    try {
      await api("/api/reports", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          category: cat,
          comment: $("report-comment").value.trim(),
          check_id: reportCtx.check_id || null,
          original_text: original,
          corrected_text: fixed && fixed !== original ? fixed : "",
          verdict_shown: reportCtx.verdict || "",
        }),
      });
      if (cat === "image_text" && $("report-apply").checked && fixed) {
        showView("analyzer");
        news.value = fixed;
        statusEl.textContent = 'Your corrected text is in the box. Click "Check this claim" when you are ready.';
      }
      closeModal(reportBackdrop);
      toast("Thanks! Your report was sent.");
      if (!$("reports-view").hidden) loadReports();
    } catch (err) {
      msg.textContent = err.message;
    } finally {
      $("report-submit").disabled = false;
    }
  });

  function reportRow(item) {
    const row = el("div", "row");
    const main = el("div", "row-main");
    const top = el("div", "row-top");
    top.append(
      el("span", "tag", item.category_label),
      el("span", "tag status-" + item.status, item.status === "open" ? "Open" : "Reviewed"),
      el("span", "muted", formatDate(item.created_at))
    );
    main.append(top);
    if (item.original_text) main.append(el("div", "row-text muted", "About: " + clip(item.original_text, 140)));
    if (item.corrected_text) main.append(el("div", "row-text", "Your correction: " + clip(item.corrected_text, 200)));
    if (item.comment) main.append(el("div", "row-text", clip(item.comment, 300)));
    row.append(main);
    return row;
  }

  async function loadReports() {
    const list = $("reports-list");
    list.textContent = "Loading…";
    try {
      const data = await api("/api/reports");
      list.textContent = "";
      $("reports-count").textContent = data.items.length + " report" + (data.items.length === 1 ? "" : "s");
      if (!data.items.length) list.append(emptyNote("You have not reported anything yet."));
      data.items.forEach(function (item) { list.append(reportRow(item)); });
    } catch (err) { list.textContent = err.message; }
  }

  $("new-report-btn").addEventListener("click", function () { openReport({}); });

  (function addResultReportButton() {
    const note = result.querySelector(".note");
    const b = button("⚑ Report a problem with this result", "secondary small", function () {
      if (!current) { openReport({}); return; }
      openReport({
        check_id: current.data && current.data.history_id,
        claim: current.claim,
        verdict: current.data && current.data.verdict,
      });
    });
    note.parentNode.insertBefore(b, note);
  })();

  (function addOcrReportButton() {
    const b = button("⚑ Text read wrongly? Report it", "secondary small", function () {
      openReport({
        category: "image_text",
        claim: news.value.trim(),
        original_text: ocrText,
        prefill: news.value.trim(),
      });
    });
    b.id = "report-ocr-btn";
    b.hidden = true;
    $("ocr-preview").insertAdjacentElement("afterend", b);
  })();

  function setOcrText(text) {
    ocrText = String(text || "");
    $("report-ocr-btn").hidden = !ocrText;
  }

  function inputType(claim) {
    if (/^https?:\/\//i.test(claim)) return "link";
    if (ocrText && claim.slice(0, 20) === ocrText.slice(0, 20)) return "image";
    return "text";
  }

  $("clear").addEventListener("click", function () { setOcrText(""); });

  // ---------- Dashboard ----------
  const VERDICT_ORDER = ["REAL", "FAKE", "PARTIALLY TRUE", "UNVERIFIED"];
  const ACTIVITY_LABELS = { check: "Checked", news: "Read", report: "Reported" };

  function renderVerdicts(counts) {
    const box = $("dash-verdicts");
    box.textContent = "";
    const total = VERDICT_ORDER.reduce(function (sum, v) { return sum + (counts[v] || 0); }, 0);
    if (!total) { box.append(emptyNote("Check a claim to see your verdict mix here.")); return; }
    VERDICT_ORDER.forEach(function (v) {
      const n = counts[v] || 0;
      const fill = el("div", "bar-fill " + slug(v));
      fill.style.width = Math.round((n / total) * 100) + "%";
      const track = el("div", "bar-track");
      track.append(fill);
      const row = el("div", "bar-row");
      row.append(badge(v, true), track, el("span", "bar-count", String(n)));
      box.append(row);
    });
  }

  function renderDays(days) {
    const box = $("dash-days");
    box.textContent = "";
    const max = Math.max.apply(null, days.map(function (d) { return d.count; }).concat([1]));
    days.forEach(function (d) {
      const bar = el("div", "day-bar");
      bar.style.height = Math.max(3, Math.round((d.count / max) * 64)) + "px";
      bar.title = d.date + ": " + d.count;
      const col = el("div", "day-col");
      col.append(el("span", "day-num", String(d.count)), bar, el("span", "day-label", d.label));
      box.append(col);
    });
  }

  function renderRecent(items) {
    const box = $("dash-recent");
    box.textContent = "";
    if (!items.length) { box.append(emptyNote("Nothing yet. Your activity will show up here.")); return; }
    items.forEach(function (a) {
      const row = el("div", "row");
      const main = el("div", "row-main");
      const top = el("div", "row-top");
      top.append(el("span", "tag", ACTIVITY_LABELS[a.type] || "Activity"));
      if (a.type === "check") top.append(badge(a.detail, true));
      else if (a.detail) top.append(el("span", "muted", a.detail.charAt(0).toUpperCase() + a.detail.slice(1)));
      top.append(el("span", "muted", formatDate(a.time)));
      main.append(top, el("div", "row-text", clip(a.text, 140)));
      row.append(main);
      box.append(row);
    });
  }

  async function loadDashboard() {
    try {
      const tz = -new Date().getTimezoneOffset();
      const d = await api("/api/dashboard?tz=" + tz);
      $("dash-checks").textContent = d.totals.checks;
      $("dash-news").textContent = d.totals.news;
      $("dash-reports").textContent = d.totals.reports;
      $("dash-week").textContent = d.totals.week;
      renderVerdicts(d.verdicts);
      renderDays(d.days);
      renderRecent(d.recent);
    } catch (err) { toast(err.message); }
  }

  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape") return;
    toggleMenu(false);
    closeModal(reportBackdrop);
    closeModal(profileBackdrop);
  });

  window.TL = {
    onAuthChange: function (isIn) {
      if (isIn) loadProfile(); else hideAccountViews();
      refreshSidebar();
    },
    afterCheck: function (claim, data) { setCurrent(claim, data); refreshSidebar(); },
    setOcrText: setOcrText,
    inputType: inputType,
    recordNewsRead: recordNewsRead,
  };

  if (loggedIn()) loadProfile();
  refreshSidebar();
})();