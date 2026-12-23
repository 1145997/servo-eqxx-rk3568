"use strict";

(() => {
  const get = id => document.getElementById(id);
  const labels = {
    target_enter: "目标出现", target_lost: "目标丢失", Open_Palm: "张开手掌", Closed_Fist: "握拳",
    Victory: "胜利手势", Thumb_Up: "竖拇指", Thumb_Down: "拇指向下", Pointing_Up: "食指向上", ILoveYou: "我爱你手势",
    any: "任意", target: "有目标", no_target: "无目标", left: "目标在相机原图左侧", center: "目标居中", right: "目标在相机原图右侧",
    log: "记录事件", follow: "开始目标跟随", stop: "停止视觉动作", pose: "执行姿态",
  };
  const strategyNotes = {
    align: "目标在侧边时先转向，目标居中且移远时前进。",
    turn: "原地转向目标，居中后停步，适合先核对左右方向。",
    translate: "保持机头朝向，按目标位置横移，目标移远时也可同时前进。",
  };
  let status, token;
  let preview = true;
  let pending = false;
  let loaded = false;
  let dirty = false;
  let followDirty = false;
  let followStartError = "";
  let streamRefresh = 0;
  let statusRequest = 0;
  let selectedRule = null;
  let draggedRule = null;
  let dropTarget = null;
  const limit = 12;
  const blockType = "application/x-servo-logic-block";
  const fields = {event: "events", condition: "conditions", action: "actions"};
  const initialRule = {event: "Open_Palm", condition: "any", action: "log", cooldown: 2};
  const rules = get("logic-rules");
  const workspace = get("logic-workspace");
  const palette = get("logic-palette");
  const mirror = get("cv-mirror");
  try {
    mirror.checked = localStorage.getItem("servo2040:camera-mirror") !== "off";
  } catch { }
  get("cv-frame").classList.toggle("is-mirrored", mirror.checked);

  function fill(select, values, names = labels) {
    select.replaceChildren(...values.map(value => new Option(names[value] ?? value, value)));
  }

  async function post(path, body = {}) {
    const response = await fetch(`/api/vision/${path}`, {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) {
      const error = new Error(data.error || "请求失败。");
      error.status = response.status;
      throw error;
    }
    return data;
  }

  function message(text) { get("logic-message").textContent = text; }

  function previewStream(camera) {
    const img = get("cv-frame");
    const online = Boolean(camera?.capture);
    get("cv-placeholder").hidden = preview && online;
    get("cv-placeholder").textContent = !status.configured ? "启动服务时传入摄像头参数"
      : preview ? "等待摄像头画面" : "预览已暂停";
    img.hidden = !preview || !online;
    if (img.hidden) img.removeAttribute("src");
    else if (!img.hasAttribute("src")) img.src = `/api/vision/stream`;
    else if (streamRefresh && Date.now() >= streamRefresh) {
      streamRefresh = 0;
      img.removeAttribute("src");
      img.src = "/api/vision/stream";
    }
    get("cv-preview").textContent = preview ? "暂停预览" : "恢复预览";
  }

  function renderFollowSettings() {
    const {follow_settings: saved, follow_active_settings: active, follow_command: command} = status;
    get("follow-settings-form").hidden = !saved;
    if (!saved) return;
    const strategy = get("follow-strategy");
    const handSize = get("follow-hand-size");
    if (!followDirty) {
      strategy.value = saved.strategy;
      handSize.value = saved.hand_size_percent;
    }
    strategy.disabled = handSize.disabled = pending;
    get("follow-strategy-note").textContent = strategyNotes[strategy.value];
    get("follow-settings-save").disabled = pending || !followDirty;
    const sizeReading = get("follow-hand-size-reading");
    sizeReading.hidden = status.camera?.mode !== "hand";
    if (!sizeReading.hidden) {
      const size = status.follow_hand_size_percent;
      const reference = status.follow_hand_reference_percent ?? active?.hand_size_percent ?? saved.hand_size_percent;
      const current = size == null ? "等待手掌" : `当前手掌 ${size}%`;
      sizeReading.textContent = `${current} · 停步参考 ${reference}%`;
    }
    const activeLine = get("follow-settings-active");
    const commandLine = get("follow-command-state");
    activeLine.hidden = commandLine.hidden = !active;
    if (!active) return;
    const activeName = [...strategy.options].find(option => option.value === active.strategy).text;
    const drive = active.drive;
    const mode = [...get("drive-mode").options].find(option => option.value === drive.mode)?.text || drive.mode;
    const speed = drive.race_factor === undefined ? `速度倍率 ${drive.speed}×` : `Race 系数 ${drive.race_factor}`;
    const engine = drive.engine === "chica" ? "Chica 实时步态" : "原有帧步态";
    activeLine.textContent = `本次跟随 · ${activeName} · ${engine} · ${mode} · ${speed}`;
    const axes = [
      [command.x, "右移", "左移"], [command.y, "前进", "后退"], [command.turn, "左转", "右转"],
    ];
    const directions = axes.filter(([value]) => value).map(([value, positive, negative]) =>
      `${value > 0 ? positive : negative} ${Math.round(Math.abs(value) * 100)}%`);
    commandLine.textContent = `当前指令 · ${directions.join(" · ") || "无行进指令"}`;
  }

  function render() {
    const {camera, configured, armed, following, events, follow_status, follow_has_target,
      follow_start_issue, follow_can_capture} = status;
    get("cv-status").textContent = camera?.status ?? "摄像头未配置";
    const backend = get("cv-backend");
    const mode = get("cv-mode");
    backend.disabled = !configured || pending;
    if (camera) {
      backend.value = camera.backend;
      mode.value = camera.mode;
      for (const option of backend.options) option.disabled = Boolean(camera.backends[option.value].unavailable);
      for (const option of mode.options) option.disabled = !camera.backends[camera.backend].modes.includes(option.value);
      const mediaPipeNote = camera.backends.rknn.unavailable ?? "切换后端会停止当前视觉动作，需要重新授权。";
      get("cv-backend-note").textContent = camera.mode === "motion" ? "由 OpenCV 检测移动区域，适合背景稳定的画面。"
        : camera.backend === "rknn" ? "RKNN 运行手部跟踪。人物、物体和手势识别请切换到 MediaPipe。"
        : mediaPipeNote;
    }
    mode.disabled = !configured || pending;
    get("cv-preview").disabled = !configured;
    previewStream(camera);
    const capture = camera?.capture;
    get("cv-capture").textContent = capture
      ? `${capture.width}×${capture.height} · CV ${capture.processed_fps.toFixed(1)} fps` : "—";
    const target = camera?.target;
    const handMode = camera?.mode === "hand";
    const screenX = target && (mirror.checked ? 1 - target.x : target.x);
    const position = screenX < 0.38 ? "画面左侧" : screenX > 0.62 ? "画面右侧" : "画面中间";
    const targetLabels = {hand: "手掌", person: "人物", object: target?.category || "物体", motion: "移动目标"};
    get("cv-target").textContent = target ? `${targetLabels[target.kind]} · ${position}${target.score ? ` · ${Math.round(target.score * 100)}%` : ""}`
      : handMode && camera.hand_count > 1 ? "正在区分多只手" : "无";
    const gesture = camera?.gesture;
    get("cv-gesture").textContent = gesture ? `${labels[gesture.name]} · ${Math.round(gesture.score * 100)}%` : "无";
    const missing = Object.keys(camera?.model_errors ?? {});
    get("cv-models").hidden = !missing.length;
    get("cv-models").textContent = `${missing.map(k => targetLabels[k]).join("、")}识别未就绪`;
    get("cv-models").title = Object.values(camera?.model_errors ?? {}).join("\n");
    get("logic-state").textContent = following ? (follow_has_target ? "正在跟随" : "等待目标")
      : armed ? "视觉动作已授权" : "动作未授权";
    get("logic-arm").textContent = armed ? "解除视觉授权" : "允许视觉动作";
    get("logic-arm").disabled = pending || (!armed && !camera?.active_backend);
    get("logic-distance").disabled = pending || !follow_can_capture;
    get("logic-follow").disabled = pending || !camera?.active_backend || following;
    get("logic-follow-status").textContent = followStartError || (following ? follow_status
      : follow_start_issue || follow_status);
    renderFollowSettings();
    get("logic-stop").disabled = pending || !armed;
    get("logic-empty").hidden = Boolean(rules.childElementCount);
    get("logic-example").disabled = pending || rules.childElementCount > limit - 2;
    for (const control of palette.querySelectorAll("select, button")) {
      control.disabled = pending || (control.id === "logic-add" && rules.childElementCount >= limit);
    }
    for (const row of rules.children) {
      for (const control of row.querySelectorAll("input, select, button")) control.disabled = pending;
      row.querySelector('[data-move="up"]').disabled = pending || !row.previousElementSibling;
      row.querySelector('[data-move="down"]').disabled = pending || !row.nextElementSibling;
    }
    get("logic-save").disabled = pending || !dirty;
    get("logic-event").disabled = pending;
    get("logic-simulate").disabled = pending;
    get("logic-log").replaceChildren(...events.slice(0, 10).map(entry => {
      const item = document.createElement("li");
      item.textContent = `${entry.time} · ${labels[entry.event] ?? entry.event} · ${entry.message}`;
      return item;
    }));
  }

  function selectRule(row) {
    selectedRule?.classList.remove("is-selected");
    selectedRule = row;
    selectedRule?.classList.add("is-selected");
  }

  function ruleEdited(row) {
    selectRule(row);
    dirty = true;
    message("");
    render();
  }

  function addRule(data) {
    const row = document.createElement("article");
    row.className = "script-stack";
    row.setAttribute("role", "listitem");
    row.innerHTML = `
      <label class="script-block event-block">当 <select name="event" aria-label="触发事件"></select> 时</label>
      <label class="script-block condition-block">如果 <select name="condition" aria-label="执行条件"></select></label>
      <div class="script-block action-block">执行 <select name="action" aria-label="动作"></select>
        <select name="pose" aria-label="姿态"></select></div>
      <label class="script-block timing-block">冷却 <input name="cooldown" type="number" min="0.5" max="60" step="0.5" required> 秒</label>
      <div class="script-tools">
        <button type="button" class="script-grip" draggable="true" title="拖动整组积木">拖动</button>
        <button type="button" data-move="up">上移</button>
        <button type="button" data-move="down">下移</button>
        <button type="button" data-remove>删除</button>
      </div>`;
    for (const [field, options] of Object.entries(fields)) {
      const cell = row.querySelector(`[name="${field}"]`);
      fill(cell, status.options[options]);
      cell.value = data[field];
    }
    const pose = row.querySelector('[name="pose"]');
    const action = row.querySelector('[name="action"]');
    fill(pose, Object.keys(status.poses), status.poses);
    if (data.pose) pose.value = data.pose;
    function updatePose() { pose.hidden = action.value !== "pose"; }
    action.addEventListener("input", updatePose);
    updatePose();
    row.querySelector('[name="cooldown"]').value = data.cooldown;
    rules.append(row);
    return row;
  }

  function insertBlock(field, value, row = null) {
    if (pending || !Object.hasOwn(fields, field) || !status.options[fields[field]].includes(value)) return;
    if (!row) {
      if (rules.childElementCount >= limit) return message(`最多保存 ${limit} 条规则。`);
      row = addRule({...initialRule, [field]: value});
    } else {
      const control = row.querySelector(`[name="${field}"]`);
      control.value = value;
      control.dispatchEvent(new Event("input", {bubbles: true}));
      return;
    }
    ruleEdited(row);
  }

  async function update() {
    const request = ++statusRequest;
    try {
      const response = await fetch("/api/vision", {cache: "no-store", signal: AbortSignal.timeout(3000)});
      if (!response.ok) throw new Error("视觉服务不可用。");
      const data = await response.json();
      if (request !== statusRequest) return;
      status = data;
      if (!loaded) {
        loaded = true;
        fill(get("logic-event"), status.options.events);
        for (const [field, options] of Object.entries(fields)) fill(get(`palette-${field}`), status.options[options]);
        for (const rule of status.rules) addRule(rule);
        selectRule(rules.firstElementChild);
      }
      if (!status.armed && !pending) token = undefined;
      render();
    } catch {
      if (request === statusRequest) get("cv-status").textContent = "视觉服务未连接";
    }
  }

  async function act(path, payload, onSuccess, feedback = message) {
    if (pending) return;
    pending = true;
    statusRequest += 1;
    render();
    try {
      const result = await post(path, payload);
      feedback(onSuccess?.(result) ?? "");
    } catch (error) {
      feedback(error.message);
    } finally {
      pending = false;
      await update();
    }
  }

  get("cv-frame").addEventListener("error", () => {streamRefresh = Date.now() + 1200;});
  const cvFeedback = text => {
    get("cv-message").textContent = text;
    get("cv-message").hidden = !text;
  };
  get("cv-backend").addEventListener("change", event => {
    followStartError = "";
    act("backend", {backend: event.target.value}, null, cvFeedback);
  });
  get("cv-mode").addEventListener("change", event => {
    followStartError = "";
    act("mode", {mode: event.target.value}, null, cvFeedback);
  });
  get("cv-preview").addEventListener("click", () => {preview = !preview; render();});
  mirror.addEventListener("change", () => {
    get("cv-frame").classList.toggle("is-mirrored", mirror.checked);
    try { localStorage.setItem("servo2040:camera-mirror", mirror.checked ? "on" : "off"); } catch { }
    if (status) render();
  });
  const followFeedback = text => { get("follow-settings-message").textContent = text; };
  get("follow-settings-form").addEventListener("input", () => {
    followDirty = true;
    followFeedback("");
    renderFollowSettings();
  });
  get("follow-settings-form").addEventListener("submit", event => {
    event.preventDefault();
    const settings = {
      strategy: get("follow-strategy").value,
      hand_size_percent: get("follow-hand-size").valueAsNumber,
    };
    act("follow-settings", {settings}, result => {
      status.follow_settings = result.follow_settings;
      followDirty = false;
      return "已保存，下次跟随生效。";
    }, followFeedback);
  });
  palette.addEventListener("click", event => {
    const field = event.target.dataset.blockField;
    if (field) insertBlock(field, get(`palette-${field}`).value, field === "event" ? null : selectedRule);
  });
  palette.addEventListener("dragstart", event => {
    const field = event.target.dataset.blockField;
    if (!field || event.target.disabled || pending) return event.preventDefault();
    event.dataTransfer.setData(blockType, JSON.stringify({field, value: get(`palette-${field}`).value}));
    event.dataTransfer.effectAllowed = "copy";
  });
  get("logic-example").addEventListener("click", () => {
    addRule({event: "Victory", condition: "target", action: "follow", cooldown: 3});
    ruleEdited(addRule({event: "Closed_Fist", condition: "any", action: "stop", cooldown: 2}));
  });
  rules.addEventListener("input", event => ruleEdited(event.target.closest(".script-stack")));
  rules.addEventListener("focusin", event => selectRule(event.target.closest(".script-stack")));
  rules.addEventListener("click", event => {
    if (pending) return;
    const row = event.target.closest(".script-stack");
    if (!row) return;
    if (event.target.hasAttribute("data-remove")) {
      const next = row.nextElementSibling || row.previousElementSibling;
      row.remove();
      ruleEdited(next);
    } else if (event.target.dataset.move === "up" && row.previousElementSibling) {
      row.previousElementSibling.before(row);
      ruleEdited(row);
    } else if (event.target.dataset.move === "down" && row.nextElementSibling) {
      row.nextElementSibling.after(row);
      ruleEdited(row);
    } else {
      selectRule(row);
    }
  });
  rules.addEventListener("dragstart", event => {
    if (pending || !event.target.matches(".script-grip")) return event.preventDefault();
    draggedRule = event.target.closest(".script-stack");
    event.dataTransfer.setData("text/plain", "servo-logic-rule");
    event.dataTransfer.effectAllowed = "move";
  });
  function markDrop(target) {
    dropTarget?.classList.remove("is-drop-target");
    dropTarget = target;
    dropTarget?.classList.add("is-drop-target");
  }
  workspace.addEventListener("dragover", event => {
    if (pending || !(draggedRule || event.dataTransfer.types.includes(blockType))) return;
    event.preventDefault();
    markDrop(event.target.closest(".script-stack") || workspace);
    event.dataTransfer.dropEffect = draggedRule ? "move" : "copy";
  });
  workspace.addEventListener("dragleave", event => {
    if (!workspace.contains(event.relatedTarget)) markDrop(null);
  });
  workspace.addEventListener("drop", event => {
    if (pending || !(draggedRule || event.dataTransfer.types.includes(blockType))) return;
    event.preventDefault();
    markDrop(null);
    const row = event.target.closest(".script-stack");
    if (draggedRule) {
      if (!row) rules.append(draggedRule);
      else if (row !== draggedRule) {
        const bounds = row.getBoundingClientRect();
        if (event.clientY < bounds.top + bounds.height / 2) row.before(draggedRule);
        else row.after(draggedRule);
      }
      ruleEdited(draggedRule);
      draggedRule = null;
    } else {
      let block;
      try { block = JSON.parse(event.dataTransfer.getData(blockType)); } catch { return; }
      if (block) insertBlock(block.field, block.value, row);
    }
  });
  get("logic-form").addEventListener("dragend", () => {
    draggedRule = null;
    markDrop(null);
  });
  get("logic-form").addEventListener("submit", event => {
    event.preventDefault();
    const program = [...rules.children].map(row => {
      const fields = Object.fromEntries([...row.querySelectorAll("select, input")].map(input => [input.name, input.value]));
      fields.cooldown = Number(fields.cooldown);
      return fields;
    });
    act("rules", {rules: program}, () => {
      dirty = false;
      return "规则已保存。";
    });
  });
  get("logic-simulate").addEventListener("click", () => {
    if (dirty) return message("请先保存编辑中的规则。");
    act("simulate", {event: get("logic-event").value});
  });
  get("logic-arm").addEventListener("click", () => status.armed
    ? act("disarm", {}, () => {token = undefined;})
    : act("arm", {drive: readJoystickSettings()}, result => {token = result.token;}));
  get("logic-distance").addEventListener("click", () => act("follow-distance"));
  get("logic-follow").addEventListener("click", () => {
    const drive = readJoystickSettings();
    if (!drive) {
      get("logic-follow-status").textContent = followStartError = "请先检查虚拟摇杆的行进模式和速度设置。";
      return;
    }
    followStartError = "";
    act("follow", {token, drive}, result => {
      token = result.token;
      if (document.hidden) abandon();
    }, text => {followStartError = text;});
  });
  get("logic-stop").addEventListener("click", () => act("stop"));
  function abandon() {
    if (!token) return;
    token = undefined;
    fetch("/api/vision/disarm", {method: "POST", headers: {"Content-Type": "application/json"},
      body: "{}", keepalive: true}).catch(() => {});
  }
  window.addEventListener("pagehide", abandon);
  document.addEventListener("visibilitychange", () => {if (document.hidden) abandon();});
  setInterval(() => {
    if (token && !document.hidden) {
      const current = token;
      post("keepalive", {token: current, drive: readJoystickSettings()}).catch(error => {
        if (error.status === 400 && token === current) token = undefined;
      });
    }
    update();
  }, 900);
  update();
})();
