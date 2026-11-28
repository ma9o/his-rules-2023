package vassalbridge;

import VASSAL.build.AbstractBuildable;
import VASSAL.build.Buildable;
import VASSAL.build.GameModule;
import VASSAL.build.module.Chatter;
import VASSAL.build.module.GameComponent;
import VASSAL.command.Command;
import VASSAL.tools.DataArchive;

import javax.swing.SwingUtilities;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.lang.reflect.Field;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URI;
import java.net.URL;
import java.nio.file.Files;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Consumer;
import java.util.function.Function;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/**
 * Minimal permanent VASSAL extension shell loaded once via buildFile.xml.
 * Owns only the loopback ServerSocket, thread pool, JDK-typed shared state, and an
 * in-memory child ClassLoader that hot-reloads all bridge classes from `impl/`
 * inside the .vmdx without dropping the port or resetting logSeq.
 */
public final class HttpBridgeExtension extends AbstractBuildable implements GameComponent {
  public static final String PORT_ATTR = "port";
  public static final String LOCK_HUMAN_HAND_ATTR = "lockHumanHand";
  public static final int DEFAULT_PORT = 18421;

  private static final String IMPL_PREFIX = "impl/";
  private static final String BOOTSTRAP_CLASS = "vassalbridge.impl.BridgeBootstrap";
  private static final String BOOTSTRAP_ENTRY = IMPL_PREFIX + BOOTSTRAP_CLASS.replace('.', '/') + ".class";

  private int configuredPort = DEFAULT_PORT;
  private boolean configuredLockHumanHand = true;

  private final Object reloadLock = new Object();
  private final ConcurrentHashMap<String, Object> sharedState = new ConcurrentHashMap<>();
  private final AtomicInteger reloadCount = new AtomicInteger(0);
  private final AtomicBoolean running = new AtomicBoolean(false);

  private volatile Hooks activeHooks;
  private volatile File watchedVmdx;
  private volatile long watchedMtime;
  private volatile int boundPort;
  private volatile boolean effectiveLockHumanHand;

  private ServerSocket serverSocket;
  private ExecutorService pool;

  private static final class Hooks {
    final String bridgeVersion;
    final Consumer<Socket> handleSocket;
    final Runnable activateOnEdt;
    final Runnable detachOnEdt;
    final Runnable wakeWaiters;
    final Consumer<Boolean> onSetup;

    @SuppressWarnings("unchecked")
    Hooks(Map<String, Object> map) {
      this.bridgeVersion = String.valueOf(map.getOrDefault("bridgeVersion", "unknown"));
      this.handleSocket = (Consumer<Socket>) map.get("handleSocket");
      this.activateOnEdt = (Runnable) map.get("activateOnEdt");
      this.detachOnEdt = (Runnable) map.get("detachOnEdt");
      this.wakeWaiters = (Runnable) map.get("wakeWaiters");
      this.onSetup = (Consumer<Boolean>) map.get("onSetup");
    }
  }

  private static final class MemoryClassLoader extends ClassLoader {
    private final Map<String, byte[]> classes;

    MemoryClassLoader(Map<String, byte[]> classes, ClassLoader parent) {
      super(parent);
      this.classes = classes;
    }

    @Override
    protected Class<?> findClass(String name) throws ClassNotFoundException {
      byte[] bytes = classes.get(name);
      if (bytes == null) {
        throw new ClassNotFoundException(name);
      }
      return defineClass(name, bytes, 0, bytes.length);
    }
  }

  @Override
  public String[] getAttributeNames() {
    return new String[] { PORT_ATTR, LOCK_HUMAN_HAND_ATTR };
  }

  @Override
  public void setAttribute(String key, Object value) {
    if (PORT_ATTR.equals(key) && value != null) {
      try {
        configuredPort = Integer.parseInt(String.valueOf(value).trim());
      } catch (NumberFormatException ignored) {}
    } else if (LOCK_HUMAN_HAND_ATTR.equals(key) && value != null) {
      configuredLockHumanHand = Boolean.parseBoolean(String.valueOf(value).trim());
    }
  }

  @Override
  public String getAttributeValueString(String key) {
    if (PORT_ATTR.equals(key)) return String.valueOf(configuredPort);
    if (LOCK_HUMAN_HAND_ATTR.equals(key)) return String.valueOf(configuredLockHumanHand);
    return null;
  }

  @Override
  public void addTo(Buildable parent) {
    GameModule gm = GameModule.getGameModule();
    gm.getGameState().addGameComponent(this);
    sharedState.put("reloadCount", reloadCount);

    int port = resolvePort();
    effectiveLockHumanHand = resolveLockHumanHand();

    try {
      startServer(port);
    } catch (IOException e) {
      announce(gm, "* HTTP Bridge failed to bind 127.0.0.1:" + port + ": " + e.getMessage());
      return;
    }

    try {
      File vmdx = discoverVmdxFile(gm);
      Map<String, Object> info = reloadFrom(vmdx, false);
      announce(gm, "* HTTP Bridge v" + info.get("bridgeVersion") + " listening on http://127.0.0.1:" + boundPort +
        " (lockHumanHand=" + effectiveLockHumanHand + ", hotReloadable=true)");
    } catch (Throwable t) {
      announce(gm, "* HTTP Bridge failed to load implementation: " + t.getMessage());
    }
  }

  @Override
  public void setup(boolean gameStarting) {
    Hooks h = activeHooks;
    if (h != null && h.onSetup != null) {
      h.onSetup.accept(gameStarting);
    }
  }

  @Override
  public Command getRestoreCommand() {
    return null;
  }

  // Package-private entry points for standalone tests
  void startServer(int port) throws IOException {
    if (!running.compareAndSet(false, true)) return;
    sharedState.putIfAbsent("reloadCount", reloadCount);
    serverSocket = new ServerSocket(port, 50, InetAddress.getByName("127.0.0.1"));
    boundPort = serverSocket.getLocalPort();
    pool = Executors.newCachedThreadPool(r -> {
      Thread t = new Thread(r, "vassal-bridge-http");
      t.setDaemon(true);
      return t;
    });
    Thread acceptThread = new Thread(this::acceptLoop, "vassal-bridge-accept");
    acceptThread.setDaemon(true);
    acceptThread.start();
    Runtime.getRuntime().addShutdownHook(new Thread(this::stopServer, "vassal-bridge-shutdown"));
  }

  void stopServer() {
    if (!running.compareAndSet(true, false)) return;
    Hooks h = activeHooks;
    if (h != null) {
      if (h.wakeWaiters != null) h.wakeWaiters.run();
      if (h.detachOnEdt != null) SwingUtilities.invokeLater(h.detachOnEdt);
    }
    try {
      if (serverSocket != null) serverSocket.close();
    } catch (IOException ignored) {}
    if (pool != null) pool.shutdownNow();
  }

  int getBoundPort() {
    return boundPort;
  }

  Map<String, Object> reload(String pathOverride) {
    File target = null;
    if (pathOverride != null && !pathOverride.trim().isEmpty()) {
      target = new File(pathOverride.trim());
    } else if (watchedVmdx != null) {
      target = watchedVmdx;
    } else {
      target = discoverVmdxFile(GameModule.getGameModule());
    }
    return reloadFrom(target, true);
  }

  Map<String, Object> reloadFrom(File target, boolean isReload) {
    if (target == null || !target.exists()) {
      throw new IllegalArgumentException("Bridge archive/directory not found: " + target);
    }
    synchronized (reloadLock) {
      Map<String, byte[]> classBytes;
      try {
        classBytes = target.isDirectory() ? readClassesFromDir(target) : readClassesFromZip(target);
      } catch (IOException e) {
        throw new IllegalArgumentException("Failed reading bridge classes from " + target + ": " + e.getMessage(), e);
      }
      if (!classBytes.containsKey(BOOTSTRAP_CLASS)) {
        throw new IllegalArgumentException("Archive " + target + " does not contain " + BOOTSTRAP_ENTRY);
      }

      long mtime = target.lastModified();
      MemoryClassLoader loader = new MemoryClassLoader(classBytes, HttpBridgeExtension.class.getClassLoader());
      Hooks newHooks = instantiateImpl(loader);

      Hooks oldHooks = activeHooks;
      watchedVmdx = target;
      watchedMtime = mtime;
      sharedState.put("vmdxPath", target.getAbsolutePath());
      int count = isReload ? reloadCount.incrementAndGet() : reloadCount.get();
      activeHooks = newHooks;

      if (oldHooks != null && oldHooks.wakeWaiters != null) {
        oldHooks.wakeWaiters.run();
      }
      // Run old detach + new attach back-to-back in a single EDT event so no Chatter/Turn events drop
      SwingUtilities.invokeLater(() -> {
        if (oldHooks != null && oldHooks.detachOnEdt != null) {
          oldHooks.detachOnEdt.run();
        }
        if (newHooks.activateOnEdt != null) {
          newHooks.activateOnEdt.run();
        }
      });

      if (isReload) {
        announce(GameModule.getGameModule(),
          "* HTTP Bridge reloaded (#" + count + ", v" + newHooks.bridgeVersion +
          ", " + classBytes.size() + " classes) from " + target.getName());
      }

      Map<String, Object> result = new LinkedHashMap<>();
      result.put("ok", true);
      result.put("reloaded", isReload);
      result.put("reloadCount", count);
      result.put("bridgeVersion", newHooks.bridgeVersion);
      result.put("vmdxPath", target.getAbsolutePath());
      result.put("loadedClasses", classBytes.size());
      return result;
    }
  }

  @SuppressWarnings("unchecked")
  private Hooks instantiateImpl(ClassLoader loader) {
    try {
      Class<?> cls = loader.loadClass(BOOTSTRAP_CLASS);
      Method create = cls.getMethod("create", int.class, boolean.class, Map.class, Function.class);
      Function<String, Map<String, Object>> reloadFn = this::reload;
      Map<String, Object> map = (Map<String, Object>) create.invoke(
        null, boundPort, effectiveLockHumanHand, sharedState, reloadFn);
      return new Hooks(map);
    } catch (InvocationTargetException ite) {
      Throwable cause = ite.getCause() != null ? ite.getCause() : ite;
      if (cause instanceof RuntimeException) throw (RuntimeException) cause;
      throw new RuntimeException("Failed initializing bridge impl: " + cause.getMessage(), cause);
    } catch (Exception e) {
      throw new RuntimeException("Failed loading " + BOOTSTRAP_CLASS + ": " + e.getMessage(), e);
    }
  }

  private void acceptLoop() {
    while (running.get()) {
      try {
        Socket client = serverSocket.accept();
        checkAutoReload();
        Hooks h = activeHooks;
        if (h == null || h.handleSocket == null) {
          try { client.close(); } catch (IOException ignored) {}
          continue;
        }
        pool.submit(() -> h.handleSocket.accept(client));
      } catch (IOException e) {
        if (!running.get()) break;
      }
    }
  }

  // Failsafe: if the watched .vmdx changed on disk, auto-reload before dispatching the socket
  private void checkAutoReload() {
    File f = watchedVmdx;
    if (f == null || !f.isFile()) return;
    long mtime = f.lastModified();
    if (mtime > 0 && mtime != watchedMtime && f.length() > 0) {
      try {
        reloadFrom(f, true);
      } catch (Throwable ignored) {
        // Keep serving with existing impl if archive is mid-write or invalid
      }
    }
  }

  private static Map<String, byte[]> readClassesFromZip(File zipFile) throws IOException {
    Map<String, byte[]> out = new HashMap<>();
    byte[] buf = new byte[8192];
    try (ZipInputStream zis = new ZipInputStream(new FileInputStream(zipFile))) {
      ZipEntry entry;
      while ((entry = zis.getNextEntry()) != null) {
        String name = entry.getName();
        if (!entry.isDirectory() && name.startsWith(IMPL_PREFIX) && name.endsWith(".class")) {
          String className = name.substring(IMPL_PREFIX.length(), name.length() - 6).replace('/', '.');
          ByteArrayOutputStream baos = new ByteArrayOutputStream(4096);
          int n;
          while ((n = zis.read(buf)) >= 0) {
            baos.write(buf, 0, n);
          }
          out.put(className, baos.toByteArray());
        }
        zis.closeEntry();
      }
    }
    return out;
  }

  private static Map<String, byte[]> readClassesFromDir(File root) throws IOException {
    Map<String, byte[]> out = new HashMap<>();
    java.nio.file.Path base = root.toPath();
    try (var stream = Files.walk(base)) {
      for (java.nio.file.Path p : (Iterable<java.nio.file.Path>) stream::iterator) {
        if (Files.isRegularFile(p) && p.toString().endsWith(".class")) {
          String rel = base.relativize(p).toString().replace(File.separatorChar, '/');
          String className = rel.substring(0, rel.length() - 6).replace('/', '.');
          out.put(className, Files.readAllBytes(p));
        }
      }
    }
    return out;
  }

  @SuppressWarnings("unchecked")
  private static File discoverVmdxFile(GameModule gm) {
    String env = System.getenv("VASSAL_BRIDGE_VMDX");
    if (env != null && !env.trim().isEmpty()) {
      return new File(env.trim());
    }
    String sys = System.getProperty("vassal.bridge.vmdx");
    if (sys != null && !sys.trim().isEmpty()) {
      return new File(sys.trim());
    }
    if (gm == null) return null;
    DataArchive da = gm.getDataArchive();
    if (da == null) return null;

    // 1. Standard DataArchive.getURL lookup (works during ModuleExtension.build without opening JarFile)
    try {
      URL url = da.getURL(BOOTSTRAP_ENTRY);
      if (url != null) {
        String spec = url.toString();
        int bang = spec.indexOf("!/");
        if (spec.startsWith("jar:") && bang > 4) {
          File f = new File(new URI(spec.substring(4, bang)));
          if (f.isFile()) return f;
        }
      }
    } catch (Exception ignored) {}

    // 2. Fallback: inspect DataArchive.extensions list
    try {
      Field extField = DataArchive.class.getDeclaredField("extensions");
      extField.setAccessible(true);
      List<DataArchive> exts = (List<DataArchive>) extField.get(da);
      if (exts != null) {
        for (DataArchive ext : exts) {
          if (ext != null && ext.contains(BOOTSTRAP_ENTRY) && ext.getArchive() != null) {
            File f = ext.getArchive().getFile();
            if (f != null && f.isFile()) return f;
          }
        }
      }
    } catch (Exception ignored) {}

    return null;
  }

  private static void announce(GameModule gm, String msg) {
    SwingUtilities.invokeLater(() -> {
      Chatter c = gm != null ? gm.getChatter() : null;
      if (c != null) {
        c.show(msg);
      } else {
        System.out.println(msg);
      }
    });
  }

  private int resolvePort() {
    String env = System.getenv("VASSAL_BRIDGE_PORT");
    if (env != null && !env.trim().isEmpty()) {
      try {
        return Integer.parseInt(env.trim());
      } catch (NumberFormatException ignored) {}
    }
    String sys = System.getProperty("vassal.bridge.port");
    if (sys != null && !sys.trim().isEmpty()) {
      try {
        return Integer.parseInt(sys.trim());
      } catch (NumberFormatException ignored) {}
    }
    return configuredPort;
  }

  private boolean resolveLockHumanHand() {
    String env = System.getenv("VASSAL_BRIDGE_LOCK_HUMAN_HAND");
    if (env != null && !env.trim().isEmpty()) {
      return Boolean.parseBoolean(env.trim());
    }
    String sys = System.getProperty("vassal.bridge.lockHumanHand");
    if (sys != null && !sys.trim().isEmpty()) {
      return Boolean.parseBoolean(sys.trim());
    }
    return configuredLockHumanHand;
  }
}
