const STEP_TYPES = [
  { op: "click_text", label: "点击文案", hint: "屏幕上能看到的按钮/菜单文字，如：图片" },
  { op: "click_id", label: "点击控件 ID", hint: "布局里的 resource-id 短名，如：buttonPlay" },
  { op: "click_desc", label: "点击描述", hint: "contentDescription，如：返回" },
  { op: "long_click", label: "长按文案", hint: "长按后会再按返回，避免误删" },
  { op: "type", label: "输入文字", hint: "往当前焦点或指定输入框打字" },
  { op: "swipe", label: "滑动", hint: "left / right / up / down" },
  { op: "back", label: "返回", hint: "次数，一般填 1" },
  { op: "wait", label: "等待秒", hint: "例如 1" },
  { op: "assert_id", label: "断言 ID", hint: "打开后应存在的控件 ID" },
  { op: "assert_text", label: "断言文案", hint: "打开后屏幕上应出现的文字" },
  { op: "assert_activity", label: "断言界面", hint: "Activity 名应包含的片段，如：ImageViewer" },
  { op: "skip_if_text", label: "若出现文案则跳过", hint: "空状态提示，如：还没有图片" },
  { op: "skip_if_not_id", label: "没有控件则跳过", hint: "如：buttonCreate，没有新建按钮就跳过" },
  { op: "set_text", label: "改输入框", hint: "替换当前对话框里的文字，如：e2e_op.txt" },
  { op: "click_contains", label: "点击包含文案", hint: "文字包含即可，如：收藏" },
];

const KIND_TITLE = {
  crash: "崩溃",
  anr: "ANR",
  process: "进程被杀",
  ui: "界面异常",
  open: "打开失败",
  permission: "权限",
  skip: "未覆盖",
};

let profile = { package: "", name: "", launch: "", features: [], run_checklist: true, skip_texts: [], permissions: { grant: [], appops: [] } };
let pollTimer = null;
let lastBugsAt = 0;
let allApps = [];
let recentPkgs = [];

const $ = (id) => document.getElementById(id);

function mode() {
  return document.querySelector("input[name=mode]:checked").value;
}

function syncModeParams() {
  const m = mode();
  document.querySelectorAll(".full-only").forEach((el) => { el.style.display = m === "monkey" ? "none" : ""; });
  document.querySelectorAll(".monkey-only").forEach((el) => { el.style.display = m === "monkey" ? "" : "none"; });
  document.querySelectorAll(".hybrid-only").forEach((el) => { el.style.display = m === "hybrid" ? "" : "none"; });
  document.querySelectorAll(".monkey-hybrid").forEach((el) => { el.style.display = m === "full" ? "none" : ""; });
  $("checklistCard").style.opacity = m === "monkey" ? 0.45 : 1;
  syncDurationHint();
}

function durationMinutes() {
  const n = Number($("durationValue").value);
  const unit = $("durationUnit").value;
  if (!n || n <= 0) return 0;
  if (unit === "hour") return n * 60;
  if (unit === "day") return n * 1440;
  return n;
}

function syncDurationHint() {
  const mins = durationMinutes();
  const hint = $("durationHint");
  if (mins <= 0) {
    hint.textContent = "不限时长，三种模式都会一直跑到你点停止。测几天就选「天」，或点「不限」。";
    return;
  }
  const days = Math.floor(mins / 1440);
  const hours = Math.floor((mins % 1440) / 60);
  const rest = Math.round(mins % 60);
  const parts = [];
  if (days) parts.push(days + " 天");
  if (hours) parts.push(hours + " 小时");
  if (rest && !days) parts.push(rest + " 分钟");
  hint.textContent = "三种模式都跑 " + parts.join(" ") + "。Monkey 按每轮事件循环，时间到或点停止才结束。";
}

document.querySelectorAll("#durationPresets button").forEach((btn) => {
  btn.addEventListener("click", () => {
    $("durationValue").value = btn.dataset.v;
    $("durationUnit").value = btn.dataset.u;
    document.querySelectorAll("#durationPresets button").forEach((b) => b.classList.toggle("active", b === btn));
    syncDurationHint();
  });
});
$("durationValue").addEventListener("input", syncDurationHint);
$("durationUnit").addEventListener("change", syncDurationHint);

document.querySelectorAll("input[name=mode]").forEach((el) => el.addEventListener("change", syncModeParams));

async function refreshDevice() {
  const bar = $("deviceBar");
  bar.className = "device-bar warn";
  bar.textContent = "正在检测 ADB…";
  const d = await (await fetch("/api/device")).json();
  if (!d.ok || !d.devices.length) {
    bar.className = "device-bar bad";
    bar.textContent = d.error || "没有设备";
    $("btnStart").disabled = true;
    return;
  }
  bar.className = "device-bar ok";
  bar.textContent = "设备 " + d.devices.join(", ");
  const apps = await (await fetch("/api/apps")).json();
  if (!apps.ok) {
    allApps = [];
    $("appSelect").innerHTML = `<option>${apps.error}</option>`;
    $("btnStart").disabled = true;
    return;
  }
  allApps = apps.apps || [];
  await loadRecent();
  const keep = ($("pkgInput").value || "").trim() || $("appSelect").value || (recentPkgs[0] && recentPkgs[0].package);
  fillAppSelect(keep);
  $("btnStart").disabled = false;
  await loadProfile();
}

async function loadRecent() {
  try {
    const res = await (await fetch("/api/recent")).json();
    recentPkgs = res.recent || [];
  } catch (e) {
    recentPkgs = [];
  }
  const list = $("pkgHistory");
  list.innerHTML = "";
  for (const item of recentPkgs) {
    const opt = document.createElement("option");
    opt.value = item.package;
    opt.label = item.label && item.label !== item.package ? item.label : "";
    list.appendChild(opt);
  }
  const box = $("recentPkgs");
  if (!recentPkgs.length) {
    box.innerHTML = "";
    return;
  }
  box.innerHTML = recentPkgs.slice(0, 8).map((item) =>
    `<button type="button" data-pkg="${escapeAttr(item.package)}" title="${escapeAttr(item.time || "")}">${escapeHtml(item.label || item.package)}</button>`
  ).join("");
  box.querySelectorAll("button").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("pkgInput").value = btn.dataset.pkg;
      fillAppSelect(btn.dataset.pkg);
      loadProfile();
    });
  });
}

function fillAppSelect(prefer) {
  const q = ($("pkgInput").value || "").trim().toLowerCase();
  const sel = $("appSelect");
  const filtered = allApps.filter((app) => {
    if (!q) return true;
    return app.package.toLowerCase().includes(q) || (app.label || "").toLowerCase().includes(q);
  });
  sel.innerHTML = "";
  if (!filtered.length) {
    const opt = document.createElement("option");
    opt.value = ($("pkgInput").value || "").trim();
    opt.textContent = opt.value ? `使用包名 ${opt.value}` : "无匹配，请输入完整包名";
    sel.appendChild(opt);
  } else {
    for (const app of filtered) {
      const opt = document.createElement("option");
      opt.value = app.package;
      opt.textContent = `${app.label}  (${app.package})`;
      sel.appendChild(opt);
    }
  }
  if (prefer && [...sel.options].some((o) => o.value === prefer)) {
    sel.value = prefer;
  } else if ([...sel.options].some((o) => o.value === "com.mediacenter.app") && !q) {
    sel.value = "com.mediacenter.app";
  }
  if (sel.value && !$("pkgInput").value) {
    $("pkgInput").value = sel.value;
  }
  const n = filtered.length;
  $("appHint").textContent = q
    ? `匹配 ${n} 个。可直接输入完整包名后开始测试。`
    : "应用多时可直接敲包名，不必在列表里翻。";
}

function selectedPackage() {
  const typed = ($("pkgInput").value || "").trim();
  if (typed && (typed.includes(".") || !allApps.length)) return typed;
  return ($("appSelect").value || typed || "").trim();
}

async function rememberPackage(pkg) {
  const name = (pkg || "").trim();
  if (!name || !name.includes(".")) return;
  const app = allApps.find((a) => a.package === name);
  try {
    const res = await (await fetch("/api/recent", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ package: name, label: (app && app.label) || name }),
    })).json();
    recentPkgs = res.recent || recentPkgs;
    await loadRecent();
  } catch (e) {
    /* ignore */
  }
}

async function loadProfile() {
  const pkg = selectedPackage();
  if (!pkg) return;
  const res = await (await fetch("/api/profile/" + encodeURIComponent(pkg))).json();
  profile = res.profile;
  renderFeatures();
  await loadBugs();
  rememberPackage(pkg);
}

function renderFeatures() {
  const box = $("features");
  box.innerHTML = "";
  (profile.features || []).forEach((feat, fi) => {
    const wrap = document.createElement("div");
    wrap.className = "feature";
    wrap.innerHTML = `<div class="feature-head">
      <input type="text" value="${escapeAttr(feat.name || "")}" data-feat="${fi}" class="feat-name" placeholder="功能名称，如：打开图片" />
      <button type="button" class="ghost" data-add-step="${fi}">加步骤</button>
      <button type="button" class="ghost" data-del-feat="${fi}">删除功能</button>
    </div>`;
    (feat.steps || []).forEach((step, si) => {
      wrap.appendChild(stepRow(fi, si, step));
    });
    box.appendChild(wrap);
  });
  box.querySelectorAll(".feat-name").forEach((el) => {
    el.addEventListener("input", () => { profile.features[+el.dataset.feat].name = el.value; });
  });
  box.querySelectorAll("[data-add-step]").forEach((el) => {
    el.addEventListener("click", () => {
      const fi = +el.dataset.addStep;
      profile.features[fi].steps = profile.features[fi].steps || [];
      profile.features[fi].steps.push({ op: "click_text", value: "" });
      renderFeatures();
    });
  });
  box.querySelectorAll("[data-del-feat]").forEach((el) => {
    el.addEventListener("click", () => {
      profile.features.splice(+el.dataset.delFeat, 1);
      renderFeatures();
    });
  });
}

function stepRow(fi, si, step) {
  const row = document.createElement("div");
  row.className = "step";
  const sel = document.createElement("select");
  STEP_TYPES.forEach((t) => {
    const o = document.createElement("option");
    o.value = t.op;
    o.textContent = t.label;
    if (t.op === step.op) o.selected = true;
    sel.appendChild(o);
  });
  const val = document.createElement("input");
  val.type = "text";
  val.value = valueToInput(step.value);
  val.placeholder = (STEP_TYPES.find((t) => t.op === step.op) || {}).hint || "";
  const del = document.createElement("button");
  del.type = "button";
  del.className = "ghost";
  del.textContent = "删";
  sel.addEventListener("change", () => {
    profile.features[fi].steps[si].op = sel.value;
    val.placeholder = (STEP_TYPES.find((t) => t.op === sel.value) || {}).hint || "";
    $("stepHint").textContent = val.placeholder;
  });
  val.addEventListener("input", () => {
    profile.features[fi].steps[si].value = inputToValue(sel.value, val.value);
  });
  val.addEventListener("focus", () => { $("stepHint").textContent = val.placeholder; });
  del.addEventListener("click", () => {
    profile.features[fi].steps.splice(si, 1);
    renderFeatures();
  });
  row.append(sel, val, del);
  return row;
}

function valueToInput(v) {
  if (v && typeof v === "object") {
    if (v.id && v.text) return `${v.id} = ${v.text}`;
    return JSON.stringify(v);
  }
  if (v === true || v == null) return "";
  return String(v);
}

function inputToValue(op, raw) {
  const s = raw.trim();
  if (op === "type" && s.includes("=")) {
    const [id, ...rest] = s.split("=");
    return { id: id.trim(), text: rest.join("=").trim() };
  }
  if (op === "back" || op === "wait") return s === "" ? 1 : Number(s);
  return s;
}

function escapeAttr(s) {
  return String(s).replace(/"/g, "&quot;");
}

$("btnAddFeature").addEventListener("click", () => {
  profile.features = profile.features || [];
  profile.features.push({ name: "新功能", steps: [{ op: "click_text", value: "" }] });
  renderFeatures();
});

$("btnSave").addEventListener("click", async () => {
  const pkg = selectedPackage();
  if (!pkg) return;
  profile.package = pkg;
  const res = await (await fetch("/api/profile/" + encodeURIComponent(pkg), {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(profile),
  })).json();
  profile = res.profile;
  renderFeatures();
  appendLog("清单已保存");
});

$("appSelect").addEventListener("change", () => {
  if ($("appSelect").value) $("pkgInput").value = $("appSelect").value;
  loadProfile();
});
$("pkgInput").addEventListener("input", () => fillAppSelect($("pkgInput").value.trim()));
$("pkgInput").addEventListener("change", loadProfile);
$("pkgInput").addEventListener("keydown", (ev) => {
  if (ev.key === "Enter") {
    ev.preventDefault();
    loadProfile();
  }
});
$("btnRefresh").addEventListener("click", refreshDevice);

$("btnStart").addEventListener("click", async () => {
  const pkg = selectedPackage();
  if (!pkg) {
    appendLog("请输入包名或从列表选择 App");
    return;
  }
  $("pkgInput").value = pkg;
  const body = {
    package: pkg,
    mode: mode(),
    run_checklist: $("runChecklist").value === "1",
    max_minutes: durationMinutes(),
    monkey_count: Number($("monkeyCount").value || 1000),
    throttle_ms: Number($("throttle").value || 300),
    burst: Number($("burst").value || 40),
    ignore_crashes: $("ignoreCrashes").value === "1",
    allow_file_ops: $("allowFileOps").value === "1",
    click_ms: Number($("clickSpeed").value || 20),
    list_limit: Number($("listLimit").value || 40),
    profile,
  };
  $("log").textContent = "";
  const res = await fetch("/api/run", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (res.status === 409) {
    appendLog("已有任务在跑");
    return;
  }
  $("btnStart").disabled = true;
  $("btnStop").disabled = false;
  $("runState").textContent = "运行中";
  startPoll();
  rememberPackage(pkg);
});

$("btnStop").addEventListener("click", async () => {
  await fetch("/api/stop", { method: "POST" });
});

function startPoll() {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = setInterval(tickStatus, 1000);
  tickStatus();
}

async function tickStatus() {
  const s = await (await fetch("/api/status")).json();
  const label = ({ running: "运行中", done: "完成", stopped: "已停止", error: "出错", idle: "待命" })[s.status] || s.status;
  $("runState").textContent = s.status === "running" && s.remain_text ? label + " · " + s.remain_text : label;
  renderLogs(s.logs || []);
  const running = s.status === "running";
  $("btnStart").disabled = running;
  $("btnStop").disabled = !running;
  if (!running) {
    clearInterval(pollTimer);
    pollTimer = null;
    await loadBugs();
    await loadRecent();
  } else if (Date.now() - lastBugsAt > 8000) {
    lastBugsAt = Date.now();
    loadBugs();
  }
}

function renderLogs(logs) {
  const pre = $("log");
  pre.textContent = logs.map((x) => `[${x.t}] ${x.m}`).join("\n");
  pre.scrollTop = pre.scrollHeight;
}

function appendLog(m) {
  const pre = $("log");
  pre.textContent += (pre.textContent ? "\n" : "") + m;
}

async function loadBugs() {
  const pkg = selectedPackage();
  if (!pkg) return;
  const res = await (await fetch("/api/report/" + encodeURIComponent(pkg))).json();
  const box = $("bugs");
  const issues = (res.bugs && res.bugs.issues) || [];
  if (!issues.length) {
    box.innerHTML = res.latest ? "<pre>" + escapeHtml(res.latest.slice(0, 2000)) + "</pre>" : "还没有记录。跑完测试后会按崩溃 / ANR / 界面异常归类。";
    return;
  }
  const groups = {};
  for (const issue of issues) {
    (groups[issue.kind] = groups[issue.kind] || []).push(issue);
  }
  box.innerHTML = Object.keys(KIND_TITLE).map((k) => {
    const items = groups[k] || [];
    const body = items.length
      ? items.map((it) => issueCard(pkg, it)).join("")
      : "<div class='meta'>（无）</div>";
    return `<h3>${KIND_TITLE[k]}</h3>${body}`;
  }).join("");
  box.querySelectorAll(".item-title").forEach((el) => {
    el.addEventListener("click", () => el.parentElement.classList.toggle("open"));
  });
}

function issueCard(pkg, it) {
  const stack = it.stack || it.detail || "";
  const files = (it.files || []).map((f) => {
    const rel = f.path || f.name;
    const href = "/api/report-file/" + encodeURIComponent(pkg) + "/" + rel.split("/").map(encodeURIComponent).join("/");
    return `<a href="${href}" target="_blank">${escapeHtml(f.name || rel)}</a>`;
  }).join("");
  const shot = it.screenshot
    ? `<a href="/api/report-file/${encodeURIComponent(pkg)}/${it.screenshot.split("/").map(encodeURIComponent).join("/")}" target="_blank">截图</a>`
    : "";
  return `<div class="item">
    <div class="item-title">${escapeHtml(it.title)}</div>
    <div class="meta">×${it.count || 1} · ${escapeHtml(it.source || "")} · ${escapeHtml(it.last || it.time || "")}${stack ? " · 点标题预览日志" : ""}</div>
    ${stack ? `<pre class="stack">${escapeHtml(stack.slice(0, 8000))}</pre>` : ""}
    <div class="files">${shot}${files}</div>
  </div>`;
}

function escapeHtml(s) {
  return String(s).replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
}

syncModeParams();
refreshDevice();
startPoll();
