package com.servo2040.bridge;

import java.io.IOException;
import java.util.List;

/** Enumerates and opens the board links that are currently present. */
public interface DeviceSource {
    List<String> availablePorts();

    ServoTransport open(String portName) throws IOException;
}
