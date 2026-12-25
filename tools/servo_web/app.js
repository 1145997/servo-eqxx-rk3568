"use strict";

const ui = Object.fromEntries(
  [...document.querySelectorAll("[id]")].map((element) => [element.id, element]),
);
const wifiUrl = new URL("/", location.href);
wifiUrl.port = "8766";
ui["wifi-link"].href = wifiUrl.href;
const rings = [...document.querySelectorAll("[data-ring]")];
const nudges = [...document.querySelectorAll("[data-delta]")];
const quickPulses = [...document.querySelectorAll("[data-quick-pulse]")];
const endpoints = [...document.querySelectorAll("[data-point]")];
const endpointReturns = [...document.querySelectorAll("[data-return-point]")];
const legAngles = [...document.querySelectorAll("[data-leg-angle]")];
const ringSteps = [...document.querySelectorAll("[data-ring-step]")];
const jointButtons = new Map();
const setpoints = new Map();
const verifiedPoints = new Map();
const ringAngles = new Map();
let board = null;
let selected = "L11";
let busy = false;
let polling = false;
let operation = 0;
let verification = null;
let lastLegTest = null;
let midpointBasis = "";
let raceFactorCustomized = false;
const joystick = createJoystick(() => render(), (message) => showMessage(message, true), () => refresh());
try {
  const factor = Number(localStorage.getItem("servo2040:race-factor"));
  if (factor >= 0.5 && factor <= 3) {
    ui["race-factor"].value = String(factor);
    raceFactorCustomized = true;
  }
} catch {
  // The control also works when browser storage is disabled.
}

function showMessage(message, error = false) {
  ui.message.textContent = message;
  ui.message.hidden = !message;
  ui.message.dataset.error = String(error);
}

function updatePorts(ports) {
  const preferred = board.port || ui.port.value;
  if ([...ui.port.options].map((option) => option.value).join() !== ports.join()
      || ui.port.options.length === 0) {
    const options = ports.map((port) => new Option(port, port));
    ui.port.replaceChildren(...(options.length ? options : [new Option("未识别", "")]));
  }
  if (ports.includes(preferred)) ui.port.value = preferred;
}

function updateBodyChoices() {
  const tests = board.body_tests || [];
  const choice = ui["body-choice"];
  if (!choice.options.length) {
    const groups = new Map();
    for (const test of tests) {
      if (!groups.has(test.group)) {
        const group = document.createElement("optgroup");
        group.label = test.group;
        groups.set(test.group, group);
      }
      groups.get(test.group).append(new Option(test.label, test.id));
    }
    choice.replaceChildren(...groups.values());
  }
  return tests.find((test) => test.id === choice.value);
}

function updateDriveMode(moving) {
  const engine = ui["drive-engine"];
  const available = Boolean(board.chica_ready);
  engine.options[1].disabled = !available;
  if (engine.options[1].disabled) engine.value = "legacy";
  engine.disabled = busy || moving || !available;
  const native = engine.value === "chica";
  const modes = (native ? board.chica_modes : board.drive_modes) || [];
  const choice = ui["drive-mode"];
  if (choice.dataset.engine !== engine.value) {
    const previous = choice.value;
    choice.replaceChildren(...modes.map((mode) => new Option(mode.label, mode.id)));
    if (modes.some(mode => mode.id === previous)) choice.value = previous;
    if (!raceFactorCustomized) ui["race-factor"].value = native ? "2" : "1.5";
    choice.dataset.engine = engine.value;
  }
  const selectedMode = modes.find((mode) => mode.id === choice.value);
  choice.disabled = busy || moving || !selectedMode;
  const race = selectedMode?.id === "race";
  ui["drive-speed-settings"].hidden = race;
  ui["race-settings"].hidden = !race;
  ui["drive-speed"].disabled = choice.disabled || race;
  ui["race-factor"].disabled = choice.disabled || !race;
  ui["drive-mode-description"].textContent = selectedMode?.description || "";
  ui["drive-mode-description"].hidden = !selectedMode;
  ui["chica-settings"].hidden = !native;
  if (native) {
    for (const [id, items] of [["chica-gait", board.chica_gaits], ["chica-action", board.chica_actions]]) {
      const select = ui[id];
      if (!select.options.length) select.replaceChildren(...items.map(item => new Option(item.label, item.id)));
      select.disabled = choice.disabled;
    }
    ui["chica-gait"].disabled = choice.disabled || choice.value === "quadruped";
    ui["chica-style"].disabled = ui["chica-crab"].disabled = choice.disabled;
    ui["chica-pose-inputs"].hidden = ui["chica-action"].value !== "pose";
  }
  return selectedMode;
}

function createJointButtons() {
  for (const side of ["L", "R"]) {
    const holder = ui[side === "L" ? "left-joints" : "right-joints"];
    const order = side === "L" ? [3, 2, 1] : [1, 2, 3];
    for (const row of [1, 2, 3]) {
      for (const ring of order) {
        const label = `${side}${row}${ring}`;
        const button = document.createElement("button");
        button.className = "joint";
        button.type = "button";
        const subtitle = document.createElement("span");
        button.append(label, subtitle);
        button.addEventListener("click", () => {
          selected = label;
          render(true);
        });
        holder.append(button);
        jointButtons.set(label, { button, subtitle });
      }
    }
  }
}

function completed(sample) {
  if (!sample) return false;
  const [minimum, maximum] = board.limits;
  const { cal_a, cal_b } = sample;
  return cal_a !== cal_b
    && [cal_a, cal_b].every((pulse) => Number.isInteger(pulse) && pulse >= minimum && pulse <= maximum);
}

function missingLegSamples(leg) {
  return [1, 2, 3].map((ring) => `${leg}${ring}`).filter((name) => !completed(board.samples[name]));
}

function midpoint(name) {
  const sample = board.samples[name];
  return completed(sample) ? Math.floor((sample.cal_a + sample.cal_b) / 2) : null;
}

function renderMidpointEditor(sample, middle, canEdit, canUseCurrent) {
  const field = ui["midpoint-input"];
  const basis = `${selected}:${sample.cal_a}:${sample.cal_b}`;
  if (midpointBasis !== basis) {
    field.value = middle ?? "";
    midpointBasis = basis;
  }
  field.disabled = !canEdit || middle === null;
  ui["use-current-midpoint"].disabled = field.disabled || !canUseCurrent;
  ui["save-midpoint"].disabled = true;
  if (middle === null) {
    ui["midpoint-note"].textContent = "记录 −45° 和 +45° 后可调整中位。";
    return;
  }

  const [minimum, maximum] = board.limits;
  const { cal_a, cal_b } = sample;
  const lower = middle + minimum - Math.min(cal_a, cal_b);
  const upper = middle + maximum - Math.max(cal_a, cal_b);
  field.min = lower;
  field.max = upper;
  const target = field.valueAsNumber;
  const valid = Number.isInteger(target) && target >= lower && target <= upper;
  const offset = target - middle;
  ui["save-midpoint"].disabled = field.disabled || !valid || offset === 0;
  ui["midpoint-note"].textContent = valid && offset !== 0
    ? `保存后，−45° 为 ${cal_a + offset} µs，+45° 为 ${cal_b + offset} µs。`
    : `中位可设为 ${lower}–${upper} µs，两个端点一起偏移。`;
}

function setpoint(name) {
  let saved = setpoints.get(name);
  if (saved === undefined) {
    try {
      saved = Number(localStorage.getItem(`servo2040:setpoint:${name}`));
    } catch {
      return null;
    }
  }
  const [minimum, maximum] = board.limits;
  return Number.isInteger(saved) && saved >= minimum && saved <= maximum ? saved : null;
}

function render(updatePulse = false) {
  if (!board) {
    joystick.enable(false);
    for (const button of [ui.connect, ui.enable, ui.stop, ui["self-test"], ui["body-choice"], ui["body-test"],
      ui["drive-mode"], ui["drive-speed"], ui["race-factor"], ui["set-pulse"],
      ui["ring-angle"], ui["ring-apply"], ui["ring-center"], ...ringSteps,
      ui.verify, ui["verify-leg"],
      ui["return-setpoint"], ui["return-midpoint"], ui["midpoint-input"], ui["use-current-midpoint"],
      ui["save-midpoint"], ui.clear, ...nudges, ...quickPulses, ...endpoints, ...endpointReturns,
      ...legAngles]) {
      button.disabled = true;
    }
    return;
  }
  if (!jointButtons.size) createJointButtons();
  updatePorts(board.ports);
  const joint = board.joints[selected];
  const pulse = board.pulses[joint.channel - 1];
  const sample = board.samples[selected] || {};
  const count = Object.values(board.samples).filter(completed).length;
  const driving = !!board.drive_running || joystick.active();
  const programOwned = Boolean(window.servoProgramJoystick?.owned());
  const moving = programOwned || !!verification || !!board.body_running || driving;
  const [minimum, maximum] = board.limits;
  const saved = setpoint(selected);
  const middle = midpoint(selected);

  ui.port.disabled = busy || !!board.port;
  ui.connect.textContent = board.port ? "断开" : "连接";
  ui.connect.disabled = busy || (moving && !(programOwned && board.port)) || (!board.port && !ui.port.value);
  ui.enable.disabled = busy || programOwned || !board.port || board.enabled || board.self_test;
  ui["self-test"].disabled = busy || moving || !board.port || !board.supports_self_test;
  ui["self-test"].textContent = board.self_test ? "退出自检" : "启动自检";
  ui["self-test"].title = board.self_test
    ? "停止板端循环，回到手动待机"
    : "按 1–18 号逐路循环 1000–2000 µs";
  ui.stop.disabled = !board.port || (verification ? verification.controller.signal.aborted : busy);
  ui.status.dataset.enabled = String(board.enabled || !!board.self_test);
  if (!board.port) ui.status.textContent = "串口未连接";
  else if (programOwned) ui.status.textContent = "Blockly 程序控制中";
  else if (board.self_test) ui.status.textContent = "板端自检中";
  else ui.status.textContent = board.enabled ? "PWM 已启用" : "PWM 已停止";

  ui.selected.textContent = selected;
  ui.channel.textContent = `板上 ${joint.channel} 号口`;
  ui.pulse.min = String(minimum);
  ui.pulse.max = String(maximum);
  ui.limits.textContent = `${minimum}–${maximum} µs`;
  ui.progress.textContent = `${count} / 18 已校准`;
  ui.export.setAttribute("aria-disabled", String(count === 0));
  for (const ring of rings) {
    ring.setAttribute("aria-pressed", String(Number(ring.dataset.ring) === joint.ring));
    ring.disabled = moving;
  }
  for (const [label, { button, subtitle }] of jointButtons) {
    const entry = board.joints[label];
    const done = completed(board.samples[label]);
    button.setAttribute("aria-pressed", String(label === selected));
    button.dataset.activeRing = String(entry.ring === joint.ring);
    button.dataset.complete = String(done);
    button.disabled = moving;
    subtitle.textContent = `${String(entry.channel).padStart(2, "0")} 号${done ? " ✓" : ""}`;
  }
  if (updatePulse || document.activeElement !== ui.pulse) {
    ui.pulse.value = board.self_test ? "" : (pulse || "");
  }
  ui["cal-a"].textContent = sample.cal_a === undefined ? "待记录" : `${sample.cal_a} µs`;
  ui["cal-b"].textContent = sample.cal_b === undefined ? "待记录" : `${sample.cal_b} µs`;
  ui["return-setpoint"].textContent = saved === null ? "回到设定" : `回到设定 · ${saved} µs`;
  ui["return-setpoint"].title = saved === null ? "先输入脉宽并点击设定" : `返回本路上次设定的 ${saved} µs`;
  ui["return-midpoint"].textContent = middle === null ? "回到校准中位" : `回中 · ${middle} µs`;
  ui["return-midpoint"].title = middle === null ? "先记录两个校准点" : `返回本路已保存的中位 ${middle} µs`;

  const manualReady = !!board.port && board.enabled && !board.self_test;
  const canMove = manualReady && !busy && !moving;
  const ring = Number(ui["ring-pose"].value);
  const missingRing = Object.entries(board.joints)
    .filter(([name, entry]) => entry.ring === ring && !completed(board.samples[name]))
    .map(([name]) => name);
  ui["ring-pose"].disabled = busy || moving;
  ui["ring-angle"].disabled = busy || moving;
  const ringReady = canMove && !missingRing.length;
  ui["ring-apply"].disabled = !ringReady || !ui["ring-angle"].validity.valid;
  ui["ring-center"].disabled = !ringReady;
  for (const button of ringSteps) button.disabled = ui["ring-apply"].disabled;
  ui["ring-pose-status"].textContent = missingRing.length ? `待校准 ${missingRing.join("、")}`
    : manualReady ? "六条腿的同一圈按各自校准方向联动。" : "连接 Servo 2040 并启用手动 PWM。";
  renderMidpointEditor(sample, middle, !busy && !moving, canMove && Number.isInteger(pulse));
  const missingBody = Object.keys(board.joints).filter((name) => !completed(board.samples[name]));
  const mode = updateDriveMode(moving);
  const validFactor = mode?.id !== "race" || ui["race-factor"].validity.valid;
  const canDrive = !programOwned && mode && validFactor && manualReady && !missingBody.length && !busy
    && !verification && !board.body_running && (!board.drive_running || joystick.active());
  joystick.enable(!!canDrive);
  ui["chica-action-start"].disabled = !canDrive || moving || ui["drive-engine"].value !== "chica";
  let driveStatus = board.drive_status;
  if (programOwned) driveStatus = window.servoProgramJoystick.active() ? "摇杆输入已交给 Blockly 程序。" : "Blockly 程序正在控制机器人。";
  else if (!mode) driveStatus = "无法读取遥控步态。";
  else if (!validFactor) driveStatus = "请设置 0.5–3.0 的 Race 系数。";
  else if (missingBody.length) driveStatus = `待校准 ${missingBody.join("、")}`;
  else if (!board.port) driveStatus = "请先连接 Servo 2040。";
  else if (board.self_test) driveStatus = "退出板端自检后可遥控。";
  else if (!manualReady) driveStatus = "启用手动 PWM 后可遥控。";
  else if (verification || board.body_running) driveStatus = "当前测试结束后可遥控。";
  else if (joystick.active() && !board.drive_running) driveStatus = "正在开启遥控…";
  ui["drive-status"].textContent = driveStatus || "可以开始遥控。";
  const bodyTest = updateBodyChoices();
  ui["body-choice"].disabled = busy || moving || !bodyTest;
  ui["body-test"].disabled = !canMove || !bodyTest || missingBody.length > 0;
  ui["body-description"].textContent = bodyTest?.description || "";
  ui["body-description"].hidden = !bodyTest;
  let bodyStatus = board.body_status;
  if (!bodyTest) bodyStatus = "无法读取全身测试动作库。";
  else if (missingBody.length) bodyStatus = `待校准 ${missingBody.join("、")}`;
  else if (!bodyStatus && !board.port) bodyStatus = "请先连接 Servo 2040。";
  else if (!bodyStatus && !board.enabled) bodyStatus = "启用 PWM 后可运行动作。";
  ui["body-status"].textContent = bodyStatus || "";
  ui["body-status"].hidden = !bodyStatus;
  for (const control of [ui.pulse, ui["set-pulse"], ...nudges, ...quickPulses, ...endpoints]) {
    control.disabled = !canMove;
  }
  ui["return-setpoint"].disabled = !canMove || saved === null;
  ui["return-midpoint"].disabled = !canMove || middle === null;
  for (const button of endpointReturns) {
    button.disabled = !canMove || !Number.isInteger(sample[button.dataset.returnPoint]);
  }
  ui.clear.disabled = busy || moving || Object.keys(sample).length === 0;
  ui.verify.disabled = !canMove || middle === null;
  const missing = missingLegSamples(joint.leg);
  for (const button of [...legAngles, ui["verify-leg"]]) {
    button.disabled = !canMove || missing.length > 0;
  }
  ui["leg-test-label"].textContent = `${joint.leg} 三关节联动`;
  ui["verify-leg"].title = "三个关节一起到 +45°，再到 −45°，最后回中";
  const checked = verifiedPoints.get(selected);
  const verified = checked && checked.cal_a === sample.cal_a && checked.cal_b === sample.cal_b;
  const messages = [];
  if (verified) messages.push(`${selected} 三点 PWM 回读通过`);
  if (missing.length) messages.push(`待校准 ${missing.join("、")}`);
  if (lastLegTest === joint.leg) messages.push(`${joint.leg} 三关节回读通过`);
  const status = verification?.stage || messages.join(" · ");
  ui["verify-status"].textContent = status;
  ui["verify-status"].hidden = !status;
}

async function refresh() {
  if (busy || polling || verification) return;
  polling = true;
  const lastOperation = operation;
  try {
    const response = await fetch("/api/state");
    if (!response.ok) throw new Error("无法读取本机服务。");
    const next = await response.json();
    if (busy || verification || operation !== lastOperation) return;
    board = next;
    render();
    if (board.notice) showMessage(board.notice, true);
  } catch (error) {
    if (busy || verification || operation !== lastOperation) return;
    board = null;
    render();
    showMessage(error.message, true);
  } finally {
    polling = false;
  }
}

function holdEndpoint(signal) {
  if (signal.aborted) return Promise.resolve();
  return new Promise((resolve) => {
    const finish = () => {
      clearTimeout(timer);
      signal.removeEventListener("abort", finish);
      resolve();
    };
    const timer = setTimeout(finish, 1000);
    signal.addEventListener("abort", finish, { once: true });
  });
}

async function runVerification(sequence) {
  if (busy || verification || !board?.port || !board.enabled) return false;
  const controller = new AbortController();
  const { signal } = controller;
  verification = { controller, stage: "" };
  try {
    for (const { label, path, payload, hold } of sequence) {
      if (signal.aborted) return false;
      verification.stage = label;
      if (!await act(path, payload)) return false;
      if (hold) await holdEndpoint(signal);
    }
    return !signal.aborted;
  } finally {
    if (signal.aborted && board?.port) {
      await act("power", { enabled: false }, "测试已中止，已发送关闭 PWM 指令。");
    }
    verification = null;
    render(true);
  }
}

async function verifySelected() {
  if (busy || verification || !board?.port || !board.enabled) return;
  const joint = selected;
  const middle = midpoint(joint);
  if (middle === null) return;
  const { cal_a, cal_b } = board.samples[joint];
  verifiedPoints.delete(joint);
  const sequence = [
    ["−45°", cal_a, true],
    ["+45°", cal_b, true],
    ["计算中位", middle, false],
  ].map(([label, pulse, hold]) => ({
    label: `${label} · ${pulse} µs`,
    path: "move",
    payload: { joint, pulse },
    hold,
  }));
  if (await runVerification(sequence)) {
    verifiedPoints.set(joint, { cal_a, cal_b });
    render();
  }
}

async function testSelectedLeg() {
  if (busy || verification || !board?.port || !board.enabled) return;
  const leg = board.joints[selected].leg;
  if (missingLegSamples(leg).length) return;
  lastLegTest = null;
  const sequence = [
    ["+45°", 45, true],
    ["−45°", -45, true],
    ["回中", 0, false],
  ].map(([label, angle, hold]) => ({
    label: `${leg} · ${label}`,
    path: "move-leg",
    payload: { leg, angle },
    hold,
  }));
  if (await runVerification(sequence)) {
    lastLegTest = leg;
    render();
  }
}

async function act(path, payload, success) {
  if (busy) return false;
  operation += 1;
  busy = true;
  render();
  showMessage(path === "connect" ? "正在连接串口并停止自动扫动…" : "");
  try {
    const response = await fetch(`/api/${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const result = await response.json();
    if (!response.ok) {
      if (result.state) board = result.state;
      throw new Error(result.error);
    }
    board = result;
    if (["record", "clear", "midpoint"].includes(path) && payload.joint.slice(0, 2) === lastLegTest) {
      lastLegTest = null;
    }
    if (success) showMessage(success);
    return true;
  } catch (error) {
    showMessage(error.message, true);
    return false;
  } finally {
    busy = false;
    render(true);
  }
}

ui.connect.addEventListener("click", () => {
  if (board.port) act("disconnect", {}, "串口已断开。");
  else act("connect", { port: ui.port.value }, "串口已连接，已发送关闭 PWM 指令。");
});
ui.enable.addEventListener("click", () => act("power", { enabled: true }));
ui["self-test"].addEventListener("click", () => {
  const enabled = !board.self_test;
  return act("self-test", { enabled }, enabled ? "已启动 18 路板端循环自检。" : "已回到手动待机。");
});
ui["body-choice"].addEventListener("change", () => render());
ui["body-test"].addEventListener("click", () => act("body-test", { test: ui["body-choice"].value }));
ui["drive-mode"].addEventListener("change", () => render());
ui["drive-engine"].addEventListener("change", () => render());
ui["drive-speed"].addEventListener("change", () => render());
ui["race-factor"].addEventListener("input", () => render());
ui["race-factor"].addEventListener("change", () => {
  if (!ui["race-factor"].validity.valid) return;
  raceFactorCustomized = true;
  try { localStorage.setItem("servo2040:race-factor", ui["race-factor"].value); } catch { }
});
ui["chica-action"].addEventListener("change", () => render());
ui["chica-action-form"].addEventListener("submit", event => {
  event.preventDefault();
  const settings = readJoystickSettings();
  if (settings?.engine !== "chica") return;
  const action = ui["chica-action"].value;
  const fields = ui["chica-pose-inputs"].querySelectorAll("input");
  const pose = action === "pose" ? Object.fromEntries([...fields].map(input => [input.name, input.valueAsNumber])) : {};
  act("chica-action", {...settings, action, pose});
});
async function applyRingPose(angle) {
  const ring = Number(ui["ring-pose"].value);
  const signedAngle = angle > 0 ? `+${angle}` : String(angle);
  if (await act("move-ring", { ring, angle }, `第 ${ring} 圈 · ${signedAngle}° · 六关节回读通过`)) {
    ringAngles.set(ring, angle);
    if (Number(ui["ring-pose"].value) === ring) ui["ring-angle"].value = String(angle);
    render();
  }
}
ui["ring-pose"].addEventListener("change", () => {
  ui["ring-angle"].value = String(ringAngles.get(Number(ui["ring-pose"].value)) ?? 0);
  render();
});
ui["ring-angle"].addEventListener("input", () => render());
ui["ring-pose-form"].addEventListener("submit", (event) => {
  event.preventDefault();
  if (!ui["ring-apply"].disabled) applyRingPose(ui["ring-angle"].valueAsNumber);
});
ui["ring-center"].addEventListener("click", () => applyRingPose(0));
for (const button of ringSteps) {
  button.addEventListener("click", () => {
    const angle = ui["ring-angle"].valueAsNumber + Number(button.dataset.ringStep);
    applyRingPose(Math.max(-45, Math.min(45, angle)));
  });
}
ui.stop.addEventListener("click", () => {
  joystick.release();
  if (!verification) return act("power", { enabled: false }, "已发送关闭 PWM 指令。");
  verification.stage = "正在停止测试…";
  verification.controller.abort();
  render();
});
ui.verify.addEventListener("click", verifySelected);
ui["verify-leg"].addEventListener("click", testSelectedLeg);
for (const button of legAngles) {
  button.addEventListener("click", () => {
    const leg = board.joints[selected].leg;
    const angle = Number(button.dataset.legAngle);
    return act("move-leg", { leg, angle }, `${leg} · ${button.textContent} · 三关节回读通过`);
  });
}
ui["pulse-form"].addEventListener("submit", async (event) => {
  event.preventDefault();
  const joint = selected;
  const pulse = ui.pulse.valueAsNumber;
  if (await act("move", { joint, pulse })) {
    setpoints.set(joint, pulse);
    try {
      localStorage.setItem(`servo2040:setpoint:${joint}`, String(pulse));
    } catch {
      // The setpoint is still available in this tab.
    }
    render();
  }
});
ui["return-setpoint"].addEventListener("click", () => {
  const pulse = setpoint(selected);
  if (pulse !== null) act("move", { joint: selected, pulse });
});
ui["return-midpoint"].addEventListener("click", () => {
  const pulse = midpoint(selected);
  if (pulse !== null) act("move", { joint: selected, pulse });
});
ui["midpoint-input"].addEventListener("input", () => render());
ui["use-current-midpoint"].addEventListener("click", () => {
  ui["midpoint-input"].value = board.pulses[board.joints[selected].channel - 1];
  render();
});
ui["midpoint-form"].addEventListener("submit", (event) => {
  event.preventDefault();
  if (ui["save-midpoint"].disabled) return;
  const joint = selected;
  const pulse = ui["midpoint-input"].valueAsNumber;
  return act("midpoint", { joint, pulse }, `${joint} 的中位已保存为 ${pulse} µs，两个端点已同步偏移。`);
});
ui.clear.addEventListener("click", () => act("clear", { joint: selected }, `已清除 ${selected} 的校准记录。`));
ui.export.addEventListener("click", (event) => {
  if (ui.export.getAttribute("aria-disabled") === "true") event.preventDefault();
});
for (const button of rings) {
  button.addEventListener("click", () => {
    selected = `L1${button.dataset.ring}`;
    render(true);
  });
}
for (const button of nudges) {
  button.addEventListener("click", () => act("move", { joint: selected, delta: Number(button.dataset.delta) }));
}
for (const button of quickPulses) {
  button.addEventListener("click", () => act("move", { joint: selected, pulse: Number(button.dataset.quickPulse) }));
}
for (const button of endpoints) {
  button.addEventListener("click", () => {
    const point = button.dataset.point;
    act("record", { joint: selected, point }, `已记录 ${selected} 的 ${point === "cal_a" ? "−45°" : "+45°"}。`);
  });
}
for (const button of endpointReturns) {
  button.addEventListener("click", () => {
    const pulse = board?.samples[selected]?.[button.dataset.returnPoint];
    if (Number.isInteger(pulse)) return act("move", { joint: selected, pulse });
  });
}

render();
refresh();
setInterval(refresh, 1000);
