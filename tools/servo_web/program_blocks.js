"use strict";

(() => {
  const {javascriptGenerator: gen, Order} = javascript;
  const value = (block, name, fallback = "null") => gen.valueToCode(block, name, Order.NONE) || fallback;
  const literal = value => JSON.stringify(value);
  const wait = "await rt.check(task, %1);\n";

  const colors = {events: 28, tasks: 285, data: 235, motion: 155, servo: 175, action: 195,
    vision: 211, tracking: 221, joystick: 265, sensor: 118, message: 325};
  const groups = Object.fromEntries(Object.keys(colors).map(group => [group, []]));
  const hats = new Set();
  const block = type => ({kind: "block", type});
  const shadow = (value, type) => type === "Number" ? {type: "math_number", fields: {NUM: value}}
    : type === "String" ? {type: "text", fields: {TEXT: value}}
    : type === "Boolean" ? {type: "logic_boolean", fields: {BOOL: value ? "TRUE" : "FALSE"}}
    : undefined;
  const numeric = value => ["Number", value];
  const text = value => ["String", value];

  function define(group, name, label, inputs, kind, generate) {
    const type = "robot_" + name;
    const args = inputs.map(([check], index) => {
      const input = {type: "input_value", name: "ARG" + index};
      if (check) input.check = check;
      return input;
    });
    let shape;
    if (kind === "hat" || kind === "branch") {
      const bodyIndex = args.length + 1;
      args.push({type: "input_statement", name: "DO"});
      label += " %" + bodyIndex;
    }
    if (kind === "hat") {
      shape = {hat:"cap"};
      hats.add(type);
    }
    else if (kind === "branch" || kind === "statement") shape = {previousStatement: null, nextStatement: null};
    else shape = {output: kind || null};
    Blockly.defineBlocksWithJsonArray([{type, message0: label, args0: args, colour: colors[group],
      inputsInline: kind !== "hat" && kind !== "branch", ...shape}]);
    groups[group].push({...block(type), inputs: Object.fromEntries(inputs.flatMap(([check, fallback], index) => {
      const preset = shadow(fallback, check);
      return preset ? [["ARG" + index, {shadow: preset}]] : [];
    }))});
    gen.forBlock[type] = source => {
      if (kind === "hat") source.suppressPrefixSuffix = true;
      const values = inputs.map(([check, fallback], index) => value(source, "ARG" + index, literal(fallback ?? null)));
      const code = generate(source, values);
      return shape.previousStatement === null || kind === "hat" ? code + "\n" : [code, Order.ATOMIC];
    };
  }

  function hat(group, id, label, event) {
    define(group, id, label, [], "hat", source =>
      `rt.on(${literal(event)}, async task => {\n${gen.statementToCode(source, "DO")}});`);
  }
  function api(group, id, label, name, inputs = [], result = "statement", waitForMotion = false) {
    define(group, id, label, inputs, result, (_, args) => {
      const method = waitForMotion ? "action" : "call";
      const output = `await rt.${method}(task, ${literal(name)}, [${args.join(", ")}])`;
      return result === "statement" ? output + ";" : "(" + output + ")";
    });
  }

  hat("events", "start", "程序启动时", "start");
  define("events", "event", "收到事件 %1 时", [text("message")], "hat", (source, args) => {
    const input = source.getInputTargetBlock("ARG0");
    if (!input || input.type !== "text") throw new Error("事件入口的名称请使用文本常量。");
    return `rt.on(${args[0]}, async task => {\n${gen.statementToCode(source, "DO")}});`;
  });
  define("events", "event_value", "当前事件数据", [], null, () => "task.data");
  define("events", "event_type", "当前事件名称", [], "String", () => "task.event");

  define("tasks", "spawn", "并行启动任务 %1", [text("任务 A")], "branch", (source, args) =>
    `rt.spawn(task, ${args[0]}, async task => {\n${gen.statementToCode(source, "DO")}});`);
  define("tasks", "wait", "等待 %1 秒", [numeric(1)], "statement", (_, [time]) => `await rt.sleep(task, ${time});`);
  define("tasks", "cancel", "取消任务 %1", [text("任务 A")], "statement", (_, [name]) => `rt.cancel(${name});`);
  define("tasks", "active", "任务 %1 在运行", [text("任务 A")], "Boolean", (_, [name]) => `rt.active(${name})`);
  define("tasks", "join", "等待任务 %1 结束", [text("任务 A")], "statement", (_, [name]) => `await rt.join(task, ${name});`);
  define("tasks", "log", "输出日志 %1", [[null]], "statement", (_, [data]) => `rt.log(task, ${data});`);

  define("data", "dict", "新建字典", [], "Object", () => "rt.dict()");
  define("data", "get", "在 %1 读取键 %2", [[null], text("x")], null, (_, [obj, key]) => `rt.get(${obj}, ${key})`);
  define("data", "has", "%1 含有键 %2", [[null], text("x")], "Boolean", (_, [obj, key]) => `rt.has(${obj}, ${key})`);
  define("data", "set", "在 %1 写入键 %2 值 %3", [[null], text("x"), [null]], "statement", (_, args) => `rt.set(${args.join(", ")});`);
  define("data", "keys", "%1 的键列表", [[null]], "Array", (_, [obj]) => `rt.keys(${obj})`);
  define("data", "delete", "从 %1 删除键 %2", [[null], text("x")], "statement", (_, args) => `rt.remove(${args.join(", ")});`);
  define("data", "json", "将 %1 转成 JSON", [[null]], "String", (_, [data]) => `JSON.stringify(${data})`);
  define("data", "parse", "解析 JSON %1", [text("{}")], null, (_, [data]) => `JSON.parse(${data})`);

  api("motion", "drive", "移动 横向 %1 前进 %2 转向 %3 秒数 %4 步态参数 %5", "motion.drive",
    [numeric(0), numeric(0.5), numeric(0), numeric(1), [null]], "statement", true);
  api("motion", "motion_stop", "停止运动", "motion.stop");
  api("motion", "motion_running", "有运动正在执行", "motion.running", [], "Boolean");
  api("motion", "motion_settings", "当前程序步态参数", "motion.settings", [], "Object");
  define("motion", "idle_behavior", "摇杆优先 · 待机循环 %1 · 视觉自动跟随 %2",
    [text("bounce"), ["Boolean", true]], "statement",
    (_, args) => `await rt.behavior(task, ${args.join(", ")});`);
  hat("motion", "motion_started", "运动开始时", "motion.started");
  hat("motion", "motion_finished", "运动结束时", "motion.finished");

  api("servo", "angle", "关节 %1 转到校准角度 %2°", "servo.angle", [text("L11"), numeric(0)]);
  api("servo", "pulse", "关节 %1 设脉宽 %2 μs", "servo.pulse", [text("L11"), numeric(1500)]);
  api("servo", "read", "读取关节 %1 的脉宽", "servo.read", [text("L11")], "Number");
  api("servo", "ready", "舵机已启用", "servo.ready", [], "Boolean");
  hat("servo", "servo_changed", "程序改变关节时", "servo.changed");

  api("action", "play", "执行动作组 %1 并等待结束", "action.play", [text("stand")], "statement", true);
  api("action", "chica", "执行 Chica 动作 %1 姿态参数 %2", "action.chica", [text("pose"), [null]], "statement", true);
  api("action", "action_running", "有动作组正在运行", "action.running", [], "Boolean");
  api("action", "action_list", "可用动作组列表", "action.list", [], "Array");
  hat("action", "action_finished", "动作组结束时", "action.finished");

  api("vision", "vision_mode", "设视觉模式 %1 后端 %2", "vision.configure", [text("hand"), text("mediapipe")]);
  api("vision", "target", "视觉目标数据", "vision.target", [], null);
  api("vision", "visible", "画面中有目标", "vision.visible", [], "Boolean");
  api("vision", "gesture", "当前稳定手势", "vision.gesture", [], "String");
  hat("vision", "target_enter", "识别到目标时", "vision.target");
  hat("vision", "target_lost", "确认目标丢失时", "vision.lost");
  hat("vision", "gesture_event", "识别到稳定手势时", "vision.gesture");

  api("tracking", "track_start", "开始跟随当前识别目标", "tracking.start");
  api("tracking", "track_stop", "停止跟随", "tracking.stop");
  api("tracking", "track_distance", "记录跟随距离", "tracking.distance");
  api("tracking", "track_active", "正在跟随", "tracking.running", [], "Boolean");
  api("tracking", "track_status", "跟随状态数据", "tracking.status", [], "Object");
  hat("tracking", "track_started", "跟随启动时", "tracking.started");
  hat("tracking", "track_ended", "跟随结束时", "tracking.finished");

  api("joystick", "joy_axes", "虚拟摇杆输入数据", "joystick.axes", [], "Object");
  api("joystick", "joy_active", "摇杆有输入", "joystick.active", [], "Boolean");
  hat("joystick", "joy_event", "虚拟摇杆输入改变时", "joystick.changed");

  define("sensor", "sensor_name", "传感器名称 %1", [text("host.temperature")], "String", (_, [sensor]) => `String(${sensor})`);
  api("sensor", "sensor_read", "读取传感器 %1", "sensor.read", [text("host.temperature")], null);
  api("sensor", "sensor_available", "传感器 %1 可用", "sensor.available", [text("host.temperature")], "Boolean");
  api("sensor", "sensor_list", "可用传感器列表", "sensor.list", [], "Array");
  hat("sensor", "sensor_event", "传感器读数变化时", "sensor.changed");

  api("message", "message_send", "发送到频道 %1 的消息 %2", "message.send", [text("robot"), [null]]);
  hat("message", "message_event", "收到频道消息时", "message");
  define("message", "message_is", "当前消息来自频道 %1", [text("robot")], "Boolean", (_, [channel]) =>
    `(task.event === "message" && task.data.channel === ${channel})`);
  define("message", "message_value", "当前消息内容", [], null, () => '(task.event === "message" ? task.data.value : null)');

  function asyncProcedure(source, generator) {
    const name = generator.getProcedureName(source.getFieldValue("NAME"));
    const args = source.getVars().map(variable => generator.getVariableName(variable));
    const check = generator.STATEMENT_PREFIX
      ? generator.prefixLines(generator.injectId(generator.STATEMENT_PREFIX, source), generator.INDENT) : "";
    const body = source.getInput("STACK") ? generator.statementToCode(source, "STACK") : "";
    const result = source.getInput("RETURN") ? generator.valueToCode(source, "RETURN", Order.NONE) : "";
    const output = result ? generator.INDENT + "return " + result + ";\n" : "";
    const code = "async function " + name + "(" + ["task", ...args].join(", ") + ") {\n" +
      check + body + output + "}";
    generator.definitions_["%" + name] = generator.scrub_(source, code);
    return null;
  }
  gen.forBlock.procedures_defreturn = asyncProcedure;
  gen.forBlock.procedures_defnoreturn = asyncProcedure;
  gen.forBlock.procedures_callreturn = (source, generator) => {
    const name = generator.getProcedureName(source.getFieldValue("NAME"));
    const args = source.getVars().map((_, index) => value(source, "ARG" + index));
    return [`(await ${name}(${["task", ...args].join(", ")}))`, Order.ATOMIC];
  };
  gen.forBlock.text_print = (source) => `rt.log(task, ${value(source, "TEXT")});\n`;
  gen.addReservedWords("rt,task");

  const builtins = {
    "判断": ["controls_if","logic_compare","logic_operation","logic_negate","logic_boolean","logic_null","logic_ternary"],
    "循环": ["controls_repeat_ext","controls_whileUntil","controls_for","controls_forEach","controls_flow_statements"],
    "数学": ["math_number","math_arithmetic","math_single","math_trig","math_constant","math_number_property",
      "math_round","math_on_list","math_modulo","math_constrain","math_random_int","math_random_float","math_atan2"],
    "文本": ["text","text_join","text_append","text_length","text_isEmpty","text_indexOf","text_charAt",
      "text_getSubstring","text_changeCase","text_trim","text_count","text_replace","text_reverse","text_print"],
    "列表": ["lists_create_with","lists_repeat","lists_length","lists_isEmpty","lists_indexOf","lists_getIndex",
      "lists_setIndex","lists_getSublist","lists_split","lists_sort","lists_reverse"],
  };
  const names = {events:"事件", tasks:"任务与日志", data:"字典与 JSON", motion:"六足运动", servo:"舵机",
    action:"动作组", vision:"视觉识别", tracking:"视觉跟踪", joystick:"虚拟摇杆", sensor:"传感器", message:"通信"};
  const category = (name, contents, colour = 216) => ({kind:"category", name, colour, contents});
  const toolbox = {kind:"categoryToolbox", contents:[
    category(names.events, groups.events, colors.events),
    category(names.tasks, groups.tasks, colors.tasks),
    ...Object.entries(builtins).map(([name, blocks]) => category(name, blocks.map(block))),
    category(names.data, groups.data, colors.data),
    {kind:"category", name:"变量", colour:330, custom:"VARIABLE"},
    {kind:"category", name:"函数", colour:290, custom:"PROCEDURE"},
    {kind:"sep"},
    ...Object.entries(groups).slice(3).map(([group, contents]) => category(names[group], contents, colors[group])),
  ]};
  function compile(workspace, instrument = true) {
    for (const source of workspace.getTopBlocks()) {
      if (source.isEnabled() && !source.isInsertionMarker() && !hats.has(source.type) && !source.type.startsWith("procedures_def")) {
        throw new Error("请将独立积木接到事件或函数中，或者禁用它。");
      }
      if (hats.has(source.type) && source.getNextBlock()) {
        throw new Error("请将事件处理代码放入事件积木内部。");
      }
    }
    gen.STATEMENT_PREFIX = instrument ? wait : null;
    // Even empty loops and recursive procedures yield to pause, cancellation and concurrent tasks.
    gen.INFINITE_LOOP_TRAP = instrument ? wait : null;
    return gen.workspaceToCode(workspace);
  }
  window.servoBlockly = {toolbox, compile};
})();
