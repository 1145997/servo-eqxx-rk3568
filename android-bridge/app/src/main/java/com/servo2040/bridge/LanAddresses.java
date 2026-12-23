package com.servo2040.bridge;

import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InterfaceAddress;
import java.net.NetworkInterface;
import java.net.SocketException;
import java.net.UnknownHostException;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.Enumeration;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;

/** Finds private-network IPv4 addresses reachable by phones/PCs on Wi-Fi or hotspot. */
final class LanAddresses {
    private LanAddresses() {
    }

    static List<String> ipv4Addresses() {
        List<Entry> entries = new ArrayList<>();
        try {
            Enumeration<NetworkInterface> interfaces = NetworkInterface.getNetworkInterfaces();
            if (interfaces != null) {
                while (interfaces.hasMoreElements()) {
                    NetworkInterface networkInterface = interfaces.nextElement();
                    if (!networkInterface.isUp() || networkInterface.isLoopback()) {
                        continue;
                    }
                    String name = networkInterface.getName();
                    if (isIgnored(name)) {
                        continue;
                    }
                    for (InterfaceAddress interfaceAddress : networkInterface.getInterfaceAddresses()) {
                        InetAddress address = interfaceAddress.getAddress();
                        if (!(address instanceof Inet4Address)
                                || address.isLoopbackAddress()
                                || address.isLinkLocalAddress()) {
                            continue;
                        }
                        entries.add(new Entry(name, address.getHostAddress()));
                    }
                }
            }
        } catch (SocketException ignored) {
            return Collections.emptyList();
        }
        Collections.sort(entries, new Comparator<Entry>() {
            @Override
            public int compare(Entry left, Entry right) {
                int rank = Integer.compare(rank(left.name), rank(right.name));
                if (rank != 0) {
                    return rank;
                }
                return left.address.compareTo(right.address);
            }
        });
        Set<String> unique = new LinkedHashSet<>();
        for (Entry entry : entries) {
            unique.add(entry.address);
        }
        return new ArrayList<>(unique);
    }

    /** Returns the highest-ranked private IPv4 address, or null when offline. */
    static InetAddress primaryAddress() {
        List<String> addresses = ipv4Addresses();
        if (addresses.isEmpty()) {
            return null;
        }
        try {
            return InetAddress.getByName(addresses.get(0));
        } catch (UnknownHostException ignored) {
            return null;
        }
    }

    /** Finds the network interface currently owning the given address. */
    static NetworkInterface interfaceFor(InetAddress address) {
        if (address == null) {
            return null;
        }
        try {
            Enumeration<NetworkInterface> interfaces = NetworkInterface.getNetworkInterfaces();
            if (interfaces == null) {
                return null;
            }
            while (interfaces.hasMoreElements()) {
                NetworkInterface networkInterface = interfaces.nextElement();
                if (!networkInterface.isUp() || networkInterface.isLoopback()) {
                    continue;
                }
                for (InterfaceAddress interfaceAddress : networkInterface.getInterfaceAddresses()) {
                    if (address.equals(interfaceAddress.getAddress())) {
                        return networkInterface;
                    }
                }
            }
        } catch (SocketException ignored) {
            // Treat an interface-enumeration failure as "no interface".
        }
        return null;
    }

    private static boolean isIgnored(String name) {
        String lower = name.toLowerCase(Locale.ROOT);
        return lower.startsWith("rmnet")
                || lower.startsWith("ccmni")
                || lower.startsWith("wwan")
                || lower.startsWith("pdp")
                || lower.startsWith("dummy")
                || lower.startsWith("tun")
                || lower.startsWith("tap")
                || lower.startsWith("sit")
                || lower.startsWith("ip6tnl")
                || lower.startsWith("gre");
    }

    private static int rank(String name) {
        String lower = name.toLowerCase(Locale.ROOT);
        if (lower.equals("wlan0")) {
            return 0;
        }
        if (lower.startsWith("wlan")) {
            return 1;
        }
        if (lower.startsWith("swlan")
                || lower.startsWith("softap")
                || lower.equals("ap0")
                || lower.startsWith("ap")) {
            return 2;
        }
        if (lower.startsWith("eth")) {
            return 3;
        }
        if (lower.startsWith("rndis") || lower.startsWith("usb")) {
            return 4;
        }
        if (lower.startsWith("p2p")) {
            return 5;
        }
        return 6;
    }

    private static final class Entry {
        final String name;
        final String address;

        Entry(String name, String address) {
            this.name = name;
            this.address = address;
        }
    }
}
