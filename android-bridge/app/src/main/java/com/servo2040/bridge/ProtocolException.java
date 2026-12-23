package com.servo2040.bridge;

import java.io.IOException;

/** The board answered, but the answer did not follow the Chica serial protocol. */
final class ProtocolException extends IOException {
    ProtocolException(String message) {
        super(message);
    }
}
