package vassalbridge.impl;

import VASSAL.build.GameModule;
import VASSAL.build.module.map.PieceCollection;
import VASSAL.build.module.map.StackMetrics;
import VASSAL.command.Command;
import VASSAL.command.MoveTracker;
import VASSAL.command.NullCommand;
import VASSAL.counters.Deck;
import VASSAL.counters.Decorator;
import VASSAL.counters.GamePiece;
import VASSAL.counters.KeyCommand;
import VASSAL.counters.Properties;
import VASSAL.counters.Stack;
import vassalbridge.impl.ChitConsolidator.ChitSpec;
import vassalbridge.impl.ChitConsolidator.ConsolidationResult;
import vassalbridge.impl.ChitConsolidator.PoolSlotInfo;
import vassalbridge.impl.DestinationResolver.RegionInfo;
import vassalbridge.impl.DestinationResolver.ZoneInfo;

import java.awt.Point;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Sorts and optionally consolidates movable, stackable pieces on VASSAL map tiles
 * (land spaces and sea zones) in deterministic visual bottom-to-top order without
 * firing movement reports or disturbing markers, decks, or non-board zones.
 */
public final class StackSorter {
  private static final double REGION_SNAP_RADIUS_PX = 120.0;
  private static final double MAX_BOARD_DIST_PX = 160.0;
  private static final double SEA_CONSOLIDATE_RADIUS_PX = 40.0;

  private static final int CAT_MARKER = 0;
  private static final int CAT_REFORMER = 1;
  private static final int CAT_NAVAL = 2;
  private static final int CAT_LAND = 3;

  private static final int LAND_LEADER = 3;

  private static final int NAVAL_SQUADRON = 0;
  private static final int NAVAL_CORSAIR = 1;
  private static final int NAVAL_LEADER = 2;

  private static final Set<String> LAND_HOME_ZONES = Set.of(
      "englandhome", "ottomanhome", "protgermany", "africa");

  private static final Set<String> EXCLUDED_ZONES = Set.of(
      "majorpowerdiplomacy", "diplomatic status", "turn track", "electorate display",
      "crossing atlantic", "colonies", "galleons", "new world conquests", "newworld",
      "ottoman piracy", "victory points", "vp track");

  static final Set<String> EXCLUDED_LAYERS = Set.of(
      "controlmarker", "map", "cards", "newworld");

  static final Set<String> REFORMER_NAMES = Set.of(
      "luther", "zwingli", "calvin", "cranmer");

  private static final Map<String, Integer> POWER_ORDER = buildPowerOrder();
  private static final Map<String, LeaderInfo> LEADER_TABLE = buildLeaderTable();

  @FunctionalInterface
  interface MapPieceConsumer {
    void accept(GamePiece piece, Stack parentStack, Point position);
  }

  private static final class LeaderInfo {
    final String owner;
    final int battle;
    final int command;
    final int piracy;
    final boolean naval;

    LeaderInfo(String owner, int battle, int command, int piracy, boolean naval) {
      this.owner = owner;
      this.battle = battle;
      this.command = command;
      this.piracy = piracy;
      this.naval = naval;
    }
  }

  static final class PieceEntry {
    final GamePiece piece;
    final Stack parentStack;
    final Point position;
    final String layerKey;
    final String hiddenBy;
    final String spaceName;
    final boolean sea;
    final boolean inSnapRadius;
    final Point regionOrigin;

    PieceEntry(
        GamePiece piece, Stack parentStack, Point position, String layerKey,
        String hiddenBy, String spaceName, boolean sea, boolean inSnapRadius, Point regionOrigin) {
      this.piece = piece;
      this.parentStack = parentStack;
      this.position = position;
      this.layerKey = layerKey;
      this.hiddenBy = hiddenBy;
      this.spaceName = spaceName;
      this.sea = sea;
      this.inSnapRadius = inSnapRadius;
      this.regionOrigin = regionOrigin;
    }
  }

  private static final class PieceSortKey {
    final int category;
    final int powerRank;
    final int subTypeRank;
    final int primaryRank;
    final int secondaryRank;
    final String displayName;
    final String pieceId;

    PieceSortKey(
        int category, int powerRank, int subTypeRank, int primaryRank,
        int secondaryRank, String displayName, String pieceId) {
      this.category = category;
      this.powerRank = powerRank;
      this.subTypeRank = subTypeRank;
      this.primaryRank = primaryRank;
      this.secondaryRank = secondaryRank;
      this.displayName = displayName;
      this.pieceId = pieceId;
    }
  }

  static final class SortCluster {
    final String spaceName;
    final String spaceController;
    final Point targetPoint;
    final List<PieceEntry> entries;

    SortCluster(
        String spaceName, String spaceController, Point targetPoint, List<PieceEntry> entries) {
      this.spaceName = spaceName;
      this.spaceController = spaceController;
      this.targetPoint = targetPoint;
      this.entries = entries;
    }
  }

  private static final class SortStats {
    int sortedStacks;
    int movedPieces;
    int consolidatedStacks;
    int consolidatedChitGroups;
    int chitsReduced;
    final Set<String> spaces = new LinkedHashSet<>();

    void absorbConsolidation(ConsolidationResult cr) {
      this.consolidatedChitGroups += cr.consolidatedChitGroups;
      this.chitsReduced += cr.chitsReduced;
      this.movedPieces += cr.movedPieces;
      this.spaces.addAll(cr.spaces);
    }
  }

  /**
   * Consolidates land troop chits (when enabled) and sorts movable stacks on {@code map}
   * according to {@code snap}, {@code dryRun}, {@code consolidate}, and {@code spaces}/{@code locations}.
   */
  public Map<String, Object> sortStacks(VASSAL.build.module.Map map, Map<String, Object> body) {
    boolean snap = Json.bool(body, "snap", true);
    boolean dryRun = Json.bool(body, "dryRun", false);
    boolean consolidate = Json.bool(body, "consolidate", true);
    Set<String> spaceFilter = parseSpaceFilter(body);

    VASSAL.build.module.Map poolMap = ChitConsolidator.findPoolMap(map, consolidate);

    StackMetrics metrics = map.getStackMetrics();
    if (metrics == null || !metrics.isStackingEnabled()) {
      return buildResponse(map.getMapName(), dryRun, new SortStats());
    }

    // Dedicated Force Pool stacking/normalization when targeting Land/Naval Units directly
    if ("land/naval units".equals(PieceSerializer.normalizeKey(map.getMapName()))) {
      SortStats poolStats = new SortStats();
      Command poolCmd = sortForcePool(map, metrics, spaceFilter, dryRun, poolStats);
      if (!dryRun && poolCmd != null && !poolCmd.isNull()) {
        GameModule.getGameModule().sendAndLog(poolCmd);
        map.repaint();
      }
      return buildResponse(map.getMapName(), dryRun, poolStats);
    }

    Map<String, RegionInfo> landRegions = new LinkedHashMap<>();
    for (RegionInfo ri : DestinationResolver.collectRegions(map)) {
      if (isExcludedNonBoardZone(ri.zone)) continue;
      landRegions.putIfAbsent(PieceSerializer.normalizeKey(ri.name), ri);
    }

    Map<String, ZoneInfo> seaZones = new LinkedHashMap<>();
    for (ZoneInfo zi : DestinationResolver.collectZones(map)) {
      String normZone = PieceSerializer.normalizeKey(zi.name);
      if (isExcludedNonBoardZone(zi.name) || LAND_HOME_ZONES.contains(normZone)) continue;
      seaZones.putIfAbsent(normZone, zi);
    }

    Map<String, String> keyControllers = new HashMap<>();
    Map<String, String> hexControllers = new HashMap<>();
    List<PieceEntry> eligible = collectEligiblePieces(
        map, snap, landRegions, seaZones, spaceFilter, keyControllers, hexControllers);

    Map<String, String> spaceControllers = new HashMap<>(hexControllers);
    spaceControllers.putAll(keyControllers);

    List<SortCluster> clusters = buildClusters(eligible, snap, spaceControllers);

    SortStats stats = new SortStats();
    ConsolidationResult consolidation =
        ChitConsolidator.consolidateClusters(map, poolMap, clusters, dryRun);
    stats.absorbConsolidation(consolidation);

    Command batch = new NullCommand();
    if (!consolidation.command.isNull()) {
      batch = batch.append(consolidation.command);
    }

    for (SortCluster cluster : clusters) {
      Command c = applyClusterSort(map, metrics, cluster, dryRun, stats, consolidation);
      if (c != null && !c.isNull()) {
        batch = batch.append(c);
      }
    }

    if ("map".equals(PieceSerializer.normalizeKey(map.getMapName()))
        && (spaceFilter == null || spaceFilter.contains("colonies"))) {
      Command colonyCmd = sortColonyBoxes(map, dryRun, stats);
      if (colonyCmd != null && !colonyCmd.isNull()) {
        batch = batch.append(colonyCmd);
      }
    }

    boolean anyPoolTidy = false;
    VASSAL.build.module.Map tidyPoolMap = null;
    if ("map".equals(PieceSerializer.normalizeKey(map.getMapName()))
        && (spaceFilter == null
            || spaceFilter.contains("pool")
            || spaceFilter.contains("force pool")
            || spaceFilter.contains("land/naval units"))) {
      tidyPoolMap = poolMap != null ? poolMap : ChitConsolidator.findPoolMap(map, true);
      if (tidyPoolMap != null) {
        StackMetrics poolMetrics = tidyPoolMap.getStackMetrics();
        if (poolMetrics != null && poolMetrics.isStackingEnabled()) {
          int movedBefore = stats.movedPieces;
          Command poolCmd = sortForcePool(tidyPoolMap, poolMetrics, null, dryRun, stats);
          if (stats.movedPieces > movedBefore || (poolCmd != null && !poolCmd.isNull())) {
            anyPoolTidy = true;
            stats.spaces.add("Land/Naval Units");
            if (poolCmd != null && !poolCmd.isNull()) {
              batch = batch.append(poolCmd);
            }
          }
        }
      }
    }

    if (!dryRun && !batch.isNull()) {
      GameModule.getGameModule().sendAndLog(batch);
      map.repaint();
      if (poolMap != null && consolidation.anyPoolChange) {
        poolMap.repaint();
      }
      if (tidyPoolMap != null && anyPoolTidy && tidyPoolMap != poolMap) {
        tidyPoolMap.repaint();
      } else if (tidyPoolMap != null && anyPoolTidy && !consolidation.anyPoolChange) {
        tidyPoolMap.repaint();
      }
    }

    return buildResponse(map.getMapName(), dryRun, stats);
  }

  private static Map<String, Object> buildResponse(
      String mapName, boolean dryRun, SortStats stats) {
    Map<String, Object> out = new LinkedHashMap<>();
    out.put("ok", true);
    out.put("map", mapName);
    if (dryRun) {
      out.put("dryRun", true);
    }
    out.put("sortedStacks", stats.sortedStacks);
    out.put("movedPieces", stats.movedPieces);
    out.put("consolidatedStacks", stats.consolidatedStacks);
    out.put("consolidatedChitGroups", stats.consolidatedChitGroups);
    out.put("chitsReduced", stats.chitsReduced);
    out.put("spaces", new ArrayList<>(stats.spaces));
    return out;
  }

  private static Set<String> parseSpaceFilter(Map<String, Object> body) {
    Object raw = body.get("spaces");
    if (raw == null) raw = body.get("locations");
    if (raw == null) return null;

    Set<String> filter = new LinkedHashSet<>();
    if (raw instanceof Iterable<?>) {
      for (Object item : (Iterable<?>) raw) {
        if (item != null) {
          String norm = PieceSerializer.normalizeKey(String.valueOf(item));
          if (!norm.isEmpty()) filter.add(norm);
        }
      }
    } else {
      for (String part : String.valueOf(raw).split(",")) {
        String norm = PieceSerializer.normalizeKey(part);
        if (!norm.isEmpty()) filter.add(norm);
      }
    }
    return filter.isEmpty() ? null : filter;
  }

  static void forEachMapPiece(VASSAL.build.module.Map map, MapPieceConsumer consumer) {
    for (GamePiece top : map.getAllPieces()) {
      if (top instanceof Deck) continue;
      if (top instanceof Stack) {
        Stack s = (Stack) top;
        Point stackPos = new Point(s.getPosition());
        for (int i = 0; i < s.getPieceCount(); i++) {
          consumer.accept(Decorator.getOutermost(s.getPieceAt(i)), s, stackPos);
        }
      } else {
        GamePiece p = Decorator.getOutermost(top);
        consumer.accept(p, null, new Point(p.getPosition()));
      }
    }
  }

  private static List<PieceEntry> collectEligiblePieces(
      VASSAL.build.module.Map map,
      boolean snap,
      Map<String, RegionInfo> landRegions,
      Map<String, ZoneInfo> seaZones,
      Set<String> spaceFilter,
      Map<String, String> keyControllers,
      Map<String, String> hexControllers) {
    List<PieceEntry> entries = new ArrayList<>();
    forEachMapPiece(map, (p, parentStack, pos) -> considerPiece(
        p, parentStack, pos, map, snap, landRegions, seaZones,
        spaceFilter, keyControllers, hexControllers, entries));
    return entries;
  }

  private static void considerPiece(
      GamePiece p,
      Stack parentStack,
      Point pos,
      VASSAL.build.module.Map map,
      boolean snap,
      Map<String, RegionInfo> landRegions,
      Map<String, ZoneInfo> seaZones,
      Set<String> spaceFilter,
      Map<String, String> keyControllers,
      Map<String, String> hexControllers,
      List<PieceEntry> out) {
    if (p == null) return;
    String zone = PieceSerializer.strProp(p, "CurrentZone");
    String loc = PieceSerializer.strProp(p, "LocationName");
    if (isExcludedNonBoardZone(zone)) return;

    String normLoc = PieceSerializer.normalizeKey(loc);
    String normZone = PieceSerializer.normalizeKey(zone);
    String basicName = getBasicName(p);
    String normBasic = PieceSerializer.normalizeKey(basicName);
    boolean isKeyMarker = normBasic.contains("key");
    boolean hasStatus = hasStatusProperty(p);

    RegionInfo region = landRegions.get(normLoc);
    if (region != null) {
      if (isKeyMarker) {
        String power = inferPowerFromKey(p, basicName);
        if (power != null) keyControllers.putIfAbsent(normLoc, power);
      } else if (hasStatus) {
        String power = inferPowerFromStatus(p);
        if (power != null) hexControllers.putIfAbsent(normLoc, power);
      }
    }

    if (isGloballyExcludedPiece(p, isKeyMarker, hasStatus)) return;

    String layer = PieceSerializer.strProp(p, "Layer");
    String normLayer = PieceSerializer.normalizeKey(layer);
    if (EXCLUDED_LAYERS.contains(normLayer)) return;

    String hiddenBy = Boolean.TRUE.equals(p.getProperty(Properties.INVISIBLE_TO_ME))
        || Boolean.TRUE.equals(p.getProperty(Properties.INVISIBLE_TO_OTHERS))
        ? String.valueOf(p.getProperty(Properties.HIDDEN_BY))
        : "";
    String mergeLayerKey = resolveMergeLayerKey(map, p, normLayer) + "|" + hiddenBy;

    // Sea zones take precedence when CurrentZone (or fallback LocationName) matches a sea zone
    ZoneInfo sea = seaZones.get(normZone);
    if (sea == null && PieceSerializer.isBlank(zone)) {
      sea = seaZones.get(normLoc);
    }
    if (sea != null) {
      if (spaceFilter != null && !spaceFilter.contains(PieceSerializer.normalizeKey(sea.name))) {
        return;
      }
      out.add(new PieceEntry(
          p, parentStack, pos, mergeLayerKey, hiddenBy, sea.name, true, false, null));
      return;
    }

    if (region != null) {
      if (spaceFilter != null && !spaceFilter.contains(PieceSerializer.normalizeKey(region.name))) {
        return;
      }
      double dist = Math.hypot(pos.x - region.x, pos.y - region.y);
      if (dist > MAX_BOARD_DIST_PX) return;
      boolean inSnap = snap && dist <= REGION_SNAP_RADIUS_PX;
      out.add(new PieceEntry(
          p, parentStack, pos, mergeLayerKey, hiddenBy, region.name, false,
          inSnap, new Point(region.x, region.y)));
      return;
    }

    // Auxiliary maps without Regions/Zones: sort existing stacks in place unless filtered out
    if (landRegions.isEmpty() && seaZones.isEmpty() && parentStack != null) {
      String tileLabel = !PieceSerializer.isBlank(loc)
          ? loc : (!PieceSerializer.isBlank(zone) ? zone : map.getMapName());
      if (spaceFilter != null && !spaceFilter.contains(PieceSerializer.normalizeKey(tileLabel))) {
        return;
      }
      out.add(new PieceEntry(
          p, parentStack, pos, mergeLayerKey, hiddenBy, tileLabel, false, false, null));
    }
  }

  private static String resolveMergeLayerKey(
      VASSAL.build.module.Map map, GamePiece p, String normLayer) {
    PieceCollection pc = map.getPieceCollection();
    if (pc != null) {
      try {
        Method m = pc.getClass().getMethod("getLayerForPiece", GamePiece.class);
        Object idx = m.invoke(pc, p);
        if (idx != null) return "L" + idx + ":" + normLayer;
      } catch (Exception ignored) {}
    }
    return normLayer;
  }

  private static List<SortCluster> buildClusters(
      List<PieceEntry> eligible,
      boolean snap,
      Map<String, String> spaceControllers) {
    List<SortCluster> clusters = new ArrayList<>();

    // 1. Land snapped clusters: (normRegionName + "|" + layerKey) -> region origin
    Map<String, List<PieceEntry>> landSnapped = new LinkedHashMap<>();
    // 2. Sea zone layer buckets (for 40px proximity clustering when snap=true)
    Map<String, List<PieceEntry>> seaBuckets = new LinkedHashMap<>();
    // 3. Unsnapped existing stacks (snap=false, or land pieces at 120..160px)
    Map<String, List<PieceEntry>> inPlaceStacks = new LinkedHashMap<>();

    for (PieceEntry e : eligible) {
      if (e.sea && snap) {
        String key = PieceSerializer.normalizeKey(e.spaceName) + "|" + e.layerKey;
        seaBuckets.computeIfAbsent(key, k -> new ArrayList<>()).add(e);
      } else if (!e.sea && e.inSnapRadius) {
        String key = PieceSerializer.normalizeKey(e.spaceName) + "|" + e.layerKey;
        landSnapped.computeIfAbsent(key, k -> new ArrayList<>()).add(e);
      } else if (e.parentStack != null && e.parentStack.getPieceCount() >= 2) {
        String key = e.parentStack.getId() + "|" + e.layerKey;
        inPlaceStacks.computeIfAbsent(key, k -> new ArrayList<>()).add(e);
      }
    }

    for (List<PieceEntry> group : landSnapped.values()) {
      PieceEntry first = group.get(0);
      String ctrl = spaceControllers.get(PieceSerializer.normalizeKey(first.spaceName));
      clusters.add(new SortCluster(first.spaceName, ctrl, first.regionOrigin, group));
    }

    for (List<PieceEntry> bucket : seaBuckets.values()) {
      clusterSeaBucket(bucket, clusters);
    }

    for (List<PieceEntry> group : inPlaceStacks.values()) {
      if (group.size() < 2) continue;
      PieceEntry first = group.get(0);
      String ctrl = first.sea
          ? null : spaceControllers.get(PieceSerializer.normalizeKey(first.spaceName));
      clusters.add(new SortCluster(first.spaceName, ctrl, first.position, group));
    }

    return clusters;
  }

  private static void clusterSeaBucket(List<PieceEntry> bucket, List<SortCluster> out) {
    int n = bucket.size();
    boolean[] visited = new boolean[n];
    for (int i = 0; i < n; i++) {
      if (visited[i]) continue;
      List<PieceEntry> comp = new ArrayList<>();
      List<Integer> queue = new ArrayList<>();
      visited[i] = true;
      queue.add(i);
      for (int q = 0; q < queue.size(); q++) {
        PieceEntry cur = bucket.get(queue.get(q));
        comp.add(cur);
        for (int j = 0; j < n; j++) {
          if (visited[j]) continue;
          PieceEntry cand = bucket.get(j);
          double dist = Math.hypot(
              cur.position.x - cand.position.x, cur.position.y - cand.position.y);
          if (dist <= SEA_CONSOLIDATE_RADIUS_PX) {
            visited[j] = true;
            queue.add(j);
          }
        }
      }
      Point anchor = pickSeaAnchorPosition(comp);
      out.add(new SortCluster(comp.get(0).spaceName, null, anchor, comp));
    }
  }

  private static Point pickSeaAnchorPosition(List<PieceEntry> comp) {
    PieceEntry best = comp.get(0);
    int bestCount = best.parentStack != null ? best.parentStack.getPieceCount() : 1;
    for (int i = 1; i < comp.size(); i++) {
      PieceEntry e = comp.get(i);
      int count = e.parentStack != null ? e.parentStack.getPieceCount() : 1;
      if (count > bestCount) {
        best = e;
        bestCount = count;
      }
    }
    return best.position;
  }

  private static Command applyClusterSort(
      VASSAL.build.module.Map map,
      StackMetrics metrics,
      SortCluster cluster,
      boolean dryRun,
      SortStats stats,
      ConsolidationResult consolidation) {
    List<PieceEntry> entries = cluster.entries;
    if (entries.isEmpty()) return null;

    Map<GamePiece, PieceSortKey> keys = new HashMap<>(entries.size() * 2);
    Map<GamePiece, PieceEntry> entryByPiece = new HashMap<>(entries.size() * 2);
    List<GamePiece> sorted = new ArrayList<>(entries.size());
    Set<String> sourceGroups = new HashSet<>();
    for (PieceEntry e : entries) {
      keys.put(e.piece, classifyPiece(
          e.piece, cluster.spaceController,
          consolidation.virtualLandKinds, consolidation.virtualDenoms));
      entryByPiece.put(e.piece, e);
      sorted.add(e.piece);
      if (e.parentStack != null) {
        sourceGroups.add("S:" + e.parentStack.getId());
      } else {
        sourceGroups.add("P:" + e.position.x + "," + e.position.y);
      }
    }

    sorted.sort(pieceComparator(keys));
    Point target = cluster.targetPoint;

    if (sorted.size() == 1) {
      PieceEntry onlyEntry = entryByPiece.get(sorted.get(0));
      if (onlyEntry.position.equals(target)) {
        return null;
      }
      stats.movedPieces += 1;
      stats.spaces.add(cluster.spaceName);
      return dryRun ? null : map.placeAt(onlyEntry.piece, target);
    }

    // Check if already a single stack in exact sorted order at targetPoint
    PieceEntry firstEntry = entryByPiece.get(sorted.get(0));
    Stack firstParent = firstEntry.parentStack;
    if (firstParent != null && firstEntry.position.equals(target)) {
      List<GamePiece> currentOrder = stackPiecesExcluding(firstParent, consolidation.replacedOut);
      if (currentOrder.size() == sorted.size()) {
        boolean alreadySorted = true;
        for (int i = 0; i < sorted.size(); i++) {
          if (currentOrder.get(i) != sorted.get(i)) {
            alreadySorted = false;
            break;
          }
        }
        if (alreadySorted) {
          return null;
        }
      }
    }

    stats.sortedStacks += 1;
    if (sourceGroups.size() > 1) {
      stats.consolidatedStacks += (sourceGroups.size() - 1);
    }
    stats.spaces.add(cluster.spaceName);

    Stack anchorStack = findCleanAnchorStack(entries, sorted, target, consolidation.replacedOut);
    if (anchorStack != null) {
      return reorderIntoAnchorStack(
          map, metrics, anchorStack, sorted, dryRun, stats, consolidation.replacedOut);
    }
    return buildFreshStackAtTarget(map, metrics, sorted, entryByPiece, target, dryRun, stats);
  }

  private static List<GamePiece> stackPiecesExcluding(Stack s, Set<GamePiece> replacedOut) {
    List<GamePiece> out = new ArrayList<>(s.getPieceCount());
    for (int i = 0; i < s.getPieceCount(); i++) {
      GamePiece gp = Decorator.getOutermost(s.getPieceAt(i));
      if (replacedOut == null || !replacedOut.contains(gp)) {
        out.add(gp);
      }
    }
    return out;
  }

  private static Stack findCleanAnchorStack(
      List<PieceEntry> entries, List<GamePiece> sorted, Point target, Set<GamePiece> replacedOut) {
    Set<GamePiece> clusterSet = new HashSet<>(sorted);
    Stack best = null;
    int bestCount = 0;
    for (PieceEntry e : entries) {
      Stack s = e.parentStack;
      if (s == null || !e.position.equals(target)) continue;
      List<GamePiece> active = stackPiecesExcluding(s, replacedOut);
      if (best != null && active.size() <= bestCount) continue;
      boolean clean = !active.isEmpty();
      for (GamePiece gp : active) {
        if (!clusterSet.contains(gp)) {
          clean = false;
          break;
        }
      }
      if (clean) {
        best = s;
        bestCount = active.size();
      }
    }
    return best;
  }

  private static Command reorderIntoAnchorStack(
      VASSAL.build.module.Map map,
      StackMetrics metrics,
      Stack anchorStack,
      List<GamePiece> sorted,
      boolean dryRun,
      SortStats stats,
      Set<GamePiece> replacedOut) {
    Command cmd = new NullCommand();
    List<GamePiece> sim = dryRun ? stackPiecesExcluding(anchorStack, replacedOut) : null;

    GamePiece bottom = sorted.get(0);
    boolean bottomInPlace = dryRun
        ? (!sim.isEmpty() && sim.get(0) == bottom)
        : (anchorStack.getPieceCount() > 0 && anchorStack.getPieceAt(0) == bottom);
    if (!bottomInPlace) {
      if (dryRun) {
        sim.remove(bottom);
        sim.add(0, bottom);
      } else {
        MoveTracker mt = new MoveTracker(bottom);
        anchorStack.insert(bottom, 0);
        GameModule.getGameModule().getIndexManager().pieceMoved(bottom, map);
        cmd = cmd.append(mt.getMoveCommand());
      }
      stats.movedPieces += 1;
    }

    for (int i = 1; i < sorted.size(); i++) {
      GamePiece prev = sorted.get(i - 1);
      GamePiece cur = sorted.get(i);
      boolean inPlace = dryRun
          ? (i < sim.size() && sim.get(i) == cur && sim.get(i - 1) == prev)
          : (i < anchorStack.getPieceCount()
              && anchorStack.getPieceAt(i) == cur
              && anchorStack.getPieceAt(i - 1) == prev);
      if (!inPlace) {
        if (dryRun) {
          sim.remove(cur);
          int prevIdx = sim.indexOf(prev);
          sim.add(prevIdx + 1, cur);
        } else {
          cmd = cmd.append(metrics.merge(prev, cur));
        }
        stats.movedPieces += 1;
      }
    }
    return cmd;
  }

  private static Command buildFreshStackAtTarget(
      VASSAL.build.module.Map map,
      StackMetrics metrics,
      List<GamePiece> sorted,
      Map<GamePiece, PieceEntry> entryByPiece,
      Point target,
      boolean dryRun,
      SortStats stats) {
    Command cmd = new NullCommand();
    PieceEntry bottomEntry = entryByPiece.get(sorted.get(0));
    boolean bottomStandaloneAtTarget =
        bottomEntry.parentStack == null && bottomEntry.position.equals(target);
    if (!bottomStandaloneAtTarget) {
      if (!dryRun) {
        cmd = cmd.append(map.placeAt(bottomEntry.piece, target));
      }
      stats.movedPieces += 1;
    }
    for (int i = 1; i < sorted.size(); i++) {
      if (!dryRun) {
        cmd = cmd.append(metrics.merge(sorted.get(i - 1), sorted.get(i)));
      }
      stats.movedPieces += 1;
    }
    return cmd;
  }

  private static Comparator<GamePiece> pieceComparator(Map<GamePiece, PieceSortKey> keys) {
    return (a, b) -> {
      PieceSortKey ka = keys.get(a);
      PieceSortKey kb = keys.get(b);
      int cmp = Integer.compare(ka.category, kb.category);
      if (cmp != 0) return cmp;
      cmp = Integer.compare(ka.powerRank, kb.powerRank);
      if (cmp != 0) return cmp;
      cmp = Integer.compare(ka.subTypeRank, kb.subTypeRank);
      if (cmp != 0) return cmp;
      cmp = Integer.compare(ka.primaryRank, kb.primaryRank);
      if (cmp != 0) return cmp;
      cmp = Integer.compare(ka.secondaryRank, kb.secondaryRank);
      if (cmp != 0) return cmp;
      cmp = ka.displayName.compareToIgnoreCase(kb.displayName);
      if (cmp != 0) return cmp;
      cmp = ka.displayName.compareTo(kb.displayName);
      if (cmp != 0) return cmp;
      return ka.pieceId.compareTo(kb.pieceId);
    };
  }

  private static PieceSortKey classifyPiece(
      GamePiece p,
      String spaceController,
      Map<GamePiece, Integer> virtualLandKinds,
      Map<GamePiece, Integer> virtualDenoms) {
    String layer = PieceSerializer.normalizeKey(PieceSerializer.strProp(p, "Layer"));
    String basicName = getBasicName(p);
    String normBasic = PieceSerializer.normalizeKey(basicName);
    String shipType = resolveShipTypeProp(p);
    String unitType = resolveUnitTypeProp(p);
    String displayName = resolveDisplayName(p, shipType, basicName);
    String normDisplay = PieceSerializer.normalizeKey(displayName);
    String id = p.getId() != null ? p.getId() : "";

    // Reformers
    if ("reformer".equals(layer) || REFORMER_NAMES.contains(normBasic)) {
      return new PieceSortKey(CAT_REFORMER, 0, 0, 0, 0, displayName, id);
    }

    // Naval units & naval leaders
    LeaderInfo leader = lookupLeader(normBasic, normDisplay);
    boolean isNaval = "navalunit".equals(layer)
        || !PieceSerializer.isBlank(shipType)
        || (leader != null && leader.naval)
        || normDisplay.contains("squadron")
        || normDisplay.contains("corsair");
    if (isNaval) {
      if (leader != null && leader.naval) {
        String owner = resolveLeaderOwner(p, leader);
        return new PieceSortKey(
            CAT_NAVAL, powerRank(owner, spaceController), NAVAL_LEADER,
            leader.battle, leader.piracy, displayName, id);
      }
      String label = !PieceSerializer.isBlank(shipType) ? shipType : displayName;
      String normLabel = PieceSerializer.normalizeKey(label);
      int sub = normLabel.contains("corsair") ? NAVAL_CORSAIR : NAVAL_SQUADRON;
      String owner = inferPowerFromText(normLabel);
      return new PieceSortKey(CAT_NAVAL, powerRank(owner, spaceController), sub, 0, 0, displayName, id);
    }

    // Land units & army leaders
    boolean isLand = "landunit".equals(layer)
        || !PieceSerializer.isBlank(unitType)
        || p.getProperty("Captured") != null
        || (leader != null && !leader.naval)
        || normDisplay.contains("regular")
        || normDisplay.contains("mercenar")
        || normDisplay.contains("cavalry")
        || normDisplay.contains("knights of st");
    if (isLand) {
      if (leader != null || p.getProperty("Captured") != null) {
        String owner = leader != null ? resolveLeaderOwner(p, leader) : inferPowerFromText(normDisplay);
        int battle = leader != null ? leader.battle : 0;
        int cmd = leader != null ? leader.command : 6;
        return new PieceSortKey(
            CAT_LAND, powerRank(owner, spaceController), LAND_LEADER, battle, cmd, displayName, id);
      }
      ChitSpec spec = ChitConsolidator.extractChitSpec(
          p, basicName, unitType, displayName, virtualLandKinds, virtualDenoms);
      int sortDenom = spec.knights ? -1 : -(spec.denom > 0 ? spec.denom : 1);
      return new PieceSortKey(
          CAT_LAND, powerRank(spec.power, spaceController), spec.landKind, sortDenom, 0, displayName, id);
    }

    // Misc space markers (Fortress, Jesuit University, Pirate Haven, Unrest, etc.)
    int markerSub = 4;
    if (normBasic.contains("fortress") || normDisplay.contains("fortress")) markerSub = 0;
    else if (normBasic.contains("pirate haven") || normDisplay.contains("pirate haven")) markerSub = 1;
    else if (normBasic.contains("jesuit") || normDisplay.contains("jesuit")) markerSub = 2;
    else if (normBasic.contains("unrest") || normDisplay.contains("unrest")) markerSub = 3;
    return new PieceSortKey(CAT_MARKER, 0, markerSub, 0, 0, displayName, id);
  }

  static String resolveShipTypeProp(GamePiece p) {
    return firstNonBlank(
        PieceSerializer.strProp(p, "ShipType_Name"),
        PieceSerializer.strProp(p, "ShipType"));
  }

  static String resolveUnitTypeProp(GamePiece p) {
    return firstNonBlank(
        firstNonBlank(PieceSerializer.strProp(p, "Type_Name"), PieceSerializer.strProp(p, "Type")),
        firstNonBlank(PieceSerializer.strProp(p, "Flip_Name"), PieceSerializer.strProp(p, "Flip")));
  }

  static String resolveDisplayName(GamePiece p, String shipType, String basicName) {
    String rawName = PieceSerializer.safeName(p, false);
    String displayName = !PieceSerializer.isBlank(shipType)
        ? shipType
        : ((!PieceSerializer.isBlank(rawName) && !"None".equals(rawName)) ? rawName : basicName);
    return displayName != null ? displayName : "";
  }

  static boolean isGloballyExcludedPiece(
      GamePiece p, boolean isKeyMarker, boolean hasStatus) {
    if (Boolean.TRUE.equals(p.getProperty(Properties.NON_MOVABLE))) return true;
    if (Boolean.TRUE.equals(p.getProperty(Properties.NO_STACK))) return true;
    if (isKeyMarker || hasStatus) return true;
    if (PieceSerializer.isHandPlaceholderPiece(p)) return true;
    return "1".equals(PieceSerializer.strProp(p, "Card"))
        || "1".equals(PieceSerializer.strProp(p, "Home"));
  }

  private static String resolveLeaderOwner(GamePiece p, LeaderInfo leader) {
    String allegiance = PieceSerializer.strProp(p, "Allegiance");
    if (!PieceSerializer.isBlank(allegiance)) {
      String inferred = inferPowerFromText(PieceSerializer.normalizeKey(allegiance));
      if (inferred != null) return inferred;
    }
    return leader.owner;
  }

  private static int powerRank(String owner, String spaceController) {
    if (owner == null) return 99;
    if (spaceController != null && spaceController.equals(owner)) return 0;
    return POWER_ORDER.getOrDefault(owner, 99);
  }

  static boolean isKnownLeader(String normBasic, String normDisplay) {
    return lookupLeader(normBasic, normDisplay) != null;
  }

  private static LeaderInfo lookupLeader(String normBasic, String normDisplay) {
    LeaderInfo info = LEADER_TABLE.get(normBasic);
    return info != null ? info : LEADER_TABLE.get(normDisplay);
  }

  private static boolean isExcludedNonBoardZone(String zone) {
    if (PieceSerializer.isBlank(zone)) return false;
    String n = PieceSerializer.normalizeKey(zone);
    if (EXCLUDED_ZONES.contains(n)) return true;
    return n.startsWith("pregnancy chart") || n.endsWith("bonus vp") || n.endsWith(" keys");
  }

  static boolean hasStatusProperty(GamePiece p) {
    return p.getProperty("Status") != null
        || p.getProperty("Status_Name") != null
        || p.getProperty("Status_Level") != null;
  }

  private static String inferPowerFromKey(GamePiece p, String basicName) {
    String propPower = PieceSerializer.strProp(p, "Power");
    if (!PieceSerializer.isBlank(propPower)) {
      String pNorm = inferPowerFromText(PieceSerializer.normalizeKey(propPower));
      if (pNorm != null) return pNorm;
    }
    if (!PieceSerializer.isBlank(basicName)) {
      String stripped = PieceSerializer.normalizeKey(basicName.replace("Key", "").replace("key", ""));
      return inferPowerFromText(stripped);
    }
    return null;
  }

  private static String inferPowerFromStatus(GamePiece p) {
    String raw = firstNonBlank(
        PieceSerializer.strProp(p, "Status_Level"),
        PieceSerializer.strProp(p, "Status"));
    if (PieceSerializer.isBlank(raw)) return null;
    try {
      int st = Integer.parseInt(raw.trim());
      switch (st % 10) {
        case 1: return "Ottoman";
        case 2: return "Hapsburgs";
        case 3: return "England";
        case 4: return "France";
        case 5: return "Papacy";
        case 6: return "Protestant";
        case 7: return "Independent";
        default: return null;
      }
    } catch (NumberFormatException e) {
      return null;
    }
  }

  static String inferPowerFromText(String normText) {
    if (PieceSerializer.isBlank(normText)) return null;
    if (normText.contains("ottoman")) return "Ottoman";
    if (normText.contains("hapsburg") || normText.contains("habsburg")) return "Hapsburgs";
    if (normText.contains("england") || normText.contains("english")) return "England";
    if (normText.contains("france") || normText.contains("french")) return "France";
    if (normText.contains("papacy") || normText.contains("papal")) return "Papacy";
    if (normText.contains("protestant")) return "Protestant";
    if (normText.contains("hungar")) return "Hungary";
    if (normText.contains("scot")) return "Scotland";
    if (normText.contains("venice") || normText.contains("venetian")) return "Venice";
    if (normText.contains("genoa") || normText.contains("genoese")) return "Genoa";
    if (normText.contains("independent")) return "Independent";
    return null;
  }

  // ==================== Force Pool (Land/Naval Units) Tidying ====================

  private static final class PoolEntry {
    final GamePiece piece;
    final Stack parentStack;
    final Point position;
    final PoolSlotInfo slot;
    final String displayName;
    final String pieceId;
    final List<KeyCommand> normalizeCmds;

    PoolEntry(
        GamePiece piece, Stack parentStack, Point position, PoolSlotInfo slot,
        String displayName, String pieceId, List<KeyCommand> normalizeCmds) {
      this.piece = piece;
      this.parentStack = parentStack;
      this.position = position;
      this.slot = slot;
      this.displayName = displayName;
      this.pieceId = pieceId;
      this.normalizeCmds = normalizeCmds;
    }
  }

  /**
   * Restores all recognized land and naval counters on {@code Land/Naval Units} to their
   * canonical SetupStack / {@code ForcePoolX,ForcePoolY} stacks and resets base pool faces
   * (Regulars, Squadron, unloaned, horizontal, base minor denomination) without chat spam.
   */
  private static Command sortForcePool(
      VASSAL.build.module.Map poolMap,
      StackMetrics metrics,
      Set<String> powerFilter,
      boolean dryRun,
      SortStats stats) {
    Map<Point, List<PoolEntry>> groups = new LinkedHashMap<>();
    Map<Point, Set<GamePiece>> allPiecesAtPoint = new HashMap<>();

    forEachMapPiece(poolMap, (p, parentStack, pos) -> {
      if (p == null || pos == null) return;
      allPiecesAtPoint.computeIfAbsent(new Point(pos), k -> new HashSet<>()).add(p);

      PoolSlotInfo slot = ChitConsolidator.resolveCanonicalPoolSlot(p);
      if (slot == null) return;
      if (powerFilter != null && !matchesPoolFilter(slot.power, powerFilter)) return;

      String disp = PieceSerializer.safeName(p, false);
      String pid = p.getId() != null ? p.getId() : "";
      List<KeyCommand> normCmds = collectPoolNormalizationCommands(p, slot);
      groups.computeIfAbsent(new Point(slot.point), k -> new ArrayList<>())
          .add(new PoolEntry(p, parentStack, new Point(pos), slot, disp != null ? disp : "", pid, normCmds));
    });

    if (groups.isEmpty()) {
      return null;
    }

    Command cmd = new NullCommand();
    List<Point> orderedTargets = new ArrayList<>(groups.keySet());
    orderedTargets.sort(Comparator.comparingInt((Point pt) -> pt.y).thenComparingInt(pt -> pt.x));

    for (Point target : orderedTargets) {
      List<PoolEntry> entries = groups.get(target);
      if (entries == null || entries.isEmpty()) continue;

      entries.sort(Comparator.comparingInt((PoolEntry e) -> normalizedPoolDenom(e.slot))
          .thenComparing(e -> getBasicName(e.piece), String.CASE_INSENSITIVE_ORDER)
          .thenComparing(e -> e.pieceId));

      Set<GamePiece> groupPieces = new HashSet<>(entries.size() * 2);
      boolean anyFlip = false;
      Set<String> sourceGroups = new HashSet<>();
      for (PoolEntry e : entries) {
        groupPieces.add(e.piece);
        if (!e.normalizeCmds.isEmpty()) anyFlip = true;
        if (e.parentStack != null) {
          sourceGroups.add("S:" + e.parentStack.getId());
        } else {
          sourceGroups.add("P:" + e.position.x + "," + e.position.y);
        }
      }

      boolean alreadyClean = !anyFlip && isPoolGroupAlreadyClean(entries, groupPieces, target);
      if (alreadyClean) {
        continue;
      }

      // Normalize faces/states (Mercenary/Cavalry -> Regulars, Corsair -> Squadron, unloan, horizontal, base minor side)
      for (PoolEntry e : entries) {
        if (!e.normalizeCmds.isEmpty()) {
          if (!dryRun) {
            for (KeyCommand kc : e.normalizeCmds) {
              cmd = cmd.append(ChitConsolidator.invokeKeyCommand(e.piece, kc));
            }
          }
          stats.movedPieces += 1;
        }
      }

      String label = entries.get(0).slot.power
          + (entries.get(0).slot.naval ? " Ships" : (" " + normalizedPoolDenom(entries.get(0).slot)));
      stats.sortedStacks += 1;
      if (sourceGroups.size() > 1) {
        stats.consolidatedStacks += (sourceGroups.size() - 1);
      }
      stats.spaces.add(label);

      if (entries.size() == 1) {
        PoolEntry only = entries.get(0);
        boolean foreignInSameStack = only.parentStack != null && only.parentStack.getPieceCount() > 1;
        if (!only.position.equals(target) || foreignInSameStack) {
          stats.movedPieces += 1;
          if (!dryRun) {
            Set<GamePiece> atTarget = allPiecesAtPoint.get(target);
            boolean foreignAtTarget = false;
            if (atTarget != null) {
              for (GamePiece other : atTarget) {
                if (other != only.piece && !groupPieces.contains(other)) {
                  foreignAtTarget = true;
                  break;
                }
              }
            }
            cmd = cmd.append(foreignAtTarget
                ? poolMap.placeAt(only.piece, target)
                : poolMap.placeOrMerge(only.piece, target));
          }
        }
        continue;
      }

      // 2+ pieces: reuse a clean anchor stack at target if present, else build a fresh stack
      List<GamePiece> sortedPieces = new ArrayList<>(entries.size());
      for (PoolEntry e : entries) sortedPieces.add(e.piece);

      Stack anchor = findCleanPoolAnchorStack(entries, groupPieces, target);
      if (anchor != null) {
        cmd = cmd.append(reorderIntoAnchorStack(
            poolMap, metrics, anchor, sortedPieces, dryRun, stats, Collections.emptySet()));
      } else {
        PoolEntry bottom = entries.get(0);
        boolean bottomStandaloneAtTarget = bottom.parentStack == null && bottom.position.equals(target);
        if (!bottomStandaloneAtTarget) {
          if (!dryRun) {
            cmd = cmd.append(poolMap.placeAt(bottom.piece, target));
          }
          stats.movedPieces += 1;
        }
        for (int i = 1; i < entries.size(); i++) {
          if (!dryRun) {
            cmd = cmd.append(metrics.merge(entries.get(i - 1).piece, entries.get(i).piece));
          }
          stats.movedPieces += 1;
        }
      }
    }

    return cmd;
  }

  private static int normalizedPoolDenom(PoolSlotInfo slot) {
    if (slot.dualMinorHalf) return 1;
    if (slot.dualMinorTwoFour) return 2;
    return slot.denom;
  }

  private static boolean matchesPoolFilter(String power, Set<String> filter) {
    if (filter == null || filter.isEmpty()) return true;
    String np = PieceSerializer.normalizeKey(power);
    if (filter.contains(np) || filter.contains("all") || filter.contains("pool")) return true;
    for (String f : filter) {
      if (np.startsWith(f) || f.startsWith(np)) return true;
      if (np.startsWith("hapsburg") && f.startsWith("habsburg")) return true;
    }
    return false;
  }

  private static boolean isPoolGroupAlreadyClean(
      List<PoolEntry> entries, Set<GamePiece> groupPieces, Point target) {
    if (entries.size() == 1) {
      PoolEntry only = entries.get(0);
      if (!only.position.equals(target)) return false;
      return only.parentStack == null || only.parentStack.getPieceCount() == 1;
    }
    Stack s = entries.get(0).parentStack;
    if (s == null || !entries.get(0).position.equals(target)) return false;
    if (s.getPieceCount() != entries.size()) return false;
    for (int i = 0; i < entries.size(); i++) {
      GamePiece gp = Decorator.getOutermost(s.getPieceAt(i));
      if (gp != entries.get(i).piece || !groupPieces.contains(gp)) {
        return false;
      }
    }
    return true;
  }

  private static Stack findCleanPoolAnchorStack(
      List<PoolEntry> entries, Set<GamePiece> groupPieces, Point target) {
    Stack best = null;
    int bestCount = 0;
    for (PoolEntry e : entries) {
      Stack s = e.parentStack;
      if (s == null || !e.position.equals(target)) continue;
      int cnt = s.getPieceCount();
      if (best != null && cnt <= bestCount) continue;
      boolean clean = cnt > 0;
      for (int i = 0; i < cnt; i++) {
        if (!groupPieces.contains(Decorator.getOutermost(s.getPieceAt(i)))) {
          clean = false;
          break;
        }
      }
      if (clean) {
        best = s;
        bestCount = cnt;
      }
    }
    return best;
  }

  private static List<KeyCommand> collectPoolNormalizationCommands(GamePiece p, PoolSlotInfo slot) {
    List<KeyCommand> cmds = new ArrayList<>();
    if (slot.naval) {
      String shipType = PieceSerializer.normalizeKey(resolveShipTypeProp(p));
      if (shipType.contains("corsair")) {
        KeyCommand sq = PieceSerializer.findMatchingKeyCommand(p, "Squadron", null);
        if (sq != null) cmds.add(sq);
      }
      String loan = PieceSerializer.strProp(p, "Loan");
      if (!PieceSerializer.isBlank(loan) && !"none".equalsIgnoreCase(loan.trim()) && !"0".equals(loan.trim())) {
        KeyCommand unloan = PieceSerializer.findMatchingKeyCommand(p, "Remove Loan", "LoanNone");
        if (unloan != null) cmds.add(unloan);
      }
      KeyCommand horiz = PieceSerializer.findMatchingKeyCommand(p, "Orient Horizontally", null);
      if (horiz != null) cmds.add(horiz);
      return cmds;
    }
    if (slot.landKind == ChitConsolidator.LAND_MERCENARY || slot.landKind == ChitConsolidator.LAND_CAVALRY) {
      KeyCommand reg = ChitConsolidator.findFlipCommand(p, ChitConsolidator.LAND_REGULAR, slot.denom);
      if (reg != null) cmds.add(reg);
    } else if ((slot.dualMinorHalf && slot.denom == 2) || (slot.dualMinorTwoFour && slot.denom == 4)) {
      KeyCommand flp = PieceSerializer.findMatchingKeyCommand(p, "Flip", null);
      if (flp != null) cmds.add(flp);
    }
    return cmds;
  }

  // ==================== Colonies Box Tidying ====================

  private static final class ColonyEntry {
    final GamePiece piece;
    final Point position;
    final int stackIndex;
    final String displayName;
    final String pieceId;

    ColonyEntry(GamePiece piece, Point position, int stackIndex, String displayName, String pieceId) {
      this.piece = piece;
      this.position = position;
      this.stackIndex = stackIndex;
      this.displayName = displayName;
      this.pieceId = pieceId;
    }
  }

  /**
   * Unstacks and places active colonies (and Potosi) in Map/Colonies into each power's
   * distinct colored boxes top-to-bottom (England x2, France x2, Hapsburg x3) without
   * firing movement reports.
   */
  private static Command sortColonyBoxes(
      VASSAL.build.module.Map map, boolean dryRun, SortStats stats) {
    Map<String, List<RegionInfo>> slotsByPower = new LinkedHashMap<>();
    for (RegionInfo ri : DestinationResolver.collectRegions(map)) {
      if (ri.zone != null && "colonies".equals(PieceSerializer.normalizeKey(ri.zone))) {
        String key = PieceSerializer.normalizeKey(ri.name);
        slotsByPower.computeIfAbsent(key, k -> new ArrayList<>()).add(ri);
      }
    }
    if (slotsByPower.isEmpty()) {
      return null;
    }
    for (List<RegionInfo> slots : slotsByPower.values()) {
      slots.sort(Comparator.comparingInt((RegionInfo r) -> r.y).thenComparingInt(r -> r.x));
    }

    Map<String, List<ColonyEntry>> entriesByPower = new LinkedHashMap<>();
    forEachMapPiece(map, (p, parentStack, pos) -> {
      if (p == null) return;
      String zone = PieceSerializer.strProp(p, "CurrentZone");
      if (!"colonies".equals(PieceSerializer.normalizeKey(zone))) return;
      String basicName = getBasicName(p);
      String loc = PieceSerializer.strProp(p, "LocationName");
      String powerKey = resolveColonyPowerKey(p, basicName, loc, pos, slotsByPower);
      if (powerKey == null || !slotsByPower.containsKey(powerKey)) return;
      int stackIdx = parentStack != null ? parentStack.indexOf(p) : 0;
      String disp = PieceSerializer.safeName(p, false);
      String pid = p.getId() != null ? p.getId() : "";
      entriesByPower.computeIfAbsent(powerKey, k -> new ArrayList<>())
          .add(new ColonyEntry(p, pos, stackIdx, disp != null ? disp : basicName, pid));
    });

    Command cmd = new NullCommand();
    for (Map.Entry<String, List<ColonyEntry>> bucket : entriesByPower.entrySet()) {
      List<RegionInfo> slots = slotsByPower.get(bucket.getKey());
      List<ColonyEntry> entries = bucket.getValue();
      if (slots == null || slots.isEmpty() || entries.isEmpty()) continue;

      entries.sort(Comparator.comparingInt((ColonyEntry e) -> e.position.y)
          .thenComparingInt(e -> e.stackIndex)
          .thenComparing(e -> e.displayName, String.CASE_INSENSITIVE_ORDER)
          .thenComparing(e -> e.pieceId));

      List<Point> targets = new ArrayList<>(entries.size());
      for (int i = 0; i < entries.size(); i++) {
        RegionInfo slot = slots.get(Math.min(i, slots.size() - 1));
        targets.add(new Point(slot.x, slot.y));
      }

      boolean anyMoved = false;
      // Move downward targets in descending index order first, then upward/lateral targets ascending,
      // so moving pieces never collide with pieces about to vacate an adjacent box.
      for (int i = entries.size() - 1; i >= 0; i--) {
        ColonyEntry e = entries.get(i);
        Point target = targets.get(i);
        if (target.y > e.position.y) {
          anyMoved = true;
          stats.movedPieces += 1;
          if (!dryRun) {
            cmd = cmd.append(map.placeOrMerge(e.piece, target));
          }
        }
      }
      for (int i = 0; i < entries.size(); i++) {
        ColonyEntry e = entries.get(i);
        Point target = targets.get(i);
        if (target.y <= e.position.y && !e.position.equals(target)) {
          anyMoved = true;
          stats.movedPieces += 1;
          if (!dryRun) {
            cmd = cmd.append(map.placeOrMerge(e.piece, target));
          }
        }
      }
      if (anyMoved) {
        stats.sortedStacks += 1;
        stats.spaces.add("Colonies");
      }
    }
    return cmd;
  }

  private static String resolveColonyPowerKey(
      GamePiece p,
      String basicName,
      String loc,
      Point pos,
      Map<String, List<RegionInfo>> slotsByPower) {
    String normBasic = PieceSerializer.normalizeKey(basicName);
    String normName = PieceSerializer.normalizeKey(PieceSerializer.safeName(p, false));
    if (normBasic.contains("galleon") || normBasic.contains("plantation")
        || normBasic.contains("governor") || normBasic.contains("uprising")
        || normBasic.contains("raider")
        || normName.contains("galleon") || normName.contains("plantation")
        || normName.contains("governor") || normName.contains("uprising")
        || normName.contains("raider")) {
      return null;
    }
    String owner = PieceSerializer.normalizeKey(PieceSerializer.strProp(p, "Owner"));
    if (owner.startsWith("eng")) return "england";
    if (owner.startsWith("fr")) return "france";
    if (owner.startsWith("hap") || owner.startsWith("hab")) return "hapsburg";

    if ("roanoke".equals(normBasic) || "jamestown".equals(normBasic)) return "england";
    if ("montreal".equals(normBasic) || "charlesbourg".equals(normBasic)) return "france";
    if ("puerto rico".equals(normBasic) || "hispaniola".equals(normBasic) || "cuba".equals(normBasic)) {
      return "hapsburg";
    }

    if ("potosi".equals(normBasic) || normName.contains("potosi")) {
      String normLoc = PieceSerializer.normalizeKey(loc);
      if (normLoc.startsWith("eng")) return "england";
      if (normLoc.startsWith("fr")) return "france";
      if (normLoc.startsWith("hap") || normLoc.startsWith("hab")) return "hapsburg";
      String bestPower = null;
      double bestDist = Double.MAX_VALUE;
      for (Map.Entry<String, List<RegionInfo>> ent : slotsByPower.entrySet()) {
        for (RegionInfo ri : ent.getValue()) {
          double d = Math.hypot(pos.x - ri.x, pos.y - ri.y);
          if (d < bestDist) {
            bestDist = d;
            bestPower = ent.getKey();
          }
        }
      }
      return bestPower;
    }
    return null;
  }

  static String getBasicName(GamePiece p) {
    GamePiece inner = Decorator.getInnermost(p);
    String bn = inner != null ? inner.getName() : PieceSerializer.strProp(p, "BasicName");
    return bn != null ? bn : "";
  }

  static String firstNonBlank(String a, String b) {
    return !PieceSerializer.isBlank(a) ? a : (!PieceSerializer.isBlank(b) ? b : null);
  }

  private static Map<String, Integer> buildPowerOrder() {
    Map<String, Integer> m = new HashMap<>();
    m.put("Ottoman", 1);
    m.put("Hapsburgs", 2);
    m.put("England", 3);
    m.put("France", 4);
    m.put("Papacy", 5);
    m.put("Protestant", 6);
    m.put("Hungary", 7);
    m.put("Scotland", 8);
    m.put("Venice", 9);
    m.put("Genoa", 10);
    m.put("Independent", 11);
    return m;
  }

  private static Map<String, LeaderInfo> buildLeaderTable() {
    Map<String, LeaderInfo> m = new HashMap<>();
    m.put("suleiman", new LeaderInfo("Ottoman", 2, 12, 0, false));
    m.put("ibrahim", new LeaderInfo("Ottoman", 1, 6, 0, false));
    m.put("barbarossa", new LeaderInfo("Ottoman", 2, 0, 1, true));
    m.put("dragut", new LeaderInfo("Ottoman", 1, 0, 2, true));
    m.put("charles v", new LeaderInfo("Hapsburgs", 2, 10, 0, false));
    m.put("ferdinand", new LeaderInfo("Hapsburgs", 1, 6, 0, false));
    m.put("duke of alva", new LeaderInfo("Hapsburgs", 1, 6, 0, false));
    m.put("andrea doria", new LeaderInfo("Genoa", 2, 0, 0, true));
    m.put("doria", new LeaderInfo("Genoa", 2, 0, 0, true));
    m.put("henry viii", new LeaderInfo("England", 1, 8, 0, false));
    m.put("brandon", new LeaderInfo("England", 1, 6, 0, false));
    m.put("dudley", new LeaderInfo("England", 0, 6, 0, false));
    m.put("francis i", new LeaderInfo("France", 1, 8, 0, false));
    m.put("henry ii", new LeaderInfo("France", 0, 8, 0, false));
    m.put("montmorency", new LeaderInfo("France", 1, 6, 0, false));
    m.put("philip of hesse", new LeaderInfo("Protestant", 0, 6, 0, false));
    m.put("john frederick", new LeaderInfo("Protestant", 0, 6, 0, false));
    m.put("maurice of saxony", new LeaderInfo("Protestant", 1, 6, 0, false));
    m.put("renegade", new LeaderInfo(null, 1, 6, 0, false));
    return m;
  }
}
