package com.servo2040.bridge;

import android.Manifest;
import android.app.Activity;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.ServiceConnection;
import android.content.pm.PackageManager;
import android.graphics.Insets;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.view.View;
import android.view.WindowInsets;
import android.widget.Button;
import android.widget.TextView;
import android.widget.Toast;

/** Shows the LAN entry points while the bridge service is running. */
public class MainActivity extends Activity {
    private static final int REQUEST_NOTIFICATIONS = 7;

    private final Handler uiHandler = new Handler(Looper.getMainLooper());

    private TextView textUrl;
    private TextView textAddresses;
    private TextView textService;
    private TextView textUsb;
    private TextView textNotice;
    private Button buttonOpen;
    private Button buttonPermission;
    private Button buttonCopy;

    private BridgeService service;
    private boolean bound;

    private final Runnable refreshRunnable = new Runnable() {
        @Override
        public void run() {
            refresh();
            uiHandler.postDelayed(this, 1000L);
        }
    };

    private final ServiceConnection connection = new ServiceConnection() {
        @Override
        public void onServiceConnected(ComponentName name, IBinder binder) {
            service = ((BridgeService.LocalBinder) binder).getService();
            bound = true;
            service.requestUsbPermissionIfNeeded();
            refresh();
        }

        @Override
        public void onServiceDisconnected(ComponentName name) {
            bound = false;
            service = null;
            refresh();
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        applySystemBarInsets();

        textUrl = findViewById(R.id.text_url);
        textAddresses = findViewById(R.id.text_addresses);
        textService = findViewById(R.id.text_service);
        textUsb = findViewById(R.id.text_usb);
        textNotice = findViewById(R.id.text_notice);
        buttonOpen = findViewById(R.id.button_open);
        buttonPermission = findViewById(R.id.button_permission);
        buttonCopy = findViewById(R.id.button_copy);

        buttonOpen.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                openWebUi();
            }
        });
        buttonPermission.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                if (service != null) {
                    service.requestUsbPermissionNow();
                    Toast.makeText(MainActivity.this,
                            "正在请求 USB 设备权限…", Toast.LENGTH_SHORT).show();
                }
            }
        });
        buttonCopy.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                copyAddress();
            }
        });

        requestNotificationPermissionIfNeeded();
        startBridgeService();
    }

    @Override
    protected void onStart() {
        super.onStart();
        bound = bindService(new Intent(this, BridgeService.class), connection,
                Context.BIND_AUTO_CREATE);
        uiHandler.removeCallbacks(refreshRunnable);
        uiHandler.post(refreshRunnable);
    }

    @Override
    protected void onStop() {
        super.onStop();
        uiHandler.removeCallbacks(refreshRunnable);
        if (bound) {
            unbindService(connection);
            bound = false;
            service = null;
        }
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        uiHandler.removeCallbacksAndMessages(null);
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        if (service != null) {
            service.requestUsbPermissionIfNeeded();
        }
    }

    private void startBridgeService() {
        Intent intent = new Intent(this, BridgeService.class);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            startForegroundService(intent);
        } else {
            startService(intent);
        }
    }

    private void requestNotificationPermissionIfNeeded() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS},
                    REQUEST_NOTIFICATIONS);
        }
    }

    @SuppressWarnings("deprecation")
    private void applySystemBarInsets() {
        final View root = findViewById(R.id.root);
        root.setOnApplyWindowInsetsListener(new View.OnApplyWindowInsetsListener() {
            @Override
            public WindowInsets onApplyWindowInsets(View view, WindowInsets insets) {
                int left;
                int top;
                int right;
                int bottom;
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                    Insets bars = insets.getInsets(WindowInsets.Type.systemBars());
                    Insets cutout = insets.getInsets(WindowInsets.Type.displayCutout());
                    left = Math.max(bars.left, cutout.left);
                    top = Math.max(bars.top, cutout.top);
                    right = Math.max(bars.right, cutout.right);
                    bottom = Math.max(bars.bottom, cutout.bottom);
                } else {
                    left = insets.getSystemWindowInsetLeft();
                    top = insets.getSystemWindowInsetTop();
                    right = insets.getSystemWindowInsetRight();
                    bottom = insets.getSystemWindowInsetBottom();
                }
                view.setPadding(left, top, right, bottom);
                return insets;
            }
        });
        root.requestApplyInsets();
    }

    private void refresh() {
        BridgeService.Snapshot state = service == null ? null : service.getSnapshot();
        if (state == null) {
            textUrl.setText("正在开启自动发现…");
            textUrl.setTextColor(0xFF5F6F68);
            textAddresses.setText("正在获取局域网地址…");
            textService.setText("服务：等待桥接服务启动…");
            textService.setTextColor(0xFF5F6F68);
            textUsb.setText("USB：未检测到控制板");
            textUsb.setTextColor(0xFF5F6F68);
            textNotice.setVisibility(View.GONE);
            buttonOpen.setEnabled(false);
            buttonPermission.setVisibility(View.GONE);
            buttonCopy.setEnabled(false);
            return;
        }

        boolean fatal = !state.fatalError.isEmpty();
        if (fatal) {
            textUrl.setText("服务启动异常");
            textUrl.setTextColor(0xFFB23A2D);
            textAddresses.setText("");
            textService.setText("服务：启动异常");
            textService.setTextColor(0xFFB23A2D);
            textNotice.setText(state.fatalError);
            textNotice.setVisibility(View.VISIBLE);
            buttonCopy.setEnabled(false);
        } else if (state.serverRunning) {
            if (state.discoveryReady && !state.discoveryUrl.isEmpty()) {
                textUrl.setText(state.discoveryUrl);
                textUrl.setTextColor(0xFF126B5C);
            } else {
                textUrl.setText("自动发现暂不可用\n请使用下方 IP 地址");
                textUrl.setTextColor(0xFF5F6F68);
            }
            if (state.urls.isEmpty()) {
                textAddresses.setText("未检测到局域网地址\n请连接 Wi-Fi 或开启热点");
            } else {
                StringBuilder builder = new StringBuilder();
                for (String url : state.urls) {
                    if (builder.length() > 0) {
                        builder.append('\n');
                    }
                    builder.append(url);
                }
                textAddresses.setText(builder.toString());
            }
            textService.setText("服务：运行中 · 端口 " + state.port
                    + (state.discoveryReady ? " · 自动发现已开启" : " · 自动发现未开启"));
            textService.setTextColor(0xFF126B5C);
            if (!state.notice.isEmpty()) {
                textNotice.setText(state.notice);
                textNotice.setVisibility(View.VISIBLE);
            } else {
                textNotice.setVisibility(View.GONE);
            }
            buttonCopy.setEnabled(!state.discoveryUrl.isEmpty() || !state.urls.isEmpty());
        } else {
            textUrl.setText("正在开启自动发现…");
            textUrl.setTextColor(0xFF5F6F68);
            textAddresses.setText("正在获取局域网地址…");
            textService.setText("服务：正在启动…");
            textService.setTextColor(0xFF5F6F68);
            textNotice.setVisibility(View.GONE);
            buttonCopy.setEnabled(false);
        }

        if (state.usbConnected) {
            textUsb.setText("USB：已连接 " + shortPort(state.usbPort));
            textUsb.setTextColor(0xFF126B5C);
        } else if (state.usbPermissionNeeded) {
            textUsb.setText("USB：检测到设备，需要授权");
            textUsb.setTextColor(0xFF9A6700);
        } else if (state.usbDevicePresent) {
            textUsb.setText("USB：检测到设备，正在连接");
            textUsb.setTextColor(0xFF5F6F68);
        } else {
            textUsb.setText("USB：未检测到控制板");
            textUsb.setTextColor(0xFF5F6F68);
        }

        buttonOpen.setEnabled(state.serverRunning && state.port > 0);
        buttonPermission.setVisibility(state.usbPermissionNeeded ? View.VISIBLE : View.GONE);
    }

    private void openWebUi() {
        BridgeService.Snapshot state = service == null ? null : service.getSnapshot();
        if (state == null || !state.serverRunning || state.port <= 0) {
            Toast.makeText(this, "桥接服务尚未就绪。", Toast.LENGTH_SHORT).show();
            return;
        }
        String url = state.urls.isEmpty() ? state.localUrl : state.urls.get(0);
        if (url == null || url.isEmpty()) {
            return;
        }
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
        } catch (RuntimeException error) {
            Toast.makeText(this, "无法打开浏览器。", Toast.LENGTH_SHORT).show();
        }
    }

    private void copyAddress() {
        BridgeService.Snapshot state = service == null ? null : service.getSnapshot();
        if (state == null || !state.serverRunning) {
            return;
        }
        String url = !state.discoveryUrl.isEmpty()
                ? state.discoveryUrl
                : (state.urls.isEmpty() ? state.localUrl : state.urls.get(0));
        if (url == null || url.isEmpty()) {
            return;
        }
        try {
            ClipboardManager clipboard =
                    (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
            if (clipboard != null) {
                clipboard.setPrimaryClip(ClipData.newPlainText("Servo 2040 WebUI", url));
                Toast.makeText(this, "地址已复制：" + url, Toast.LENGTH_SHORT).show();
            }
        } catch (RuntimeException error) {
            Toast.makeText(this, "无法复制地址。", Toast.LENGTH_SHORT).show();
        }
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
}
