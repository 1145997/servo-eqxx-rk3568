package com.servo2040.bridge;

import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.hardware.usb.UsbConstants;
import android.hardware.usb.UsbDevice;
import android.hardware.usb.UsbDeviceConnection;
import android.hardware.usb.UsbEndpoint;
import android.hardware.usb.UsbInterface;
import android.hardware.usb.UsbManager;
import android.os.Build;

import java.io.IOException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.List;

/**
 * Exposes the Servo 2040 USB CDC port to the pure-Java backend using Android's
 * USB host API. The backend treats it like a serial port named by portName().
 */
public final class UsbDeviceSource implements DeviceSource {
    public static final int VENDOR_ID = 0x2E8A;
    public static final int PRODUCT_ID = 0x000A;
    public static final String ACTION_USB_PERMISSION =
            "com.servo2040.bridge.action.USB_PERMISSION";

    private static final int PERMISSION_REQUEST_CODE = 2040;
    private static final int WRITE_TIMEOUT_MS = 1500;
    private static final int READ_TIMEOUT_MS = 2500;
    private static final int CONTROL_TIMEOUT_MS = 1000;
    private static final int CDC_SET_LINE_CODING = 0x20;
    private static final int CDC_SET_CONTROL_LINE_STATE = 0x22;
    private static final int CDC_OUT_REQUEST_TYPE = 0x21;
    private static final int CDC_DTR_RTS = 0x0003;
    /** 115200 baud little-endian, 1 stop bit, no parity, 8 data bits. */
    private static final byte[] CDC_LINE_CODING = {
            0x00, (byte) 0xC2, 0x01, 0x00, 0x00, 0x00, 0x08
    };

    private final Context context;
    private final UsbManager usbManager;

    public UsbDeviceSource(Context context) {
        this.context = context.getApplicationContext();
        this.usbManager = this.context.getSystemService(UsbManager.class);
    }

    @Override
    public List<String> availablePorts() {
        List<String> ports = new ArrayList<>();
        for (UsbDevice device : matchingDevices()) {
            ports.add(portName(device));
        }
        return ports;
    }

    @Override
    public ServoTransport open(String portName) throws IOException {
        UsbDevice device = findDevice(portName);
        if (device == null) {
            throw new IOException("指定的 USB 设备已断开。");
        }
        if (!usbManager.hasPermission(device)) {
            requestPermission(device);
            throw new IOException("尚未获得 USB 设备授权，请在手机弹窗中允许访问。");
        }
        DeviceLayout layout = findLayout(device);
        if (layout == null) {
            throw new IOException("USB 设备没有可用的批量传输串口端点。");
        }
        UsbDeviceConnection connection = usbManager.openDevice(device);
        if (connection == null) {
            throw new IOException("无法打开 USB 设备。");
        }
        boolean controlClaimed = false;
        boolean dataClaimed = false;
        try {
            if (layout.controlInterface != null) {
                if (!connection.claimInterface(layout.controlInterface, true)) {
                    throw new IOException("无法占用 USB 串口控制接口。");
                }
                controlClaimed = true;
            }
            if (!connection.claimInterface(layout.dataInterface, true)) {
                throw new IOException("无法占用 USB 数据接口。");
            }
            dataClaimed = true;
            configureCdc(connection, layout);
            return new UsbCdcTransport(portName, connection, layout);
        } catch (IOException | RuntimeException e) {
            if (dataClaimed) {
                releaseQuietly(connection, layout.dataInterface);
            }
            if (controlClaimed) {
                releaseQuietly(connection, layout.controlInterface);
            }
            connection.close();
            throw e;
        }
    }

    /** Devices matching the Servo 2040 filter, sorted by stable display name. */
    public List<UsbDevice> matchingDevices() {
        List<UsbDevice> devices = new ArrayList<>();
        if (usbManager == null) {
            return devices;
        }
        for (UsbDevice device : usbManager.getDeviceList().values()) {
            if (matches(device) && findLayout(device) != null) {
                devices.add(device);
            }
        }
        devices.sort(Comparator.comparing(UsbDeviceSource::portName,
                String.CASE_INSENSITIVE_ORDER));
        return devices;
    }

    public boolean hasPermission(UsbDevice device) {
        return usbManager != null && usbManager.hasPermission(device);
    }

    public void requestPermission(UsbDevice device) {
        if (usbManager == null) {
            return;
        }
        Intent intent = new Intent(ACTION_USB_PERMISSION).setPackage(context.getPackageName());
        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            flags |= PendingIntent.FLAG_MUTABLE;
        }
        PendingIntent pendingIntent =
                PendingIntent.getBroadcast(context, PERMISSION_REQUEST_CODE, intent, flags);
        usbManager.requestPermission(device, pendingIntent);
    }

    private UsbDevice findDevice(String portName) {
        if (portName == null) {
            return null;
        }
        for (UsbDevice device : matchingDevices()) {
            if (portName.equals(portName(device))) {
                return device;
            }
        }
        return null;
    }

    private static boolean matches(UsbDevice device) {
        return device != null
                && device.getVendorId() == VENDOR_ID
                && device.getProductId() == PRODUCT_ID;
    }

    public static String portName(UsbDevice device) {
        String name = device.getDeviceName();
        if (name == null || name.isEmpty()) {
            name = String.format("%04x:%04x",
                    device.getVendorId(), device.getProductId());
        }
        return "Servo 2040 (" + name + ")";
    }

    private static DeviceLayout findLayout(UsbDevice device) {
        UsbInterface control = null;
        UsbInterface data = null;
        UsbEndpoint dataIn = null;
        UsbEndpoint dataOut = null;
        UsbInterface fallbackData = null;
        UsbEndpoint fallbackIn = null;
        UsbEndpoint fallbackOut = null;
        for (int interfaceIndex = 0;
             interfaceIndex < device.getInterfaceCount(); interfaceIndex++) {
            UsbInterface usbInterface = device.getInterface(interfaceIndex);
            if (control == null
                    && usbInterface.getInterfaceClass() == UsbConstants.USB_CLASS_COMM) {
                control = usbInterface;
            }
            UsbEndpoint in = null;
            UsbEndpoint out = null;
            for (int endpointIndex = 0;
                 endpointIndex < usbInterface.getEndpointCount(); endpointIndex++) {
                UsbEndpoint endpoint = usbInterface.getEndpoint(endpointIndex);
                if (endpoint.getType() != UsbConstants.USB_ENDPOINT_XFER_BULK) {
                    continue;
                }
                if (endpoint.getDirection() == UsbConstants.USB_DIR_IN && in == null) {
                    in = endpoint;
                } else if (endpoint.getDirection() == UsbConstants.USB_DIR_OUT && out == null) {
                    out = endpoint;
                }
            }
            if (in != null && out != null) {
                if (usbInterface.getInterfaceClass() == UsbConstants.USB_CLASS_CDC_DATA) {
                    data = usbInterface;
                    dataIn = in;
                    dataOut = out;
                } else if (fallbackData == null) {
                    fallbackData = usbInterface;
                    fallbackIn = in;
                    fallbackOut = out;
                }
            }
        }
        if (data == null) {
            data = fallbackData;
            dataIn = fallbackIn;
            dataOut = fallbackOut;
        }
        if (data == null) {
            return null;
        }
        return new DeviceLayout(control, data, dataIn, dataOut);
    }

    /**
     * A TinyUSB CDC ACM serial port waits for the host to assert DTR before
     * forwarding firmware stdio. Without SET_CONTROL_LINE_STATE the Servo 2040
     * stays in its waiting-for-USB loop and never answers protocol requests.
     */
    private static void configureCdc(UsbDeviceConnection connection, DeviceLayout layout)
            throws IOException {
        UsbInterface control = layout.controlInterface;
        if (control == null) {
            throw new IOException("USB 设备不是标准 CDC 串口（缺少控制接口）。");
        }
        int interfaceId = control.getId();
        connection.controlTransfer(
                CDC_OUT_REQUEST_TYPE, CDC_SET_LINE_CODING, 0, interfaceId,
                CDC_LINE_CODING, CDC_LINE_CODING.length, CONTROL_TIMEOUT_MS);
        int result = connection.controlTransfer(
                CDC_OUT_REQUEST_TYPE, CDC_SET_CONTROL_LINE_STATE, CDC_DTR_RTS, interfaceId,
                new byte[0], 0, CONTROL_TIMEOUT_MS);
        if (result < 0) {
            throw new IOException("无法激活 USB 串口 (DTR/RTS)。");
        }
    }

    private static void releaseQuietly(UsbDeviceConnection connection, UsbInterface iface) {
        try {
            connection.releaseInterface(iface);
        } catch (RuntimeException ignored) {
            // The device may already be gone; closing the connection is enough.
        }
    }

    private static final class DeviceLayout {
        final UsbInterface controlInterface;
        final UsbInterface dataInterface;
        final UsbEndpoint in;
        final UsbEndpoint out;

        DeviceLayout(UsbInterface controlInterface, UsbInterface dataInterface,
                     UsbEndpoint in, UsbEndpoint out) {
            this.controlInterface = controlInterface;
            this.dataInterface = dataInterface;
            this.in = in;
            this.out = out;
        }
    }

    private static final class UsbCdcTransport implements ServoTransport {
        private final String portName;
        private final UsbDeviceConnection connection;
        private final UsbInterface controlInterface;
        private final UsbInterface dataInterface;
        private final UsbEndpoint in;
        private final UsbEndpoint out;
        private volatile boolean closed;

        UsbCdcTransport(String portName, UsbDeviceConnection connection,
                        DeviceLayout layout) {
            this.portName = portName;
            this.connection = connection;
            this.controlInterface = layout.controlInterface;
            this.dataInterface = layout.dataInterface;
            this.in = layout.in;
            this.out = layout.out;
        }

        @Override
        public String portName() {
            return portName;
        }

        @Override
        public void write(byte[] data) throws IOException {
            if (closed) {
                throw new IOException("USB 串口已关闭。");
            }
            int offset = 0;
            while (offset < data.length) {
                int sent = connection.bulkTransfer(
                        out, data, offset, data.length - offset, WRITE_TIMEOUT_MS);
                if (sent <= 0) {
                    throw new IOException("USB 串口写入失败。");
                }
                offset += sent;
            }
        }

        @Override
        public byte[] readExact(int length) throws IOException {
            if (length < 0) {
                throw new IOException("无效的读取长度。");
            }
            byte[] buffer = new byte[length];
            int offset = 0;
            long deadline = System.currentTimeMillis() + READ_TIMEOUT_MS;
            while (offset < length) {
                if (closed) {
                    throw new IOException("USB 串口已关闭。");
                }
                long remaining = deadline - System.currentTimeMillis();
                if (remaining <= 0) {
                    throw new IoTimeoutException("USB 串口读取超时。");
                }
                int timeout = (int) Math.min(remaining, 500L);
                int read = connection.bulkTransfer(
                        in, buffer, offset, length - offset, timeout);
                if (read > 0) {
                    offset += read;
                }
            }
            return buffer;
        }

        @Override
        public byte[] readAvailable(int maxBytes, long timeoutMs) throws IOException {
            if (closed) {
                throw new IOException("USB 串口已关闭。");
            }
            if (maxBytes <= 0) {
                return new byte[0];
            }
            byte[] buffer = new byte[maxBytes];
            int timeout = (int) Math.max(0L, Math.min(timeoutMs, Integer.MAX_VALUE));
            int read = connection.bulkTransfer(in, buffer, 0, maxBytes, timeout);
            if (read <= 0) {
                return new byte[0];
            }
            return Arrays.copyOf(buffer, read);
        }

        @Override
        public void close() {
            if (closed) {
                return;
            }
            closed = true;
            releaseQuietly(connection, dataInterface);
            if (controlInterface != null) {
                releaseQuietly(connection, controlInterface);
            }
            connection.close();
        }
    }
}
