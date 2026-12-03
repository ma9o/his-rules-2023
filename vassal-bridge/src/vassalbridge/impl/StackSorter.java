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
import vassalbridge.impl.DestinationResolver.RegionInfo;
import vassalbridge.impl.DestinationResolver.ZoneInfo;

import javax.swing.KeyStroke;
import java.awt.Point;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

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

  private static final int LAND_REGULAR = 0;
  private static final int LAND_MERCENARY = 1;
  private static final int LAND_CAVALRY = 2;
  private static final int LAND_LEADER = 3;
  private static final int LAND_OTHER = -1;

  private static final int NAVAL_SQUADRON = 0;
  private static final int NAVAL_CORSAIR = 1;
  private static final int NAVAL_LEADER = 2;

  private static final Pattern DENOM_PATTERN = Pattern.compile("\\b([1246])\\b");
  private static final String POOL_MAP_NAME = "Land/Naval Units";
  private static final int MINOR_POOL_X = 1125;

  private static final Set<String> MAJOR_POWERS = Set.of(
      "Ottoman", "Hapsburgs", "England", "France", "Papacy", "Protestant");

  private static final Map<Integer, Integer> DEFAULT_MAJOR_POOL_X = Map.of(
      1, 125, 2, 325, 4, 525, 6, 725);

  private static final Map<String, Integer> DEFAULT_POOL_Y = Map.ofEntries(
      Map.entry("Ottoman", 250),
      Map.entry("Hapsburgs", 450),
      Map.entry("England", 650),
      Map.entry("France", 850),
      Map.entry("Papacy", 1050),
      Map.entry("Protestant", 1250),
      Map.entry("Hungary", 450),
      Map.entry("Scotland", 650),
      Map.entry("Genoa", 850),
      Map.entry("Venice", 1050),
      Map.entry("Independent", 1250));

  private static final Set<String> LAND_HOME_ZONES = Set.of(
      "englandhome", "ottomanhome", "protgermany", "africa");

  private static final Set<String> EXCLUDED_ZONES = Set.of(
      "majorpowerdiplomacy", "diplomatic status", "turn track", "electorate display",
      "crossing atlantic", "colonies", "galleons", "new world conquests", "newworld",
      "ottoman piracy", "victory points", "vp track");

  private static final Set<String> EXCLUDED_LAYERS = Set.of(
      "controlmarker", "map", "cards", "newworld");

  private static final Set<String> REFORMER_NAMES = Set.of(
      "luther", "zwingli", "calvin", "cranmer");

  private static final Map<String, Integer> POWER_ORDER = buildPowerOrder();
  private static final Map<String, LeaderInfo> LEADER_TABLE = buildLeaderTable();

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

  private static final class PieceEntry {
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

  private static final class SortCluster {
    final String spaceName;
    final String spaceController;
    final Point targetPoint;
    final List<PieceEntry> entries;

    SortCluster(String spaceName, String spaceController, Point targetPoint, List<PieceEntry> entries) {
      this.spaceName = spaceName;
      this.spaceController = spaceController;
      this.targetPoint = targetPoint;
      this.entries = entries;
    }
  }

  private static final class ChitSpec {
    final String power;
    final int landKind;
    final int denom;
    final boolean knights;
    final boolean dualMinorHalf;
    final boolean dualMinorTwoFour;

    ChitSpec(
        String power, int landKind, int denom, boolean knights,
        boolean dualMinorHalf, boolean dualMinorTwoFour) {
      this.power = power;
      this.landKind = landKind;
      this.denom = denom;
      this.knights = knights;
      this.dualMinorHalf = dualMinorHalf;
      this.dualMinorTwoFour = dualMinorTwoFour;
    }

    boolean isConsolidatable() {
      return !knights
          && power != null
          && denom > 0
          && (landKind == LAND_REGULAR || landKind == LAND_MERCENARY || landKind == LAND_CAVALRY);
    }
  }

  private static final class PoolChit {
    final GamePiece piece;
    final String power;
    final int currentKind;
    final int denom;
    final boolean canRegular;
    final boolean canMercenary;
    final boolean canCavalry;

    PoolChit(
        GamePiece piece, String power, int currentKind, int denom,
        boolean canRegular, boolean canMercenary, boolean canCavalry) {
      this.piece = piece;
      this.power = power;
      this.currentKind = currentKind;
      this.denom = denom;
      this.canRegular = canRegular;
      this.canMercenary = canMercenary;
      this.canCavalry = canCavalry;
    }

    boolean supportsKind(int targetKind) {
      if (currentKind == targetKind) return true;
      if (targetKind == LAND_REGULAR) return canRegular;
      if (targetKind == LAND_MERCENARY) return canMercenary;
      if (targetKind == LAND_CAVALRY) return canCavalry;
      return false;
    }
  }

  private static final class PoolState {
    final VASSAL.build.module.Map poolMap;
    final Map<String, List<PoolChit>> majorByPower = new HashMap<>();
    final Map<String, Point> observedCoords = new HashMap<>();

    PoolState(VASSAL.build.module.Map poolMap) {
      this.poolMap = poolMap;
    }
  }

  private static final class MajorSolution {
    final int chitCount;
    final int swaps;
    final int[] counts; // indices 0..3 -> denoms 6, 4, 2, 1
    final int[] descDenoms;

    MajorSolution(int chitCount, int swaps, int[] counts, int[] descDenoms) {
      this.chitCount = chitCount;
      this.swaps = swaps;
      this.counts = counts;
      this.descDenoms = descDenoms;
    }
  }

  private static final class SortStats {
    int sortedStacks;
    int movedPieces;
    int consolidatedStacks;
    int consolidatedChitGroups;
    int chitsReduced;
    boolean anyPoolChange;
    final Set<String> spaces = new LinkedHashSet<>();
  }

  public Map<String, Object> sortStacks(VASSAL.build.module.Map map, Map<String, Object> body) {
    boolean snap = Json.bool(body, "snap", true);
    boolean dryRun = Json.bool(body, "dryRun", false);
    boolean consolidate = Json.bool(body, "consolidate", true);
    Set<String> spaceFilter = parseSpaceFilter(body);

    VASSAL.build.module.Map poolMap = (consolidate && "Map".equalsIgnoreCase(map.getMapName()))
        ? findMapByName(POOL_MAP_NAME)
        : null;

    StackMetrics metrics = map.getStackMetrics();
    if (metrics == null || !metrics.isStackingEnabled()) {
      return buildResponse(map.getMapName(), dryRun, new SortStats());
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
    Command batch = new NullCommand();
    Set<GamePiece> replacedOut = new HashSet<>();
    Map<GamePiece, Integer> virtualLandKinds = new HashMap<>();
    Map<GamePiece, Integer> virtualDenoms = new HashMap<>();

    if (poolMap != null) {
      PoolState poolState = collectPoolState(poolMap);
      for (SortCluster cluster : clusters) {
        Command cc = consolidateClusterChits(
            map, poolState, cluster, dryRun, stats, replacedOut, virtualLandKinds, virtualDenoms);
        if (cc != null && !cc.isNull()) {
          batch = batch.append(cc);
        }
      }
    }

    for (SortCluster cluster : clusters) {
      Command c = applyClusterSort(
          map, metrics, cluster, dryRun, stats, replacedOut, virtualLandKinds, virtualDenoms);
      if (c != null && !c.isNull()) {
        batch = batch.append(c);
      }
    }

    if (!dryRun && !batch.isNull()) {
      GameModule.getGameModule().sendAndLog(batch);
      map.repaint();
      if (poolMap != null && stats.anyPoolChange) {
        poolMap.repaint();
      }
    }

    return buildResponse(map.getMapName(), dryRun, stats);
  }

  private static Map<String, Object> buildResponse(String mapName, boolean dryRun, SortStats stats) {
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

  private static List<PieceEntry> collectEligiblePieces(
      VASSAL.build.module.Map map,
      boolean snap,
      Map<String, RegionInfo> landRegions,
      Map<String, ZoneInfo> seaZones,
      Set<String> spaceFilter,
      Map<String, String> keyControllers,
      Map<String, String> hexControllers) {
    List<PieceEntry> entries = new ArrayList<>();
    for (GamePiece top : map.getAllPieces()) {
      if (top instanceof Deck) continue;
      if (top instanceof Stack) {
        Stack s = (Stack) top;
        Point stackPos = new Point(s.getPosition());
        for (int i = 0; i < s.getPieceCount(); i++) {
          considerPiece(
              Decorator.getOutermost(s.getPieceAt(i)), s, stackPos, map, snap,
              landRegions, seaZones, spaceFilter, keyControllers, hexControllers, entries);
        }
      } else {
        GamePiece p = Decorator.getOutermost(top);
        considerPiece(
            p, null, new Point(p.getPosition()), map, snap,
            landRegions, seaZones, spaceFilter, keyControllers, hexControllers, entries);
      }
    }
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
      if (spaceFilter != null && !spaceFilter.contains(PieceSerializer.normalizeKey(sea.name))) return;
      out.add(new PieceEntry(p, parentStack, pos, mergeLayerKey, hiddenBy, sea.name, true, false, null));
      return;
    }

    if (region != null) {
      if (spaceFilter != null && !spaceFilter.contains(PieceSerializer.normalizeKey(region.name))) return;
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
      String tileLabel = !PieceSerializer.isBlank(loc) ? loc : (!PieceSerializer.isBlank(zone) ? zone : map.getMapName());
      if (spaceFilter != null && !spaceFilter.contains(PieceSerializer.normalizeKey(tileLabel))) return;
      out.add(new PieceEntry(p, parentStack, pos, mergeLayerKey, hiddenBy, tileLabel, false, false, null));
    }
  }

  private static String resolveMergeLayerKey(VASSAL.build.module.Map map, GamePiece p, String normLayer) {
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
      String ctrl = first.sea ? null : spaceControllers.get(PieceSerializer.normalizeKey(first.spaceName));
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
          if (Math.hypot(cur.position.x - cand.position.x, cur.position.y - cand.position.y) <= SEA_CONSOLIDATE_RADIUS_PX) {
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
      Set<GamePiece> replacedOut,
      Map<GamePiece, Integer> virtualLandKinds,
      Map<GamePiece, Integer> virtualDenoms) {
    List<PieceEntry> entries = cluster.entries;
    if (entries.isEmpty()) return null;

    Map<GamePiece, PieceSortKey> keys = new HashMap<>(entries.size() * 2);
    Map<GamePiece, PieceEntry> entryByPiece = new HashMap<>(entries.size() * 2);
    List<GamePiece> sorted = new ArrayList<>(entries.size());
    Set<String> sourceGroups = new HashSet<>();
    for (PieceEntry e : entries) {
      keys.put(e.piece, classifyPiece(e.piece, cluster.spaceController, virtualLandKinds, virtualDenoms));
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
      List<GamePiece> currentOrder = stackPiecesExcluding(firstParent, replacedOut);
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

    Stack anchorStack = findCleanAnchorStack(entries, sorted, target, replacedOut);
    if (anchorStack != null) {
      return reorderIntoAnchorStack(map, metrics, anchorStack, sorted, dryRun, stats, replacedOut);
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
    String shipType = firstNonBlank(
        PieceSerializer.strProp(p, "ShipType_Name"),
        PieceSerializer.strProp(p, "ShipType"));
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
      ChitSpec spec = extractChitSpec(p, basicName, unitType, displayName, virtualLandKinds, virtualDenoms);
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

  private static String resolveUnitTypeProp(GamePiece p) {
    return firstNonBlank(
        firstNonBlank(PieceSerializer.strProp(p, "Type_Name"), PieceSerializer.strProp(p, "Type")),
        firstNonBlank(PieceSerializer.strProp(p, "Flip_Name"), PieceSerializer.strProp(p, "Flip")));
  }

  private static String resolveDisplayName(GamePiece p, String shipType, String basicName) {
    String rawName = PieceSerializer.safeName(p, false);
    String displayName = !PieceSerializer.isBlank(shipType)
        ? shipType
        : ((!PieceSerializer.isBlank(rawName) && !"None".equals(rawName)) ? rawName : basicName);
    return displayName != null ? displayName : "";
  }

  private static ChitSpec extractChitSpec(
      GamePiece p,
      String basicName,
      String unitType,
      String displayName,
      Map<GamePiece, Integer> virtualLandKinds,
      Map<GamePiece, Integer> virtualDenoms) {
    String label = !PieceSerializer.isBlank(unitType) ? unitType : displayName;
    String normLabel = PieceSerializer.normalizeKey(label);
    String normBasic = PieceSerializer.normalizeKey(basicName);
    boolean knights = normLabel.contains("knights of st") || normBasic.contains("knights of st");
    if (knights) {
      return new ChitSpec("Independent", LAND_REGULAR, -1, true, false, false);
    }

    int sub = LAND_OTHER;
    if (virtualLandKinds != null && virtualLandKinds.containsKey(p)) {
      sub = virtualLandKinds.get(p);
    } else if (normLabel.contains("regular")) {
      sub = LAND_REGULAR;
    } else if (normLabel.contains("mercenar")) {
      sub = LAND_MERCENARY;
    } else if (normLabel.contains("cavalry")) {
      sub = LAND_CAVALRY;
    }

    int denom;
    if (virtualDenoms != null && virtualDenoms.containsKey(p)) {
      denom = virtualDenoms.get(p);
    } else if (normLabel.contains("/")) {
      denom = -1;
    } else {
      denom = extractExplicitDenomination(normLabel);
    }

    String owner = inferPowerFromText(normLabel);
    if (owner == null) owner = inferPowerFromText(normBasic);

    boolean isMinor = owner != null && !MAJOR_POWERS.contains(owner);
    boolean half = isMinor && normBasic.contains("1/2") && !normBasic.contains("2/4");
    boolean twoFour = isMinor && normBasic.contains("2/4");
    return new ChitSpec(owner, sub, denom, false, half, twoFour);
  }

  private static ChitSpec tryExtractEligibleLandChit(
      GamePiece p,
      Map<GamePiece, Integer> virtualLandKinds,
      Map<GamePiece, Integer> virtualDenoms) {
    String layer = PieceSerializer.normalizeKey(PieceSerializer.strProp(p, "Layer"));
    String basicName = getBasicName(p);
    String normBasic = PieceSerializer.normalizeKey(basicName);
    if ("reformer".equals(layer) || REFORMER_NAMES.contains(normBasic)) return null;
    String shipType = firstNonBlank(
        PieceSerializer.strProp(p, "ShipType_Name"),
        PieceSerializer.strProp(p, "ShipType"));
    String displayName = resolveDisplayName(p, shipType, basicName);
    String normDisplay = PieceSerializer.normalizeKey(displayName);
    LeaderInfo leader = lookupLeader(normBasic, normDisplay);
    if ("navalunit".equals(layer) || !PieceSerializer.isBlank(shipType) || leader != null) return null;
    if (p.getProperty("Captured") != null) return null;

    String unitType = resolveUnitTypeProp(p);
    if (!"landunit".equals(layer) && PieceSerializer.isBlank(unitType)
        && !normDisplay.contains("regular") && !normDisplay.contains("mercenar") && !normDisplay.contains("cavalry")) {
      return null;
    }
    ChitSpec spec = extractChitSpec(p, basicName, unitType, displayName, virtualLandKinds, virtualDenoms);
    return spec.isConsolidatable() ? spec : null;
  }

  private static VASSAL.build.module.Map findMapByName(String name) {
    String norm = PieceSerializer.normalizeKey(name);
    for (VASSAL.build.module.Map m : DestinationResolver.getAllMaps()) {
      if (PieceSerializer.normalizeKey(m.getMapName()).equals(norm)) return m;
    }
    return null;
  }

  private static PoolState collectPoolState(VASSAL.build.module.Map poolMap) {
    PoolState state = new PoolState(poolMap);
    for (GamePiece top : poolMap.getAllPieces()) {
      if (top instanceof Deck) continue;
      if (top instanceof Stack) {
        Stack s = (Stack) top;
        Point pos = new Point(s.getPosition());
        for (int i = 0; i < s.getPieceCount(); i++) {
          indexPoolPiece(Decorator.getOutermost(s.getPieceAt(i)), pos, state);
        }
      } else {
        GamePiece p = Decorator.getOutermost(top);
        indexPoolPiece(p, new Point(p.getPosition()), state);
      }
    }
    return state;
  }

  private static boolean isGloballyExcludedPiece(
      GamePiece p, boolean isKeyMarker, boolean hasStatus) {
    if (Boolean.TRUE.equals(p.getProperty(Properties.NON_MOVABLE))) return true;
    if (Boolean.TRUE.equals(p.getProperty(Properties.NO_STACK))) return true;
    if (isKeyMarker || hasStatus) return true;
    if (PieceSerializer.isHandPlaceholderPiece(p)) return true;
    return "1".equals(PieceSerializer.strProp(p, "Card"))
        || "1".equals(PieceSerializer.strProp(p, "Home"));
  }

  private static void indexPoolPiece(GamePiece p, Point pos, PoolState state) {
    if (p == null) return;
    String basicName = getBasicName(p);
    boolean isKeyMarker = PieceSerializer.normalizeKey(basicName).contains("key");
    if (isGloballyExcludedPiece(p, isKeyMarker, hasStatusProperty(p))) return;
    String normLayer = PieceSerializer.normalizeKey(PieceSerializer.strProp(p, "Layer"));
    if (EXCLUDED_LAYERS.contains(normLayer)) return;
    if (Boolean.TRUE.equals(p.getProperty(Properties.INVISIBLE_TO_ME))
        || Boolean.TRUE.equals(p.getProperty(Properties.INVISIBLE_TO_OTHERS))) {
      return;
    }

    ChitSpec spec = tryExtractEligibleLandChit(p, null, null);
    if (spec == null) return;

    if (MAJOR_POWERS.contains(spec.power)) {
      state.observedCoords.putIfAbsent(spec.power + ":" + spec.denom, new Point(pos));
      state.majorByPower
          .computeIfAbsent(spec.power, k -> new ArrayList<>())
          .add(buildPoolChitFromPiece(p, spec.power, spec.landKind, spec.denom));
    } else {
      state.observedCoords.putIfAbsent(spec.power, new Point(pos));
    }
  }

  private static PoolChit buildPoolChitFromPiece(GamePiece p, String power, int currentKind, int denom) {
    boolean canReg = (currentKind == LAND_REGULAR) || findFlipCommand(p, LAND_REGULAR, denom) != null;
    boolean canMerc = (currentKind == LAND_MERCENARY) || findFlipCommand(p, LAND_MERCENARY, denom) != null;
    boolean canCav = (currentKind == LAND_CAVALRY) || findFlipCommand(p, LAND_CAVALRY, denom) != null;
    return new PoolChit(p, power, currentKind, denom, canReg, canMerc, canCav);
  }

  private static Command consolidateClusterChits(
      VASSAL.build.module.Map map,
      PoolState poolState,
      SortCluster cluster,
      boolean dryRun,
      SortStats stats,
      Set<GamePiece> replacedOut,
      Map<GamePiece, Integer> virtualLandKinds,
      Map<GamePiece, Integer> virtualDenoms) {
    if (cluster.entries.size() < 2) return null;

    Map<String, List<PieceEntry>> groups = new LinkedHashMap<>();
    for (PieceEntry e : cluster.entries) {
      if (e.sea || !PieceSerializer.isBlank(e.hiddenBy)) continue;
      ChitSpec spec = tryExtractEligibleLandChit(e.piece, virtualLandKinds, virtualDenoms);
      if (spec == null) continue;
      String gKey = spec.power + "|" + spec.landKind;
      groups.computeIfAbsent(gKey, k -> new ArrayList<>()).add(e);
    }

    Command batch = new NullCommand();
    for (Map.Entry<String, List<PieceEntry>> ge : groups.entrySet()) {
      List<PieceEntry> group = ge.getValue();
      if (group.size() < 2) continue;
      ChitSpec sample = tryExtractEligibleLandChit(group.get(0).piece, virtualLandKinds, virtualDenoms);
      if (sample == null) continue;

      Command c;
      if (MAJOR_POWERS.contains(sample.power)) {
        c = consolidateMajorGroup(
            map, poolState, cluster, group, sample.power, sample.landKind,
            dryRun, stats, replacedOut, virtualLandKinds, virtualDenoms);
      } else {
        c = consolidateMinorGroup(
            poolState, cluster, group, sample.power, sample.landKind,
            dryRun, stats, replacedOut, virtualDenoms);
      }
      if (c != null && !c.isNull()) {
        batch = batch.append(c);
      }
    }
    return batch;
  }

  private static Command consolidateMajorGroup(
      VASSAL.build.module.Map map,
      PoolState poolState,
      SortCluster cluster,
      List<PieceEntry> group,
      String power,
      int targetKind,
      boolean dryRun,
      SortStats stats,
      Set<GamePiece> replacedOut,
      Map<GamePiece, Integer> virtualLandKinds,
      Map<GamePiece, Integer> virtualDenoms) {
    int[] denoms = {6, 4, 2, 1};
    Map<Integer, List<PieceEntry>> onMapByDenom = new HashMap<>();
    Map<Integer, List<PoolChit>> poolByDenom = new HashMap<>();
    for (int d : denoms) {
      onMapByDenom.put(d, new ArrayList<>());
      poolByDenom.put(d, new ArrayList<>());
    }

    int totalStrength = 0;
    for (PieceEntry e : group) {
      ChitSpec spec = tryExtractEligibleLandChit(e.piece, virtualLandKinds, virtualDenoms);
      if (spec == null || !onMapByDenom.containsKey(spec.denom)) return null;
      onMapByDenom.get(spec.denom).add(e);
      totalStrength += spec.denom;
    }

    // Keep pieces already at target / in stacks first so churn is minimized
    Comparator<PieceEntry> keepOrder = (a, b) -> {
      int aTarget = (a.parentStack != null && a.position.equals(cluster.targetPoint))
          ? 0 : (a.position.equals(cluster.targetPoint) ? 1 : 2);
      int bTarget = (b.parentStack != null && b.position.equals(cluster.targetPoint))
          ? 0 : (b.position.equals(cluster.targetPoint) ? 1 : 2);
      int cmp = Integer.compare(aTarget, bTarget);
      if (cmp != 0) return cmp;
      String ia = a.piece.getId() != null ? a.piece.getId() : "";
      String ib = b.piece.getId() != null ? b.piece.getId() : "";
      return ia.compareTo(ib);
    };
    for (int d : denoms) {
      onMapByDenom.get(d).sort(keepOrder);
    }

    List<PoolChit> powerPool = poolState.majorByPower.getOrDefault(power, List.of());
    for (PoolChit pc : powerPool) {
      if (pc.supportsKind(targetKind) && poolByDenom.containsKey(pc.denom)) {
        poolByDenom.get(pc.denom).add(pc);
      }
    }
    Comparator<PoolChit> poolOrder = (a, b) -> {
      int cmp = Integer.compare(a.currentKind == targetKind ? 0 : 1, b.currentKind == targetKind ? 0 : 1);
      if (cmp != 0) return cmp;
      String ia = a.piece.getId() != null ? a.piece.getId() : "";
      String ib = b.piece.getId() != null ? b.piece.getId() : "";
      return ia.compareTo(ib);
    };
    for (int d : denoms) {
      poolByDenom.get(d).sort(poolOrder);
    }

    MajorSolution best = solveMajorConsolidation(totalStrength, onMapByDenom, poolByDenom);
    if (best == null || best.chitCount >= group.size()) return null;

    List<PieceEntry> returned = new ArrayList<>();
    List<PoolChit> drawn = new ArrayList<>();
    int afterStrength = 0;
    for (int idx = 0; idx < denoms.length; idx++) {
      int d = denoms[idx];
      int desired = best.counts[idx];
      List<PieceEntry> onList = onMapByDenom.get(d);
      List<PoolChit> plList = poolByDenom.get(d);
      int keepCount = Math.min(desired, onList.size());
      int drawCount = Math.max(0, desired - keepCount);
      if (drawCount > plList.size()) return null;
      for (int k = keepCount; k < onList.size(); k++) {
        returned.add(onList.get(k));
      }
      for (int k = 0; k < drawCount; k++) {
        drawn.add(plList.get(k));
      }
      afterStrength += desired * d;
    }
    if (afterStrength != totalStrength) return null;

    Command cmd = new NullCommand();
    String baseLayerKey = cluster.entries.get(0).layerKey;
    boolean baseInSnap = cluster.entries.get(0).inSnapRadius;

    for (PieceEntry retEntry : returned) {
      GamePiece ret = retEntry.piece;
      ChitSpec retSpec = tryExtractEligibleLandChit(ret, virtualLandKinds, virtualDenoms);
      int retDenom = retSpec != null ? retSpec.denom : 1;
      boolean canReg = (targetKind == LAND_REGULAR)
          || findFlipCommand(ret, LAND_REGULAR, retDenom) != null;

      if (!dryRun) {
        if (targetKind != LAND_REGULAR) {
          KeyCommand regCmd = findFlipCommand(ret, LAND_REGULAR, retDenom);
          if (regCmd != null) {
            cmd = cmd.append(invokeKeyCommand(ret, regCmd));
          }
        }
        Point poolPt = resolvePoolSlotPoint(poolState, power, retDenom);
        cmd = cmd.append(movePieceToPool(poolState.poolMap, ret, poolPt));
        PoolChit refreshed = buildPoolChitFromPiece(
            ret, power, targetKind == LAND_REGULAR || canReg ? LAND_REGULAR : targetKind, retDenom);
        poolState.majorByPower.computeIfAbsent(power, k -> new ArrayList<>()).add(refreshed);
      } else {
        boolean canMerc = (targetKind == LAND_MERCENARY)
            || (canReg && findFlipCommand(ret, LAND_MERCENARY, retDenom) != null);
        boolean canCav = (targetKind == LAND_CAVALRY)
            || (canReg && findFlipCommand(ret, LAND_CAVALRY, retDenom) != null);
        int poolKind = canReg ? LAND_REGULAR : targetKind;
        poolState.majorByPower.computeIfAbsent(power, k -> new ArrayList<>())
            .add(new PoolChit(ret, power, poolKind, retDenom, canReg, canMerc, canCav));
      }

      replacedOut.add(ret);
      cluster.entries.remove(retEntry);
    }

    for (PoolChit pc : drawn) {
      powerPool.remove(pc);
      GamePiece drawnPiece = pc.piece;
      if (!dryRun) {
        cmd = cmd.append(map.placeAt(drawnPiece, cluster.targetPoint));
        if (pc.currentKind != targetKind) {
          KeyCommand flipCmd = findFlipCommand(drawnPiece, targetKind, pc.denom);
          if (flipCmd != null) {
            cmd = cmd.append(invokeKeyCommand(drawnPiece, flipCmd));
          }
        }
      } else {
        virtualLandKinds.put(drawnPiece, targetKind);
      }
      cluster.entries.add(new PieceEntry(
          drawnPiece, null, new Point(cluster.targetPoint), baseLayerKey, "",
          cluster.spaceName, false, baseInSnap, cluster.targetPoint));
    }

    stats.consolidatedChitGroups += 1;
    stats.chitsReduced += (group.size() - best.chitCount);
    stats.movedPieces += returned.size() + drawn.size();
    stats.anyPoolChange = true;
    stats.spaces.add(cluster.spaceName);
    return cmd;
  }

  private static MajorSolution solveMajorConsolidation(
      int totalStrength,
      Map<Integer, List<PieceEntry>> onMapByDenom,
      Map<Integer, List<PoolChit>> poolByDenom) {
    int on6 = onMapByDenom.get(6).size();
    int on4 = onMapByDenom.get(4).size();
    int on2 = onMapByDenom.get(2).size();
    int on1 = onMapByDenom.get(1).size();
    int max6 = on6 + poolByDenom.get(6).size();
    int max4 = on4 + poolByDenom.get(4).size();
    int max2 = on2 + poolByDenom.get(2).size();
    int max1 = on1 + poolByDenom.get(1).size();

    MajorSolution best = null;
    for (int c6 = 0; c6 <= max6 && 6 * c6 <= totalStrength; c6++) {
      int rem6 = totalStrength - 6 * c6;
      for (int c4 = 0; c4 <= max4 && 4 * c4 <= rem6; c4++) {
        int rem4 = rem6 - 4 * c4;
        for (int c2 = 0; c2 <= max2 && 2 * c2 <= rem4; c2++) {
          int c1 = rem4 - 2 * c2;
          if (c1 > max1) continue;

          int chitCount = c6 + c4 + c2 + c1;
          int swaps = Math.max(0, c6 - on6) + Math.max(0, c4 - on4)
              + Math.max(0, c2 - on2) + Math.max(0, c1 - on1);
          int[] desc = buildDescDenoms(chitCount, c6, c4, c2, c1);
          MajorSolution cand = new MajorSolution(
              chitCount, swaps, new int[] {c6, c4, c2, c1}, desc);
          if (best == null || isBetterSolution(cand, best)) {
            best = cand;
          }
        }
      }
    }
    return best;
  }

  private static int[] buildDescDenoms(int count, int c6, int c4, int c2, int c1) {
    int[] arr = new int[count];
    int idx = 0;
    for (int i = 0; i < c6; i++) arr[idx++] = 6;
    for (int i = 0; i < c4; i++) arr[idx++] = 4;
    for (int i = 0; i < c2; i++) arr[idx++] = 2;
    for (int i = 0; i < c1; i++) arr[idx++] = 1;
    return arr;
  }

  private static boolean isBetterSolution(MajorSolution a, MajorSolution b) {
    if (a.chitCount != b.chitCount) return a.chitCount < b.chitCount;
    if (a.swaps != b.swaps) return a.swaps < b.swaps;
    int len = Math.min(a.descDenoms.length, b.descDenoms.length);
    for (int i = 0; i < len; i++) {
      if (a.descDenoms[i] != b.descDenoms[i]) {
        return a.descDenoms[i] > b.descDenoms[i];
      }
    }
    return a.descDenoms.length > b.descDenoms.length;
  }

  private static Command consolidateMinorGroup(
      PoolState poolState,
      SortCluster cluster,
      List<PieceEntry> group,
      String power,
      int landKind,
      boolean dryRun,
      SortStats stats,
      Set<GamePiece> replacedOut,
      Map<GamePiece, Integer> virtualDenoms) {
    if (landKind != LAND_REGULAR) return null;

    List<PieceEntry> halfSmall = new ArrayList<>();
    List<PieceEntry> twoFourSmall = new ArrayList<>();
    for (PieceEntry e : group) {
      ChitSpec spec = tryExtractEligibleLandChit(e.piece, null, virtualDenoms);
      if (spec == null) continue;
      KeyCommand flipCmd = PieceSerializer.findMatchingKeyCommand(e.piece, "Flip", null);
      if (flipCmd == null || resolveKeyStroke(flipCmd) == null) continue;
      if (spec.dualMinorHalf && spec.denom == 1) {
        halfSmall.add(e);
      } else if (spec.dualMinorTwoFour && spec.denom == 2) {
        twoFourSmall.add(e);
      }
    }

    Comparator<PieceEntry> anchorFirst = (a, b) -> {
      int at = a.position.equals(cluster.targetPoint) ? 0 : 1;
      int bt = b.position.equals(cluster.targetPoint) ? 0 : 1;
      int cmp = Integer.compare(at, bt);
      if (cmp != 0) return cmp;
      String ia = a.piece.getId() != null ? a.piece.getId() : "";
      String ib = b.piece.getId() != null ? b.piece.getId() : "";
      return ia.compareTo(ib);
    };

    Command cmd = new NullCommand();
    int foldedPairs = 0;
    if (halfSmall.size() >= 2) {
      cmd = cmd.append(foldMinorPairs(
          poolState, cluster, power, halfSmall, 1, anchorFirst, dryRun, replacedOut, virtualDenoms));
      foldedPairs += halfSmall.size() / 2;
    }
    if (twoFourSmall.size() >= 2) {
      cmd = cmd.append(foldMinorPairs(
          poolState, cluster, power, twoFourSmall, 2, anchorFirst, dryRun, replacedOut, virtualDenoms));
      foldedPairs += twoFourSmall.size() / 2;
    }

    if (foldedPairs > 0) {
      stats.consolidatedChitGroups += 1;
      stats.chitsReduced += foldedPairs;
      stats.movedPieces += foldedPairs * 2;
      stats.anyPoolChange = true;
      stats.spaces.add(cluster.spaceName);
    }
    return cmd;
  }

  private static Command foldMinorPairs(
      PoolState poolState,
      SortCluster cluster,
      String power,
      List<PieceEntry> list,
      int smallDenom,
      Comparator<PieceEntry> anchorFirst,
      boolean dryRun,
      Set<GamePiece> replacedOut,
      Map<GamePiece, Integer> virtualDenoms) {
    if (list.size() < 2) return null;
    list.sort(anchorFirst);
    Command cmd = new NullCommand();
    int pairs = list.size() / 2;
    Point poolPt = resolvePoolSlotPoint(poolState, power, smallDenom);
    for (int i = 0; i < pairs; i++) {
      PieceEntry keep = list.get(2 * i);
      PieceEntry ret = list.get(2 * i + 1);
      if (!dryRun) {
        KeyCommand flipCmd = PieceSerializer.findMatchingKeyCommand(keep.piece, "Flip", null);
        if (flipCmd != null) {
          cmd = cmd.append(invokeKeyCommand(keep.piece, flipCmd));
        }
        cmd = cmd.append(movePieceToPool(poolState.poolMap, ret.piece, poolPt));
      } else {
        virtualDenoms.put(keep.piece, smallDenom * 2);
      }
      replacedOut.add(ret.piece);
      cluster.entries.remove(ret);
    }
    return cmd;
  }

  private static Command movePieceToPool(VASSAL.build.module.Map poolMap, GamePiece piece, Point pt) {
    StackMetrics poolMetrics = poolMap.getStackMetrics();
    if (poolMetrics != null && poolMetrics.isStackingEnabled()) {
      return poolMap.placeOrMerge(piece, pt);
    }
    return poolMap.placeAt(piece, pt);
  }

  private static Point resolvePoolSlotPoint(PoolState poolState, String power, int denom) {
    String key = MAJOR_POWERS.contains(power) ? (power + ":" + denom) : power;
    Point observed = poolState.observedCoords.get(key);
    if (observed != null) return new Point(observed);
    int y = DEFAULT_POOL_Y.getOrDefault(power, 250);
    int x = MAJOR_POWERS.contains(power)
        ? DEFAULT_MAJOR_POOL_X.getOrDefault(denom, 125)
        : MINOR_POOL_X;
    return new Point(x, y);
  }

  private static KeyCommand findFlipCommand(GamePiece p, int targetLandKind, int denom) {
    String[] candidates;
    if (targetLandKind == LAND_REGULAR) {
      candidates = denom == 1 ? new String[] {"Regular", "Regulars"} : new String[] {"Regulars", "Regular"};
    } else if (targetLandKind == LAND_MERCENARY) {
      candidates = denom == 1 ? new String[] {"Mercenary", "Mercenaries"} : new String[] {"Mercenaries", "Mercenary"};
    } else if (targetLandKind == LAND_CAVALRY) {
      candidates = new String[] {"Cavalry"};
    } else {
      return null;
    }
    for (String name : candidates) {
      KeyCommand kc = PieceSerializer.findMatchingKeyCommand(p, name, null);
      if (kc != null && resolveKeyStroke(kc) != null) return kc;
    }
    return null;
  }

  private static KeyStroke resolveKeyStroke(KeyCommand kc) {
    if (kc == null) return null;
    KeyStroke ks = kc.getKeyStroke();
    if (ks == null && kc.getNamedKeyStroke() != null) {
      ks = kc.getNamedKeyStroke().getKeyStroke();
    }
    return ks;
  }

  private static Command invokeKeyCommand(GamePiece p, KeyCommand kc) {
    KeyStroke ks = resolveKeyStroke(kc);
    if (ks == null) return null;
    return p.keyEvent(ks);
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

  private static int extractExplicitDenomination(String normLabel) {
    Matcher m = DENOM_PATTERN.matcher(normLabel);
    if (m.find()) {
      try {
        return Integer.parseInt(m.group(1));
      } catch (NumberFormatException ignored) {}
    }
    return -1;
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

  private static boolean hasStatusProperty(GamePiece p) {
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

  private static String inferPowerFromText(String normText) {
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

  private static String getBasicName(GamePiece p) {
    GamePiece inner = Decorator.getInnermost(p);
    String bn = inner != null ? inner.getName() : PieceSerializer.strProp(p, "BasicName");
    return bn != null ? bn : "";
  }

  private static String firstNonBlank(String a, String b) {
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
