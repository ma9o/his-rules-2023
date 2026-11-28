package vassalbridge;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Minimal loopback-only HTTP/1.1 JSON server using java.net.ServerSocket.
 * Works inside VASSAL's bundled JRE even when jdk.httpserver is not present.
 */
public final class MiniHttpServer {
  private static final int MAX_BODY_BYTES = 4 * 1024 * 1024;

  public interface Handler {
    Response handle(Request req) throws Exception;
  }

  public static final class HttpException extends RuntimeException {
    public final int status;

    public HttpException(int status, String message) {
      super(message);
      this.status = status;
    }
  }

  public static final class Request {
    public final String method;
    public final String path;
    public final Map<String, String> query;
    public final Map<String, String> headers;
    public final String body;

    public Request(String method, String path, Map<String, String> query,
                   Map<String, String> headers, String body) {
      this.method = method;
      this.path = path;
      this.query = query;
      this.headers = headers;
      this.body = body;
    }

    public String param(String name) {
      return query.get(name);
    }

    public String param(String name, String defaultVal) {
      String v = query.get(name);
      return (v == null || v.isEmpty()) ? defaultVal : v;
    }

    public boolean boolParam(String name, boolean defaultVal) {
      String v = query.get(name);
      if (v == null || v.isEmpty()) return defaultVal;
      return "true".equalsIgnoreCase(v) || "1".equals(v) || "yes".equalsIgnoreCase(v);
    }

    public int intParam(String name, int defaultVal) {
      String v = query.get(name);
      if (v == null || v.isEmpty()) return defaultVal;
      try {
        return Integer.parseInt(v.trim());
      } catch (NumberFormatException e) {
        return defaultVal;
      }
    }

    public long longParam(String name, long defaultVal) {
      String v = query.get(name);
      if (v == null || v.isEmpty()) return defaultVal;
      try {
        return Long.parseLong(v.trim());
      } catch (NumberFormatException e) {
        return defaultVal;
      }
    }
  }

  public static final class Response {
    public final int status;
    public final String statusText;
    public final Object body;
    public final byte[] rawBytes;
    public final String contentType;

    public Response(int status, String statusText, Object body) {
      this.status = status;
      this.statusText = statusText;
      this.body = body;
      this.rawBytes = null;
      this.contentType = "application/json; charset=utf-8";
    }

    public Response(int status, String statusText, byte[] rawBytes, String contentType) {
      this.status = status;
      this.statusText = statusText;
      this.body = null;
      this.rawBytes = rawBytes;
      this.contentType = contentType;
    }

    public static Response ok(Object body) {
      return new Response(200, "OK", body);
    }

    public static Response binary(byte[] bytes, String contentType) {
      return new Response(200, "OK", bytes, contentType);
    }

    public static Response error(int status, String message) {
      Map<String, Object> err = new LinkedHashMap<>();
      err.put("ok", false);
      err.put("error", message);
      String text;
      switch (status) {
        case 400: text = "Bad Request"; break;
        case 403: text = "Forbidden"; break;
        case 404: text = "Not Found"; break;
        case 405: text = "Method Not Allowed"; break;
        case 409: text = "Conflict"; break;
        default: text = "Internal Server Error"; break;
      }
      return new Response(status, text, err);
    }
  }

  private final int port;
  private final Handler handler;
  private final AtomicBoolean running = new AtomicBoolean(false);
  private ServerSocket serverSocket;
  private ExecutorService pool;
  private Thread acceptThread;

  public MiniHttpServer(int port, Handler handler) {
    this.port = port;
    this.handler = handler;
  }

  public int getPort() {
    return serverSocket != null ? serverSocket.getLocalPort() : port;
  }

  public void start() throws IOException {
    if (!running.compareAndSet(false, true)) return;
    InetAddress loopback = InetAddress.getByName("127.0.0.1");
    serverSocket = new ServerSocket(port, 50, loopback);
    pool = Executors.newCachedThreadPool(r -> {
      Thread t = new Thread(r, "vassal-bridge-http");
      t.setDaemon(true);
      return t;
    });
    acceptThread = new Thread(this::acceptLoop, "vassal-bridge-accept");
    acceptThread.setDaemon(true);
    acceptThread.start();
  }

  public void stop() {
    if (!running.compareAndSet(true, false)) return;
    try {
      if (serverSocket != null) serverSocket.close();
    } catch (IOException ignored) {}
    if (pool != null) pool.shutdownNow();
  }

  private void acceptLoop() {
    while (running.get()) {
      try {
        Socket client = serverSocket.accept();
        pool.submit(() -> handleClient(client));
      } catch (IOException e) {
        if (!running.get()) break;
      }
    }
  }

  private void handleClient(Socket socket) {
    try (Socket s = socket) {
      s.setSoTimeout(60_000);
      BufferedInputStream in = new BufferedInputStream(s.getInputStream());
      OutputStream out = s.getOutputStream();

      String requestLine = readLine(in);
      if (requestLine == null || requestLine.isEmpty()) return;

      String[] parts = requestLine.split(" ");
      if (parts.length < 2) {
        writeResponse(out, Response.error(400, "Malformed request line"));
        return;
      }
      String method = parts[0].toUpperCase(Locale.ROOT);
      String rawTarget = parts[1];

      Map<String, String> headers = new LinkedHashMap<>();
      String line;
      while ((line = readLine(in)) != null && !line.isEmpty()) {
        int idx = line.indexOf(':');
        if (idx > 0) {
          String k = line.substring(0, idx).trim().toLowerCase(Locale.ROOT);
          String v = line.substring(idx + 1).trim();
          headers.put(k, v);
        }
      }

      if ("OPTIONS".equals(method)) {
        writeCorsPreflight(out);
        return;
      }

      int contentLength = 0;
      String cl = headers.get("content-length");
      if (cl != null) {
        try {
          contentLength = Integer.parseInt(cl);
        } catch (NumberFormatException e) {
          writeResponse(out, Response.error(400, "Invalid Content-Length"));
          return;
        }
      }
      if (contentLength < 0 || contentLength > MAX_BODY_BYTES) {
        writeResponse(out, Response.error(400, "Body too large"));
        return;
      }

      String body = "";
      if (contentLength > 0) {
        byte[] buf = readExact(in, contentLength);
        body = new String(buf, StandardCharsets.UTF_8);
      }

      String path = rawTarget;
      Map<String, String> query = new LinkedHashMap<>();
      int qIdx = rawTarget.indexOf('?');
      if (qIdx >= 0) {
        path = rawTarget.substring(0, qIdx);
        parseQuery(rawTarget.substring(qIdx + 1), query);
      }

      Request req = new Request(method, path, query, headers, body);
      Response resp;
      try {
        resp = handler.handle(req);
      } catch (HttpException he) {
        resp = Response.error(he.status, he.getMessage());
      } catch (IllegalArgumentException iae) {
        resp = Response.error(400, iae.getMessage());
      } catch (Throwable t) {
        String msg = t.getMessage();
        resp = Response.error(500, t.getClass().getSimpleName() + (msg != null ? ": " + msg : ""));
      }
      writeResponse(out, resp);
    } catch (IOException ignored) {
    }
  }

  private static void parseQuery(String qs, Map<String, String> out) {
    if (qs == null || qs.isEmpty()) return;
    for (String pair : qs.split("&")) {
      if (pair.isEmpty()) continue;
      int eq = pair.indexOf('=');
      String k = eq >= 0 ? pair.substring(0, eq) : pair;
      String v = eq >= 0 ? pair.substring(eq + 1) : "";
      out.put(urlDecode(k), urlDecode(v));
    }
  }

  private static String urlDecode(String s) {
    try {
      return URLDecoder.decode(s, StandardCharsets.UTF_8.name());
    } catch (Exception e) {
      return s;
    }
  }

  private static String readLine(InputStream in) throws IOException {
    ByteArrayOutputStream buf = new ByteArrayOutputStream(128);
    int prev = -1;
    int b;
    while ((b = in.read()) != -1) {
      if (b == '\n') {
        byte[] arr = buf.toByteArray();
        int len = (prev == '\r' && arr.length > 0) ? arr.length - 1 : arr.length;
        return new String(arr, 0, len, StandardCharsets.UTF_8);
      }
      buf.write(b);
      prev = b;
      if (buf.size() > 65536) {
        throw new IOException("Header line too long");
      }
    }
    if (buf.size() == 0) return null;
    return buf.toString(StandardCharsets.UTF_8.name());
  }

  private static byte[] readExact(InputStream in, int len) throws IOException {
    byte[] buf = new byte[len];
    int offset = 0;
    while (offset < len) {
      int n = in.read(buf, offset, len - offset);
      if (n < 0) throw new IOException("Unexpected EOF reading request body");
      offset += n;
    }
    return buf;
  }

  private static void writeCorsPreflight(OutputStream out) throws IOException {
    String header =
      "HTTP/1.1 204 No Content\r\n" +
      "Access-Control-Allow-Origin: *\r\n" +
      "Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n" +
      "Access-Control-Allow-Headers: Content-Type\r\n" +
      "Content-Length: 0\r\n" +
      "Connection: close\r\n\r\n";
    out.write(header.getBytes(StandardCharsets.UTF_8));
    out.flush();
  }

  private static void writeResponse(OutputStream out, Response resp) throws IOException {
    byte[] payload = resp.rawBytes != null
      ? resp.rawBytes
      : Json.stringify(resp.body).getBytes(StandardCharsets.UTF_8);
    String header =
      "HTTP/1.1 " + resp.status + " " + resp.statusText + "\r\n" +
      "Content-Type: " + resp.contentType + "\r\n" +
      "Access-Control-Allow-Origin: *\r\n" +
      "Cache-Control: no-store\r\n" +
      "Content-Length: " + payload.length + "\r\n" +
      "Connection: close\r\n\r\n";
    out.write(header.getBytes(StandardCharsets.UTF_8));
    out.write(payload);
    out.flush();
  }
}
