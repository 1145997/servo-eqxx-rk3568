package com.servo2040.bridge;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Objects;
import java.util.function.Predicate;

/** End-to-end tests for the pure-Java bridge core, using a scripted USB board. */
public final class Harness {
    private static final File ROOT = new File(System.getProperty("servo.repo", "."));
    private static final File ASSETS = new File(ROOT, "android-bridge/app/src/main/assets");
    private static final File DRAFT = new File(ROOT, "build/harness-servo-calibration-draft.json");
    private static final Gson GSON = new GsonBuilder()
            .serializeNulls().disableHtmlEscaping().create();

    private static int checks;

    private Harness() {
    }

    public static void main(String[] args) throws Exception {
        BridgeLog.setSink((message, error) -> {
            if (error != null) {
                System.err.println("[bridge error] " + message);
                error.printStackTrace(System.err);
            } else if (System.getenv("HARNESS_VERBOSE") != null) {
                System.out.println("[bridge] " + message);
            }
        });
        runMainScenario();
        runStockFirmwareScenario();
        System.out.println("HARNESS PASSED (" + checks + " checks)");
    }

    private static void runMainScenario() throws Exception {
        writeSeedDraft();
        JsonObject config = readJson(new File(ROOT, "hexapod-jetson/servo_calibration.json"));
        JsonObject library = readJson(new File(ASSETS, "servo2040_body_tests.json"));
        FakeBoard board = new FakeBoard();
        ServoBackend backend = new ServoBackend(config, library, DRAFT, board);
        BridgeServer server = new BridgeServer(0, backend, assetLoader());
        server.start();
        try {
            int port = server.getPort();

            // Open LAN access, host boundary and static WebUI.
            Resp r = http(port, "GET", "/api/state", null, null);
            eq(200, r.status, "open state");
            JsonObject state = json(r.body);
            eq(1, state.getAsJsonArray("ports").size(), "initial port count");
            eq("USB OTG", state.getAsJsonArray("ports").get(0).getAsString(), "initial port label");
            check(state.get("port").isJsonNull(), "initially disconnected");
            check(!state.get("enabled").getAsBoolean(), "initial power off");
            eq(31, state.getAsJsonArray("body_tests").size(), "body test count");
            check(state.get("drive_ready").getAsBoolean(), "drive ready");
            JsonArray driveModes = state.getAsJsonArray("drive_modes");
            eq(3, driveModes.size(), "drive mode count");
            String[] modeIds = {"standard", "race", "offroad"};
            String[] modeLabels = {"标准 · Standard", "竞速 · Race", "越野 · Offroad"};
            for (int i = 0; i < modeIds.length; i++) {
                JsonObject mode = driveModes.get(i).getAsJsonObject();
                eq(modeIds[i], mode.get("id").getAsString(), "drive mode id " + i);
                eq(modeLabels[i], mode.get("label").getAsString(), "drive mode label " + i);
                check(!mode.get("description").getAsString().isEmpty(),
                        "drive mode description " + i);
            }
            eq(18, state.getAsJsonObject("joints").size(), "joint count");
            eq(18, state.getAsJsonObject("samples").size(), "sample count");
            eq(0, state.getAsJsonArray("pulses").size(), "initial pulses empty");
            eq(500, state.getAsJsonArray("limits").get(0).getAsInt(), "min limit");
            eq(2500, state.getAsJsonArray("limits").get(1).getAsInt(), "max limit");
            eq(1000, sample(state, "L11").get("cal_a").getAsInt(), "seed L11 cal_a");
            r = http(port, "GET", "/", null, null);
            eq(200, r.status, "webui root status");
            check(r.body.contains("Servo 2040 手动校准") && !r.body.contains("配对码"),
                    "webui root content");
            check(r.body.contains("id=\"drive-mode\""), "webui drive mode selector");
            check(r.body.contains("id=\"drive-speed\""), "webui drive speed selector");
            eq("DENY", r.header("X-Frame-Options"), "webui X-Frame-Options");
            check(r.header("Cache-Control") != null
                    && r.header("Cache-Control").contains("no-store"), "webui cache control");
            eq("nosniff", r.header("X-Content-Type-Options"), "webui nosniff");
            eq("no-referrer", r.header("Referrer-Policy"), "webui referrer policy");
            r = http(port, "GET", "/app.js", null, null);
            eq(200, r.status, "open static asset");
            r = http(port, "GET", "/api/state", hdr("Host", "evil.example"), null);
            eq(403, r.status, "disallowed host status");
            check(r.body.contains("局域网地址"), "disallowed host message");
            r = http(port, "GET", "/api/state", hdr("Host", "servo2040.local:8765"), null);
            eq(200, r.status, "mDNS host accepted");
            r = http(port, "POST", "/pair",
                    hdr("Content-Type", "application/x-www-form-urlencoded"), "code=123456");
            eq(404, r.status, "pair endpoint removed");
            checkError(r, 404, "页面不存在", "pair endpoint response");

            // Request validation and security headers.
            r = http(port, "POST", "/api/power",
                    hdr("Content-Type", "application/json",
                            "Origin", "http://evil.example"), "{\"enabled\":true}");
            checkError(r, 403, "只接受页面发出的控制请求", "cross-origin POST");
            r = http(port, "POST", "/api/power",
                    hdr("Content-Type", "text/plain"), "{\"enabled\":true}");
            checkError(r, 400, "控制请求格式无效", "non-JSON content type");
            r = http(port, "POST", "/api/power",
                    hdr("Content-Type", "application/json"), "{");
            checkError(r, 400, "控制请求格式无效", "malformed JSON");
            r = api(port, "/api/nope", "{}");
            checkError(r, 400, "未知操作", "unknown API action");
            r = http(port, "GET", "/api/state", null, null);
            eq(200, r.status, "state header request");
            eq("no-store", r.header("Cache-Control"), "API cache control");
            eq("nosniff", r.header("X-Content-Type-Options"), "API nosniff");
            eq("no-referrer", r.header("Referrer-Policy"), "API referrer policy");
            check(r.header("Content-Type") != null
                    && r.header("Content-Type").startsWith("application/json"), "API JSON type");

            // Initial calibration export.
            r = http(port, "GET", "/api/export", null, null);
            eq(200, r.status, "export status");
            check(r.header("Content-Disposition") != null
                    && r.header("Content-Disposition").contains("servo_calibration.json"),
                    "export disposition");
            JsonObject exported = json(r.body);
            eq(1000, exported.getAsJsonObject("L1").getAsJsonObject("coxa")
                    .get("cal_a").getAsInt(), "seeded export L11 cal_a");
            eq(15, exported.getAsJsonObject("L1").getAsJsonObject("coxa")
                    .get("gpio").getAsInt(), "export keeps gpio");

            // USB connection, power and self-test.
            r = api(port, "/api/connect", "{\"port\":\"COM9\"}");
            checkError(r, 400, "请选择已识别的 Servo 2040 串口", "unknown port connect");
            r = api(port, "/api/connect", "{\"port\":\"USB OTG\"}");
            eq(200, r.status, "connect status (" + truncate(r.body) + ")");
            state = json(r.body);
            eq("USB OTG", state.get("port").getAsString(), "connected port");
            check(!state.get("enabled").getAsBoolean(), "connect leaves power off");
            check(state.get("supports_self_test").getAsBoolean(), "self test probe");
            eqPulses(new int[]{1500, 1500, 1500, 1500, 1500, 1500, 1500, 1500, 1500,
                    1500, 1500, 1500, 1500, 1500, 1500, 1500, 1500, 1500},
                    state.getAsJsonArray("pulses"), "connect pulses");
            eq(0, board.register(26), "relay off on connect");
            r = api(port, "/api/power", "{\"enabled\":true}");
            eq(200, r.status, "power on");
            check(json(r.body).get("enabled").getAsBoolean(), "power enabled state");
            eq(1, board.register(26), "relay on");
            r = api(port, "/api/power", "{\"enabled\":\"yes\"}");
            checkError(r, 400, "PWM 状态无效", "non-boolean power");
            r = api(port, "/api/self-test", "{\"enabled\":true}");
            eq(200, r.status, "self test start");
            state = json(r.body);
            check(state.get("self_test").getAsBoolean(), "self test flag");
            check(!state.get("enabled").getAsBoolean(), "self test disables power");
            eq(1, board.register(29), "self test register on");
            r = api(port, "/api/power", "{\"enabled\":true}");
            checkError(r, 400, "请先退出舵机自检", "power during self test");
            r = api(port, "/api/self-test", "{\"enabled\":false}");
            eq(200, r.status, "self test stop");
            eq(0, board.register(29), "self test register off");
            r = api(port, "/api/power", "{\"enabled\":true}");
            eq(200, r.status, "power on after self test");

            // Manual calibration flow for L11.
            state = getState(port);
            int l11 = channelIndex(state, "L11");
            r = api(port, "/api/move", "{\"joint\":\"L11\",\"delta\":7}");
            checkError(r, 400, "请选择 5 µs 或 20 µs 的微调步长", "invalid move step");
            r = api(port, "/api/clear", "{\"joint\":\"L11\"}");
            eq(200, r.status, "clear L11 calibration");
            state = json(r.body);
            check(!state.getAsJsonObject("samples").has("L11"), "L11 cleared");
            r = api(port, "/api/body-test", "{\"test\":\"stand\"}");
            checkError(r, 400, "请先完成 L11 的两点校准", "body precheck after clear");
            int[] unchanged = board.pulses();
            r = api(port, "/api/move-ring", "{\"ring\":1,\"angle\":5}");
            checkError(r, 400, "请先完成 L11 的两点校准", "ring precheck after clear");
            check(Arrays.equals(unchanged, board.pulses()), "missing calibration leaves pulses unchanged");
            r = api(port, "/api/move", "{\"joint\":\"L11\",\"delta\":20}");
            eq(200, r.status, "move delta 20");
            state = json(r.body);
            eq(1520, ints(state.getAsJsonArray("pulses"))[l11], "move delta state pulse");
            eq(1520, board.pulse(l11), "move delta board pulse");
            r = api(port, "/api/record", "{\"joint\":\"L11\",\"point\":\"cal_a\"}");
            eq(200, r.status, "record L11 cal_a");
            state = json(r.body);
            eq(1520, sample(state, "L11").get("cal_a").getAsInt(), "record L11 cal_a value");
            r = api(port, "/api/move", "{\"joint\":\"L11\",\"pulse\":2000}");
            eq(200, r.status, "move to 2000");
            state = json(r.body);
            eq(2000, ints(state.getAsJsonArray("pulses"))[l11], "move absolute pulse");
            eq(2000, board.pulse(l11), "move absolute board pulse");
            r = api(port, "/api/record", "{\"joint\":\"L11\",\"point\":\"cal_b\"}");
            eq(200, r.status, "record L11 cal_b");
            state = json(r.body);
            eq(1520, sample(state, "L11").get("cal_a").getAsInt(), "L11 cal_a kept");
            eq(2000, sample(state, "L11").get("cal_b").getAsInt(), "L11 cal_b value");
            r = api(port, "/api/record", "{\"joint\":\"L11\",\"point\":\"cal_a\"}");
            checkError(r, 400, "两个角度的脉宽相同", "duplicate calibration pulse");

            // Midpoint edit and persistence.
            r = api(port, "/api/midpoint", "{\"joint\":\"L11\",\"pulse\":250}");
            checkError(r, 400, "本路中位可设为", "midpoint out of range");
            r = api(port, "/api/midpoint", "{\"joint\":\"L11\",\"pulse\":1800}");
            eq(200, r.status, "midpoint update");
            state = json(r.body);
            eq(1560, sample(state, "L11").get("cal_a").getAsInt(), "shifted cal_a");
            eq(2040, sample(state, "L11").get("cal_b").getAsInt(), "shifted cal_b");
            JsonObject onDisk = readJson(DRAFT);
            eq(1560, onDisk.getAsJsonObject("L11").get("cal_a").getAsInt(), "draft cal_a on disk");
            eq(2040, onDisk.getAsJsonObject("L11").get("cal_b").getAsInt(), "draft cal_b on disk");
            r = http(port, "GET", "/api/export", null, null);
            eq(200, r.status, "export after calibration");
            exported = json(r.body);
            eq(1560, exported.getAsJsonObject("L1").getAsJsonObject("coxa")
                    .get("cal_a").getAsInt(), "export shifted L11");
            eq(2040, exported.getAsJsonObject("L1").getAsJsonObject("coxa")
                    .get("cal_b").getAsInt(), "export shifted L11 cal_b");

            r = api(port, "/api/move-ring", "{\"ring\":4,\"angle\":0}");
            eq(400, r.status, "invalid ring");
            r = api(port, "/api/move-ring", "{\"ring\":1,\"angle\":46}");
            eq(400, r.status, "invalid ring angle");
            for (int angle : new int[]{5, -45, 45, 0}) {
                int[] expected = board.pulses();
                for (String leg : new String[]{"L1", "L2", "L3", "R1", "R2", "R3"}) {
                    String joint = leg + "1";
                    JsonObject endpoints = sample(state, joint);
                    int a = endpoints.get("cal_a").getAsInt();
                    int b = endpoints.get("cal_b").getAsInt();
                    int center = (a + b) / 2;
                    expected[channelIndex(state, joint)] = (int) Math.rint(
                            center + ((angle < 0 ? a : b) - center) * Math.abs(angle) / 45.0);
                }
                r = api(port, "/api/move-ring", "{\"ring\":1,\"angle\":" + angle + "}");
                eq(200, r.status, "ring move " + angle);
                eqPulses(expected, json(r.body).getAsJsonArray("pulses"), "ring readback " + angle);
                check(Arrays.equals(expected, board.pulses()), "ring board and other channels " + angle);
            }

            // Long body test is blocked and can be cancelled by turning power off.
            r = api(port, "/api/body-test", "{\"test\":\"race\"}");
            eq(200, r.status, "body race start");
            state = json(r.body);
            check(state.get("body_running").getAsBoolean(), "body race running");
            r = api(port, "/api/move", "{\"joint\":\"L11\",\"delta\":5}");
            checkError(r, 400, "全身测试正在运行", "move during body test");
            r = api(port, "/api/power", "{\"enabled\":false}");
            eq(200, r.status, "cancel body with power off");
            state = json(r.body);
            check(!state.get("body_running").getAsBoolean(), "body cancelled");
            eq("全身测试已中止。", state.get("body_status").getAsString(), "body cancel status");
            check(!state.get("enabled").getAsBoolean(), "power off after cancelling body");
            r = api(port, "/api/power", "{\"enabled\":true}");
            eq(200, r.status, "power on for stand");

            // Short body test completes and 18 channels read back.
            r = api(port, "/api/body-test", "{\"test\":\"stand\"}");
            eq(200, r.status, "stand body test start");
            check(json(r.body).get("body_running").getAsBoolean(), "stand body running");
            state = waitUntil(port, s -> !s.get("body_running").getAsBoolean(),
                    5000, "stand body test completion");
            check(state.get("body_status").getAsString().contains("完成")
                    && state.get("body_status").getAsString().contains("18 路 PWM 回读通过"),
                    "body completion status: " + state.get("body_status").getAsString());
            int[] standPulses = expectedFrame(library, state,
                    motionFrame(library, "stand", 0));
            eqPulses(standPulses, state.getAsJsonArray("pulses"), "stand pulses state");
            check(Arrays.equals(standPulses, board.pulses()), "stand pulses on board");

            // Virtual joystick: enter teleoperation, block others, stop, timeout.
            r = api(port, "/api/drive-start", "{\"mode\":\"unknown\"}");
            checkError(r, 400, "请选择有效的行进模式。", "unknown drive mode");
            r = api(port, "/api/drive-start", "{\"mode\":3}");
            checkError(r, 400, "请选择有效的行进模式。", "non-string drive mode");
            check(!getState(port).get("drive_running").getAsBoolean(),
                    "invalid drive mode leaves drive stopped");
            r = api(port, "/api/drive-start", "{\"speed\":0.4}");
            checkError(r, 400, "速度倍率须为 0.5–1.5。", "drive speed below range");
            r = api(port, "/api/drive-start", "{\"speed\":1.6}");
            checkError(r, 400, "速度倍率须为 0.5–1.5。", "drive speed above range");
            r = api(port, "/api/drive-start", "{\"speed\":\"1.2\"}");
            checkError(r, 400, "速度倍率须为 0.5–1.5。", "drive speed string");
            r = api(port, "/api/drive-start", "{\"speed\":true}");
            checkError(r, 400, "速度倍率须为 0.5–1.5。", "drive speed boolean");
            check(!getState(port).get("drive_running").getAsBoolean(),
                    "invalid drive speed leaves drive stopped");
            r = api(port, "/api/drive-start", "{\"speed\":1.5}");
            eq(200, r.status, "drive start");
            String token = json(r.body).get("token").getAsString();
            check(!token.isEmpty(), "drive token");
            check(getState(port).get("drive_running").getAsBoolean(), "drive running");
            String driveStatus = "";
            for (int i = 0; i < 25; i++) {
                r = api(port, "/api/drive", drivePayload(token, 0.6, 0.0, 0.0));
                eq(200, r.status, "drive update");
                check(json(r.body).get("ok").getAsBoolean(), "drive ok");
                sleepMillis(60);
                state = getState(port);
                driveStatus = state.get("drive_status").getAsString();
                if (driveStatus.contains("正在遥控")) {
                    break;
                }
            }
            check(driveStatus.contains("正在遥控"), "drive enters teleop: " + driveStatus);
            r = api(port, "/api/move", "{\"joint\":\"L11\",\"delta\":5}");
            checkError(r, 400, "虚拟摇杆正在使用，请先松手", "move during drive");
            r = api(port, "/api/drive", drivePayload(token, 0.6, 0.0, 0.0));
            eq(200, r.status, "drive keepalive");
            r = api(port, "/api/drive",
                    "{\"token\":\"" + token + "\",\"x\":0.6,\"y\":0.0,\"turn\":0.2}");
            checkError(r, 400, "请选择平移或原地转向", "drive mixed axes");
            r = api(port, "/api/drive", drivePayload(token, 0.6, 0.0, 0.0));
            eq(200, r.status, "drive keepalive before stop");
            r = api(port, "/api/drive", "{\"token\":\"" + token + "\",\"stop\":true}");
            eq(200, r.status, "drive stop request");
            state = waitUntil(port, s -> !s.get("drive_running").getAsBoolean(),
                    6000, "drive stop completion");
            eq("已松开摇杆。已回到站姿（标准 · Standard）。", state.get("drive_status").getAsString(),
                    "drive stop status");
            eqPulses(standPulses, state.getAsJsonArray("pulses"), "drive returns to stand state");
            check(Arrays.equals(standPulses, board.pulses()), "drive returns to stand board");
            r = api(port, "/api/drive", drivePayload(token, 0.2, 0.0, 0.0));
            checkError(r, 400, "本次遥控已结束", "stale drive token");

            // Race drive mode uses its own home pose and profile label.
            r = api(port, "/api/drive-start", "{\"mode\":\"race\",\"race_factor\":3.01}");
            eq(400, r.status, "race factor above range");
            r = api(port, "/api/drive-start", "{\"mode\":\"race\",\"race_factor\":\"1.8\"}");
            eq(400, r.status, "race factor string");
            r = api(port, "/api/drive-start", "{\"mode\":\"standard\",\"race_factor\":1.8}");
            eq(400, r.status, "race factor requires Race mode");
            r = api(port, "/api/drive-start", "{\"mode\":\"race\",\"race_factor\":1.8}");
            eq(200, r.status, "race drive start");
            String raceToken = json(r.body).get("token").getAsString();
            String raceStatus = "";
            for (int i = 0; i < 25; i++) {
                r = api(port, "/api/drive", drivePayload(raceToken, 0.6, 0.0, 0.0));
                eq(200, r.status, "race drive update");
                check(json(r.body).get("ok").getAsBoolean(), "race drive ok");
                sleepMillis(60);
                raceStatus = getState(port).get("drive_status").getAsString();
                if (raceStatus.contains("正在遥控（竞速 · Race）")) {
                    break;
                }
            }
            check(raceStatus.contains("正在遥控（竞速 · Race）"),
                    "race drive enters teleop: " + raceStatus);
            r = api(port, "/api/drive", "{\"token\":\"" + raceToken + "\",\"stop\":true}");
            eq(200, r.status, "race drive stop request");
            state = waitUntil(port, s -> !s.get("drive_running").getAsBoolean(),
                    6000, "race drive stop completion");
            eq("已松开摇杆。已回到站姿（竞速 · Race）。", state.get("drive_status").getAsString(),
                    "race drive stop status");
            int[] raceStandPulses = expectedFrame(library, state, driveHomeFrame(library, "race"));
            eqPulses(raceStandPulses, state.getAsJsonArray("pulses"), "race drive home state");
            check(Arrays.equals(raceStandPulses, board.pulses()), "race drive home board");

            r = api(port, "/api/drive-start", "{}");
            eq(200, r.status, "second drive start");
            String token2 = json(r.body).get("token").getAsString();
            state = waitUntil(port, s -> !s.get("drive_running").getAsBoolean(),
                    3000, "drive timeout completion");
            check(state.get("drive_status").getAsString().contains("遥控信号超时。遥控已结束"),
                    "drive timeout status: " + state.get("drive_status").getAsString());
            r = api(port, "/api/drive", drivePayload(token2, 0.2, 0.0, 0.0));
            checkError(r, 400, "本次遥控已结束", "drive after timeout");

            // Unplug detection, reconnect with old firmware, disconnect.
            board.unplug();
            state = getState(port);
            check(state.get("port").isJsonNull(), "unplug disconnects state");
            check(state.get("notice").getAsString().startsWith("USB 连接已断开，PWM 状态未知。"),
                    "unplug notice: " + state.get("notice").getAsString());
            eq(0, state.getAsJsonArray("pulses").size(), "unplug clears pulses");
            board.attach();
            board.supportsSelfTest = false;
            r = api(port, "/api/connect", "{\"port\":\"USB OTG\"}");
            eq(200, r.status, "reconnect old firmware");
            state = json(r.body);
            check(!state.get("supports_self_test").getAsBoolean(), "old firmware self-test probe");
            r = api(port, "/api/self-test", "{\"enabled\":true}");
            checkError(r, 400, "当前固件没有自检模式", "old firmware self test");
            r = api(port, "/api/disconnect", "{}");
            eq(200, r.status, "disconnect");
            state = json(r.body);
            check(state.get("port").isJsonNull(), "disconnect clears port");
            check(!state.get("enabled").getAsBoolean(), "disconnect clears power");

            // Serial failure maps to 503 and clears the connection.
            board.supportsSelfTest = true;
            r = api(port, "/api/connect", "{\"port\":\"USB OTG\"}");
            eq(200, r.status, "final reconnect");
            r = api(port, "/api/power", "{\"enabled\":true}");
            eq(200, r.status, "final power on");
            board.failNextRead = true;
            r = api(port, "/api/move", "{\"joint\":\"L11\",\"delta\":5}");
            checkError(r, 503, "操作失败，已断开串口。", "serial read failure");
            JsonObject failure = json(r.body);
            state = failure.getAsJsonObject("state");
            check(state.get("port").isJsonNull(), "serial failure disconnects");
            check(state.get("notice").getAsString().contains("模拟串口读取超时"),
                    "serial failure notice: " + state.get("notice").getAsString());
        } finally {
            server.stop();
            backend.shutdown();
        }
    }

    private static void runStockFirmwareScenario() throws Exception {
        JsonObject config = readJson(new File(ROOT, "hexapod-jetson/servo_calibration.json"));
        JsonObject library = readJson(new File(ASSETS, "servo2040_body_tests.json"));
        FakeBoard board = new FakeBoard();
        board.startupText = "Calibration mode - press a key"
                .getBytes(StandardCharsets.UTF_8);
        ServoBackend backend = new ServoBackend(config, library, DRAFT, board);
        BridgeServer server = new BridgeServer(0, backend, assetLoader());
        server.start();
        try {
            int port = server.getPort();
            Resp r = http(port, "GET", "/api/state", null, null);
            eq(200, r.status, "stock scenario state");
            JsonObject state = json(r.body);
            eq(1560, sample(state, "L11").get("cal_a").getAsInt(), "draft reload cal_a");
            eq(2040, sample(state, "L11").get("cal_b").getAsInt(), "draft reload cal_b");
            r = api(port, "/api/connect", "{\"port\":\"USB OTG\"}");
            checkError(r, 400, "板上固件在输出串口文本", "stock firmware rejection");
            state = json(r.body).getAsJsonObject("state");
            check(state.get("port").isJsonNull(), "stock firmware stays disconnected");
        } finally {
            server.stop();
            backend.shutdown();
        }
    }

    private static void writeSeedDraft() throws IOException {
        Files.createDirectories(DRAFT.getParentFile().toPath());
        JsonObject samples = new JsonObject();
        for (String leg : new String[]{"L1", "L2", "L3", "R1", "R2", "R3"}) {
            for (int ring = 1; ring <= 3; ring++) {
                JsonObject row = new JsonObject();
                boolean reversed = leg.equals("R1") && ring == 1;
                row.addProperty("cal_a", reversed ? 2001 : 1000);
                row.addProperty("cal_b", reversed ? 1000 : 2000);
                samples.add(leg + ring, row);
            }
        }
        Files.writeString(DRAFT.toPath(), GSON.toJson(samples) + "\n",
                StandardCharsets.UTF_8);
    }

    private static JsonObject readJson(File file) throws IOException {
        return JsonParser.parseString(Files.readString(file.toPath(), StandardCharsets.UTF_8))
                .getAsJsonObject();
    }

    private static StaticAssets assetLoader() {
        return name -> {
            if (name == null || name.contains("..") || name.startsWith("/")
                    || name.startsWith("\\")) {
                throw new IOException("invalid asset name");
            }
            return Files.readAllBytes(new File(ASSETS, name).toPath());
        };
    }

    private static Resp http(int port, String method, String path,
                             Map<String, String> headers, String body) throws IOException {
        Map<String, String> extra = headers == null ? Collections.emptyMap() : headers;
        boolean hostProvided = false;
        for (String key : extra.keySet()) {
            if ("host".equalsIgnoreCase(key)) {
                hostProvided = true;
            }
        }
        byte[] payload = body == null ? null : body.getBytes(StandardCharsets.UTF_8);
        StringBuilder head = new StringBuilder();
        head.append(method).append(' ').append(path).append(" HTTP/1.1\r\n");
        if (!hostProvided) {
            head.append("Host: 127.0.0.1:").append(port).append("\r\n");
        }
        head.append("Connection: close\r\n");
        for (Map.Entry<String, String> entry : extra.entrySet()) {
            head.append(entry.getKey()).append(": ").append(entry.getValue()).append("\r\n");
        }
        if (payload != null) {
            head.append("Content-Length: ").append(payload.length).append("\r\n");
        }
        head.append("\r\n");

        Socket socket = new Socket();
        try {
            socket.connect(new InetSocketAddress("127.0.0.1", port), 5000);
            socket.setSoTimeout(15000);
            OutputStream output = socket.getOutputStream();
            output.write(head.toString().getBytes(StandardCharsets.ISO_8859_1));
            if (payload != null) {
                output.write(payload);
            }
            output.flush();
            InputStream input = socket.getInputStream();
            ByteArrayOutputStream raw = new ByteArrayOutputStream();
            byte[] tail = new byte[4];
            int tailCount = 0;
            while (true) {
                int b = input.read();
                if (b < 0) {
                    throw new IOException("connection closed before response headers");
                }
                raw.write(b);
                if (tailCount < 4) {
                    tail[tailCount++] = (byte) b;
                } else {
                    tail[0] = tail[1];
                    tail[1] = tail[2];
                    tail[2] = tail[3];
                    tail[3] = (byte) b;
                }
                if (tailCount == 4 && tail[0] == '\r' && tail[1] == '\n'
                        && tail[2] == '\r' && tail[3] == '\n') {
                    break;
                }
            }
            byte[] allHead = raw.toByteArray();
            String headerText = new String(allHead, 0, allHead.length - 4,
                    StandardCharsets.ISO_8859_1);
            String[] lines = headerText.split("\r\n");
            String[] statusParts = lines[0].split(" ", 3);
            int status = Integer.parseInt(statusParts[1]);
            Map<String, String> responseHeaders = new LinkedHashMap<>();
            for (int i = 1; i < lines.length; i++) {
                int colon = lines[i].indexOf(':');
                if (colon > 0) {
                    responseHeaders.put(lines[i].substring(0, colon).trim().toLowerCase(Locale.ROOT),
                            lines[i].substring(colon + 1).trim());
                }
            }
            byte[] responseBody;
            String lengthHeader = responseHeaders.get("content-length");
            if (lengthHeader != null) {
                int length = Integer.parseInt(lengthHeader);
                responseBody = new byte[length];
                int offset = 0;
                while (offset < length) {
                    int count = input.read(responseBody, offset, length - offset);
                    if (count < 0) {
                        throw new IOException("connection closed inside response body");
                    }
                    offset += count;
                }
            } else {
                responseBody = input.readAllBytes();
            }
            return new Resp(status, responseHeaders,
                    new String(responseBody, StandardCharsets.UTF_8));
        } finally {
            socket.close();
        }
    }

    private static Map<String, String> hdr(String... pairs) {
        Map<String, String> map = new LinkedHashMap<>();
        for (int i = 0; i < pairs.length; i += 2) {
            map.put(pairs[i], pairs[i + 1]);
        }
        return map;
    }

    private static Resp api(int port, String path, String body) throws IOException {
        return http(port, "POST", path,
                hdr("Content-Type", "application/json"), body);
    }

    private static Resp getStateRequest(int port) throws IOException {
        return http(port, "GET", "/api/state", null, null);
    }

    private static JsonObject getState(int port) throws IOException {
        Resp r = getStateRequest(port);
        eq(200, r.status, "GET /api/state (" + truncate(r.body) + ")");
        return json(r.body);
    }

    private static JsonObject waitUntil(int port, Predicate<JsonObject> condition,
                                       long timeoutMs, String description) throws IOException {
        long deadline = System.nanoTime() + timeoutMs * 1_000_000L;
        JsonObject last = null;
        while (System.nanoTime() < deadline) {
            last = getState(port);
            if (condition.test(last)) {
                return last;
            }
            sleepMillis(50);
        }
        throw new AssertionError("timed out waiting for " + description
                + "; last state=" + truncate(GSON.toJson(last)));
    }

    private static JsonObject json(String body) {
        return JsonParser.parseString(body).getAsJsonObject();
    }

    private static JsonObject sample(JsonObject state, String label) {
        return state.getAsJsonObject("samples").getAsJsonObject(label);
    }

    private static JsonArray intsArray(int[] values) {
        JsonArray array = new JsonArray();
        for (int value : values) {
            array.add(value);
        }
        return array;
    }

    private static int[] ints(JsonArray array) {
        int[] result = new int[array.size()];
        for (int i = 0; i < result.length; i++) {
            result[i] = array.get(i).getAsInt();
        }
        return result;
    }

    private static int channelIndex(JsonObject state, String label) {
        return state.getAsJsonObject("joints").getAsJsonObject(label)
                .get("channel").getAsInt() - 1;
    }

    private static JsonArray motionFrame(JsonObject library, String id, int frameIndex) {
        for (JsonElement element : library.getAsJsonArray("tests")) {
            JsonObject motion = element.getAsJsonObject();
            if (id.equals(motion.get("id").getAsString())) {
                return motion.getAsJsonArray("frames").get(frameIndex).getAsJsonArray();
            }
        }
        throw new AssertionError("motion not found: " + id);
    }

    private static JsonArray driveHomeFrame(JsonObject library, String id) {
        for (JsonElement element : library.getAsJsonArray("drive")) {
            JsonObject profile = element.getAsJsonObject();
            if (id.equals(profile.get("id").getAsString())) {
                return profile.getAsJsonArray("home").get(0).getAsJsonArray();
            }
        }
        throw new AssertionError("drive mode not found: " + id);
    }

    private static int[] expectedFrame(JsonObject library, JsonObject state, JsonArray frame) {
        JsonArray labels = library.getAsJsonArray("joints");
        int scale = library.get("scale").getAsInt();
        JsonObject joints = state.getAsJsonObject("joints");
        JsonObject samples = state.getAsJsonObject("samples");
        int[] result = new int[18];
        for (int i = 0; i < labels.size(); i++) {
            String label = labels.get(i).getAsString();
            int channel = joints.getAsJsonObject(label).get("channel").getAsInt() - 1;
            JsonObject calibration = samples.getAsJsonObject(label);
            int a = calibration.get("cal_a").getAsInt();
            int b = calibration.get("cal_b").getAsInt();
            double value = frame.get(i).getAsDouble();
            int midpoint = (a + b) / 2;
            int offset = (int) (value * (b - a) / (2.0 * scale));
            result[channel] = midpoint + offset;
        }
        return result;
    }

    private static String drivePayload(String token, double x, double y, double turn) {
        JsonObject payload = new JsonObject();
        payload.addProperty("token", token);
        payload.addProperty("x", x);
        payload.addProperty("y", y);
        payload.addProperty("turn", turn);
        return payload.toString();
    }

    private static void checkError(Resp response, int status, String contains, String label) {
        eq(status, response.status, label + " status (" + truncate(response.body) + ")");
        JsonObject body = json(response.body);
        check(body.has("error"), label + " has error field");
        String error = body.get("error").getAsString();
        check(error.contains(contains), label + " error expected <" + contains
                + "> but was <" + error + ">");
    }

    private static void eqPulses(int[] expected, JsonArray actual, String message) {
        int[] values = ints(actual);
        check(Arrays.equals(expected, values), message + ": expected="
                + Arrays.toString(expected) + " actual=" + Arrays.toString(values));
    }

    private static void eq(Object expected, Object actual, String message) {
        if (!Objects.equals(expected, actual)) {
            throw new AssertionError(message + ": expected <" + expected
                    + "> but was <" + actual + ">");
        }
        checks++;
    }

    private static void check(boolean condition, String message) {
        if (!condition) {
            throw new AssertionError(message);
        }
        checks++;
    }

    private static void sleepMillis(long milliseconds) {
        try {
            Thread.sleep(milliseconds);
        } catch (InterruptedException error) {
            Thread.currentThread().interrupt();
            throw new AssertionError("interrupted", error);
        }
    }

    private static String truncate(String text) {
        if (text == null) {
            return "";
        }
        return text.length() <= 700 ? text : text.substring(0, 700) + "...";
    }

    private static final class Resp {
        final int status;
        final Map<String, String> headers;
        final String body;

        Resp(int status, Map<String, String> headers, String body) {
            this.status = status;
            this.headers = headers;
            this.body = body;
        }

        String header(String name) {
            return headers.get(name.toLowerCase(Locale.ROOT));
        }
    }

    private static final class FakeBoard implements DeviceSource {
        final Object monitor = new Object();
        final int[] reg = new int[30];
        volatile boolean attached = true;
        volatile boolean supportsSelfTest = true;
        volatile byte[] startupText = new byte[0];
        volatile boolean failNextRead;
        volatile boolean failNextWrite;

        FakeBoard() {
            Arrays.fill(reg, 0, 18, 1500);
        }

        @Override
        public List<String> availablePorts() {
            synchronized (monitor) {
                return attached ? Collections.singletonList("USB OTG")
                        : Collections.emptyList();
            }
        }

        @Override
        public ServoTransport open(String portName) throws IOException {
            synchronized (monitor) {
                if (!attached) {
                    throw new IOException("模拟 USB 设备未连接");
                }
                if (!"USB OTG".equals(portName)) {
                    throw new IOException("未知串口");
                }
                return new FakeTransport(this);
            }
        }

        int register(int number) {
            synchronized (monitor) {
                return reg[number];
            }
        }

        int pulse(int channel) {
            synchronized (monitor) {
                return reg[channel];
            }
        }

        int[] pulses() {
            synchronized (monitor) {
                return Arrays.copyOf(reg, 18);
            }
        }

        void attach() {
            attached = true;
        }

        void unplug() {
            attached = false;
        }
    }

    private static final class FakeTransport implements ServoTransport {
        private final FakeBoard board;
        private final ByteArrayOutputStream replies = new ByteArrayOutputStream();
        private volatile boolean closed;

        FakeTransport(FakeBoard board) {
            this.board = board;
        }

        @Override
        public String portName() {
            return "USB OTG";
        }

        @Override
        public void write(byte[] data) throws IOException {
            synchronized (board.monitor) {
                ensureOpen();
                if (board.failNextWrite) {
                    board.failNextWrite = false;
                    throw new IOException("模拟串口写入失败");
                }
                if (data == null || data.length < 3) {
                    throw new IOException("模拟无效请求");
                }
                int command = data[0] & 0xFF;
                int index = data[1] & 0xFF;
                int count = data[2] & 0xFF;
                if (command == ServoProtocol.GET) {
                    if (index == ServoProtocol.SELF_TEST_MODE
                            && !board.supportsSelfTest) {
                        return;
                    }
                    byte[] reply = new byte[3 + 2 * count];
                    reply[0] = data[0];
                    reply[1] = data[1];
                    reply[2] = data[2];
                    for (int i = 0; i < count; i++) {
                        int value = 0;
                        if (index + i >= 0 && index + i < board.reg.length) {
                            value = board.reg[index + i];
                        }
                        reply[3 + 2 * i] = (byte) (value & 0x7F);
                        reply[4 + 2 * i] = (byte) ((value >> 7) & 0x7F);
                    }
                    replies.write(reply, 0, reply.length);
                } else if (command == ServoProtocol.SET) {
                    if (3 + 2 * count > data.length) {
                        throw new IOException("模拟请求长度无效");
                    }
                    for (int i = 0; i < count; i++) {
                        int value = (data[3 + 2 * i] & 0x7F)
                                | ((data[4 + 2 * i] & 0x7F) << 7);
                        if (index + i >= 0 && index + i < board.reg.length) {
                            board.reg[index + i] = value;
                        }
                    }
                } else {
                    throw new IOException("模拟未知命令");
                }
            }
        }

        @Override
        public byte[] readExact(int length) throws IOException {
            synchronized (board.monitor) {
                ensureOpen();
                if (board.failNextRead) {
                    board.failNextRead = false;
                    throw new IoTimeoutException("模拟串口读取超时");
                }
                byte[] all = replies.toByteArray();
                if (all.length < length) {
                    throw new IoTimeoutException("模拟串口回包不完整");
                }
                byte[] result = Arrays.copyOf(all, length);
                replies.reset();
                replies.write(all, length, all.length - length);
                return result;
            }
        }

        @Override
        public byte[] readAvailable(int maxBytes, long timeoutMs) throws IOException {
            synchronized (board.monitor) {
                ensureOpen();
                byte[] text = board.startupText;
                if (text != null && text.length > 0) {
                    board.startupText = new byte[0];
                    return Arrays.copyOf(text, Math.min(maxBytes, text.length));
                }
                return new byte[0];
            }
        }

        @Override
        public void close() {
            closed = true;
        }

        private void ensureOpen() throws IOException {
            if (closed) {
                throw new IOException("模拟串口已关闭");
            }
            if (!board.attached) {
                throw new IOException("模拟 USB 已断开");
            }
        }
    }
}
