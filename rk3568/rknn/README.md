# RK3568 单手追踪的 RKNN 验证

在定昌 A568 的原厂 Ubuntu 20.04 上，已通过系统附带的 `rknn_common_test` 调用 NPU。测试 `mobilenet_v1.rknn` 时，5 次推理耗时 5.68–7.12 ms，NPU 中断计数增加 5。板端运行库版本为 2.3.0，驱动版本为 0.9.8。

## 板上验证结果

| 同一张单手图，12 次测量取中位数 | 耗时 |
| --- | ---: |
| CPU，OpenCV DNN 运行两段 ONNX | 304.8 ms |
| RKNN，含掌框解码、裁剪和坐标还原 | 72.6 ms |
| 其中手掌检测的 RKNN 调用 | 27.6 ms |
| 其中关键点的 RKNN 调用 | 18.45 ms |

单手、双手、无手样本在 CPU 和 RKNN 两条路径中分别检测到 1、2、0 只手。有手样本的平均关键点差异分别为 0.09 和 0.13 像素。测量期间 NPU 中断计数增加 160。耗时覆盖固定图片的两段推理及对应的前后处理，实时摄像头采集、WebUI 编码和舵机控制另计。

## 手部方案

| 阶段 | 实现 |
| --- | --- |
| 手掌检测 | OpenCV Zoo 的 MediaPipe Palm Detection，192×192，转换为 `palm-rk3568.rknn`。 [模型来源](https://github.com/opencv/opencv_zoo/tree/main/models/palm_detection_mediapipe) |
| 手部关键点 | OpenCV Zoo 的 MediaPipe Hand Pose，224×224，转换为 `hand-rk3568.rknn`，输出 21 个关键点。 [模型来源](https://github.com/opencv/opencv_zoo/tree/main/models/handpose_estimation_mediapipe) |
| 目标与距离 | 根据掌根和指根计算掌心、相对大小，供现有跟随控制使用。图像缩放、掌框解码、裁剪和坐标还原使用 OpenCV 和 NumPy。 |

转换使用 x86_64 Ubuntu 上的 RKNN Toolkit2 2.3.0，目标设为 `rk3568`，关闭 INT8 量化。转换环境固定 ONNX 1.14.1、ONNX Runtime 1.16.0 和 OpenCV 4.11。板上用 RKNN Lite2 2.3.0 和原厂运行库推理。 [Rockchip 官方 Toolkit2](https://github.com/airockchip/rknn-toolkit2/blob/v2.3.0/README.md)

原始 ONNX 输入为 NHWC，入口带一层转置。直接转换时，RKNN 2.3.0 把 RGB 三个通道编进了空间维度。转换脚本将入口明确为 NCHW，并折叠这层转置。转换前的 ONNX Runtime 对比中，两份改写模型的输出分别与对应的原模型完全一致。

## 复测

在转换端，把两个原始 ONNX 模型分别存为 `palm.onnx` 和 `hand.onnx`，然后运行：

```bash
python rk3568/rknn/convert_hand.py build/rknn-hand
```

板端的独立环境位于 `/home/ztl/rknn-hand-eval/.venv`，依赖为 Python 3.11、`rknn-toolkit-lite2==2.3.0`、`numpy==1.26.4` 和 `opencv-python-headless==4.11.0.86`。Lite2 2.3.0 探测 `/usr/lib/librknnrt.so`，这块板的实际库在 `/usr/lib/aarch64-linux-gnu/librknnrt.so`。已为此建立指向原厂库的软链接。

```bash
cd /home/ztl/rknn-hand-eval
.venv/bin/python probe_hand.py models models/victory.jpg models/right_hands.jpg models/no-hand.jpg
```

复测脚本核对三张固定图片上 CPU 和 NPU 检出的手数、关键点误差和单手耗时。它不打开摄像头或舵机串口。`mp_palmdet.py` 和 `mp_handpose.py` 是用于复测的 OpenCV Zoo 官方示例，在板上 `models` 目录中保留其 Apache 2.0 许可证。 [单手样本](https://colab.research.google.com/github/googlesamples/mediapipe/blob/main/examples/gesture_recognizer/python/gesture_recognizer.ipynb) · [双手样本](https://github.com/google-ai-edge/mediapipe/blob/master/mediapipe/tasks/cc/vision/hand_landmarker/hand_landmarks_detector_graph_test.cc)
