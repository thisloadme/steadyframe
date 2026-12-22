"use strict";

const $ = (id) => document.getElementById(id);
const input = $("file-input");
const choose = $("choose");
const drop = $("drop-zone");
const original = $("original");
const output = $("output");
const download = $("download");
const start = $("start");
const processing = $("processing");
const resolution = $("resolution");
const compare = $("compare");
const maxUpload = 500_000_000;

let selectedFile;
let originalUrl;
let busy = false;

function showNotice(message = "") {
  $("notice").textContent = message;
  $("notice").hidden = !message;
}

function clearVideo(video) {
  video.pause();
  video.removeAttribute("src");
  video.load();
  video.hidden = true;
}

function clearResult() {
  clearVideo(output);
  $("output-empty").hidden = false;
  $("output-size").hidden = true;
  download.removeAttribute("href");
  download.setAttribute("aria-disabled", "true");
  compare.hidden = true;
  $("preview-note").textContent = "Compare both videos after processing.";
}

function selectFile(file) {
  if (busy || !file) return;
  if (file.size > maxUpload) {
    showNotice("Choose a video of 500 MB or less.");
    return;
  }
  if (!/\.(mp4|mov|webm|mkv)$/i.test(file.name) || !file.size) {
    showNotice("Choose a non-empty MP4, MOV, WebM, or MKV file.");
    return;
  }
  showNotice();
  clearResult();
  clearVideo(original);
  if (originalUrl) URL.revokeObjectURL(originalUrl);
  selectedFile = file;
  originalUrl = URL.createObjectURL(file);
  $("original-empty").hidden = false;
  $("source-message").textContent = "Loading original preview…";
  original.src = originalUrl;
  $("file-name").textContent = file.name;
  $("file-size").textContent = file.size >= 1_000_000
    ? `${(file.size / 1_000_000).toFixed(1)} MB`
    : `${Math.ceil(file.size / 1_000)} KB`;
  choose.textContent = "Change video";
  $("job").hidden = true;
  start.disabled = false;
}

function updateProgress(stage, percent) {
  $("job").hidden = false;
  if ($("phase").textContent !== stage) $("phase").textContent = stage;
  $("percent").textContent = percent == null ? "" : `${percent}%`;
  if (percent == null) $("progress").removeAttribute("value");
  else $("progress").value = percent;
}

function upload(file, exportSize, mode) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    const save = !$('retention').hidden && document.querySelector('input[name="retention"]:checked').value === 'saved';
    request.open("POST", `/api/jobs?${new URLSearchParams({ resolution: exportSize, mode, save: save ? '1' : '0', filename: file.name })}`);
    request.responseType = "json";
    request.setRequestHeader("Content-Type", "application/octet-stream");
    request.upload.onprogress = (event) => {
      const percent = event.lengthComputable ? Math.floor(100 * event.loaded / event.total) : null;
      updateProgress("Uploading video", percent);
    };
    request.onload = () => {
      if (request.status === 202 && request.response?.id) resolve(request.response.id);
      else reject(new Error(request.response?.error || "Could not start stabilization."));
    };
    request.onerror = () => reject(new Error("The server is unreachable. Check your connection and try again."));
    request.send(file);
  });
}

async function waitForResult(jobId) {
  const url = `/api/jobs/${jobId}`;
  while (true) {
    const response = await fetch(url, { cache: "no-store" });
    const job = await response.json();
    if (!response.ok || job.state === "error") throw new Error(job.error);
    if (job.state === "done") return `${url}/video`;
    updateProgress(job.stage, job.percent);
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
}

choose.addEventListener("click", () => input.click());
input.addEventListener("change", () => {
  selectFile(input.files[0]);
  input.value = "";
});
window.addEventListener("dragover", (event) => {
  if (event.dataTransfer.types.includes("Files")) event.preventDefault();
});
window.addEventListener("drop", (event) => {
  if (event.dataTransfer.types.includes("Files")) event.preventDefault();
});
drop.addEventListener("dragover", (event) => {
  if (busy || !event.dataTransfer.types.includes("Files")) return;
  event.preventDefault();
  drop.classList.add("drag-over");
});
drop.addEventListener("dragleave", (event) => {
  if (!drop.contains(event.relatedTarget)) drop.classList.remove("drag-over");
});
drop.addEventListener("drop", (event) => {
  event.preventDefault();
  drop.classList.remove("drag-over");
  selectFile(event.dataTransfer.files[0]);
});

function updateActionLabel() {
  start.textContent = processing.querySelector("input:checked").value === "auto"
    ? "Auto reframe video"
    : "Stabilize video";
}

function updateResolutionHelp() {
  const uhd = resolution.value === "uhd";
  $("resolution-help").hidden = !uhd;
  if (uhd) resolution.setAttribute("aria-describedby", "resolution-help");
  else resolution.removeAttribute("aria-describedby");
}

processing.addEventListener("change", updateActionLabel);
resolution.addEventListener("change", updateResolutionHelp);
window.addEventListener("pageshow", () => {
  if (!busy) updateActionLabel();
  updateResolutionHelp();
});

original.addEventListener("loadedmetadata", () => {
  original.hidden = false;
  $("original-empty").hidden = true;
  compare.hidden = output.hidden;
});
original.addEventListener("error", () => {
  if (!original.hasAttribute("src")) return;
  original.hidden = true;
  $("original-empty").hidden = false;
  $("source-message").textContent = "Original preview unavailable in this browser";
  compare.hidden = true;
});
output.addEventListener("loadedmetadata", () => {
  output.hidden = false;
  $("output-empty").hidden = true;
  $("output-size").textContent = `${output.videoWidth} × ${output.videoHeight}`;
  $("output-size").hidden = false;
  compare.hidden = original.hidden;
});
output.addEventListener("error", () => {
  if (output.hasAttribute("src")) {
    $("preview-note").textContent = "Preview unavailable. Download the MP4 to play it.";
  }
});

compare.addEventListener("click", async () => {
  original.pause();
  output.pause();
  original.currentTime = 0;
  output.currentTime = 0;
  original.muted = true;
  output.muted = true;
  try {
    await Promise.all([original.play(), output.play()]);
  } catch {
    original.pause();
    output.pause();
    $("preview-note").textContent = "Use the player controls to start either preview.";
  }
});

start.addEventListener("click", async () => {
  if (busy || !selectedFile) return;
  const exportSize = resolution.value;
  const mode = processing.querySelector("input:checked").value;
  busy = true;
  $("retention").disabled = $("account-button").disabled = true;
  start.disabled = choose.disabled = processing.disabled = resolution.disabled = true;
  start.textContent = "Processing…";
  original.pause();
  clearResult();
  showNotice();
  updateProgress("Uploading video", 0);

  try {
    const jobId = await upload(selectedFile, exportSize, mode);
    const result = await waitForResult(jobId);
    output.src = result;
    const suffix = exportSize === "uhd" ? "stabilized-uhd" : "stabilized";
    download.download = `${selectedFile.name.replace(/\.[^.]+$/, "")}-${suffix}.mp4`;
    download.href = `${result}?${new URLSearchParams({ download: download.download })}`;
    download.removeAttribute("aria-disabled");
    updateProgress("MP4 ready", 100);
    $("preview-note").textContent = "Play the original and stabilized videos to compare camera motion.";
  } catch (error) {
    $("job").hidden = true;
    showNotice(error instanceof TypeError ? "Could not reach the server. Try again." : error.message);
  } finally {
    busy = false;
    $("retention").disabled = $("account-button").disabled = false;
    start.disabled = choose.disabled = processing.disabled = resolution.disabled = false;
    updateActionLabel();
    window.dispatchEvent(new Event('video-updated'));
  }
});
