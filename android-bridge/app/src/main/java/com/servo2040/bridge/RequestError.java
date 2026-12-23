package com.servo2040.bridge;

/** A user-correctable request error, returned to the browser as HTTP 400. */
final class RequestError extends RuntimeException {
    RequestError(String message) {
        super(message);
    }
}
