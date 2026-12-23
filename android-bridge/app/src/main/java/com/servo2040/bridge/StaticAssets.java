package com.servo2040.bridge;

import java.io.IOException;

/** Supplies the embedded web UI files. */
public interface StaticAssets {
    byte[] read(String name) throws IOException;
}
