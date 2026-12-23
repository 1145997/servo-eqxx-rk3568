package com.servo2040.bridge;

import java.io.IOException;

/** No (or not enough) serial bytes arrived before the timeout. */
final class IoTimeoutException extends IOException {
    IoTimeoutException(String message) {
        super(message);
    }
}
