# Servo 2040 桥接（Android）

这个 APK 把安卓手机当成一个 Wi-Fi 串口桥：手机通过 USB OTG 接 Servo 2040 控制板，同一局域网内的浏览器打开 WebUI 就能校准、做全身动作和遥控 18 路舵机。

**不使用配对码，也没有登录页。** 手机在局域网内通过 mDNS 发布固定地址，浏览器直接打开即可：

```
http://servo2040.local:8765/
```

如果路由器屏蔽组播或旧设备不能解析 `.local`，App 首页还显示当前 Wi-Fi 的备用地址，例如 `http://192.168.8.29:8765/`。

## 安装与使用

1. 安装 `dist/Servo2040-Bridge-v1.4.0.apk`。已有 Servo 2040 桥接 App 时覆盖安装可保留校准。
2. 打开 App，允许通知权限（可选，但建议允许以保持后台运行并随时查看地址）。
3. 手机连接和电脑/平板相同的 Wi-Fi（或同一热点）。
4. 用 USB OTG 线把 Servo 2040 接到手机。App 弹出 USB 权限时点允许；连接后会显示板卡状态。
5. 在电脑浏览器打开 `http://servo2040.local:8765/`，或在 App 里点“打开 WebUI”，或直接双击电脑桌面上的「Servo 2040 控制台」快捷方式。
6. 保持 App 在后台运行。需要时可在最近任务中锁定，避免系统清理。

## 一键入口

- Windows 桌面快捷方式 `Servo 2040 控制台.lnk`（项目根目录有同名快捷方式）双击即可启动。它优先打开手机桥接；桥接不可达时，自动打开或启动本机 Python WebUI。
- 手机通知中新增「打开 WebUI」动作按钮，点一下直接打开桥接页面。
- 安卓 App 注册了开机广播，重启手机后会尝试自动启动桥接服务。
- 本机备用地址为 `http://127.0.0.1:8766/`（本机 8765 可能被其他程序占用）。本机 WebUI 由 `tools/start_servo_web.pyw` 调用 `tools/servo2040_web.py` 启动，日志在 `build/servo2040_web.log`。

## 功能

- 自动发现：固定 mDNS 主机名 `servo2040.local`，同时注册 NSD 服务 `_servo2040._tcp.`；App 首页和通知显示备用 IP。
- 无配对码：首页、通知、WebUI 都不再出现配对码或登录步骤。
- 预置校准：首次运行会载入项目自带的 18 路校准草稿（`build/servo-calibration-draft.json`），WebUI 直接显示 18 / 18 已校准；之后的记录/清除仍保存到 App 私有目录。
- USB 自动重连：检测到 Servo 2040 后自动连接，支持 USB 拔出/重新插入。
- 前台服务：监听端口 8765，使用 Android 前台服务 + 通知保活，并持有 Wi-Fi 多播锁用于 mDNS。
- 完整 WebUI：直接使用项目的 18 路校准、31 个全身动作、`joystick` 遥控界面；接口与原 Python 工具保持一致。
- 三种行进模式：WebUI 摇杆可选择标准（Standard）、竞速（Race）、越野（Offroad）三种步态；所选步态会切换对应的落脚步态、步频和抬腿方式，参数来自最新的 `servo2040_body_tests.json`。
- 三圈位姿联动：选根部、大腿或小腿，给六条腿的同圈关节设定相对校准中位的角度。支持整数 −45° 到 +45°、±5° 微调和回中。每路用自己保存的校准端点，执行后回读脉宽。
- 标准和越野模式可选速度倍率 0.5×–1.5×。Race 模式允许输入 0.5–3.0 的步频系数，默认 1.5。设置保存在当前浏览器，下次按下摇杆时生效。满推时系数对应目标循环频率，实际步速还受舵机和机械负载影响。
- 遥控请求 `/api/drive-start` 支持已有 `speed` 字段。Race 模式可传 `race_factor` 直接覆盖该模式的目标步频。

## 限制与说明

- 局域网内任何能访问该地址的设备都可以控制舵机（无鉴权是有意设计）。只在可信网络使用。
- 浏览器和手机必须在同一子网；部分路由器的“AP 隔离”会阻止 mDNS，此时使用 App 上显示的 IP 地址。
- 开机自启：`BootReceiver` 已实现并在清单中注册，但真机重启后的 `BOOT_COMPLETED` 自启尚未实测；`adb shell` 发送 `BOOT_COMPLETED` 会被系统权限拒绝。首次安装或更新后请先手动打开一次 App，系统才会在后续开机时发送开机广播。
- 没有接 Servo 2040 时可以看到 WebUI 和状态，但无法确认实际舵机动作。本版本已通过 JVM 假板测试和手机端 HTTP/API 实测，实际板端动作及真机重启自启仍为待硬件复核项。
- USB CDC 使用标准 ACM 控制接口并下发 DTR/RTS，以兼容等待 `stdio_usb_connected()` 的 Chica 固件。
- 桌面快捷方式保存的是当前项目路径，移动项目目录后需要重建快捷方式。本机 WebUI 仅监听 `127.0.0.1`，不对局域网开放。

## 开发与验证

- 源码：`app/src/main/java/com/servo2040/bridge/`
- WebUI 资源：`app/src/main/assets/web/`
- 步态与动作库：`app/src/main/assets/servo2040_body_tests.json`
- JVM 假板测试：`harness/src/com/servo2040/bridge/Harness.java`（263 项检查，覆盖协议、校准、三圈位姿、全身动作、遥控模式和速度参数、断线重连与 HTTP 接口）。编译后从工程根目录运行，或用 JVM 属性 `servo.repo` 指定项目目录。
- 构建：`gradle --offline :app:assembleDebug` 或 `gradle --offline :app:assembleRelease`
- 手机端验证：Xiaomi 2509FPN0BC（Android 16）安装 v1.3.0 通过；经 adb forward 验证 `/`、`/api/state`、速度校验和状态返回正常。设备当时未开 Wi-Fi、未接 Servo 2040。
- 此前在 FOA-AL00（Android 12）上验证过 `http://servo2040.local:8765/`、mDNS、开放首页与真实的 USB 自动连接（18 路校准预置）；舵机动作未实测。
- 本机 WebUI 的 8766 端口分支、速度参数校验和桌面快捷方式属性已测试。
