// Page 4: Video Posting & Facebook Reels Manager (ported from VSO_ai)
(() => {
  const $ = (id) => document.getElementById(id);

  const state = {
    subView: "queue", // 'queue' | 'pages'
    view: "lib", // 'lib' | 'all' | pageId
    tabByView: {},
    items: [],
    posted: [],
    pages: [],
    settings: {
      fbIntervalMinutes: 0,
      fbAfterPost: "trash",
      autoAssignPages: false,
      aiLabel: false,
      captionPrompt: "",
    },
    outputDir: "",
    trashCount: 0,
    liveStatus: { active: false, message: "" },
    extStatus: { connected: false, queueLen: 0 },
    selected: new Set(),
    captionItem: null,
    captionEditing: false,
    pollTimer: null,
    multi: { pages: new Set(), per: 3, mode: "now", gap: 15, at: "" },
  };

  function esc(s) {
    return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  function toast(msg, loading = false, ms = 3200) {
    if (typeof window.showToast === "function") {
      window.showToast(msg, loading, ms);
    }
  }

  function getApiKeys() {
    try {
      return {
        api_key: localStorage.getItem("studio_gemini_api_keys") || "",
        openrouter_api_key: localStorage.getItem("studio_openrouter_api_keys") || "",
      };
    } catch (_) {
      return { api_key: "", openrouter_api_key: "" };
    }
  }

  async function api(url, method = "GET", body = null) {
    const opts = { method, headers: {} };
    if (body !== null) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const resp = await fetch(url, opts);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.detail || data.error || `HTTP ${resp.status}`);
    return data;
  }

  const PAGE_COLORS = ["#10b981", "#0ea5e9", "#f59e0b", "#ec4899", "#8b5cf6", "#14b8a6", "#f97316"];
  function pageColor(id) {
    let h = 0;
    for (const ch of String(id || "")) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
    return PAGE_COLORS[h % PAGE_COLORS.length];
  }

  const activePages = () => state.pages.filter((p) => p.id && !p.disabled);
  const findPage = (id) => state.pages.find((p) => p.id === id) || null;
  const inLibrary = (it) => !it.fbPageId;
  const reelStatus = (it) => it.status || "ready";
  const libraryItems = () => state.items.filter(inLibrary);
  const activePageIds = () => new Set(activePages().map((p) => p.id));
  const allPageItems = () => {
    const ids = activePageIds();
    return state.items.filter((it) => it.fbPageId && ids.has(it.fbPageId));
  };
  const pageItems = (pid) => state.items.filter((it) => it.fbPageId === pid);
  const viewItems = () => (state.view === "lib" ? libraryItems() : state.view === "all" ? allPageItems() : pageItems(state.view));

  function viewTabs() {
    if (state.view === "lib") {
      return [
        { key: "all", label: "ทั้งหมด", match: () => true },
        { key: "ready", label: "มีแคปชั่น", match: (it) => Boolean(String(it.caption || "").trim()) },
        { key: "nocap", label: "ยังไม่มีแคปชั่น", match: (it) => !String(it.caption || "").trim() },
      ];
    }
    return [
      { key: "all", label: "ทั้งหมด", match: () => true },
      { key: "ready", label: "พร้อมโพสต์", match: (it) => reelStatus(it) === "ready" },
      { key: "queue", label: "รอ/ตั้งเวลา", match: (it) => ["waiting", "posting", "scheduled"].includes(reelStatus(it)) },
      { key: "failed", label: "ล้มเหลว", match: (it) => reelStatus(it) === "failed" },
    ];
  }

  function currentTab() {
    const tabs = viewTabs();
    const key = state.tabByView[state.view] || "all";
    return tabs.find((t) => t.key === key) || tabs[0];
  }

  function shownReels() {
    return viewItems().filter(currentTab().match);
  }

  const canSelectReel = (it) => !["waiting", "posting", "scheduled", "posted"].includes(reelStatus(it));

  function formatClock(ms) {
    if (!ms) return "";
    const d = new Date(ms);
    return d.toLocaleTimeString("th-TH", { hour: "2-digit", minute: "2-digit" });
  }

  function dayLabel(ms) {
    if (!ms) return "";
    const d = new Date(ms);
    const now = new Date();
    if (d.toDateString() === now.toDateString()) return "วันนี้";
    const tom = new Date(now);
    tom.setDate(now.getDate() + 1);
    if (d.toDateString() === tom.toDateString()) return "พรุ่งนี้";
    return d.toLocaleDateString("th-TH", { day: "numeric", month: "short" });
  }

  function localInputVal(ms) {
    return new Date(ms - new Date(ms).getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  }

  async function loadReelsState() {
    try {
      const data = await api("/api/reels/state");
      state.items = data.items || [];
      state.posted = data.posted || [];
      state.pages = data.pages || [];
      state.settings = data.settings || state.settings;
      state.outputDir = data.outputDir || "";
      state.trashCount = data.trashCount || 0;
      state.liveStatus = data.liveStatus || { active: false, message: "" };
      state.extStatus = data.extStatus || { connected: false, queueLen: 0 };
      // Prune deleted selections
      const valid = new Set(state.items.map((it) => it.jsonFile));
      for (const jf of [...state.selected]) if (!valid.has(jf)) state.selected.delete(jf);
      renderAll();
      schedulePoll();
    } catch (err) {
      toast(`โหลดคลังวิดีโอไม่สำเร็จ: ${err.message}`, false, 3500);
    }
  }

  function schedulePoll() {
    clearTimeout(state.pollTimer);
    if (state.liveStatus?.active || state.items.some((it) => ["waiting", "posting"].includes(reelStatus(it)))) {
      state.pollTimer = setTimeout(loadReelsState, 2500);
    }
  }

  function openCreatePageModal() {
    renderPagesSettings();
    $("reelsCreatePageModal")?.classList.remove("hidden");
    $("reelsFbPageName")?.focus();
  }

  function openSettingsModal() {
    renderPagesSettings();
    $("reelsSettingsModal")?.classList.remove("hidden");
  }

  function setSubView(sub) {
    if (sub === "pages") {
      openCreatePageModal();
    }
  }

  function renderAll() {
    const navBadge = $("navPage4Count");
    if (navBadge) navBadge.textContent = String(state.items.length);
    if ($("reelsFolderPath")) $("reelsFolderPath").textContent = state.outputDir || "ยังไม่ได้เลือกโฟลเดอร์";
    const active = activePages();
    if ($("reelsAiLabelToggle")) $("reelsAiLabelToggle").checked = Boolean(state.settings?.aiLabel);
    if ($("reelsFbStatusChip")) {
      $("reelsFbStatusChip").textContent = active.length
        ? `📘 เชื่อม ${active.length} เพจ`
        : "📘 ยังไม่ได้เชื่อมเพจ";
    }
    const extChip = $("reelsExtStatusChip");
    if (extChip) {
      const ok = Boolean(state.extStatus?.connected);
      const q = Number(state.extStatus?.queueLen || 0);
      extChip.textContent = ok
        ? `🧩 Extension: เชื่อมแล้ว${q ? ` (${q} คิว)` : ""}`
        : "🧩 Extension: ยังไม่เชื่อม (ดูวิธีติดตั้ง)";
      extChip.className = `px-2.5 py-1 rounded-lg border text-[11px] transition ${
        ok
          ? "bg-emerald-500/15 border-emerald-500/40 text-emerald-300"
          : "bg-slate-950 hover:bg-slate-800 border-slate-800 text-amber-300"
      }`;
    }
    const liveBar = $("reelsLiveBar");
    if (liveBar) {
      if (state.liveStatus?.message && (state.liveStatus.active || state.liveStatus.failed > 0)) {
        liveBar.textContent = state.liveStatus.message;
        liveBar.classList.remove("hidden");
      } else {
        liveBar.classList.add("hidden");
      }
    }
    renderRail();
    renderHeaderAndTabs();
    renderCards();
    renderTimeline();
    updateSelectionBar();
    renderPagesSettings();
  }

  function renderRail() {
    const rail = $("reelsRail");
    if (!rail) return;
    const pages = activePages();
    if (state.view !== "lib" && state.view !== "all" && !pages.some((p) => p.id === state.view)) {
      state.view = "lib";
    }
    const paused = state.pages.filter((p) => p.disabled);
    const railBtn = (key, icon, bg, name, count) => {
      const active = state.view === key;
      return `<button type="button" data-rail="${esc(key)}" class="w-full flex items-center gap-2 px-2.5 py-2 rounded-xl text-xs font-semibold transition ${active ? "bg-emerald-500/20 border border-emerald-500/40 text-white" : "hover:bg-slate-800 text-slate-300"}">
        <span class="w-6 h-6 rounded-lg flex items-center justify-center text-[11px] font-bold text-white shrink-0" style="background:${bg}">${esc(icon)}</span>
        <span class="truncate text-left flex-1">${esc(name)}</span>
        <span class="px-1.5 py-0.5 rounded-md bg-slate-950 text-[10px] text-slate-300">${count}</span>
      </button>`;
    };

    rail.innerHTML = `
      ${railBtn("lib", "📦", "#10b981", "คลังวิดีโอ", libraryItems().length)}
      <hr class="border-slate-800 my-1.5">
      <div class="text-[11px] font-bold text-slate-400 px-1">เพจ (${pages.length})</div>
      ${pages.length
        ? `<button type="button" id="railMultiBtn" class="w-full py-2 px-2.5 rounded-xl bg-gradient-to-r from-emerald-500 to-teal-500 text-slate-950 text-xs font-extrabold hover:opacity-95">🚀 โพสต์หลายเพจพร้อมกัน</button>
           ${railBtn("all", "🎞", "#334155", "วิดีโอทั้งหมด", allPageItems().length)}
           ${pages.map((p) => railBtn(p.id, (p.name || p.id).slice(0, 1).toUpperCase(), pageColor(p.id), p.name || p.id, pageItems(p.id).length)).join("")}`
        : `<p class="text-[11px] text-slate-500 px-1">ยังไม่มีเพจ — เพิ่มที่ ตั้งค่าเพจ</p>`}
      ${paused.length ? `<p class="text-[10px] text-slate-500 px-1">ปิดใช้งานอยู่ ${paused.length} เพจ</p>` : ""}
      <hr class="border-slate-800 my-1.5">
      <button type="button" id="railManagePagesBtn" class="w-full py-1.5 px-2.5 rounded-xl bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs font-semibold">➕ สร้างเพจ</button>
    `;

    rail.querySelectorAll("[data-rail]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.view = btn.getAttribute("data-rail");
        state.selected.clear();
        renderAll();
      });
    });
    $("railMultiBtn")?.addEventListener("click", openMultiPost);
    $("railManagePagesBtn")?.addEventListener("click", () => setSubView("pages"));
  }

  function renderHeaderAndTabs() {
    const lib = state.view === "lib";
    const items = viewItems();
    const pg = findPage(state.view);
    if ($("reelsViewTitle")) {
      $("reelsViewTitle").textContent = lib ? "📦 คลังวิดีโอ" : state.view === "all" ? "🎞 วิดีโอทั้งหมด" : (pg?.name || state.view);
    }
    if ($("reelsViewSub")) {
      $("reelsViewSub").textContent = lib
        ? `${items.length} คลิปที่ยังไม่ได้ส่งเข้าเพจ`
        : state.view === "all"
          ? `${items.length} คลิปจาก ${new Set(items.map((it) => it.fbPageId)).size} เพจ`
          : `${items.length} คลิป`;
    }
    const mpBtn = $("reelsMultiPostBtn");
    if (mpBtn) mpBtn.classList.toggle("hidden", lib || !activePages().length);

    const step = lib ? 2 : 3;
    if ($("reelsStepsHint")) {
      $("reelsStepsHint").innerHTML = ["1 คลังวิดีโอ", "2 ส่งเข้าเพจ", "3 โพสต์"]
        .map((label, i) => `<span class="px-2 py-0.5 rounded-full ${i + 1 === step ? "bg-emerald-500/20 text-emerald-300 font-bold" : "bg-slate-950 text-slate-400"}">${label}</span>`)
        .join("<span>→</span>");
    }

    const autoCard = $("reelsAutoCard");
    if (autoCard) {
      autoCard.classList.toggle("hidden", !lib);
      if (lib) {
        const on = Boolean(state.settings.autoAssignPages);
        const eligible = libraryItems().filter((it) => reelStatus(it) === "ready" && it.source !== "uploaded" && String(it.caption || "").trim()).length;
        $("reelsAutoAssignToggle").checked = on;
        $("reelsAutoTitle").textContent = `🎲 ส่งเข้าเพจอัตโนมัติ: ${on ? "เปิดอยู่" : "ปิด"}`;
        $("reelsAutoText").textContent = on
          ? "คลิปที่มีแคปชั่นจะถูกเกลี่ยเข้าเพจที่คลิปน้อยสุดอัตโนมัติ"
          : `เปิดแล้ว คลิปที่มีแคปชั่น ${eligible} คลิปจะถูกเกลี่ยเข้า ${activePages().length} เพจทันที`;
      }
    }

    const cur = currentTab();
    const tabsEl = $("reelsFilterTabs");
    if (tabsEl) {
      tabsEl.innerHTML = viewTabs().map((t) => {
        const cnt = items.filter(t.match).length;
        const active = cur.key === t.key;
        return `<button type="button" data-rtab="${t.key}" class="px-2.5 py-1 rounded-lg text-xs font-semibold transition ${active ? "bg-emerald-600 text-white" : "bg-slate-950 text-slate-300 hover:bg-slate-800"}">${t.label} <span class="opacity-75">(${cnt})</span></button>`;
      }).join("");
      tabsEl.querySelectorAll("[data-rtab]").forEach((b) => {
        b.addEventListener("click", () => {
          state.tabByView[state.view] = b.getAttribute("data-rtab");
          renderHeaderAndTabs();
          renderCards();
          updateSelectionBar();
        });
      });
    }
  }

  function statusBadge(it) {
    const s = reelStatus(it);
    const map = {
      ready: ["พร้อม", "bg-emerald-500/20 text-emerald-300 border-emerald-500/30"],
      waiting: ["รอคิวโพสต์", "bg-amber-500/20 text-amber-300 border-amber-500/30"],
      posting: ["กำลังโพสต์...", "bg-sky-500/20 text-sky-300 border-sky-500/30 animate-pulse"],
      scheduled: [`ตั้งเวลา ${dayLabel(it.scheduledAt)} ${formatClock(it.scheduledAt)}`, "bg-indigo-500/20 text-indigo-300 border-indigo-500/30"],
      posted: ["โพสต์แล้ว", "bg-emerald-600/30 text-emerald-200 border-emerald-500/40"],
      failed: ["ล้มเหลว", "bg-rose-500/20 text-rose-300 border-rose-500/40"],
    };
    const [txt, cls] = map[s] || map.ready;
    return `<span class="px-2 py-0.5 rounded-full border text-[10px] font-bold ${cls}">${esc(txt)}</span>`;
  }

  function renderCards() {
    const listEl = $("reelsList");
    const emptyEl = $("reelsEmpty");
    if (!listEl || !emptyEl) return;
    const shown = shownReels();
    if (!shown.length) {
      listEl.innerHTML = "";
      emptyEl.classList.remove("hidden");
      return;
    }
    emptyEl.classList.add("hidden");
    const pages = activePages();

    listEl.innerHTML = shown.map((it) => {
      const jf = it.jsonFile;
      const checked = state.selected.has(jf);
      const selectable = canSelectReel(it);
      const pg = it.fbPageId ? findPage(it.fbPageId) : null;
      const cap = String(it.caption || "").trim();
      const s = reelStatus(it);
      const mb = it.fileSize ? `${(it.fileSize / (1024 * 1024)).toFixed(1)} MB` : "";

      let primaryBtn = "";
      if (inLibrary(it)) {
        if (!cap) {
          primaryBtn = `<button type="button" data-act="shopee" class="flex-1 py-1.5 px-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-amber-300 text-[11px] font-bold">🔗 ใส่ลิงก์/คิดแคปชั่น</button>`;
        } else if (!pages.length) {
          primaryBtn = `<button type="button" data-act="gopages" class="flex-1 py-1.5 px-2 rounded-lg bg-slate-800 text-slate-300 text-[11px] font-bold">เพิ่มเพจก่อน</button>`;
        } else {
          primaryBtn = `<button type="button" data-act="send-balanced" class="flex-1 py-1.5 px-2 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-[11px] font-bold">🎲 สุ่มเข้าเพจ</button>`;
        }
      } else if (s === "ready" || s === "failed") {
        primaryBtn = `<button type="button" data-act="ext-one" class="flex-1 py-1.5 px-2 rounded-lg bg-gradient-to-r from-violet-500 to-fuchsia-500 text-white text-[11px] font-extrabold">${s === "failed" ? "🔄 โพสต์ใหม่ (Ext)" : "🧩 โพสต์ (Ext)"}</button>`;
      } else if (s === "scheduled" || s === "waiting") {
        primaryBtn = `<button type="button" data-act="cancel-sched" class="flex-1 py-1.5 px-2 rounded-lg bg-rose-600/85 hover:bg-rose-500 text-white text-[11px] font-bold">❌ ยกเลิกตั้งเวลา</button>`;
      }

      return `<div data-jf="${esc(jf)}" class="rounded-2xl bg-slate-900/95 border ${checked ? "border-emerald-400" : "border-slate-800"} overflow-hidden flex flex-col">
        <div class="relative bg-black aspect-[9/12] max-h-56 overflow-hidden group cursor-pointer" data-act="preview">
          <video src="${esc(it.videoUrl)}#t=0.5" preload="none" muted playsinline class="w-full h-full object-cover"></video>
          <div class="absolute inset-0 bg-gradient-to-t from-black/80 via-transparent to-black/40"></div>
          <div class="absolute top-2 left-2 flex items-center gap-1.5" onclick="event.stopPropagation()">
            <input type="checkbox" data-act="select" ${checked ? "checked" : ""} ${selectable ? "" : "disabled"} class="w-4 h-4 rounded border-slate-500 bg-slate-900 text-emerald-500 cursor-pointer">
            ${statusBadge(it)}
          </div>
          ${pg ? `<span class="absolute top-2 right-2 px-2 py-0.5 rounded-full text-[10px] font-bold text-white" style="background:${pageColor(pg.id)}">${esc(pg.name || pg.id)}</span>` : ""}
          <div class="absolute bottom-2 left-2 right-2 flex items-center justify-between text-[10px] text-slate-300">
            <span>▶ กดเพื่อดู</span>
            <span>${esc(mb)}</span>
          </div>
        </div>
        <div class="p-3 space-y-2 flex-1 flex flex-col">
          <div class="text-xs font-bold text-white line-clamp-2">${esc(it.productTitle || it.videoFile)}</div>
          ${it.shopeeUrl ? `<a href="${esc(it.shopeeUrl)}" target="_blank" rel="noopener" class="text-[10px] text-orange-300 hover:underline truncate" title="${esc(it.shopeeUrl)}">🔗 ${esc(it.shopeeUrl)}</a>` : ""}
          ${it.error ? `<div class="text-[10px] text-rose-400 bg-rose-500/10 border border-rose-500/30 rounded-lg px-2 py-1">${esc(it.error)}</div>` : ""}
          <button type="button" data-act="caption" class="text-left rounded-xl bg-slate-950 hover:bg-slate-800/80 border border-slate-800 p-2 text-[11px] ${cap ? "text-slate-300" : "text-slate-500 italic"} line-clamp-3 flex-1">
            ${cap ? esc(cap) : "ยังไม่มีแคปชั่น — กดเพื่อเขียนหรือคิดผ่าน AI"}
          </button>
          <div class="flex items-center gap-1.5 pt-1">
            ${primaryBtn}
            <button type="button" data-act="regen" class="px-2 py-1.5 rounded-lg bg-amber-600/20 hover:bg-amber-600/40 border border-amber-500/30 text-amber-300 text-[11px]" title="คิดแคปชั่นใหม่">✨</button>
            <button type="button" data-act="shopee" class="px-2 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-[11px]" title="ใส่/เปลี่ยนลิงก์ Shopee">🔗</button>
            ${!inLibrary(it) && selectable ? `<button type="button" data-act="to-lib" class="px-2 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-[11px]" title="ส่งกลับคลัง">↩</button>` : ""}
            ${selectable ? `<button type="button" data-act="delete" class="px-2 py-1.5 rounded-lg bg-rose-600/20 hover:bg-rose-600/40 text-rose-300 text-[11px]" title="ลบคลิป">🗑</button>` : ""}
          </div>
        </div>
      </div>`;
    }).join("");

    listEl.querySelectorAll("[data-jf]").forEach((card) => {
      const jf = card.getAttribute("data-jf");
      const item = state.items.find((x) => x.jsonFile === jf);
      if (!item) return;

      card.querySelector('[data-act="select"]')?.addEventListener("change", (e) => {
        if (e.target.checked) state.selected.add(jf);
        else state.selected.delete(jf);
        renderCards();
        updateSelectionBar();
      });
      card.querySelector('[data-act="preview"]')?.addEventListener("click", () => openPreview(item));
      card.querySelector('[data-act="caption"]')?.addEventListener("click", () => openCaptionModal(item));
      card.querySelector('[data-act="gopages"]')?.addEventListener("click", () => setSubView("pages"));
      card.querySelector('[data-act="send-balanced"]')?.addEventListener("click", async () => {
        try {
          const res = await api("/api/reels/assign-pages", "POST", { jsonFiles: [jf], mode: "balanced" });
          toast(`สุ่มส่งเข้าเพจแล้ว (${res.updated} คลิป)`);
          await loadReelsState();
        } catch (err) { toast(err.message); }
      });
      card.querySelector('[data-act="post-one"]')?.addEventListener("click", async () => {
        try {
          await api("/api/reels/publish", "POST", { jsonFiles: [jf], mode: "now" });
          toast("เริ่มโพสต์คลิปขึ้น Facebook (API) แล้ว");
          await loadReelsState();
        } catch (err) { toast(err.message); }
      });
      card.querySelector('[data-act="ext-one"]')?.addEventListener("click", async () => {
        try {
          await api("/api/reels/ext-publish", "POST", { jsonFiles: [jf], mode: "now" });
          toast("🧩 ส่งคลิปเข้าคิว Extension แล้ว");
          await loadReelsState();
        } catch (err) { toast(err.message); }
      });
      card.querySelector('[data-act="cancel-sched"]')?.addEventListener("click", async () => {
        if (!confirm(`ยกเลิกการตั้งเวลา/รอโพสต์ของ "${item.productTitle || item.videoFile}"?`)) return;
        toast("กำลังยกเลิกตั้งเวลาโพสต์...", true, 0);
        try {
          const res = await api("/api/reels/cancel-schedule", "POST", { jsonFiles: [jf] });
          toast(res.errors?.length ? `ยกเลิกแล้ว (${res.errors[0]})` : "✓ ยกเลิกตั้งเวลาโพสต์แล้ว");
          await loadReelsState();
        } catch (err) { toast(err.message); }
      });
      card.querySelector('[data-act="regen"]')?.addEventListener("click", async () => {
        toast("กำลังคิดแคปชั่นใหม่ผ่าน API...", true, 0);
        try {
          await api("/api/reels/regen-caption", "POST", { jsonFile: jf, ...getApiKeys() });
          toast("✨ สร้างแคปชั่นใหม่และบันทึกแล้ว");
          await loadReelsState();
        } catch (err) { toast(err.message); }
      });
      card.querySelector('[data-act="shopee"]')?.addEventListener("click", async () => {
        const url = prompt("วางลิงก์สินค้า Shopee สำหรับคลิปนี้:", item.shopeeUrl || "");
        if (!url || !url.trim()) return;
        toast("กำลังดึงข้อมูลสินค้า & คิดแคปชั่นผ่าน API...", true, 0);
        try {
          await api("/api/reels/set-shopee-link", "POST", { jsonFile: jf, shopeeUrl: url.trim(), ...getApiKeys() });
          toast("✓ ดึงข้อมูลสินค้าและสร้างแคปชั่นแล้ว");
          await loadReelsState();
        } catch (err) { toast(err.message); }
      });
      card.querySelector('[data-act="to-lib"]')?.addEventListener("click", async () => {
        try {
          await api("/api/reels/assign-pages", "POST", { jsonFiles: [jf], mode: "single", pageId: "" });
          toast("↩ ส่งกลับคลังแล้ว");
          await loadReelsState();
        } catch (err) { toast(err.message); }
      });
      card.querySelector('[data-act="delete"]')?.addEventListener("click", async () => {
        if (!confirm(`ลบคลิป "${item.productTitle || item.videoFile}" ออกจากโฟลเดอร์?`)) return;
        try {
          await api("/api/reels/delete", "POST", { jsonFile: jf });
          state.selected.delete(jf);
          toast("🗑 ลบคลิปแล้ว");
          await loadReelsState();
        } catch (err) { toast(err.message); }
      });
    });

    // Lazy-load video thumbnail frames only when cards enter viewport
    if (typeof IntersectionObserver === "function") {
      const obs = new IntersectionObserver((entries, observer) => {
        for (const entry of entries) {
          if (!entry.isIntersecting) continue;
          const vid = entry.target;
          if (vid.preload === "none") vid.preload = "metadata";
          observer.unobserve(vid);
        }
      }, { rootMargin: "200px" });
      listEl.querySelectorAll("video[preload='none']").forEach((v) => obs.observe(v));
    }
  }

  function renderTimeline() {
    const box = $("reelsTimeline");
    const cnt = $("reelsTimelineCount");
    if (!box) return;
    const queued = state.items
      .filter((it) => ["waiting", "posting", "scheduled"].includes(reelStatus(it)))
      .sort((a, b) => (a.scheduledAt || 0) - (b.scheduledAt || 0));
    const recent = [...state.posted].reverse().slice(0, 10);
    if (cnt) cnt.textContent = `${queued.length} รอ · ${state.posted.length} โพสต์แล้ว`;

    if (!queued.length && !recent.length) {
      box.innerHTML = `<p class="text-[11px] text-slate-500">ยังไม่มีรายการโพสต์</p>`;
      return;
    }

    const cancellable = queued.filter((it) => ["waiting", "scheduled"].includes(reelStatus(it)));
    box.innerHTML = [
      cancellable.length
        ? `<button type="button" id="reelsCancelAllSchedBtn" class="w-full py-1.5 px-2.5 rounded-lg bg-rose-600/20 hover:bg-rose-600/40 border border-rose-500/30 text-rose-300 text-[11px] font-bold">❌ ยกเลิกตั้งเวลาทั้งหมด (${cancellable.length})</button>`
        : "",
      ...queued.map((it) => {
        const pg = findPage(it.fbPageId);
        const canCancel = ["waiting", "scheduled"].includes(reelStatus(it));
        return `<div class="rounded-xl bg-slate-950 border border-slate-800 p-2 space-y-1">
          <div class="flex items-center justify-between gap-1">
            <span class="font-bold text-indigo-300 truncate">${esc(pg?.name || it.fbPageId || "")}</span>
            <span class="text-[10px] text-slate-400 shrink-0">${it.scheduledAt ? `${dayLabel(it.scheduledAt)} ${formatClock(it.scheduledAt)}` : "กำลังโพสต์"}</span>
          </div>
          <div class="flex items-center justify-between gap-1.5">
            <div class="text-slate-300 truncate flex-1">${esc(it.productTitle || it.videoFile)}</div>
            ${canCancel ? `<button type="button" data-tlcancel="${esc(it.jsonFile)}" class="px-1.5 py-0.5 rounded bg-rose-600/30 hover:bg-rose-600/60 text-rose-200 text-[10px] shrink-0" title="ยกเลิกตั้งเวลา">✕</button>` : ""}
          </div>
        </div>`;
      }),
      ...recent.map((p) => `<div class="rounded-xl bg-slate-950/60 border border-emerald-500/20 p-2 space-y-0.5">
        <div class="flex items-center justify-between gap-1">
          <span class="font-bold text-emerald-300 truncate">✓ ${esc(p.fbPageName || p.fbPageId)}</span>
          <span class="text-[10px] text-slate-500 shrink-0">${dayLabel(p.postedAt)} ${formatClock(p.postedAt)}</span>
        </div>
        <div class="text-slate-400 truncate">${esc(p.productTitle || p.videoFile)}</div>
      </div>`),
    ].join("");

    $("reelsCancelAllSchedBtn")?.addEventListener("click", async () => {
      if (!confirm(`ยกเลิกตั้งเวลา/รอโพสต์ทั้งหมด ${cancellable.length} คลิป?`)) return;
      toast("กำลังยกเลิกตั้งเวลาทั้งหมด...", true, 0);
      try {
        const res = await api("/api/reels/cancel-schedule", "POST", { jsonFiles: cancellable.map((x) => x.jsonFile) });
        toast(`✓ ยกเลิกตั้งเวลาแล้ว ${res.cancelled} คลิป`);
        await loadReelsState();
      } catch (err) { toast(err.message); }
    });
    box.querySelectorAll("[data-tlcancel]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const jf = btn.getAttribute("data-tlcancel");
        toast("กำลังยกเลิกตั้งเวลา...", true, 0);
        try {
          await api("/api/reels/cancel-schedule", "POST", { jsonFiles: [jf] });
          toast("✓ ยกเลิกตั้งเวลาโพสต์แล้ว");
          await loadReelsState();
        } catch (err) { toast(err.message); }
      });
    });
  }

  function fillPageSelect(sel, firstLabel, extra = []) {
    if (!sel) return;
    const prev = sel.value;
    sel.innerHTML = [
      `<option value="">${esc(firstLabel)}</option>`,
      ...extra.map((o) => `<option value="${esc(o.value)}">${esc(o.label)}</option>`),
      ...activePages().map((p) => `<option value="${esc(p.id)}">${esc(p.name || p.id)}</option>`),
    ].join("");
    if ([...sel.options].some((o) => o.value === prev)) sel.value = prev;
  }

  function updateSelectionBar() {
    const selectable = shownReels().filter(canSelectReel);
    const ticked = selectable.filter((it) => state.selected.has(it.jsonFile)).length;
    const allCb = $("reelsSelectAll");
    if (allCb) {
      allCb.disabled = selectable.length === 0;
      allCb.checked = selectable.length > 0 && ticked === selectable.length;
      allCb.indeterminate = ticked > 0 && ticked < selectable.length;
    }

    const bar = $("reelsPublishBar");
    if (!bar) return;
    if (state.selected.size === 0 || state.subView !== "queue") {
      bar.classList.add("hidden");
      return;
    }
    bar.classList.remove("hidden");
    $("reelsSelectedCount").textContent = `เลือก ${state.selected.size} คลิป`;

    const picked = state.items.filter((it) => state.selected.has(it.jsonFile));
    const libOnly = picked.length > 0 && picked.every(inLibrary);
    $("reelsBarSend")?.classList.toggle("hidden", !libOnly);
    $("reelsBarPost")?.classList.toggle("hidden", libOnly);

    const preview = $("reelsSchedulePreview");
    if (libOnly) {
      const ok = picked.filter((it) => String(it.caption || "").trim()).length;
      fillPageSelect($("reelsAssignTarget"), "เลือกเพจ…");
      $("reelsRandomBtn").textContent = `🎲 สุ่มเข้าทุกเพจ (${ok})`;
      $("reelsRandomBtn").disabled = !ok || !activePages().length;
      $("reelsAssignBtn").disabled = !ok;
      if (preview) {
        preview.classList.toggle("hidden", ok === picked.length);
        preview.textContent = ok === picked.length ? "" : `ℹ ${picked.length - ok} คลิปยังไม่มีแคปชั่น จะยังไม่ถูกส่ง`;
      }
      return;
    }

    fillPageSelect($("reelsMoveTarget"), "ย้ายไปเพจ…", [{ value: "__balanced__", label: "🎲 สุ่มเพจ" }]);
    const mode = $("reelsPostMode")?.value || "now";
    const schedInput = $("reelsScheduleAt");
    if (schedInput) {
      schedInput.classList.toggle("hidden", mode !== "schedule");
      if (mode === "schedule" && !schedInput.value) schedInput.value = localInputVal(Date.now() + 15 * 60000);
    }
    const paged = picked.filter((it) => !inLibrary(it));
    if ($("reelsExtPublishBtn")) {
      $("reelsExtPublishBtn").textContent = mode === "schedule" ? `⏰ ตั้งเวลา ${paged.length} คลิป` : `🧩 ส่งให้ Extension โพสต์ (${paged.length})`;
    }
    if (preview) {
      if (mode === "schedule") {
        const ms = new Date(schedInput.value).getTime();
        const tooSoon = !(ms >= Date.now() + 11 * 60000);
        preview.classList.remove("hidden");
        const gapVal = $("reelsIntervalMin").value === "" ? 0 : Number($("reelsIntervalMin").value);
        preview.textContent = tooSoon
          ? "⚠ ตั้งเวลาต้องห่างจากตอนนี้อย่างน้อย 11 นาที (ข้อกำหนด Facebook)"
          : `⏰ เริ่มตั้งเวลา ${dayLabel(ms)} ${formatClock(ms)} ห่างคลิปละ ${gapVal} นาที`;
      } else {
        preview.classList.add("hidden");
      }
    }
  }

  function openPreview(item) {
    const box = $("reelsPreviewBox");
    const vid = $("reelsPreviewVideo");
    if (!box || !vid) return;
    $("reelsPreviewTitle").textContent = item.productTitle || item.videoFile;
    vid.src = item.videoUrl;
    box.classList.remove("hidden");
    vid.play().catch(() => {});
  }

  function openCaptionModal(item) {
    state.captionItem = item;
    state.captionEditing = false;
    $("reelsCapTitle").textContent = item.productTitle || item.videoFile;
    const editable = ["ready", "failed"].includes(reelStatus(item));
    const note = $("reelsCapNote");
    note.classList.toggle("hidden", editable);
    note.textContent = editable ? "" : "คลิปนี้อยู่ระหว่างโพสต์/ตั้งเวลาแล้ว จึงดูได้อย่างเดียว";
    $("reelsCapText").value = item.caption || "";
    $("reelsCapText").readOnly = true;
    $("reelsCapCount").textContent = `${$("reelsCapText").value.length} ตัวอักษร`;
    $("reelsCapState").textContent = "";
    $("reelsCapEditBtn").classList.toggle("hidden", !editable);
    $("reelsCapRegenBtn").classList.toggle("hidden", !editable);
    $("reelsCapCancelBtn").classList.add("hidden");
    $("reelsCapSaveBtn").classList.add("hidden");
    $("reelsCaptionModal").classList.remove("hidden");
  }

  function openMultiPost() {
    const pages = activePages();
    if (!pages.length) return toast("ยังไม่มีเพจที่เปิดใช้งาน");
    const readyOf = (id) => pageItems(id).filter((it) => reelStatus(it) === "ready" && String(it.caption || "").trim());
    for (const id of [...state.multi.pages]) if (!pages.some((p) => p.id === id)) state.multi.pages.delete(id);
    if (!state.multi.pages.size) for (const p of pages) if (readyOf(p.id).length) state.multi.pages.add(p.id);
    state.multi.gap = state.settings.fbIntervalMinutes || 15;
    renderMultiModal();
    $("reelsMultiModal").classList.remove("hidden");
  }

  function renderMultiModal() {
    const body = $("reelsMultiBody");
    if (!body) return;
    const pages = activePages();
    const readyOf = (id) => pageItems(id).filter((it) => reelStatus(it) === "ready" && String(it.caption || "").trim());
    const mp = state.multi;
    if (mp.mode === "schedule" && !mp.at) mp.at = localInputVal(Date.now() + 15 * 60000);
    const startMs = mp.mode === "schedule" ? new Date(mp.at).getTime() : Date.now();
    const tooSoon = mp.mode === "schedule" && !(startMs >= Date.now() + 11 * 60000);
    const per = Math.max(1, Math.min(10, Number(mp.per) || 3));
    const gap = Math.max(1, Number(mp.gap) || 15);
    const plan = pages.filter((p) => mp.pages.has(p.id)).map((p) => ({ p, n: Math.min(per, readyOf(p.id).length) })).filter((x) => x.n > 0);
    const total = plan.reduce((a, x) => a + x.n, 0);

    body.innerHTML = `
      <div class="flex items-center justify-between">
        <h3 class="text-sm font-extrabold text-white">🚀 โพสต์หลายเพจพร้อมกัน</h3>
        <button type="button" id="mpCloseBtn" class="text-slate-400 hover:text-white text-lg">✕</button>
      </div>
      <div class="flex flex-wrap items-center gap-2 text-xs">
        <select id="mpMode" class="px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-700 text-white">
          <option value="now" ${mp.mode === "now" ? "selected" : ""}>โพสต์เลย</option>
          <option value="schedule" ${mp.mode === "schedule" ? "selected" : ""}>ตั้งเวลาเริ่ม</option>
        </select>
        ${mp.mode === "schedule" ? `<input type="datetime-local" id="mpAt" value="${esc(mp.at)}" class="px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-700 text-white">` : ""}
        <label class="inline-flex items-center gap-1 text-slate-300">เพจละ <input type="number" id="mpPer" min="1" max="10" value="${per}" class="w-12 px-1.5 py-1 rounded-lg bg-slate-950 border border-slate-700 text-center text-white"> คลิป</label>
        <label class="inline-flex items-center gap-1 text-slate-300">ห่าง <input type="number" id="mpGap" min="1" max="1440" value="${gap}" class="w-14 px-1.5 py-1 rounded-lg bg-slate-950 border border-slate-700 text-center text-white"> นาที</label>
      </div>
      <div class="space-y-1.5 max-h-64 overflow-y-auto">
        ${pages.map((p) => {
          const r = readyOf(p.id).length;
          const on = mp.pages.has(p.id) && r > 0;
          return `<label class="flex items-center gap-2.5 p-2 rounded-xl bg-slate-950 border border-slate-800 text-xs ${r ? "cursor-pointer" : "opacity-50"}">
            <input type="checkbox" data-mppage="${esc(p.id)}" ${on ? "checked" : ""} ${r ? "" : "disabled"} class="rounded border-slate-600">
            <span class="w-5 h-5 rounded-md flex items-center justify-center text-[10px] font-bold text-white" style="background:${pageColor(p.id)}">${esc((p.name || p.id).slice(0, 1))}</span>
            <span class="flex-1 text-white truncate">${esc(p.name || p.id)}</span>
            <span class="text-slate-400">${r ? `พร้อม ${r} คลิป` : "ไม่มีคลิปพร้อม"}</span>
          </label>`;
        }).join("")}
      </div>
      <div class="flex items-center justify-between gap-2 pt-1">
        <div class="text-[11px] ${tooSoon ? "text-rose-400" : "text-slate-300"}">
          ${tooSoon ? "⚠ ตั้งเวลาต้องห่างจากตอนนี้อย่างน้อย 11 นาที" : `${total} คลิป · ${plan.length} เพจ`}
        </div>
        <div class="flex gap-2">
          <button type="button" id="mpCancelBtn" class="px-3 py-1.5 rounded-lg bg-slate-800 text-slate-300 text-xs">ยกเลิก</button>
          <button type="button" id="mpGoBtn" ${!total || tooSoon ? "disabled" : ""} class="px-4 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50 text-white text-xs font-extrabold">${mp.mode === "schedule" ? `⏰ ตั้งเวลา ${total} คลิป` : `🚀 โพสต์ ${total} คลิป`}</button>
        </div>
      </div>
    `;

    $("mpCloseBtn").onclick = () => $("reelsMultiModal").classList.add("hidden");
    $("mpCancelBtn").onclick = () => $("reelsMultiModal").classList.add("hidden");
    $("mpMode").onchange = (e) => { mp.mode = e.target.value; renderMultiModal(); };
    if ($("mpAt")) $("mpAt").onchange = (e) => { mp.at = e.target.value; renderMultiModal(); };
    $("mpPer").onchange = (e) => { mp.per = e.target.value; renderMultiModal(); };
    $("mpGap").onchange = (e) => { mp.gap = e.target.value; renderMultiModal(); };
    body.querySelectorAll("[data-mppage]").forEach((cb) => {
      cb.onchange = () => {
        const id = cb.getAttribute("data-mppage");
        if (cb.checked) mp.pages.add(id); else mp.pages.delete(id);
        renderMultiModal();
      };
    });
    $("mpGoBtn").onclick = async () => {
      try {
        $("reelsMultiModal").classList.add("hidden");
        await api("/api/reels/publish-pages", "POST", {
          pageIds: plan.map((x) => x.p.id),
          perPage: per,
          mode: mp.mode,
          startAtMs: startMs,
          intervalMinutes: gap,
        });
        toast(`🚀 เริ่ม${mp.mode === "schedule" ? "ตั้งเวลา" : "โพสต์"} ${total} คลิปใน ${plan.length} เพจแล้ว`);
        await loadReelsState();
      } catch (err) { toast(err.message); }
    };
  }

  function renderPagesSettings() {
    if ($("reelsPagesCount")) $("reelsPagesCount").textContent = `${state.pages.length} เพจ`;
    if ($("reelsCfgIntervalMin")) $("reelsCfgIntervalMin").value = state.settings.fbIntervalMinutes ?? 0;
    if ($("reelsCfgAfterPost")) $("reelsCfgAfterPost").value = state.settings.fbAfterPost || "trash";
    if ($("reelsCaptionPrompt") && !document.activeElement?.isSameNode($("reelsCaptionPrompt"))) {
      $("reelsCaptionPrompt").value = state.settings.captionPrompt || "";
    }
    const list = $("reelsFbPagesList");
    if (!list) return;
    if (!state.pages.length) {
      list.innerHTML = `<div class="text-xs text-slate-500">ยังไม่มีเพจที่สร้าง กรอกชื่อเพจ / โฟลเดอร์ด้านบนเพื่อสร้าง</div>`;
      return;
    }
    list.innerHTML = state.pages.map((p) => `
      <div class="rounded-xl bg-slate-950 border border-slate-800 p-3 flex flex-wrap items-center gap-3">
        <span class="w-8 h-8 rounded-lg flex items-center justify-center text-xs font-bold text-white" style="background:${pageColor(p.id)}">${esc((p.name || p.id).slice(0, 1).toUpperCase())}</span>
        <div class="min-w-0 flex-1">
          <div class="text-xs font-bold text-white truncate">${esc(p.name || p.id)}</div>
          <div class="text-[10px] text-slate-400">โฟลเดอร์จัดเก็บคลิปสำหรับ Extension</div>
        </div>
        <label class="inline-flex items-center gap-1.5 text-[11px] text-slate-300 cursor-pointer">
          <input type="checkbox" data-pgtoggle="${esc(p.id)}" ${p.disabled ? "" : "checked"} class="rounded border-slate-600">
          <span>${p.disabled ? "ปิดอยู่" : "เปิดใช้งาน"}</span>
        </label>
        <button type="button" data-pgdel="${esc(p.id)}" class="px-2.5 py-1 rounded-lg bg-rose-600/20 hover:bg-rose-600/40 text-rose-300 text-xs">ลบ</button>
      </div>
    `).join("");

    list.querySelectorAll("[data-pgtoggle]").forEach((cb) => {
      cb.onchange = async () => {
        try {
          await api("/api/reels/pages/toggle", "POST", { pageId: cb.getAttribute("data-pgtoggle"), disabled: !cb.checked });
          await loadReelsState();
        } catch (err) { toast(err.message); }
      };
    });
    list.querySelectorAll("[data-pgdel]").forEach((btn) => {
      btn.onclick = async () => {
        if (!confirm("ลบเพจนี้ออกจากรายการ?")) return;
        try {
          await api(`/api/reels/pages/${encodeURIComponent(btn.getAttribute("data-pgdel"))}`, "DELETE");
          toast("ลบเพจแล้ว");
          await loadReelsState();
        } catch (err) { toast(err.message); }
      };
    });
  }

  function bindEvents() {
    $("reelsCreatePageCloseBtn")?.addEventListener("click", () => $("reelsCreatePageModal")?.classList.add("hidden"));
    $("reelsOpenSettingsModalBtn")?.addEventListener("click", openSettingsModal);
    $("reelsSettingsCloseBtn")?.addEventListener("click", () => $("reelsSettingsModal")?.classList.add("hidden"));
    $("reelsSyncBtn")?.addEventListener("click", async () => {
      toast("กำลังสแกนโฟลเดอร์...", true, 0);
      await loadReelsState();
      toast("✓ รีเฟรชคลังวิดีโอแล้ว");
    });
    $("reelsPickFolderBtn")?.addEventListener("click", async () => {
      try {
        const res = await api("/api/studio/pick-output-dir", "POST");
        if (res.status === "ok") {
          toast("✓ เปลี่ยนโฟลเดอร์แล้ว");
          await loadReelsState();
        }
      } catch (err) { toast(err.message); }
    });
    $("reelsOpenFolderBtn")?.addEventListener("click", async () => {
      try { await api("/api/studio/open-output", "POST", { path: state.outputDir || "" }); } catch (err) { toast(err.message); }
    });
    $("reelsMultiPostBtn")?.addEventListener("click", openMultiPost);
    $("reelsClosePreviewBtn")?.addEventListener("click", () => {
      $("reelsPreviewVideo")?.pause();
      $("reelsPreviewBox")?.classList.add("hidden");
    });
    $("reelsAiLabelToggle")?.addEventListener("change", async (e) => {
      try {
        await api("/api/reels/settings", "POST", { aiLabel: e.target.checked });
        state.settings.aiLabel = e.target.checked;
        toast(e.target.checked ? "🤖 เปิดโหมดติดป้ายกำกับ AI แล้ว" : "ปิดโหมดติดป้ายกำกับ AI แล้ว");
      } catch (err) { toast(err.message); }
    });
    $("reelsAutoAssignToggle")?.addEventListener("change", async (e) => {
      try {
        const res = await api("/api/reels/settings", "POST", { autoAssignPages: e.target.checked });
        if (e.target.checked && res.autoUpdated) toast(`🎲 ส่งเข้าเพจอัตโนมัติ ${res.autoUpdated} คลิป`);
        await loadReelsState();
      } catch (err) { toast(err.message); }
    });
    $("reelsSelectAll")?.addEventListener("change", (e) => {
      for (const it of shownReels().filter(canSelectReel)) {
        if (e.target.checked) state.selected.add(it.jsonFile);
        else state.selected.delete(it.jsonFile);
      }
      renderCards();
      updateSelectionBar();
    });

    // Selection bar
    $("reelsClearSelBtn")?.addEventListener("click", () => { state.selected.clear(); renderCards(); updateSelectionBar(); });
    $("reelsAssignBtn")?.addEventListener("click", async () => {
      const pid = $("reelsAssignTarget")?.value;
      if (!pid) return toast("กรุณาเลือกเพจก่อน");
      try {
        const res = await api("/api/reels/assign-pages", "POST", { jsonFiles: [...state.selected], mode: "single", pageId: pid });
        state.selected.clear();
        toast(`📌 ส่ง ${res.updated} คลิปเข้าเพจแล้ว`);
        await loadReelsState();
      } catch (err) { toast(err.message); }
    });
    $("reelsRandomBtn")?.addEventListener("click", async () => {
      try {
        const res = await api("/api/reels/assign-pages", "POST", { jsonFiles: [...state.selected], mode: "balanced" });
        state.selected.clear();
        toast(`🎲 สุ่มส่ง ${res.updated} คลิปเข้าเพจแล้ว`);
        await loadReelsState();
      } catch (err) { toast(err.message); }
    });
    $("reelsPostMode")?.addEventListener("change", updateSelectionBar);
    $("reelsScheduleAt")?.addEventListener("change", updateSelectionBar);
    $("reelsIntervalMin")?.addEventListener("input", updateSelectionBar);
    $("reelsMoveTarget")?.addEventListener("change", async (e) => {
      const val = e.target.value;
      if (!val) return;
      try {
        const payload = val === "__balanced__"
          ? { jsonFiles: [...state.selected], mode: "balanced" }
          : { jsonFiles: [...state.selected], mode: "single", pageId: val };
        const res = await api("/api/reels/assign-pages", "POST", payload);
        state.selected.clear();
        e.target.value = "";
        toast(`ย้าย ${res.updated} คลิปแล้ว`);
        await loadReelsState();
      } catch (err) { toast(err.message); }
    });
    $("reelsBackBtn")?.addEventListener("click", async () => {
      try {
        const res = await api("/api/reels/assign-pages", "POST", { jsonFiles: [...state.selected], mode: "single", pageId: "" });
        state.selected.clear();
        toast(`↩ ส่งกลับคลัง ${res.updated} คลิปแล้ว`);
        await loadReelsState();
      } catch (err) { toast(err.message); }
    });
    $("reelsExtPublishBtn")?.addEventListener("click", async () => {
      const mode = $("reelsPostMode")?.value || "now";
      const startAtMs = mode === "schedule" ? new Date($("reelsScheduleAt").value).getTime() : null;
      const rawGap = $("reelsIntervalMin").value;
      const intervalMinutes = rawGap === "" ? 0 : Number(rawGap);
      try {
        const res = await api("/api/reels/ext-publish", "POST", { jsonFiles: [...state.selected], mode, startAtMs, intervalMinutes });
        state.selected.clear();
        toast(`🧩 ส่งเข้าคิว Extension ${res.queued} คลิปแล้ว`);
        await loadReelsState();
      } catch (err) { toast(err.message); }
    });
    $("reelsExtStatusChip")?.addEventListener("click", () => $("reelsExtModal")?.classList.remove("hidden"));
    $("reelsExtCloseBtn")?.addEventListener("click", () => $("reelsExtModal")?.classList.add("hidden"));
    $("reelsExtOkBtn")?.addEventListener("click", () => $("reelsExtModal")?.classList.add("hidden"));
    $("reelsRegenSelBtn")?.addEventListener("click", async () => {
      const files = [...state.selected];
      if (!files.length) return;
      const btn = $("reelsRegenSelBtn");
      if (btn) btn.disabled = true;
      let okCount = 0;
      let failCount = 0;
      try {
        for (let i = 0; i < files.length; i++) {
          const jf = files[i];
          toast(`✨ กำลังคิดแคปชั่น ${i + 1}/${files.length}... (เสร็จแล้ว ${okCount})`, true, 0);
          try {
            const res = await api("/api/reels/regen-caption", "POST", { jsonFile: jf, ...getApiKeys() });
            const item = state.items.find((x) => x.jsonFile === jf);
            if (item && res && typeof res.caption === "string") {
              item.caption = res.caption;
            }
            if (state.captionItem?.jsonFile === jf && res && typeof res.caption === "string") {
              state.captionItem.caption = res.caption;
              $("reelsCapText").value = res.caption;
              $("reelsCapCount").textContent = `${res.caption.length} ตัวอักษร`;
            }
            okCount++;
            renderHeaderAndTabs();
            renderCards();
            updateSelectionBar();
          } catch (_) {
            failCount++;
          }
        }
        toast(
          failCount
            ? `✨ คิดแคปชั่นเสร็จ ${okCount}/${files.length} คลิป (ไม่สำเร็จ ${failCount})`
            : `✨ คิดแคปชั่นใหม่เสร็จครบ ${okCount} คลิปแล้ว`
        );
      } finally {
        if (btn) btn.disabled = false;
      }
    });
    $("reelsDeleteSelBtn")?.addEventListener("click", async () => {
      const files = [...state.selected];
      if (!confirm(`ลบ ${files.length} คลิปที่เลือกออกจากโฟลเดอร์?`)) return;
      for (const jf of files) {
        try { await api("/api/reels/delete", "POST", { jsonFile: jf }); } catch (_) {}
      }
      state.selected.clear();
      toast("🗑 ลบคลิปที่เลือกแล้ว");
      await loadReelsState();
    });

    // Caption modal
    $("reelsCapCloseX")?.addEventListener("click", () => $("reelsCaptionModal").classList.add("hidden"));
    $("reelsCapText")?.addEventListener("input", () => {
      $("reelsCapCount").textContent = `${$("reelsCapText").value.length} ตัวอักษร`;
    });
    $("reelsCapEditBtn")?.addEventListener("click", () => {
      state.captionEditing = true;
      $("reelsCapText").readOnly = false;
      $("reelsCapEditBtn").classList.add("hidden");
      $("reelsCapRegenBtn").classList.add("hidden");
      $("reelsCapCancelBtn").classList.remove("hidden");
      $("reelsCapSaveBtn").classList.remove("hidden");
      $("reelsCapText").focus();
    });
    $("reelsCapCancelBtn")?.addEventListener("click", () => openCaptionModal(state.captionItem));
    $("reelsCapSaveBtn")?.addEventListener("click", async () => {
      if (!state.captionItem) return;
      try {
        await api("/api/reels/update-caption", "POST", { jsonFile: state.captionItem.jsonFile, caption: $("reelsCapText").value });
        state.captionItem.caption = $("reelsCapText").value;
        openCaptionModal(state.captionItem);
        $("reelsCapState").textContent = "✓ บันทึกแล้ว";
        await loadReelsState();
      } catch (err) { toast(err.message); }
    });
    $("reelsCapRegenBtn")?.addEventListener("click", async () => {
      if (!state.captionItem) return;
      toast("กำลังคิดแคปชั่นใหม่ผ่าน API...", true, 0);
      try {
        const res = await api("/api/reels/regen-caption", "POST", { jsonFile: state.captionItem.jsonFile, ...getApiKeys() });
        state.captionItem.caption = res.caption;
        openCaptionModal(state.captionItem);
        toast("✨ คิดแคปชั่นใหม่แล้ว");
        await loadReelsState();
      } catch (err) { toast(err.message); }
    });
    $("reelsCapCopyBtn")?.addEventListener("click", () => {
      navigator.clipboard.writeText($("reelsCapText").value).then(() => toast("📋 คัดลอกแคปชั่นแล้ว"));
    });

    // Upload modal
    $("reelsUploadOpenBtn")?.addEventListener("click", () => $("reelsUploadModal").classList.remove("hidden"));
    $("reelsUploadCloseBtn")?.addEventListener("click", () => $("reelsUploadModal").classList.add("hidden"));
    $("reelsUploadCancelBtn")?.addEventListener("click", () => $("reelsUploadModal").classList.add("hidden"));
    $("reelsUploadSubmitBtn")?.addEventListener("click", async () => {
      const files = $("reelsUploadFiles")?.files;
      if (!files || !files.length) return toast("กรุณาเลือกไฟล์ .mp4 ก่อน");
      const fd = new FormData();
      for (const f of files) fd.append("files", f);
      fd.append("shopeeUrl", $("reelsUploadShopeeUrl")?.value || "");
      const keys = getApiKeys();
      fd.append("api_key", keys.api_key);
      fd.append("openrouter_api_key", keys.openrouter_api_key);
      toast("กำลังอัปโหลดวิดีโอ...", true, 0);
      try {
        const resp = await fetch("/api/reels/upload", { method: "POST", body: fd });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.detail || "อัปโหลดไม่สำเร็จ");
        $("reelsUploadModal").classList.add("hidden");
        $("reelsUploadFiles").value = "";
        toast(`✓ อัปโหลดเข้าคลัง ${data.uploaded} คลิปแล้ว`);
        await loadReelsState();
      } catch (err) { toast(err.message); }
    });

    $("reelsAddFbPageBtn")?.addEventListener("click", async () => {
      const pageName = $("reelsFbPageName")?.value.trim() || "";
      if (!pageName) return toast("กรุณากรอกชื่อเพจ / โฟลเดอร์");
      try {
        const res = await api("/api/reels/pages/add", "POST", { pageId: "", pageToken: "", pageName });
        if ($("reelsFbPageName")) $("reelsFbPageName").value = "";
        toast(`✓ สร้างเพจ "${res.page.name}" แล้ว`);
        await loadReelsState();
      } catch (err) { toast(err.message); }
    });
    $("reelsSaveSettingsBtn")?.addEventListener("click", async () => {
      try {
        const rawGap = $("reelsCfgIntervalMin").value;
        await api("/api/reels/settings", "POST", {
          fbIntervalMinutes: rawGap === "" ? 0 : Number(rawGap),
          fbAfterPost: $("reelsCfgAfterPost").value || "trash",
          captionPrompt: $("reelsCaptionPrompt")?.value || "",
        });
        $("reelsSettingsModal")?.classList.add("hidden");
        toast("💾 บันทึกการตั้งค่าและตัวอย่างแคปชั่นแล้ว");
        await loadReelsState();
      } catch (err) { toast(err.message); }
    });
    $("reelsResetPromptBtn")?.addEventListener("click", async () => {
      try {
        const res = await api("/api/reels/reset-caption-prompt", "POST");
        $("reelsCaptionPrompt").value = res.captionPrompt || "";
        toast("✓ คืนค่าเริ่มต้นแล้ว");
      } catch (err) { toast(err.message); }
    });
  }

  bindEvents();
  window.ReelsApp = {
    onShow() {
      loadReelsState();
    },
  };
  // Preload badge count once on startup
  setTimeout(() => loadReelsState().catch(() => {}), 800);
})();
