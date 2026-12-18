const HUB_BASES = ["http://127.0.0.1:8000", "http://localhost:8000"];
const VERSION = "1.1.3";

if (chrome.sidePanel && chrome.sidePanel.setPanelBehavior) {
  chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {});
}

let activeBase = HUB_BASES[0];
let autoEnabled = true;
let busy = false;

chrome.storage.local.get(["autoEnabled"], (res) => {
  if (typeof res.autoEnabled === "boolean") autoEnabled = res.autoEnabled;
});

chrome.storage.onChanged.addListener((changes) => {
  if (changes.autoEnabled) autoEnabled = Boolean(changes.autoEnabled.newValue);
});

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

function arrayBufferToBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  let bin = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    bin += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(bin);
}

async function waitForTabComplete(tabId, timeoutMs = 30000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    const tab = await chrome.tabs.get(tabId).catch(() => null);
    if (!tab) throw new Error("แท็บ Facebook ถูกปิดก่อนโพสต์เสร็จ");
    if (tab.status === "complete") return tab;
    await new Promise((r) => setTimeout(r, 400));
  }
  return chrome.tabs.get(tabId);
}

/**
 * Automated Facebook Reels creation flow recorded on https://web.facebook.com/reels/create
 * Step 1 ("สร้างคลิป Reels"): attach MP4 to input[type="file"], wait for upload, click "ถัดไป"
 * Step 2 ("แก้ไขคลิป Reels"): click "ถัดไป"
 * Step 3 ("การตั้งค่าคลิป Reels"): fill Lexical caption editor, dismiss blocking toast if any, click "โพสต์"
 */
async function runWebFacebookReelsAutomation(jobPayload) {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const { videoB64, videoFile, caption, aiLabel } = jobPayload;

  if (/\/login|checkpoint/i.test(location.href) || document.querySelector('input[type="password"]')) {
    return { ok: false, error: "กรุณาล็อกอิน Facebook ใน Chrome ให้เรียบร้อยก่อน" };
  }

  function findButton(patterns) {
    const btns = [...document.querySelectorAll('[role="button"], button')];
    return btns.find((b) => {
      const txt = (b.innerText || "").trim();
      const aria = (b.getAttribute("aria-label") || "").trim();
      const disabled = b.hasAttribute("disabled") || b.getAttribute("aria-disabled") === "true";
      const r = b.getBoundingClientRect();
      return !disabled && r.width > 16 && r.height > 14 && patterns.some((re) => re.test(txt) || re.test(aria));
    }) || null;
  }

  // 1. Wait for <input type="file"> on Step 1 ("สร้างคลิป Reels")
  let fileInput = null;
  for (let i = 0; i < 40; i++) {
    fileInput = document.querySelector('input[type="file"]');
    if (fileInput) break;
    await sleep(500);
  }
  if (!fileInput) {
    return { ok: false, error: "ไม่พบช่องอัปโหลดวิดีโอ (input[type='file']) ในหน้าสร้างคลิป Reels" };
  }

  // 2. Attach MP4 via DataTransfer
  const binStr = atob(videoB64);
  const bytes = new Uint8Array(binStr.length);
  for (let i = 0; i < binStr.length; i++) bytes[i] = binStr.charCodeAt(i);
  const file = new File([bytes], videoFile || "reel.mp4", { type: "video/mp4" });
  const dt = new DataTransfer();
  dt.items.add(file);
  fileInput.files = dt.files;
  fileInput.dispatchEvent(new Event("input", { bubbles: true }));
  fileInput.dispatchEvent(new Event("change", { bubbles: true }));

  // 3. Wait for upload/check to finish before advancing.
  const nextPatterns = [/^ถัดไป$/i, /^Next$/i];
  const publishPatterns = [/^โพสต์$/i, /^Post$/i, /^แชร์$/i, /^Share$/i, /^เผยแพร่$/i, /^Publish$/i];
  const captionSelector =
    '[role="textbox"][contenteditable="true"][data-lexical-editor="true"], ' +
    '[role="textbox"][contenteditable="true"][aria-label*="อธิบายคลิป Reels"], ' +
    '[role="textbox"][contenteditable="true"][aria-label*="Describe your reel"], ' +
    '[role="dialog"] [role="textbox"][contenteditable="true"]';

  function uploadIsActive() {
    const root = document.querySelector('[role="dialog"]') || document.body;
    const visible = (node) => {
      const rect = node.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0 && getComputedStyle(node).visibility !== "hidden";
    };
    const progressBars = [...root.querySelectorAll('[role="progressbar"], progress')].filter(visible);
    if (progressBars.some((bar) => {
      const value = Number(bar.getAttribute("aria-valuenow") ?? bar.value);
      const max = Number(bar.getAttribute("aria-valuemax") ?? bar.max ?? 100);
      return !Number.isFinite(value) || !Number.isFinite(max) || value < max;
    })) return true;

    return [...root.querySelectorAll('[role="status"], [role="alert"], [aria-live]')].some((node) =>
      visible(node) && /uploading|upload in progress|กำลังอัปโหลด|กำลังโหลดคลิป|กำลังประมวลผล|processing video/i
        .test(node.innerText || node.textContent || ""));
  }

  async function waitForReadyButton(findReadyButton, { minimumWaitMs = 0, stableMs = 3500, timeoutMs = 600000 } = {}) {
    const startedAt = Date.now();
    let readySince = 0;
    while (Date.now() - startedAt < timeoutMs) {
      const readyButton = findReadyButton();
      const root = document.querySelector('[role="dialog"]') || document;
      const videos = [...root.querySelectorAll("video")];
      const previewReady = !videos.length || videos.some((video) => video.readyState >= 2 && video.videoWidth > 0);
      const ready = Date.now() - startedAt >= minimumWaitMs && readyButton && !uploadIsActive() && previewReady;
      if (ready) {
        if (!readySince) readySince = Date.now();
        if (Date.now() - readySince >= stableMs) return readyButton;
      } else {
        readySince = 0;
      }
      await sleep(1000);
    }
    return null;
  }

  function findAiLabelSwitch() {
    const direct = document.querySelector(
      'input[type="checkbox"][role="switch"][aria-label="เพิ่มป้าย AI"], ' +
      '[role="switch"][aria-label*="ป้าย AI"], ' +
      '[role="switch"][aria-label*="AI label" i]'
    );
    if (direct) return direct;
    return [...document.querySelectorAll('[role="switch"], input[type="checkbox"]')].find((control) => {
      let parent = control;
      for (let i = 0; i < 4 && parent; i++, parent = parent.parentElement) {
        const label = (parent.innerText || "").trim();
        if ((/เพิ่มป้าย\s*AI|AI\s*label/i.test(label)) && label.length < 120) return true;
      }
      return false;
    }) || null;
  }

  const uploadReady = await waitForReadyButton(() => findButton(nextPatterns), {
    minimumWaitMs: 18000,
    stableMs: 5000,
    timeoutMs: 600000,
  });
  if (!uploadReady) {
    return { ok: false, error: "รอ Facebook อัปโหลดวิดีโอให้เสร็จก่อนโพสต์ไม่สำเร็จ" };
  }

  // Match Flow2Face 0.1.5: fill as soon as the editor appears, then retry on
  // later steps if Facebook re-renders the composer during navigation.
  const expectedCaption = String(caption || "").trim().slice(0, 2500);
  const normalizeText = (value) => String(value || "").replace(/\s+/g, " ").trim();
  async function fillCaption() {
    if (!expectedCaption) return false;
    const capBox = document.querySelector(captionSelector);
    if (!capBox) return false;

    const existing = normalizeText(capBox.innerText);
    const expected = normalizeText(expectedCaption);
    if (existing && (existing === expected || existing.includes(expected.slice(0, 24)))) return true;

    capBox.focus();
    await sleep(200);
    const selection = window.getSelection();
    if (selection) {
      const range = document.createRange();
      range.selectNodeContents(capBox);
      selection.removeAllRanges();
      selection.addRange(range);
    }
    document.execCommand("selectAll", false, null);
    document.execCommand("delete", false, null);
    await sleep(150);

    const clipboard = new DataTransfer();
    clipboard.setData("text/plain", expectedCaption);
    capBox.dispatchEvent(new ClipboardEvent("paste", {
      bubbles: true,
      cancelable: true,
      clipboardData: clipboard,
    }));
    await sleep(600);

    const textAfterPaste = capBox.innerText || "";
    const pasteWorked = Boolean(normalizeText(textAfterPaste)) &&
      (!expectedCaption.includes("\n") || /[\r\n]/.test(textAfterPaste));
    if (!pasteWorked) {
      document.execCommand("selectAll", false, null);
      document.execCommand("delete", false, null);
      await sleep(150);
      const lines = expectedCaption.split(/\r?\n/);
      for (let i = 0; i < lines.length; i++) {
        if (lines[i]) document.execCommand("insertText", false, lines[i]);
        if (i < lines.length - 1) {
          capBox.dispatchEvent(new InputEvent("beforeinput", {
            bubbles: true,
            cancelable: true,
            inputType: "insertParagraph",
          }));
        }
      }
      await sleep(450);
    }

    if (!normalizeText(capBox.innerText)) {
      capBox.textContent = expectedCaption;
      capBox.dispatchEvent(new InputEvent("input", {
        bubbles: true,
        data: expectedCaption,
        inputType: "insertText",
      }));
      await sleep(450);
    }
    const finalText = normalizeText(capBox.innerText);
    return Boolean(finalText) && (finalText === expected || finalText.includes(expected.slice(0, 24)));
  }

  let reachedSettings = false;
  let captionFilled = false;
  for (let i = 0; i < 164; i++) {
    if (!captionFilled && document.querySelector(captionSelector)) {
      captionFilled = await fillCaption();
    }
    const publishButton = findButton(publishPatterns);
    const nextButton = findButton(nextPatterns);
    // Final state is reached at the Post button, or once the AI-label switch
    // is present and the last Next button has disappeared.
    if (publishButton || (findAiLabelSwitch() && !nextButton)) {
      reachedSettings = true;
      break;
    }
    if (nextButton) {
      nextButton.click();
      await sleep(1500);
      continue;
    }
    await sleep(1000);
  }

  if (!reachedSettings) {
    return { ok: false, error: "รอเข้าสู่หน้าตั้งค่าคลิป Reels (ถัดไป) นานเกินไป" };
  }

  if (!captionFilled && expectedCaption) captionFilled = await fillCaption();

  // 4b. Follow the Project setting. When disabled, do not open/enable the AI label.
  if (aiLabel) {
    let aiSwitch = findAiLabelSwitch();
    for (let i = 0; !aiSwitch && i < 20; i++) {
      await sleep(500);
      aiSwitch = findAiLabelSwitch();
    }
    if (aiSwitch) {
      const isChecked = aiSwitch.getAttribute("aria-checked") === "true" || aiSwitch.checked;
      if (!isChecked) {
        aiSwitch.scrollIntoView({ block: "center" });
        await sleep(250);
        aiSwitch.click();
        await sleep(500);
        const switchedOn = aiSwitch.getAttribute("aria-checked") === "true" || aiSwitch.checked;
        if (!switchedOn) {
          const wrapper = aiSwitch.closest('[role="button"], label');
          if (wrapper) {
            wrapper.click();
            await sleep(500);
          }
          const checkedAfterWrapper = aiSwitch.getAttribute("aria-checked") === "true" || aiSwitch.checked;
          if (!checkedAfterWrapper) {
            aiSwitch.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
            await sleep(500);
          }
        }
      }
    }
  }

  function isElementVisible(node) {
    if (!node || !node.isConnected) return false;
    const r = node.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const st = getComputedStyle(node);
    return st.visibility !== "hidden" && st.display !== "none";
  }

  function findBlockingUpsellDialog() {
    const dialogs = [...document.querySelectorAll('[role="dialog"]')].filter(isElementVisible).reverse();
    for (const dlg of dialogs) {
      if (dlg.querySelector('input[type="file"], [role="textbox"][contenteditable="true"]')) continue;
      const txt = (dlg.innerText || dlg.textContent || "").trim();
      if (!txt) continue;
      if (/ละทิ้งการเปลี่ยนแปลง|ต้องการละทิ้ง|Discard changes|เกิดข้อผิดพลาด|Something went wrong/i.test(txt)) {
        continue;
      }
      if (
        /เพิ่มป้าย AI|ตัวเลือกการกำหนดเวลา|ปลอดภัยที่จะเผยแพร่/i.test(txt) ||
        /^สร้างคลิป Reels|^แก้ไขคลิป Reels|^การตั้งค่าคลิป Reels/i.test(txt)
      ) {
        continue;
      }
      const isWhatsappPrompt =
        /ช่วยให้ติดต่อคุณได้ง่ายขึ้น|เพิ่มปุ่ม\s*WhatsApp|ส่งข้อความถึงคุณได้โดยตรงจากโพสต์|Make it easier to contact you|Add a?\s*WhatsApp button/i.test(txt);
      const hasDismissBtn = [...dlg.querySelectorAll('[role="button"], button')].some((b) =>
        isElementVisible(b) && /^(?:ไม่ใช่ตอนนี้|Not\s*now|เพิ่มปุ่ม\s*WhatsApp|Add\s*WhatsApp)$/i.test((b.innerText || b.getAttribute("aria-label") || "").trim())
      );
      if (isWhatsappPrompt || hasDismissBtn) return dlg;
    }
    return null;
  }

  function pressEscapeKey(targetHint) {
    try {
      if (targetHint && typeof targetHint.focus === "function") {
        targetHint.focus({ preventScroll: true });
      }
    } catch (_) {}
    const targets = [document.activeElement, targetHint, document.body, document, window].filter(Boolean);
    const seen = new Set();
    for (const target of targets) {
      if (seen.has(target)) continue;
      seen.add(target);
      for (const type of ["keydown", "keypress", "keyup"]) {
        try {
          target.dispatchEvent(new KeyboardEvent(type, {
            key: "Escape",
            code: "Escape",
            keyCode: 27,
            which: 27,
            charCode: 0,
            bubbles: true,
            cancelable: true,
            composed: true,
          }));
        } catch (_) {}
      }
    }
  }

  async function bypassUpsellDialog(dlg) {
    pressEscapeKey(dlg);
    await sleep(600);

    // Fallback: Facebook's WhatsApp upsell modal can ignore Escape, so click "ไม่ใช่ตอนนี้" / "ปิด" inside that dialog.
    const stillOpen = isElementVisible(dlg) ? dlg : findBlockingUpsellDialog();
    if (stillOpen) {
      const dismissBtn = [...stillOpen.querySelectorAll('[role="button"], button')].find((b) => {
        if (!isElementVisible(b)) return false;
        const lbl = (b.innerText || b.getAttribute("aria-label") || "").trim();
        return /^(?:ไม่ใช่ตอนนี้|Not\s*now)$/i.test(lbl);
      }) || [...stillOpen.querySelectorAll('[role="button"], button')].find((b) => {
        if (!isElementVisible(b)) return false;
        const lbl = (b.innerText || b.getAttribute("aria-label") || "").trim();
        return /^(?:ปิด|Close|ข้าม|Skip)$/i.test(lbl);
      });
      if (dismissBtn) {
        dismissBtn.click();
        await sleep(500);
      }
    }

    // Required 5s post-bypass wait so Facebook completes publishing before returning/closing tab.
    await sleep(5000);
  }

  function isPostAccepted(composerWasDialog) {
    const alertNodes = [...document.querySelectorAll('[role="alert"], [role="status"]')];
    const alertText = alertNodes.map((n) => (n.innerText || "").trim()).join(" ");
    if (/กำลังประมวลผลคลิป Reels|ระบบกำลังประมวลผล|processing your reel|your reel is processing|เผยแพร่คลิป Reels|published|shared to reels/i.test(alertText)) {
      return true;
    }
    if (/\/reel\//i.test(location.href) || (!/\/reels\/create/i.test(location.href) && !/\/login|checkpoint/i.test(location.href))) {
      return true;
    }
    if (composerWasDialog) {
      const hasComposerDialog = [...document.querySelectorAll('[role="dialog"]')].some(isElementVisible);
      if (!hasComposerDialog) return true;
    }
    return false;
  }

  // Dismiss any overlapping toast ("ปิด") or pre-publish WhatsApp upsell if present
  const preUpsell = findBlockingUpsellDialog();
  if (preUpsell) await bypassUpsellDialog(preUpsell);

  const closeToastBtn = findButton([/^ปิด$/i, /^Close$/i]);
  if (closeToastBtn && closeToastBtn.closest('[role="alert"], [role="status"], [data-visualcompletion]') && !closeToastBtn.closest('[role="dialog"]')) {
    closeToastBtn.click();
    await sleep(300);
  }

  // 5. Click "โพสต์" (Publish)
  let published = false;
  const pubBtn = await waitForReadyButton(() => findButton(publishPatterns), {
    minimumWaitMs: 0,
    stableMs: 5000,
    timeoutMs: 60000,
  });
  const composerWasDialog = Boolean([...document.querySelectorAll('[role="dialog"]')].some((d) => isElementVisible(d) && d !== findBlockingUpsellDialog()));
  if (pubBtn) {
    pubBtn.scrollIntoView({ block: "center" });
    await sleep(300);
    pubBtn.click();
    published = true;
  }

  if (!published) {
    return { ok: false, error: "ไม่พบปุ่ม 'โพสต์' หรือปุ่มยังไม่พร้อมใช้งาน" };
  }

  // 6. Wait for Facebook to accept the post; if an upsell dialog (e.g. WhatsApp prompt) appears,
  // press Escape to bypass it and wait 5 seconds before continuing/reporting success.
  await sleep(1000);
  let bypassCount = 0;
  let reclickUsed = false;
  for (let i = 0; i < 36; i++) {
    const blockingDlg = findBlockingUpsellDialog();
    if (blockingDlg && bypassCount < 3) {
      bypassCount++;
      await bypassUpsellDialog(blockingDlg);
      if (isPostAccepted(composerWasDialog)) {
        return { ok: true };
      }
      // If bypassing intercepted the click and left the enabled "โพสต์" button idle, trigger Publish once more.
      if (!reclickUsed && !findBlockingUpsellDialog() && !uploadIsActive()) {
        await sleep(1000);
        if (isPostAccepted(composerWasDialog)) return { ok: true };
        const retryPubBtn = findButton(publishPatterns);
        if (retryPubBtn && !uploadIsActive()) {
          retryPubBtn.scrollIntoView({ block: "center" });
          await sleep(250);
          retryPubBtn.click();
          reclickUsed = true;
          await sleep(1000);
          continue;
        }
      }
    }

    if (isPostAccepted(composerWasDialog)) {
      return { ok: true };
    }
    await sleep(500);
  }

  if (findBlockingUpsellDialog()) {
    return { ok: false, error: "ติดหน้าต่างป๊อปอัป (เช่น เพิ่มปุ่ม WhatsApp) หลังโพสต์และไม่สามารถข้ามได้" };
  }
  return { ok: true };
}

async function switchToTargetPageScript({ pageId, pageName }) {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const cleanName = String(pageName || "").trim();

  // Check if a "สลับ" / "Switch" button is on the Page itself (when visiting facebook.com/<pageId>)
  const switchBtns = [...document.querySelectorAll('[role="button"], button')];
  const directSwitch = switchBtns.find((b) => {
    const txt = (b.innerText || b.getAttribute("aria-label") || "").trim();
    const r = b.getBoundingClientRect();
    return r.width > 20 && r.height > 15 && /^(สลับ|Switch|สลับเลย|Switch Now|สลับไปใช้เพจ)$/i.test(txt);
  });
  if (directSwitch) {
    directSwitch.click();
    await sleep(3000);
    return { switched: true, via: "page_button" };
  }

  // Otherwise check top-right profile switcher ("บัญชี โปรไฟล์ของคุณ" / "Your profile")
  if (!cleanName) return { switched: false, via: "no_page_name" };
  const acctBtn = document.querySelector(
    'button[aria-label*="โปรไฟล์ของคุณ"], [role="button"][aria-label*="โปรไฟล์ของคุณ"], ' +
    'button[aria-label*="Your profile"], [role="button"][aria-label*="Your profile"]'
  );
  if (!acctBtn) return { switched: false, via: "no_account_btn" };

  acctBtn.click();
  await sleep(1000);

  const dlg = document.querySelector('[role="dialog"][aria-label*="โปรไฟล์"], [role="dialog"][aria-label*="profile" i]');
  if (!dlg) return { switched: false, via: "no_profile_dialog" };

  // Check if already active
  const activeLink = dlg.querySelector('a[href*="/me/"], a[href*="/profile.php"]');
  if (activeLink && activeLink.innerText.toLowerCase().includes(cleanName.toLowerCase())) {
    acctBtn.click();
    return { switched: true, via: "already_active" };
  }

  // Try quick-switch list: aria-label="สลับไปใช้ <PageName>"
  const norm = (s) => String(s || "").toLowerCase().trim();
  const findProfileBtn = () => [...dlg.querySelectorAll('[role="button"], button')].find((b) => {
    const aria = norm(b.getAttribute("aria-label"));
    const txt = norm(b.innerText);
    return aria.includes(norm(cleanName)) || txt.includes(norm(cleanName));
  });

  let targetBtn = findProfileBtn();
  if (!targetBtn) {
    const seeAllBtn = [...dlg.querySelectorAll('[role="button"], button')].find((b) =>
      /ดูโปรไฟล์ทั้งหมด|See all profiles/i.test(b.innerText || b.getAttribute("aria-label") || "")
    );
    if (seeAllBtn) {
      seeAllBtn.click();
      await sleep(1200);
      targetBtn = findProfileBtn();
    }
  }

  if (targetBtn) {
    targetBtn.click();
    await sleep(3000);
    return { switched: true, via: "profile_switcher" };
  }

  acctBtn.click();
  return { switched: false, via: "page_not_found_in_account" };
}

async function processJob(job) {
  busy = true;
  let tabId = null;
  try {
    const vidResp = await hubFetch(`/ext/fb/video/${encodeURIComponent(job.videoFile)}`);
    if (!vidResp.ok) throw new Error(`โหลดวิดีโอไม่สำเร็จ (HTTP ${vidResp.status})`);
    const buf = await vidResp.arrayBuffer();
    const videoB64 = arrayBufferToBase64(buf);

    // Post directly on the currently active Facebook page/profile in Chrome
    const tab = await chrome.tabs.create({ url: "https://web.facebook.com/reels/create", active: true });
    tabId = tab.id;
    await waitForTabComplete(tabId, 35000);
    await new Promise((r) => setTimeout(r, 2500));

    const execStartMs = Date.now();
    let results = null;
    let execErrMsg = "";
    try {
      results = await chrome.scripting.executeScript({
        target: { tabId },
        func: runWebFacebookReelsAutomation,
        args: [{ videoB64, videoFile: job.videoFile, caption: job.caption || "", aiLabel: Boolean(job.aiLabel) }],
      });
    } catch (execErr) {
      execErrMsg = execErr?.message || "";
    }

    let out = results?.[0]?.result;
    if (!out) {
      // If Facebook performed a full-page redirect (e.g. to https://web.facebook.com/?_rdc=1&_rdr or /reel/...)
      // right after dismissing the post-publish popup, the injected script context unloads cleanly on redirect.
      const curTab = await chrome.tabs.get(tabId).catch(() => null);
      const curUrl = curTab?.url || "";
      if (Date.now() - execStartMs >= 15000 && /facebook\.com/i.test(curUrl) && !/\/reels\/create|\/login|checkpoint/i.test(curUrl)) {
        await new Promise((r) => setTimeout(r, 5000));
        out = { ok: true };
      } else {
        out = { ok: false, error: execErrMsg || "ไม่ได้รับผลลัพธ์จากหน้า Facebook" };
      }
    }

    await hubFetch("/ext/fb/result", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        jobId: job.jobId,
        ok: Boolean(out.ok),
        error: out.error || "",
      }),
    });

    if (out.ok && tabId) {
      // Leave Facebook open long enough to show the accepted/processing state.
      setTimeout(() => chrome.tabs.remove(tabId).catch(() => {}), 20000);
    }
  } catch (err) {
    await hubFetch("/ext/fb/result", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        jobId: job.jobId,
        ok: false,
        error: err.message || "Extension error",
      }),
    }).catch(() => {});
  } finally {
    busy = false;
  }
}

async function tick() {
  try {
    await hubFetch("/ext/fb/hello", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ version: VERSION, autoEnabled }),
    });
    if (!autoEnabled || busy) return;
    const pollResp = await hubFetch("/ext/fb/poll");
    if (!pollResp.ok) return;
    const data = await pollResp.json();
    if (data && data.job) {
      await processJob(data.job);
    }
  } catch (_) {}
}

chrome.alarms.create("fbReelsPoll", { periodInMinutes: 0.1 });
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === "fbReelsPoll") tick();
});
chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg?.type === "tick") {
    tick().then(() => sendResponse({ ok: true }));
    return true;
  }
});
tick();
