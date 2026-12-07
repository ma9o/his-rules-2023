package vassalbridge.impl;

import VASSAL.build.AbstractBuildable;
import VASSAL.build.Buildable;
import VASSAL.build.GameModule;
import VASSAL.build.module.DiceButton;
import VASSAL.build.module.PieceWindow;
import VASSAL.build.module.PlayerHand;
import VASSAL.build.module.PlayerRoster;
import VASSAL.build.module.PrivateMap;
import VASSAL.build.module.map.DrawPile;
import VASSAL.build.module.map.boardPicker.Board;
import VASSAL.build.module.map.boardPicker.board.MapGrid;
import VASSAL.build.module.map.boardPicker.board.Region;
import VASSAL.build.module.map.boardPicker.board.RegionGrid;
import VASSAL.build.module.map.boardPicker.board.ZonedGrid;
import VASSAL.build.module.map.boardPicker.board.mapgrid.Zone;
import VASSAL.build.module.turn.TurnTracker;
import VASSAL.build.widget.PieceSlot;
import VASSAL.counters.Deck;
import VASSAL.counters.Decorator;
import VASSAL.counters.GamePiece;
import VASSAL.counters.Stack;
import vassalbridge.impl.MiniHttpServer.HttpException;

import java.awt.Point;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Resolves VASSAL module components (maps, hands, pieces, draw piles, dice buttons,
 * piece slots, turn trackers), deck bindings, regions/zones, and placement destinations.
 */
public final class DestinationResolver {

  private static final double DUPLICATE_SLOT_RADIUS_PX = 50.0;

  private DestinationResolver() {}

  public static final class RegionInfo {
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

    Map<String, Object> toMap() {
      Map<String, Object> m = new LinkedHashMap<>();
      m.put("name", name);
      if (zone != null) m.put("zone", zone);
      m.put("x", x);
      m.put("y", y);
      return m;
    }
  }

  public static final class ZoneInfo {
    final String name;
    final int cx;
    final int cy;

    ZoneInfo(String name, int cx, int cy) {
      this.name = name;
      this.cx = cx;
      this.cy = cy;
    }

    Map<String, Object> toMap() {
      Map<String, Object> m = new LinkedHashMap<>();
      m.put("name", name);
      m.put("x", cx);
      m.put("y", cy);
      return m;
    }
  }

  public static final class Destination {
    final VASSAL.build.module.Map map;
    final Point point;
    final boolean isDeck;
    final boolean noSnap;

    Destination(VASSAL.build.module.Map map, Point point, boolean isDeck, boolean noSnap) {
      this.map = map;
      this.point = point;
      this.isDeck = isDeck;
      this.noSnap = noSnap;
    }
  }

  // ==================== Side & Map Ownership Lookups ====================

  static List<String> getAllSides() {
    GameModule gm = GameModule.getGameModule();
    PlayerRoster roster = gm.getPlayerRoster();
    if (roster == null) return Collections.emptyList();
    List<String> sides = roster.getSides();
    return sides == null ? Collections.emptyList() : new ArrayList<>(sides);
  }

  static String resolveSideName(String raw) {
    if (raw == null || raw.trim().isEmpty()) return null;
    String n = PieceSerializer.normalizeKey(raw);
    List<String> sides = getAllSides();
    for (String s : sides) {
      if (PieceSerializer.normalizeKey(s).equals(n)) return s;
    }
    // Common singular/plural & adjective aliases (esp. Here I Stand)
    for (String s : sides) {
      String sn = PieceSerializer.normalizeKey(s);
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

  static String resolveHandSide(VASSAL.build.module.Map handMap) {
    String handSide = resolveSideName(handMap.getMapName());
    if (handSide == null) {
      List<String> owners = getPrivateMapOwners(handMap);
      if (!owners.isEmpty()) handSide = resolveSideName(owners.get(0));
    }
    return handSide;
  }

  static boolean isPrivateMap(VASSAL.build.module.Map map) {
    if (!(map instanceof PrivateMap)) return false;
    String vis = ((PrivateMap) map).getAttributeValueString("visible");
    return !"true".equalsIgnoreCase(vis);
  }

  static List<String> getPrivateMapOwners(VASSAL.build.module.Map map) {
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

  // ==================== Deck Rebinding & Map Repaint ====================

  static void rebindDrawPile(DrawPile dp, Deck liveDeck) {
    if (dp == null || liveDeck == null) return;
    Deck oldDeck = dp.getDeck();
    if (oldDeck == liveDeck) return;
    if (oldDeck != null) {
      oldDeck.removeListeners();
    }
    dp.setDeck(liveDeck);
    liveDeck.addListeners();
  }

  /**
   * VASSAL's Deck.mySetType() only calls DrawPile.setDeck(this) when !GameState.isGameStarted().
   * Loading a .vsav while a game is already running leaves DrawPile.getDeck() pointing at the
   * orphaned pre-load Deck instance. Resolve the live Deck placed on the DrawPile's map and
   * rebind the DrawPile + listeners if it drifted.
   */
  static Deck resolveLiveDeck(DrawPile dp) {
    if (dp == null) return null;
    VASSAL.build.module.Map m = dp.getMap();
    if (m != null) {
      String targetName = dp.getConfigureName();
      if (!PieceSerializer.isBlank(targetName)) {
        for (GamePiece top : m.getAllPieces()) {
          if (top instanceof Deck) {
            Deck candidate = (Deck) top;
            if (targetName.equals(candidate.getDeckName())) {
              rebindDrawPile(dp, candidate);
              return candidate;
            }
          }
        }
      }
    }
    return dp.getDeck();
  }

  static void rebindDrawPilesToLiveDecks() {
    for (VASSAL.build.module.Map m : getAllMaps()) {
      for (GamePiece top : m.getAllPieces()) {
        if (!(top instanceof Deck)) continue;
        Deck liveDeck = (Deck) top;
        String dn = liveDeck.getDeckName();
        if (PieceSerializer.isBlank(dn)) continue;
        rebindDrawPile(DrawPile.findDrawPile(dn), liveDeck);
      }
    }
  }

  static void repaintAllMaps() {
    for (VASSAL.build.module.Map m : getAllMaps()) {
      m.repaint();
    }
  }

  // ==================== Component Lookups ====================

  static List<VASSAL.build.module.Map> getAllMaps() {
    return GameModule.getGameModule().getAllDescendantComponentsOf(VASSAL.build.module.Map.class);
  }

  static VASSAL.build.module.Map findMapRequired(String name) {
    if (PieceSerializer.isBlank(name)) throw new HttpException(400, "Map name is required");
    String norm = PieceSerializer.normalizeKey(name);
    for (VASSAL.build.module.Map m : getAllMaps()) {
      if (m.getMapName().equals(name)) return m;
    }
    for (VASSAL.build.module.Map m : getAllMaps()) {
      if (PieceSerializer.normalizeKey(m.getMapName()).equals(norm)) return m;
    }
    // Check side aliases for PlayerHands (e.g. "Hapsburg" -> "Hapsburgs")
    String side = resolveSideName(name);
    if (side != null) {
      PlayerHand ph = findPlayerHand(side);
      if (ph != null) return ph;
    }
    throw new HttpException(404, "No map named '" + name + "'");
  }

  static PlayerHand findPlayerHand(String side) {
    String norm = PieceSerializer.normalizeKey(side);
    for (VASSAL.build.module.Map m : getAllMaps()) {
      if (!(m instanceof PlayerHand)) continue;
      if (PieceSerializer.normalizeKey(m.getMapName()).equals(norm)) return (PlayerHand) m;
      if (PieceSerializer.containsIgnoreCase(getPrivateMapOwners(m), side)) return (PlayerHand) m;
    }
    return null;
  }

  static GamePiece findPieceRequired(String id) {
    GamePiece p = GameModule.getGameModule().getGameState().getPieceForId(id);
    if (p == null) {
      throw new HttpException(404, "No piece found with id '" + id + "'");
    }
    return Decorator.getOutermost(p);
  }

  static DrawPile findDrawPileRequired(String name) {
    String norm = PieceSerializer.normalizeKey(name);
    List<DrawPile> all = GameModule.getGameModule().getAllDescendantComponentsOf(DrawPile.class);
    for (DrawPile dp : all) {
      if (name.equals(dp.getConfigureName())) return dp;
    }
    for (DrawPile dp : all) {
      if (PieceSerializer.normalizeKey(dp.getConfigureName()).equals(norm)) return dp;
    }
    throw new HttpException(404, "No DrawPile/Deck named '" + name + "'");
  }

  static DiceButton findDiceButtonRequired(String name) {
    String norm = PieceSerializer.normalizeKey(name);
    List<DiceButton> all = GameModule.getGameModule().getAllDescendantComponentsOf(DiceButton.class);
    for (DiceButton db : all) {
      if (name.equalsIgnoreCase(db.getConfigureName()) ||
          name.equalsIgnoreCase(db.getAttributeValueString("text")) ||
          PieceSerializer.normalizeKey(db.getConfigureName()).equals(norm)) {
        return db;
      }
    }
    throw new HttpException(404, "No DiceButton matching '" + name + "'");
  }

  static PieceSlot findPieceSlotRequired(String slotName, String paletteFilter) {
    String normSlot = PieceSerializer.normalizeKey(slotName);
    String normPal = PieceSerializer.isBlank(paletteFilter) ? null : PieceSerializer.normalizeKey(paletteFilter);
    GameModule gm = GameModule.getGameModule();
    PieceSlot ciMatch = null;
    for (PieceWindow pw : gm.getAllDescendantComponentsOf(PieceWindow.class)) {
      if (normPal != null && !PieceSerializer.normalizeKey(pw.getConfigureName()).equals(normPal)) continue;
      for (PieceSlot ps : pw.getAllDescendantComponentsOf(PieceSlot.class)) {
        if (slotName.equals(ps.getConfigureName())) return ps;
        if (ciMatch == null && PieceSerializer.normalizeKey(ps.getConfigureName()).equals(normSlot)) {
          ciMatch = ps;
        }
      }
    }
    if (ciMatch != null) return ciMatch;
    throw new HttpException(404, "No PieceSlot matching '" + slotName + "'");
  }

  static TurnTracker findTurnTracker() {
    List<TurnTracker> trackers = GameModule.getGameModule().getAllDescendantComponentsOf(TurnTracker.class);
    return trackers.isEmpty() ? null : trackers.get(0);
  }

  static String findOwningMapName(Buildable b) {
    Buildable cur = b;
    while (cur != null) {
      if (cur instanceof VASSAL.build.module.Map) return ((VASSAL.build.module.Map) cur).getMapName();
      if (cur instanceof AbstractBuildable) {
        cur = ((AbstractBuildable) cur).getAncestor();
      } else {
        break;
      }
    }
    return "module";
  }

  // ==================== Regions, Zones & Destinations ====================

  static List<RegionInfo> collectRegions(VASSAL.build.module.Map map) {
    List<RegionInfo> out = new ArrayList<>();
    for (Board b : map.getBoards()) {
      MapGrid grid = b.getGrid();
      collectRegionsFromGrid(grid, null, out);
    }
    return out;
  }

  static void collectRegionsFromGrid(MapGrid grid, String zoneName, List<RegionInfo> out) {
    if (grid instanceof RegionGrid) {
      RegionGrid rg = (RegionGrid) grid;
      List<RegionInfo> local = new ArrayList<>();
      for (Region r : rg.getRegionList().values()) {
        Point o = r.getOrigin();
        local.add(new RegionInfo(r.getName(), zoneName, o.x, o.y));
      }
      local.sort(Comparator.comparingInt((RegionInfo r) -> r.y)
          .thenComparingInt(r -> r.x)
          .thenComparing(r -> r.name != null ? r.name : ""));
      out.addAll(local);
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

  static List<ZoneInfo> collectZones(VASSAL.build.module.Map map) {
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

  static Destination resolveDestination(Map<String, Object> spec, VASSAL.build.module.Map defaultMap) {
    return resolveDestination(spec, defaultMap, null);
  }

  static Destination resolveDestination(
      Map<String, Object> spec, VASSAL.build.module.Map defaultMap, GamePiece movingPiece) {
    String deckName = Json.str(spec, "deck");
    if (!PieceSerializer.isBlank(deckName)) {
      DrawPile dp = findDrawPileRequired(deckName);
      Deck deck = resolveLiveDeck(dp);
      if (deck == null || deck.getMap() == null) {
        throw new HttpException(404, "Deck '" + deckName + "' is not placed on a map");
      }
      return new Destination(deck.getMap(), new Point(deck.getPosition()), true, true);
    }

    String mapName = Json.str(spec, "map");
    VASSAL.build.module.Map targetMap = !PieceSerializer.isBlank(mapName) ? findMapRequired(mapName) : defaultMap;
    if (targetMap == null) {
      targetMap = findMapRequired("Map");
    }

    String zoneName = Json.str(spec, "zone");
    String regionName = Json.str(spec, "region");
    if (PieceSerializer.isBlank(regionName)) regionName = Json.str(spec, "location");

    // Moves to Land/Naval Units without custom coordinates (or using legacy placeholder 200,200)
    // automatically route each counter to its canonical SetupStack / ForcePoolX,Y slot.
    boolean hasExplicitXY = spec.get("x") != null && spec.get("y") != null;
    if ("land/naval units".equals(PieceSerializer.normalizeKey(targetMap.getMapName()))
        && movingPiece != null
        && PieceSerializer.isBlank(zoneName)
        && PieceSerializer.isBlank(regionName)) {
      boolean isPlaceholderXY = hasExplicitXY
          && Json.integer(spec, "x", 0) == 200
          && Json.integer(spec, "y", 0) == 200;
      if (!hasExplicitXY || isPlaceholderXY) {
        ChitConsolidator.PoolSlotInfo slot = ChitConsolidator.resolveCanonicalPoolSlot(movingPiece);
        if (slot != null) {
          return new Destination(targetMap, new Point(slot.point), false, false);
        }
      }
    }

    // Explicit (x, y) coordinates always take precedence when provided (even alongside zone/region labels).
    if (hasExplicitXY) {
      int x = Json.integer(spec, "x", 0);
      int y = Json.integer(spec, "y", 0);
      return new Destination(targetMap, new Point(x, y), false, false);
    }
    if (!PieceSerializer.isBlank(regionName)) {
      String normRegion = PieceSerializer.normalizeKey(regionName);
      List<RegionInfo> regions = null;
      // When both zone and region/location are provided, filter by normalized zone first
      // so identically named regions in different zones (e.g. Power Cards tracks, Colonies) disambiguate.
      if (!PieceSerializer.isBlank(zoneName)) {
        String normZone = PieceSerializer.normalizeKey(zoneName);
        regions = collectRegions(targetMap);
        List<RegionInfo> exactZoneMatches = new ArrayList<>();
        List<RegionInfo> normZoneMatches = new ArrayList<>();
        for (RegionInfo ri : regions) {
          if (ri.zone != null && PieceSerializer.normalizeKey(ri.zone).equals(normZone)) {
            if (regionName.equals(ri.name)) {
              exactZoneMatches.add(ri);
            } else if (PieceSerializer.normalizeKey(ri.name).equals(normRegion)) {
              normZoneMatches.add(ri);
            }
          }
        }
        List<RegionInfo> zoneCandidates = !exactZoneMatches.isEmpty() ? exactZoneMatches : normZoneMatches;
        if (!zoneCandidates.isEmpty()) {
          RegionInfo chosen = pickOpenRegionSlot(targetMap, zoneCandidates, movingPiece);
          return new Destination(targetMap, new Point(chosen.x, chosen.y), false, false);
        }
      }
      // Collect all matching regions across targetMap so multi-box slots inside a single zone
      // (e.g. Map/Colonies England/France) pick the first open square top-to-bottom.
      if (regions == null) {
        regions = collectRegions(targetMap);
      }
      List<RegionInfo> exactMatches = new ArrayList<>();
      List<RegionInfo> normMatches = new ArrayList<>();
      for (RegionInfo ri : regions) {
        if (regionName.equals(ri.name)) {
          exactMatches.add(ri);
        } else if (PieceSerializer.normalizeKey(ri.name).equals(normRegion)) {
          normMatches.add(ri);
        }
      }
      if (exactMatches.size() > 1 && sameNonBlankZone(exactMatches)) {
        RegionInfo chosen = pickOpenRegionSlot(targetMap, exactMatches, movingPiece);
        return new Destination(targetMap, new Point(chosen.x, chosen.y), false, false);
      }
      if (exactMatches.size() == 1) {
        RegionInfo chosen = exactMatches.get(0);
        return new Destination(targetMap, new Point(chosen.x, chosen.y), false, false);
      }
      // Exact VASSAL Region lookup
      Region exact = targetMap.findRegion(regionName);
      if (exact != null) {
        return new Destination(targetMap, new Point(exact.getOrigin()), false, false);
      }
      // Normalized (case + diacritic insensitive) lookup
      if (normMatches.size() > 1 && sameNonBlankZone(normMatches)) {
        RegionInfo chosen = pickOpenRegionSlot(targetMap, normMatches, movingPiece);
        return new Destination(targetMap, new Point(chosen.x, chosen.y), false, false);
      }
      if (!normMatches.isEmpty()) {
        RegionInfo chosen = normMatches.get(0);
        return new Destination(targetMap, new Point(chosen.x, chosen.y), false, false);
      }
      // Fall back to Zone match on the same map (e.g., sea zones — do NOT snap to land!)
      for (ZoneInfo zi : collectZones(targetMap)) {
        if (PieceSerializer.normalizeKey(zi.name).equals(normRegion)) {
          return new Destination(targetMap, new Point(zi.cx, zi.cy), false, true);
        }
      }
      throw new HttpException(404,
          "No region or zone matching '" + regionName + "' on map '" + targetMap.getMapName() + "'");
    }

    if (!PieceSerializer.isBlank(zoneName)) {
      String norm = PieceSerializer.normalizeKey(zoneName);
      for (ZoneInfo zi : collectZones(targetMap)) {
        if (PieceSerializer.normalizeKey(zi.name).equals(norm)) {
          return new Destination(targetMap, new Point(zi.cx, zi.cy), false, true);
        }
      }
      throw new HttpException(404, "No zone matching '" + zoneName + "' on map '" + targetMap.getMapName() + "'");
    }

    if (targetMap instanceof PlayerHand) {
      // PlayerHand spreads pieces horizontally automatically
      return new Destination(targetMap, new Point(200, 300), false, true);
    }

    throw new HttpException(400,
        "Destination must specify 'region'/'location', 'zone', 'deck', 'x'+'y', or a PlayerHand 'map'");
  }

  private static boolean sameNonBlankZone(List<RegionInfo> matches) {
    if (matches.isEmpty()) return false;
    String first = matches.get(0).zone;
    if (PieceSerializer.isBlank(first)) return false;
    String normFirst = PieceSerializer.normalizeKey(first);
    for (int i = 1; i < matches.size(); i++) {
      String z = matches.get(i).zone;
      if (PieceSerializer.isBlank(z) || !PieceSerializer.normalizeKey(z).equals(normFirst)) {
        return false;
      }
    }
    return true;
  }

  /**
   * When multiple regions in the same zone share a name (e.g. Map/Colonies boxes for
   * England/France/Hapsburg), pick the least-occupied box in deterministic top-to-bottom
   * (y, x) order, ignoring {@code movingPiece} itself.
   */
  private static RegionInfo pickOpenRegionSlot(
      VASSAL.build.module.Map targetMap,
      List<RegionInfo> candidates,
      GamePiece movingPiece) {
    if (candidates.size() == 1) {
      return candidates.get(0);
    }
    List<RegionInfo> sorted = new ArrayList<>(candidates);
    sorted.sort(Comparator.comparingInt((RegionInfo r) -> r.y).thenComparingInt(r -> r.x));

    GamePiece movingOut = movingPiece != null ? Decorator.getOutermost(movingPiece) : null;
    String movingId = movingOut != null ? movingOut.getId() : null;
    int[] counts = new int[sorted.size()];

    for (GamePiece top : targetMap.getAllPieces()) {
      if (top instanceof Deck) continue;
      if (top instanceof Stack) {
        Stack s = (Stack) top;
        Point pos = s.getPosition();
        for (int i = 0; i < s.getPieceCount(); i++) {
          recordSlotOccupancy(Decorator.getOutermost(s.getPieceAt(i)), pos, movingOut, movingId, sorted, counts);
        }
      } else {
        GamePiece out = Decorator.getOutermost(top);
        recordSlotOccupancy(out, out.getPosition(), movingOut, movingId, sorted, counts);
      }
    }

    int bestIdx = 0;
    for (int i = 1; i < sorted.size(); i++) {
      if (counts[i] < counts[bestIdx]) {
        bestIdx = i;
      }
    }
    return sorted.get(bestIdx);
  }

  private static void recordSlotOccupancy(
      GamePiece piece,
      Point pos,
      GamePiece movingOut,
      String movingId,
      List<RegionInfo> slots,
      int[] counts) {
    if (piece == null || pos == null) return;
    if (piece == movingOut || (movingId != null && movingId.equals(piece.getId()))) return;
    if (PieceSerializer.isBlank(PieceSerializer.safeName(piece, false))) return;

    int bestIdx = -1;
    double bestDist = DUPLICATE_SLOT_RADIUS_PX;
    for (int i = 0; i < slots.size(); i++) {
      RegionInfo ri = slots.get(i);
      double d = Math.hypot(pos.x - ri.x, pos.y - ri.y);
      if (d <= bestDist) {
        bestDist = d;
        bestIdx = i;
      }
    }
    if (bestIdx >= 0) {
      counts[bestIdx] += 1;
    }
  }
}
