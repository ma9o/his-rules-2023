package vassalbridge;

import VASSAL.build.AbstractBuildable;
import VASSAL.build.Buildable;
import VASSAL.build.GameModule;
import VASSAL.build.module.Chatter;
import VASSAL.build.module.GameComponent;
import VASSAL.command.Command;

import javax.swing.SwingUtilities;
import java.io.IOException;

/**
 * VASSAL extension entry point loaded via buildFile.xml inside vassal-http-bridge.vmdx.
 * Starts a local loopback HTTP JSON bridge inside VASSAL so external AI players and
 * a Game Master agent can inspect board state and issue native VASSAL commands.
 */
public final class HttpBridgeExtension extends AbstractBuildable implements GameComponent {
  public static final String PORT_ATTR = "port";
  public static final String LOCK_HUMAN_HAND_ATTR = "lockHumanHand";
  public static final int DEFAULT_PORT = 18421;

  private int configuredPort = DEFAULT_PORT;
  private boolean configuredLockHumanHand = true;

  private ChatLogMonitor logMonitor;
  private BridgeService service;
  private MiniHttpServer server;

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

    int port = resolvePort();
    boolean lockHumanHand = resolveLockHumanHand();

    logMonitor = new ChatLogMonitor();
    attachMonitorSoon(gm);

    service = new BridgeService(logMonitor, port, lockHumanHand);
    SwingUtilities.invokeLater(() -> service.patchModuleMapQuirks());
    server = new MiniHttpServer(port, service::handle);
    try {
      server.start();
      Runtime.getRuntime().addShutdownHook(new Thread(() -> {
        if (server != null) server.stop();
      }, "vassal-bridge-shutdown"));
      announce(gm, "* HTTP Bridge listening on http://127.0.0.1:" + server.getPort() +
        " (lockHumanHand=" + lockHumanHand + ")");
    } catch (IOException e) {
      announce(gm, "* HTTP Bridge failed to bind 127.0.0.1:" + port + ": " + e.getMessage());
    }
  }

  @Override
  public void setup(boolean gameStarting) {
    GameModule gm = GameModule.getGameModule();
    if (gameStarting) {
      attachMonitorSoon(gm);
      if (service != null) {
        SwingUtilities.invokeLater(() -> service.patchModuleMapQuirks());
      }
    }
  }

  @Override
  public Command getRestoreCommand() {
    return null;
  }

  private void attachMonitorSoon(GameModule gm) {
    SwingUtilities.invokeLater(() -> {
      Chatter c = gm.getChatter();
      if (c != null) {
        logMonitor.attach(c);
      }
    });
  }

  private void announce(GameModule gm, String msg) {
    SwingUtilities.invokeLater(() -> {
      Chatter c = gm.getChatter();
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
