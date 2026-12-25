"use strict";

const pending = new Map();
const handlers = new Map();
const tasks = new Map();
let nextRequest = 0;
let nextTask = 0;
let started = false;
let paused = false;
let stepBudget = 0;

const pauseWaiters = new Set();
const breakpoints = new Set();
const CANCELLED = Symbol("cancelled");
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const post = message => self.postMessage(message);

function taskList() {
  post({kind: "tasks", tasks: [...tasks.values()].map(task => ({
    name: task.name, state: task.state, block: task.block
  }))});
}

function wake() {
  for (const resume of pauseWaiters) resume();
  pauseWaiters.clear();
}

function clean(task) {
  if (task.cancelled) throw CANCELLED;
}

function delay(ms) {
  return new Promise(resolve => setTimeout(resolve, ms));
}

async function check(task, block) {
  clean(task);
  task.block = block;
  if (breakpoints.has(block)) paused = true;
  while (paused && stepBudget === 0) {
    clean(task);
    task.state = "paused";
    post({kind:"highlight", block, paused:true});
    taskList();
    await new Promise(resolve => pauseWaiters.add(resolve));
  }
  clean(task);
  if (paused && stepBudget > 0) stepBudget--;
  task.state = "running";
  // A macrotask on each checkpoint gives all event handlers and Stop a chance to run.
  await delay(0);
  clean(task);
}

function idle() {
  if (started && tasks.size === 0 && [...handlers.keys()].every(name => name === "start")) {
    post({kind:"done"});
  }
}

function spawn(parent, name, run) {
  name = String(name).slice(0, 80);
  if (tasks.size >= 48) throw new Error("同时运行的任务最多为 48 个。");
  const task = {id: ++nextTask, name, event: parent.event, data: parent.data,
    state: "running", cancelled: false, block: null};
  tasks.set(task.id, task);
  task.promise = Promise.resolve().then(() => run(task)).catch(error => {
    if (error !== CANCELLED) post({kind: "error", message: error.message ?? String(error), block: task.block, task: task.name});
  }).finally(() => {
    tasks.delete(task.id);
    taskList();
    idle();
  });
  taskList();
  return task;
}

function emit(name, data) {
  for (const handler of handlers.get(name) || []) {
    // Keep one instance per event stack and retain the latest pending occurrence.
    if (handler.active) {
      handler.pending = {data};
      continue;
    }
    launch(data);
    function launch(payload) {
      handler.active = true;
      try {
        spawn({event:name, data:payload}, name, async task => {
          try {
            await handler.run(task);
          } finally {
            handler.active = false;
            const queued = handler.pending;
            handler.pending = null;
            if (queued && !task.cancelled) launch(queued.data);
          }
        });
      } catch (error) {
        handler.active = false;
        post({kind:"error", message:error.message});
      }
    }
  }
}

function rpc(task, name, args) {
  clean(task);
  const id = ++nextRequest;
  return new Promise((resolve, reject) => {
    pending.set(id, {resolve, reject, task});
    try {
      post({kind:"call", id, name, args});
    } catch (error) {
      pending.delete(id);
      reject(error);
    }
  }).then(value => {
    clean(task);
    return value;
  });
}

const operations = {
  async call(task, name, args) { return rpc(task, name, args); },
  async action(task, name, args) {
    await rpc(task, name, args);
    const state = name === "motion.drive" ? "motion.running" : "action.running";
    while (await rpc(task, state, [])) await operations.sleep(task, 0.12);
  },
  async behavior(task, idleAction, followTargets) {
    await rpc(task, "behavior.start", [idleAction, followTargets]);
    let previousMode;
    const labels = {idle:"待机 · 循环 " + idleAction, joystick:"虚拟摇杆", tracking:"视觉跟随"};
    for (;;) {
      const status = await rpc(task, "behavior.status", []);
      if (status.error) throw new Error(status.error);
      if (!status.running) return;
      if (status.mode && previousMode !== status.mode) operations.log(task, labels[status.mode]);
      previousMode = status.mode;
      await operations.sleep(task, 0.12);
    }
  },
  check,
  spawn(parent, name, run) {
    if (operations.active(name)) throw new Error(`任务「${name}」已在运行。`);
    spawn(parent, name, run);
  },
  active(name) {
    return [...tasks.values()].some(task => task.name === String(name) && !task.cancelled);
  },
  cancel(name) {
    for (const task of tasks.values()) {
      if (task.name === String(name)) task.cancelled = true;
    }
    wake();
  },
  async join(task, name) {
    if (String(name) === task.name) throw new Error("任务不能等待自己。");
    while (operations.active(name)) await operations.sleep(task, 0.05);
  },
  on(name, run) {
    if (typeof name !== "string" || !name || name.length > 80) throw new Error("事件名称无效。");
    if (!handlers.has(name)) handlers.set(name, []);
    handlers.get(name).push({run, active:false, pending:null});
  },
  async sleep(task, seconds) {
    if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds < 0 || seconds > 86400) {
      throw new Error("等待秒数须为 0–86400。");
    }
    const until = performance.now() + seconds * 1000;
    do {
      task.state = "waiting";
      await delay(Math.max(0, Math.min(80, until - performance.now())));
      clean(task);
    } while (until > performance.now());
    task.state = "running";
  },
  log(task, data) {
    let text;
    try { text = typeof data === "string" ? data : JSON.stringify(data); } catch { text = String(data); }
    post({kind:"log", task:task.name, message:String(text).slice(0, 2048)});
  },
  dict: () => Object.create(null),
  has(object, key) { return object != null && Object.hasOwn(Object(object), String(key)); },
  get(object, key) { return operations.has(object, key) ? object[key] : null; },
  set(object, key, data) {
    if (!object || typeof object !== "object") throw new Error("请选择字典或列表。");
    Object.defineProperty(object, String(key), {value:data, enumerable:true, configurable:true, writable:true});
  },
  remove(object, key) { if (operations.has(object, key)) delete object[key]; },
  keys: object => object == null ? [] : Object.keys(object),
};

self.onmessage = async ({data}) => {
  try {
    switch (data.kind) {
      case "run":
        paused = data.debug;
        for (const block of data.breakpoints || []) breakpoints.add(block);
        await new AsyncFunction("rt", '"use strict";\n' + data.code)(Object.freeze(operations));
        emit("start", null);
        started = true;
        post({kind:"ready"});
        idle();
        break;
      case "event":
        emit(data.name, data.data);
        break;
      case "pause":
        paused = true;
        stepBudget = 0;
        break;
      case "resume":
        paused = false;
        stepBudget = 0;
        wake();
        break;
      case "step":
        paused = true;
        stepBudget = 1;
        wake();
        break;
      case "result": {
        const request = pending.get(data.id);
        if (!request) return;
        pending.delete(data.id);
        if (data.error) request.reject(new Error(data.error));
        else request.resolve(data.value);
        break;
      }
    }
  } catch (error) {
    post({kind:"error", message:error.message ?? String(error)});
  }
};
