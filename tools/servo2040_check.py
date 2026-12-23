"""通过 Chica USB 串口读取或逐路测试 Servo 2040 的 1–18 号舵机。"""

import argparse
from contextlib import contextmanager, nullcontext
import csv
from pathlib import Path
import sys
import time

import serial


GET = 0xC7
SET = 0xD3
CHANNEL_COUNT = 18
CURRENT = 24
RELAY = 26
SELF_TEST_MODE = 29
CENTER_US = 1500
STEP_US = 100
DEFAULT_SWEEP_STEP_MS = 80


def write_packet(port, packet):
    if port.write(packet) != len(packet):
        raise serial.SerialTimeoutException(f"串口未写完帧 {packet.hex(' ')}")


def get_values(port, index, count):
    request = bytes((GET, index, count))
    write_packet(port, request)
    reply = port.read(3 + 2 * count)
    if (
        len(reply) != 3 + 2 * count
        or not reply.startswith(request)
        or any(value & 0x80 for value in reply[3:])
    ):
        raise RuntimeError(f"GET {request.hex(' ')} 回包无效 {reply!r}")
    return [low | (high << 7) for low, high in zip(reply[3::2], reply[4::2])]


def set_values(port, index, values):
    packet = bytearray((SET, index, len(values)))
    for value in values:
        packet.extend((value & 0x7F, value >> 7))
    write_packet(port, packet)


def set_value(port, index, value):
    set_values(port, index, (value,))


def show_power(port, label):
    current, voltage = get_values(port, CURRENT, 2)
    print(f"{label}，电压原始值 {voltage}，电流原始值 {current}", flush=True)


def set_pulse_and_read_back(port, channel, pulse_us, *, show=True):
    index = channel - 1
    set_value(port, index, pulse_us)
    actual, = get_values(port, index, 1)
    if actual != pulse_us:
        raise RuntimeError(f"{channel} 号口设定 {pulse_us} µs，回读 {actual} µs")
    if show:
        print(f"{channel:02d} 号口回读 {actual} µs", flush=True)


@contextmanager
def pwm_enabled(port, channels, center_us):
    try:
        set_value(port, RELAY, 0)
        for channel in channels:
            set_pulse_and_read_back(port, channel, center_us, show=False)
        set_value(port, RELAY, 1)
        time.sleep(1.5)
        show_power(port, "PWM 已启用")
        yield
    finally:
        try:
            set_value(port, RELAY, 0)
        except OSError as exc:
            raise RuntimeError("发送关闭 PWM 指令失败，请切断舵机电源") from exc
        print("已发送关闭 PWM 指令", flush=True)


def exercise_servo(port, channel):
    for pulse_us in (CENTER_US + STEP_US, CENTER_US - STEP_US, CENTER_US):
        set_pulse_and_read_back(port, channel, pulse_us)
        time.sleep(1.5)


def sweep_servo(port, channel, limits, step_ms):
    low_us, high_us = limits
    step_seconds = step_ms / 1000
    print(f"开始扫描 {channel:02d} 号口，90° → 0° → 180° → 90°", flush=True)
    for start, end in ((90, 0), (0, 180), (180, 90)):
        step = 5 if end > start else -5
        for angle in range(start + step, end + step, step):
            pulse_us = low_us + round((high_us - low_us) * angle / 180)
            set_pulse_and_read_back(port, channel, pulse_us, show=angle == end)
            time.sleep(step_seconds)
        time.sleep(0.3)


def choose(prompt, choices):
    while True:
        try:
            answer = input(prompt).strip().lower()
        except EOFError as exc:
            raise RuntimeError("未收到现场验收输入") from exc
        if answer in choices:
            return answer


def check_motion(port, channels, batch, observe, report, sweep=None,
                 *, step_ms=DEFAULT_SWEEP_STEP_MS):
    observations = {"p": "正常", "f": "异常", "u": "待观察"}
    results = {channel: ("未测试", "未测试") for channel in channels}
    center_us = CENTER_US if sweep is None else round(sum(sweep) / 2)
    continuous_pwm = sweep is not None and not observe
    error = None
    try:
        with (pwm_enabled(port, channels, center_us) if continuous_pwm else nullcontext()):
            for channel in channels:
                if batch:
                    action = choose(f"准备测试 {channel:02d} 号口 "
                                    "[回车开始 / s 跳过 / q 结束] ", ("", "s", "q"))
                    if action == "q":
                        break
                    if action == "s":
                        results[channel] = ("未测试", "跳过")
                        continue
                try:
                    with (nullcontext() if continuous_pwm else pwm_enabled(port, (channel,), center_us)):
                        if sweep is None:
                            exercise_servo(port, channel)
                        else:
                            sweep_servo(port, channel, sweep, step_ms)
                except (OSError, RuntimeError) as exc:
                    results[channel] = ("异常", "待复测")
                    error = exc
                    break
                results[channel] = ("通过", "待观察")
                if observe:
                    answer = choose(f"{channel:02d} 号口现场结果 "
                                    "[p 两侧正常并回中 / f 不动或异常 / u 没看清] ",
                                    observations)
                    results[channel] = ("通过", observations[answer])
    finally:
        print("\n通道  PWM 回读  舵机动作")
        for channel, (readback, motion) in results.items():
            print(f"{channel:02d}    {readback}    {motion}")
        if report is not None:
            writer = csv.writer(report)
            writer.writerow(("通道", "PWM回读", "舵机动作"))
            writer.writerows((channel, *result) for channel, result in results.items())

    if error is not None:
        raise error
    if any(motion == "异常" for _, motion in results.values()):
        return 1
    if observe and any(motion != "正常" for _, motion in results.values()):
        return 2
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", help="Windows 示例 COM15，Linux 示例 /dev/ttyACM0")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--channel", type=int, default=1, metavar="1-18",
                           help="指定一个物理通道，默认 1")
    selection.add_argument("--all", action="store_true", help="选择全部 18 个通道")
    motion = parser.add_mutually_exclusive_group()
    motion.add_argument("--move", action="store_true",
                        help="执行 1500 → 1600 → 1400 → 1500 µs 试动")
    motion.add_argument("--sweep", type=int, nargs=2, metavar=("MIN_US", "MAX_US"),
                        help="按 0°、180° 脉宽端点逐路扫动，默认自动继续")
    motion.add_argument("--stop", action="store_true",
                        help="停止板上的上电循环并关闭 PWM，重启后恢复自动循环")
    parser.add_argument("--step-ms", type=int, metavar="MS",
                        help=f"扫动时每个 5° 步进的停留时间，默认 {DEFAULT_SWEEP_STEP_MS} 毫秒")
    parser.add_argument("--observe", action="store_true",
                        help="提示录入每路现场结果")
    parser.add_argument("--csv", type=Path, metavar="FILE", help="将试动结果写入新的 CSV")
    args = parser.parse_args()

    if not 1 <= args.channel <= CHANNEL_COUNT:
        parser.error("--channel 必须在 1 到 18 之间")
    if args.sweep and not 500 <= args.sweep[0] < args.sweep[1] <= 2500:
        parser.error("--sweep 需要满足 500 <= MIN_US < MAX_US <= 2500")
    if args.step_ms is not None and (args.sweep is None or args.step_ms <= 0):
        parser.error("--step-ms 需要与 --sweep 一起使用，且必须大于 0")
    if not (args.move or args.sweep) and (args.observe or args.csv is not None):
        parser.error("--observe 和 --csv 需要与 --move 或 --sweep 一起使用")

    channels = range(1, CHANNEL_COUNT + 1) if args.all else (args.channel,)
    try:
        with serial.Serial(args.port, 115200, timeout=0.7, write_timeout=0.7) as port:
            # The calibration program prints a prompt about two seconds after DTR.
            # Sending a GET while it waits for a key would start servo centering.
            time.sleep(2.6)
            startup = port.read_all()
            if startup:
                raise RuntimeError(f"收到非预期启动文本，请检查板上固件：{startup[:180]!r}")
            if args.stop:
                set_value(port, RELAY, 0)
                print("已发送关闭 PWM 指令", flush=True)
                return 0
            pulses = get_values(port, channels[0] - 1, len(channels))
            print(f"{port.port} Chica 串口通信正常", flush=True)
            for channel, pulse_us in zip(channels, pulses):
                print(f"{channel:02d} 号口存储的 PWM 为 {pulse_us} µs", flush=True)
            show_power(port, "测试前")
            if args.move or args.sweep:
                print("固件会统一启停 18 个 PWM 输出。按 Ctrl+C 可中止测试。", flush=True)
                observe = args.observe or (args.all and args.move)
                step_ms = args.step_ms or DEFAULT_SWEEP_STEP_MS
                with (
                    args.csv.open("x", encoding="utf-8-sig", newline="")
                    if args.csv is not None else nullcontext()
                ) as report:
                    return check_motion(port, channels, args.all and observe, observe, report,
                                        args.sweep, step_ms=step_ms)
    except (OSError, RuntimeError) as exc:
        print(f"测试中止：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
