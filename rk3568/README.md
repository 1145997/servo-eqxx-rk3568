# RK3568 Ubuntu 桥接与视觉

适用于 64 位 Ubuntu。DC-A568B 的 Ubuntu 20.04 自带 Python 3.8，请单独准备 Python 3.11。Ubuntu 22.04 或 24.04 可用自带的 Python。USB 摄像头用 V4L2，Servo 2040 用 USB CDC 和现有校准串口协议。人物和手势模型在 CPU 上执行。此版使用 PyPI 的 Linux ARM64 MediaPipe wheel，无需安装 RKNN 驱动或转换模型。 [MediaPipe ARM64 安装包](https://pypi.org/project/mediapipe/1.5.0/#files)

## 在 RK3568 上启动

把部署包传到板子并解包，进入解包后的 `servo2040-rk3568` 目录。两个 USB 设备都接到 RK3568，打开终端执行：

```bash
sudo apt update
sudo apt install python3-venv v4l-utils libgl1 libportaudio2
sudo usermod -aG dialout,video "$USER"
```

重新登录后执行：

```bash
bash rk3568/setup.sh
v4l2-ctl --list-devices
bash rk3568/start.sh
```

在同一局域网的浏览器打开 `http://RK3568的IP:8765/`。网页启动后可以先看摄像头，再从校准区连接 Servo 2040。PWM 初始关闭。WebUI 可通过局域网直接访问，适合放在自己的调试网络中。

## Wi-Fi 配网和备用热点

在控制台顶部点 **Wi-Fi 配网**，进入独立的 `8766` 端口。支持通过列表或手动输入连接个人版 WPA Wi-Fi，也可连接开放网络。连接成功的条件是关联到所配置网络并取得 IPv4 地址，局域网可直接访问控制台。

启动时先等系统连接约 25 秒。目标 Wi-Fi 连不上时，板卡开启开放的 `Servo2040-XXXX` 热点。也可从配网页点 **开启 AP**，让热点持续开放，或点 **恢复自动模式** 交回系统管理。加入热点后，可直接打开 `http://192.168.77.1:8766/` 配网或 `http://192.168.77.1:8765/` 进入控制台。热点用 DHCP 给设备分配地址，连接设备可以访问板卡本机服务。从现有 Wi-Fi 路由器访问配网页时，保存新 Wi-Fi 仍需板卡上的 `/var/lib/servo2040-network/setup-key` 配网密钥。

驱动支持并发时，备用热点通过 `servoap0` 启动，主接口 `wlan0` 继续重试目标 Wi-Fi。目标网络恢复后，备用热点保留约 20 秒再关闭。虚拟接口启动失败时，板卡用 `wlan0` 提供备用热点，可通过配网页重新尝试连接。

在已运行 RK3568 WebUI 的板卡上，可按以下命令安装配网服务。系统需安装 NetworkManager、`iw`、`dnsmasq-base`、`python3-dbus` 和 `iptables`。

```bash
sudo install -D -m 0644 rk3568/servo2040-network.py /usr/local/libexec/servo2040-network.py
sudo install -m 0644 rk3568/servo2040-network.service rk3568/servo2040-network-web.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now servo2040-network.service servo2040-network-web.service
```

在 Ubuntu 20.04 上，用 `PYTHON_BIN=/实际路径/bin/python3.11 bash rk3568/setup.sh` 指定独立的 Python。安装离线 wheel 时再设置 `WHEELHOUSE=/存放ARM64安装包的目录`。这套环境放在工程自己的虚拟环境中。

在定昌默认账号 `ztl` 上，可将工程放在 `/home/ztl/servo2040-rk3568`，用以下命令安装后台服务：

```bash
sudo install -m 0644 rk3568/servo2040-web.service /etc/systemd/system/servo2040-web.service
sudo systemctl daemon-reload
sudo systemctl enable --now servo2040-web.service
```

指定摄像头、端口或备份标定文件：

```bash
v4l2-ctl -d /dev/video2 --list-formats-ext
CAMERA_DEVICE=/dev/video2 WEB_PORT=8765 bash rk3568/start.sh
SERVO_DRAFT="$PWD/build/phone-calibration-backup.json" bash rk3568/start.sh
```

`start.sh` 优先匹配外接 USB 摄像头 `1bcf:0b09`，也可指定 `/dev/v4l/by-id/...-video-index0` 的稳定设备路径。部署包默认加载工作区校准草稿，并带一份上次从手机回读的独立备份。两份的四路记录有差异，切换前可在 WebUI 核对。手动视觉跟随参数在重启后自动载入。视觉动作的授权状态每次从关闭开始。

## 摄像头、跟随和 Blockly

板上进程、数据流和各模块见 [RK3568 上位机架构](ARCHITECTURE.md)。
摇杆和视觉跟随可在原有帧步态和 Chica 实时引擎之间切换。 [动作引擎与构建说明](CHICA_RUNTIME.md)

- 在**摄像头与 CV → 识别后端**中选择 **MediaPipe · CPU** 或 **RKNN · NPU**。切换会释放旧模型、停止视觉动作并清除跟随目标，摄像头保持连接。刷新页面会回读当前后端，服务启动时默认 MediaPipe。
- **RKNN** 使用手掌检测和 21 点手部关键点接入跟手。人物、物体跟踪和手势识别使用 **MediaPipe**。两个后端都可选择 OpenCV 的移动目标。RKNN 后端缺少依赖或模型时，选项会显示为不可用。
- 外接 USB 摄像头 `1bcf:0b09` 在 Windows 的 DirectShow 驱动报告 MJPEG 1920×1080/30、1280×720/30、800×600/30、640×480/30 等模式。默认申请 **640×480、MJPEG、30 fps**。WebUI 显示实际图像尺寸和识别处理帧率。两者可能低于驱动报告的帧率。
- **人物跟踪**和**物体跟踪**使用量化 EfficientDet-Lite0。物体模式跟随模型识别到的非人物类别。**移动目标**使用 OpenCV 背景差分，适合背景稳定的画面。 [物体检测模型](https://ai.google.dev/edge/mediapipe/solutions/vision/object_detector)
- **手部跟踪**默认启用，用手掌中心和关键点间距估计方向与远近。多只手入画时优先延续当前目标，无法区分时暂时停步。
- **手势**支持张开手掌、握拳、胜利手势、竖拇指、拇指向下、食指向上和我爱你手势。稳定约 0.25 秒后触发，同一个持续手势只触发一次。 [手势识别模型](https://ai.google.dev/edge/mediapipe/solutions/vision/gesture_recognizer)
- 摄像头预览默认水平镜像。可用**镜像预览**切换，浏览器会记住选择。Blockly 读取的识别坐标按相机原图计算。
- **积木编程**可使用 Blockly 搭建通用程序，运行、单步调试、保存工程及调用机器人 API。 [Blockly 使用与接口说明](BLOCKLY.md)
- 启用手动 PWM 后可直接点**开始跟随**。短暂漏检保留上一条动作指令，连续 4 帧或 1 秒未确认目标后落脚站稳，重新检测到目标后自动继续。手部和人物有默认的跟随距离参考，物体和移动目标以首次锁定时的画面大小为参考。**记录跟随距离**可以为当前目标覆盖该参考。画面中断或离开授权页面会结束视觉动作。

### 跟随策略与摇杆设置

在 WebUI 的**手动视觉跟随 → 跟随策略**里选择方向控制方式。

| 策略 | 行为 |
| --- | --- |
| 先转向再前进（默认） | 目标偏在一侧时原地转向。目标居中且距离超过参考值时，向前走。 |
| 只原地转向 | 转到目标居中时停步，适合核对左右方向。 |
| 平移跟随 | 保持机头朝向，目标偏侧时横移，移远时可同时前进。 |

跟随和虚拟摇杆使用同一套步态。**虚拟摇杆**里的 Standard、Race、Offroad 和速度倍率或 Race 系数同时用于手动遥控和视觉跟随。视觉跟随按目标方向发送等同于摇杆满推或按住转向键的指令，斜向输入会归一化。更改有效的摇杆设置后，跟随会在当前步态落脚后使用新配置。目标过近时停止并保持站姿。

**手掌停步大小**默认是画面高度的 20%，可在 8–26% 之间调整。数值越大，允许跟得越近。点击**保存跟随设置**后，新设置在下次开始跟随时生效，保存在 `build/vision-rules-follow.json`。跟随时页面显示实际采用的摇杆配置、当前指令和手掌大小。

### 安装 RKNN 后端

在 RK3568 上完成常规环境安装后，为 WebUI 的 `.venv-rk3568` 安装对应 Python 版本的 `rknn-toolkit-lite2==2.3.0`。离线安装时可把 Lite2 及其依赖的 ARM64 wheel 放进同一个目录，再执行 `.venv-rk3568/bin/python -m pip install --no-index --find-links /path/to/wheelhouse rknn-toolkit-lite2==2.3.0`。板上须已安装 Rockchip RKNN Runtime 和 NPU 驱动。 [Rockchip Lite2 文档](https://github.com/airockchip/rknn-toolkit2/blob/v2.3.0/README.md)

部署包已包含 `models/vision/rknn/` 下的两个模型，以及 `tools/servo_rknn/` 下的 OpenCV Zoo 前后处理代码和许可证。已验证板卡上的运行库路径及独立性能测试见 [RKNN 测试记录](rknn/README.md)。

## Windows 复测

目前外接摄像头在 DirectShow 的索引 `2`，显示名是 `Integrated Webcam`。设备增减后可用 `ffmpeg -list_devices true -f dshow -i dummy` 核对当前顺序。在工程根目录先用独立环境安装依赖，再把它作为开发端运行：

```powershell
python -m venv .venv-cv
.\.venv-cv\Scripts\python.exe -m pip install -r rk3568/requirements.txt
.\.venv-cv\Scripts\python.exe tools/servo2040_web.py --port 8768 --camera 2
```

两个模型保存在 `models/vision`，运行前不需要联网。模型 SHA-256 和来源见该目录 `README.md`。
