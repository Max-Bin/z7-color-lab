const $ = selector => document.querySelector(selector);
const $$ = selector => [...document.querySelectorAll(selector)];
const state = {
  candidate: null, acr: null, photos: [], filters: [], output: "", poll: null,
  hasNp3: false, hasPhoto: false, originalPreview: "", effectPreview: "",
  busy: false, lastExportDirectory: ""
};

async function api(path, body) {
  setStatus("处理中…");
  const response = await fetch(path, {
    method: body ? "POST" : "GET",
    headers: {"Content-Type": "application/json"},
    body: body ? JSON.stringify(body) : undefined
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "操作失败");
  setStatus("就绪");
  return data;
}

function toast(text, error = false) {
  const element = $("#toast");
  element.textContent = text;
  element.classList.toggle("error", error);
  element.classList.add("show");
  setTimeout(() => element.classList.remove("show"), 3600);
}

function setStatus(text) { $("#statusText").textContent = text; }
function fail(error) { setStatus("出现错误"); toast(error.message || String(error), true); }
function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, char => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[char]);
}

function syncControls() {
  $("#pickNp3").disabled = state.busy;
  $("#pickPhoto").disabled = state.busy;
  $("#analyze").disabled = state.busy || !state.hasNp3;
  $("#exportZ5").disabled = state.busy || !state.candidate;
  $("#exportAcr").disabled = state.busy || !state.candidate;
  $("#openNx").disabled = state.busy || !state.hasPhoto;
  $("#openExport").disabled = state.busy || !state.lastExportDirectory;
  $("#copyExport").disabled = state.busy || !state.lastExportDirectory;
}

async function busy(button, action) {
  button.classList.add("busy");
  state.busy = true;
  syncControls();
  try { return await action(); }
  finally {
    state.busy = false;
    button.classList.remove("busy");
    syncControls();
  }
}

function showPreview(original, effect, previewKind) {
  if (!original) return;
  state.originalPreview = original;
  state.effectPreview = effect || original;
  $("#originalImage").src = state.originalPreview;
  $("#effectImage").src = state.effectPreview;
  $("#previewKind").textContent = previewKind || "等待转换";
  $("#preview").classList.remove("empty");
}

function clearConversion() {
  state.candidate = null;
  state.acr = null;
  $("#resultState").textContent = state.hasNp3 ? "NP3 已就绪，等待转换" : "等待导入 NP3";
  $("#resultLamp").classList.remove("ready");
  $("#params").innerHTML = "<p>转换后显示</p>";
  $("#acrParams").innerHTML = "<p>转换后显示</p>";
  $("#lossNotes").textContent = "Z5 和 ACR 能保留的内容不同，转换后会在这里说明。";
  $("#exportResult").hidden = true;
  state.lastExportDirectory = "";
  if (state.originalPreview) showPreview(state.originalPreview, state.originalPreview, "等待转换");
  syncControls();
}

$$('.nav').forEach(button => {
  button.onclick = () => {
    $$('.nav,.view').forEach(element => element.classList.remove('active'));
    button.classList.add('active');
    $('#' + button.dataset.view).classList.add('active');
  };
});

$("#pickNp3").onclick = async event => {
  try {
    await busy(event.currentTarget, async () => {
      const data = await api("/api/pick", {kind: "np3"});
      if (data.cancelled) return;
      state.hasNp3 = true;
      clearConversion();
      $("#np3Name").textContent = `${data.name} · 内部 ${data.version}`;
      $("#pickNp3").textContent = "更换 NP3";
      toast("已载入云创 NP3，可以直接转换");
    });
  } catch (error) { fail(error); }
};

$("#pickPhoto").onclick = async event => {
  try {
    await busy(event.currentTarget, async () => {
      const data = await api("/api/pick", {kind: "photo"});
      if (data.cancelled) return;
      state.hasPhoto = true;
      const filename = data.paths[0].split(/[\\/]/).pop();
      $("#photoName").textContent = filename;
      $("#photoHint").textContent = `${data.preview_kind} · 只影响画面预览`;
      $("#pickPhoto").textContent = "更换照片";
      showPreview(data.original, data.effect, data.effect ? data.preview_kind : "等待转换");
      toast(data.effect ? "已更新预览，滤镜参数未改变" : "已载入照片，不会影响滤镜转换");
    });
  } catch (error) { fail(error); }
};

$("#analyze").onclick = async event => {
  try {
    await busy(event.currentTarget, async () => {
      const data = await api("/api/analyze", {});
      state.candidate = data.candidate;
      state.acr = data.acr;
      $("#lossNotes").innerHTML = data.loss.map(item => `<div>· ${escapeHtml(item)}</div>`).join("");
      if (data.original) showPreview(data.original, data.effect, data.preview_kind);
      renderResult(data.candidate, data.acr);
      toast("转换完成，可以直接导出");
    });
  } catch (error) { fail(error); }
};

function renderResult(candidate, acr) {
  if (!candidate) return;
  $("#resultState").textContent = "转换完成，可导出";
  $("#resultLamp").classList.add("ready");
  const names = {
    sharpening: "锐化", mid_range_sharpening: "中等锐化", clarity: "清晰度",
    contrast: "曲线等效对比度", brightness: "曲线等效亮度", saturation: "饱和度", hue: "色相"
  };
  const metadata = [
    `<div><span>基础优化校准</span><b>${escapeHtml(candidate.base_profile_name)}</b></div>`,
    `<div><span>影调曲线</span><b>${candidate.uses_custom_curve ? "256 点" : "无"}</b></div>`
  ];
  $("#params").innerHTML = metadata.concat(Object.entries(names).map(([key, name]) => {
    const value = Number(candidate.parameters[key] || 0);
    return `<div><span>${name}</span><b>${value >= 0 ? "+" : ""}${value.toFixed(2)}</b></div>`;
  })).join("");
  const strongest = acr.strongest_colors.length ? acr.strongest_colors.join("、") : "没有局部偏移";
  $("#acrParams").innerHTML = [
    `<div><span>基础配置</span><b>${escapeHtml(acr.camera_profile)}</b></div>`,
    `<div><span>影调控制</span><b>${acr.tone_controls} 项</b></div>`,
    `<div><span>八色 HSL</span><b>${acr.color_channels} 项</b></div>`,
    `<div><span>重点颜色</span><b>${escapeHtml(strongest)}</b></div>`,
    `<div><span>三向调色</span><b>${acr.grading_zones} 区</b></div>`
  ].join("");
  syncControls();
}

function setSplit(x) {
  const bounds = $("#preview").getBoundingClientRect();
  const percent = Math.max(2, Math.min(98, (x - bounds.left) / bounds.width * 100));
  $("#effectClip").style.clipPath = `inset(0 0 0 ${percent}%)`;
  $("#splitLine").style.left = percent + "%";
}
$("#preview").addEventListener("pointerdown", event => {
  if ($("#preview").classList.contains("empty")) return;
  $("#preview").setPointerCapture(event.pointerId);
  setSplit(event.clientX);
});
$("#preview").addEventListener("pointermove", event => {
  if (event.buttons && !$("#preview").classList.contains("empty")) setSplit(event.clientX);
});

async function exportPreset(button, target) {
  try {
    await busy(button, async () => {
      const data = await api("/api/export", {index: 0, target});
      if (data.cancelled) return;
      state.lastExportDirectory = data.directory;
      const names = data.files.map(path => path.split(/[\\/]/).pop());
      $("#exportPath").textContent = data.directory;
      $("#exportPath").title = data.directory;
      $("#exportFiles").textContent = `已生成：${names.join("、")}`;
      $("#exportResult").hidden = false;
      syncControls();
      toast(target === "acr" ? "ACR 预设已导出" : "Z5 滤镜已导出");
    });
  } catch (error) { fail(error); }
}
$("#exportZ5").onclick = event => exportPreset(event.currentTarget, "z5");
$("#exportAcr").onclick = event => exportPreset(event.currentTarget, "acr");

$("#openExport").onclick = async event => {
  try { await busy(event.currentTarget, () => api("/api/export/open", {})); }
  catch (error) { fail(error); }
};

$("#copyExport").onclick = async () => {
  if (!state.lastExportDirectory) return;
  try {
    await navigator.clipboard.writeText(state.lastExportDirectory);
  } catch (_) {
    const input = document.createElement("textarea");
    input.value = state.lastExportDirectory;
    input.style.cssText = "position:fixed;opacity:0";
    document.body.appendChild(input);
    input.select();
    document.execCommand("copy");
    input.remove();
  }
  toast("导出路径已复制");
};

$("#pickPhotos").onclick = async () => {
  try {
    const data = await api("/api/pick", {kind: "photos", multiple: true});
    if (!data.cancelled) {
      state.photos = [...new Set([...state.photos, ...data.paths])];
      $("#photosCount").textContent = `${state.photos.length} 张照片`;
    }
  } catch (error) { fail(error); }
};
$("#pickFilters").onclick = async () => {
  try {
    const data = await api("/api/pick", {kind: "np3s", multiple: true});
    if (!data.cancelled) {
      state.filters = [...new Set([...state.filters, ...data.paths])];
      $("#filtersCount").textContent = `${state.filters.length} 个滤镜`;
    }
  } catch (error) { fail(error); }
};
$("#pickOutput").onclick = async () => {
  try {
    const data = await api("/api/pick", {kind: "folder"});
    if (!data.cancelled) {
      state.output = data.paths[0];
      $("#outputPath").textContent = state.output;
    }
  } catch (error) { fail(error); }
};
$("#startBatch").onclick = async () => {
  if (!state.photos.length || !state.filters.length || !state.output) {
    toast("请完整选择照片、滤镜和输出目录", true);
    return;
  }
  try {
    const data = await api("/api/batch/create", {
      photos: state.photos, np3s: state.filters, output: state.output
    });
    toast(`任务已创建：${data.count} 个项目`);
    startPoll();
  } catch (error) { fail(error); }
};
$$('.transport button').forEach(button => {
  button.onclick = async () => {
    try {
      await api("/api/batch/control", {action: button.dataset.action});
      toast("队列状态已更新");
      startPoll();
    } catch (error) { fail(error); }
  };
});

function startPoll() {
  clearInterval(state.poll);
  refreshBatch();
  state.poll = setInterval(refreshBatch, 1000);
}
async function refreshBatch() {
  try {
    const data = await api("/api/batch");
    if (!data.job) return;
    const summary = data.summary || {};
    const done = summary.done || 0;
    const total = data.total || 0;
    const percent = total ? Math.round(done / total * 100) : 0;
    $("#batchPercent").textContent = percent + "%";
    $("#batchBar").style.transform = `scaleX(${percent / 100})`;
    $("#batchSummary").textContent = `完成 ${done}/${total} · 失败 ${summary.failed || 0} · 等待 ${summary.pending || 0}`;
    const names = {pending: "等待", running: "处理中", done: "完成", failed: "失败", cancelled: "已取消"};
    $("#queueBody").innerHTML = data.items.slice().reverse().map(item => {
      const source = escapeHtml(item.source);
      const filename = escapeHtml(item.source.split(/[\\/]/).pop());
      const error = escapeHtml(item.error || "");
      return `<tr><td title="${source}">${filename}</td><td>${escapeHtml(item.profile_name)}</td><td class="status-${item.status}">${names[item.status] || escapeHtml(item.status)}</td><td>${item.attempts}</td><td title="${error}">${error}</td></tr>`;
    }).join("");
    if (total && done + (summary.failed || 0) + (summary.cancelled || 0) >= total) clearInterval(state.poll);
  } catch (_) { clearInterval(state.poll); }
}

$("#openNx").onclick = async () => {
  try { await api("/api/nx/open", {}); toast("已交给尼康工坊"); }
  catch (error) { fail(error); }
};

async function initialize() {
  syncControls();
  try {
    const data = await api("/api/status");
    const element = $("#nxStatus");
    element.textContent = (data.nx.available ? "● " : "○ ") + data.nx.detail;
    element.classList.toggle("good", data.nx.available);
    if (data.batch && data.batch.job) startPoll();
  } catch (error) { fail(error); }
  setInterval(() => fetch("/api/heartbeat").catch(() => {}), 10000);
}
initialize();
