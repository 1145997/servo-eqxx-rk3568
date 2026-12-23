package com.servo2040.bridge;

import android.content.Context;
import android.net.nsd.NsdManager;
import android.net.nsd.NsdServiceInfo;
import android.os.Build;

import java.io.ByteArrayOutputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.net.DatagramPacket;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.MulticastSocket;
import java.net.NetworkInterface;
import java.net.SocketException;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.util.Enumeration;
import java.util.HashSet;
import java.util.Set;

/**
 * Advertises the bridge as {@code http://servo2040.local:<port>/} with a tiny
 * mDNS responder and as a DNS-SD service. Both are best-effort: when a phone or
 * router blocks multicast the direct LAN IPs shown in the app still work.
 */
final class LanDiscovery {
    static final String HOSTNAME = "servo2040.local";
    private static final String GROUP_ADDRESS = "224.0.0.251";
    private static final int MDNS_PORT = 5353;
    private static final int TTL_SECONDS = 120;
    private static final String NSD_SERVICE_TYPE = "_servo2040._tcp.";
    private static final String NSD_SERVICE_NAME = "Servo 2040 Bridge";

    private final Context context;
    private final int httpPort;
    private final Object lock = new Object();
    private final Object sendLock = new Object();
    private final Object nsdLock = new Object();

    private volatile InetAddress address;
    private volatile NetworkInterface sendInterface;
    private volatile boolean running;
    private volatile boolean mdnsReady;
    private volatile MulticastSocket socket;
    private Thread thread;
    private NsdManager nsdManager;
    private NsdManager.RegistrationListener nsdListener;

    LanDiscovery(Context context, int httpPort) {
        this.context = context.getApplicationContext();
        this.httpPort = httpPort;
    }

    boolean isHostnameReady() {
        return mdnsReady;
    }

    void setAddress(InetAddress newAddress) {
        NetworkInterface newInterface = LanAddresses.interfaceFor(newAddress);
        boolean changed;
        synchronized (lock) {
            changed = address == null ? newAddress != null : !address.equals(newAddress);
            address = newAddress;
            sendInterface = newInterface;
        }
        if (changed && mdnsReady) {
            sendAnnouncement();
        }
    }

    void start() {
        if (running) {
            return;
        }
        running = true;
        Thread newThread = new Thread(new Runnable() {
            @Override
            public void run() {
                serve();
            }
        }, "servo-bridge-mdns");
        newThread.setDaemon(true);
        thread = newThread;
        newThread.start();
        registerNsd();
    }

    void stop() {
        running = false;
        MulticastSocket current = socket;
        if (current != null) {
            current.close();
        }
        Thread currentThread = thread;
        thread = null;
        if (currentThread != null) {
            currentThread.interrupt();
            try {
                currentThread.join(1200L);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
            }
        }
        unregisterNsd();
    }

    private void serve() {
        MulticastSocket current = null;
        Set<String> joinedInterfaces = new HashSet<>();
        try {
            current = new MulticastSocket(null);
            current.setReuseAddress(true);
            current.bind(new InetSocketAddress(MDNS_PORT));
            try {
                current.setTimeToLive(1);
            } catch (IOException ignored) {
                // The default TTL is fine on a local network.
            }
            try {
                current.setLoopbackMode(false);
            } catch (IOException | RuntimeException ignored) {
                // Some devices do not allow changing loopback mode.
            }
            current.setSoTimeout(1000);
            socket = current;
            mdnsReady = true;
            BridgeLog.info("mDNS 已启动：" + HOSTNAME + ":" + httpPort);
        } catch (IOException | RuntimeException error) {
            BridgeLog.warn("mDNS 监听 5353 端口失败，固定主机名暂不可用", error);
            closeQuietly(current);
            socket = null;
            mdnsReady = false;
            return;
        }

        long lastJoinCheck = 0L;
        long lastAnnouncement = 0L;
        try {
            while (running) {
                long now = System.currentTimeMillis();
                if (now - lastJoinCheck >= 2000L) {
                    lastJoinCheck = now;
                    joinAvailableInterfaces(current, joinedInterfaces);
                }
                if (now - lastAnnouncement >= 60000L) {
                    lastAnnouncement = now;
                    sendAnnouncement();
                }
                DatagramPacket packet = new DatagramPacket(new byte[1500], 1500);
                try {
                    current.receive(packet);
                } catch (SocketTimeoutException timeout) {
                    continue;
                } catch (IOException error) {
                    if (running) {
                        BridgeLog.warn("mDNS 接收失败", error);
                    }
                    break;
                }
                handleQuery(current, packet);
            }
        } finally {
            mdnsReady = false;
            closeQuietly(current);
            if (socket == current) {
                socket = null;
            }
        }
    }

    private void joinAvailableInterfaces(MulticastSocket current, Set<String> joined) {
        InetAddress group;
        try {
            group = InetAddress.getByName(GROUP_ADDRESS);
        } catch (IOException error) {
            return;
        }
        InetSocketAddress groupAddress = new InetSocketAddress(group, MDNS_PORT);
        try {
            Enumeration<NetworkInterface> interfaces = NetworkInterface.getNetworkInterfaces();
            if (interfaces == null) {
                return;
            }
            while (interfaces.hasMoreElements()) {
                NetworkInterface candidate = interfaces.nextElement();
                try {
                    if (!candidate.isUp() || candidate.isLoopback()
                            || !candidate.supportsMulticast()
                            || joined.contains(candidate.getName())) {
                        continue;
                    }
                    current.joinGroup(groupAddress, candidate);
                    joined.add(candidate.getName());
                } catch (IOException | RuntimeException ignored) {
                    // A single unusable interface (VPN, cellular, ...) is harmless.
                }
            }
        } catch (SocketException ignored) {
            // No interfaces are available yet; try again on the next tick.
        }
    }

    private void handleQuery(MulticastSocket current, DatagramPacket packet) {
        byte[] data = packet.getData();
        int length = packet.getLength();
        if (length < 12 || packet.getAddress() == null) {
            return;
        }
        int flags = u16(data, 2);
        if ((flags & 0x8000) != 0 || ((flags >> 11) & 0x0F) != 0) {
            return;
        }
        int questionCount = u16(data, 4);
        if (questionCount <= 0 || questionCount > 8) {
            return;
        }
        int offset = 12;
        for (int index = 0; index < questionCount; index++) {
            NameResult question = readName(data, offset);
            if (question == null || question.next + 4 > length) {
                return;
            }
            offset = question.next;
            int type = u16(data, offset);
            int questionClass = u16(data, offset + 2);
            offset += 4;
            if (!HOSTNAME.equalsIgnoreCase(question.name)) {
                continue;
            }
            int klass = questionClass & 0x7FFF;
            if (klass != 1 && klass != 255) {
                continue;
            }
            if (type != 1 && type != 255) {
                continue;
            }
            InetAddress currentAddress = address;
            if (!(currentAddress instanceof Inet4Address)) {
                continue;
            }
            try {
                byte[] response = buildAnswer(u16(data, 0), question.name, type, klass,
                        currentAddress);
                boolean unicast = (questionClass & 0x8000) != 0
                        || packet.getPort() != MDNS_PORT;
                if (unicast) {
                    DatagramPacket reply = new DatagramPacket(response, response.length,
                            packet.getAddress(), packet.getPort());
                    synchronized (sendLock) {
                        current.send(reply);
                    }
                } else {
                    sendMulticast(current, response);
                }
            } catch (IOException error) {
                BridgeLog.warn("发送 mDNS 响应失败", error);
            }
            return;
        }
    }

    private void sendAnnouncement() {
        MulticastSocket current = socket;
        InetAddress currentAddress = address;
        if (current == null || !(currentAddress instanceof Inet4Address)) {
            return;
        }
        try {
            byte[] message = buildAnswer(0, null, 0, 0, currentAddress);
            sendMulticast(current, message);
        } catch (IOException error) {
            BridgeLog.warn("发送 mDNS 宣告失败", error);
        }
    }

    private void sendMulticast(MulticastSocket current, byte[] message) throws IOException {
        InetAddress group = InetAddress.getByName(GROUP_ADDRESS);
        DatagramPacket packet = new DatagramPacket(message, message.length, group, MDNS_PORT);
        synchronized (sendLock) {
            NetworkInterface preferred = sendInterface;
            if (preferred != null) {
                try {
                    current.setNetworkInterface(preferred);
                } catch (IOException | RuntimeException ignored) {
                    // Fall back to the system's default multicast interface.
                }
            }
            current.send(packet);
        }
    }

    private static byte[] buildAnswer(int id, String questionName, int questionType,
                                      int questionClass, InetAddress address)
            throws IOException {
        ByteArrayOutputStream bytes = new ByteArrayOutputStream(160);
        DataOutputStream output = new DataOutputStream(bytes);
        output.writeShort(id);
        output.writeShort(0x8400);
        output.writeShort(questionName == null ? 0 : 1);
        output.writeShort(1);
        output.writeShort(0);
        output.writeShort(0);
        if (questionName != null) {
            writeName(output, questionName);
            output.writeShort(questionType);
            output.writeShort(questionClass);
        }
        writeName(output, HOSTNAME);
        output.writeShort(1);
        output.writeShort(0x8001);
        output.writeInt(TTL_SECONDS);
        output.writeShort(4);
        output.write(address.getAddress());
        output.flush();
        return bytes.toByteArray();
    }

    private static void writeName(DataOutputStream output, String name) throws IOException {
        for (String label : name.split("\\.")) {
            if (label.isEmpty()) {
                continue;
            }
            byte[] encoded = label.getBytes(StandardCharsets.US_ASCII);
            output.writeByte(encoded.length);
            output.write(encoded);
        }
        output.writeByte(0);
    }

    private static NameResult readName(byte[] data, int offset) {
        StringBuilder name = new StringBuilder();
        int position = offset;
        int next = -1;
        int jumps = 0;
        while (position >= 0 && position < data.length && jumps < 64) {
            int length = data[position] & 0xFF;
            if (length == 0) {
                position++;
                if (next < 0) {
                    next = position;
                }
                break;
            }
            if ((length & 0xC0) == 0xC0) {
                if (position + 1 >= data.length) {
                    return null;
                }
                if (next < 0) {
                    next = position + 2;
                }
                position = ((length & 0x3F) << 8) | (data[position + 1] & 0xFF);
                jumps++;
                continue;
            }
            if ((length & 0xC0) != 0 || length > 63 || position + 1 + length > data.length) {
                return null;
            }
            if (name.length() > 0) {
                name.append('.');
            }
            for (int index = 0; index < length; index++) {
                name.append((char) (data[position + 1 + index] & 0xFF));
            }
            position += 1 + length;
            if (name.length() > 255) {
                return null;
            }
        }
        if (next < 0) {
            return null;
        }
        return new NameResult(name.toString(), next);
    }

    private static int u16(byte[] data, int offset) {
        return ((data[offset] & 0xFF) << 8) | (data[offset + 1] & 0xFF);
    }

    private void registerNsd() {
        try {
            NsdManager manager =
                    (NsdManager) context.getSystemService(Context.NSD_SERVICE);
            if (manager == null) {
                return;
            }
            NsdServiceInfo info = new NsdServiceInfo();
            info.setServiceName(NSD_SERVICE_NAME);
            info.setServiceType(NSD_SERVICE_TYPE);
            info.setPort(httpPort);
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                info.setAttribute("path", "/");
                info.setAttribute("url",
                        "http://" + HOSTNAME + ":" + httpPort + "/");
            }
            NsdManager.RegistrationListener listener = new NsdManager.RegistrationListener() {
                @Override
                public void onServiceRegistered(NsdServiceInfo registered) {
                    BridgeLog.info("DNS-SD 服务已注册：" + registered.getServiceName());
                }

                @Override
                public void onRegistrationFailed(NsdServiceInfo failed, int errorCode) {
                    BridgeLog.warn("DNS-SD 注册失败，错误码 " + errorCode, null);
                }

                @Override
                public void onServiceUnregistered(NsdServiceInfo unregistered) {
                    // Nothing to do.
                }

                @Override
                public void onUnregistrationFailed(NsdServiceInfo failed, int errorCode) {
                    // Nothing to do.
                }
            };
            manager.registerService(info, NsdManager.PROTOCOL_DNS_SD, listener);
            synchronized (nsdLock) {
                nsdManager = manager;
                nsdListener = listener;
            }
        } catch (RuntimeException error) {
            BridgeLog.warn("DNS-SD 服务注册失败", error);
        }
    }

    private void unregisterNsd() {
        NsdManager manager;
        NsdManager.RegistrationListener listener;
        synchronized (nsdLock) {
            manager = nsdManager;
            listener = nsdListener;
            nsdManager = null;
            nsdListener = null;
        }
        if (manager != null && listener != null) {
            try {
                manager.unregisterService(listener);
            } catch (RuntimeException ignored) {
                // Registration may not have completed yet.
            }
        }
    }

    private static void closeQuietly(MulticastSocket current) {
        if (current != null) {
            try {
                current.close();
            } catch (RuntimeException ignored) {
                // Best-effort cleanup.
            }
        }
    }

    private static final class NameResult {
        final String name;
        final int next;

        NameResult(String name, int next) {
            this.name = name;
            this.next = next;
        }
    }
}
