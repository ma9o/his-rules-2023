package vassalbridge.impl;

import VASSAL.build.GameModule;
import VASSAL.build.module.Chatter;

import javax.swing.SwingUtilities;
import java.net.Socket;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.function.Consumer;
import java.util.function.Function;

/**
 * Single static factory invoked by the permanent HttpBridgeExtension shell
 * via reflection once per load/reload. Returns plain JDK functional hooks so
 * normal request dispatch has zero reflection overhead and no custom types
 * cross the classloader boundary.
 */
public final class BridgeBootstrap {
  private BridgeBootstrap() {}

  public static Map<String, Object> create(
      int port,
      Map<String, Object> sharedState,
      Function<String, Map<String, Object>> reloader) {
    ChatLogMonitor logMonitor = new ChatLogMonitor(sharedState);
    BridgeService service = new BridgeService(logMonitor, port, sharedState, reloader);
    MiniHttpServer http = new MiniHttpServer(service::handle);

    Runnable activateOnEdt = () -> {
      GameModule gm = GameModule.getGameModule();
      if (gm != null) {
        Chatter c = gm.getChatter();
        if (c != null) {
          logMonitor.attachOnEdt(c);
        }
      }
      service.patchModuleMapQuirks();
    };

    Runnable detachOnEdt = () -> {
      logMonitor.detachOnEdt();
      service.shutdown();
    };

    Runnable wakeWaiters = logMonitor::wakeWaiters;

    Consumer<Boolean> onSetup = gameStarting -> {
      if (Boolean.TRUE.equals(gameStarting)) {
        SwingUtilities.invokeLater(activateOnEdt);
      }
    };

    Consumer<Socket> handleSocket = http::handleClient;

    Map<String, Object> hooks = new LinkedHashMap<>();
    hooks.put("bridgeVersion", BridgeService.BRIDGE_VERSION);
    hooks.put("handleSocket", handleSocket);
    hooks.put("activateOnEdt", activateOnEdt);
    hooks.put("detachOnEdt", detachOnEdt);
    hooks.put("wakeWaiters", wakeWaiters);
    hooks.put("onSetup", onSetup);
    return hooks;
  }

  /** Hot-reload compatibility shim for already-running outer HttpBridgeExtension shells. */
  @Deprecated
  public static Map<String, Object> create(
      int port,
      boolean ignoredLockHumanHand,
      Map<String, Object> sharedState,
      Function<String, Map<String, Object>> reloader) {
    return create(port, sharedState, reloader);
  }
}
