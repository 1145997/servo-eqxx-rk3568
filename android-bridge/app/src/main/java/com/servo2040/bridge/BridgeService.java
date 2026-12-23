package com.servo2040.bridge;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.content.pm.ServiceInfo;
import android.graphics.drawable.Icon;
import android.hardware.usb.UsbDevice;
import android.hardware.usb.UsbManager;
import android.net.Uri;
import android.net.wifi.WifiManager;
import android.os.Binder;
import android.os.Build;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.IBinder;
import android.os.PowerManager;
import android.util.Log;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.InetAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/**
 * Runs the embedded HTTP bridge while the phone acts as the Servo 2040 wireless
 * adapter. The service owns the USB connection, auto-connects an attached board,
 * serves the WebUI without a pairing code and advertises itself on the LAN.
 */
public class BridgeService extends Service {
    private static final String TAG = "ServoBridge";
    private static final String CHANNEL_ID = "servo_bridge";
    private static final int NOTIFICATION_ID = 2040;
    private static final int START_PORT = 8765;
    private static final String PREFS = "bridge";
    private static final String LEGACY_KEY_CODE = "pairing_code";
    private static final String LEGACY_KEY_TOKEN = "session_token";
    private static final String KEY_CALIBRATION_SEEDED = "calibration_seeded";
    private static final String CALIBRATION_DRAFT_ASSET = "servo_calibration_draft.json";

    private final LocalBinder binder = new LocalBinder();

    private HandlerThread workerThread;
    private Handler worker;
    private UsbDeviceSource usbSource;
    private ServoBackend backend;
    private BridgeServer server;
    private LanDiscovery discovery;
    private PowerManager.WakeLock wakeLock;
    private WifiManager.WifiLock wifiLock;
    private WifiManager.MulticastLock multicastLock;

    private volatile String fatalError = "";
    private volatile String pendingNotice;
    private volatile boolean destroyed;
    private volatile boolean autoConnectRequested;
    private volatile String permissionRequestedFor = "";
    private volatile Snapshot snapshot;
    private String lastNotificationSignature = "";
    private String lastDiscoveryAddress = "";
    private boolean receiverRegistered;

    private final BroadcastReceiver usbReceiver = new BroadcastReceiver() {
        @Override
        public void onReceive(Context context, Intent intent) {
            if (intent == null || intent.getAction() == null) {
                return;
            }
            String action = intent.getAction();
            if (UsbDeviceSource.ACTION_USB_PERMISSION.equals(action)) {
                boolean granted = intent.getBooleanExtra(
                        UsbManager.EXTRA_PERMISSION_GRANTED, false);
                permissionRequestedFor = "";
                if (granted) {
                    autoConnectRequested = true;
                    pendingNotice = "";
                } else {
                    autoConnectRequested = false;
                    pendingNotice = "未获得 USB 设备权限，无法连接控制板。";
                }
                scheduleTick(0);
            } else if (UsbManager.ACTION_USB_DEVICE_ATTACHED.equals(action)) {
                permissionRequestedFor = "";
                autoConnectRequested = true;
                scheduleTick(0);
            } else if (UsbManager.ACTION_USB_DEVICE_DETACHED.equals(action)) {
                permissionRequestedFor = "";
                autoConnectRequested = false;
                scheduleTick(0);
            }
        }
    };

    private final Runnable tickRunnable = new Runnable() {
        @Override
        public void run() {
            if (destroyed) {
                return;
            }
            try {
                tick();
            } catch (Throwable error) {
                BridgeLog.warn("桥接服务周期检查失败", error);
            }
            scheduleTick(1000);
        }
    };

    @Override
    public IBinder onBind(Intent intent) {
        return binder;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        createNotificationChannel();
        clearLegacyPairingPrefs();
        Snapshot startup = new Snapshot(false, 0, Collections.<String>emptyList(),
                "", "", false, false, null, false, false, "", "");
        lastNotificationSignature = notificationSignature(startup);
        startForegroundWithType(buildNotification(startup));

        try {
            initializeRuntime();
        } catch (Throwable error) {
            fatalError = "初始化失败：" + describe(error);
            BridgeLog.warn("桥接服务初始化失败", error);
            snapshot = buildSnapshot();
            updateNotification();
            return;
        }

        workerThread = new HandlerThread("servo-bridge-service");
        workerThread.start();
        worker = new Handler(workerThread.getLooper());
        registerUsbReceiver();
        acquireRuntimeLocks();
        autoConnectRequested = !usbSource.matchingDevices().isEmpty();
        snapshot = buildSnapshot();
        updateNotification();
        scheduleTick(0);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        destroyed = true;
        Handler handler = worker;
        if (handler != null) {
            handler.removeCallbacksAndMessages(null);
        }
        if (workerThread != null) {
            workerThread.quit();
            workerThread.interrupt();
        }
        if (receiverRegistered) {
            try {
                unregisterReceiver(usbReceiver);
            } catch (IllegalArgumentException ignored) {
                // Receiver was already unregistered.
            }
            receiverRegistered = false;
        }
        LanDiscovery currentDiscovery = discovery;
        discovery = null;
        if (currentDiscovery != null) {
            currentDiscovery.stop();
        }
        BridgeServer currentServer = server;
        server = null;
        if (currentServer != null) {
            currentServer.stop();
        }
        ServoBackend currentBackend = backend;
        backend = null;
        if (currentBackend != null) {
            currentBackend.shutdown();
        }
        releaseRuntimeLocks();
        super.onDestroy();
    }

    private void initializeRuntime() throws IOException {
        BridgeLog.setSink(new BridgeLog.Sink() {
            @Override
            public void write(String message, Throwable error) {
                if (error == null) {
                    Log.i(TAG, message);
                } else {
                    Log.e(TAG, message, error);
                }
            }
        });
        usbSource = new UsbDeviceSource(this);
        StaticAssets assets = new StaticAssets() {
            @Override
            public byte[] read(String name) throws IOException {
                try (InputStream input = getAssets().open(name)) {
                    ByteArrayOutputStream output = new ByteArrayOutputStream();
                    byte[] buffer = new byte[8192];
                    int count;
                    while ((count = input.read(buffer)) >= 0) {
                        output.write(buffer, 0, count);
                    }
                    return output.toByteArray();
                }
            }
        };
        JsonObject config = JsonParser.parseString(
                new String(assets.read("servo_calibration.json"), StandardCharsets.UTF_8))
                .getAsJsonObject();
        JsonObject library = JsonParser.parseString(
                new String(assets.read("servo2040_body_tests.json"), StandardCharsets.UTF_8))
                .getAsJsonObject();
        File draft = new File(getFilesDir(), "servo_calibration_draft.json");
        seedCalibrationDraft(draft, assets);
        backend = new ServoBackend(config, library, draft, usbSource);
        server = new BridgeServer(START_PORT, backend, assets);
        server.start();

        LanDiscovery newDiscovery = new LanDiscovery(this, server.getPort());
        InetAddress primary = LanAddresses.primaryAddress();
        newDiscovery.setAddress(primary);
        newDiscovery.start();
        discovery = newDiscovery;
        lastDiscoveryAddress = primary == null ? "" : primary.getHostAddress();
    }

    private void clearLegacyPairingPrefs() {
        SharedPreferences preferences = getSharedPreferences(PREFS, MODE_PRIVATE);
        if (preferences.contains(LEGACY_KEY_CODE) || preferences.contains(LEGACY_KEY_TOKEN)) {
            preferences.edit()
                    .remove(LEGACY_KEY_CODE)
                    .remove(LEGACY_KEY_TOKEN)
                    .apply();
        }
    }

    /**
     * Loads the calibration draft bundled with the project when this is the
     * first run (or the previous app version only left an empty draft). Once
     * seeded, the user's later calibration/clear operations are authoritative.
     */
    private void seedCalibrationDraft(File draft, StaticAssets assets) {
        SharedPreferences preferences = getSharedPreferences(PREFS, MODE_PRIVATE);
        if (preferences.getBoolean(KEY_CALIBRATION_SEEDED, false)) {
            return;
        }
        boolean needsSeed = !draft.exists();
        if (!needsSeed) {
            try {
                String text = new String(Files.readAllBytes(draft.toPath()),
                        StandardCharsets.UTF_8);
                JsonElement element = JsonParser.parseString(text);
                needsSeed = !element.isJsonObject()
                        || element.getAsJsonObject().size() == 0;
            } catch (RuntimeException | IOException error) {
                needsSeed = true;
            }
        }
        if (needsSeed) {
            try {
                byte[] bytes = assets.read(CALIBRATION_DRAFT_ASSET);
                try (FileOutputStream output = new FileOutputStream(draft)) {
                    output.write(bytes);
                }
                BridgeLog.info("已载入项目自带校准草稿");
            } catch (IOException error) {
                BridgeLog.warn("无法载入项目自带校准草稿", error);
                return;
            }
        }
        preferences.edit().putBoolean(KEY_CALIBRATION_SEEDED, true).apply();
    }

    private void createNotificationChannel() {
        NotificationManager manager = getSystemService(NotificationManager.class);
        if (manager == null) {
            return;
        }
        NotificationChannel channel = new NotificationChannel(CHANNEL_ID,
                "Servo 2040 桥接", NotificationManager.IMPORTANCE_LOW);
        channel.setDescription("保持 USB 舵机控制板的局域网 WebUI 在线");
        channel.setShowBadge(false);
        manager.createNotificationChannel(channel);
    }

    private void startForegroundWithType(Notification notification) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(NOTIFICATION_ID, notification,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE);
        } else {
            startForeground(NOTIFICATION_ID, notification);
        }
    }

    private void registerUsbReceiver() {
        IntentFilter filter = new IntentFilter();
        filter.addAction(UsbDeviceSource.ACTION_USB_PERMISSION);
        filter.addAction(UsbManager.ACTION_USB_DEVICE_ATTACHED);
        filter.addAction(UsbManager.ACTION_USB_DEVICE_DETACHED);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            registerReceiver(usbReceiver, filter, Context.RECEIVER_EXPORTED);
        } else {
            registerReceiver(usbReceiver, filter);
        }
        receiverRegistered = true;
    }

    private void acquireRuntimeLocks() {
        try {
            PowerManager powerManager = getSystemService(PowerManager.class);
            if (powerManager != null) {
                wakeLock = powerManager.newWakeLock(
                        PowerManager.PARTIAL_WAKE_LOCK, "ServoBridge:bridge");
                wakeLock.setReferenceCounted(false);
                wakeLock.acquire();
            }
        } catch (RuntimeException error) {
            BridgeLog.warn("获取 CPU 唤醒锁失败", error);
        }
        try {
            WifiManager wifiManager =
                    (WifiManager) getApplicationContext().getSystemService(WIFI_SERVICE);
            if (wifiManager != null) {
                wifiLock = wifiManager.createWifiLock(
                        WifiManager.WIFI_MODE_FULL_HIGH_PERF, "ServoBridge:wifi");
                wifiLock.setReferenceCounted(false);
                wifiLock.acquire();
                multicastLock = wifiManager.createMulticastLock("ServoBridge:mdns");
                multicastLock.setReferenceCounted(false);
                multicastLock.acquire();
            }
        } catch (RuntimeException error) {
            BridgeLog.warn("获取 Wi-Fi 锁失败", error);
        }
    }

    private void releaseRuntimeLocks() {
        if (multicastLock != null) {
            try {
                if (multicastLock.isHeld()) {
                    multicastLock.release();
                }
            } catch (RuntimeException ignored) {
                // Lock release is best effort during teardown.
            }
            multicastLock = null;
        }
        if (wifiLock != null) {
            try {
                if (wifiLock.isHeld()) {
                    wifiLock.release();
                }
            } catch (RuntimeException ignored) {
                // Lock release is best effort during teardown.
            }
            wifiLock = null;
        }
        if (wakeLock != null) {
            try {
                if (wakeLock.isHeld()) {
                    wakeLock.release();
                }
            } catch (RuntimeException ignored) {
                // Lock release is best effort during teardown.
            }
            wakeLock = null;
        }
    }

    private void scheduleTick(long delayMs) {
        Handler handler = worker;
        if (handler == null || destroyed) {
            return;
        }
        handler.removeCallbacks(tickRunnable);
        handler.postDelayed(tickRunnable, delayMs);
    }

    private void tick() {
        String pending = pendingNotice;
        if (pending != null) {
            pendingNotice = null;
            if (backend != null) {
                backend.setNotice(pending);
            }
        }
        if (backend != null) {
            backend.pollSource();
        }
        tryAutoConnect();
        updateDiscoveryAddress();
        snapshot = buildSnapshot();
        updateNotification();
    }

    private void updateDiscoveryAddress() {
        LanDiscovery current = discovery;
        if (current == null) {
            return;
        }
        InetAddress primary = LanAddresses.primaryAddress();
        String ip = primary == null ? "" : primary.getHostAddress();
        if (!ip.equals(lastDiscoveryAddress)) {
            lastDiscoveryAddress = ip;
            current.setAddress(primary);
        }
    }

    private void tryAutoConnect() {
        if (!autoConnectRequested || backend == null || usbSource == null
                || backend.isConnected()) {
            return;
        }
        List<UsbDevice> devices = usbSource.matchingDevices();
        if (devices.isEmpty()) {
            return;
        }
        UsbDevice device = devices.get(0);
        String portName = UsbDeviceSource.portName(device);
        if (!usbSource.hasPermission(device)) {
            if (!portName.equals(permissionRequestedFor)) {
                permissionRequestedFor = portName;
                try {
                    usbSource.requestPermission(device);
                    backend.setNotice("请在手机弹窗中允许访问 USB 设备。");
                } catch (RuntimeException error) {
                    BridgeLog.warn("请求 USB 权限失败", error);
                    autoConnectRequested = false;
                    backend.setNotice("无法请求 USB 设备权限。");
                }
            }
            return;
        }
        permissionRequestedFor = "";
        autoConnectRequested = false;
        JsonObject payload = new JsonObject();
        payload.addProperty("port", portName);
        try {
            backend.handlePost("/api/connect", payload);
        } catch (RequestError error) {
            backend.setNotice(error.getMessage());
        } catch (IOException error) {
            String message = error.getMessage();
            backend.setNotice("USB 自动连接失败："
                    + (message == null ? error.toString() : message));
            BridgeLog.warn("USB 自动连接失败", error);
        }
    }

    private Snapshot buildSnapshot() {
        boolean running = server != null && server.isRunning();
        int port = running ? server.getPort() : 0;
        List<String> urls = new ArrayList<>();
        if (running) {
            for (String ip : LanAddresses.ipv4Addresses()) {
                urls.add("http://" + ip + ":" + port + "/");
            }
        }
        String localUrl = port > 0 ? "http://127.0.0.1:" + port + "/" : "";
        boolean discoveryReady = running && discovery != null
                && discovery.isHostnameReady() && !urls.isEmpty();
        String discoveryUrl = discoveryReady
                ? "http://" + LanDiscovery.HOSTNAME + ":" + port + "/"
                : "";
        boolean connected = false;
        String connectedPort = null;
        String notice = "";
        if (backend != null) {
            connected = backend.isConnected();
            if (connected) {
                connectedPort = backend.connectedPort();
            }
            notice = backend.notice();
        }
        boolean present = false;
        boolean permissionNeeded = false;
        if (usbSource != null) {
            List<UsbDevice> devices = usbSource.matchingDevices();
            present = !devices.isEmpty();
            if (present) {
                permissionNeeded = !usbSource.hasPermission(devices.get(0));
            }
        }
        return new Snapshot(running, port, Collections.unmodifiableList(urls), localUrl,
                discoveryUrl, discoveryReady, connected, connectedPort, present,
                permissionNeeded, notice, fatalError);
    }

    private void updateNotification() {
        Snapshot current = snapshot;
        if (current == null) {
            return;
        }
        String signature = notificationSignature(current);
        if (signature.equals(lastNotificationSignature)) {
            return;
        }
        lastNotificationSignature = signature;
        try {
            NotificationManager manager = getSystemService(NotificationManager.class);
            if (manager != null) {
                manager.notify(NOTIFICATION_ID, buildNotification(current));
            }
        } catch (RuntimeException error) {
            BridgeLog.warn("更新通知失败", error);
        }
    }

    private Notification buildNotification(Snapshot state) {
        Intent openIntent = new Intent(this, MainActivity.class);
        openIntent.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent contentIntent = PendingIntent.getActivity(this, 0, openIntent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);

        String title;
        String shortText;
        StringBuilder bigText = new StringBuilder();
        if (!state.fatalError.isEmpty()) {
            title = "Servo 2040 桥接异常";
            shortText = state.fatalError;
            bigText.append(state.fatalError);
        } else {
            title = state.serverRunning ? "Servo 2040 桥接运行中" : "Servo 2040 桥接启动中";
            if (!state.serverRunning) {
                shortText = "正在启动…";
            } else if (!state.discoveryUrl.isEmpty()) {
                shortText = state.discoveryUrl;
                bigText.append("自动发现：").append(state.discoveryUrl).append('\n');
            } else if (!state.urls.isEmpty()) {
                shortText = state.urls.get(0);
            } else {
                shortText = "等待 Wi-Fi/热点";
            }
            if (state.urls.isEmpty()) {
                bigText.append("未检测到局域网地址，请连接 Wi-Fi 或开启热点。\n");
            } else {
                if (!state.discoveryUrl.isEmpty()) {
                    bigText.append("局域网 IP：\n");
                }
                for (String url : state.urls) {
                    bigText.append(url).append('\n');
                }
            }
            bigText.append("USB：").append(usbSummary(state));
            if (!state.notice.isEmpty()) {
                bigText.append('\n').append(state.notice);
            }
        }

        Notification.Builder builder = new Notification.Builder(this, CHANNEL_ID)
                .setSmallIcon(R.drawable.ic_notification)
                .setContentTitle(title)
                .setContentText(shortText)
                .setStyle(new Notification.BigTextStyle().bigText(bigText.toString()))
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setShowWhen(false)
                .setCategory(Notification.CATEGORY_SERVICE)
                .setContentIntent(contentIntent);
        String webUrl = !state.discoveryUrl.isEmpty()
                ? state.discoveryUrl
                : (state.urls.isEmpty() ? "" : state.urls.get(0));
        if (!webUrl.isEmpty()) {
            Intent webIntent = new Intent(Intent.ACTION_VIEW, Uri.parse(webUrl));
            PendingIntent webPending = PendingIntent.getActivity(this, 1, webIntent,
                    PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
            builder.addAction(new Notification.Action.Builder(
                    Icon.createWithResource(this, R.drawable.ic_notification),
                    "打开 WebUI", webPending).build());
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            builder.setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE);
        }
        return builder.build();
    }

    private String notificationSignature(Snapshot state) {
        return state.serverRunning + "|" + state.port + "|" + state.urls + "|"
                + state.discoveryUrl + "|" + state.discoveryReady + "|"
                + state.usbConnected + "|" + state.usbPort + "|"
                + state.usbDevicePresent + "|" + state.usbPermissionNeeded + "|"
                + state.notice + "|" + state.fatalError;
    }

    private static String usbSummary(Snapshot state) {
        if (state.usbConnected) {
            return "已连接 " + shortPort(state.usbPort);
        }
        if (state.usbPermissionNeeded) {
            return "等待 USB 授权";
        }
        if (state.usbDevicePresent) {
            return "已检测到设备，等待连接";
        }
        return "未检测到控制板";
    }

    private static String shortPort(String port) {
        if (port == null) {
            return "";
        }
        int left = port.indexOf('(');
        int right = port.lastIndexOf(')');
        if (left >= 0 && right > left) {
            return port.substring(left + 1, right);
        }
        return port;
    }

    private static String describe(Throwable error) {
        String message = error.getMessage();
        return message == null || message.isEmpty() ? error.toString() : message;
    }

    /** Requests USB permission again when the UI is opened and the board is still locked. */
    public void requestUsbPermissionIfNeeded() {
        UsbDeviceSource source = usbSource;
        if (source == null) {
            return;
        }
        List<UsbDevice> devices = source.matchingDevices();
        if (!devices.isEmpty() && !source.hasPermission(devices.get(0))) {
            permissionRequestedFor = "";
            autoConnectRequested = true;
            scheduleTick(0);
        }
    }

    /** Explicit user request from the activity, even if the previous prompt was dismissed. */
    public void requestUsbPermissionNow() {
        permissionRequestedFor = "";
        autoConnectRequested = true;
        scheduleTick(0);
    }

    public Snapshot getSnapshot() {
        return snapshot;
    }

    public final class LocalBinder extends Binder {
        public BridgeService getService() {
            return BridgeService.this;
        }
    }

    public static final class Snapshot {
        public final boolean serverRunning;
        public final int port;
        public final List<String> urls;
        public final String localUrl;
        public final String discoveryUrl;
        public final boolean discoveryReady;
        public final boolean usbConnected;
        public final String usbPort;
        public final boolean usbDevicePresent;
        public final boolean usbPermissionNeeded;
        public final String notice;
        public final String fatalError;

        Snapshot(boolean serverRunning, int port, List<String> urls, String localUrl,
                 String discoveryUrl, boolean discoveryReady, boolean usbConnected,
                 String usbPort, boolean usbDevicePresent, boolean usbPermissionNeeded,
                 String notice, String fatalError) {
            this.serverRunning = serverRunning;
            this.port = port;
            this.urls = urls;
            this.localUrl = localUrl;
            this.discoveryUrl = discoveryUrl == null ? "" : discoveryUrl;
            this.discoveryReady = discoveryReady;
            this.usbConnected = usbConnected;
            this.usbPort = usbPort;
            this.usbDevicePresent = usbDevicePresent;
            this.usbPermissionNeeded = usbPermissionNeeded;
            this.notice = notice == null ? "" : notice;
            this.fatalError = fatalError == null ? "" : fatalError;
        }
    }
}
