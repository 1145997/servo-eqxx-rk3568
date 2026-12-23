package com.servo2040.bridge;

import java.io.IOException;

/** A raw, bidirectional byte link to the Servo 2040 USB CDC endpoint. */
public interface ServoTransport {
    String portName();

    void write(byte[] data) throws IOException;

    /** Reads exactly {@code length} bytes or throws {@link IOException}. */
    byte[] readExact(int length) throws IOException;

    /**
     * Waits up to {@code timeoutMs} for bytes that are already arriving and
     * returns at most {@code maxBytes}; an empty array means nothing arrived.
     */
    byte[] readAvailable(int maxBytes, long timeoutMs) throws IOException;

    /** Closes the link without throwing. */
    void close();
}
