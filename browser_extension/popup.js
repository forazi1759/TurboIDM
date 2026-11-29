const enabledChk = document.getElementById("enabledChk");
const videoBtnChk = document.getElementById("videoBtnChk");
const showFileInfoChk = document.getElementById("showFileInfoChk");
const portInput = document.getElementById("portInput");
const statusBox = document.getElementById("statusBox");
const statusText = document.getElementById("statusText");
const statsRow = document.getElementById("statsRow");
const activeCount = document.getElementById("activeCount");
const totalSpeed = document.getElementById("totalSpeed");
const grabVideoBtn = document.getElementById("grabVideoBtn");
const feedback = document.getElementById("feedback");

function refreshStatus() {
  chrome.runtime.sendMessage({ type: "CHECK_STATUS" }, (resp) => {
    if (chrome.runtime.lastError || !resp || !resp.online) {
      statusBox.className = "status-box offline";
      statusText.textContent = "Offline — Open TurboIDM Desktop App";
      statsRow.style.display = "none";
      return;
    }
    statusBox.className = "status-box online";
    statusText.textContent = `Connected to ${resp.app || "TurboIDM"} ${resp.version || ""}`;
    statsRow.style.display = "flex";
    activeCount.textContent = resp.active ?? 0;
    totalSpeed.textContent = resp.speed || "0 B/sec";
  });
}

chrome.storage.sync.get(
  { enabled: true, videoButton: true, showFileInfo: true, port: 9614 },
  (cfg) => {
    enabledChk.checked = cfg.enabled;
    videoBtnChk.checked = cfg.videoButton;
    showFileInfoChk.checked = cfg.showFileInfo;
    portInput.value = cfg.port;
    refreshStatus();
  }
);

function saveSettings() {
  const port = parseInt(portInput.value, 10) || 9614;
  chrome.storage.sync.set(
    {
      enabled: enabledChk.checked,
      videoButton: videoBtnChk.checked,
      showFileInfo: showFileInfoChk.checked,
      port
    },
    () => {
      feedback.textContent = "Settings saved.";
      setTimeout(() => (feedback.textContent = ""), 1500);
      refreshStatus();
    }
  );
}

enabledChk.addEventListener("change", saveSettings);
videoBtnChk.addEventListener("change", saveSettings);
showFileInfoChk.addEventListener("change", saveSettings);
portInput.addEventListener("change", saveSettings);

grabVideoBtn.addEventListener("click", async () => {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !tab.url) return;
  feedback.textContent = "Sending current tab to TurboIDM Video Grabber...";
  chrome.runtime.sendMessage(
    { type: "GRAB_VIDEO", url: tab.url, title: tab.title || "" },
    (resp) => {
      if (chrome.runtime.lastError) {
        feedback.textContent = "Could not connect to TurboIDM.";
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
