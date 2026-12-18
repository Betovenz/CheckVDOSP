const hubStatus = document.getElementById("hubStatus");
const queueCount = document.getElementById("queueCount");
const autoToggle = document.getElementById("autoToggle");
const checkNowBtn = document.getElementById("checkNowBtn");

chrome.storage.local.get(["autoEnabled"], (res) => {
  autoToggle.checked = typeof res.autoEnabled === "boolean" ? res.autoEnabled : true;
});

autoToggle.addEventListener("change", () => {
  chrome.storage.local.set({ autoEnabled: autoToggle.checked });
});

async function refresh() {
  for (const base of ["http://127.0.0.1:8000", "http://localhost:8000"]) {
    try {
      const resp = await fetch(`${base}/ext/fb/hello`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ version: "1.0.0", autoEnabled: autoToggle.checked }),
      });
      if (!resp.ok) continue;
      const data = await resp.json();
      hubStatus.textContent = "🟢 เชื่อมต่อแล้ว";
      hubStatus.className = "ok";
      queueCount.textContent = `${data.queueLen || 0} คลิป`;
      return;
    } catch (_) {}
  }
  hubStatus.textContent = "🔴 ยังไม่เชื่อม";
  hubStatus.className = "err";
}

checkNowBtn.addEventListener("click", () => {
  chrome.runtime.sendMessage({ type: "tick" }, () => refresh());
});

refresh();
