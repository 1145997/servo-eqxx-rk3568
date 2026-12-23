package com.servo2040.bridge;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collection;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.locks.ReentrantLock;

/**
 * Java port of the Calibrator in tools/servo2040_web.py.
 * All mutable state is guarded by one reentrant lock, matching the Python RLock.
 */
public final class ServoBackend {
    static final int MIN_US = 500;
    static final int MAX_US = 2500;
    static final double BODY_FRAME_SECONDS = 0.04;
    static final double WALK_FRAME_SECONDS = 0.02;
    private static final int WALK_PWM_STEP_US = 60;
    private static final int POSE_PWM_STEP_US = 20;
    static final double DRIVE_TIMEOUT_SECONDS = 0.45;
    static final double MIN_DRIVE_SPEED = 0.5;
    static final double MAX_DRIVE_SPEED = 1.5;
    private static final int CHANNEL_COUNT = ServoProtocol.CHANNEL_COUNT;
    private static final String[] JOINT_TYPES = {"coxa", "femur", "tibia"};
    private static final String[] POINTS = {"cal_a", "cal_b"};

    private static final Gson GSON = new GsonBuilder()
            .serializeNulls()
            .setPrettyPrinting()
            .disableHtmlEscaping()
            .create();

    private final ReentrantLock lock = new ReentrantLock();
    private final JsonObject config;
    private final File draftFile;
    private final DeviceSource deviceSource;
    private final BodyLibrary library;
    private final LinkedHashMap<String, Joint> joints = new LinkedHashMap<>();
    private final LinkedHashMap<String, Integer> jointIndices = new LinkedHashMap<>();

    private JsonObject samples = new JsonObject();
    private ServoTransport port;
    private boolean enabled;
    private boolean selfTest;
    private boolean supportsSelfTest;
    private int[] pulses = new int[0];
    private String notice = "";
    private BodyRun bodyRun;
    private String bodyStatus = "";
    private DriveRun driveRun;
    private String driveStatus = "";

    public ServoBackend(JsonObject config, JsonObject bodyLibraryJson, File draftFile,
                        DeviceSource deviceSource) {
        if (config == null || draftFile == null || deviceSource == null) {
            throw new IllegalArgumentException("backend input missing");
        }
        this.config = config.deepCopy();
        this.draftFile = draftFile;
        this.deviceSource = deviceSource;
        for (Map.Entry<String, JsonElement> legEntry : this.config.entrySet()) {
            String leg = legEntry.getKey();
            JsonObject legObject = JsonSupport.asObject(legEntry.getValue());
            if (legObject == null) {
                throw new IllegalArgumentException("bad leg config: " + leg);
            }
            for (int ring = 1; ring <= JOINT_TYPES.length; ring++) {
                JsonObject jointObject = JsonSupport.asObject(legObject.get(JOINT_TYPES[ring - 1]));
                Integer gpio = jointObject == null ? null : JsonSupport.exactInt(jointObject.get("gpio"));
                if (gpio == null) {
                    throw new IllegalArgumentException("bad gpio config: " + leg + "." + JOINT_TYPES[ring - 1]);
                }
                String label = leg + ring;
                Joint joint = new Joint(leg, JOINT_TYPES[ring - 1], ring, gpio + 1);
                joints.put(label, joint);
                jointIndices.put(label, joint.channel - 1);
            }
        }
        this.library = BodyLibrary.parse(bodyLibraryJson, jointIndices);
        this.samples = loadSamples();
    }

    private JsonObject loadSamples() {
        if (!draftFile.exists()) {
            return new JsonObject();
        }
        try {
            String text = readText(draftFile);
            JsonElement element = JsonParser.parseString(text);
            if (element.isJsonObject()) {
                return element.getAsJsonObject();
            }
            BridgeLog.warn("校准草稿不是 JSON 对象，忽略: " + draftFile, null);
        } catch (RuntimeException | IOException error) {
            BridgeLog.warn("无法读取校准草稿: " + draftFile, error);
        }
        return new JsonObject();
    }

    public void shutdown() {
        lock.lock();
        try {
            try {
                disconnectLocked();
            } catch (IOException error) {
                BridgeLog.warn("关闭串口连接时出错", error);
            }
        } finally {
            lock.unlock();
        }
    }

    public boolean isConnected() {
        lock.lock();
        try {
            return port != null;
        } finally {
            lock.unlock();
        }
    }

    public String connectedPort() {
        lock.lock();
        try {
            return port == null ? null : port.portName();
        } finally {
            lock.unlock();
        }
    }

    public String notice() {
        lock.lock();
        try {
            return notice;
        } finally {
            lock.unlock();
        }
    }

    public void setNotice(String message) {
        lock.lock();
        try {
            notice = message == null ? "" : message;
        } finally {
            lock.unlock();
        }
    }

    /** Checks whether the connected USB device is still present. */
    public void pollSource() {
        lock.lock();
        try {
            disconnectIfMissingLocked(deviceSource.availablePorts());
        } finally {
            lock.unlock();
        }
    }

    public JsonObject state() {
        lock.lock();
        try {
            return stateLocked();
        } finally {
            lock.unlock();
        }
    }

    private JsonObject stateLocked() {
        List<String> ports = deviceSource.availablePorts();
        if (ports == null) {
            ports = new ArrayList<>();
        }
        disconnectIfMissingLocked(ports);

        JsonObject state = new JsonObject();
        JsonArray portArray = new JsonArray();
        for (String item : ports) {
            portArray.add(item);
        }
        state.add("ports", portArray);
        state.addProperty("port", port == null ? null : port.portName());
        state.addProperty("enabled", enabled);
        state.addProperty("self_test", selfTest);
        state.addProperty("supports_self_test", supportsSelfTest);
        state.addProperty("body_running", bodyRun != null);
        state.addProperty("body_status", bodyStatus);
        JsonArray tests = new JsonArray();
        for (BodyLibrary.Motion motion : library.motions.values()) {
            tests.add(motion.info.deepCopy());
        }
        state.add("body_tests", tests);
        state.addProperty("drive_ready", !library.drives.isEmpty());
        JsonArray modes = new JsonArray();
        for (BodyLibrary.DriveProfile profile : library.drives.values()) {
            JsonObject mode = new JsonObject();
            mode.addProperty("id", profile.id);
            mode.addProperty("label", profile.label);
            mode.addProperty("description", profile.description);
            modes.add(mode);
        }
        state.add("drive_modes", modes);
        state.addProperty("drive_running", driveRun != null);
        state.addProperty("drive_status", driveStatus);
        state.addProperty("forward_running", bodyRun != null);
        state.addProperty("forward_status", bodyStatus);
        JsonObject jointObject = new JsonObject();
        for (Map.Entry<String, Joint> entry : joints.entrySet()) {
            Joint joint = entry.getValue();
            JsonObject value = new JsonObject();
            value.addProperty("leg", joint.leg);
            value.addProperty("joint", joint.joint);
            value.addProperty("ring", joint.ring);
            value.addProperty("channel", joint.channel);
            jointObject.add(entry.getKey(), value);
        }
        state.add("joints", jointObject);
        state.add("pulses", intArray(pulses));
        state.add("samples", samples.deepCopy());
        JsonArray limits = new JsonArray();
        limits.add(MIN_US);
        limits.add(MAX_US);
        state.add("limits", limits);
        state.addProperty("notice", notice);
        return state;
    }

    private void disconnectIfMissingLocked(List<String> ports) {
        if (port != null && !ports.contains(port.portName())) {
            cancelBodyTestLocked("全身测试因 USB 断开而中止。");
            cancelDriveLocked("USB 已断开，遥控已中止。");
            notice = "USB 连接已断开，PWM 状态未知。重新接入后请重新连接。";
            port.close();
            port = null;
            enabled = false;
            selfTest = false;
            supportsSelfTest = false;
            pulses = new int[0];
        }
    }

    private void connectLocked(Object deviceObject) throws IOException {
        List<String> ports = deviceSource.availablePorts();
        if (ports == null) {
            ports = new ArrayList<>();
        }
        String device = stringValue(deviceObject);
        if (device == null || !ports.contains(device)) {
            throw new RequestError("请选择已识别的 Servo 2040 串口。");
        }
        if (port != null) {
            disconnectLocked();
        }
        ServoTransport opened = deviceSource.open(device);
        try {
            // The stock calibration firmware treats the first byte as a keypress.
            sleepMillis(2600);
            byte[] startup = opened.readAvailable(256, 200);
            if (startup != null && startup.length > 0) {
                throw new RequestError("板上固件在输出串口文本。请使用项目的 Chica 通信固件。");
            }
            ServoProtocol.getValues(opened, 0, CHANNEL_COUNT);
            ServoProtocol.setValue(opened, ServoProtocol.RELAY, 0);
            int[] initialPulses = ServoProtocol.getValues(opened, 0, CHANNEL_COUNT);
            boolean supports;
            try {
                supports = ServoProtocol.getValues(opened, ServoProtocol.SELF_TEST_MODE, 1)[0] == 0;
            } catch (ProtocolException | IoTimeoutException error) {
                // Older Chica firmware does not expose the self-test register.
                supports = false;
            }
            port = opened;
            pulses = initialPulses;
            enabled = false;
            selfTest = false;
            supportsSelfTest = supports;
            notice = "";
            driveStatus = "";
        } catch (IOException | RuntimeException error) {
            opened.close();
            throw error;
        }
    }

    private void disconnectLocked() throws IOException {
        cancelBodyTestLocked("全身测试已中止。");
        cancelDriveLocked("遥控已中止。");
        if (port == null) {
            return;
        }
        ServoTransport current = port;
        try {
            ServoProtocol.setValue(current, ServoProtocol.RELAY, 0);
        } finally {
            current.close();
            port = null;
            enabled = false;
            selfTest = false;
            supportsSelfTest = false;
            pulses = new int[0];
        }
    }

    private void handleSerialErrorLocked(Throwable error) {
        String message = error.getMessage() == null ? "" : error.getMessage();
        try {
            disconnectLocked();
            notice = "操作失败，已断开串口。" + message;
        } catch (IOException closeError) {
            notice = "串口通信异常，PWM 状态未知。" + message;
        }
    }

    public void handleSerialError(Throwable error) {
        lock.lock();
        try {
            handleSerialErrorLocked(error);
        } finally {
            lock.unlock();
        }
    }

    private int indexOf(Object nameObject) {
        String name = stringValue(nameObject);
        if (name == null || !joints.containsKey(name)) {
            throw new RequestError("请选择一个关节。");
        }
        return joints.get(name).channel - 1;
    }

    private void powerLocked(JsonElement enabledElement) throws IOException {
        if (port == null) {
            throw new RequestError("请先连接 Servo 2040。");
        }
        Boolean value = JsonSupport.strictBoolean(enabledElement);
        if (value == null) {
            throw new RequestError("PWM 状态无效。");
        }
        boolean newEnabled = value;
        if (newEnabled && selfTest) {
            throw new RequestError("请先退出舵机自检。");
        }
        if (!newEnabled) {
            cancelBodyTestLocked("全身测试已中止。");
            cancelDriveLocked("遥控已中止。");
        }
        ServoProtocol.setValue(port, ServoProtocol.RELAY, newEnabled ? 1 : 0);
        pulses = ServoProtocol.getValues(port, 0, CHANNEL_COUNT);
        enabled = newEnabled;
        selfTest = false;
    }

    private void setSelfTestLocked(JsonElement enabledElement) throws IOException {
        if (port == null) {
            throw new RequestError("请先连接 Servo 2040。");
        }
        if (!supportsSelfTest) {
            throw new RequestError("当前固件没有自检模式。");
        }
        Boolean value = JsonSupport.strictBoolean(enabledElement);
        if (value == null) {
            throw new RequestError("自检模式状态无效。");
        }
        boolean newEnabled = value;
        if (selfTest == newEnabled) {
            return;
        }
        ServoProtocol.setValue(port, ServoProtocol.SELF_TEST_MODE, newEnabled ? 1 : 0);
        if (ServoProtocol.getValues(port, ServoProtocol.SELF_TEST_MODE, 1)[0] != (newEnabled ? 1 : 0)) {
            throw new ProtocolException("自检模式回读不一致。");
        }
        pulses = ServoProtocol.getValues(port, 0, CHANNEL_COUNT);
        selfTest = newEnabled;
        enabled = false;
    }

    private int readJointLocked(int index) throws IOException {
        if (port == null || !enabled) {
            throw new RequestError("请先连接并启用 PWM。");
        }
        int current = ServoProtocol.getValues(port, index, 1)[0];
        if (pulses.length == CHANNEL_COUNT) {
            pulses[index] = current;
        }
        return current;
    }

    private void moveLocked(JsonObject payload) throws IOException {
        int index = indexOf(payload.get("joint"));
        int current = readJointLocked(index);
        int pulse;
        if (payload.has("delta")) {
            Integer deltaValue = JsonSupport.exactInt(payload.get("delta"));
            if (deltaValue == null || !(deltaValue == -20 || deltaValue == -5
                    || deltaValue == 5 || deltaValue == 20)) {
                throw new RequestError("请选择 5 µs 或 20 µs 的微调步长。");
            }
            pulse = Math.min(MAX_US, Math.max(MIN_US, current + deltaValue));
        } else {
            Integer pulseValue = JsonSupport.exactInt(payload.get("pulse"));
            if (pulseValue == null || pulseValue < MIN_US || pulseValue > MAX_US) {
                throw new RequestError("脉宽须为 " + MIN_US + "–" + MAX_US + " µs 的整数。");
            }
            pulse = pulseValue;
        }
        if (current < MIN_US || current > MAX_US) {
            throw new RequestError("当前回读 " + current + " µs 超出这批舵机的校准范围。");
        }
        int step = pulse > current ? 20 : -20;
        for (int waypoint = current + step;
             step > 0 ? waypoint < pulse : waypoint > pulse;
             waypoint += step) {
            ServoProtocol.setValue(port, index, waypoint);
            sleepMillis(30);
        }
        ServoProtocol.setPulseAndReadBack(port, index + 1, pulse);
        pulses[index] = pulse;
    }

    private LinkedHashMap<String, int[]> calibrationEndpointsLocked(Collection<String> labels) {
        LinkedHashMap<String, int[]> endpoints = new LinkedHashMap<>();
        List<String> missing = new ArrayList<>();
        for (String label : labels) {
            JsonObject sample = JsonSupport.asObject(samples.get(label));
            Integer a = sample == null ? null : JsonSupport.exactInt(sample.get(POINTS[0]));
            Integer b = sample == null ? null : JsonSupport.exactInt(sample.get(POINTS[1]));
            if (a == null || b == null
                    || a < MIN_US || a > MAX_US || b < MIN_US || b > MAX_US
                    || a.intValue() == b.intValue()) {
                missing.add(label);
            } else {
                endpoints.put(label, new int[]{a, b});
            }
        }
        if (!missing.isEmpty()) {
            throw new RequestError("请先完成 " + String.join("、", missing) + " 的两点校准。");
        }
        return endpoints;
    }

    private void moveLegLocked(Object legObject, Object angleObject) throws IOException {
        String leg = stringValue(legObject);
        if (leg == null || !config.has(leg)) {
            throw new RequestError("请选择一条腿。");
        }
        Integer angle = integerValue(angleObject);
        if (angle == null || !(angle == 45 || angle == -45 || angle == 0)) {
            throw new RequestError("联动角度须为 +45°、−45° 或 0°。");
        }
        List<String> labels = new ArrayList<>();
        for (int ring = 1; ring <= JOINT_TYPES.length; ring++) {
            labels.add(leg + ring);
        }
        moveGroupLocked(labels, angle, leg);
    }

    private void moveRingLocked(Integer ring, Integer angle) throws IOException {
        if (ring == null || ring < 1 || ring > JOINT_TYPES.length) {
            throw new RequestError("请选择第一、第二或第三圈。");
        }
        if (angle == null || angle < -45 || angle > 45) {
            throw new RequestError("联动角度须为 −45° 到 +45° 的整数。");
        }
        List<String> labels = new ArrayList<>();
        for (String leg : config.keySet()) {
            labels.add(leg + ring);
        }
        moveGroupLocked(labels, angle, "第 " + ring + " 圈");
    }

    private void moveGroupLocked(List<String> labels, int angle, String name) throws IOException {
        if (port == null || !enabled || selfTest) {
            throw new RequestError("请先连接并启用手动 PWM。");
        }
        LinkedHashMap<String, int[]> endpoints = calibrationEndpointsLocked(labels);
        LinkedHashMap<Integer, Integer> targets = new LinkedHashMap<>();
        for (Map.Entry<String, int[]> entry : endpoints.entrySet()) {
            int a = entry.getValue()[0];
            int b = entry.getValue()[1];
            int center = (a + b) / 2;
            int endpoint = angle < 0 ? a : b;
            int target = (int) Math.rint(center + (endpoint - center) * Math.abs(angle) / 45.0);
            targets.put(indexOf(entry.getKey()), target);
        }

        int first = Integer.MAX_VALUE;
        int last = Integer.MIN_VALUE;
        for (int index : targets.keySet()) {
            first = Math.min(first, index);
            last = Math.max(last, index);
        }
        int count = last - first + 1;
        int[] current = ServoProtocol.getValues(port, first, count);
        for (int index : targets.keySet()) {
            int value = current[index - first];
            if (value < MIN_US || value > MAX_US) {
                throw new RequestError(name + "有一路脉宽超出范围，请先检查当前设置。");
            }
        }
        int[] goal = new int[count];
        for (int offset = 0; offset < count; offset++) {
            Integer target = targets.get(first + offset);
            goal[offset] = target == null ? current[offset] : target;
        }
        for (int[] frame : rampFrames(current, goal, POSE_PWM_STEP_US)) {
            ServoProtocol.setValues(port, first, frame);
            if (!Arrays.equals(frame, goal)) {
                sleepMillis(30);
            }
        }
        int[] actual = ServoProtocol.getValues(port, first, count);
        if (!Arrays.equals(actual, goal)) {
            throw new ProtocolException(name + "脉宽回读不一致：设定 "
                    + Arrays.toString(goal) + "，回读 " + Arrays.toString(actual));
        }
        if (pulses.length == CHANNEL_COUNT) {
            System.arraycopy(actual, 0, pulses, first, count);
        }
    }

    private void startBodyTestLocked(Object selectionObject) throws IOException {
        if (library.motions.isEmpty()) {
            throw new RequestError("无法读取全身测试动作库。");
        }
        String selection = stringValue(selectionObject);
        if (selection == null || !library.motions.containsKey(selection)) {
            throw new RequestError("请选择一个全身测试动作。");
        }
        if (port == null || !enabled || selfTest) {
            throw new RequestError("请先连接并启用手动 PWM。");
        }
        LinkedHashMap<String, int[]> endpoints = calibrationEndpointsLocked(joints.keySet());
        BodyLibrary.Motion motion = library.motions.get(selection);
        ChannelCalibration[] channels = calibratedChannels(endpoints);
        List<int[]> targets = new ArrayList<>();
        for (int[] frame : motion.frames) {
            targets.add(calibratedFrame(frame, channels, library.scale));
        }
        int[] current = ServoProtocol.getValues(port, 0, CHANNEL_COUNT);
        for (int pulse : current) {
            if (pulse < MIN_US || pulse > MAX_US) {
                throw new RequestError("当前有舵机脉宽超出范围，请先检查设置。");
            }
        }

        BodyRun run = new BodyRun();
        bodyRun = run;
        bodyStatus = "正在进入标准站姿…";
        final BodyRun threadRun = run;
        final int[] initialCurrent = current;
        Thread thread = new Thread(() -> runBodyTest(threadRun, motion, initialCurrent, targets),
                "servo-body-test");
        thread.setDaemon(true);
        thread.start();
    }

    private void cancelBodyTestLocked(String status) {
        if (bodyRun != null) {
            bodyRun.cancel();
            bodyRun = null;
            bodyStatus = status;
        }
    }

    private void runBodyTest(BodyRun run, BodyLibrary.Motion motion, int[] initialCurrent, List<int[]> targets) {
        String label = motion.label;
        int playbackStep = motion.locomotion ? WALK_PWM_STEP_US : POSE_PWM_STEP_US;
        double playbackPeriod = motion.locomotion ? WALK_FRAME_SECONDS : BODY_FRAME_SECONDS;
        List<int[]> playback = new ArrayList<>();
        for (int i = 0; i + 1 < targets.size(); i++) {
            playback.addAll(rampFrames(targets.get(i), targets.get(i + 1), playbackStep));
        }
        List<BodyStage> stages = new ArrayList<>();
        stages.add(new BodyStage("正在进入标准站姿…",
                rampFrames(initialCurrent, targets.get(0), POSE_PWM_STEP_US), targets.get(0), BODY_FRAME_SECONDS));
        if (!playback.isEmpty()) {
            stages.add(new BodyStage("正在测试 " + label + "…", playback,
                    targets.get(targets.size() - 1), playbackPeriod));
        }
        try {
            for (BodyStage stage : stages) {
                long deadline = System.nanoTime();
                for (int[] frame : stage.frames) {
                    lock.lock();
                    try {
                        if (run.isCancelled()) {
                            return;
                        }
                        bodyStatus = stage.status;
                        ServoProtocol.setValues(port, 0, frame);
                    } finally {
                        lock.unlock();
                    }
                    long now = System.nanoTime();
                    deadline = Math.max(deadline + stage.periodNanos, now);
                    if (run.waitCancelled(deadline - now)) {
                        return;
                    }
                }
                lock.lock();
                try {
                    if (run.isCancelled()) {
                        return;
                    }
                    pulses = ServoProtocol.getValues(port, 0, CHANNEL_COUNT);
                    if (!Arrays.equals(pulses, stage.goal)) {
                        throw new ProtocolException("全身测试脉宽回读不一致。");
                    }
                } finally {
                    lock.unlock();
                }
            }
            lock.lock();
            try {
                if (!run.isCancelled()) {
                    bodyRun = null;
                    bodyStatus = label + "完成，当前保持标准站姿。18 路 PWM 回读通过。";
                }
            } finally {
                lock.unlock();
            }
        } catch (IOException error) {
            lock.lock();
            try {
                if (!run.isCancelled()) {
                    handleSerialErrorLocked(error);
                    bodyStatus = label + "测试失败。";
                }
            } finally {
                lock.unlock();
            }
        }
    }

    private String startDriveLocked(JsonObject payload) throws IOException {
        if (library.drives.isEmpty()) {
            throw new RequestError("无法读取遥控步态。");
        }
        String mode = "standard";
        if (payload.has("mode")) {
            mode = stringValue(payload.get("mode"));
            if (mode == null) {
                throw new RequestError("请选择有效的行进模式。");
            }
        }
        BodyLibrary.DriveProfile profile = library.drives.get(mode);
        if (profile == null) {
            throw new RequestError("请选择有效的行进模式。");
        }
        double speedMultiplier = 1.0;
        if (payload.has("speed")) {
            Double speed = JsonSupport.strictNumber(payload.get("speed"));
            if (speed == null || speed < MIN_DRIVE_SPEED || speed > MAX_DRIVE_SPEED) {
                throw new RequestError("速度倍率须为 0.5–1.5。");
            }
            speedMultiplier = speed;
        }
        double cadence = profile.cadence * speedMultiplier;
        if (payload.has("race_factor")) {
            if (!mode.equals("race")) {
                throw new RequestError("Race 系数只适用于竞速模式。");
            }
            Double factor = JsonSupport.strictNumber(payload.get("race_factor"));
            if (factor == null || factor < 0.5 || factor > 3.0) {
                throw new RequestError("Race 系数须为 0.5–3.0。");
            }
            cadence = factor;
        }
        if (port == null || !enabled || selfTest) {
            throw new RequestError("请先连接并启用手动 PWM。");
        }
        LinkedHashMap<String, int[]> endpoints = calibrationEndpointsLocked(joints.keySet());
        ChannelCalibration[] channels = calibratedChannels(endpoints);
        int[] current = ServoProtocol.getValues(port, 0, CHANNEL_COUNT);
        for (int pulse : current) {
            if (pulse < MIN_US || pulse > MAX_US) {
                throw new RequestError("当前有舵机脉宽超出范围，请先检查设置。");
            }
        }

        DriveRun run = new DriveRun(UUID.randomUUID().toString().replace("-", ""),
                System.nanoTime() + (long) (DRIVE_TIMEOUT_SECONDS * 1_000_000_000L),
                cadence);
        driveRun = run;
        driveStatus = "等待摇杆输入（" + profile.label + "）。";
        final DriveRun threadRun = run;
        final int[] initialCurrent = current;
        final ChannelCalibration[] threadChannels = channels;
        final BodyLibrary.DriveProfile threadProfile = profile;
        Thread thread = new Thread(() -> runDrive(threadRun, initialCurrent,
                threadChannels, library.scale, threadProfile), "servo-drive");
        thread.setDaemon(true);
        thread.start();
        return run.token;
    }

    private void updateDriveLocked(JsonObject payload) {
        DriveRun run = driveRun;
        boolean stopping = JsonSupport.isTrue(payload.get("stop"));
        String token = JsonSupport.strictString(payload.get("token"));
        if (run == null || token == null || !token.equals(run.token)
                || !run.stopping.isEmpty()) {
            if (stopping) {
                return;
            }
            throw new RequestError("本次遥控已结束，请重新按住摇杆。");
        }
        if (stopping) {
            run.stopping = "已松开摇杆。";
            return;
        }
        long now = System.nanoTime();
        if (now >= run.deadlineNanos) {
            run.stopping = "遥控信号超时。";
            throw new RequestError("遥控信号已超时，请重新按住摇杆。");
        }

        Double x = JsonSupport.strictNumber(payload.get("x"));
        Double y = JsonSupport.strictNumber(payload.get("y"));
        Double turn = JsonSupport.strictNumber(payload.get("turn"));
        if (x == null || y == null || turn == null
                || x < -1.0 || x > 1.0 || y < -1.0 || y > 1.0
                || turn < -1.0 || turn > 1.0) {
            throw new RequestError("摇杆输入超出范围。");
        }
        if (turn != 0.0 && (x != 0.0 || y != 0.0)) {
            throw new RequestError("请选择平移或原地转向。");
        }
        double magnitude = turn != 0.0 ? Math.abs(turn) : Math.hypot(x, y);
        double gain = magnitude > 0.12 ? (Math.min(1.0, magnitude) - 0.12) / (0.88 * magnitude) : 0.0;
        run.axes = new double[]{x * gain, y * gain, turn * gain};
        run.deadlineNanos = now + (long) (DRIVE_TIMEOUT_SECONDS * 1_000_000_000L);
    }

    private void cancelDriveLocked(String status) {
        if (driveRun != null) {
            driveRun.cancel();
            driveRun = null;
            driveStatus = status;
        }
    }

    private void runDrive(DriveRun run, int[] initialCurrent,
                          ChannelCalibration[] channels, int scale,
                          BodyLibrary.DriveProfile profile) {
        int[] home = profile.home;
        int[] standing = calibratedFrame(home, channels, scale);
        double phase = 0.0;
        double[] axes = new double[3];
        int[] current = initialCurrent.clone();
        boolean started = false;
        boolean approaching = true;
        long deadline = System.nanoTime();
        long framePeriod = (long) (WALK_FRAME_SECONDS * 1_000_000_000L);
        try {
            while (!run.isCancelled()) {
                int maxStep = POSE_PWM_STEP_US;
                double phaseStep = 0.0;
                lock.lock();
                try {
                    if (run.isCancelled()) {
                        return;
                    }
                    if (run.stopping.isEmpty()
                            && System.nanoTime() >= run.deadlineNanos) {
                        run.stopping = "遥控信号超时。";
                    }
                    int[] goal = current;
                    if (!run.stopping.isEmpty() || !anyNonZero(run.axes)) {
                        axes[0] = 0.0;
                        axes[1] = 0.0;
                        axes[2] = 0.0;
                        phase = 0.0;
                        approaching = true;
                        if (started) {
                            goal = standing;
                        }
                        driveStatus = !Arrays.equals(goal, current)
                                ? "正在落脚回到站姿…" : "等待摇杆输入。";
                    } else {
                        started = true;
                        approaching = approaching && !Arrays.equals(current, standing);
                        if (approaching) {
                            goal = standing;
                            driveStatus = "正在进入站姿（" + profile.label + "）…";
                        } else {
                            for (int i = 0; i < 3; i++) {
                                axes[i] += 0.3 * (run.axes[i] - axes[i]);
                            }
                            double[] frame = driveFrame(profile.cycles, home, axes, phase);
                            goal = calibratedFrame(frame, channels, scale);
                            double speed = Math.min(1.0, Math.sqrt(
                                    axes[0] * axes[0] + axes[1] * axes[1] + axes[2] * axes[2]));
                            double cadence = (0.5 + 0.5 * speed) * run.cadence;
                            phaseStep = cadence * WALK_FRAME_SECONDS;
                            maxStep = WALK_PWM_STEP_US;
                            driveStatus = "正在遥控（" + profile.label + "）。";
                        }
                    }

                    if (!Arrays.equals(current, goal)) {
                        current = nextRampFrame(current, goal, maxStep);
                        ServoProtocol.setValues(port, 0, current);
                        pulses = current;
                    }
                    if (Arrays.equals(current, goal)) {
                        phase = (phase + phaseStep) % 1.0;
                    }
                    if (!run.stopping.isEmpty() && (!started || Arrays.equals(current, standing))) {
                        if (started) {
                            pulses = ServoProtocol.getValues(port, 0, CHANNEL_COUNT);
                            if (!Arrays.equals(pulses, standing)) {
                                throw new ProtocolException("遥控停车站姿的脉宽回读不一致。");
                            }
                        }
                        String suffix = started
                                ? "已回到站姿（" + profile.label + "）。" : "遥控已结束。";
                        cancelDriveLocked(run.stopping + suffix);
                        return;
                    }
                } finally {
                    lock.unlock();
                }
                long now = System.nanoTime();
                deadline = Math.max(deadline + framePeriod, now);
                if (run.waitCancelled(deadline - now)) {
                    return;
                }
            }
        } catch (IOException error) {
            lock.lock();
            try {
                if (!run.isCancelled()) {
                    handleSerialErrorLocked(error);
                    driveStatus = "遥控因串口异常已中止。";
                }
            } finally {
                lock.unlock();
            }
        }
    }

    private ChannelCalibration[] calibratedChannels(LinkedHashMap<String, int[]> endpoints) {
        ChannelCalibration[] channels = new ChannelCalibration[library.labels.size()];
        for (int i = 0; i < channels.length; i++) {
            String label = library.labels.get(i);
            int[] aAndB = endpoints.get(label);
            if (aAndB == null) {
                throw new RequestError("请先完成 " + label + " 的两点校准。");
            }
            channels[i] = new ChannelCalibration(library.indices[i], aAndB[0], aAndB[1]);
        }
        return channels;
    }

    private void saveSamplesLocked(JsonObject newSamples) throws IOException {
        File parent = draftFile.getParentFile();
        if (parent != null && !parent.exists() && !parent.mkdirs() && !parent.isDirectory()) {
            throw new IOException("无法创建校准草稿目录");
        }
        String name = draftFile.getName();
        int dot = name.lastIndexOf('.');
        String tempName = (dot > 0 ? name.substring(0, dot) : name) + ".tmp";
        File temporary = new File(parent, tempName);
        String text = GSON.toJson(newSamples) + "\n";
        try (FileOutputStream output = new FileOutputStream(temporary)) {
            output.write(text.getBytes(StandardCharsets.UTF_8));
            output.flush();
        }
        if (!temporary.renameTo(draftFile)) {
            if (draftFile.exists() && !draftFile.delete()) {
                // The rename below will report a useful IOException.
            }
            if (!temporary.renameTo(draftFile)) {
                temporary.delete();
                throw new IOException("无法保存校准草稿");
            }
        }
        samples = newSamples;
        bodyStatus = "";
        driveStatus = "";
    }

    private void setMidpointLocked(Object nameObject, Integer pulse) throws IOException {
        int unused = indexOf(nameObject);
        String name = stringValue(nameObject);
        int[] endpoints = calibrationEndpointsLocked(java.util.Collections.singletonList(name)).get(name);
        if (pulse == null) {
            throw new RequestError("中位脉宽须为整数。");
        }
        int a = endpoints[0];
        int b = endpoints[1];
        int midpoint = (a + b) / 2;
        int lower = midpoint + MIN_US - Math.min(a, b);
        int upper = midpoint + MAX_US - Math.max(a, b);
        if (pulse < lower || pulse > upper) {
            throw new RequestError("本路中位可设为 " + lower + "–" + upper
                    + " µs，确保两个端点都在范围内。");
        }
        int offset = pulse - midpoint;
        if (offset != 0) {
            JsonObject row = JsonSupport.asObject(samples.get(name));
            row = row == null ? new JsonObject() : row.deepCopy();
            row.addProperty("cal_a", a + offset);
            row.addProperty("cal_b", b + offset);
            JsonObject newSamples = samples.deepCopy();
            newSamples.add(name, row);
            saveSamplesLocked(newSamples);
        }
    }

    private void recordLocked(Object nameObject, Object pointObject) throws IOException {
        int index = indexOf(nameObject);
        String name = stringValue(nameObject);
        String point = stringValue(pointObject);
        if (point == null || !(point.equals("cal_a") || point.equals("cal_b"))) {
            throw new RequestError("请选择 −45° 或 +45°。");
        }
        int pulse = readJointLocked(index);
        if (pulse < MIN_US || pulse > MAX_US) {
            throw new RequestError("脉宽超出校准范围。");
        }
        JsonObject row = JsonSupport.asObject(samples.get(name));
        row = row == null ? new JsonObject() : row.deepCopy();
        String other = point.equals("cal_a") ? "cal_b" : "cal_a";
        Integer otherPulse = JsonSupport.exactInt(row.get(other));
        if (otherPulse != null && otherPulse == pulse) {
            throw new RequestError("两个角度的脉宽相同，请继续微调后再记录。");
        }
        row.addProperty(point, pulse);
        JsonObject newSamples = samples.deepCopy();
        newSamples.add(name, row);
        saveSamplesLocked(newSamples);
    }

    private void clearLocked(Object nameObject) throws IOException {
        indexOf(nameObject);
        String name = stringValue(nameObject);
        JsonObject newSamples = new JsonObject();
        for (Map.Entry<String, JsonElement> entry : samples.entrySet()) {
            if (!entry.getKey().equals(name)) {
                newSamples.add(entry.getKey(), entry.getValue().deepCopy());
            }
        }
        saveSamplesLocked(newSamples);
    }

    public JsonObject export() {
        lock.lock();
        try {
            JsonObject exported = config.deepCopy();
            for (Map.Entry<String, Joint> entry : joints.entrySet()) {
                JsonObject row = JsonSupport.asObject(samples.get(entry.getKey()));
                if (row == null || !row.has(POINTS[0]) || !row.has(POINTS[1])) {
                    continue;
                }
                if (row.get(POINTS[0]).equals(row.get(POINTS[1]))) {
                    continue;
                }
                Joint joint = entry.getValue();
                JsonObject legObject = JsonSupport.asObject(exported.get(joint.leg));
                JsonObject jointObject = legObject == null ? null : JsonSupport.asObject(legObject.get(joint.joint));
                if (jointObject == null) {
                    continue;
                }
                for (Map.Entry<String, JsonElement> field : row.entrySet()) {
                    jointObject.add(field.getKey(), field.getValue().deepCopy());
                }
            }
            return exported;
        } finally {
            lock.unlock();
        }
    }

    public JsonObject handlePost(String path, JsonObject payload) throws IOException {
        lock.lock();
        try {
            boolean canStop = "/api/disconnect".equals(path)
                    || ("/api/power".equals(path) && JsonSupport.isFalse(payload.get("enabled")));
            if (bodyRun != null && !canStop) {
                throw new RequestError("全身测试正在运行。");
            }
            if (driveRun != null && !canStop && !"/api/drive".equals(path)) {
                throw new RequestError("虚拟摇杆正在使用，请先松手。");
            }
            JsonObject response = null;
            if ("/api/connect".equals(path)) {
                connectLocked(JsonSupport.strictString(payload.get("port")));
            } else if ("/api/disconnect".equals(path)) {
                disconnectLocked();
            } else if ("/api/power".equals(path)) {
                powerLocked(payload.get("enabled"));
            } else if ("/api/self-test".equals(path)) {
                setSelfTestLocked(payload.get("enabled"));
            } else if ("/api/move".equals(path)) {
                moveLocked(payload);
            } else if ("/api/move-leg".equals(path)) {
                moveLegLocked(payload.get("leg"), JsonSupport.exactInt(payload.get("angle")));
            } else if ("/api/move-ring".equals(path)) {
                moveRingLocked(JsonSupport.exactInt(payload.get("ring")), JsonSupport.exactInt(payload.get("angle")));
            } else if ("/api/body-test".equals(path)) {
                startBodyTestLocked(JsonSupport.strictString(payload.get("test")));
            } else if ("/api/forward-test".equals(path)) {
                startBodyTestLocked("forward");
            } else if ("/api/drive-start".equals(path)) {
                response = new JsonObject();
                response.addProperty("token", startDriveLocked(payload));
            } else if ("/api/drive".equals(path)) {
                updateDriveLocked(payload);
                response = new JsonObject();
                response.addProperty("ok", true);
            } else if ("/api/record".equals(path)) {
                recordLocked(payload.get("joint"), JsonSupport.strictString(payload.get("point")));
            } else if ("/api/midpoint".equals(path)) {
                setMidpointLocked(payload.get("joint"), JsonSupport.exactInt(payload.get("pulse")));
            } else if ("/api/clear".equals(path)) {
                clearLocked(payload.get("joint"));
            } else {
                throw new RequestError("未知操作。");
            }
            return response;
        } finally {
            lock.unlock();
        }
    }

    private int[] calibratedFrame(int[] frame, ChannelCalibration[] channels, int scale) {
        int[] result = new int[CHANNEL_COUNT];
        for (int i = 0; i < channels.length; i++) {
            ChannelCalibration channel = channels[i];
            int value = frame[i];
            int midpoint = (channel.a + channel.b) / 2;
            int offset = (int) (value * (channel.b - channel.a) / (2.0 * scale));
            result[channel.index] = midpoint + offset;
        }
        return result;
    }

    private int[] calibratedFrame(double[] frame, ChannelCalibration[] channels, int scale) {
        int[] result = new int[CHANNEL_COUNT];
        for (int i = 0; i < channels.length; i++) {
            ChannelCalibration channel = channels[i];
            double value = frame[i];
            int midpoint = (channel.a + channel.b) / 2;
            int offset = (int) (value * (channel.b - channel.a) / (2.0 * scale));
            result[channel.index] = midpoint + offset;
        }
        return result;
    }

    private static double[] driveFrame(List<int[][]> cycles, int[] home,
                                       double[] axes, double phase) {
        double x = axes[0];
        double y = axes[1];
        double turn = axes[2];
        int[][] first;
        int[][] second;
        double blend;
        double amplitude;
        if (turn != 0.0) {
            first = cycles.get(turn > 0 ? 8 : 9);
            second = first;
            blend = 0.0;
            amplitude = Math.abs(turn);
        } else {
            double direction = (Math.atan2(y, x) / (2.0 * Math.PI) * 8.0) % 8.0;
            if (direction < 0) {
                direction += 8.0;
            }
            int index = ((int) direction) % 8;
            first = cycles.get(index);
            second = cycles.get((index + 1) % 8);
            blend = direction - (int) direction;
            amplitude = Math.min(1.0, Math.hypot(x, y));
        }
        double position = phase * first.length;
        int index = ((int) position) % first.length;
        int following = (index + 1) % first.length;
        double fraction = position - (int) position;
        double[] result = new double[home.length];
        for (int i = 0; i < home.length; i++) {
            double neutral = home[i];
            double a = first[index][i];
            double b = first[following][i];
            double c = second[index][i];
            double d = second[following][i];
            double low = a + (b - a) * fraction;
            double high = c + (d - c) * fraction;
            result[i] = neutral + (low + (high - low) * blend - neutral) * amplitude;
        }
        return result;
    }

    private static List<int[]> rampFrames(int[] current, int[] goal, int maxStep) {
        int[] deltas = new int[current.length];
        int maxAbs = 0;
        for (int i = 0; i < current.length; i++) {
            deltas[i] = goal[i] - current[i];
            maxAbs = Math.max(maxAbs, Math.abs(deltas[i]));
        }
        int steps = Math.max(1, (maxAbs + maxStep - 1) / maxStep);
        List<int[]> frames = new ArrayList<>(steps);
        for (int step = 1; step <= steps; step++) {
            int[] frame = new int[current.length];
            for (int i = 0; i < current.length; i++) {
                frame[i] = current[i] + (int) Math.rint(deltas[i] * (double) step / steps);
            }
            frames.add(frame);
        }
        return frames;
    }

    private static int[] nextRampFrame(int[] current, int[] goal, int maxStep) {
        int[] deltas = new int[current.length];
        int maxAbs = 0;
        for (int i = 0; i < current.length; i++) {
            deltas[i] = goal[i] - current[i];
            maxAbs = Math.max(maxAbs, Math.abs(deltas[i]));
        }
        int steps = Math.max(1, (maxAbs + maxStep - 1) / maxStep);
        int[] frame = new int[current.length];
        for (int i = 0; i < current.length; i++) {
            frame[i] = current[i] + (int) Math.rint(deltas[i] / (double) steps);
        }
        return frame;
    }

    private static boolean anyNonZero(double[] values) {
        for (double value : values) {
            if (value != 0.0) {
                return true;
            }
        }
        return false;
    }

    private static String stringValue(Object value) {
        if (value instanceof JsonElement) {
            return JsonSupport.strictString((JsonElement) value);
        }
        return value instanceof String ? (String) value : null;
    }

    private static Integer integerValue(Object value) {
        if (value instanceof JsonElement) {
            return JsonSupport.exactInt((JsonElement) value);
        }
        return value instanceof Integer ? (Integer) value : null;
    }

    private static JsonArray intArray(int[] values) {
        JsonArray array = new JsonArray();
        for (int value : values) {
            array.add(value);
        }
        return array;
    }

    private static void sleepMillis(long milliseconds) {
        long end = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(milliseconds);
        while (true) {
            long remaining = end - System.nanoTime();
            if (remaining <= 0) {
                return;
            }
            try {
                TimeUnit.NANOSECONDS.sleep(remaining);
            } catch (InterruptedException error) {
                Thread.currentThread().interrupt();
                return;
            }
        }
    }

    private static String readText(File file) throws IOException {
        byte[] buffer = new byte[8192];
        ByteArrayOutputStream output = new ByteArrayOutputStream();
        try (FileInputStream input = new FileInputStream(file)) {
            int count;
            while ((count = input.read(buffer)) >= 0) {
                output.write(buffer, 0, count);
            }
        }
        return new String(output.toByteArray(), StandardCharsets.UTF_8);
    }

    private static final class Joint {
        final String leg;
        final String joint;
        final int ring;
        final int channel;

        Joint(String leg, String joint, int ring, int channel) {
            this.leg = leg;
            this.joint = joint;
            this.ring = ring;
            this.channel = channel;
        }
    }

    private static final class ChannelCalibration {
        final int index;
        final int a;
        final int b;

        ChannelCalibration(int index, int a, int b) {
            this.index = index;
            this.a = a;
            this.b = b;
        }
    }

    private static final class BodyStage {
        final String status;
        final List<int[]> frames;
        final int[] goal;
        final long periodNanos;

        BodyStage(String status, List<int[]> frames, int[] goal, double period) {
            this.status = status;
            this.frames = frames;
            this.goal = goal;
            this.periodNanos = (long) (period * 1_000_000_000L);
        }
    }

    private static final class BodyRun {
        private final CountDownLatch cancelled = new CountDownLatch(1);

        void cancel() {
            cancelled.countDown();
        }

        boolean isCancelled() {
            return cancelled.getCount() == 0;
        }

        boolean waitCancelled(long nanos) {
            try {
                return cancelled.await(nanos, TimeUnit.NANOSECONDS);
            } catch (InterruptedException error) {
                Thread.currentThread().interrupt();
                return true;
            }
        }
    }

    private static final class DriveRun {
        final String token;
        final double cadence;
        long deadlineNanos;
        double[] axes = new double[3];
        String stopping = "";
        private final CountDownLatch cancelled = new CountDownLatch(1);

        DriveRun(String token, long deadlineNanos, double cadence) {
            this.token = token;
            this.deadlineNanos = deadlineNanos;
            this.cadence = cadence;
        }

        void cancel() {
            cancelled.countDown();
        }

        boolean isCancelled() {
            return cancelled.getCount() == 0;
        }

        boolean waitCancelled(long nanos) {
            try {
                return cancelled.await(nanos, TimeUnit.NANOSECONDS);
            } catch (InterruptedException error) {
                Thread.currentThread().interrupt();
                return true;
            }
        }
    }
}
