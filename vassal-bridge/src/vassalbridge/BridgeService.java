package vassalbridge;

import VASSAL.Info;
import VASSAL.build.Buildable;
import VASSAL.build.GameModule;
import VASSAL.build.module.BasicLogger;
import VASSAL.build.module.Chatter;
import VASSAL.build.module.DiceButton;
import VASSAL.build.module.GameState;
import VASSAL.build.module.GlobalKeyCommand;
import VASSAL.build.module.Map;
import VASSAL.build.module.MultiActionButton;
import VASSAL.build.module.PieceWindow;
import VASSAL.build.module.PlayerHand;
import VASSAL.build.module.PlayerRoster;
import VASSAL.build.module.PrivateMap;
import VASSAL.build.module.map.DrawPile;
import VASSAL.build.module.map.MassKeyCommand;
import VASSAL.build.module.map.MovementReporter;
import VASSAL.build.module.map.boardPicker.Board;
import VASSAL.build.module.map.boardPicker.board.MapGrid;
import VASSAL.build.module.map.boardPicker.board.Region;
import VASSAL.build.module.map.boardPicker.board.RegionGrid;
import VASSAL.build.module.map.boardPicker.board.ZonedGrid;
import VASSAL.build.module.map.boardPicker.board.mapgrid.Zone;
import VASSAL.build.module.properties.GlobalProperty;
import VASSAL.build.module.properties.MutableProperty;
import VASSAL.build.module.turn.TurnTracker;
import VASSAL.build.widget.PieceSlot;
import VASSAL.command.AddPiece;
import VASSAL.command.ChangeTracker;
import VASSAL.command.Command;
import VASSAL.command.Logger;
import VASSAL.command.NullCommand;
import VASSAL.command.RemovePiece;
import VASSAL.counters.BasicPiece;
import VASSAL.counters.Deck;
import VASSAL.counters.Decorator;
import VASSAL.counters.DynamicProperty;
import VASSAL.counters.Embellishment;
import VASSAL.counters.GamePiece;
import VASSAL.counters.KeyCommand;
import VASSAL.counters.KeyCommandSubMenu;
import VASSAL.counters.Marker;
import VASSAL.counters.Obscurable;
import VASSAL.counters.PieceCloner;
import VASSAL.counters.PieceIterator;
import VASSAL.counters.Properties;
import VASSAL.counters.SetGlobalProperty;
import VASSAL.counters.Stack;
import VASSAL.tools.NamedKeyStroke;

import org.w3c.dom.Document;
import org.w3c.dom.Element;
import org.w3c.dom.Node;
import org.w3c.dom.NodeList;

import javax.imageio.ImageIO;
import javax.swing.Action;
import javax.swing.KeyStroke;
import javax.swing.SwingUtilities;
import javax.xml.parsers.DocumentBuilder;
import javax.xml.parsers.DocumentBuilderFactory;
import java.awt.Color;
import java.awt.Dimension;
import java.awt.Graphics2D;
import java.awt.Point;
import java.awt.Rectangle;
import java.awt.RenderingHints;
import java.awt.image.BufferedImage;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.security.SecureRandom;
import java.text.Normalizer;
import java.util.ArrayList;
import java.util.Collection;
import java.util.Collections;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.Callable;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicReference;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Implements all HTTP JSON API endpoints for reading VASSAL board state
 * (with per-power fog-of-war) and executing game actions on the Swing EDT.
 */
public final class BridgeService {
  private static final Pattern COMBINING_MARKS = Pattern.compile("\\p{InCombiningDiacriticalMarks}+");
  private static final Pattern CARD_SVG_NUM_PATTERN = Pattern.compile("HIS-(\\d+)(?:-2P)?\\.svg", Pattern.CASE_INSENSITIVE);
  private final SecureRandom secureRandom = new SecureRandom();

  public static final class HttpException extends RuntimeException {
    public final int status;

    public HttpException(int status, String message) {
      super(message);
      this.status = status;
    }
  }

  private final ChatLogMonitor logMonitor;
  private final int port;
  private volatile boolean lockHumanHand;
  private boolean impersonatingActor;
  private String realSeatedSideDuringImpersonation;
  private boolean turnListenerAttached;
  private final ConcurrentHashMap<String, String> svgTextCache = new ConcurrentHashMap<>();

  public BridgeService(ChatLogMonitor logMonitor, int port, boolean lockHumanHand) {
    this.logMonitor = logMonitor;
    this.port = port;
    this.lockHumanHand = lockHumanHand;
  }

  public MiniHttpServer.Response handle(MiniHttpServer.Request req) throws Exception {
    String path = req.path;
    while (path.length() > 1 && path.endsWith("/")) {
      path = path.substring(0, path.length() - 1);
    }

    if ("GET".equals(req.method)) {
      switch (path) {
        case "/":
        case "/api":
        case "/api/health":
          return MiniHttpServer.Response.ok(runOnEdt(this::getHealth));
        case "/api/meta":
          return MiniHttpServer.Response.ok(runOnEdt(() -> getMeta(req.boolParam("includeRegions", false))));
        case "/api/state":
          return MiniHttpServer.Response.ok(runOnEdt(() -> getState(req)));
        case "/api/map":
          return MiniHttpServer.Response.ok(runOnEdt(() -> getMapState(req)));
        case "/api/hand":
          return MiniHttpServer.Response.ok(runOnEdt(() -> getHandState(req)));
        case "/api/piece":
          return MiniHttpServer.Response.ok(runOnEdt(() -> getPieceDetail(req)));
        case "/api/locations":
          return MiniHttpServer.Response.ok(runOnEdt(() -> getLocations(req)));
        case "/api/screenshot":
          return handleScreenshot(req);
        case "/api/log":
          return MiniHttpServer.Response.ok(getLog(req));
        case "/api/log/wait":
          return MiniHttpServer.Response.ok(waitForLog(req));
        default:
          return MiniHttpServer.Response.error(404, "Unknown GET endpoint: " + path);
      }
    }

    if ("POST".equals(req.method)) {
      java.util.Map<String, Object> body = Json.parseObject(req.body);
      switch (path) {
        case "/api/pieces/move":
          return MiniHttpServer.Response.ok(executeWithLogs(() -> movePieces(body)));
        case "/api/pieces/command":
          return MiniHttpServer.Response.ok(executeWithLogs(() -> triggerPieceCommand(body)));
        case "/api/pieces/spawn":
          return MiniHttpServer.Response.ok(executeWithLogs(() -> spawnPiece(body)));
        case "/api/pieces/delete":
          return MiniHttpServer.Response.ok(executeWithLogs(() -> deletePieces(body)));
        case "/api/decks/draw":
          return MiniHttpServer.Response.ok(executeWithLogs(() -> drawFromDeck(body)));
        case "/api/decks/shuffle":
          return MiniHttpServer.Response.ok(executeWithLogs(() -> shuffleDeck(body)));
        case "/api/decks/send":
          return MiniHttpServer.Response.ok(executeWithLogs(() -> sendDeck(body)));
        case "/api/decks/purge-diplomacy":
          return MiniHttpServer.Response.ok(executeWithLogs(() -> purgeDiplomacyCards(body)));
        case "/api/hands/transfer-random":
          return MiniHttpServer.Response.ok(executeWithLogs(() -> transferRandomHandCards(body)));
        case "/api/reactions/eligible":
          return MiniHttpServer.Response.ok(runOnEdt(() -> checkReactionEligibility(body)));
        case "/api/dice/roll":
          return MiniHttpServer.Response.ok(executeWithLogs(() -> rollDice(body)));
        case "/api/buttons/trigger":
          return MiniHttpServer.Response.ok(executeWithLogs(() -> triggerButton(body)));
        case "/api/turn":
          return MiniHttpServer.Response.ok(executeWithLogs(() -> handleTurn(body)));
        case "/api/properties/set":
          return MiniHttpServer.Response.ok(executeWithLogs(() -> setGlobalProperty(body)));
        case "/api/undo":
          return MiniHttpServer.Response.ok(executeWithLogs(() -> undoAction(body)));
        case "/api/chat":
          return MiniHttpServer.Response.ok(executeWithLogs(() -> postChat(body)));
        case "/api/game/save":
          return MiniHttpServer.Response.ok(runOnEdt(() -> saveGame(body)));
        case "/api/game/load":
          return MiniHttpServer.Response.ok(executeWithLogs(() -> loadGame(body)));
        case "/api/batch":
          return MiniHttpServer.Response.ok(executeBatch(body));
        default:
          return MiniHttpServer.Response.error(404, "Unknown POST endpoint: " + path);
      }
    }

    return MiniHttpServer.Response.error(405, "Method not allowed: " + req.method);
  }

  // ==================== EDT & Log Capture Helpers ====================

  private <T> T runOnEdt(Callable<T> task) throws Exception {
    if (SwingUtilities.isEventDispatchThread()) {
      return task.call();
    }
    AtomicReference<T> result = new AtomicReference<>();
    AtomicReference<Throwable> error = new AtomicReference<>();
    SwingUtilities.invokeAndWait(() -> {
      try {
        result.set(task.call());
      } catch (Throwable t) {
        error.set(t);
      }
    });
    Throwable t = error.get();
    if (t != null) {
      if (t instanceof RuntimeException) throw (RuntimeException) t;
      if (t instanceof Exception) throw (Exception) t;
      throw new RuntimeException(t);
    }
    return result.get();
  }

  private void flushEdt() {
    if (SwingUtilities.isEventDispatchThread()) return;
    try {
      SwingUtilities.invokeAndWait(() -> {});
      // Second flush catches nested invokeLater calls (e.g. Chatter.show)
      SwingUtilities.invokeAndWait(() -> {});
    } catch (Exception ignored) {}
  }

  private java.util.Map<String, Object> executeWithLogs(Callable<java.util.Map<String, Object>> action)
      throws Exception {
    long beforeSeq = logMonitor.latestSeq();
    java.util.Map<String, Object> res = runOnEdt(action);
    flushEdt();
    List<String> newLogs = logMonitor.getTextsSince(beforeSeq);
    res.put("newLogLines", newLogs);
    res.put("logSeq", logMonitor.latestSeq());
    return res;
  }

  // ==================== Visibility / Fog-of-War ====================

  private String getSeatedSide() {
    String side = impersonatingActor ? realSeatedSideDuringImpersonation : PlayerRoster.getMySide();
    if (side == null || side.trim().isEmpty()) return null;
    if ("<observer>".equalsIgnoreCase(side.trim()) || "observer".equalsIgnoreCase(side.trim())) {
      return null;
    }
    return side;
  }

  private List<String> getAllSides() {
    GameModule gm = GameModule.getGameModule();
    PlayerRoster roster = gm.getPlayerRoster();
    if (roster == null) return Collections.emptyList();
    List<String> sides = roster.getSides();
    return sides == null ? Collections.emptyList() : new ArrayList<>(sides);
  }

  private String resolveSideName(String raw) {
    if (raw == null || raw.trim().isEmpty()) return null;
    String n = normalizeKey(raw);
    List<String> sides = getAllSides();
    for (String s : sides) {
      if (normalizeKey(s).equals(n)) return s;
    }
    // Common singular/plural & adjective aliases (esp. Here I Stand)
    for (String s : sides) {
      String sn = normalizeKey(s);
      if (sn.equals(n + "s") || n.equals(sn + "s")) return s;
      if (sn.startsWith("hapsburg") && (n.startsWith("habsburg") || n.startsWith("hapsburg"))) return s;
      if (sn.equals("england") && n.equals("english")) return s;
      if (sn.equals("france") && n.equals("french")) return s;
      if (sn.equals("papacy") && (n.equals("papal") || n.equals("pope"))) return s;
      if (sn.equals("ottoman") && n.equals("ottomans")) return s;
      if (sn.equals("protestant") && (n.equals("protestants") || n.equals("lutheran"))) return s;
    }
    return null;
  }

  private static final class ViewerContext {
    final String raw;
    final String side; // null if public/gm/omni
    final boolean omni;

    ViewerContext(String raw, String side, boolean omni) {
      this.raw = raw;
      this.side = side;
      this.omni = omni;
    }
  }

  private ViewerContext resolveViewer(String rawViewer) {
    String v = (rawViewer == null || rawViewer.trim().isEmpty()) ? "public" : rawViewer.trim();
    String lower = v.toLowerCase(Locale.ROOT);
    if ("public".equals(lower) || "gm".equals(lower) || "observer".equals(lower)) {
      return new ViewerContext(lower, null, false);
    }
    if ("omni".equals(lower) || "all".equals(lower)) {
      String seated = getSeatedSide();
      if (lockHumanHand && seated != null) {
        throw new HttpException(403,
          "viewer=omni is blocked while human is seated as '" + seated +
          "' (set VASSAL_BRIDGE_LOCK_HUMAN_HAND=false to allow)");
      }
      return new ViewerContext("omni", null, true);
    }
    String side = resolveSideName(v);
    if (side == null) {
      throw new HttpException(400,
        "Unknown viewer '" + rawViewer + "'. Expected 'public', 'gm', 'omni', or one of " + getAllSides());
    }
    return new ViewerContext(side, side, false);
  }

  private boolean isPrivateMap(Map map) {
    if (!(map instanceof PrivateMap)) return false;
    String vis = ((PrivateMap) map).getAttributeValueString("visible");
    return !"true".equalsIgnoreCase(vis);
  }

  private List<String> getPrivateMapOwners(Map map) {
    if (!(map instanceof PrivateMap)) return Collections.emptyList();
    String raw = ((PrivateMap) map).getAttributeValueString("side");
    if (raw == null || raw.trim().isEmpty()) {
      String byName = resolveSideName(map.getMapName());
      return byName != null ? Collections.singletonList(byName) : Collections.emptyList();
    }
    List<String> owners = new ArrayList<>();
    for (String part : raw.split(",")) {
      String trimmed = part.trim();
      if (!trimmed.isEmpty()) owners.add(trimmed);
    }
    return owners;
  }

  private boolean canViewMap(Map map, ViewerContext viewer) {
    if (!isPrivateMap(map)) return true;
    List<String> owners = getPrivateMapOwners(map);
    String seated = getSeatedSide();
    if (lockHumanHand && seated != null && containsIgnoreCase(owners, seated)) {
      return false;
    }
    if (viewer.omni) return true;
    if (viewer.side != null && containsIgnoreCase(owners, viewer.side)) {
      return true;
    }
    return false;
  }

  private boolean canViewDeckContents(Deck deck, ViewerContext viewer) {
    if (deck == null) return false;
    Map m = deck.getMap();
    if (m != null && !canViewMap(m, viewer)) return false;
    if (deck.isFaceDown()) {
      return viewer.omni;
    }
    // Keep randomizer/shuffler decks opaque unless omni
    String dn = deck.getDeckName() == null ? "" : deck.getDeckName().toLowerCase(Locale.ROOT);
    if (dn.contains("shuffler") || dn.startsWith("random")) {
      return viewer.omni;
    }
    return true;
  }

  private boolean isHumanLockedPrivateMap(Map map) {
    if (!lockHumanHand || !isPrivateMap(map)) return false;
    String seated = getSeatedSide();
    if (seated == null) return false;
    return containsIgnoreCase(getPrivateMapOwners(map), seated);
  }

  // ==================== Read Endpoints ====================

  private java.util.Map<String, Object> getHealth() {
    GameModule gm = GameModule.getGameModule();
    GameState gs = gm.getGameState();
    java.util.Map<String, Object> out = new LinkedHashMap<>();
    out.put("ok", true);
    out.put("bridgeVersion", "1.1.0");
    out.put("vassalVersion", Info.getVersion());
    out.put("moduleName", gm.getGameName());
    out.put("moduleVersion", gm.getGameVersion());
    out.put("gameStarted", gs != null && gs.isGameStarted());
    out.put("seatedSide", getSeatedSide());
    out.put("sides", getAllSides());
    out.put("turn", readTurnInfo());
    out.put("port", port);
    out.put("lockHumanHand", lockHumanHand);
    out.put("logSeq", logMonitor.latestSeq());
    return out;
  }

  private java.util.Map<String, Object> getMeta(boolean includeRegions) {
    GameModule gm = GameModule.getGameModule();
    java.util.Map<String, Object> out = new LinkedHashMap<>();
    out.put("ok", true);
    out.put("moduleName", gm.getGameName());
    out.put("moduleVersion", gm.getGameVersion());
    out.put("seatedSide", getSeatedSide());
    out.put("sides", getAllSides());

    List<java.util.Map<String, Object>> mapsList = new ArrayList<>();
    for (Map m : getAllMaps()) {
      java.util.Map<String, Object> mm = new LinkedHashMap<>();
      mm.put("name", m.getMapName());
      mm.put("isPlayerHand", m instanceof PlayerHand);
      mm.put("isPrivate", isPrivateMap(m));
      if (m instanceof PrivateMap) {
        mm.put("owners", getPrivateMapOwners(m));
      }
      List<String> boards = new ArrayList<>();
      for (Board b : m.getBoards()) {
        boards.add(b.getName());
      }
      mm.put("boards", boards);

      List<ZoneInfo> zones = collectZones(m);
      List<String> zoneNames = new ArrayList<>();
      for (ZoneInfo zi : zones) zoneNames.add(zi.name);
      mm.put("zones", zoneNames);

      List<RegionInfo> regions = collectRegions(m);
      mm.put("regionCount", regions.size());
      if (includeRegions) {
        List<java.util.Map<String, Object>> rList = new ArrayList<>();
        for (RegionInfo ri : regions) rList.add(ri.toMap());
        mm.put("regions", rList);
      }

      List<java.util.Map<String, Object>> decks = new ArrayList<>();
      for (DrawPile dp : m.getAllDescendantComponentsOf(DrawPile.class)) {
        Deck d = resolveLiveDeck(dp);
        java.util.Map<String, Object> dm = new LinkedHashMap<>();
        dm.put("name", dp.getConfigureName());
        dm.put("faceDown", d != null && d.isFaceDown());
        dm.put("drawFaceUp", d != null && d.isDrawFaceUp());
        dm.put("count", d != null ? d.getPieceCount() : 0);
        if (d != null && !isBlank(d.getReshuffleCommand())) {
          dm.put("reshuffleCommand", d.getReshuffleCommand());
          dm.put("reshuffleTarget", d.getReshuffleTarget());
        }
        decks.add(dm);
      }
      mm.put("decks", decks);
      mapsList.add(mm);
    }
    out.put("maps", mapsList);

    List<java.util.Map<String, Object>> dice = new ArrayList<>();
    for (DiceButton db : gm.getAllDescendantComponentsOf(DiceButton.class)) {
      java.util.Map<String, Object> dm = new LinkedHashMap<>();
      dm.put("name", db.getConfigureName());
      dm.put("text", db.getAttributeValueString("text"));
      dm.put("nDice", db.getAttributeValueString("nDice"));
      dm.put("nSides", db.getAttributeValueString("nSides"));
      dm.put("prompt", "true".equalsIgnoreCase(db.getAttributeValueString("prompt")));
      dice.add(dm);
    }
    out.put("diceButtons", dice);

    List<java.util.Map<String, Object>> buttons = new ArrayList<>();
    for (MassKeyCommand mkc : gm.getAllDescendantComponentsOf(MassKeyCommand.class)) {
      java.util.Map<String, Object> bm = new LinkedHashMap<>();
      bm.put("type", mkc.getClass().getSimpleName());
      bm.put("name", mkc.getConfigureName());
      bm.put("buttonText", mkc.getAttributeValueString("buttonText"));
      bm.put("description", mkc.getAttributeValueString("description"));
      bm.put("tooltip", mkc.getAttributeValueString("tooltip"));
      bm.put("scope", findOwningMapName(mkc));
      buttons.add(bm);
    }
    for (MultiActionButton mab : gm.getAllDescendantComponentsOf(MultiActionButton.class)) {
      java.util.Map<String, Object> bm = new LinkedHashMap<>();
      bm.put("type", "MultiActionButton");
      bm.put("name", mab.getConfigureName());
      bm.put("description", mab.getAttributeValueString("description"));
      bm.put("tooltip", mab.getAttributeValueString("tooltip"));
      bm.put("scope", findOwningMapName(mab));
      buttons.add(bm);
    }
    out.put("buttons", buttons);

    List<java.util.Map<String, Object>> palettes = new ArrayList<>();
    for (PieceWindow pw : gm.getAllDescendantComponentsOf(PieceWindow.class)) {
      java.util.Map<String, Object> pm = new LinkedHashMap<>();
      pm.put("name", pw.getConfigureName());
      List<String> slots = new ArrayList<>();
      for (PieceSlot ps : pw.getAllDescendantComponentsOf(PieceSlot.class)) {
        slots.add(ps.getConfigureName());
      }
      pm.put("slots", slots);
      palettes.add(pm);
    }
    out.put("palettes", palettes);

    return out;
  }

  private java.util.Map<String, Object> getState(MiniHttpServer.Request req) {
    ViewerContext viewer = resolveViewer(req.param("viewer", "public"));
    boolean includeCommands = req.boolParam("includeCommands", false);
    boolean allProps = req.boolParam("allProps", false);
    String mapsFilterRaw = req.param("maps");
    Set<String> mapFilter = null;
    if (mapsFilterRaw != null && !mapsFilterRaw.trim().isEmpty()) {
      mapFilter = new HashSet<>();
      for (String p : mapsFilterRaw.split(",")) {
        String t = p.trim();
        if (!t.isEmpty()) mapFilter.add(normalizeKey(t));
      }
    }

    GameModule gm = GameModule.getGameModule();
    java.util.Map<String, Object> out = new LinkedHashMap<>();
    out.put("ok", true);
    out.put("viewer", viewer.raw);
    out.put("seatedSide", getSeatedSide());
    out.put("gameStarted", gm.getGameState().isGameStarted());
    out.put("turn", readTurnInfo());
    out.put("logSeq", logMonitor.latestSeq());
    out.put("globalProperties", readGlobalProperties(allProps));

    // Hands summary
    java.util.Map<String, Object> hands = new LinkedHashMap<>();
    for (Map m : getAllMaps()) {
      if (!(m instanceof PlayerHand)) continue;
      boolean canView = canViewMap(m, viewer);
      List<GamePiece> handPieces = collectHandPieces(m);
      java.util.Map<String, Object> hm = new LinkedHashMap<>();
      hm.put("map", m.getMapName());
      hm.put("owners", getPrivateMapOwners(m));
      hm.put("count", handPieces.size());
      hm.put("accessible", canView);
      if (canView) {
        List<java.util.Map<String, Object>> cards = new ArrayList<>();
        for (GamePiece p : handPieces) {
          cards.add(serializePiece(p, true, true));
        }
        hm.put("pieces", cards);
      }
      hands.put(m.getMapName(), hm);
    }
    out.put("hands", hands);

    // Decks summary
    List<java.util.Map<String, Object>> decksOut = new ArrayList<>();
    for (Map m : getAllMaps()) {
      if (isPrivateMap(m) && !canViewMap(m, viewer)) continue;
      for (DrawPile dp : m.getAllDescendantComponentsOf(DrawPile.class)) {
        Deck d = resolveLiveDeck(dp);
        if (d == null) continue;
        java.util.Map<String, Object> dm = new LinkedHashMap<>();
        dm.put("name", dp.getConfigureName());
        dm.put("map", m.getMapName());
        dm.put("count", d.getPieceCount());
        dm.put("faceDown", d.isFaceDown());
        boolean showContents = canViewDeckContents(d, viewer);
        dm.put("contentsVisible", showContents);
        if (showContents) {
          List<java.util.Map<String, Object>> dPieces = new ArrayList<>();
          for (int i = 0; i < d.getPieceCount(); i++) {
            dPieces.add(serializePiece(d.getPieceAt(i), false, false));
          }
          dm.put("pieces", dPieces);
        }
        decksOut.add(dm);
      }
    }
    out.put("decks", decksOut);

    // Public maps
    java.util.Map<String, Object> mapsOut = new LinkedHashMap<>();
    for (Map m : getAllMaps()) {
      if (m instanceof PlayerHand) continue;
      if (isPrivateMap(m) && !canViewMap(m, viewer)) continue;
      if (mapFilter != null && !mapFilter.contains(normalizeKey(m.getMapName()))) continue;
      mapsOut.put(m.getMapName(), serializeMap(m, viewer, null, null, null, includeCommands));
    }
    out.put("maps", mapsOut);
    return out;
  }

  private java.util.Map<String, Object> getMapState(MiniHttpServer.Request req) {
    String mapName = req.param("name", "Map");
    ViewerContext viewer = resolveViewer(req.param("viewer", "public"));
    String location = req.param("location");
    String locations = req.param("locations");
    String locSpec = !isBlank(locations) ? locations : location;
    String zone = req.param("zone");
    String search = req.param("search");
    boolean includeCommands = req.boolParam("includeCommands", false);

    Map m = findMapRequired(mapName);
    if (!canViewMap(m, viewer)) {
      throw new HttpException(403,
        "Viewer '" + viewer.raw + "' is not authorized to view private map '" + m.getMapName() + "'");
    }
    java.util.Map<String, Object> out = new LinkedHashMap<>();
    out.put("ok", true);
    out.put("viewer", viewer.raw);
    out.put("map", m.getMapName());
    out.putAll(serializeMap(m, viewer, locSpec, zone, search, includeCommands));
    return out;
  }

  private java.util.Map<String, Object> getHandState(MiniHttpServer.Request req) {
    String sideParam = req.param("side");
    String viewerParam = req.param("viewer");
    if ((sideParam == null || sideParam.isEmpty()) && viewerParam != null && !viewerParam.isEmpty()) {
      sideParam = viewerParam;
    }
    if ((viewerParam == null || viewerParam.isEmpty()) && sideParam != null && !sideParam.isEmpty()) {
      viewerParam = sideParam;
    }
    if (sideParam == null || sideParam.isEmpty()) {
      throw new HttpException(400, "Missing required query parameter 'side' (or 'viewer')");
    }
    String side = resolveSideName(sideParam);
    if (side == null) {
      throw new HttpException(400, "Unknown side '" + sideParam + "'. Expected one of " + getAllSides());
    }
    ViewerContext viewer = resolveViewer(viewerParam);

    PlayerHand hand = findPlayerHand(side);
    if (hand == null) {
      throw new HttpException(404, "No PlayerHand map found for side '" + side + "'");
    }
    if (!canViewMap(hand, viewer)) {
      throw new HttpException(403,
        "Viewer '" + viewer.raw + "' cannot read hand for '" + side + "'" +
        (isHumanLockedPrivateMap(hand) ? " (human hand is locked)" : ""));
    }

    List<GamePiece> pieces = collectHandPieces(hand);
    List<java.util.Map<String, Object>> cards = new ArrayList<>();
    for (GamePiece p : pieces) {
      cards.add(serializePiece(p, true, true));
    }

    java.util.Map<String, Object> out = new LinkedHashMap<>();
    out.put("ok", true);
    out.put("side", side);
    out.put("map", hand.getMapName());
    out.put("count", cards.size());
    out.put("pieces", cards);
    return out;
  }

  private java.util.Map<String, Object> getPieceDetail(MiniHttpServer.Request req) {
    String id = req.param("id");
    if (id == null || id.trim().isEmpty()) {
      throw new HttpException(400, "Missing required query parameter 'id'");
    }
    ViewerContext viewer = resolveViewer(req.param("viewer", "public"));
    GamePiece p = findPieceRequired(id);
    if (!canViewPiece(p, viewer)) {
      throw new HttpException(403, "Viewer '" + viewer.raw + "' is not authorized to inspect piece " + id);
    }
    boolean unmask = isPrivateMap(p.getMap()) || viewer.omni;
    java.util.Map<String, Object> out = new LinkedHashMap<>();
    out.put("ok", true);
    out.put("piece", serializePiece(p, true, unmask));
    return out;
  }

  private java.util.Map<String, Object> getLocations(MiniHttpServer.Request req) {
    String mapName = req.param("map", "Map");
    String search = req.param("search");
    String normSearch = search == null ? null : normalizeKey(search);
    Map m = findMapRequired(mapName);

    List<java.util.Map<String, Object>> regionsOut = new ArrayList<>();
    for (RegionInfo ri : collectRegions(m)) {
      if (normSearch != null && !normalizeKey(ri.name).contains(normSearch)) continue;
      regionsOut.add(ri.toMap());
    }

    List<java.util.Map<String, Object>> zonesOut = new ArrayList<>();
    for (ZoneInfo zi : collectZones(m)) {
      if (normSearch != null && !normalizeKey(zi.name).contains(normSearch)) continue;
      zonesOut.add(zi.toMap());
    }

    java.util.Map<String, Object> out = new LinkedHashMap<>();
    out.put("ok", true);
    out.put("map", m.getMapName());
    out.put("regions", regionsOut);
    out.put("zones", zonesOut);
    return out;
  }

  private MiniHttpServer.Response handleScreenshot(MiniHttpServer.Request req) throws Exception {
    String mapName = req.param("map", "Map");
    ViewerContext viewer = resolveViewer(req.param("viewer", "public"));
    String region = req.param("region");
    if (isBlank(region)) region = req.param("location");
    String zone = req.param("zone");
    String xParam = req.param("x");
    String yParam = req.param("y");
    int reqW = req.intParam("width", 1200);
    int reqH = req.intParam("height", 900);
    int maxSize = Math.max(64, Math.min(req.intParam("maxSize", 1600), 3000));
    String saveTo = req.param("saveTo");

    final String finalRegion = region;
    byte[][] pngHolder = new byte[1][];
    int[] dims = new int[2];
    Rectangle[] cropBox = new Rectangle[1];
    String[] resolvedMapName = new String[1];

    runOnEdt(() -> {
      Map m = findMapRequired(mapName);
      if (!canViewMap(m, viewer)) {
        throw new HttpException(403,
          "Viewer '" + viewer.raw + "' is not authorized to screenshot private map '" + m.getMapName() + "'");
      }
      resolvedMapName[0] = m.getMapName();
      Dimension mapDim = m.mapSize();
      if (mapDim == null || mapDim.width <= 0 || mapDim.height <= 0) {
        throw new HttpException(400, "Map '" + m.getMapName() + "' has no renderable dimensions");
      }

      Rectangle mapRect;
      boolean hasCenter = !isBlank(finalRegion) || !isBlank(zone) || (!isBlank(xParam) && !isBlank(yParam));
      if (hasCenter) {
        java.util.Map<String, Object> spec = new LinkedHashMap<>();
        spec.put("map", m.getMapName());
        if (!isBlank(finalRegion)) spec.put("region", finalRegion);
        if (!isBlank(zone)) spec.put("zone", zone);
        if (!isBlank(xParam) && !isBlank(yParam)) {
          spec.put("x", Integer.parseInt(xParam.trim()));
          spec.put("y", Integer.parseInt(yParam.trim()));
        }
        Destination d = resolveDestination(spec, m);
        int w = Math.max(100, Math.min(reqW, mapDim.width));
        int h = Math.max(100, Math.min(reqH, mapDim.height));
        int x0 = Math.max(0, Math.min(d.point.x - w / 2, mapDim.width - w));
        int y0 = Math.max(0, Math.min(d.point.y - h / 2, mapDim.height - h));
        mapRect = new Rectangle(x0, y0, w, h);
      } else {
        mapRect = new Rectangle(0, 0, mapDim.width, mapDim.height);
      }
      cropBox[0] = mapRect;

      Rectangle compRect = m.mapToComponent(mapRect);
      if (compRect.width <= 0 || compRect.height <= 0) {
        throw new HttpException(400, "Computed empty screenshot bounds for map '" + m.getMapName() + "'");
      }

      double scale = 1.0;
      int maxComp = Math.max(compRect.width, compRect.height);
      if (maxComp > maxSize) {
        scale = (double) maxSize / (double) maxComp;
      }
      int outW = Math.max(1, (int) Math.round(compRect.width * scale));
      int outH = Math.max(1, (int) Math.round(compRect.height * scale));
      dims[0] = outW;
      dims[1] = outH;

      BufferedImage img = new BufferedImage(outW, outH, BufferedImage.TYPE_INT_RGB);
      Graphics2D g = img.createGraphics();
      try {
        g.setRenderingHint(RenderingHints.KEY_INTERPOLATION, RenderingHints.VALUE_INTERPOLATION_BICUBIC);
        g.setRenderingHint(RenderingHints.KEY_ANTIALIASING, RenderingHints.VALUE_ANTIALIAS_ON);
        g.setColor(Color.WHITE);
        g.fillRect(0, 0, outW, outH);
        if (scale != 1.0) {
          g.scale((double) outW / compRect.width, (double) outH / compRect.height);
        }
        g.translate(-compRect.x, -compRect.y);
        m.paintRegion(g, compRect, null);
      } finally {
        g.dispose();
      }

      ByteArrayOutputStream baos = new ByteArrayOutputStream(64 * 1024);
      ImageIO.write(img, "png", baos);
      pngHolder[0] = baos.toByteArray();
      return null;
    });

    if (!isBlank(saveTo)) {
      File outFile = new File(saveTo);
      File parent = outFile.getParentFile();
      if (parent != null && !parent.exists()) parent.mkdirs();
      try (FileOutputStream fos = new FileOutputStream(outFile)) {
        fos.write(pngHolder[0]);
      }
      java.util.Map<String, Object> meta = new LinkedHashMap<>();
      meta.put("ok", true);
      meta.put("map", resolvedMapName[0]);
      meta.put("path", outFile.getAbsolutePath());
      meta.put("width", dims[0]);
      meta.put("height", dims[1]);
      meta.put("bytes", pngHolder[0].length);
      java.util.Map<String, Object> cr = new LinkedHashMap<>();
      cr.put("x", cropBox[0].x);
      cr.put("y", cropBox[0].y);
      cr.put("width", cropBox[0].width);
      cr.put("height", cropBox[0].height);
      meta.put("mapCrop", cr);
      return MiniHttpServer.Response.ok(meta);
    }

    return MiniHttpServer.Response.binary(pngHolder[0], "image/png");
  }

  private java.util.Map<String, Object> getLog(MiniHttpServer.Request req) {
    long since = req.longParam("since", 0L);
    int limit = req.intParam("limit", 200);
    java.util.Map<String, Object> out = new LinkedHashMap<>();
    out.put("ok", true);
    out.put("latestSeq", logMonitor.latestSeq());
    out.put("entries", logMonitor.getSince(since, limit));
    return out;
  }

  private java.util.Map<String, Object> waitForLog(MiniHttpServer.Request req) {
    long since = req.longParam("since", logMonitor.latestSeq());
    long timeoutMs = req.longParam("timeoutMs", 25_000L);
    int limit = req.intParam("limit", 200);
    List<java.util.Map<String, Object>> entries = logMonitor.waitForNew(since, timeoutMs, limit);
    java.util.Map<String, Object> out = new LinkedHashMap<>();
    out.put("ok", true);
    out.put("latestSeq", logMonitor.latestSeq());
    out.put("timedOut", entries.isEmpty());
    out.put("entries", entries);
    return out;
  }

  // ==================== Mutation / Action Endpoints ====================

  private java.util.Map<String, Object> movePieces(java.util.Map<String, Object> body) {
    List<String> ids = readIdList(body, "pieceIds", "pieceId");
    if (ids.isEmpty()) {
      throw new HttpException(400, "Provide 'pieceId' or 'pieceIds'");
    }
    String actor = str(body, "actor");
    boolean snap = bool(body, "snap", true);
    boolean report = bool(body, "report", true);

    return withActorSide(actor, () -> {
      GameModule gm = GameModule.getGameModule();
      List<java.util.Map<String, Object>> moved = new ArrayList<>();
      Set<Map> dirtyMaps = new LinkedHashSet<>();

      for (String id : ids) {
        GamePiece piece = findPieceRequired(id);
        Map oldMap = piece.getMap();
        if (isHumanLockedPrivateMap(oldMap)) {
          throw new HttpException(403, "Cannot move pieces out of locked human hand '" + oldMap.getMapName() + "'");
        }
        Destination dest = resolveDestination(body, oldMap);
        Point pt = dest.point;
        if (snap && !dest.noSnap && !dest.isDeck && !(dest.map instanceof PlayerHand)) {
          pt = dest.map.snapTo(pt);
        }

        Command c = new NullCommand();
        c = c.append(Decorator.putOldProperties(piece));
        c = c.append(dest.map.placeOrMerge(piece, pt));

        KeyStroke moveKey = dest.map.getMoveKey();
        if (moveKey != null && !dest.isDeck) {
          c = c.append(piece.keyEvent(moveKey));
        }

        if (report) {
          MovementReporter mr = new MovementReporter(c);
          Command reportCmd = mr.getReportCommand();
          if (reportCmd != null && !reportCmd.isNull()) {
            reportCmd.execute();
            c = c.append(reportCmd);
          }
        }

        gm.sendAndLog(c);
        if (oldMap != null) dirtyMaps.add(oldMap);
        dirtyMaps.add(dest.map);

        java.util.Map<String, Object> item = new LinkedHashMap<>();
        item.put("id", piece.getId());
        if (!isHumanLockedPrivateMap(dest.map)) {
          item.put("name", safeName(piece, false));
          item.put("map", dest.map.getMapName());
          item.put("location", piece.getProperty("LocationName"));
          item.put("x", piece.getPosition().x);
          item.put("y", piece.getPosition().y);
        } else {
          item.put("map", dest.map.getMapName());
          item.put("redacted", true);
        }
        moved.add(item);
      }

      for (Map m : dirtyMaps) m.repaint();

      java.util.Map<String, Object> out = new LinkedHashMap<>();
      out.put("ok", true);
      out.put("moved", moved);
      return out;
    });
  }

  private java.util.Map<String, Object> triggerPieceCommand(java.util.Map<String, Object> body) {
    List<String> ids = readIdList(body, "pieceIds", "pieceId");
    if (ids.isEmpty()) {
      throw new HttpException(400, "Provide 'pieceId' or 'pieceIds'");
    }
    String commandName = str(body, "command");
    String keyName = str(body, "key");
    if (isBlank(commandName) && isBlank(keyName)) {
      throw new HttpException(400, "Provide 'command' (menu label) or 'key' (named keystroke)");
    }
    String actor = str(body, "actor");

    return withActorSide(actor, () -> {
      GameModule gm = GameModule.getGameModule();
      List<java.util.Map<String, Object>> results = new ArrayList<>();
      Set<Map> dirtyMaps = new LinkedHashSet<>();

      for (String id : ids) {
        GamePiece piece = findPieceRequired(id);
        Map oldMap = piece.getMap();
        if (isHumanLockedPrivateMap(oldMap)) {
          throw new HttpException(403, "Cannot invoke commands on pieces in locked human hand '" + oldMap.getMapName() + "'");
        }

        KeyCommand matched = findMatchingKeyCommand(piece, commandName, keyName);
        if (matched == null) {
          List<String> avail = new ArrayList<>();
          for (java.util.Map<String, Object> cm : extractKeyCommands(piece)) {
            avail.add(String.valueOf(cm.get("name")));
          }
          throw new HttpException(400,
            "Command '" + (commandName != null ? commandName : keyName) + "' not found/enabled on piece " +
            id + " (" + safeName(piece, true) + "). Available: " + avail);
        }

        KeyStroke ks = matched.getKeyStroke();
        if (ks == null && matched.getNamedKeyStroke() != null) {
          ks = matched.getNamedKeyStroke().getKeyStroke();
        }
        if (ks == null) {
          throw new HttpException(400, "Matched command '" + matched.getName() + "' has no KeyStroke");
        }

        Command c = piece.keyEvent(ks);
        if (c != null && !c.isNull()) {
          gm.sendAndLog(c);
        }
        if (oldMap != null) dirtyMaps.add(oldMap);
        if (piece.getMap() != null) dirtyMaps.add(piece.getMap());

        java.util.Map<String, Object> item = new LinkedHashMap<>();
        item.put("id", piece.getId());
        item.put("command", matched.getName());
        boolean stillExists = gm.getGameState().getPieceForId(piece.getId()) != null;
        item.put("exists", stillExists);
        if (stillExists && !isHumanLockedPrivateMap(piece.getMap())) {
          item.put("name", safeName(piece, isPrivateMap(piece.getMap())));
          item.put("map", piece.getMap() != null ? piece.getMap().getMapName() : null);
          item.put("location", piece.getProperty("LocationName"));
          item.put("x", piece.getPosition().x);
          item.put("y", piece.getPosition().y);
        }
        results.add(item);
      }

      for (Map m : dirtyMaps) m.repaint();

      java.util.Map<String, Object> out = new LinkedHashMap<>();
      out.put("ok", true);
      out.put("results", results);
      return out;
    });
  }

  private java.util.Map<String, Object> spawnPiece(java.util.Map<String, Object> body) {
    String rawSlot = str(body, "slot");
    final String slotName = isBlank(rawSlot) ? str(body, "name") : rawSlot;
    if (isBlank(slotName)) {
      throw new HttpException(400, "Provide 'slot' (or 'name') matching a PieceWindow slot");
    }
    String paletteFilter = str(body, "palette");
    String actor = str(body, "actor");
    boolean snap = bool(body, "snap", true);
    boolean report = bool(body, "report", true);

    return withActorSide(actor, () -> {
      PieceSlot slot = findPieceSlotRequired(slotName, paletteFilter);
      Destination dest = resolveDestination(body, findMapRequired("Map"));
      Point pt = dest.point;
      if (snap && !dest.noSnap && !dest.isDeck && !(dest.map instanceof PlayerHand)) {
        pt = dest.map.snapTo(pt);
      }

      GameModule gm = GameModule.getGameModule();
      GamePiece proto = slot.getPiece();
      GamePiece created = PieceCloner.getInstance().clonePiece(proto);
      gm.getGameState().addPiece(created);

      Command addCmd = new AddPiece(created);
      addCmd.execute();
      Command c = addCmd;
      c = c.append(dest.map.placeOrMerge(created, pt));

      KeyStroke moveKey = dest.map.getMoveKey();
      if (moveKey != null && !dest.isDeck) {
        c = c.append(created.keyEvent(moveKey));
      }
      if (report) {
        MovementReporter mr = new MovementReporter(c);
        Command rep = mr.getReportCommand();
        if (rep != null && !rep.isNull()) {
          rep.execute();
          c = c.append(rep);
        }
      }
      gm.sendAndLog(c);
      dest.map.repaint();

      java.util.Map<String, Object> out = new LinkedHashMap<>();
      out.put("ok", true);
      out.put("slot", slot.getConfigureName());
      out.put("piece", serializePiece(created, true, false));
      return out;
    });
  }

  private java.util.Map<String, Object> deletePieces(java.util.Map<String, Object> body) {
    List<String> ids = readIdList(body, "pieceIds", "pieceId");
    if (ids.isEmpty()) {
      throw new HttpException(400, "Provide 'pieceId' or 'pieceIds'");
    }
    String actor = str(body, "actor");

    return withActorSide(actor, () -> {
      GameModule gm = GameModule.getGameModule();
      List<String> deleted = new ArrayList<>();
      Set<Map> dirtyMaps = new LinkedHashSet<>();

      for (String id : ids) {
        GamePiece p = findPieceRequired(id);
        Map oldMap = p.getMap();
        if (isHumanLockedPrivateMap(oldMap)) {
          throw new HttpException(403, "Cannot delete pieces in locked human hand '" + oldMap.getMapName() + "'");
        }
        KeyCommand delCmd = findMatchingKeyCommand(p, "Delete", null);
        if (delCmd != null && delCmd.getKeyStroke() != null) {
          Command c = p.keyEvent(delCmd.getKeyStroke());
          if (c != null && !c.isNull()) gm.sendAndLog(c);
        } else {
          Command rm = new RemovePiece(p);
          rm.execute();
          gm.sendAndLog(rm);
        }
        if (oldMap != null) dirtyMaps.add(oldMap);
        deleted.add(id);
      }
      for (Map m : dirtyMaps) m.repaint();

      java.util.Map<String, Object> out = new LinkedHashMap<>();
      out.put("ok", true);
      out.put("deleted", deleted);
      return out;
    });
  }

  private java.util.Map<String, Object> drawFromDeck(java.util.Map<String, Object> body) {
    String deckName = str(body, "deck");
    if (isBlank(deckName)) {
      throw new HttpException(400, "Provide 'deck' name (e.g. 'Cards', 'Diplomacy Deck')");
    }
    int count = integer(body, "count", 1);
    if (count < 1) {
      throw new HttpException(400, "'count' must be >= 1");
    }
    String actor = str(body, "actor");
    String viewerParam = str(body, "viewer");
    if (isBlank(viewerParam)) viewerParam = isBlank(actor) ? "public" : actor;
    ViewerContext viewer = resolveViewer(viewerParam);

    return withActorSide(actor, () -> {
      DrawPile dp = findDrawPileRequired(deckName);
      Deck deck = resolveLiveDeck(dp);
      if (deck == null) {
        throw new HttpException(404, "DrawPile '" + deckName + "' has no active Deck");
      }
      if (isHumanLockedPrivateMap(deck.getMap())) {
        throw new HttpException(403, "Cannot draw directly from locked human hand deck");
      }

      // Destination: supports toMap / map / toSide / region / x / y / toDeck
      java.util.Map<String, Object> destSpec = new LinkedHashMap<>();
      if (body.containsKey("toMap")) destSpec.put("map", body.get("toMap"));
      else if (body.containsKey("toSide")) destSpec.put("map", resolveSideName(str(body, "toSide")));
      else if (body.containsKey("map")) destSpec.put("map", body.get("map"));
      if (body.containsKey("toDeck")) destSpec.put("deck", body.get("toDeck"));
      if (body.containsKey("region")) destSpec.put("region", body.get("region"));
      if (body.containsKey("location")) destSpec.put("location", body.get("location"));
      if (body.containsKey("zone")) destSpec.put("zone", body.get("zone"));
      if (body.containsKey("x")) destSpec.put("x", body.get("x"));
      if (body.containsKey("y")) destSpec.put("y", body.get("y"));

      if (destSpec.isEmpty()) {
        throw new HttpException(400, "Provide destination ('toMap', 'toSide', 'toDeck', or 'map'+'region')");
      }
      Destination dest = resolveDestination(destSpec, deck.getMap());
      boolean faceUp = body.containsKey("faceUp") ? bool(body, "faceUp", true) : deck.isDrawFaceUp();
      boolean allowDiplomacy = bool(body, "allowDiplomacy", false);
      int autoPurgedDiplomacy = 0;
      if (!allowDiplomacy && "cards".equals(normalizeKey(dp.getConfigureName()))
          && (dest.map instanceof PlayerHand)) {
        autoPurgedDiplomacy = purgeTwoPlayerDiplomacyFromDeck(deck);
      }

      int available = deck.getPieceCount();
      int toDraw = Math.min(count, available);
      List<GamePiece> drawn = new ArrayList<>();
      if (toDraw > 0) {
        int prevDragCount = deck.getDragCount();
        try {
          deck.setDragCount(toDraw);
          PieceIterator it = deck.drawCards();
          while (it.hasMoreElements()) {
            drawn.add(it.nextPiece());
          }
        } finally {
          deck.setDragCount(prevDragCount);
        }
      }

      GameModule gm = GameModule.getGameModule();
      Command batch = new NullCommand();
      for (GamePiece p : drawn) {
        batch = batch.append(Decorator.putOldProperties(p));
        if (faceUp && !dest.isDeck) {
          ChangeTracker ct = new ChangeTracker(p);
          p.setProperty(Properties.OBSCURED_BY, null);
          Command change = ct.getChangeCommandIfChanged();
          if (change != null) batch = batch.append(change);
        }
        Point pt = dest.point;
        if (!dest.noSnap && !dest.isDeck && !(dest.map instanceof PlayerHand)) {
          pt = dest.map.snapTo(pt);
        }
        batch = batch.append(dest.map.placeOrMerge(p, pt));
        KeyStroke mk = dest.map.getMoveKey();
        if (mk != null && !dest.isDeck) {
          batch = batch.append(p.keyEvent(mk));
        }
      }

      if (!batch.isNull()) {
        gm.sendAndLog(batch);
      }
      if (deck.getMap() != null) deck.getMap().repaint();
      dest.map.repaint();

      boolean callerCanSeeDest = canViewMap(dest.map, viewer) && !dest.isDeck;
      java.util.Map<String, Object> out = new LinkedHashMap<>();
      out.put("ok", true);
      out.put("deck", dp.getConfigureName());
      out.put("drawnCount", drawn.size());
      out.put("remainingInDeck", deck.getPieceCount());
      out.put("toMap", dest.map.getMapName());
      out.put("redacted", !callerCanSeeDest);
      if (autoPurgedDiplomacy > 0) {
        out.put("autoPurgedDiplomacyCards", autoPurgedDiplomacy);
      }
      if (callerCanSeeDest) {
        List<java.util.Map<String, Object>> piecesOut = new ArrayList<>();
        for (GamePiece p : drawn) {
          piecesOut.add(serializePiece(p, true, isPrivateMap(dest.map)));
        }
        out.put("pieces", piecesOut);
      }
      return out;
    });
  }

  private java.util.Map<String, Object> shuffleDeck(java.util.Map<String, Object> body) {
    String deckName = str(body, "deck");
    if (isBlank(deckName)) {
      throw new HttpException(400, "Provide 'deck' name");
    }
    String actor = str(body, "actor");
    return withActorSide(actor, () -> {
      DrawPile dp = findDrawPileRequired(deckName);
      Deck deck = resolveLiveDeck(dp);
      if (deck == null) {
        throw new HttpException(404, "DrawPile '" + deckName + "' has no active Deck");
      }
      Command c = deck.shuffle();
      if (c != null && !c.isNull()) {
        GameModule.getGameModule().sendAndLog(c);
      }
      java.util.Map<String, Object> out = new LinkedHashMap<>();
      out.put("ok", true);
      out.put("deck", dp.getConfigureName());
      out.put("count", deck.getPieceCount());
      return out;
    });
  }

  private java.util.Map<String, Object> sendDeck(java.util.Map<String, Object> body) {
    String deckName = str(body, "deck");
    if (isBlank(deckName)) {
      throw new HttpException(400, "Provide 'deck' name (e.g. 'Discard Pile', 'Turn 3')");
    }
    String toDeckName = str(body, "toDeck");
    String actor = str(body, "actor");
    boolean force = bool(body, "force", false);

    return withActorSide(actor, () -> {
      DrawPile dp = findDrawPileRequired(deckName);
      Deck deck = resolveLiveDeck(dp);
      if (deck == null) {
        throw new HttpException(404, "DrawPile '" + deckName + "' has no active Deck");
      }
      if (isHumanLockedPrivateMap(deck.getMap())) {
        throw new HttpException(403, "Cannot send pieces out of locked human hand deck");
      }
      String srcNorm = normalizeKey(dp.getConfigureName());
      String effectiveTarget = isBlank(toDeckName) ? deck.getReshuffleTarget() : toDeckName;
      String dstNorm = normalizeKey(effectiveTarget);
      boolean isTwoPlayerDiploDeck = "add turn after sl".equals(srcNorm)
          || "diplomacy deck".equals(srcNorm)
          || "diplomacy discard pile".equals(srcNorm);
      if (!force && isTwoPlayerDiploDeck && "cards".equals(dstNorm)) {
        throw new HttpException(400,
          "Refusing to send 2-player Diplomacy deck '" + dp.getConfigureName()
          + "' into main 'Cards' deck (contains (D) cards unused in 6-player games; pass force=true to override).");
      }
      int beforeCount = deck.getPieceCount();
      GameModule gm = GameModule.getGameModule();

      if (isBlank(toDeckName)) {
        if (isBlank(deck.getReshuffleTarget())) {
          throw new HttpException(400,
            "Deck '" + dp.getConfigureName() + "' has no default reshuffleTarget; provide 'toDeck'");
        }
        Command c = deck.sendToDeck();
        if (c != null && !c.isNull()) {
          gm.sendAndLog(c);
        }
        repaintAllMaps();
        java.util.Map<String, Object> out = new LinkedHashMap<>();
        out.put("ok", true);
        out.put("deck", dp.getConfigureName());
        out.put("targetDeck", deck.getReshuffleTarget());
        out.put("movedCount", beforeCount - deck.getPieceCount());
        out.put("remainingCount", deck.getPieceCount());
        return out;
      } else {
        DrawPile targetDp = findDrawPileRequired(toDeckName);
        Deck targetDeck = resolveLiveDeck(targetDp);
        if (targetDeck == null || targetDeck.getMap() == null) {
          throw new HttpException(404, "Target deck '" + toDeckName + "' has no active Deck");
        }
        List<GamePiece> toMove = new ArrayList<>();
        for (int i = 0; i < deck.getPieceCount(); i++) {
          toMove.add(deck.getPieceAt(i));
        }
        Command batch = new NullCommand();
        for (GamePiece p : toMove) {
          batch = batch.append(Decorator.putOldProperties(p));
          batch = batch.append(targetDeck.getMap().placeOrMerge(p, targetDeck.getPosition()));
        }
        if (!batch.isNull()) {
          gm.sendAndLog(batch);
        }
        repaintAllMaps();
        java.util.Map<String, Object> out = new LinkedHashMap<>();
        out.put("ok", true);
        out.put("deck", dp.getConfigureName());
        out.put("targetDeck", targetDp.getConfigureName());
        out.put("movedCount", toMove.size());
        out.put("remainingCount", deck.getPieceCount());
        out.put("targetCount", targetDeck.getPieceCount());
        return out;
      }
    });
  }

  private int extractCardNumber(GamePiece p) {
    GamePiece innermost = Decorator.getInnermost(p);
    if (innermost instanceof BasicPiece) {
      Set<String> imgNames = new LinkedHashSet<>();
      ((BasicPiece) innermost).addLocalImageNames(imgNames);
      for (String img : imgNames) {
        if (img == null) continue;
        Matcher m = CARD_SVG_NUM_PATTERN.matcher(img);
        if (m.find()) {
          try {
            return Integer.parseInt(m.group(1));
          } catch (NumberFormatException ignored) {}
        }
      }
    }
    return -1;
  }

  private boolean isTwoPlayerDiplomacyCard(GamePiece p) {
    int num = extractCardNumber(p);
    if (num >= 200) return true;
    String nm = safeName(p, true);
    if (nm != null && nm.trim().endsWith("(D)")) return true;
    GamePiece innermost = Decorator.getInnermost(p);
    if (innermost != null && innermost.getName() != null && innermost.getName().trim().endsWith("(D)")) {
      return true;
    }
    return false;
  }

  private boolean isMandatoryEventCard(GamePiece p) {
    for (java.util.Map<String, Object> cmd : extractKeyCommands(p)) {
      String nm = String.valueOf(cmd.getOrDefault("name", "")).toLowerCase(Locale.ROOT);
      if (nm.contains("mandatory")) return true;
    }
    int num = extractCardNumber(p);
    // All 500th Anniversary Mandatory Event card numbers (8..23, 113..114)
    return (num >= 8 && num <= 23) || num == 113 || num == 114;
  }

  private int purgeTwoPlayerDiplomacyFromDeck(Deck cardsDeck) {
    if (cardsDeck == null) return 0;
    List<GamePiece> stray = new ArrayList<>();
    for (int i = 0; i < cardsDeck.getPieceCount(); i++) {
      GamePiece p = cardsDeck.getPieceAt(i);
      if (isTwoPlayerDiplomacyCard(p)) {
        stray.add(p);
      }
    }
    if (stray.isEmpty()) return 0;
    DrawPile diploDp = DrawPile.findDrawPile("Diplomacy Deck");
    Deck diploDeck = resolveLiveDeck(diploDp);
    if (diploDeck == null || diploDeck.getMap() == null) {
      return 0;
    }
    GameModule gm = GameModule.getGameModule();
    Command batch = new NullCommand();
    for (GamePiece p : stray) {
      batch = batch.append(Decorator.putOldProperties(p));
      batch = batch.append(diploDeck.getMap().placeOrMerge(p, diploDeck.getPosition()));
    }
    if (!batch.isNull()) {
      gm.sendAndLog(batch);
    }
    Command shuf = cardsDeck.shuffle();
    if (shuf != null && !shuf.isNull()) {
      gm.sendAndLog(shuf);
    }
    repaintAllMaps();
    return stray.size();
  }

  private java.util.Map<String, Object> purgeDiplomacyCards(java.util.Map<String, Object> body) {
    String deckName = str(body, "deck");
    if (isBlank(deckName)) deckName = "Cards";
    String actor = str(body, "actor");
    final String finalDeckName = deckName;

    return withActorSide(actor, () -> {
      DrawPile dp = findDrawPileRequired(finalDeckName);
      Deck deck = resolveLiveDeck(dp);
      if (deck == null) {
        throw new HttpException(404, "DrawPile '" + finalDeckName + "' has no active Deck");
      }
      int purged = purgeTwoPlayerDiplomacyFromDeck(deck);
      DrawPile diploDp = DrawPile.findDrawPile("Diplomacy Deck");
      Deck diploDeck = resolveLiveDeck(diploDp);
      if (purged > 0) {
        Chatter ch = GameModule.getGameModule().getChatter();
        if (ch != null) {
          ch.send("* Purged " + purged + " stray 2-player (D) card(s) from " + dp.getConfigureName()
              + " back to Diplomacy Deck and reshuffled.");
        }
      }
      java.util.Map<String, Object> out = new LinkedHashMap<>();
      out.put("ok", true);
      out.put("deck", dp.getConfigureName());
      out.put("purgedCount", purged);
      out.put("remainingCount", deck.getPieceCount());
      if (diploDeck != null) {
        out.put("diplomacyDeckCount", diploDeck.getPieceCount());
      }
      return out;
    });
  }

  private java.util.Map<String, Object> transferRandomHandCards(java.util.Map<String, Object> body) {
    String rawFrom = str(body, "fromSide");
    if (isBlank(rawFrom)) rawFrom = str(body, "from");
    if (isBlank(rawFrom)) {
      throw new HttpException(400, "Provide 'fromSide' (source major power)");
    }
    String fromSide = resolveSideName(rawFrom);
    if (fromSide == null) {
      throw new HttpException(400, "Unknown fromSide '" + rawFrom + "'");
    }
    String rawToSide = str(body, "toSide");
    String rawToDeck = str(body, "toDeck");
    if (isBlank(rawToSide) && isBlank(rawToDeck)) {
      throw new HttpException(400, "Provide 'toSide' or 'toDeck' (e.g. 'Discard Pile')");
    }
    String toSide = isBlank(rawToSide) ? null : resolveSideName(rawToSide);
    if (!isBlank(rawToSide) && toSide == null) {
      throw new HttpException(400, "Unknown toSide '" + rawToSide + "'");
    }
    int count = Math.max(1, integer(body, "count", 1));
    boolean excludeHome = bool(body, "excludeHome", true);
    boolean excludeMandatory = bool(body, "excludeMandatory", false);
    String actor = str(body, "actor");
    if (isBlank(actor)) actor = "GM";

    return withActorSide(actor, () -> {
      PlayerHand fromHand = findPlayerHand(fromSide);
      if (fromHand == null) {
        throw new HttpException(404, "No PlayerHand map found for '" + fromSide + "'");
      }
      if (isHumanLockedPrivateMap(fromHand)) {
        throw new HttpException(403, "Cannot transfer random cards from locked human hand '" + fromSide + "'");
      }

      java.util.Map<String, Object> destSpec = new LinkedHashMap<>();
      boolean toPublicDeck = false;
      if (toSide != null) {
        destSpec.put("map", toSide);
      } else {
        destSpec.put("deck", rawToDeck);
        toPublicDeck = true;
      }
      Destination dest = resolveDestination(destSpec, fromHand);

      List<GamePiece> candidates = new ArrayList<>();
      for (GamePiece p : collectHandPieces(fromHand)) {
        java.util.Map<String, Object> props = extractPieceProperties(p, true);
        if (excludeHome && "1".equals(String.valueOf(props.get("Home")))) continue;
        if (excludeMandatory && isMandatoryEventCard(p)) continue;
        candidates.add(p);
      }

      int toMoveCount = Math.min(count, candidates.size());
      List<GamePiece> picked = new ArrayList<>();
      List<GamePiece> pool = new ArrayList<>(candidates);
      for (int i = 0; i < toMoveCount; i++) {
        int idx = secureRandom.nextInt(pool.size());
        picked.add(pool.remove(idx));
      }

      GameModule gm = GameModule.getGameModule();
      Command batch = new NullCommand();
      List<java.util.Map<String, Object>> publicReveals = new ArrayList<>();
      for (GamePiece p : picked) {
        batch = batch.append(Decorator.putOldProperties(p));
        if (toPublicDeck) {
          ChangeTracker ct = new ChangeTracker(p);
          p.setProperty(Properties.OBSCURED_BY, null);
          Command ch = ct.getChangeCommandIfChanged();
          if (ch != null) batch = batch.append(ch);
          java.util.Map<String, Object> props = extractPieceProperties(p, true);
          java.util.Map<String, Object> rev = new LinkedHashMap<>();
          rev.put("id", p.getId());
          rev.put("name", safeName(p, true));
          rev.put("cp", props.get("CP"));
          publicReveals.add(rev);
        }
        Point pt = dest.point;
        if (!dest.noSnap && !dest.isDeck && !(dest.map instanceof PlayerHand)) {
          pt = dest.map.snapTo(pt);
        }
        batch = batch.append(dest.map.placeOrMerge(p, pt));
        KeyStroke mk = dest.map.getMoveKey();
        if (mk != null && !dest.isDeck) {
          batch = batch.append(p.keyEvent(mk));
        }
      }
      if (!batch.isNull()) {
        gm.sendAndLog(batch);
      }
      fromHand.repaint();
      dest.map.repaint();

      Chatter chatter = gm.getChatter();
      if (chatter != null && !picked.isEmpty()) {
        if (toSide != null) {
          chatter.send("* " + fromSide + " transfers " + picked.size() + " random card(s) to " + toSide + ".");
        } else {
          List<String> labels = new ArrayList<>();
          for (java.util.Map<String, Object> rev : publicReveals) {
            labels.add(rev.get("name") + (rev.get("cp") != null ? " (" + rev.get("cp") + " CP)" : ""));
          }
          chatter.send("* " + fromSide + " randomly discards " + String.join(", ", labels)
              + " to " + rawToDeck + ".");
        }
      }

      java.util.Map<String, Object> out = new LinkedHashMap<>();
      out.put("ok", true);
      out.put("fromSide", fromSide);
      if (toSide != null) out.put("toSide", toSide);
      if (rawToDeck != null) out.put("toDeck", rawToDeck);
      out.put("eligiblePoolCount", candidates.size());
      out.put("transferredCount", picked.size());
      out.put("fromRemainingCount", collectHandPieces(fromHand).size());
      out.put("redacted", !toPublicDeck);
      if (toPublicDeck) {
        out.put("cards", publicReveals);
      }
      return out;
    });
  }

  /**
   * Fog-of-war-safe server-side Response/Combat card gate for `msg.py react`.
   * Inspects ONLY non-locked AI hands internally and returns ONLY side names that hold at least
   * one trigger-matching card — never card names, IDs, or counts, and NEVER inspects the human hand.
   */
  private java.util.Map<String, Object> checkReactionEligibility(java.util.Map<String, Object> body) {
    String trigger = normalizeKey(str(body, "trigger"));
    if (isBlank(trigger)) {
      throw new HttpException(400, "Provide 'trigger' (move, charles_transfer, piracy, naval_move, "
          + "naval_intercept, naval_avoid, naval_combat, naval_combat_post, assault, assault_post, "
          + "field_battle_step1, field_battle_combat, field_battle_post, event, papal_bull_cranmer, "
          + "debate_german, halleys_comet)");
    }
    String actorSide = resolveSideName(str(body, "actor"));
    boolean hasLeader = bool(body, "hasLeader", false);
    boolean isMandatory = bool(body, "isMandatory", false);
    boolean isNonPapalHome = bool(body, "isNonPapalHome", false);
    boolean includeAttacker = bool(body, "includeAttacker", false);
    boolean includeHalleys = bool(body, "includeHalleys", false);

    Set<String> combatSides = new LinkedHashSet<>();
    for (String s : readIdList(body, "combatSides", "combatSide")) {
      String r = resolveSideName(s);
      if (r != null) combatSides.add(r);
    }
    Set<String> onlySides = new LinkedHashSet<>();
    for (String s : readIdList(body, "sides", "side")) {
      String r = resolveSideName(s);
      if (r != null) onlySides.add(r);
    }

    String seated = getSeatedSide();
    List<String> eligibleSides = new ArrayList<>();
    boolean humanSkipped = false;

    for (Map m : getAllMaps()) {
      if (!(m instanceof PlayerHand)) continue;
      String handSide = resolveSideName(m.getMapName());
      if (handSide == null) {
        List<String> owners = getPrivateMapOwners(m);
        if (!owners.isEmpty()) handSide = resolveSideName(owners.get(0));
      }
      if (handSide == null) continue;
      if (isHumanLockedPrivateMap(m) || (lockHumanHand && seated != null && seated.equalsIgnoreCase(handSide))) {
        humanSkipped = true;
        continue;
      }
      if (!onlySides.isEmpty() && !containsIgnoreCase(onlySides, handSide)) continue;

      boolean isActor = (actorSide != null && actorSide.equalsIgnoreCase(handSide));
      boolean inCombat = combatSides.isEmpty() || containsIgnoreCase(combatSides, handSide);

      boolean matched = false;
      for (GamePiece p : collectHandPieces(m)) {
        if (pieceMatchesReactionTrigger(p, handSide, trigger, isActor, hasLeader,
            isMandatory, isNonPapalHome, includeAttacker, inCombat, includeHalleys)) {
          matched = true;
          break;
        }
      }
      if (matched) {
        eligibleSides.add(handSide);
      }
    }

    java.util.Map<String, Object> out = new LinkedHashMap<>();
    out.put("ok", true);
    out.put("trigger", trigger);
    out.put("eligibleSides", eligibleSides);
    out.put("humanSkipped", humanSkipped);
    return out;
  }

  private boolean pieceMatchesReactionTrigger(
      GamePiece p, String side, String trigger, boolean isActor, boolean hasLeader,
      boolean isMandatory, boolean isNonPapalHome, boolean includeAttacker,
      boolean inCombat, boolean includeHalleys) {
    int num = extractCardNumber(p);
    String normTitle = normalizeKey(safeName(p, true));

    boolean isJanissaries = (num == 1) || "janissaries".equals(normTitle);
    boolean isHereIStand = (num == 7) || "here i stand".equals(normTitle);
    boolean isArquebusiers = (num == 24) || "arquebusiers".equals(normTitle);
    boolean isFieldArt = (num == 25) || "field artillery".equals(normTitle);
    boolean isMercBribed = (num == 26) || "mercenaries bribed".equals(normTitle);
    boolean isMercRestless = (num == 27) || "mercenaries grow restless".equals(normTitle);
    boolean isSiegeMining = (num == 28) || "siege mining".equals(normTitle);
    boolean isSurprise = (num == 29) || "surprise attack".equals(normTitle);
    boolean isTercios = (num == 30) || "tercios".equals(normTitle);
    boolean isFoulWeather = (num == 31) || "foul weather".equals(normTitle);
    boolean isGout = (num == 32) || "gout".equals(normTitle);
    boolean isLandsknechts = (num == 33) || "landsknechts".equals(normTitle);
    boolean isProfRowers = (num == 34) || "professional rowers".equals(normTitle);
    boolean isSiegeArt = (num == 35) || "siege artillery".equals(normTitle);
    boolean isSwissMercs = (num == 36) || "swiss mercenaries".equals(normTitle);
    boolean isWartburg = (num == 37) || "the wartburg".equals(normTitle);
    boolean isHalleys = (num == 38) || "halley's comet".equals(normTitle) || "halleys comet".equals(normTitle);
    boolean isCromwell = (num == 115) || "thomas cromwell".equals(normTitle);

    if (includeHalleys && !isActor && isHalleys) return true;

    switch (trigger) {
      case "move":
        if (isActor) return false;
        if (isFoulWeather) return true;
        if (hasLeader && isGout) return true;
        if (isLandsknechts || isSwissMercs) return true;
        return false;
      case "charles_transfer":
        return !isActor && isGout;
      case "piracy":
      case "naval_move":
      case "naval_transport":
        return !isActor && isFoulWeather;
      case "naval_intercept":
      case "naval_avoid":
        return isProfRowers;
      case "naval_combat":
        return inCombat && isArquebusiers;
      case "naval_combat_post":
        if (isProfRowers) return true;
        if (inCombat && "Ottoman".equalsIgnoreCase(side) && isJanissaries) return true;
        return false;
      case "assault":
        if (isActor) {
          return includeAttacker && (isSiegeMining || isLandsknechts || isSwissMercs);
        }
        if (isFoulWeather || isLandsknechts || isSwissMercs) return true;
        if (hasLeader && isGout) return true;
        if (inCombat && isMercRestless) return true;
        return false;
      case "assault_post":
        return isSiegeArt;
      case "field_battle_step1":
        return isLandsknechts || isSwissMercs;
      case "field_battle_combat":
        if (!inCombat) return false;
        if (isActor && !includeAttacker) return false;
        return isArquebusiers || isFieldArt || isMercBribed || isSurprise || isTercios;
      case "field_battle_post":
        return inCombat && "Ottoman".equalsIgnoreCase(side) && isJanissaries;
      case "event":
        if (isActor || isMandatory || isNonPapalHome) return false;
        return "Protestant".equalsIgnoreCase(side) && isWartburg;
      case "papal_bull_cranmer":
        if (isActor) return false;
        if ("Protestant".equalsIgnoreCase(side) && isWartburg) return true;
        if ("England".equalsIgnoreCase(side) && isCromwell) return true;
        return false;
      case "debate_german":
        return "Protestant".equalsIgnoreCase(side) && isHereIStand;
      case "halleys_comet":
        return !isActor && isHalleys;
      default:
        throw new HttpException(400, "Unknown reaction trigger '" + trigger + "'");
    }
  }

  private java.util.Map<String, Object> undoAction(java.util.Map<String, Object> body) {
    int count = Math.max(1, Math.min(integer(body, "count", 1), 20));
    Logger logger = GameModule.getGameModule().getLogger();
    if (!(logger instanceof BasicLogger)) {
      throw new HttpException(500, "Module logger is not a BasicLogger; undo unavailable");
    }
    BasicLogger bl = (BasicLogger) logger;
    int undone = 0;
    boolean canMore = false;
    try {
      Field uaField = BasicLogger.class.getDeclaredField("undoAction");
      uaField.setAccessible(true);
      Action ua = (Action) uaField.get(bl);
      Method undoMethod = BasicLogger.class.getDeclaredMethod("undo");
      undoMethod.setAccessible(true);
      for (int i = 0; i < count; i++) {
        if (ua != null && !ua.isEnabled()) break;
        undoMethod.invoke(bl);
        undone++;
      }
      canMore = ua != null && ua.isEnabled();
    } catch (Exception e) {
      throw new RuntimeException("Undo failed: " + e.getMessage(), e);
    }
    repaintAllMaps();
    java.util.Map<String, Object> out = new LinkedHashMap<>();
    out.put("ok", true);
    out.put("undoneCount", undone);
    out.put("canUndoMore", canMore);
    return out;
  }

  private java.util.Map<String, Object> rollDice(java.util.Map<String, Object> body) {
    String buttonName = str(body, "button");
    Integer count = body.containsKey("count") ? integer(body, "count", 1) : null;
    String label = str(body, "label");
    String actor = str(body, "actor");

    return withActorSide(actor, () -> {
      GameModule gm = GameModule.getGameModule();
      if (!isBlank(label)) {
        String prefix = !isBlank(actor) ? "[" + actor + "] " : "";
        gm.getChatter().send("* " + prefix + label);
      }

      List<String> buttonsClicked = new ArrayList<>();
      if (!isBlank(buttonName)) {
        DiceButton db = findDiceButtonRequired(buttonName);
        if ("true".equalsIgnoreCase(db.getAttributeValueString("prompt"))) {
          throw new HttpException(400,
            "Dice button '" + buttonName + "' opens a modal prompt dialog. Pass {\"count\": N} instead.");
        }
        db.getLaunchButton().doClick();
        buttonsClicked.add(db.getConfigureName());
      } else {
        int remaining = count == null ? 1 : count;
        if (remaining < 1 || remaining > 50) {
          throw new HttpException(400, "'count' must be between 1 and 50");
        }
        // Build map of non-prompt d6 buttons by nDice (e.g. 1..7)
        java.util.Map<Integer, DiceButton> byCount = new LinkedHashMap<>();
        int maxBtn = 0;
        for (DiceButton db : gm.getAllDescendantComponentsOf(DiceButton.class)) {
          if ("true".equalsIgnoreCase(db.getAttributeValueString("prompt"))) continue;
          try {
            int n = Integer.parseInt(db.getAttributeValueString("nDice"));
            int sides = Integer.parseInt(db.getAttributeValueString("nSides"));
            if (sides == 6 && n > 0) {
              byCount.put(n, db);
              if (n > maxBtn) maxBtn = n;
            }
          } catch (Exception ignored) {}
        }
        if (maxBtn == 0) {
          throw new HttpException(404, "No non-prompt d6 DiceButtons found in module");
        }
        while (remaining > 0) {
          int chunk = Math.min(remaining, maxBtn);
          while (chunk > 0 && !byCount.containsKey(chunk)) chunk--;
          if (chunk <= 0) {
            throw new HttpException(400, "Cannot decompose " + remaining + " dice using available DiceButtons");
          }
          DiceButton db = byCount.get(chunk);
          db.getLaunchButton().doClick();
          buttonsClicked.add(db.getConfigureName());
          remaining -= chunk;
        }
      }

      java.util.Map<String, Object> out = new LinkedHashMap<>();
      out.put("ok", true);
      out.put("buttonsTriggered", buttonsClicked);
      return out;
    });
  }

  private java.util.Map<String, Object> triggerButton(java.util.Map<String, Object> body) {
    String name = str(body, "name");
    if (isBlank(name)) {
      throw new HttpException(400, "Provide 'name' of GlobalKeyCommand or MultiActionButton");
    }
    String mapFilter = str(body, "map");
    String actor = str(body, "actor");

    return withActorSide(actor, () -> {
      GameModule gm = GameModule.getGameModule();
      String targetNorm = normalizeKey(name);
      String mapNorm = isBlank(mapFilter) ? null : normalizeKey(mapFilter);

      // First try GlobalKeyCommand / MassKeyCommand
      for (MassKeyCommand mkc : gm.getAllDescendantComponentsOf(MassKeyCommand.class)) {
        String scope = findOwningMapName(mkc);
        if (mapNorm != null && !normalizeKey(scope).equals(mapNorm)) continue;
        if (matchesButton(mkc.getConfigureName(), mkc.getAttributeValueString("description"),
            mkc.getAttributeValueString("buttonText"), targetNorm)) {
          mkc.apply();
          repaintAllMaps();
          java.util.Map<String, Object> out = new LinkedHashMap<>();
          out.put("ok", true);
          out.put("type", mkc.getClass().getSimpleName());
          out.put("name", mkc.getConfigureName());
          out.put("scope", scope);
          return out;
        }
      }

      // Next try MultiActionButton
      for (MultiActionButton mab : gm.getAllDescendantComponentsOf(MultiActionButton.class)) {
        String scope = findOwningMapName(mab);
        if (mapNorm != null && !normalizeKey(scope).equals(mapNorm)) continue;
        if (matchesButton(mab.getConfigureName(), mab.getAttributeValueString("description"),
            mab.getAttributeValueString("text"), targetNorm)) {
          mab.launch();
          repaintAllMaps();
          java.util.Map<String, Object> out = new LinkedHashMap<>();
          out.put("ok", true);
          out.put("type", "MultiActionButton");
          out.put("name", mab.getConfigureName());
          out.put("scope", scope);
          return out;
        }
      }

      throw new HttpException(404,
        "No GlobalKeyCommand or MultiActionButton matching '" + name + "'" +
        (mapFilter != null ? " in scope '" + mapFilter + "'" : ""));
    });
  }

  private java.util.Map<String, Object> handleTurn(java.util.Map<String, Object> body) {
    String rawAction = str(body, "action");
    final String action = isBlank(rawAction) ? "next" : rawAction;
    String state = str(body, "state");
    String actor = str(body, "actor");

    return withActorSide(actor, () -> {
      TurnTracker tt = findTurnTracker();
      if (tt == null) {
        throw new HttpException(404, "No TurnTracker found in module");
      }
      String before = tt.getState();
      String lower = action.toLowerCase(Locale.ROOT);
      if ("next".equals(lower)) {
        invokeProtected(tt, "next");
      } else if ("prev".equals(lower) || "previous".equals(lower)) {
        invokeProtected(tt, "prev");
      } else if ("set".equals(lower)) {
        if (isBlank(state)) throw new HttpException(400, "Provide 'state' when action='set'");
        tt.setState(state);
        Command c = tt.getRestoreCommand();
        if (c != null && !c.isNull()) GameModule.getGameModule().sendAndLog(c);
      } else {
        throw new HttpException(400, "Unknown turn action '" + action + "'. Use 'next', 'prev', or 'set'.");
      }
      java.util.Map<String, Object> out = new LinkedHashMap<>();
      out.put("ok", true);
      out.put("before", before);
      out.put("turn", readTurnInfo());
      return out;
    });
  }

  private java.util.Map<String, Object> setGlobalProperty(java.util.Map<String, Object> body) {
    String name = str(body, "name");
    if (isBlank(name)) {
      throw new HttpException(400, "Provide 'name' of GlobalProperty");
    }
    if (!body.containsKey("value")) {
      throw new HttpException(400, "Provide 'value'");
    }
    String newVal = body.get("value") == null ? "" : String.valueOf(body.get("value"));
    String actor = str(body, "actor");

    return withActorSide(actor, () -> {
      GameModule gm = GameModule.getGameModule();
      MutableProperty mp = gm.getMutableProperty(name);
      if (mp == null) {
        // Case-insensitive search
        for (GlobalProperty gp : gm.getAllDescendantComponentsOf(GlobalProperty.class)) {
          if (gp.getConfigureName() != null && gp.getConfigureName().equalsIgnoreCase(name)) {
            mp = gp;
            break;
          }
        }
      }
      if (mp == null) {
        throw new HttpException(404, "No MutableProperty/GlobalProperty named '" + name + "'");
      }
      String oldVal = mp.getPropertyValue();
      Command c = mp.setPropertyValue(newVal);
      if (c != null && !c.isNull()) {
        gm.sendAndLog(c);
      }
      java.util.Map<String, Object> out = new LinkedHashMap<>();
      out.put("ok", true);
      out.put("name", name);
      out.put("oldValue", oldVal);
      out.put("newValue", mp.getPropertyValue());
      return out;
    });
  }

  private java.util.Map<String, Object> postChat(java.util.Map<String, Object> body) {
    String message = str(body, "message");
    if (isBlank(message)) {
      throw new HttpException(400, "Provide 'message'");
    }
    String actor = str(body, "actor");
    boolean raw = bool(body, "raw", false);
    String formatted = raw ? message : (isBlank(actor) ? "* " + message : "<" + actor + "> - " + message);

    GameModule gm = GameModule.getGameModule();
    Chatter chatter = gm.getChatter();
    if (chatter == null) {
      throw new HttpException(500, "Chatter component unavailable");
    }
    chatter.send(formatted);

    java.util.Map<String, Object> out = new LinkedHashMap<>();
    out.put("ok", true);
    out.put("sent", formatted);
    return out;
  }

  private java.util.Map<String, Object> saveGame(java.util.Map<String, Object> body) throws Exception {
    String path = str(body, "path");
    if (isBlank(path)) {
      throw new HttpException(400, "Provide 'path' for the .vsav file");
    }
    File f = new File(path);
    File parent = f.getParentFile();
    if (parent != null && !parent.exists()) {
      parent.mkdirs();
    }
    GameModule gm = GameModule.getGameModule();
    Object prevPrompt = gm.getPrefs().getValue("promptLogComment");
    try {
      gm.getPrefs().setValue("promptLogComment", Boolean.FALSE);
      gm.getGameState().saveGame(f);
    } finally {
      if (prevPrompt != null) {
        gm.getPrefs().setValue("promptLogComment", prevPrompt);
      }
    }
    java.util.Map<String, Object> out = new LinkedHashMap<>();
    out.put("ok", true);
    out.put("path", f.getAbsolutePath());
    out.put("bytes", f.length());
    return out;
  }

  @SuppressWarnings("unchecked")
  private java.util.Map<String, Object> loadGame(java.util.Map<String, Object> body) throws Exception {
    String path = str(body, "path");
    if (isBlank(path)) {
      throw new HttpException(400, "Provide 'path' to a .vsav/.vlog file");
    }
    File f = new File(path);
    if (!f.isFile()) {
      throw new HttpException(404, "Save file not found: " + f.getAbsolutePath());
    }
    String rawSide = str(body, "side");
    String requestedSide = null;
    if (!isBlank(rawSide) && !"observer".equalsIgnoreCase(rawSide.trim()) &&
        !"<observer>".equalsIgnoreCase(rawSide.trim())) {
      requestedSide = resolveSideName(rawSide);
      if (requestedSide == null) {
        throw new HttpException(400, "Unknown side '" + rawSide + "'. Expected 'Observer' or one of " + getAllSides());
      }
    }

    // Dismiss any modal welcome wizard dialog if currently showing
    for (java.awt.Window w : java.awt.Window.getWindows()) {
      if (w instanceof javax.swing.JDialog && w.isShowing()) {
        w.setVisible(false);
        w.dispose();
      }
    }

    GameModule gm = GameModule.getGameModule();
    GameState gs = gm.getGameState();
    PlayerRoster roster = gm.getPlayerRoster();

    // Prevent GameState.setup(true) from blocking the EDT with modal setup wizard dialogs
    List<?> savedSteps = null;
    List<?> stepsList = null;
    try {
      Field sf = GameState.class.getDeclaredField("setupSteps");
      sf.setAccessible(true);
      stepsList = (List<?>) sf.get(gs);
      if (stepsList != null && !stepsList.isEmpty()) {
        savedSteps = new ArrayList<>(stepsList);
        stepsList.clear();
      }
    } catch (Exception ignored) {
      stepsList = null;
      savedSteps = null;
    }

    try {
      gs.loadGameInForeground(f);
    } finally {
      if (stepsList != null && savedSteps != null) {
        ((List) stepsList).addAll(savedSteps);
      }
    }

    if (roster != null && requestedSide != null) {
      try {
        String oldSide = PlayerRoster.getMySide();
        Field pf = PlayerRoster.class.getDeclaredField("players");
        pf.setAccessible(true);
        List<PlayerRoster.PlayerInfo> players = (List<PlayerRoster.PlayerInfo>) pf.get(roster);
        String uid = GameModule.getActiveUserId();
        String uname = VASSAL.build.module.GlobalOptions.getInstance().getPlayerId();
        players.removeIf(pi -> uid != null && uid.equals(pi.playerId));
        players.add(new PlayerRoster.PlayerInfo(uid, uname, requestedSide));
        Method fire = PlayerRoster.class.getDeclaredMethod("fireSideChange", String.class, String.class);
        fire.setAccessible(true);
        fire.invoke(roster, oldSide, requestedSide);
      } catch (Exception ignored) {}
    }

    rebindDrawPilesToLiveDecks();
    patchModuleMapQuirks();
    repaintAllMaps();

    java.util.Map<String, Object> out = new LinkedHashMap<>();
    out.put("ok", true);
    out.put("path", f.getAbsolutePath());
    out.put("gameStarted", gm.getGameState().isGameStarted());
    out.put("seatedSide", getSeatedSide());
    out.put("turn", readTurnInfo());
    return out;
  }

  @SuppressWarnings("unchecked")
  private java.util.Map<String, Object> executeBatch(java.util.Map<String, Object> body) throws Exception {
    Object rawActions = body.get("actions");
    if (!(rawActions instanceof List<?>)) {
      throw new HttpException(400, "Provide 'actions' array");
    }
    String defaultActor = str(body, "actor");
    List<?> actions = (List<?>) rawActions;
    long beforeSeq = logMonitor.latestSeq();

    List<java.util.Map<String, Object>> results = runOnEdt(() -> {
      List<java.util.Map<String, Object>> stepResults = new ArrayList<>();
      for (int i = 0; i < actions.size(); i++) {
        Object item = actions.get(i);
        if (!(item instanceof java.util.Map<?, ?>)) {
          throw new HttpException(400, "Batch action at index " + i + " must be a JSON object");
        }
        java.util.Map<String, Object> step = new LinkedHashMap<>((java.util.Map<String, Object>) item);
        if (!step.containsKey("actor") && !isBlank(defaultActor)) {
          step.put("actor", defaultActor);
        }
        String op = str(step, "op");
        if (isBlank(op)) op = str(step, "action");
        if (isBlank(op)) {
          throw new HttpException(400, "Batch action at index " + i + " missing 'op'");
        }
        java.util.Map<String, Object> r;
        switch (op.toLowerCase(Locale.ROOT)) {
          case "move": r = movePieces(step); break;
          case "command": r = triggerPieceCommand(step); break;
          case "spawn": r = spawnPiece(step); break;
          case "delete": r = deletePieces(step); break;
          case "draw": r = drawFromDeck(step); break;
          case "shuffle": r = shuffleDeck(step); break;
          case "senddeck":
          case "send_deck": r = sendDeck(step); break;
          case "purgediplomacy":
          case "purge_diplomacy": r = purgeDiplomacyCards(step); break;
          case "transferrandom":
          case "transfer_random": r = transferRandomHandCards(step); break;
          case "undo": r = undoAction(step); break;
          case "dice":
          case "roll": r = rollDice(step); break;
          case "button": r = triggerButton(step); break;
          case "turn": r = handleTurn(step); break;
          case "property": r = setGlobalProperty(step); break;
          case "chat": r = postChat(step); break;
          default:
            throw new HttpException(400, "Unknown batch op '" + op + "' at index " + i);
        }
        stepResults.add(r);
      }
      return stepResults;
    });

    flushEdt();
    java.util.Map<String, Object> out = new LinkedHashMap<>();
    out.put("ok", true);
    out.put("results", results);
    out.put("newLogLines", logMonitor.getTextsSince(beforeSeq));
    out.put("logSeq", logMonitor.latestSeq());
    return out;
  }

  // ==================== Serialization & Inspection Helpers ====================

  private java.util.Map<String, Object> serializeMap(
      Map map, ViewerContext viewer, String locationFilter, String zoneFilter,
      String searchFilter, boolean includeCommands) {
    Set<String> normLocs = null;
    if (!isBlank(locationFilter)) {
      normLocs = new LinkedHashSet<>();
      for (String part : locationFilter.split(",")) {
        String nk = normalizeKey(part);
        if (!nk.isEmpty()) normLocs.add(nk);
      }
      if (normLocs.isEmpty()) normLocs = null;
    }
    String normZone = isBlank(zoneFilter) ? null : normalizeKey(zoneFilter);
    String normSearch = isBlank(searchFilter) ? null : normalizeKey(searchFilter);

    boolean unmask = isPrivateMap(map) || viewer.omni;
    List<GamePiece> pieces = collectFlatPieces(map, false);
    List<java.util.Map<String, Object>> piecesOut = new ArrayList<>();
    java.util.Map<String, List<java.util.Map<String, Object>>> byLocation = new LinkedHashMap<>();

    for (GamePiece p : pieces) {
      String loc = strProp(p, "LocationName");
      String zn = strProp(p, "CurrentZone");
      String nm = safeName(p, unmask);

      if (normLocs != null && (loc == null || !normLocs.contains(normalizeKey(loc)))) continue;
      if (normZone != null && (zn == null || !normalizeKey(zn).equals(normZone))) continue;
      if (normSearch != null) {
        String hay = normalizeKey(nm + " " + (loc != null ? loc : "") + " " + (zn != null ? zn : ""));
        if (!hay.contains(normSearch)) continue;
      }

      java.util.Map<String, Object> pm = serializePiece(p, includeCommands, unmask);
      piecesOut.add(pm);
      String bucket = (loc != null && !loc.isEmpty()) ? loc : ((zn != null && !zn.isEmpty()) ? zn : "(unlocated)");
      byLocation.computeIfAbsent(bucket, k -> new ArrayList<>()).add(pm);
    }

    java.util.Map<String, Object> out = new LinkedHashMap<>();
    out.put("pieceCount", piecesOut.size());
    if ("Map".equals(map.getMapName())) {
      java.util.Map<String, Object> spacesSummary = buildSpacesSummary(byLocation);
      if (!spacesSummary.isEmpty()) {
        out.put("spaces", spacesSummary);
      }
    }
    out.put("byLocation", byLocation);
    out.put("pieces", piecesOut);
    return out;
  }

  @SuppressWarnings("unchecked")
  private java.util.Map<String, Object> buildSpacesSummary(
      java.util.Map<String, List<java.util.Map<String, Object>>> byLocation) {
    java.util.Map<String, Object> spaces = new LinkedHashMap<>();
    for (java.util.Map.Entry<String, List<java.util.Map<String, Object>>> entry : byLocation.entrySet()) {
      String loc = entry.getKey();
      java.util.Map<String, Object> keyState = null;
      java.util.Map<String, Object> baseState = null;
      String keyId = null;
      String baseId = null;
      boolean extraUnrest = false;

      for (java.util.Map<String, Object> pm : entry.getValue()) {
        Object ssObj = pm.get("spaceState");
        if (ssObj instanceof java.util.Map) {
          java.util.Map<String, Object> ss = (java.util.Map<String, Object>) ssObj;
          if (Boolean.TRUE.equals(ss.get("isKey"))) {
            keyState = ss;
            keyId = String.valueOf(pm.get("id"));
          } else {
            baseState = ss;
            baseId = String.valueOf(pm.get("id"));
          }
        } else {
          String nm = String.valueOf(pm.getOrDefault("name", "")).toLowerCase(Locale.ROOT);
          String bn = String.valueOf(pm.getOrDefault("basicName", "")).toLowerCase(Locale.ROOT);
          if (nm.contains("unrest") || bn.contains("unrest")) {
            extraUnrest = true;
          }
        }
      }
      if (keyState == null && baseState == null) continue;

      java.util.Map<String, Object> summary = new LinkedHashMap<>();
      boolean isKey = (keyState != null) || Boolean.TRUE.equals(baseState.get("isKeyBase"));
      summary.put("isKey", isKey);
      if (keyState != null) {
        summary.put("controller", keyState.get("controller"));
      } else {
        summary.put("controller", baseState.get("controller")); // null for unconquered minor/independent key
      }
      String rel = "Catholic";
      if ((keyState != null && "Protestant".equals(keyState.get("religion")))
          || (baseState != null && "Protestant".equals(baseState.get("religion")))) {
        rel = "Protestant";
      }
      summary.put("religion", rel);
      boolean unrest = extraUnrest
          || (keyState != null && Boolean.TRUE.equals(keyState.get("unrest")))
          || (baseState != null && Boolean.TRUE.equals(baseState.get("unrest")));
      summary.put("unrest", unrest);
      if (keyId != null) summary.put("keyMarkerId", keyId);
      if (baseId != null) summary.put("baseMarkerId", baseId);
      spaces.put(loc, summary);
    }
    return spaces;
  }

  private static boolean isUnrestProp(Object val) {
    if (val == null) return false;
    String s = String.valueOf(val).trim().toLowerCase(Locale.ROOT);
    return !s.isEmpty() && !"n".equals(s) && !"0".equals(s) && !"false".equals(s) && !"no".equals(s);
  }

  private static String canonicalPowerName(String raw) {
    if (raw == null) return null;
    String k = normalizeKey(raw);
    switch (k) {
      case "ottoman": case "ottomans": return "Ottoman";
      case "hapsburg": case "hapsburgs": case "habsburg": case "habsburgs": return "Hapsburgs";
      case "england": case "english": return "England";
      case "france": case "french": return "France";
      case "papacy": case "papal": return "Papacy";
      case "protestant": case "protestants": return "Protestant";
      case "independent": return "Independent";
      default: return raw.trim();
    }
  }

  private static String statusCodeToController(int code) {
    switch (code % 10) {
      case 1: return "Ottoman";
      case 2: return "Hapsburgs";
      case 3: return "England";
      case 4: return "France";
      case 5: return "Papacy";
      case 6: return "Protestant";
      case 7: return "Independent";
      default: return null;
    }
  }

  private boolean hasControlFlipCommands(GamePiece p) {
    for (java.util.Map<String, Object> cm : extractKeyCommands(p)) {
      String nm = String.valueOf(cm.getOrDefault("name", ""));
      if ("Hapsburg".equals(nm) || "French".equals(nm) || "Ottoman".equals(nm)) {
        return true;
      }
    }
    return false;
  }

  private java.util.Map<String, Object> decodeSpaceState(
      GamePiece p, String basicName, java.util.Map<String, Object> props) {
    if (basicName != null && basicName.endsWith(" Key")) {
      java.util.Map<String, Object> ss = new LinkedHashMap<>();
      ss.put("isKey", true);
      Object rawPower = props.get("Power");
      String powerStr = rawPower != null && !String.valueOf(rawPower).isEmpty()
          ? String.valueOf(rawPower)
          : basicName.substring(0, basicName.length() - 4).trim();
      ss.put("controller", canonicalPowerName(powerStr));
      boolean prot = "2".equals(String.valueOf(props.get("Religion")))
          || "Protestant".equalsIgnoreCase(String.valueOf(props.get("Control")));
      ss.put("religion", prot ? "Protestant" : "Catholic");
      ss.put("unrest", isUnrestProp(props.get("Unrest")));
      return ss;
    }
    if (props.containsKey("Status")) {
      String rawStatus = String.valueOf(props.get("Status")).trim();
      try {
        int st = Integer.parseInt(rawStatus);
        boolean regularSpace = hasControlFlipCommands(p);
        java.util.Map<String, Object> ss = new LinkedHashMap<>();
        ss.put("isKey", false);
        ss.put("isKeyBase", !regularSpace);
        ss.put("controller", regularSpace ? statusCodeToController(st) : null);
        ss.put("religion", st >= 11 ? "Protestant" : "Catholic");
        ss.put("unrest", isUnrestProp(props.get("Unrest")));
        return ss;
      } catch (NumberFormatException ignored) {
        return null;
      }
    }
    return null;
  }

  private java.util.Map<String, Object> serializePiece(GamePiece rawPiece, boolean includeCommands, boolean unmask) {
    GamePiece p = Decorator.getOutermost(rawPiece);
    java.util.Map<String, Object> m = new LinkedHashMap<>();
    m.put("id", p.getId());
    String nameStr = safeName(p, unmask);
    m.put("name", nameStr);

    GamePiece innermost = Decorator.getInnermost(p);
    String basicName = innermost != null ? innermost.getName() : strProp(p, "BasicName");
    m.put("basicName", basicName);

    Map map = p.getMap();
    m.put("map", map != null ? map.getMapName() : null);
    m.put("location", strProp(p, "LocationName"));
    m.put("zone", strProp(p, "CurrentZone"));
    m.put("board", strProp(p, "CurrentBoard"));

    Point pos = p.getPosition();
    if (pos != null) {
      m.put("x", pos.x);
      m.put("y", pos.y);
    }

    Stack parent = p.getParent();
    if (parent != null) {
      m.put("stackId", parent.getId());
      m.put("stackIndex", parent.indexOf(p));
      if (parent instanceof Deck) {
        m.put("deck", ((Deck) parent).getDeckName());
      }
    }

    boolean obscuredToMe = Boolean.TRUE.equals(p.getProperty(Properties.OBSCURED_TO_ME));
    boolean obscuredToOthers = Boolean.TRUE.equals(p.getProperty(Properties.OBSCURED_TO_OTHERS));
    if (obscuredToMe) m.put("obscuredToMe", true);
    if (obscuredToOthers) m.put("obscuredToOthers", true);

    java.util.Map<String, Object> props = extractPieceProperties(p, unmask);
    if (!props.isEmpty()) {
      m.put("properties", props);
    }

    // Surface readable ShipType when VASSAL reports name="None" for squadrons/corsairs
    if ((isBlank(nameStr) || "None".equals(nameStr)) && props.get("ShipType") != null) {
      String shipType = String.valueOf(props.get("ShipType")).trim();
      if (!shipType.isEmpty()) {
        m.put("displayName", shipType);
      }
    }

    // Attach decoded space control/religion/unrest on Map key & control markers
    if (map != null && "Map".equals(map.getMapName()) && !props.isEmpty()) {
      java.util.Map<String, Object> spaceState = decodeSpaceState(p, basicName, props);
      if (spaceState != null) {
        m.put("spaceState", spaceState);
      }
    }

    // Attach SVG card text automatically for cards (Home Cards, Main Deck, Diplomacy Deck)
    boolean isCard = "1".equals(String.valueOf(props.get("Card"))) || "1".equals(String.valueOf(props.get("Home")));
    if (isCard && innermost instanceof BasicPiece) {
      Set<String> imgNames = new LinkedHashSet<>();
      ((BasicPiece) innermost).addLocalImageNames(imgNames);
      for (String img : imgNames) {
        if (img != null && img.toLowerCase(Locale.ROOT).endsWith(".svg")) {
          m.put("image", img);
          String cardText = readSvgTextCached(img);
          if (!isBlank(cardText)) {
            m.put("cardText", cardText);
          }
          break;
        }
      }
    }

    if (includeCommands) {
      m.put("commands", extractKeyCommands(p));
    }
    return m;
  }

  private String readSvgTextCached(String imageName) {
    return svgTextCache.computeIfAbsent(imageName, name -> {
      try (InputStream is = GameModule.getGameModule().getDataArchive().getInputStream("images/" + name)) {
        DocumentBuilderFactory dbf = DocumentBuilderFactory.newInstance();
        dbf.setNamespaceAware(false);
        try {
          dbf.setFeature("http://apache.org/xml/features/nonvalidating/load-external-dtd", false);
          dbf.setFeature("http://xml.org/sax/features/external-general-entities", false);
          dbf.setFeature("http://xml.org/sax/features/external-parameter-entities", false);
        } catch (Exception ignored) {}
        DocumentBuilder db = dbf.newDocumentBuilder();
        Document doc = db.parse(is);
        NodeList texts = doc.getElementsByTagName("text");
        List<String> blocks = new ArrayList<>();
        for (int i = 0; i < texts.getLength(); i++) {
          Node n = texts.item(i);
          if (!(n instanceof Element)) continue;
          StringBuilder block = new StringBuilder();
          collectLeafText(n, block);
          String cleaned = block.toString()
            .replaceAll("([A-Za-z])-\\s+([a-z])", "$1$2")
            .replaceAll("\\s+", " ")
            .trim();
          if (!cleaned.isEmpty()) {
            blocks.add(cleaned);
          }
        }
        return String.join(" | ", blocks);
      } catch (Exception e) {
        return "";
      }
    });
  }

  private static void collectLeafText(Node node, StringBuilder out) {
    if (node.getNodeType() == Node.TEXT_NODE || node.getNodeType() == Node.CDATA_SECTION_NODE) {
      String t = node.getNodeValue();
      if (t != null) {
        String trimmed = t.trim();
        if (!trimmed.isEmpty()) {
          if (out.length() > 0) out.append(' ');
          out.append(trimmed);
        }
      }
      return;
    }
    NodeList children = node.getChildNodes();
    for (int i = 0; i < children.getLength(); i++) {
      collectLeafText(children.item(i), out);
    }
  }

  private String safeName(GamePiece p, boolean unmask) {
    if (unmask) {
      Obscurable obs = (Obscurable) Decorator.getDecorator(p, Obscurable.class);
      if (obs != null && obs.obscuredToMe() && obs.getInner() != null) {
        String innerName = obs.getInner().getName();
        if (innerName != null && !innerName.isEmpty()) return innerName;
      }
    }
    String n = p.getName();
    return n != null ? n : "";
  }

  private java.util.Map<String, Object> extractPieceProperties(GamePiece p, boolean unmask) {
    java.util.Map<String, Object> props = new LinkedHashMap<>();
    GamePiece cur = p;
    while (cur instanceof Decorator) {
      Decorator d = (Decorator) cur;
      if (d instanceof Marker) {
        Marker mk = (Marker) d;
        String[] keys = mk.getKeys();
        if (keys != null) {
          for (String k : keys) {
            if (isBlank(k) || isNoisyProp(k)) continue;
            Object v = unmask ? d.getProperty(k) : p.getProperty(k);
            if (v != null && !String.valueOf(v).isEmpty()) {
              props.putIfAbsent(k, v instanceof Number || v instanceof Boolean ? v : String.valueOf(v));
            }
          }
        }
      } else if (d instanceof DynamicProperty) {
        DynamicProperty dp = (DynamicProperty) d;
        String k = dp.getKey();
        if (!isBlank(k) && !isNoisyProp(k)) {
          String v = dp.getValue();
          if (v != null) props.putIfAbsent(k, v);
        }
      } else if (d instanceof Embellishment) {
        Embellishment emb = (Embellishment) d;
        String lname = emb.getLayerName();
        if (!isBlank(lname)) {
          Object activeName = p.getProperty(lname + "_Name");
          if (activeName != null && !String.valueOf(activeName).isEmpty()) {
            props.putIfAbsent(lname, String.valueOf(activeName));
          } else if (emb.isActive()) {
            props.putIfAbsent(lname + "_Level", emb.getValue());
          }
        }
      }
      cur = d.getInner();
    }
    return props;
  }

  private static boolean isNoisyProp(String key) {
    return key.endsWith("Rpt") || "Layer".equals(key) || "InventoryOrder".equals(key);
  }

  private List<java.util.Map<String, Object>> extractKeyCommands(GamePiece p) {
    List<java.util.Map<String, Object>> out = new ArrayList<>();
    Object raw = p.getProperty(Properties.KEY_COMMANDS);
    if (!(raw instanceof KeyCommand[])) return out;
    KeyCommand[] cmds = (KeyCommand[]) raw;
    Set<String> seen = new HashSet<>();
    for (KeyCommand kc : cmds) {
      if (kc == null || !kc.isEnabled() || kc.isMenuSeparator() || kc instanceof KeyCommandSubMenu) {
        continue;
      }
      String name = kc.getName();
      if (isBlank(name)) continue;
      NamedKeyStroke nks = kc.getNamedKeyStroke();
      KeyStroke ks = kc.getKeyStroke();
      String namedKey = (nks != null && nks.isNamed()) ? nks.getName() : null;
      String dedup = name + "|" + (namedKey != null ? namedKey : String.valueOf(ks));
      if (!seen.add(dedup)) continue;

      java.util.Map<String, Object> m = new LinkedHashMap<>();
      m.put("name", name);
      if (namedKey != null) m.put("namedKey", namedKey);
      if (ks != null) m.put("keyStroke", ks.toString());
      out.add(m);
    }
    return out;
  }

  private KeyCommand findMatchingKeyCommand(GamePiece p, String commandName, String keyName) {
    Object raw = p.getProperty(Properties.KEY_COMMANDS);
    if (!(raw instanceof KeyCommand[])) return null;
    KeyCommand[] cmds = (KeyCommand[]) raw;

    KeyCommand ciMatch = null;
    KeyCommand keyMatch = null;
    String normCmd = isBlank(commandName) ? null : normalizeKey(commandName);
    String normKey = isBlank(keyName) ? null : normalizeKey(keyName);

    for (KeyCommand kc : cmds) {
      if (kc == null || !kc.isEnabled() || kc.isMenuSeparator() || kc instanceof KeyCommandSubMenu) {
        continue;
      }
      String name = kc.getName();
      String locName = kc.getLocalizedMenuText();
      if (commandName != null) {
        if (commandName.equals(name) || commandName.equals(locName)) return kc;
        if (ciMatch == null && ((name != null && normalizeKey(name).equals(normCmd)) ||
            (locName != null && normalizeKey(locName).equals(normCmd)))) {
          ciMatch = kc;
        }
      }
      NamedKeyStroke nks = kc.getNamedKeyStroke();
      String nk = (nks != null && nks.isNamed()) ? nks.getName() : null;
      if (normKey != null && nk != null && normalizeKey(nk).equals(normKey)) {
        keyMatch = kc;
      } else if (normCmd != null && nk != null && normalizeKey(nk).equals(normCmd) && keyMatch == null) {
        keyMatch = kc;
      }
    }
    if (ciMatch != null) return ciMatch;
    return keyMatch;
  }

  private boolean canViewPiece(GamePiece p, ViewerContext viewer) {
    Map m = p.getMap();
    if (m != null && !canViewMap(m, viewer)) return false;
    Stack parent = p.getParent();
    if (parent instanceof Deck && !canViewDeckContents((Deck) parent, viewer)) {
      return false;
    }
    return true;
  }

  private List<GamePiece> collectFlatPieces(Map map, boolean includeDecks) {
    List<GamePiece> out = new ArrayList<>();
    // Use getAllPieces() so GUI visual layer toggles (e.g. "Hide played home cards" or
    // "Religious Control view") never hide live game pieces from the bridge API.
    for (GamePiece top : map.getAllPieces()) {
      if (top instanceof Deck) {
        if (includeDecks) {
          Deck d = (Deck) top;
          for (int i = 0; i < d.getPieceCount(); i++) {
            out.add(d.getPieceAt(i));
          }
        }
      } else if (top instanceof Stack) {
        Stack s = (Stack) top;
        for (int i = 0; i < s.getPieceCount(); i++) {
          out.add(s.getPieceAt(i));
        }
      } else {
        out.add(top);
      }
    }
    return out;
  }

  private boolean isHandPlaceholderPiece(GamePiece p) {
    GamePiece inner = Decorator.getInnermost(p);
    String bn = inner != null ? inner.getName() : strProp(p, "BasicName");
    if (!isBlank(bn)) return false;
    String nm = safeName(p, true);
    if (!isBlank(nm)) return false;
    return Boolean.TRUE.equals(p.getProperty(Properties.NON_MOVABLE));
  }

  private List<GamePiece> collectHandPieces(Map handMap) {
    List<GamePiece> raw = collectFlatPieces(handMap, false);
    List<GamePiece> out = new ArrayList<>(raw.size());
    for (GamePiece p : raw) {
      if (!isHandPlaceholderPiece(p)) {
        out.add(p);
      }
    }
    return out;
  }

  /**
   * VASSAL's Deck.mySetType() only calls DrawPile.setDeck(this) when !GameState.isGameStarted().
   * Loading a .vsav while a game is already running leaves DrawPile.getDeck() pointing at the
   * orphaned pre-load Deck instance. Resolve the live Deck placed on the DrawPile's map and
   * rebind the DrawPile + listeners if it drifted.
   */
  private Deck resolveLiveDeck(DrawPile dp) {
    if (dp == null) return null;
    Deck current = dp.getDeck();
    Map m = dp.getMap();
    if (m != null) {
      String targetName = dp.getConfigureName();
      if (!isBlank(targetName)) {
        for (GamePiece top : m.getAllPieces()) {
          if (top instanceof Deck) {
            Deck candidate = (Deck) top;
            if (targetName.equals(candidate.getDeckName())) {
              if (candidate != current) {
                if (current != null) {
                  current.removeListeners();
                }
                dp.setDeck(candidate);
                candidate.addListeners();
              }
              return candidate;
            }
          }
        }
      }
    }
    return current;
  }

  private void rebindDrawPilesToLiveDecks() {
    for (Map m : getAllMaps()) {
      for (GamePiece top : m.getAllPieces()) {
        if (!(top instanceof Deck)) continue;
        Deck liveDeck = (Deck) top;
        String dn = liveDeck.getDeckName();
        if (isBlank(dn)) continue;
        DrawPile dp = DrawPile.findDrawPile(dn);
        if (dp != null && dp.getDeck() != liveDeck) {
          Deck oldDeck = dp.getDeck();
          if (oldDeck != null) {
            oldDeck.removeListeners();
          }
          dp.setDeck(liveDeck);
          liveDeck.addListeners();
        }
      }
    }
  }

  private java.util.Map<String, Object> readGlobalProperties(boolean includeAll) {
    GameModule gm = GameModule.getGameModule();
    java.util.Map<String, Object> props = new LinkedHashMap<>();
    for (GlobalProperty gp : gm.getAllDescendantComponentsOf(GlobalProperty.class)) {
      String name = gp.getConfigureName();
      if (isBlank(name)) continue;
      if (!includeAll && isNoisyProp(name)) continue;
      String val = gp.getPropertyValue();
      if ("true".equals(val)) props.put(name, Boolean.TRUE);
      else if ("false".equals(val)) props.put(name, Boolean.FALSE);
      else if (gp.isNumeric() && val != null && val.matches("-?\\d+")) {
        try {
          props.put(name, Integer.parseInt(val));
        } catch (NumberFormatException e) {
          props.put(name, val);
        }
      } else {
        props.put(name, val);
      }
    }
    return props;
  }

  private java.util.Map<String, Object> readTurnInfo() {
    TurnTracker tt = findTurnTracker();
    if (tt == null) return null;
    java.util.Map<String, Object> m = new LinkedHashMap<>();
    m.put("name", tt.getConfigureName());
    m.put("state", tt.getState());
    Object turnProp = GameModule.getGameModule().getProperty("Turn");
    if (turnProp != null) m.put("turn", String.valueOf(turnProp));
    return m;
  }

  // ==================== Lookups & Destination Resolution ====================

  private List<Map> getAllMaps() {
    return GameModule.getGameModule().getAllDescendantComponentsOf(Map.class);
  }

  private Map findMapRequired(String name) {
    if (isBlank(name)) throw new HttpException(400, "Map name is required");
    String norm = normalizeKey(name);
    for (Map m : getAllMaps()) {
      if (m.getMapName().equals(name)) return m;
    }
    for (Map m : getAllMaps()) {
      if (normalizeKey(m.getMapName()).equals(norm)) return m;
    }
    // Check side aliases for PlayerHands (e.g. "Hapsburg" -> "Hapsburgs")
    String side = resolveSideName(name);
    if (side != null) {
      PlayerHand ph = findPlayerHand(side);
      if (ph != null) return ph;
    }
    throw new HttpException(404, "No map named '" + name + "'");
  }

  private PlayerHand findPlayerHand(String side) {
    String norm = normalizeKey(side);
    for (Map m : getAllMaps()) {
      if (!(m instanceof PlayerHand)) continue;
      if (normalizeKey(m.getMapName()).equals(norm)) return (PlayerHand) m;
      if (containsIgnoreCase(getPrivateMapOwners(m), side)) return (PlayerHand) m;
    }
    return null;
  }

  private GamePiece findPieceRequired(String id) {
    GamePiece p = GameModule.getGameModule().getGameState().getPieceForId(id);
    if (p == null) {
      throw new HttpException(404, "No piece found with id '" + id + "'");
    }
    return Decorator.getOutermost(p);
  }

  private DrawPile findDrawPileRequired(String name) {
    String norm = normalizeKey(name);
    List<DrawPile> all = GameModule.getGameModule().getAllDescendantComponentsOf(DrawPile.class);
    for (DrawPile dp : all) {
      if (name.equals(dp.getConfigureName())) return dp;
    }
    for (DrawPile dp : all) {
      if (normalizeKey(dp.getConfigureName()).equals(norm)) return dp;
    }
    throw new HttpException(404, "No DrawPile/Deck named '" + name + "'");
  }

  private DiceButton findDiceButtonRequired(String name) {
    String norm = normalizeKey(name);
    List<DiceButton> all = GameModule.getGameModule().getAllDescendantComponentsOf(DiceButton.class);
    for (DiceButton db : all) {
      if (name.equalsIgnoreCase(db.getConfigureName()) ||
          name.equalsIgnoreCase(db.getAttributeValueString("text")) ||
          normalizeKey(db.getConfigureName()).equals(norm)) {
        return db;
      }
    }
    throw new HttpException(404, "No DiceButton matching '" + name + "'");
  }

  private PieceSlot findPieceSlotRequired(String slotName, String paletteFilter) {
    String normSlot = normalizeKey(slotName);
    String normPal = isBlank(paletteFilter) ? null : normalizeKey(paletteFilter);
    GameModule gm = GameModule.getGameModule();
    PieceSlot ciMatch = null;
    for (PieceWindow pw : gm.getAllDescendantComponentsOf(PieceWindow.class)) {
      if (normPal != null && !normalizeKey(pw.getConfigureName()).equals(normPal)) continue;
      for (PieceSlot ps : pw.getAllDescendantComponentsOf(PieceSlot.class)) {
        if (slotName.equals(ps.getConfigureName())) return ps;
        if (ciMatch == null && normalizeKey(ps.getConfigureName()).equals(normSlot)) {
          ciMatch = ps;
        }
      }
    }
    if (ciMatch != null) return ciMatch;
    throw new HttpException(404, "No PieceSlot matching '" + slotName + "'");
  }

  private TurnTracker findTurnTracker() {
    List<TurnTracker> trackers = GameModule.getGameModule().getAllDescendantComponentsOf(TurnTracker.class);
    return trackers.isEmpty() ? null : trackers.get(0);
  }

  private static final class RegionInfo {
    final String name;
    final String zone;
    final int x;
    final int y;

    RegionInfo(String name, String zone, int x, int y) {
      this.name = name;
      this.zone = zone;
      this.x = x;
      this.y = y;
    }

    java.util.Map<String, Object> toMap() {
      java.util.Map<String, Object> m = new LinkedHashMap<>();
      m.put("name", name);
      if (zone != null) m.put("zone", zone);
      m.put("x", x);
      m.put("y", y);
      return m;
    }
  }

  private static final class ZoneInfo {
    final String name;
    final int cx;
    final int cy;

    ZoneInfo(String name, int cx, int cy) {
      this.name = name;
      this.cx = cx;
      this.cy = cy;
    }

    java.util.Map<String, Object> toMap() {
      java.util.Map<String, Object> m = new LinkedHashMap<>();
      m.put("name", name);
      m.put("x", cx);
      m.put("y", cy);
      return m;
    }
  }

  private List<RegionInfo> collectRegions(Map map) {
    List<RegionInfo> out = new ArrayList<>();
    for (Board b : map.getBoards()) {
      MapGrid grid = b.getGrid();
      collectRegionsFromGrid(grid, null, out);
    }
    return out;
  }

  private void collectRegionsFromGrid(MapGrid grid, String zoneName, List<RegionInfo> out) {
    if (grid instanceof RegionGrid) {
      RegionGrid rg = (RegionGrid) grid;
      for (Region r : rg.getRegionList().values()) {
        Point o = r.getOrigin();
        out.add(new RegionInfo(r.getName(), zoneName, o.x, o.y));
      }
    } else if (grid instanceof ZonedGrid) {
      ZonedGrid zg = (ZonedGrid) grid;
      for (Zone z : zg.getZonesList()) {
        collectRegionsFromGrid(z.getGrid(), z.getName(), out);
      }
      // Also check direct RegionGrid children on the ZonedGrid if any
      for (RegionGrid rg : zg.getComponentsOf(RegionGrid.class)) {
        collectRegionsFromGrid(rg, zoneName, out);
      }
    }
  }

  private List<ZoneInfo> collectZones(Map map) {
    List<ZoneInfo> out = new ArrayList<>();
    for (Board b : map.getBoards()) {
      MapGrid grid = b.getGrid();
      if (grid instanceof ZonedGrid) {
        for (Zone z : ((ZonedGrid) grid).getZonesList()) {
          Point c = z.getCenter();
          out.add(new ZoneInfo(z.getName(), c != null ? c.x : 0, c != null ? c.y : 0));
        }
      }
    }
    return out;
  }

  private static final class Destination {
    final Map map;
    final Point point;
    final boolean isDeck;
    final boolean noSnap;

    Destination(Map map, Point point, boolean isDeck, boolean noSnap) {
      this.map = map;
      this.point = point;
      this.isDeck = isDeck;
      this.noSnap = noSnap;
    }
  }

  /**
   * Patches known bugs/quirks in Here I Stand (500th Anniversary Edition) 3.5.0 at runtime:
   * 1. Adds missing land Region "Cagliari" (2948, 2444) to Map's default RegionGrid.
   * 2. Adds missing Sea Zones "Baltic Sea" and "Black Sea" to Map's ZonedGrid.
   * 3. Fixes documented 3.5.0 VP cap bug: raises SetGlobalProperty maxValue from 27 -> 29
   *    on all pieces modifying *VP properties.
   * 4. Fixes documented 3.5.0 Pregnancy Chart / Mary I bug: when Sickly Edward is born
   *    (Pregnancy5=true, Pregnancy6=false) and Henry is still alive on Turn 6, holds Mary I
   *    in the Variable deck and moves her into the Main Deck on the first turn after Edward VI
   *    is played (HenryDead=true).
   * Safe and idempotent: does nothing on other modules or if already fixed.
   */
  public void patchModuleMapQuirks() {
    GameModule gm = GameModule.getGameModule();
    if (gm == null) return;
    String gname = gm.getGameName();
    if (gname == null || !gname.toLowerCase(Locale.ROOT).contains("here i stand")) {
      return;
    }

    // 1 & 2. Missing Cagliari Region and Baltic Sea / Black Sea Zones
    Map mainMap = null;
    for (Map m : getAllMaps()) {
      if ("Map".equals(m.getMapName())) {
        mainMap = m;
        break;
      }
    }
    if (mainMap != null) {
      for (Board b : mainMap.getBoards()) {
        MapGrid grid = b.getGrid();
        if (!(grid instanceof ZonedGrid)) continue;
        ZonedGrid zg = (ZonedGrid) grid;

        if (mainMap.findRegion("Cagliari") == null) {
          List<RegionGrid> rgs = zg.getComponentsOf(RegionGrid.class);
          if (!rgs.isEmpty()) {
            RegionGrid defaultRg = rgs.get(0);
            Region cagliari = new Region(new Point(2948, 2444));
            cagliari.setAttribute(Region.NAME, "Cagliari");
            cagliari.addTo(defaultRg);
          }
        }
        if (mainMap.findZone("Baltic Sea") == null) {
          addSeaZone(zg, "Baltic Sea", "3200,90;3900,90;3900,360;3450,360;3300,340;3200,280");
        }
        if (mainMap.findZone("Black Sea") == null) {
          addSeaZone(zg, "Black Sea", "4820,1520;5050,1520;5050,1920;4870,1920;4830,1780");
        }
      }
    }

    // 3. Fix documented 3.5.0 VP cap bug (maxValue 27 -> 29 on SetGlobalProperty traits)
    patchVpCaps(gm);

    // 4. Attach Turn listener for documented 3.5.0 Sickly Edward / Mary I Turn 6 bug
    if (!turnListenerAttached) {
      MutableProperty turnProp = gm.getMutableProperty("Turn");
      if (turnProp != null) {
        turnListenerAttached = true;
        turnProp.addMutablePropertyChangeListener(evt -> {
          Object nv = evt.getNewValue();
          if (nv == null) return;
          int newTurn;
          try {
            newTurn = Integer.parseInt(String.valueOf(nv).trim());
          } catch (NumberFormatException e) {
            return;
          }
          // Run after TurnTracker finishes firing TurnGlobalHotkey (AddCards)
          SwingUtilities.invokeLater(() -> enforceSicklyEdwardMaryRule(newTurn));
        });
      }
    }
  }

  private void patchVpCaps(GameModule gm) {
    try {
      Field maxField = DynamicProperty.class.getDeclaredField("maxValue");
      maxField.setAccessible(true);
      GameState gs = gm.getGameState();
      if (gs != null) {
        for (GamePiece p : gs.getAllPieces()) {
          patchPieceVpCap(p, maxField);
        }
      }
      for (PieceWindow pw : gm.getAllDescendantComponentsOf(PieceWindow.class)) {
        for (PieceSlot ps : pw.getAllDescendantComponentsOf(PieceSlot.class)) {
          GamePiece proto = ps.getPiece();
          if (proto != null) patchPieceVpCap(proto, maxField);
        }
      }
    } catch (Exception ignored) {}
  }

  private static void patchPieceVpCap(GamePiece piece, Field maxField) {
    GamePiece cur = Decorator.getOutermost(piece);
    while (cur instanceof Decorator) {
      if (cur instanceof SetGlobalProperty) {
        SetGlobalProperty sgp = (SetGlobalProperty) cur;
        String k = sgp.getKey();
        if (k != null && k.endsWith("VP")) {
          try {
            if (maxField.getInt(sgp) == 27) {
              maxField.setInt(sgp, 29);
            }
          } catch (Exception ignored) {}
        }
      }
      cur = ((Decorator) cur).getInner();
    }
  }

  private void enforceSicklyEdwardMaryRule(int turn) {
    GameModule gm = GameModule.getGameModule();
    if (gm == null || gm.getGameState() == null || !gm.getGameState().isGameStarted()) return;
    if ("true".equals(String.valueOf(gm.getProperty("TwoPlayer")))) return;

    boolean preg5 = "true".equals(String.valueOf(gm.getProperty("Pregnancy5")));
    boolean preg6 = "true".equals(String.valueOf(gm.getProperty("Pregnancy6")));
    boolean henryDead = "true".equals(String.valueOf(gm.getProperty("HenryDead")));
    if (!preg5 || preg6) return;

    try {
      DrawPile mainPile = findDrawPileRequired("Cards");
      DrawPile varPile = findDrawPileRequired("Variable");
      Deck mainDeck = resolveLiveDeck(mainPile);
      Deck varDeck = resolveLiveDeck(varPile);
      if (mainDeck == null || varDeck == null || mainDeck.getMap() == null || varDeck.getMap() == null) return;

      if (turn == 6 && !henryDead) {
        // Bug in 3.5.0: Turn 6 erroneously added Mary I to Cards before Edward VI has been played
        GamePiece mary = findCardInDeck(mainDeck, "Mary I");
        if (mary != null) {
          Command c = Decorator.putOldProperties(mary);
          ChangeTracker ct = new ChangeTracker(mary);
          mary.setProperty(Properties.OBSCURED_BY, null);
          Command ch = ct.getChangeCommandIfChanged();
          if (ch != null) c = c.append(ch);
          c = c.append(varDeck.getMap().placeOrMerge(mary, varDeck.getPosition()));
          gm.sendAndLog(c);
          mainDeck.getMap().repaint();
          varDeck.getMap().repaint();
          if (gm.getChatter() != null) {
            gm.getChatter().send(
              "* [Bridge Fix] Held Mary I out of Turn 6 deck (Sickly Edward has not yet ruled; " +
              "will be added on the turn after Edward VI is played).");
          }
        }
      } else if (turn >= 7 && henryDead) {
        // First turn in which Sickly Edward rules England -> add Mary I from Variable to Cards
        GamePiece mary = findCardInDeck(varDeck, "Mary I");
        if (mary != null) {
          Command c = Decorator.putOldProperties(mary);
          c = c.append(mainDeck.getMap().placeOrMerge(mary, mainDeck.getPosition()));
          gm.sendAndLog(c);
          mainDeck.getMap().repaint();
          varDeck.getMap().repaint();
          if (gm.getChatter() != null) {
            gm.getChatter().send(
              "* [Bridge Fix] Mary I added to Main Deck (first turn in which Sickly Edward rules England).");
          }
        }
      }
    } catch (Exception ignored) {}
  }

  private static GamePiece findCardInDeck(Deck deck, String basicName) {
    for (int i = 0; i < deck.getPieceCount(); i++) {
      GamePiece p = deck.getPieceAt(i);
      GamePiece inner = Decorator.getInnermost(p);
      String bn = inner != null ? inner.getName() : strProp(p, "BasicName");
      if (basicName.equals(bn)) {
        return Decorator.getOutermost(p);
      }
    }
    return null;
  }

  private static void addSeaZone(ZonedGrid zg, String name, String path) {
    Zone z = new Zone();
    z.setAttribute(Zone.NAME, name);
    z.setAttribute(Zone.PATH, path);
    z.setAttribute(Zone.USE_PARENT_GRID, "false");
    z.setAttribute(Zone.LOCATION_FORMAT, "$name$");
    z.setAttribute(Zone.USE_HIGHLIGHT, "false");
    z.addTo(zg);
  }

  private Destination resolveDestination(java.util.Map<String, Object> spec, Map defaultMap) {
    String deckName = str(spec, "deck");
    if (!isBlank(deckName)) {
      DrawPile dp = findDrawPileRequired(deckName);
      Deck deck = resolveLiveDeck(dp);
      if (deck == null || deck.getMap() == null) {
        throw new HttpException(404, "Deck '" + deckName + "' is not placed on a map");
      }
      return new Destination(deck.getMap(), new Point(deck.getPosition()), true, true);
    }

    String mapName = str(spec, "map");
    Map targetMap = !isBlank(mapName) ? findMapRequired(mapName) : defaultMap;
    if (targetMap == null) {
      targetMap = findMapRequired("Map");
    }

    String regionName = str(spec, "region");
    if (isBlank(regionName)) regionName = str(spec, "location");
    if (!isBlank(regionName)) {
      // Exact VASSAL Region lookup first
      Region exact = targetMap.findRegion(regionName);
      if (exact != null) {
        return new Destination(targetMap, new Point(exact.getOrigin()), false, false);
      }
      // Normalized (case + diacritic insensitive) lookup
      String norm = normalizeKey(regionName);
      for (RegionInfo ri : collectRegions(targetMap)) {
        if (normalizeKey(ri.name).equals(norm)) {
          return new Destination(targetMap, new Point(ri.x, ri.y), false, false);
        }
      }
      // Fall back to Zone match on the same map (e.g., sea zones — do NOT snap to land!)
      for (ZoneInfo zi : collectZones(targetMap)) {
        if (normalizeKey(zi.name).equals(norm)) {
          return new Destination(targetMap, new Point(zi.cx, zi.cy), false, true);
        }
      }
      throw new HttpException(404,
        "No region or zone matching '" + regionName + "' on map '" + targetMap.getMapName() + "'");
    }

    String zoneName = str(spec, "zone");
    if (!isBlank(zoneName)) {
      String norm = normalizeKey(zoneName);
      for (ZoneInfo zi : collectZones(targetMap)) {
        if (normalizeKey(zi.name).equals(norm)) {
          return new Destination(targetMap, new Point(zi.cx, zi.cy), false, true);
        }
      }
      throw new HttpException(404, "No zone matching '" + zoneName + "' on map '" + targetMap.getMapName() + "'");
    }

    if (spec.containsKey("x") && spec.containsKey("y")) {
      int x = integer(spec, "x", 0);
      int y = integer(spec, "y", 0);
      return new Destination(targetMap, new Point(x, y), false, false);
    }

    if (targetMap instanceof PlayerHand) {
      // PlayerHand spreads pieces horizontally automatically
      return new Destination(targetMap, new Point(200, 300), false, true);
    }

    throw new HttpException(400, "Destination must specify 'region'/'location', 'zone', 'deck', 'x'+'y', or a PlayerHand 'map'");
  }

  // ==================== Actor Side Impersonation (EDT only) ====================

  @SuppressWarnings("unchecked")
  private <T> T withActorSide(String rawActor, Callable<T> action) throws RuntimeException {
    String side = resolveSideName(rawActor);
    PlayerRoster roster = GameModule.getGameModule().getPlayerRoster();
    if (side == null || roster == null) {
      try {
        return action.call();
      } catch (RuntimeException re) {
        throw re;
      } catch (Exception e) {
        throw new RuntimeException(e);
      }
    }

    String activeUserId = GameModule.getActiveUserId();
    boolean prevImpersonating = impersonatingActor;
    String prevRealSide = realSeatedSideDuringImpersonation;
    if (!prevImpersonating) {
      realSeatedSideDuringImpersonation = PlayerRoster.getMySide();
      impersonatingActor = true;
    }

    List<PlayerRoster.PlayerInfo> players = null;
    int existingIdx = -1;
    PlayerRoster.PlayerInfo originalInfo = null;
    PlayerRoster.PlayerInfo tempInfo = new PlayerRoster.PlayerInfo(activeUserId, side, side);

    try {
      Field f = PlayerRoster.class.getDeclaredField("players");
      f.setAccessible(true);
      players = (List<PlayerRoster.PlayerInfo>) f.get(roster);
      if (players != null) {
        for (int i = 0; i < players.size(); i++) {
          PlayerRoster.PlayerInfo pi = players.get(i);
          if (activeUserId != null && activeUserId.equals(pi.playerId)) {
            existingIdx = i;
            originalInfo = pi;
            break;
          }
        }
        if (existingIdx >= 0) {
          players.set(existingIdx, tempInfo);
        } else {
          players.add(tempInfo);
        }
      }
    } catch (Exception ignored) {
      players = null;
    }

    try {
      return action.call();
    } catch (RuntimeException re) {
      throw re;
    } catch (Exception e) {
      throw new RuntimeException(e);
    } finally {
      if (players != null) {
        if (existingIdx >= 0) {
          players.set(existingIdx, originalInfo);
        } else {
          players.remove(tempInfo);
        }
      }
      impersonatingActor = prevImpersonating;
      realSeatedSideDuringImpersonation = prevRealSide;
    }
  }

  // ==================== Utility Helpers ====================

  private void repaintAllMaps() {
    for (Map m : getAllMaps()) {
      m.repaint();
    }
  }

  private String findOwningMapName(Buildable b) {
    Buildable cur = b;
    while (cur != null) {
      if (cur instanceof Map) return ((Map) cur).getMapName();
      if (cur instanceof VASSAL.build.AbstractBuildable) {
        cur = ((VASSAL.build.AbstractBuildable) cur).getAncestor();
      } else {
        break;
      }
    }
    return "module";
  }

  private static boolean matchesButton(String configureName, String desc, String text, String targetNorm) {
    if (configureName != null && normalizeKey(configureName).equals(targetNorm)) return true;
    if (desc != null && normalizeKey(desc).equals(targetNorm)) return true;
    if (text != null && normalizeKey(text).equals(targetNorm)) return true;
    return false;
  }

  private static void invokeProtected(Object target, String methodName) {
    try {
      Method m = target.getClass().getDeclaredMethod(methodName);
      m.setAccessible(true);
      m.invoke(target);
    } catch (Exception e) {
      throw new RuntimeException("Failed invoking " + methodName + ": " + e.getMessage(), e);
    }
  }

  private static String strProp(GamePiece p, String key) {
    Object v = p.getProperty(key);
    return v == null ? null : String.valueOf(v);
  }

  private static String str(java.util.Map<String, Object> body, String key) {
    Object v = body.get(key);
    return v == null ? null : String.valueOf(v);
  }

  private static int integer(java.util.Map<String, Object> body, String key, int def) {
    Object v = body.get(key);
    if (v == null) return def;
    if (v instanceof Number) return ((Number) v).intValue();
    try {
      return Integer.parseInt(String.valueOf(v).trim());
    } catch (NumberFormatException e) {
      return def;
    }
  }

  private static boolean bool(java.util.Map<String, Object> body, String key, boolean def) {
    Object v = body.get(key);
    if (v == null) return def;
    if (v instanceof Boolean) return (Boolean) v;
    String s = String.valueOf(v).trim();
    if ("true".equalsIgnoreCase(s) || "1".equals(s)) return true;
    if ("false".equalsIgnoreCase(s) || "0".equals(s)) return false;
    return def;
  }

  private static List<String> readIdList(java.util.Map<String, Object> body, String pluralKey, String singularKey) {
    List<String> ids = new ArrayList<>();
    Object rawList = body.get(pluralKey);
    if (rawList instanceof Iterable<?>) {
      for (Object o : (Iterable<?>) rawList) {
        if (o != null && !String.valueOf(o).trim().isEmpty()) {
          ids.add(String.valueOf(o).trim());
        }
      }
    }
    String single = str(body, singularKey);
    if (!isBlank(single)) {
      ids.add(single.trim());
    }
    return ids;
  }

  private static boolean isBlank(String s) {
    return s == null || s.trim().isEmpty();
  }

  private static boolean containsIgnoreCase(Collection<String> list, String needle) {
    if (needle == null) return false;
    for (String s : list) {
      if (needle.equalsIgnoreCase(s)) return true;
    }
    return false;
  }

  private static String normalizeKey(String s) {
    if (s == null) return "";
    String decomposed = Normalizer.normalize(s, Normalizer.Form.NFD);
    String stripped = COMBINING_MARKS.matcher(decomposed).replaceAll("");
    return stripped.trim().toLowerCase(Locale.ROOT);
  }
}
