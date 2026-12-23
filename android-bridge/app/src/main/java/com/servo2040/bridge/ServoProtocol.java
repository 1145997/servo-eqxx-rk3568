package com.servo2040.bridge;

import java.io.IOException;
import java.util.Arrays;

/** Chica Servo 2040 command protocol, ported from tools/servo2040_check.py. */
final class ServoProtocol {
    static final int GET = 0xC7;
    static final int SET = 0xD3;
    static final int CHANNEL_COUNT = 18;
    static final int CURRENT = 24;
    static final int RELAY = 26;
    static final int SELF_TEST_MODE = 29;

    private ServoProtocol() {
    }

    static int[] getValues(ServoTransport port, int index, int count) throws IOException {
        byte[] request = new byte[]{(byte) GET, (byte) index, (byte) count};
        port.write(request);
        byte[] reply = port.readExact(3 + 2 * count);
        if (reply.length != 3 + 2 * count
                || reply[0] != request[0]
                || reply[1] != request[1]
                || reply[2] != request[2]) {
            throw invalidReply(request, reply);
        }
        for (int i = 3; i < reply.length; i++) {
            if ((reply[i] & 0x80) != 0) {
                throw invalidReply(request, reply);
            }
        }
        int[] values = new int[count];
        for (int i = 0; i < count; i++) {
            int low = reply[3 + 2 * i] & 0x7F;
            int high = reply[4 + 2 * i] & 0x7F;
            values[i] = low | (high << 7);
        }
        return values;
    }

    private static ProtocolException invalidReply(byte[] request, byte[] reply) {
        return new ProtocolException("GET " + hex(request) + " 回包无效 " + Arrays.toString(reply));
    }

    static void setValues(ServoTransport port, int index, int[] values) throws IOException {
        byte[] packet = new byte[3 + 2 * values.length];
        packet[0] = (byte) SET;
        packet[1] = (byte) index;
        packet[2] = (byte) values.length;
        for (int i = 0; i < values.length; i++) {
            int value = values[i];
            packet[3 + 2 * i] = (byte) (value & 0x7F);
            packet[4 + 2 * i] = (byte) (value >> 7);
        }
        port.write(packet);
    }

    static void setValue(ServoTransport port, int index, int value) throws IOException {
        setValues(port, index, new int[]{value});
    }

    static void setPulseAndReadBack(ServoTransport port, int channel, int pulseUs) throws IOException {
        int index = channel - 1;
        setValue(port, index, pulseUs);
        int actual = getValues(port, index, 1)[0];
        if (actual != pulseUs) {
            throw new ProtocolException(channel + " 号口设定 " + pulseUs + " µs，回读 " + actual + " µs");
        }
    }

    private static String hex(byte[] bytes) {
        StringBuilder builder = new StringBuilder();
        for (int i = 0; i < bytes.length; i++) {
            if (i > 0) {
                builder.append(' ');
            }
            builder.append(String.format("%02x", bytes[i] & 0xFF));
        }
        return builder.toString();
    }
}
