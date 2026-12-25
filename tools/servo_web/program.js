"use strict";

(() => {
  const get = id => document.getElementById("program-" + id);
  const tell = text => { get("status").textContent = text; };
  if (!window.Blockly || !window.servoBlockly) {
    tell("Blockly 组件未加载，请检查部署包中的 blockly 目录。");
    return;
  }
  Blockly.setLocale(Blockly.Msg);
  const {toolbox, compile} = window.servoBlockly;
  const workspace = Blockly.inject(get("workspace"), {toolbox, media:"/blockly/media/", trashcan:true,
    sounds:false, renderer:"zelos", grid:{spacing:24, length:3, colour:"#b0c9c2", snap:false},
    zoom:{controls:true, wheel:true, startScale:0.92, minScale:0.35, maxScale:1.8}});
  new ResizeObserver(() => Blockly.svgResize(workspace)).observe(get("workspace"));
  const zero = {x:0, y:0, turn:0};
  let axes = {...zero};
  let active = null;
  let owner = "manual";
  let launching = false;
  let dirty = false;
  let changes = 0;
  let currentProject = null;
  let libraryBusy = false;
  let listingVersion = 0;
  let paused = false;
  let codeVisible = false;
  const libraryPath = "/api/projects";
  const legacyProject = (() => {
    try { return localStorage.getItem("servo:blockly:project:v1"); } catch { return null; }
  })();
  const MAX_PROJECT_SIZE = 1_000_000;
  const logs = [];
  const heartbeatTimeout = 650;
  const reconnectWindow = 3000;
  const retryableReads = new Set([
    "behavior.status", "motion.running", "motion.settings", "action.running", "action.list",
    "servo.ready", "vision.target", "vision.visible", "vision.gesture", "tracking.running",
    "tracking.status", "joystick.active", "joystick.axes", "sensor.available", "sensor.list", "sensor.read",
  ]);
  const breakpoints = new Set();
  let tickRunning = false;
  let statusTime = 0;

  function log(message, task) {
    logs.push(`${new Date().toLocaleTimeString()}  ${task ? "[" + task + "] " : ""}${message}`);
    if (logs.length > 150) logs.shift();
    const out = get("log");
    out.textContent = logs.join("\n");
    out.scrollTop = out.scrollHeight;
  }

  function controls() {
    get("owner").textContent = owner === "program" ? "程序控制" : "手动控制";
    const unavailable = Boolean(active || launching || libraryBusy);
    for (const id of ["run","debug","mode","new","import"]) get(id).disabled = unavailable;
    get("load").disabled = unavailable || !get("library").value;
    get("save").disabled = get("save-copy").disabled = libraryBusy;
    get("save-copy").hidden = !currentProject || currentProject.example;
    get("stop").disabled = !active;
    get("manual").disabled = owner !== "program";
    get("pause").disabled = !active;
    get("pause").textContent = paused ? "继续" : "暂停";
    get("step").disabled = !(active && paused);
  }

  function showCode() {
    get("workspace").hidden = codeVisible;
    get("code").hidden = !codeVisible;
    get("block-view").setAttribute("aria-pressed", String(!codeVisible));
    get("code-view").setAttribute("aria-pressed", String(codeVisible));
    if (codeVisible) {
      try { get("code").value = currentCode(); } catch (error) { get("code").value = error.message; }
    } else Blockly.svgResize(workspace);
  }

  workspace.addChangeListener(event => {
    if (event.isUiEvent || event.type === Blockly.Events.FINISHED_LOADING) return;
    dirty = true;
    changes += 1;
    if (codeVisible) showCode();
  });
  get("name").addEventListener("input", () => {
    dirty = true;
    changes += 1;
  });

  function initial() {
    Blockly.Events.disable();
    try {
      const root = workspace.newBlock("robot_start");
      root.initSvg();
      root.render();
      root.moveBy(48, 42);
    } finally {
      Blockly.Events.enable();
    }
    workspace.clearUndo();
  }

  function serialize() {
    return {format:"servo-blockly", version:1, name:get("name").value.trim() || "六足机器人",
      workspace:Blockly.serialization.workspaces.save(workspace)};
  }

  function currentCode() {
    return !dirty && typeof currentProject?.code === "string" ? currentProject.code : compile(workspace, false);
  }

  function load(project, record = null) {
    if (!project || project.format !== "servo-blockly" || project.version !== 1 ||
        typeof project.name !== "string" || !project.workspace || typeof project.workspace !== "object") {
      throw new Error("这不是支持的 Blockly 工程。");
    }
    const staging = new Blockly.Workspace();
    try {
      Blockly.serialization.workspaces.load(project.workspace, staging);
    } finally {
      staging.dispose();
    }
    Blockly.Events.disable();
    try {
      workspace.clear();
      Blockly.serialization.workspaces.load(project.workspace, workspace);
      get("name").value = project.name.slice(0, 80);
    } finally {
      Blockly.Events.enable();
    }
    workspace.clearUndo();
    breakpoints.clear();
    currentProject = record;
    dirty = false;
    changes += 1;
    showCode();
    controls();
  }

  function canReplace() {
    return !active && !launching && !libraryBusy && (!dirty || confirm("当前工程有未保存的修改。继续替换？"));
  }

  const on = (id, handler) => get(id).addEventListener("click", handler);
  on("block-view", () => {codeVisible = false; showCode();});
  on("code-view", () => {codeVisible = true; showCode();});
  async function libraryRequest(path = "", payload) {
    const options = {cache:"no-store", signal:AbortSignal.timeout(8000)};
    if (payload !== undefined) {
      Object.assign(options, {method:"POST", headers:{"Content-Type":"application/json"},
        body:JSON.stringify(payload)});
    }
    const response = await fetch(libraryPath + path, options);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "板端工程库暂不可用。");
    return data;
  }

  function renderLibrary(projects, selected, unavailable = false) {
    const list = get("library");
    list.replaceChildren();
    const groups = [["板端工程", projects.filter(project => !project.example)],
                    ["内置示例", projects.filter(project => project.example)]];
    for (const [label, items] of groups) {
      if (!items.length) continue;
      const group = document.createElement("optgroup");
      group.label = label;
      for (const project of items) {
        const suffix = project.updated_at ? " · " + new Date(project.updated_at).toLocaleString() : "";
        group.append(new Option(project.name + suffix, project.id));
      }
      list.append(group);
    }
    if (legacyProject) list.add(new Option("本机旧工程", "local-draft"));
    if (!list.options.length) list.add(new Option(unavailable ? "工程库暂不可用" : "暂无工程", ""));
    if ([...list.options].some(option => option.value === selected)) list.value = selected;
    controls();
  }

  async function refreshLibrary(selected) {
    const version = ++listingVersion;
    try {
      const {projects} = await libraryRequest();
      if (version === listingVersion) renderLibrary(projects, selected || get("library").value);
    } catch (error) {
      if (version === listingVersion && !get("library").value) renderLibrary([], "", true);
    }
  }

  async function saveProject(copy) {
    if (libraryBusy) return;
    libraryBusy = true;
    controls();
    try {
      const project = serialize();
      if (copy && project.name === currentProject?.name) {
        project.name = Array.from(project.name).slice(0, 77).join("") + " 副本";
      }
      if (new Blob([JSON.stringify(project)]).size > MAX_PROJECT_SIZE) throw new Error("工程文件超过 1 MB。");
      const lastChange = changes;
      let code = null;
      try { code = currentCode(); } catch { /* Unfinished Blockly workspaces can be saved as drafts. */ }
      const existing = !copy && currentProject && !currentProject.example ? currentProject : null;
      const path = existing ? "/" + encodeURIComponent(existing.id) : "";
      const record = await libraryRequest(path, {project, code, revision:existing?.revision});
      currentProject = {...record, code};
      dirty = changes !== lastChange;
      if (!dirty) get("name").value = record.name;
      if (codeVisible) showCode();
      tell(dirty ? "先前版本已保存到板端，后续修改尚未保存。"
        : code === null ? "草稿已保存到板端，整理积木后可生成 JavaScript。"
        : "积木和 JavaScript 已保存到板端。");
      await refreshLibrary(record.id);
    } catch (error) {
      tell(error.message);
    } finally {
      libraryBusy = false;
      controls();
    }
  }

  on("save", () => saveProject(false));
  on("save-copy", () => saveProject(true));
  get("library").addEventListener("change", controls);
  on("load", async () => {
    const id = get("library").value;
    if (!id || !canReplace()) return;
    libraryBusy = true;
    controls();
    const lastChange = changes;
    try {
      if (id === "local-draft") {
        load(JSON.parse(legacyProject));
        tell("已打开本机旧工程。点击保存可存到板端。");
      } else {
        const record = await libraryRequest("/" + encodeURIComponent(id));
        if (lastChange !== changes) throw new Error("读取期间工程有新修改，请先保存再打开。");
        load(record.project, record);
        tell(record.example ? "已打开内置示例。" : "已打开板端工程。");
      }
    } catch (error) {
      tell(error.message);
    } finally {
      libraryBusy = false;
      controls();
    }
  });
  on("new", () => {
    if (!canReplace()) return;
    load({format:"servo-blockly", version:1, name:"六足机器人", workspace:{}});
    initial();
    tell("已创建工程。");
  });
  function download(content, type, extension) {
    const name = serialize().name.replace(/[\/:*?"<>|]/g, "_");
    const url = URL.createObjectURL(new Blob([content], {type}));
    const link = document.createElement("a");
    link.href = url;
    link.download = name + extension;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  on("export", () => download(JSON.stringify(serialize(), null, 2), "application/json", ".servo-blockly.json"));
  on("export-code", () => {
    try { download(currentCode(), "text/javascript", ".js"); } catch (error) { tell(error.message); }
  });
  get("import").addEventListener("change", async event => {
    const file = event.target.files[0];
    event.target.value = "";
    if (!file || !canReplace()) return;
    const lastChange = changes;
    try {
      if (file.size > MAX_PROJECT_SIZE) throw new Error("工程文件超过 1 MB。");
      const data = JSON.parse(await file.text());
      if (active || launching || libraryBusy || lastChange !== changes) return;
      load(data);
      tell("已载入工程文件。");
    } catch (error) { tell(error.message); }
  });

  async function post(path, payload = {}, keepalive = false, timeout = 5000) {
    const response = await fetch("/api/program/" + path, {method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify(payload), keepalive, signal:keepalive ? undefined : AbortSignal.timeout(timeout)});
    const data = await response.json();
    if (!response.ok) {
      const error = new Error(data.error || "程序控制服务不可用。");
      error.status = response.status;
      throw error;
    }
    return data;
  }

  async function callRobot(session, name, args) {
    const payload = {token:session.token, name, args};
    if (!retryableReads.has(name)) return (await post("call", payload)).value;
    const deadline = performance.now() + reconnectWindow;
    for (;;) {
      try {
        return (await post("call", payload, false, heartbeatTimeout)).value;
      } catch (error) {
        if (error.status || session !== active || performance.now() >= deadline) throw error;
        await new Promise(resolve => setTimeout(resolve, 140));
      }
    }
  }

  function reply(session, data) {
    if (session === active) session.frame.contentWindow?.postMessage(data, "*");
  }

  function emit(session, name, data) { reply(session, {kind:"event", name, data}); }

  function simulated(session, name, args) {
    const now = performance.now();
    const sim = session.sim;
    const servo = String(args[0]);
    switch (name) {
      case "motion.drive":
        sim.motionUntil = now + Math.max(0, Math.min(10, Number(args[3]))) * 1000;
        sim.motion = true;
        emit(session, "motion.started", true);
        return null;
      case "behavior.start":
        sim.behavior = true;
        return null;
      case "behavior.status": {
        const joystick = Math.max(Math.hypot(axes.x, axes.y), Math.abs(axes.turn)) > 0.12;
        return {running:sim.behavior, mode:sim.behavior ? (joystick ? "joystick" : "idle") : null, error:null};
      }
      case "motion.stop":
        sim.behavior = false;
        sim.motionUntil = sim.actionUntil = now;
        sim.tracking = false;
        return null;
      case "motion.running": return Boolean(sim.behavior) || now < Math.max(sim.motionUntil, sim.actionUntil);
      case "motion.settings": return readJoystickSettings() || {mode:"standard", speed:1};
      case "action.play": case "action.chica":
        sim.actionUntil = now + 500;
        sim.action = true;
        emit(session, "action.started", true);
        return null;
      case "action.running": return now < sim.actionUntil;
      case "action.list": return ["stand","sit","race","offroad","forward"];
      case "servo.angle": case "servo.pulse": {
        const pulse = name === "servo.angle" ? Math.round(1500 + (500 / 90) * Number(args[1])) : Number(args[1]);
        sim.pulses.set(servo, pulse);
        emit(session, "servo.changed", {joint:servo, pulse});
        return null;
      }
      case "servo.read": return sim.pulses.get(servo) ?? 1500;
      case "servo.ready": return true;
      case "vision.configure": case "tracking.distance": return null;
      case "vision.target": case "vision.gesture": return null;
      case "vision.visible": return false;
      case "tracking.running": return sim.tracking;
      case "tracking.status": return {following:sim.tracking, follow_has_target:false};
      case "tracking.start": case "tracking.stop":
        sim.tracking = name === "tracking.start";
        emit(session, sim.tracking ? "tracking.started" : "tracking.finished", sim.tracking);
        return null;
      case "joystick.axes": return axes;
      case "joystick.active": return Object.values(axes).some(Boolean);
      case "sensor.list": return ["host.uptime","host.temperature","board.connected","board.pwm"];
      case "sensor.available": return simulated(session, "sensor.list", []).includes(servo);
      case "sensor.read":
        if (!simulated(session, "sensor.available", args)) throw new Error("该传感器未接入。");
        return {"host.uptime":now / 1000,"host.temperature":42,"board.connected":true,"board.pwm":true}[servo];
      case "message.send":
        emit(session, "message", {channel:args[0], value:args[1]});
        return null;
      default: throw new Error("未知模拟 API。");
    }
  }

  async function stop(reason, {takeover = false, leaving = false} = {}) {
    const session = active;
    active = null;
    paused = false;
    workspace.highlightBlock(null);
    session?.frame.remove();
    if (reason) {
      tell(reason);
      log(reason);
    }
    controls();
    try {
      if (takeover) await post("manual");
      else if (session?.token) await post("release", {token:session.token}, leaving);
      if (takeover || session?.token) owner = "manual";
    } catch (error) {
      if (!leaving && (takeover || !reason)) tell(error.message);
      else if (!leaving && error.status !== 409) log(error.message);
    } finally { controls(); }
  }

  window.addEventListener("message", async event => {
    const session = active;
    if (!session || event.source !== session.frame.contentWindow || event.origin !== "null") return;
    const data = event.data;
    if (!data || typeof data !== "object") return;
    switch (data.kind) {
      case "call":
        try {
          const value = session.token ? await callRobot(session, data.name, data.args)
            : simulated(session, data.name, data.args);
          reply(session, {kind:"result", id:data.id, value});
        } catch (error) {
          reply(session, {kind:"result", id:data.id, error:error.message});
        }
        break;
      case "ready": tell(session.token ? "正在控制机器人。" : "正在模拟运行。"); break;
      case "log": log(data.message, data.task); break;
      case "tasks":
        get("tasks").textContent = data.tasks.map(task =>
          `${task.name} · ${{running:"运行", waiting:"等待", paused:"暂停"}[task.state]}`).join("\n") || "—";
        break;
      case "highlight":
        if (data.paused) {
          if (!paused && session.token) {
            post("call", {token:session.token, name:"motion.stop", args:[]}).catch(error => log(error.message));
          }
          paused = true;
          controls();
        }
        workspace.highlightBlock(data.block);
        break;
      case "error":
        if (data.block) workspace.centerOnBlock(data.block);
        await stop((data.task ? data.task + " · " : "") + data.message);
        if (data.block) workspace.highlightBlock(data.block);
        break;
      case "done": await stop("程序执行完毕。"); break;
    }
  });

  async function run(debug) {
    if (launching || active) return;
    launching = true;
    controls();
    let token = null;
    let frame;
    try {
      const code = compile(workspace);
      if (!/rt\.on\(/.test(code)) throw new Error("请至少放入一个事件入口。");
      const source = await fetch("/program_worker.js", {signal:AbortSignal.timeout(5000)}).then(response => {
        if (!response.ok) throw new Error("程序运行组件未加载。");
        return response.text();
      });
      const robot = get("mode").value === "robot";
      const settings = readJoystickSettings();
      if (robot && !settings) throw new Error("请先检查虚拟摇杆步态参数。");
      let cursor = 0;
      if (robot) {
        ({token, cursor} = await post("acquire", {settings}));
        owner = "program";
      }
      frame = document.createElement("iframe");
      frame.sandbox = "allow-scripts";
      frame.hidden = true;
      frame.title = "Blockly 隔离运行环境";
      frame.src = "/program_sandbox.html";
      const session = {token, cursor, frame, lastHeartbeat:performance.now(), retrying:false, sample:0, sim:{
        pulses:new Map(), motionUntil:0, actionUntil:0, motion:false, action:false, tracking:false, behavior:false,
      }};
      logs.length = 0;
      get("log").textContent = "";
      axes = {...zero};
      active = session;
      paused = debug;
      frame.addEventListener("load", () => reply(session, {kind:"boot", source,
        run:{kind:"run", code, debug, breakpoints:[...breakpoints]}}), {once:true});
      document.body.append(frame);
      tell("正在启动程序。");
    } catch (error) {
      frame?.remove();
      active = null;
      if (token) await post("release", {token}).catch(() => {});
      tell(error.message);
      log(error.message);
    } finally {
      launching = false;
      controls();
    }
  }

  on("run", () => run(false));
  on("debug", () => run(true));
  on("stop", () => stop("程序已停止。"));
  on("manual", () => stop("已请求切回手动控制。", {takeover:true}));
  on("pause", () => {
    const session = active;
    if (!session) return;
    paused = !paused;
    reply(session, {kind:paused ? "pause" : "resume"});
    if (paused && session.token) {
      post("call", {token:session.token, name:"motion.stop", args:[]}).catch(error => log(error.message));
    }
    if (!paused) workspace.highlightBlock(null);
    controls();
  });
  on("step", () => { if (active) reply(active, {kind:"step"}); });
  on("breakpoint", () => {
    const source = Blockly.getSelected();
    if (!source?.id || source.workspace !== workspace) return tell("请先选中一个积木。");
    if (breakpoints.delete(source.id)) tell("已移除断点。");
    else { breakpoints.add(source.id); tell("已设置断点，下次运行生效。"); }
  });

  window.servoProgramJoystick = {
    active: () => Boolean(active),
    owned: () => owner === "program",
    input(value) {
      axes = {...zero, ...value};
      if (active && !active.token) emit(active, "joystick.changed", axes);
    },
  };

  async function tick() {
    if (tickRunning) return;
    tickRunning = true;
    const session = active;
    try {
      if (session?.token) {
        const {cursor, events} = await post("state", {
          token:session.token, cursor:session.cursor, joystick:axes, sample:++session.sample,
        }, false, heartbeatTimeout);
        if (session !== active) return;
        session.lastHeartbeat = performance.now();
        if (session.retrying) {
          session.retrying = false;
          tell("程序控制连接已恢复。");
        }
        session.cursor = cursor;
        events.forEach(event => emit(session, event.name, event.data));
      } else {
        if (session) {
          for (const name of ["motion","action"]) {
            if (session.sim[name] && performance.now() >= session.sim[name + "Until"]) {
              session.sim[name] = false;
              emit(session, name + ".finished", false);
            }
          }
        }
        if (performance.now() - statusTime >= 1000) {
          statusTime = performance.now();
          const response = await fetch("/api/program", {signal:AbortSignal.timeout(2500)});
          if (response.ok && !active?.token) owner = (await response.json()).owner;
        }
      }
    } catch (error) {
      if (session?.token && session === active) {
        if (error.status || performance.now() - session.lastHeartbeat >= reconnectWindow) {
          await stop("程序控制连接中断。 " + (error.status ? error.message : "板端未应答。"));
        } else if (!session.retrying) {
          session.retrying = true;
          tell("程序控制连接波动，正在重试。");
        }
      }
    } finally {
      controls();
      tickRunning = false;
    }
  }

  window.addEventListener("pagehide", () => { if (active) stop("", {leaving:true}); });
  initial();
  refreshLibrary();
  window.addEventListener("focus", () => refreshLibrary());
  setInterval(tick, 220);
  controls();
})();
