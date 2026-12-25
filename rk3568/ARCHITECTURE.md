# RK3568 上位机架构

定昌 A568 上的 `servo2040-web.service` 启动 `/home/ztl/servo2040-rk3568/rk3568/start.sh`。脚本用 `.venv-rk3568` 中的 Python 运行 `tools/servo2040_web.py`。手机或电脑通过局域网访问 WebUI，默认 TCP 端口为 `8765`。

```mermaid
flowchart LR
    Browser[手机或电脑 WebUI]
    subgraph RK3568[RK3568 上位机]
        HTTP[Python HTTP 服务]
        Frames[OpenCV 与 V4L2 采集]
        Vision[MediaPipe CPU 或 RKNN NPU]
        Logic[目标关联与跟随逻辑]
        Drive[共用步态与关节校准]
        Serial[USB CDC 串口]
        Browser <-->|HTTP 和 MJPEG| HTTP
        Frames --> Vision --> Logic --> Drive --> Serial
        Browser -->|Blockly 运行时与控制租约| HTTP
        HTTP -->|程序 API、摇杆和校准| Drive
        HTTP -->|视觉授权与配置| Logic
        Vision -->|标注画面与识别状态| HTTP
    end
    Camera[USB 摄像头] --> Frames
    Serial <-->|脉宽命令与回读| Servo[Servo 2040 与 18 路舵机]
```

| 组件 | 文件 | 职责 |
| --- | --- | --- |
| 服务入口 | `rk3568/start.sh`、`rk3568/servo2040-web.service` | 选择 V4L2 摄像头、加载运行环境并启动 WebUI。摄像头可通过 `CAMERA_DEVICE` 指定。 |
| 页面 | `tools/servo_web/index.html`、`app.js`、`joystick.js`、`vision.js` | 关节校准、姿态、虚拟摇杆、预览、视觉授权和跟随参数。 |
| HTTP 与步态 | `tools/servo2040_web.py`、`tools/servo2040_body_tests.json`、`tools/servo2040_chica.py` | 提供 `/api/state`、`/api/drive-*`、`/api/vision` 和 `/api/vision/stream`。按摇杆设置使用原有帧步态或 Chica 实时步态，将关节动作映射为校准脉宽。步态线程的目标输出周期为 20 毫秒。 |
| 摄像头与目标关联 | `tools/servo2040_vision.py` | 采集、推理调度、跨帧目标关联、手掌关键点平滑、MJPEG 编码。MediaPipe 提供手部、人物、物体和手势识别。RKNN 提供手部识别。移动区域使用 OpenCV 背景差分。 |
| RKNN 手部推理 | `tools/servo_rknn/`、`models/vision/rknn/` | 掌框模型和 21 点手部模型由 RKNN Lite2 调用 NPU，OpenCV 和 NumPy 负责裁剪、坐标还原和候选框筛选。全画面未检出时，在上一目标附近或画面中央裁剪复检一次。切换后端时释放旧模型。 |
| 视觉跟随 | `tools/servo2040_logic.py` | 维护视觉授权、目标进入和丢失状态。把目标方向与相对大小转换成摇杆轴，沿用虚拟摇杆的模式、速度倍率或 Race 系数。 |
| Blockly 编程 | tools/servo_web/program*.js、tools/servo2040_program.py | 浏览器隔离运行 JavaScript，板端提供机器人 API、视觉事件和独占控制租约。 |
| 下位机协议 | `tools/servo2040_check.py` | 通过 pySerial 向 Servo 2040 批量发送脉宽并读取通道状态。Servo 2040 输出各路 PWM。 |

## 手部距离和漏检

- 手掌大小取掌宽与掌长的平均值，按画面高度归一化。该值用于估计相对远近，单位为画面百分比。默认停步参考为 **20%**，页面可设为 **8–26%**，也可在期望距离点「记录跟随距离」为当前目标取参考。朝向超过转向死区时先转向。距离方向使用滞回，开始前进的阈值为参考的 90%，行进中接近参考值才停止前进。
- 当前目标短暂漏检时保留目标关联和最后一条运动指令。连续 **4 帧**未确认目标，或距离上一次有效识别达到 **1 秒**时，结束续发并按步态落脚回站姿。重新确认目标后自动继续跟随。
- 画面更新超时使用独立的 **0.65 秒**检测。画面断开、视觉授权失效和主动点击停止使用各自的停步路径。漏检容错仅在画面持续更新时生效。

## 板上数据

| 位置 | 内容 |
| --- | --- |
| `build/servo-calibration-draft.json` | 各关节的校准记录和中位 |
| `build/vision-rules-follow.json` | 跟随策略与手掌停步参考 |
| `models/vision/` | MediaPipe 模型和 RK3568 的 RKNN 模型 |
| `/etc/default/servo2040-web` | 可选的服务环境参数，例如 `CAMERA_DEVICE`、`WEB_PORT` |
