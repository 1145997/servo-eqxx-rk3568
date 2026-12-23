# WebUI 动作引擎

在 **虚拟摇杆 → 动作引擎**切换「原有帧步态」和「Chica 实时步态」。摇杆和视觉跟随都使用这里选定的引擎、行进模式和速度。当前动作结束后可在同一页切换。页面初次打开时使用原有帧步态。

| | 原有帧步态 | Chica 实时步态 |
| --- | --- | --- |
| 关节目标 | 读取已有 JSON 帧并在方向、相位和控制量之间插值 | 每次更新计算足端位置并求 18 个关节角 |
| 行进模式 | Standard、Race、Offroad | Standard、Race、Offroad、Custom、Quadruped |
| 步态与方向 | 各模式采用预设步态 | 模式默认、三足、涟波、波浪、交替、扩展涟波、顺序。四足模式采用专用步态。可选仅横行。 |
| 姿态与动作 | 原有全身动作库 | 站立、坐下、收腿、弹动、跳跃预演、六轴机身姿态 |

Chica 模式的 Standard、Race 和 Offroad 使用报告所列的 40、30、99 mm 抬腿参数和 1.0、2.0、0.6 速度因子。Race 仍可通过页面系数调整。Custom 采用报告中与 Standard 相同的初始配置。动作由随项目附带的 MIT 许可 `hexapod-jetson` 引擎实现。风格选择对应引擎的机身摆动方案，幅度、着地和特技时序包含上游的实机适配。

新引擎以 18 个规范化关节位置交给 Python。两套引擎都通过当前 WebUI 的两点校准转换成实际脉宽，经同一串口写入 Servo 2040。步态或姿态仍受校准端点和脉宽过渡限制。手部跟随的漏检维持、落脚和视觉授权由原有视觉逻辑管理。

## 构建

RK3568 部署包已包含 ARM64 的 `build/libservo2040-chica.so`。用源码构建时，在具备 C++17 编译器的 RK3568 上执行：

```bash
bash rk3568/build-chica.sh
sudo systemctl restart servo2040-web.service
```

服务在启动时检查本地库，有效时开放 Chica 选项。接口 `/api/state` 提供可用模式和步态，`/api/drive-start` 使用 `engine: "chica"` 选择实时引擎，`/api/chica-action` 启动一次姿态动作。网页使用已有的 HTTP 接口和视觉心跳。安卓 TCP 遥控器、Pololu、原 APK 的传感器保护与自动坐下属于本次移植范围之外的功能。
