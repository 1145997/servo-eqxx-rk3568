package com.servo2040.bridge;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.EOFException;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.SocketException;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.SynchronousQueue;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * LAN web server: an open HTTP bridge from browsers on the local network to the
 * shared ServoBackend. It intentionally has no CORS support and still checks
 * Host/Origin so that a random internet page cannot drive the robot.
 */
public final class BridgeServer {
    private static final int MAX_BODY = 64 * 1024;
    private static final int MAX_REQUEST_LINE = 8192;
    private static final int MAX_HEADER_LINE = 8192;
    private static final int MAX_HEADERS = 64;
    private static final int MAX_API_BODY = 4096;
    private static final Gson GSON = new GsonBuilder()
            .serializeNulls()
            .setPrettyPrinting()
            .disableHtmlEscaping()
            .create();

    private final int requestedPort;
    private final ServoBackend backend;
    private final StaticAssets assets;
    private final Map<String, byte[]> assetCache = new ConcurrentHashMap<>();

    private ServerSocket serverSocket;
    private volatile int port;
    private volatile boolean running;
    private Thread acceptThread;
    private ThreadPoolExecutor workers;
    private final Set<Socket> connections = ConcurrentHashMap.newKeySet();

    public BridgeServer(int requestedPort, ServoBackend backend, StaticAssets assets) {
        if (backend == null || assets == null) {
            throw new IllegalArgumentException("server input missing");
        }
        this.requestedPort = requestedPort;
        this.backend = backend;
        this.assets = assets;
    }

    public synchronized void start() throws IOException {
        if (running) {
            throw new IllegalStateException("server already running");
        }
        int first = requestedPort;
        int last = requestedPort <= 0 ? requestedPort : requestedPort + 9;
        IOException lastError = null;
        for (int candidate = first; candidate <= last; candidate++) {
            ServerSocket socket = new ServerSocket();
            try {
                socket.setReuseAddress(true);
                socket.bind(new InetSocketAddress("0.0.0.0", candidate), 64);
                serverSocket = socket;
                port = socket.getLocalPort();
                break;
            } catch (IOException error) {
                lastError = error;
                closeQuietly(socket);
                if (requestedPort <= 0) {
                    break;
                }
            }
        }
        if (serverSocket == null) {
            throw lastError == null ? new IOException("无法绑定网页端口") : lastError;
        }
        final AtomicInteger sequence = new AtomicInteger();
        workers = new ThreadPoolExecutor(0, 32, 30L, TimeUnit.SECONDS,
                new SynchronousQueue<Runnable>(), new ThreadFactory() {
                    @Override
                    public Thread newThread(Runnable runnable) {
                        Thread thread = new Thread(runnable, "servo-bridge-http-" + sequence.incrementAndGet());
                        thread.setDaemon(true);
                        return thread;
                    }
                });
        running = true;
        acceptThread = new Thread(this::acceptLoop, "servo-bridge-accept");
        acceptThread.setDaemon(true);
        acceptThread.start();
        BridgeLog.info("Bridge server listening on port " + port);
    }

    public synchronized void stop() {
        boolean wasRunning = running;
        running = false;
        closeQuietly(serverSocket);
        serverSocket = null;
        for (Socket socket : connections) {
            closeQuietly(socket);
        }
        connections.clear();
        if (workers != null) {
            workers.shutdownNow();
            workers = null;
        }
        Thread accept = acceptThread;
        acceptThread = null;
        if (accept != null) {
            accept.interrupt();
            try {
                accept.join(500);
            } catch (InterruptedException error) {
                Thread.currentThread().interrupt();
            }
        }
        if (wasRunning) {
            BridgeLog.info("Bridge server stopped");
        }
    }

    public int getPort() {
        return port;
    }

    public boolean isRunning() {
        return running;
    }

    private void acceptLoop() {
        while (running) {
            Socket socket;
            try {
                socket = serverSocket.accept();
            } catch (IOException error) {
                if (running) {
                    BridgeLog.warn("接受网页连接失败", error);
                }
                break;
            }
            connections.add(socket);
            try {
                workers.execute(() -> handleConnection(socket));
            } catch (RejectedExecutionException error) {
                connections.remove(socket);
                closeQuietly(socket);
            }
        }
    }

    private void handleConnection(Socket socket) {
        try {
            socket.setTcpNoDelay(true);
            socket.setSoTimeout(30_000);
            BufferedInputStream input = new BufferedInputStream(socket.getInputStream(), 8192);
            OutputStream output = socket.getOutputStream();
            while (running) {
                HttpRequest request;
                try {
                    request = HttpRequest.read(input);
                } catch (BadRequestException error) {
                    sendJson(output, error.status, jsonError(error.getMessage()), false, null);
                    break;
                } catch (SocketTimeoutException timeout) {
                    break;
                } catch (EOFException end) {
                    break;
                }
                if (request == null) {
                    break;
                }
                request.remoteAddress = socket.getInetAddress().getHostAddress();
                boolean keepAlive = request.keepAlive && running;
                if (!keepAlive) {
                    route(request, output, false);
                    break;
                }
                if (!route(request, output, true) || !running) {
                    break;
                }
            }
        } catch (IOException ignored) {
            // A browser closing a keep-alive connection is normal.
        } finally {
            connections.remove(socket);
            closeQuietly(socket);
        }
    }

    /** Returns true when the connection may stay open for another request. */
    private boolean route(HttpRequest request, OutputStream output, boolean keepAlive) throws IOException {
        String host = request.header("host");
        if (!hostAllowed(host)) {
            sendJson(output, 403, jsonError("请使用安卓设备上显示的局域网地址访问。"),
                    keepAlive, null);
            return keepAlive;
        }

        if ("GET".equals(request.method)) {
            if ("/".equals(request.path)) {
                sendAsset(output, "web/index.html", "text/html; charset=utf-8", keepAlive, null);
                return keepAlive;
            }
            if ("/favicon.ico".equals(request.path)) {
                writeResponse(output, 204, "text/plain; charset=utf-8", new byte[0],
                        keepAlive, null);
                return keepAlive;
            }
            if ("/api/state".equals(request.path)) {
                try {
                    sendJson(output, 200, backend.state(), keepAlive, null);
                } catch (RuntimeException error) {
                    BridgeLog.warn("读取状态失败", error);
                    sendJson(output, 500, jsonError("读取状态失败。"), keepAlive, null);
                }
                return keepAlive;
            }
            if ("/api/export".equals(request.path)) {
                try {
                    Map<String, String> headers = new HashMap<>();
                    headers.put("Content-Disposition", "attachment; filename=\"servo_calibration.json\"");
                    sendJson(output, 200, backend.export(), keepAlive, headers);
                } catch (RuntimeException error) {
                    BridgeLog.warn("导出校准配置失败", error);
                    sendJson(output, 500, jsonError("导出校准配置失败。"), keepAlive, null);
                }
                return keepAlive;
            }
            String[] asset = staticAsset(request.path);
            if (asset != null) {
                sendAsset(output, asset[0], asset[1], keepAlive, null);
                return keepAlive;
            }
            sendJson(output, 404, jsonError("页面不存在。"), keepAlive, null);
            return keepAlive;
        }

        if ("POST".equals(request.method)) {
            if (request.path.startsWith("/api/")) {
                if (!sameOrigin(request)) {
                    sendJson(output, 403, jsonError("只接受页面发出的控制请求。"), keepAlive, null);
                    return keepAlive;
                }
                if (!isJsonContentType(request) || request.body.length == 0
                        || request.body.length > MAX_API_BODY) {
                    sendJson(output, 400, jsonError("控制请求格式无效。"), keepAlive, null);
                    return keepAlive;
                }
                JsonObject payload;
                try {
                    JsonElement parsed = JsonParser.parseString(
                            new String(request.body, StandardCharsets.UTF_8));
                    if (!parsed.isJsonObject()) {
                        throw new IllegalArgumentException("not an object");
                    }
                    payload = parsed.getAsJsonObject();
                } catch (RuntimeException error) {
                    sendJson(output, 400, jsonError("控制请求格式无效。"), keepAlive, null);
                    return keepAlive;
                }
                try {
                    JsonObject response = backend.handlePost(request.path, payload);
                    if (response == null) {
                        response = backend.state();
                    }
                    sendJson(output, 200, response, keepAlive, null);
                } catch (RequestError error) {
                    JsonObject response = new JsonObject();
                    response.addProperty("error", error.getMessage());
                    response.add("state", backend.state());
                    sendJson(output, 400, response, keepAlive, null);
                } catch (IOException error) {
                    backend.handleSerialError(error);
                    JsonObject response = new JsonObject();
                    response.addProperty("error", backend.notice());
                    response.add("state", backend.state());
                    sendJson(output, 503, response, keepAlive, null);
                } catch (RuntimeException error) {
                    BridgeLog.warn("控制操作失败", error);
                    JsonObject response = new JsonObject();
                    response.addProperty("error", "内部错误。");
                    response.add("state", backend.state());
                    sendJson(output, 500, response, keepAlive, null);
                }
                return keepAlive;
            }
            sendJson(output, 404, jsonError("页面不存在。"), keepAlive, null);
            return keepAlive;
        }

        sendJson(output, 405, jsonError("不支持的请求方法。"), keepAlive, null);
        return keepAlive;
    }

    private boolean sameOrigin(HttpRequest request) {
        String origin = request.header("origin");
        if (origin == null) {
            return true;
        }
        String host = request.header("host");
        return host != null && origin.equals("http://" + host);
    }

    private static boolean hostAllowed(String hostHeader) {
        if (hostHeader == null) {
            return false;
        }
        String host;
        if (hostHeader.startsWith("[")) {
            int close = hostHeader.indexOf(']');
            if (close < 0) {
                return false;
            }
            host = hostHeader.substring(1, close);
            String rest = hostHeader.substring(close + 1);
            if (!rest.isEmpty() && !rest.matches(":\\d+")) {
                return false;
            }
            if (!host.contains(":")) {
                return false;
            }
            for (int i = 0; i < host.length(); i++) {
                char c = host.charAt(i);
                if (!(Character.digit(c, 16) >= 0 || c == ':' || c == '.' || c == '%')) {
                    return false;
                }
            }
            return true;
        }
        int colon = hostHeader.lastIndexOf(':');
        if (colon >= 0) {
            if (hostHeader.indexOf(':') != colon) {
                return false;
            }
            String portPart = hostHeader.substring(colon + 1);
            if (!portPart.matches("\\d+")) {
                return false;
            }
            host = hostHeader.substring(0, colon);
        } else {
            host = hostHeader;
        }
        host = host.toLowerCase(Locale.ROOT);
        if (host.endsWith(".")) {
            host = host.substring(0, host.length() - 1);
        }
        if (host.equals("localhost") || host.endsWith(".local")) {
            return true;
        }
        return isIpv4(host);
    }

    private static boolean isIpv4(String host) {
        String[] parts = host.split("\\.", -1);
        if (parts.length != 4) {
            return false;
        }
        for (String part : parts) {
            if (part.isEmpty() || part.length() > 3) {
                return false;
            }
            for (int i = 0; i < part.length(); i++) {
                if (part.charAt(i) < '0' || part.charAt(i) > '9') {
                    return false;
                }
            }
            if (Integer.parseInt(part) > 255) {
                return false;
            }
        }
        return true;
    }

    private byte[] readAsset(String name) throws IOException {
        byte[] cached = assetCache.get(name);
        if (cached != null) {
            return cached;
        }
        byte[] data = assets.read(name);
        if (data == null) {
            throw new IOException("missing asset: " + name);
        }
        assetCache.put(name, data);
        return data;
    }

    private void sendAsset(OutputStream output, String name, String contentType,
                           boolean keepAlive, Map<String, String> extraHeaders) throws IOException {
        try {
            writeResponse(output, 200, contentType, readAsset(name), keepAlive, extraHeaders);
        } catch (IOException error) {
            BridgeLog.warn("读取网页资源失败: " + name, error);
            sendJson(output, 500, jsonError("页面资源缺失。"), keepAlive, null);
        }
    }

    private void sendJson(OutputStream output, int status, JsonObject data,
                          boolean keepAlive, Map<String, String> extraHeaders) throws IOException {
        byte[] body = (GSON.toJson(data) + "\n").getBytes(StandardCharsets.UTF_8);
        writeResponse(output, status, "application/json; charset=utf-8",
                body, keepAlive, extraHeaders);
    }

    private static JsonObject jsonError(String message) {
        JsonObject error = new JsonObject();
        error.addProperty("error", message);
        return error;
    }

    private static void writeResponse(OutputStream output, int status, String contentType,
                                      byte[] body, boolean keepAlive,
                                      Map<String, String> extraHeaders) throws IOException {
        StringBuilder head = new StringBuilder();
        head.append("HTTP/1.1 ").append(status).append(' ').append(reason(status)).append("\r\n");
        head.append("Content-Type: ").append(contentType).append("\r\n");
        head.append("Content-Length: ").append(body.length).append("\r\n");
        head.append("Cache-Control: no-store\r\n");
        head.append("X-Content-Type-Options: nosniff\r\n");
        head.append("Referrer-Policy: no-referrer\r\n");
        if (status == 200 && "text/html; charset=utf-8".equals(contentType)) {
            head.append("X-Frame-Options: DENY\r\n");
        }
        if (extraHeaders != null) {
            for (Map.Entry<String, String> header : extraHeaders.entrySet()) {
                head.append(header.getKey()).append(": ").append(header.getValue()).append("\r\n");
            }
        }
        head.append("Connection: ").append(keepAlive ? "keep-alive" : "close").append("\r\n");
        head.append("\r\n");
        output.write(head.toString().getBytes(StandardCharsets.ISO_8859_1));
        if (status != 204 && body.length > 0) {
            output.write(body);
        }
        output.flush();
    }

    private static String reason(int status) {
        switch (status) {
            case 200: return "OK";
            case 204: return "No Content";
            case 400: return "Bad Request";
            case 403: return "Forbidden";
            case 404: return "Not Found";
            case 405: return "Method Not Allowed";
            case 413: return "Payload Too Large";
            case 500: return "Internal Server Error";
            case 503: return "Service Unavailable";
            default: return "Response";
        }
    }

    private boolean isJsonContentType(HttpRequest request) {
        return "application/json".equals(mediaType(request.header("content-type")));
    }

    private static String mediaType(String contentType) {
        if (contentType == null) {
            return "";
        }
        int semicolon = contentType.indexOf(';');
        String media = semicolon >= 0 ? contentType.substring(0, semicolon) : contentType;
        return media.trim().toLowerCase(Locale.ROOT);
    }

    private static String[] staticAsset(String path) {
        switch (path) {
            case "/index.html":
                return new String[]{"web/index.html", "text/html; charset=utf-8"};
            case "/app.js":
                return new String[]{"web/app.js", "text/javascript; charset=utf-8"};
            case "/joystick.js":
                return new String[]{"web/joystick.js", "text/javascript; charset=utf-8"};
            case "/style.css":
                return new String[]{"web/style.css", "text/css; charset=utf-8"};
            default:
                return null;
        }
    }

    private static void closeQuietly(java.io.Closeable closeable) {
        if (closeable != null) {
            try {
                closeable.close();
            } catch (IOException ignored) {
                // Best-effort cleanup.
            }
        }
    }

    private static final class BadRequestException extends IOException {
        final int status;

        BadRequestException(int status, String message) {
            super(message);
            this.status = status;
        }
    }

    private static final class HttpRequest {
        String method;
        String path;
        String query;
        final Map<String, String> headers = new HashMap<>();
        byte[] body = new byte[0];
        boolean keepAlive;
        String remoteAddress;

        static HttpRequest read(BufferedInputStream input) throws IOException {
            String requestLine = readLine(input, MAX_REQUEST_LINE);
            if (requestLine == null) {
                return null;
            }
            HttpRequest request = new HttpRequest();
            String[] parts = requestLine.split(" ", -1);
            if (parts.length != 3 || parts[0].isEmpty() || parts[1].isEmpty()
                    || !parts[1].startsWith("/")
                    || (!"HTTP/1.1".equals(parts[2]) && !"HTTP/1.0".equals(parts[2]))) {
                throw new BadRequestException(400, "请求格式无效。");
            }
            request.method = parts[0];
            int question = parts[1].indexOf('?');
            request.path = question >= 0 ? parts[1].substring(0, question) : parts[1];
            request.query = question >= 0 ? parts[1].substring(question + 1) : "";

            int headerCount = 0;
            while (true) {
                String line = readLine(input, MAX_HEADER_LINE);
                if (line == null) {
                    throw new EOFException("请求头未结束");
                }
                if (line.isEmpty()) {
                    break;
                }
                if (++headerCount > MAX_HEADERS) {
                    throw new BadRequestException(400, "请求头过多。");
                }
                int colon = line.indexOf(':');
                if (colon <= 0) {
                    throw new BadRequestException(400, "请求头格式无效。");
                }
                String name = line.substring(0, colon).trim().toLowerCase(Locale.ROOT);
                String value = line.substring(colon + 1).trim();
                String previous = request.headers.get(name);
                if (previous == null) {
                    request.headers.put(name, value);
                } else if ("cookie".equals(name)) {
                    request.headers.put(name, previous + "; " + value);
                } else if ("content-length".equals(name) && !previous.equals(value)) {
                    throw new BadRequestException(400, "请求长度无效。");
                } else {
                    request.headers.put(name, previous + ", " + value);
                }
            }

            String transferEncoding = request.header("transfer-encoding");
            if (transferEncoding != null && !"identity".equalsIgnoreCase(transferEncoding.trim())) {
                throw new BadRequestException(400, "不支持分块请求体。");
            }
            String lengthHeader = request.header("content-length");
            int contentLength = 0;
            if (lengthHeader != null) {
                if (!lengthHeader.matches("[0-9]+")) {
                    throw new BadRequestException(400, "请求长度无效。");
                }
                try {
                    contentLength = Integer.parseInt(lengthHeader);
                } catch (NumberFormatException error) {
                    throw new BadRequestException(400, "请求长度无效。");
                }
                if (contentLength > MAX_BODY) {
                    throw new BadRequestException(413, "请求体过大。");
                }
            }
            if (contentLength > 0) {
                request.body = readFully(input, contentLength);
            }
            String connection = request.header("connection");
            boolean close = connection != null && containsToken(connection, "close");
            boolean keepAliveRequested = connection != null && containsToken(connection, "keep-alive");
            request.keepAlive = "HTTP/1.1".equals(parts[2]) ? !close : keepAliveRequested;
            return request;
        }

        String header(String name) {
            return headers.get(name);
        }

        private static boolean containsToken(String headerValue, String token) {
            for (String part : headerValue.split(",")) {
                if (part.trim().equalsIgnoreCase(token)) {
                    return true;
                }
            }
            return false;
        }

        private static byte[] readFully(InputStream input, int length) throws IOException {
            byte[] data = new byte[length];
            int offset = 0;
            while (offset < length) {
                int count = input.read(data, offset, length - offset);
                if (count < 0) {
                    throw new EOFException("请求体不完整");
                }
                offset += count;
            }
            return data;
        }

        private static String readLine(BufferedInputStream input, int limit) throws IOException {
            ByteArrayOutputStream buffer = new ByteArrayOutputStream();
            boolean any = false;
            while (true) {
                int value = input.read();
                if (value < 0) {
                    if (!any) {
                        return null;
                    }
                    throw new EOFException("请求行不完整");
                }
                any = true;
                if (value == '\n') {
                    byte[] line = buffer.toByteArray();
                    int length = line.length;
                    if (length > 0 && line[length - 1] == '\r') {
                        length--;
                    }
                    for (int i = 0; i < length; i++) {
                        if (line[i] == '\r') {
                            throw new BadRequestException(400, "请求行格式无效。");
                        }
                    }
                    return new String(line, 0, length, StandardCharsets.ISO_8859_1);
                }
                buffer.write(value);
                if (buffer.size() > limit) {
                    throw new BadRequestException(400, "请求头过大。");
                }
            }
        }
    }
}
