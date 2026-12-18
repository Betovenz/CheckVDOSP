const HUB_BASES = ["http://127.0.0.1:8000", "http://localhost:8000"];

const hubBadge = document.getElementById("hubBadge");
const autoToggle = document.getElementById("autoToggle");
const aiLabelToggle = document.getElementById("aiLabelToggle");
const refreshBtn = document.getElementById("refreshBtn");
const tabQueueBtn = document.getElementById("tabQueueBtn");
const tabReadyBtn = document.getElementById("tabReadyBtn");
const qCount = document.getElementById("qCount");
const rCount = document.getElementById("rCount");
const statusMsg = document.getElementById("statusMsg");
const listBox = document.getElementById("listBox");
const previewBox = document.getElementById("previewBox");
const previewTitle = document.getElementById("previewTitle");
const previewVideo = document.getElementById("previewVideo");
const previewCloseBtn = document.getElementById("previewCloseBtn");

function videoSrcFor(file) {
  return `${activeBase}/ext/fb/video/${encodeURIComponent(file)}`;
}

function openVideoPreview(file, title) {
  previewTitle.textContent = title || file;
  previewVideo.src = videoSrcFor(file);
  previewBox.hidden = false;
  previewVideo.play().catch(() => {});
}

previewCloseBtn?.addEventListener("click", () => {
  previewVideo.pause();
  previewVideo.removeAttribute("src");
  previewBox.hidden = true;
});

let activeBase = HUB_BASES[0];
let activeTab = "ready";
let sourceFilter = "lib"; // 'lib' | 'all_pages' | pageId
let targetPageId = "__balanced__";
let postLimit = 10;
const selectedReady = new Set();
let latest = { queue: [], libraryClips: [], pageClips: [], pages: [] };
let lastRenderSig = "";

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

async function hubFetch(path, init = {}) {
  for (const base of [activeBase, ...HUB_BASES.filter((b) => b !== activeBase)]) {
    try {
      const resp = await fetch(`${base}${path}`, { ...init, cache: "no-store" });
      activeBase = base;
      return resp;
    } catch (_) {}
  }
  throw new Error("เชื่อมต่อ Douyin Hub (port 8000) ไม่ได้");
}

function setStatus(text, autoClearMs = 0) {
  statusMsg.textContent = text || "";
  if (autoClearMs > 0 && text) {
    setTimeout(() => {
      if (statusMsg.textContent === text) statusMsg.textContent = "";
    }, autoClearMs);
  }
}
function fmtTime(ms) {
  if (!ms) return "ทันที";
  const d = new Date(ms);
  return d.toLocaleTimeString("th-TH", { hour: "2-digit", minute: "2-digit" });
}

chrome.storage.local.get(["autoEnabled", "aiLabel", "postLimit"], (res) => {
  autoToggle.checked = typeof res.autoEnabled === "boolean" ? res.autoEnabled : true;
  if (aiLabelToggle && typeof res.aiLabel === "boolean") aiLabelToggle.checked = res.aiLabel;
  if (Number.isFinite(Number(res.postLimit)) && Number(res.postLimit) >= 1) {
    postLimit = Math.floor(Number(res.postLimit));
    if (activeTab === "ready") renderList(true);
  }
});

autoToggle.addEventListener("change", () => {
  chrome.storage.local.set({ autoEnabled: autoToggle.checked });
});

aiLabelToggle?.addEventListener("change", () => {
  chrome.storage.local.set({ aiLabel: aiLabelToggle.checked });
});

tabQueueBtn.addEventListener("click", () => {
  activeTab = "queue";
  tabQueueBtn.classList.add("active");
  tabReadyBtn.classList.remove("active");
  renderList();
});

tabReadyBtn.addEventListener("click", () => {
  activeTab = "ready";
  tabReadyBtn.classList.add("active");
  tabQueueBtn.classList.remove("active");
  renderList();
});

refreshBtn.addEventListener("click", () => loadQueue());

function getFilteredClips() {
  const lib = latest.libraryClips || [];
  const pg = latest.pageClips || [];
  if (sourceFilter === "lib") return lib;
  if (sourceFilter === "all_pages") return pg;
  return pg.filter((c) => c.pageId === sourceFilter);
}

function pruneSelection() {
  const valid = new Set([
    ...(latest.libraryClips || []).map((c) => c.jsonFile),
    ...(latest.pageClips || []).map((c) => c.jsonFile),
  ]);
  for (const f of [...selectedReady]) {
    if (!valid.has(f)) selectedReady.delete(f);
  }
}

function clampPostLimit(val, maxCount) {
  const n = parseInt(val, 10);
  const safe = Number.isFinite(n) && n >= 1 ? n : 1;
  return maxCount > 0 ? Math.min(safe, maxCount) : safe;
}

function getSelectedInView(shown) {
  return shown.filter((c) => selectedReady.has(c.jsonFile));
}

function syncSelectionUi(shown) {
  const sel = getSelectedInView(shown);
  const effLimit = clampPostLimit(postLimit, shown.length);

  listBox.querySelectorAll("[data-card]").forEach((card) => {
    const jf = card.getAttribute("data-card");
    const isSel = selectedReady.has(jf);
    card.classList.toggle("selected", isSel);
    const chk = card.querySelector("[data-sel]");
    if (chk) chk.checked = isSel;
  });

  const selAll = document.getElementById("selAllToggle");
  if (selAll) {
    selAll.checked = shown.length > 0 && sel.length === shown.length;
    selAll.indeterminate = sel.length > 0 && sel.length < shown.length;
  }
  const summary = document.getElementById("selSummaryText");
  if (summary) {
    summary.textContent = sel.length > 0
      ? `เลือกแล้ว ${sel.length}/${shown.length} คลิป`
      : `เลือกทั้งหมด (${shown.length} คลิป)`;
  }
  const clearBtn = document.getElementById("clearSelBtn");
  if (clearBtn) clearBtn.hidden = sel.length === 0;

  const firstBtn = document.getElementById("pickFirstNBtn");
  if (firstBtn) firstBtn.textContent = `☑️ เลือก ${effLimit} แรก`;
  const randBtn = document.getElementById("pickRandNBtn");
  if (randBtn) randBtn.textContent = `🎲 สุ่ม ${effLimit}`;

  listBox.querySelectorAll("[data-limit-preset]").forEach((btn) => {
    const pv = btn.getAttribute("data-limit-preset");
    const match = pv === "all"
      ? (shown.length > 0 && effLimit === shown.length)
      : Number(pv) === postLimit;
    btn.className = `btn btn-xs ${match ? "btn-green" : "btn-dark"}`;
  });

  const postBtn = document.getElementById("postBatchBtn");
  if (postBtn) {
    if (sel.length > 0) {
      postBtn.textContent = `🚀 ส่งเข้าคิวโพสต์ที่เลือก (${sel.length} คลิป)`;
    } else if (effLimit >= shown.length) {
      postBtn.textContent = `🚀 ส่งเข้าคิวโพสต์ทั้งหมด (${shown.length} คลิป)`;
    } else {
      postBtn.textContent = `🚀 ส่งเข้าคิวโพสต์ ${effLimit} คลิปแรก (จาก ${shown.length})`;
    }
  }
}

function renderList(force = false) {
  pruneSelection();
  const queue = latest.queue || [];
  const lib = latest.libraryClips || [];
  const pg = latest.pageClips || [];
  const pages = latest.pages || [];
  qCount.textContent = String(queue.length);
  rCount.textContent = String(lib.length + pg.length);

  const sig = JSON.stringify({
    activeTab,
    sourceFilter,
    q: queue.map((j) => [j.jobId, j.status]),
    l: lib.map((c) => [c.jsonFile, c.status, c.caption?.length || 0]),
    p: pg.map((c) => [c.jsonFile, c.pageId, c.status, c.caption?.length || 0]),
    pgs: pages.map((x) => x.id),
  });
  if (!force && sig === lastRenderSig) return;
  lastRenderSig = sig;

  if (activeTab === "queue") {
    if (!queue.length) {
      listBox.innerHTML = `<div class="empty">ยังไม่มีคลิปในคิวโพสต์<br>ไปที่แท็บ "พร้อมโพสต์" หรือส่งมาจากหน้า 4 ได้เลย</div>`;
      return;
    }
    listBox.innerHTML = queue.map((j) => {
      const running = j.status === "running";
      return `<div class="item">
        <div class="thumb-wrap" data-pv="${esc(j.videoFile)}" data-pvtitle="${esc(j.videoFile)}">
          <video src="${esc(videoSrcFor(j.videoFile))}#t=0.5" preload="metadata" muted playsinline></video>
          <span class="thumb-play">▶ กดเพื่อดู</span>
        </div>
        <div class="meta">
          <span style="color:#a78bfa;font-weight:700;">📘 ${esc(j.pageName || j.pageId)}</span>
          <span>${running ? "⏳ กำลังโพสต์..." : `🕒 ${fmtTime(j.scheduledAtMs || j.runAtMs)}`}</span>
        </div>
        <div class="title">${esc(j.videoFile)}</div>
        <div class="cap">${esc(j.caption || "")}</div>
        <div class="actions">
          ${running
            ? `<button type="button" class="btn btn-dark" disabled>กำลังทำงานบนแท็บ Facebook...</button>`
            : `<button type="button" class="btn btn-go" data-run="${esc(j.jobId)}">🚀 โพสต์เลย</button>
               <button type="button" class="btn btn-red" data-cancel="${esc(j.jobId)}">✕ ยกเลิก</button>`}
        </div>
      </div>`;
    }).join("");

    listBox.querySelectorAll("[data-pv]").forEach((el) => {
      el.onclick = () => openVideoPreview(el.getAttribute("data-pv"), el.getAttribute("data-pvtitle"));
    });

    listBox.querySelectorAll("[data-run]").forEach((btn) => {
      btn.onclick = async () => {
        btn.disabled = true;
        statusMsg.textContent = "กำลังเริ่มโพสต์คลิปนี้...";
        try {
          await hubFetch("/ext/fb/run-now", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ jobId: btn.getAttribute("data-run") }),
          });
          chrome.runtime.sendMessage({ type: "tick" });
          setStatus("✓ เริ่มโพสต์แล้ว", 3500);
          await loadQueue();
        } catch (e) {
          statusMsg.textContent = e.message;
        }
      };
    });

    listBox.querySelectorAll("[data-cancel]").forEach((btn) => {
      btn.onclick = async () => {
        btn.disabled = true;
        try {
          await hubFetch("/ext/fb/cancel", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ jobId: btn.getAttribute("data-cancel") }),
          });
          statusMsg.textContent = "✓ ยกเลิกออกจากคิวแล้ว";
          await loadQueue();
        } catch (e) {
          statusMsg.textContent = e.message;
        }
      };
    });
    return;
  }

  // Ready / Library tab with Source selector (Library vs Pages)
  const shown = getFilteredClips();
  const selStyle = "width:100%;padding:6px 8px;border-radius:8px;background:#0b1120;color:#f8fafc;border:1px solid #334155;font-size:11px;";
  const sourceOptions = [
    `<option value="lib" ${sourceFilter === "lib" ? "selected" : ""}>📦 คลังวิดีโอ (${lib.length})</option>`,
    `<option value="all_pages" ${sourceFilter === "all_pages" ? "selected" : ""}>🎞 เพจทั้งหมด (${pg.length})</option>`,
    ...pages.map((p) => {
      const cnt = pg.filter((c) => c.pageId === p.id).length;
      return `<option value="${esc(p.id)}" ${sourceFilter === p.id ? "selected" : ""}>📘 ${esc(p.name || p.id)} (${cnt})</option>`;
    }),
  ].join("");

  const filterHtml = `
    <div class="card" style="display:flex;flex-direction:column;gap:6px;">
      <div>
        <div style="font-size:10px;color:#94a3b8;margin-bottom:3px;">ดึงวิดีโอจาก:</div>
        <select id="extSourceSelect" style="${selStyle}">${sourceOptions}</select>
      </div>
      <div style="font-size:10px;color:#94a3b8;">โพสต์ลงเพจที่เปิดอยู่บน Chrome ปัจจุบัน</div>
    </div>
  `;

  if (!shown.length) {
    listBox.innerHTML = `${filterHtml}<div class="empty">ไม่มีคลิปในหมวดนี้</div>`;
  } else {
    const effLimit = clampPostLimit(postLimit, shown.length);
    listBox.innerHTML = `
      ${filterHtml}
      <div class="card" style="display:flex;flex-direction:column;gap:8px;margin-bottom:8px;">
        <div class="row">
          <label class="chk-wrap">
            <input type="checkbox" id="selAllToggle" />
            <span id="selSummaryText">เลือกทั้งหมด (${shown.length} คลิป)</span>
          </label>
          <button type="button" id="clearSelBtn" class="btn btn-dark btn-xs" hidden>✕ ล้าง</button>
        </div>
        <div class="pill-row">
          <span style="font-size:10px;color:#94a3b8;">จำนวนโพสต์:</span>
          <input type="number" id="postLimitInput" class="num-in" min="1" max="${shown.length}" value="${postLimit}" />
          <button type="button" data-limit-preset="5" class="btn btn-dark btn-xs">5</button>
          <button type="button" data-limit-preset="10" class="btn btn-dark btn-xs">10</button>
          <button type="button" data-limit-preset="20" class="btn btn-dark btn-xs">20</button>
          <button type="button" data-limit-preset="all" class="btn btn-dark btn-xs">ทั้งหมด</button>
        </div>
        <div class="actions">
          <button type="button" id="pickFirstNBtn" class="btn btn-dark btn-xs">☑️ เลือก ${effLimit} แรก</button>
          <button type="button" id="pickRandNBtn" class="btn btn-dark btn-xs">🎲 สุ่ม ${effLimit}</button>
        </div>
        <button type="button" id="postBatchBtn" class="btn btn-green" style="width:100%;padding:8px 10px;font-size:12px;">🚀 ส่งเข้าคิวโพสต์</button>
      </div>
      ${shown.map((c, idx) => `
        <div class="item${selectedReady.has(c.jsonFile) ? " selected" : ""}" data-card="${esc(c.jsonFile)}">
          <div class="item-head">
            <label class="chk-wrap">
              <input type="checkbox" data-sel="${esc(c.jsonFile)}" ${selectedReady.has(c.jsonFile) ? "checked" : ""} />
              <span>#${idx + 1}</span>
            </label>
            <span style="font-size:10px;color:${c.status === "failed" ? "#fda4af" : "#94a3b8"};">${c.status === "failed" ? "⚠ เคยล้มเหลว" : (c.caption ? "✓ มีแคปชั่น" : "ไม่มีแคปชั่น")}</span>
          </div>
          <div class="thumb-wrap" data-pv="${esc(c.videoFile)}" data-pvtitle="${esc(c.productTitle || c.videoFile)}">
            <video src="${esc(videoSrcFor(c.videoFile))}#t=0.5" preload="metadata" muted playsinline></video>
            <span class="thumb-play">▶ กดเพื่อดู</span>
          </div>
          <div class="meta">
            <span style="color:${c.pageId ? "#34d399" : "#38bdf8"};font-weight:700;">${c.pageId ? `📘 ${esc(c.pageName || c.pageId)}` : "📦 จากคลังวิดีโอ"}</span>
            <span>${esc(c.videoFile)}</span>
          </div>
          <div class="title">${esc(c.productTitle || c.videoFile)}</div>
          <div class="cap">${esc(c.caption || "— ยังไม่มีแคปชั่น (จะใช้ชื่อคลิปแทน)")}</div>
          <div class="actions">
            <button type="button" class="btn btn-go" data-post="${esc(c.jsonFile)}">🧩 โพสต์คลิปนี้เลย</button>
          </div>
        </div>
      `).join("")}
    `;
    syncSelectionUi(shown);
  }

  listBox.querySelectorAll("[data-pv]").forEach((el) => {
    el.onclick = () => openVideoPreview(el.getAttribute("data-pv"), el.getAttribute("data-pvtitle"));
  });

  document.getElementById("extSourceSelect")?.addEventListener("change", (e) => {
    sourceFilter = e.target.value;
    renderList(true);
  });

  document.getElementById("selAllToggle")?.addEventListener("change", (e) => {
    shown.forEach((c) => {
      if (e.target.checked) selectedReady.add(c.jsonFile);
      else selectedReady.delete(c.jsonFile);
    });
    syncSelectionUi(shown);
  });

  document.getElementById("clearSelBtn")?.addEventListener("click", () => {
    shown.forEach((c) => selectedReady.delete(c.jsonFile));
    syncSelectionUi(shown);
  });

  const limitInput = document.getElementById("postLimitInput");
  limitInput?.addEventListener("input", () => {
    const raw = parseInt(limitInput.value, 10);
    if (Number.isFinite(raw) && raw >= 1) {
      postLimit = Math.min(raw, Math.max(shown.length, 1));
      chrome.storage.local.set({ postLimit });
      syncSelectionUi(shown);
    }
  });
  limitInput?.addEventListener("change", () => {
    postLimit = clampPostLimit(limitInput.value, shown.length);
    limitInput.value = String(postLimit);
    chrome.storage.local.set({ postLimit });
    syncSelectionUi(shown);
  });

  listBox.querySelectorAll("[data-limit-preset]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const pv = btn.getAttribute("data-limit-preset");
      postLimit = pv === "all" ? Math.max(1, shown.length) : clampPostLimit(pv, shown.length);
      if (limitInput) limitInput.value = String(postLimit);
      chrome.storage.local.set({ postLimit });
      syncSelectionUi(shown);
    });
  });

  document.getElementById("pickFirstNBtn")?.addEventListener("click", () => {
    const n = clampPostLimit(postLimit, shown.length);
    shown.forEach((c) => selectedReady.delete(c.jsonFile));
    shown.slice(0, n).forEach((c) => selectedReady.add(c.jsonFile));
    syncSelectionUi(shown);
  });

  document.getElementById("pickRandNBtn")?.addEventListener("click", () => {
    const n = clampPostLimit(postLimit, shown.length);
    const pool = shown.slice();
    for (let i = pool.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      const tmp = pool[i];
      pool[i] = pool[j];
      pool[j] = tmp;
    }
    shown.forEach((c) => selectedReady.delete(c.jsonFile));
    pool.slice(0, n).forEach((c) => selectedReady.add(c.jsonFile));
    syncSelectionUi(shown);
  });

  listBox.querySelectorAll("[data-sel]").forEach((chk) => {
    chk.addEventListener("change", () => {
      const jf = chk.getAttribute("data-sel");
      if (chk.checked) selectedReady.add(jf);
      else selectedReady.delete(jf);
      syncSelectionUi(shown);
    });
  });

  document.getElementById("postBatchBtn")?.addEventListener("click", async () => {
    const sel = getSelectedInView(shown);
    const batch = sel.length > 0 ? sel : shown.slice(0, clampPostLimit(postLimit, shown.length));
    if (!batch.length) return;
    const btn = document.getElementById("postBatchBtn");
    if (btn) btn.disabled = true;
    setStatus(`กำลังส่ง ${batch.length} คลิปเข้าคิว...`);
    try {
      await hubFetch("/ext/fb/enqueue", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          jsonFiles: batch.map((x) => x.jsonFile),
          mode: "now",
          intervalMinutes: 0,
          aiLabel: Boolean(aiLabelToggle?.checked),
        }),
      });
      batch.forEach((x) => selectedReady.delete(x.jsonFile));
      chrome.runtime.sendMessage({ type: "tick" });
      setStatus(`✓ ส่ง ${batch.length} คลิปเข้าคิวโพสต์แล้ว`, 3500);
      tabQueueBtn.click();
      await loadQueue();
    } catch (e) {
      setStatus(e.message);
      if (btn) btn.disabled = false;
    }
  });

  listBox.querySelectorAll("[data-post]").forEach((btn) => {
    btn.onclick = async () => {
      btn.disabled = true;
      setStatus("กำลังส่งเข้าคิวและเปิดหน้าโพสต์...");
      try {
        await hubFetch("/ext/fb/enqueue", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            jsonFiles: [btn.getAttribute("data-post")],
            mode: "now",
            intervalMinutes: 0,
            aiLabel: Boolean(aiLabelToggle?.checked),
          }),
        });
        chrome.runtime.sendMessage({ type: "tick" });
        setStatus("✓ ส่งเข้าคิวโพสต์แล้ว", 3500);
        tabQueueBtn.click();
        await loadQueue();
      } catch (e) {
        statusMsg.textContent = e.message;
        btn.disabled = false;
      }
    };
  });
}

async function loadQueue() {
  try {
    const resp = await hubFetch("/ext/fb/queue");
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    latest = await resp.json();
    hubBadge.textContent = "🟢 เชื่อมต่อแล้ว";
    hubBadge.className = "badge ok";
    if (latest.liveStatus?.active && latest.liveStatus?.message) {
      setStatus(latest.liveStatus.message);
    } else if (/^กำลัง/.test(statusMsg.textContent) && !(latest.queue || []).length) {
      setStatus(latest.liveStatus?.message || "", 3500);
    }
    renderList();
  } catch (err) {
    hubBadge.textContent = "🔴 ยังไม่เชื่อม";
    hubBadge.className = "badge err";
    statusMsg.textContent = err.message;
  }
}

loadQueue();
setInterval(loadQueue, 3000);
