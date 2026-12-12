const enabledChk = document.getElementById("enabledChk");
const takeoverAllChk = document.getElementById("takeoverAllChk");
const videoBtnChk = document.getElementById("videoBtnChk");
const showFileInfoChk = document.getElementById("showFileInfoChk");
const portInput = document.getElementById("portInput");
const minSizeInput = document.getElementById("minSizeInput");
const hijackStatus = document.getElementById("hijackStatus");
const statusBox = document.getElementById("statusBox");
const statusText = document.getElementById("statusText");
const statsRow = document.getElementById("statsRow");
const activeCount = document.getElementById("activeCount");
const totalSpeed = document.getElementById("totalSpeed");
const grabVideoBtn = document.getElementById("grabVideoBtn");
const feedback = document.getElementById("feedback");
const extTitle = document.getElementById("extTitle");

if (extTitle && chrome.runtime && chrome.runtime.getManifest) {
  extTitle.textContent = `TurboIDM v${chrome.runtime.getManifest().version}`;
}

const DEFAULTS = {
  enabled: true,
  takeoverAllDownloads: true,
  videoButton: true,
  showFileInfo: true,
  port: 9614,
  minSizeKB: 0
};

function updateHijackNote() {
  if (!hijackStatus) return;
  const on = enabledChk.checked && takeoverAllChk.checked;
  if (!enabledChk.checked) {
    hijackStatus.textContent = "❌ Hijack OFF — Chrome default downloader cholbe";
    hijackStatus.style.color = "#A61F1A";
  } else if (on) {
    hijackStatus.textContent = "✅ Hijack ON — Chrome er sob download TurboIDM e jabe";
    hijackStatus.style.color = "#166B14";
  } else {
    hijackStatus.textContent = "⚠️ Partial — kichu file Chrome e, kichu TurboIDM e";
    hijackStatus.style.color = "#8A6D00";
  }
}

function refreshStatus() {
  chrome.runtime.sendMessage({ type: "CHECK_STATUS" }, (resp) => {
    if (chrome.runtime.lastError || !resp || !resp.online) {
      statusBox.className = "status-box offline";
      statusText.textContent = "Offline — Open TurboIDM Desktop App (nahole hijack kaj korbe na!)";
      statsRow.style.display = "none";
      return;
    }
    statusBox.className = "status-box online";
    statusText.textContent = `Connected to ${resp.app || "TurboIDM"} ${resp.version || ""} — Hijack Ready!`;
    statsRow.style.display = "flex";
    activeCount.textContent = resp.active ?? 0;
    totalSpeed.textContent = resp.speed || "0 B/sec";
  });
}

chrome.storage.sync.get(DEFAULTS, (cfg) => {
  enabledChk.checked = cfg.enabled !== false;
  takeoverAllChk.checked = cfg.takeoverAllDownloads !== false;
  videoBtnChk.checked = cfg.videoButton !== false;
  showFileInfoChk.checked = cfg.showFileInfo !== false;
  portInput.value = cfg.port || 9614;
  minSizeInput.value = cfg.minSizeKB ?? 0;
  updateHijackNote();
  refreshStatus();
});

function saveSettings() {
  const port = parseInt(portInput.value, 10) || 9614;
  const minSizeKB = parseInt(minSizeInput.value, 10);
  const cleanMin = Number.isNaN(minSizeKB) || minSizeKB < 0 ? 0 : minSizeKB;
  chrome.storage.sync.set(
    {
      enabled: enabledChk.checked,
      takeoverAllDownloads: takeoverAllChk.checked,
      videoButton: videoBtnChk.checked,
      showFileInfo: showFileInfoChk.checked,
      port,
      minSizeKB: cleanMin
    },
    () => {
      updateHijackNote();
      feedback.textContent = enabledChk.checked ? "✅ Hijack ON — Sob download TurboIDM e intercept hobe!" : "Settings saved — Hijack OFF";
      setTimeout(() => (feedback.textContent = ""), 1800);
      refreshStatus();
    }
  );
}

enabledChk.addEventListener("change", saveSettings);
takeoverAllChk.addEventListener("change", saveSettings);
videoBtnChk.addEventListener("change", saveSettings);
showFileInfoChk.addEventListener("change", saveSettings);
portInput.addEventListener("change", saveSettings);
minSizeInput.addEventListener("change", saveSettings);

grabVideoBtn.addEventListener("click", async () => {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !tab.url) return;
  feedback.textContent = "Sending current tab to TurboIDM Video Grabber...";
  chrome.runtime.sendMessage(
    { type: "GRAB_VIDEO", url: tab.url, title: tab.title || "" },
    (resp) => {
      if (chrome.runtime.lastError) {
        feedback.textContent = "Could not connect — TurboIDM Desktop App open korun!";
        return;
      }
      if (resp && resp.ok) {
        feedback.textContent = "Opened in TurboIDM Video Grabber!";
      } else {
        feedback.textContent = (resp && resp.error) || "Could not connect to TurboIDM.";
      }
    }
  );
});
