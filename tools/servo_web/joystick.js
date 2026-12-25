"use strict";

function readJoystickSettings() {
  const mode = document.getElementById("drive-mode").value;
  if (!mode) return null;
  const settings = {mode};
  if (mode === "race") {
    const race_factor = document.getElementById("race-factor").valueAsNumber;
    if (!(race_factor >= 0.5 && race_factor <= 3)) return null;
    settings.race_factor = race_factor;
  } else {
    const speed = Number(document.getElementById("drive-speed").value);
    if (!(speed >= 0.5 && speed <= 1.5)) return null;
    settings.speed = speed;
  }
  if (document.getElementById("drive-engine").value === "chica") {
    settings.engine = "chica";
    settings.gait = document.getElementById("chica-gait").value;
    settings.style = Number(document.getElementById("chica-style").value);
    settings.crab = document.getElementById("chica-crab").checked;
  }
  return settings;
}

function createJoystick(onChange, onError, onRelease) {
  const pad = document.getElementById("drive-pad");
  const thumb = document.getElementById("drive-thumb");
  const turns = [document.getElementById("turn-left"), document.getElementById("turn-right")];
  const arrows = new Map([
    ["ArrowUp", [0, 1]], ["ArrowDown", [0, -1]],
    ["ArrowLeft", [-1, 0]], ["ArrowRight", [1, 0]],
  ]);
  const keys = new Set();
  const sendInterval = 90;
  const requestTimeout = 340;
  const inputTimeout = 900;
  let enabled = false;
  let held = null;
  const acceptsInput = () => enabled || window.servoProgramJoystick?.active();

  function draw({ x = 0, y = 0, turn = 0 } = {}) {
    window.servoProgramJoystick?.input({x, y, turn});
    const radius = pad.getBoundingClientRect().width * 0.34;
    thumb.style.setProperty("--drive-x", `${x * radius}px`);
    thumb.style.setProperty("--drive-y", `${-y * radius}px`);
    turns[0].setAttribute("aria-pressed", String(turn > 0));
    turns[1].setAttribute("aria-pressed", String(turn < 0));
  }

  async function post(path, data, {keepalive = false, timeout = 2500} = {}) {
    const response = await fetch(`/api/${path}`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data), keepalive, signal:keepalive ? undefined : AbortSignal.timeout(timeout),
    });
    const result = await response.json();
    if (!response.ok) {
      const error = new Error(result.error || "无法发送遥控指令。");
      error.status = response.status;
      throw error;
    }
    return result;
  }

  function stopSession(session) {
    post("drive", {token:session.token, stop:true}, {keepalive:true}).catch(() => {
      // The server also expires the lease when control updates stop.
    }).finally(onRelease);
  }

  function release() {
    if (!held) return;
    const session = held;
    held = null;
    keys.clear();
    clearInterval(session.timer);
    draw();
    if (session.token) stopSession(session);
    onChange();
  }

  async function transmit(session) {
    if (held !== session || session.sending || !session.token) return;
    session.sending = true;
    try {
      await post("drive", {...session.axes, token:session.token, sample:++session.sample}, {timeout:requestTimeout});
      session.lastReply = performance.now();
    } catch (error) {
      if (held !== session) return;
      // One slow or lost response does not cancel a gesture that is still held.
      if (!error.status && performance.now() - session.lastReply < inputTimeout) return;
      release();
      onError(error.status ? error.message : "遥控连接超时，请重新按住摇杆。");
    } finally {
      session.sending = false;
    }
  }

  async function engage(source, axes) {
    if (!acceptsInput() || held) return;
    if (window.servoProgramJoystick?.active()) {
      held = {source, axes, timer:null};
      draw(axes);
      onChange();
      return;
    }
    const settings = readJoystickSettings();
    if (!settings) {
      onError("请检查虚拟摇杆的行进设置。");
      return;
    }
    const session = {source, axes, token:null, timer:null, sending:false, lastReply:0, sample:0};
    held = session;
    draw(axes);
    onChange();
    try {
      const { token } = await post("drive-start", settings);
      session.token = token;
      if (held !== session) {
        stopSession(session);
        return;
      }
      session.lastReply = performance.now();
      session.timer = setInterval(() => transmit(session), sendInterval);
      await transmit(session);
    } catch (error) {
      if (held === session) {
        release();
        onError(error.message);
        onRelease();
      }
    }
  }

  function pointerAxes(event) {
    const rect = pad.getBoundingClientRect();
    const radius = rect.width * 0.34;
    const x = (event.clientX - rect.left - rect.width / 2) / radius;
    const y = (rect.top + rect.height / 2 - event.clientY) / radius;
    const length = Math.max(1, Math.hypot(x, y));
    return { x: x / length, y: y / length, turn: 0 };
  }

  function capturePointer(element, getAxes) {
    element.addEventListener("pointerdown", (event) => {
      if (!acceptsInput() || held || event.button !== 0) return;
      event.preventDefault();
      element.focus({ preventScroll: true });
      element.setPointerCapture(event.pointerId);
      engage(event.pointerId, getAxes(event));
    });
    for (const eventName of ["pointerup", "pointercancel", "lostpointercapture"]) {
      element.addEventListener(eventName, (event) => {
        if (held?.source === event.pointerId) release();
      });
    }
  }

  capturePointer(pad, pointerAxes);
  pad.addEventListener("pointermove", (event) => {
    if (held?.source !== event.pointerId) return;
    held.axes = pointerAxes(event);
    draw(held.axes);
  });

  function keyAxes() {
    let x = 0;
    let y = 0;
    for (const key of keys) {
      const [dx, dy] = arrows.get(key);
      x += dx;
      y += dy;
    }
    const length = Math.max(1, Math.hypot(x, y));
    return { x: x / length, y: y / length, turn: 0 };
  }

  pad.addEventListener("keydown", (event) => {
    if (!acceptsInput() || !arrows.has(event.key) || (held && held.source !== pad)) return;
    event.preventDefault();
    keys.add(event.key);
    if (!held) engage(pad, keyAxes());
    else {
      held.axes = keyAxes();
      draw(held.axes);
    }
  });
  pad.addEventListener("keyup", (event) => {
    if (held?.source !== pad || !keys.delete(event.key)) return;
    event.preventDefault();
    if (!keys.size) release();
    else {
      held.axes = keyAxes();
      draw(held.axes);
    }
  });
  pad.addEventListener("blur", () => {
    if (held?.source === pad) release();
  });

  for (const [index, button] of turns.entries()) {
    const axes = { x: 0, y: 0, turn: index === 0 ? 1 : -1 };
    capturePointer(button, () => axes);
    button.addEventListener("keydown", (event) => {
      if (event.key !== " " && event.key !== "Enter") return;
      event.preventDefault();
      if (!event.repeat) engage(button, axes);
    });
    button.addEventListener("keyup", (event) => {
      if (held?.source === button && (event.key === " " || event.key === "Enter")) release();
    });
    button.addEventListener("blur", () => {
      if (held?.source === button) release();
    });
  }

  window.addEventListener("blur", release);
  window.addEventListener("pagehide", release);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) release();
  });

  return {
    active: () => !!held,
    release,
    enable(ready) {
      enabled = ready;
      ready = acceptsInput();
      pad.tabIndex = ready ? 0 : -1;
      pad.setAttribute("aria-disabled", String(!ready));
      for (const button of turns) button.disabled = !ready;
      if (!ready) release();
    },
  };
}
