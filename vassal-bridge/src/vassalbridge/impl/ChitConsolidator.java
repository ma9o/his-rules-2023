package vassalbridge.impl;

import VASSAL.build.module.map.StackMetrics;
import VASSAL.command.Command;
import VASSAL.command.NullCommand;
import VASSAL.counters.GamePiece;
import VASSAL.counters.KeyCommand;
import VASSAL.counters.Properties;
import vassalbridge.impl.StackSorter.PieceEntry;
import vassalbridge.impl.StackSorter.SortCluster;

import javax.swing.KeyStroke;
import java.awt.Point;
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
 * Troop chit consolidation engine for Here I Stand stacks.
 *
 * <p>Scans the {@code "Land/Naval Units"} force pool map, optimizes major-power
 * {@code {6, 4, 2, 1}} denomination combinations to minimize chit count and swap
 * churn, folds dual-sided minor-power {@code 1/2} and {@code 2/4} regular chits,
 * and supports dry-run virtual pool/trait tracking with zero VASSAL chatter.
 */
public final class ChitConsolidator {
  static final int LAND_REGULAR = 0;
  static final int LAND_MERCENARY = 1;
  static final int LAND_CAVALRY = 2;
  static final int LAND_OTHER = -1;

  static final int[] MAJOR_DENOMS = {6, 4, 2, 1};
  private static final String POOL_MAP_NAME = "Land/Naval Units";
  private static final int MINOR_POOL_X = 1125;
  private static final Pattern DENOM_PATTERN = Pattern.compile("\\b([1246])\\b");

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

  private static final Map<String, Point> DEFAULT_NAVAL_POOL_COORDS = Map.ofEntries(
      Map.entry("Ottoman", new Point(925, 250)),
      Map.entry("Hapsburgs", new Point(925, 450)),
      Map.entry("England", new Point(925, 650)),
      Map.entry("France", new Point(925, 850)),
      Map.entry("Papacy", new Point(725, 1050)),
      Map.entry("Scotland", new Point(1325, 650)),
      Map.entry("Genoa", new Point(1325, 850)),
      Map.entry("Venice", new Point(1325, 1050)));

  /** Canonical Force Pool slot metadata for a land or naval counter on {@code Land/Naval Units}. */
  static final class PoolSlotInfo {
    final String power;
    final boolean naval;
    final int denom;
    final int landKind;
    final boolean dualMinorHalf;
    final boolean dualMinorTwoFour;
    final Point point;

    PoolSlotInfo(
        String power, boolean naval, int denom, int landKind,
        boolean dualMinorHalf, boolean dualMinorTwoFour, Point point) {
      this.power = power;
      this.naval = naval;
      this.denom = denom;
      this.landKind = landKind;
      this.dualMinorHalf = dualMinorHalf;
      this.dualMinorTwoFour = dualMinorTwoFour;
      this.point = point;
    }
  }

  private ChitConsolidator() {}

  /** Parsed denomination, power, and consolidation eligibility for a land chit. */
  static final class ChitSpec {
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

  /** Available major-power chit in the pool and its supported flip kinds. */
  static final class PoolChit {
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

  /** Snapshot of available major-power chits in the force pool. */
  static final class PoolState {
    final VASSAL.build.module.Map poolMap;
    final Map<String, List<PoolChit>> majorByPower = new HashMap<>();

    PoolState(VASSAL.build.module.Map poolMap) {
      this.poolMap = poolMap;
    }
  }

  /** Optimal major-power denomination counts and tie-break metadata. */
  static final class MajorSolution {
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

  /** Concrete transfer plan for returning on-map chits and drawing larger pool chits. */
  private static final class MajorPlan {
    final List<PieceEntry> returned;
    final List<PoolChit> drawn;
    final int targetChitCount;

    MajorPlan(List<PieceEntry> returned, List<PoolChit> drawn, int targetChitCount) {
      this.returned = returned;
      this.drawn = drawn;
      this.targetChitCount = targetChitCount;
    }
  }

  /**
   * Aggregated consolidation commands, metrics, and virtual dry-run overrides
   * consumed by {@link StackSorter} during subsequent stack ordering.
   */
  static final class ConsolidationResult {
    Command command = new NullCommand();
    final Set<GamePiece> replacedOut = new HashSet<>();
    final Map<GamePiece, Integer> virtualLandKinds = new HashMap<>();
    final Map<GamePiece, Integer> virtualDenoms = new HashMap<>();
    int consolidatedChitGroups;
    int chitsReduced;
    int movedPieces;
    boolean anyPoolChange;
    final Set<String> spaces = new LinkedHashSet<>();
  }

  /**
   * Resolves the {@code "Land/Naval Units"} force pool map when consolidation is
   * enabled for the main {@code "Map"}.
   */
  static VASSAL.build.module.Map findPoolMap(VASSAL.build.module.Map map, boolean consolidate) {
    if (!consolidate || !"Map".equalsIgnoreCase(map.getMapName())) {
      return null;
    }
    return findMapByName(POOL_MAP_NAME);
  }

  private static VASSAL.build.module.Map findMapByName(String name) {
    String norm = PieceSerializer.normalizeKey(name);
    for (VASSAL.build.module.Map m : DestinationResolver.getAllMaps()) {
      if (PieceSerializer.normalizeKey(m.getMapName()).equals(norm)) {
        return m;
      }
    }
    return null;
  }

  /**
   * Consolidates eligible land troop chits across all spatial clusters before sorting.
   * When {@code poolMap} is {@code null}, returns an empty result without scanning.
   */
  static ConsolidationResult consolidateClusters(
      VASSAL.build.module.Map map,
      VASSAL.build.module.Map poolMap,
      List<SortCluster> clusters,
      boolean dryRun) {
    ConsolidationResult result = new ConsolidationResult();
    if (poolMap == null) {
      return result;
    }
    PoolState poolState = collectPoolState(poolMap);
    for (SortCluster cluster : clusters) {
      Command cc = consolidateClusterChits(map, poolState, cluster, dryRun, result);
      if (cc != null && !cc.isNull()) {
        result.command = result.command.append(cc);
      }
    }
    return result;
  }

  /** Extracts troop chit classification and optional virtual dry-run overrides. */
  static ChitSpec extractChitSpec(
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

    String owner = StackSorter.inferPowerFromText(normLabel);
    if (owner == null) {
      owner = StackSorter.inferPowerFromText(normBasic);
    }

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
    String basicName = StackSorter.getBasicName(p);
    String normBasic = PieceSerializer.normalizeKey(basicName);
    if ("reformer".equals(layer) || StackSorter.REFORMER_NAMES.contains(normBasic)) {
      return null;
    }
    String shipType = StackSorter.resolveShipTypeProp(p);
    String displayName = StackSorter.resolveDisplayName(p, shipType, basicName);
    String normDisplay = PieceSerializer.normalizeKey(displayName);
    if ("navalunit".equals(layer)
        || !PieceSerializer.isBlank(shipType)
        || StackSorter.isKnownLeader(normBasic, normDisplay)) {
      return null;
    }
    if (p.getProperty("Captured") != null) {
      return null;
    }

    String unitType = StackSorter.resolveUnitTypeProp(p);
    if (!"landunit".equals(layer) && PieceSerializer.isBlank(unitType)
        && !normDisplay.contains("regular")
        && !normDisplay.contains("mercenar")
        && !normDisplay.contains("cavalry")) {
      return null;
    }
    ChitSpec spec = extractChitSpec(
        p, basicName, unitType, displayName, virtualLandKinds, virtualDenoms);
    return spec.isConsolidatable() ? spec : null;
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

  private static PoolState collectPoolState(VASSAL.build.module.Map poolMap) {
    PoolState state = new PoolState(poolMap);
    StackSorter.forEachMapPiece(poolMap, (p, parentStack, pos) -> indexPoolPiece(p, pos, state));
    return state;
  }

  private static void indexPoolPiece(GamePiece p, Point pos, PoolState state) {
    if (p == null) return;
    String basicName = StackSorter.getBasicName(p);
    boolean isKeyMarker = PieceSerializer.normalizeKey(basicName).contains("key");
    if (StackSorter.isGloballyExcludedPiece(p, isKeyMarker, StackSorter.hasStatusProperty(p))) {
      return;
    }
    String normLayer = PieceSerializer.normalizeKey(PieceSerializer.strProp(p, "Layer"));
    if (StackSorter.EXCLUDED_LAYERS.contains(normLayer)) return;
    if (Boolean.TRUE.equals(p.getProperty(Properties.INVISIBLE_TO_ME))
        || Boolean.TRUE.equals(p.getProperty(Properties.INVISIBLE_TO_OTHERS))) {
      return;
    }

    ChitSpec spec = tryExtractEligibleLandChit(p, null, null);
    if (spec == null) return;

    if (MAJOR_POWERS.contains(spec.power)) {
      state.majorByPower
          .computeIfAbsent(spec.power, k -> new ArrayList<>())
          .add(buildPoolChitFromPiece(p, spec.power, spec.landKind, spec.denom));
    }
  }

  /**
   * Resolves the canonical {@code Land/Naval Units} SetupStack slot coordinate and unit metadata
   * for any land or naval counter (honoring VASSAL's native {@code ForcePoolX}/{@code ForcePoolY}
   * piece properties on ships, including loaned squadrons).
   */
  static PoolSlotInfo resolveCanonicalPoolSlot(GamePiece p) {
    if (p == null) return null;
    String layer = PieceSerializer.normalizeKey(PieceSerializer.strProp(p, "Layer"));
    String basicName = StackSorter.getBasicName(p);
    String normBasic = PieceSerializer.normalizeKey(basicName);
    String shipType = StackSorter.resolveShipTypeProp(p);
    String displayName = StackSorter.resolveDisplayName(p, shipType, basicName);
    String normDisplay = PieceSerializer.normalizeKey(displayName);

    // 1. Naval counters (always prefer VASSAL's native ForcePoolX/ForcePoolY properties)
    boolean isNaval = "navalunit".equals(layer)
        || !PieceSerializer.isBlank(shipType)
        || normDisplay.contains("squadron")
        || normDisplay.contains("corsair")
        || normBasic.contains("squadron")
        || normBasic.contains("corsair");
    if (isNaval) {
      String shipOwner = StackSorter.inferPowerFromText(PieceSerializer.normalizeKey(
          !PieceSerializer.isBlank(shipType) ? shipType : basicName));
      if (shipOwner == null) {
        shipOwner = StackSorter.inferPowerFromText(normDisplay);
      }
      Integer fpx = tryParseIntProp(p, "ForcePoolX");
      Integer fpy = tryParseIntProp(p, "ForcePoolY");
      if (fpx != null && fpy != null && fpx > 0 && fpy > 0) {
        return new PoolSlotInfo(
            shipOwner != null ? shipOwner : "Naval", true, 1, LAND_OTHER,
            false, false, new Point(fpx, fpy));
      }
      if (shipOwner != null) {
        Point pt = DEFAULT_NAVAL_POOL_COORDS.get(shipOwner);
        if (pt != null) {
          return new PoolSlotInfo(shipOwner, true, 1, LAND_OTHER, false, false, new Point(pt));
        }
      }
      return null;
    }

    // 2. Knights of St. John (VASSAL Eliminate sends to Independent stack at 1125, 1250)
    if (normBasic.contains("knights") || normDisplay.contains("knights")) {
      return new PoolSlotInfo(
          "Independent", false, 1, LAND_REGULAR, false, false,
          new Point(MINOR_POOL_X, DEFAULT_POOL_Y.get("Independent")));
    }

    // 3. Standard land unit counters (major powers 1/2/4/6, minor/independent 1/2 & 2/4)
    if ("reformer".equals(layer) || StackSorter.REFORMER_NAMES.contains(normBasic)
        || StackSorter.isKnownLeader(normBasic, normDisplay)
        || p.getProperty("Captured") != null) {
      return null;
    }
    String unitType = StackSorter.resolveUnitTypeProp(p);
    if (!"landunit".equals(layer) && PieceSerializer.isBlank(unitType)
        && !normDisplay.contains("regular")
        && !normDisplay.contains("mercenar")
        && !normDisplay.contains("cavalry")) {
      return null;
    }
    ChitSpec spec = extractChitSpec(p, basicName, unitType, displayName, null, null);
    if (spec.power == null || !DEFAULT_POOL_Y.containsKey(spec.power)) {
      return null;
    }
    if (MAJOR_POWERS.contains(spec.power)) {
      int denom = spec.denom > 0 ? spec.denom : extractExplicitDenomination(normBasic);
      Integer x = DEFAULT_MAJOR_POOL_X.get(denom);
      Integer y = DEFAULT_POOL_Y.get(spec.power);
      if (x == null || y == null) return null;
      return new PoolSlotInfo(
          spec.power, false, denom, spec.landKind, false, false, new Point(x, y));
    }
    int denom = spec.denom > 0 ? spec.denom : 1;
    int y = DEFAULT_POOL_Y.get(spec.power);
    return new PoolSlotInfo(
        spec.power, false, denom, spec.landKind,
        spec.dualMinorHalf, spec.dualMinorTwoFour, new Point(MINOR_POOL_X, y));
  }

  private static Integer tryParseIntProp(GamePiece p, String key) {
    String raw = PieceSerializer.strProp(p, key);
    if (PieceSerializer.isBlank(raw)) return null;
    try {
      return Integer.parseInt(raw.trim());
    } catch (NumberFormatException ignored) {
      return null;
    }
  }

  private static PoolChit buildPoolChitFromPiece(
      GamePiece p, String power, int currentKind, int denom) {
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
      ConsolidationResult result) {
    if (cluster.entries.size() < 2) return null;

    Map<String, List<PieceEntry>> groups = new LinkedHashMap<>();
    for (PieceEntry e : cluster.entries) {
      if (e.sea || !PieceSerializer.isBlank(e.hiddenBy)) continue;
      ChitSpec spec = tryExtractEligibleLandChit(
          e.piece, result.virtualLandKinds, result.virtualDenoms);
      if (spec == null) continue;
      String gKey = spec.power + "|" + spec.landKind;
      groups.computeIfAbsent(gKey, k -> new ArrayList<>()).add(e);
    }

    Command batch = new NullCommand();
    for (List<PieceEntry> group : groups.values()) {
      if (group.size() < 2) continue;
      ChitSpec sample = tryExtractEligibleLandChit(
          group.get(0).piece, result.virtualLandKinds, result.virtualDenoms);
      if (sample == null) continue;

      Command c = MAJOR_POWERS.contains(sample.power)
          ? consolidateMajorGroup(
              map, poolState, cluster, group, sample.power, sample.landKind, dryRun, result)
          : consolidateMinorGroup(
              poolState, cluster, group, sample.power, sample.landKind, dryRun, result);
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
      ConsolidationResult result) {
    MajorPlan plan = buildMajorPlan(poolState, cluster, group, power, targetKind, result);
    if (plan == null) {
      return null;
    }
    return applyMajorPlan(
        map, poolState, cluster, group.size(), power, targetKind, plan, dryRun, result);
  }

  private static MajorPlan buildMajorPlan(
      PoolState poolState,
      SortCluster cluster,
      List<PieceEntry> group,
      String power,
      int targetKind,
      ConsolidationResult result) {
    Map<Integer, List<PieceEntry>> onMapByDenom = new HashMap<>();
    Map<Integer, List<PoolChit>> poolByDenom = new HashMap<>();
    for (int d : MAJOR_DENOMS) {
      onMapByDenom.put(d, new ArrayList<>());
      poolByDenom.put(d, new ArrayList<>());
    }

    int totalStrength = 0;
    for (PieceEntry e : group) {
      ChitSpec spec = tryExtractEligibleLandChit(
          e.piece, result.virtualLandKinds, result.virtualDenoms);
      if (spec == null || !onMapByDenom.containsKey(spec.denom)) {
        return null;
      }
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
      return cmp != 0 ? cmp : comparePieceIds(a.piece, b.piece);
    };
    for (int d : MAJOR_DENOMS) {
      onMapByDenom.get(d).sort(keepOrder);
    }

    List<PoolChit> powerPool = poolState.majorByPower.getOrDefault(power, List.of());
    for (PoolChit pc : powerPool) {
      if (pc.supportsKind(targetKind) && poolByDenom.containsKey(pc.denom)) {
        poolByDenom.get(pc.denom).add(pc);
      }
    }
    Comparator<PoolChit> poolOrder = (a, b) -> {
      int cmp = Integer.compare(
          a.currentKind == targetKind ? 0 : 1,
          b.currentKind == targetKind ? 0 : 1);
      return cmp != 0 ? cmp : comparePieceIds(a.piece, b.piece);
    };
    for (int d : MAJOR_DENOMS) {
      poolByDenom.get(d).sort(poolOrder);
    }

    int[] onMapCounts = new int[MAJOR_DENOMS.length];
    int[] poolCounts = new int[MAJOR_DENOMS.length];
    for (int i = 0; i < MAJOR_DENOMS.length; i++) {
      onMapCounts[i] = onMapByDenom.get(MAJOR_DENOMS[i]).size();
      poolCounts[i] = poolByDenom.get(MAJOR_DENOMS[i]).size();
    }

    MajorSolution best = solveMajorConsolidation(totalStrength, onMapCounts, poolCounts);
    if (best == null || best.chitCount >= group.size()) {
      return null;
    }

    List<PieceEntry> returned = new ArrayList<>();
    List<PoolChit> drawn = new ArrayList<>();
    int afterStrength = 0;
    for (int idx = 0; idx < MAJOR_DENOMS.length; idx++) {
      int d = MAJOR_DENOMS[idx];
      int desired = best.counts[idx];
      List<PieceEntry> onList = onMapByDenom.get(d);
      List<PoolChit> plList = poolByDenom.get(d);
      int keepCount = Math.min(desired, onList.size());
      int drawCount = Math.max(0, desired - keepCount);
      if (drawCount > plList.size()) {
        return null;
      }
      for (int k = keepCount; k < onList.size(); k++) {
        returned.add(onList.get(k));
      }
      for (int k = 0; k < drawCount; k++) {
        drawn.add(plList.get(k));
      }
      afterStrength += desired * d;
    }
    if (afterStrength != totalStrength) {
      return null;
    }
    return new MajorPlan(returned, drawn, best.chitCount);
  }

  private static Command applyMajorPlan(
      VASSAL.build.module.Map map,
      PoolState poolState,
      SortCluster cluster,
      int beforeGroupSize,
      String power,
      int targetKind,
      MajorPlan plan,
      boolean dryRun,
      ConsolidationResult result) {
    Command cmd = new NullCommand();
    // Capture cluster anchor metadata before removing returned pieces from cluster.entries
    String baseLayerKey = cluster.entries.get(0).layerKey;
    boolean baseInSnap = cluster.entries.get(0).inSnapRadius;

    for (PieceEntry retEntry : plan.returned) {
      cmd = cmd.append(returnMajorPieceToPool(
          poolState, cluster, retEntry, power, targetKind, dryRun, result));
    }

    List<PoolChit> powerPool = poolState.majorByPower.get(power);
    for (PoolChit pc : plan.drawn) {
      if (powerPool != null) {
        powerPool.remove(pc);
      }
      cmd = cmd.append(drawMajorPieceFromPool(
          map, cluster, pc, targetKind, baseLayerKey, baseInSnap, dryRun, result));
    }

    result.consolidatedChitGroups += 1;
    result.chitsReduced += (beforeGroupSize - plan.targetChitCount);
    result.movedPieces += plan.returned.size() + plan.drawn.size();
    result.anyPoolChange = true;
    result.spaces.add(cluster.spaceName);
    return cmd;
  }

  private static Command returnMajorPieceToPool(
      PoolState poolState,
      SortCluster cluster,
      PieceEntry retEntry,
      String power,
      int targetKind,
      boolean dryRun,
      ConsolidationResult result) {
    Command cmd = new NullCommand();
    GamePiece ret = retEntry.piece;
    ChitSpec retSpec = tryExtractEligibleLandChit(
        ret, result.virtualLandKinds, result.virtualDenoms);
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
      // Piece is not flipped in dry-run, so infer its post-return pool flip capability virtually
      boolean canMerc = (targetKind == LAND_MERCENARY)
          || (canReg && findFlipCommand(ret, LAND_MERCENARY, retDenom) != null);
      boolean canCav = (targetKind == LAND_CAVALRY)
          || (canReg && findFlipCommand(ret, LAND_CAVALRY, retDenom) != null);
      int poolKind = canReg ? LAND_REGULAR : targetKind;
      poolState.majorByPower.computeIfAbsent(power, k -> new ArrayList<>())
          .add(new PoolChit(ret, power, poolKind, retDenom, canReg, canMerc, canCav));
    }

    result.replacedOut.add(ret);
    cluster.entries.remove(retEntry);
    return cmd;
  }

  private static Command drawMajorPieceFromPool(
      VASSAL.build.module.Map map,
      SortCluster cluster,
      PoolChit pc,
      int targetKind,
      String baseLayerKey,
      boolean baseInSnap,
      boolean dryRun,
      ConsolidationResult result) {
    Command cmd = new NullCommand();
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
      result.virtualLandKinds.put(drawnPiece, targetKind);
    }
    cluster.entries.add(new PieceEntry(
        drawnPiece, null, new Point(cluster.targetPoint), baseLayerKey, "",
        cluster.spaceName, false, baseInSnap, cluster.targetPoint));
    return cmd;
  }

  /**
   * Finds the exact minimum-chit combination across {@code {6, 4, 2, 1}} bounded by
   * available on-map plus pool chits, breaking ties by minimum pool swaps and then
   * lexicographically largest descending denominations.
   */
  static MajorSolution solveMajorConsolidation(
      int totalStrength, int[] onMapCounts, int[] poolCounts) {
    int on6 = onMapCounts[0];
    int on4 = onMapCounts[1];
    int on2 = onMapCounts[2];
    int on1 = onMapCounts[3];
    int max6 = on6 + poolCounts[0];
    int max4 = on4 + poolCounts[1];
    int max2 = on2 + poolCounts[2];
    int max1 = on1 + poolCounts[3];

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
      ConsolidationResult result) {
    if (landKind != LAND_REGULAR) return null;

    List<PieceEntry> halfSmall = new ArrayList<>();
    List<PieceEntry> twoFourSmall = new ArrayList<>();
    for (PieceEntry e : group) {
      ChitSpec spec = tryExtractEligibleLandChit(e.piece, null, result.virtualDenoms);
      if (spec == null) continue;
      KeyCommand flipCmd = PieceSerializer.findMatchingKeyCommand(e.piece, "Flip", null);
      if (flipCmd == null || PieceSerializer.resolveKeyStroke(flipCmd) == null) continue;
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
      return cmp != 0 ? cmp : comparePieceIds(a.piece, b.piece);
    };

    Command cmd = new NullCommand();
    int foldedPairs = 0;
    if (halfSmall.size() >= 2) {
      cmd = cmd.append(foldMinorPairs(
          poolState, cluster, power, halfSmall, 1, anchorFirst, dryRun, result));
      foldedPairs += halfSmall.size() / 2;
    }
    if (twoFourSmall.size() >= 2) {
      cmd = cmd.append(foldMinorPairs(
          poolState, cluster, power, twoFourSmall, 2, anchorFirst, dryRun, result));
      foldedPairs += twoFourSmall.size() / 2;
    }

    if (foldedPairs > 0) {
      result.consolidatedChitGroups += 1;
      result.chitsReduced += foldedPairs;
      result.movedPieces += foldedPairs * 2;
      result.anyPoolChange = true;
      result.spaces.add(cluster.spaceName);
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
      ConsolidationResult result) {
    if (list.size() < 2) return new NullCommand();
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
        result.virtualDenoms.put(keep.piece, smallDenom * 2);
      }
      result.replacedOut.add(ret.piece);
      cluster.entries.remove(ret);
    }
    return cmd;
  }

  private static Command movePieceToPool(
      VASSAL.build.module.Map poolMap, GamePiece piece, Point pt) {
    StackMetrics poolMetrics = poolMap.getStackMetrics();
    if (poolMetrics != null && poolMetrics.isStackingEnabled()) {
      return poolMap.placeOrMerge(piece, pt);
    }
    return poolMap.placeAt(piece, pt);
  }

  private static Point resolvePoolSlotPoint(PoolState poolState, String power, int denom) {
    int y = DEFAULT_POOL_Y.getOrDefault(power, 250);
    int x = MAJOR_POWERS.contains(power)
        ? DEFAULT_MAJOR_POOL_X.getOrDefault(denom, 125)
        : MINOR_POOL_X;
    return new Point(x, y);
  }

  static KeyCommand findFlipCommand(GamePiece p, int targetLandKind, int denom) {
    String[] candidates;
    if (targetLandKind == LAND_REGULAR) {
      candidates = denom == 1
          ? new String[] {"Regular", "Regulars"}
          : new String[] {"Regulars", "Regular"};
    } else if (targetLandKind == LAND_MERCENARY) {
      candidates = denom == 1
          ? new String[] {"Mercenary", "Mercenaries"}
          : new String[] {"Mercenaries", "Mercenary"};
    } else if (targetLandKind == LAND_CAVALRY) {
      candidates = new String[] {"Cavalry"};
    } else {
      return null;
    }
    for (String name : candidates) {
      KeyCommand kc = PieceSerializer.findMatchingKeyCommand(p, name, null);
      if (kc != null && PieceSerializer.resolveKeyStroke(kc) != null) {
        return kc;
      }
    }
    return null;
  }

  static Command invokeKeyCommand(GamePiece p, KeyCommand kc) {
    KeyStroke ks = PieceSerializer.resolveKeyStroke(kc);
    if (ks == null) return new NullCommand();
    Command c = p.keyEvent(ks);
    return c != null ? c : new NullCommand();
  }

  private static int comparePieceIds(GamePiece a, GamePiece b) {
    String ia = a.getId() != null ? a.getId() : "";
    String ib = b.getId() != null ? b.getId() : "";
    return ia.compareTo(ib);
  }
}
