package com.servo2040.bridge;

/** Tiny logging seam so the pure-Java core does not depend on Android. */
public final class BridgeLog {
    public interface Sink {
        void write(String message, Throwable error);
    }

    private static volatile Sink sink = new Sink() {
        @Override
        public void write(String message, Throwable error) {
            if (error == null) {
                System.out.println(message);
            } else {
                System.err.println(message);
                error.printStackTrace(System.err);
            }
        }
    };

    private BridgeLog() {
    }

    public static void setSink(Sink newSink) {
        sink = newSink;
    }

    static void info(String message) {
        sink.write(message, null);
    }

    static void warn(String message, Throwable error) {
        sink.write(message, error);
    }
}
