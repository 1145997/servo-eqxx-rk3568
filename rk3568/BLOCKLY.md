# Blockly 积木编程

从 RK3568 控制台点 **积木编程**。编辑器和运行组件随部署包提供，局域网使用时无需访问 CDN。

- 把指令接到 **程序启动时** 或其他事件积木内部。使用变量、列表、字典、数学、文本、判断、循环和函数处理机器人数据。
- **并行启动任务** 可命名任务，在另一条栈中查询、等待或取消它。任务共享工程变量，事件数据随任务传递。同一事件栈仍在运行时，系统保留最近一次待处理的事件。
- **JavaScript** 显示积木生成的代码。**调试** 会在首个执行的积木暂停，可单步或继续。选中积木点 **切换断点**，下次运行生效。
- **保存到板端**会共同保存积木工程和生成的 JavaScript。手机和电脑连接同一台 RK3568，都能从**板端工程库**打开。已打开的板端工程会更新原记录，**另存为**可保留独立副本。**导出工程**和**导出代码**分别保存 JSON 与 JS。旧版本保存在当前浏览器中的工程可以从列表的**本机旧工程**打开，再保存到板端。 [Blockly 保存与加载](https://docs.blockly.com/guides/configure/serialization/)
- **模拟** 可检查计算、任务、通信及动作指令的执行时序。模拟关节初值为 1500 µs，温度为 42°C，视觉目标默认为空。
- **控制机器人** 会取得独占控制权，采用当前虚拟摇杆的步态配置。实体动作需要连接 Servo 2040 并启用 PWM。运行期间请保持页面打开，返回手动前点 **停止程序** 或 **切回手动**。页面断线后板端约 3 秒回收控制权。手动 **停止 PWM** 和断开串口随时可用。

## 连续待机示例

从工程库打开**连续待机律动 · 摇杆 · 视觉跟随**，使用 **程序启动时 → 摇杆优先 · 待机循环** 两块积木。默认循环 Bounce，可把动作 ID 改为其他原地动作 ID，并可关闭视觉自动跟随。这个积木持续运行，执行到 **停止运动**、停止程序或断开控制连接时结束。如需同时执行别的逻辑，可把它放进一个并行任务。

板端在同一个播放任务里衔接每轮律动。摇杆接管时结束当前待机或视觉动作，松开后有有效目标则跟随，无目标则恢复待机动作。视觉模式与步态沿用控制台当前配置。

板端工程默认保存在工程目录下的 `build/blockly-projects/`。部署时可通过 `--projects` 指定持久化目录。每个工程有独立的记录文件。保存时若积木还未接好，板端会保存草稿，整理完再保存即可更新对应的 JavaScript。

## 机器人 API

| 类别 | API | 事件 |
| --- | --- | --- |
| 六足运动 | motion.drive(x,y,turn,seconds,options)、motion.stop、motion.running、motion.settings、behavior.start、behavior.status | motion.started、motion.finished |
| 舵机 | servo.angle(joint,degrees)、servo.pulse(joint,µs)、servo.read、servo.ready | servo.changed，数据含 joint、pulse |
| 动作组 | action.play(id)、action.chica(id,pose)、action.running、action.list | action.started、action.finished |
| 视觉识别 | vision.configure(mode,backend)、vision.target、vision.visible、vision.gesture | vision.target、vision.lost、vision.gesture |
| 视觉跟踪 | tracking.start、tracking.stop、tracking.distance、tracking.running、tracking.status | tracking.started、tracking.finished |
| 虚拟摇杆 | joystick.axes、joystick.active | joystick.changed，数据含 x、y、turn |
| 传感器 | sensor.list、sensor.available、sensor.read | sensor.changed，数据含 sensor、value |
| 通信 | message.send(channel,value) | message，数据含 channel、value |

摇杆轴范围为 −1 到 +1，平移与原地转向分别发指令。单次移动可持续 0.1–10 秒，移动和动作组积木会等本次动作结束后执行本任务的下一条积木。程序运行期间，虚拟摇杆向程序提供输入。舵机可按校准角度 −45° 到 +45° 控制，也可按 500–2500 µs 的脉宽控制。

目标坐标 x/y 按相机原图归一化到 0–1。跟随沿用现有距离策略。需要持续跟随时，保留一个事件入口或持续运行的任务。

默认传感器名称为 host.uptime、board.connected、board.pwm。Linux 提供热区文件时另有 host.temperature。在 ProgramControl.sensors 注册短时读取函数即可接入新传感器。新增机器人操作在 ProgramControl.operations 注册，再用 program_blocks.js 的 api 函数定义积木。事件可调用板端 publish(name, data)。

通信积木在当前程序会话内传递 JSON。授权外部客户端也可向 /api/program/call 发送带有效控制令牌的 POST，请求中的 name 设为 message.send，args 设为频道名和消息数据。令牌同时授予当前会话的机器人控制能力。

Blockly 版本为 12.5.1，许可位于 tools/servo_web/blockly/LICENSE。
