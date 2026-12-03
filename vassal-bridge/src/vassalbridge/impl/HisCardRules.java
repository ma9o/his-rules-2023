package vassalbridge.impl;

import VASSAL.build.GameModule;
import VASSAL.build.module.PlayerHand;
import VASSAL.build.module.map.DrawPile;
import VASSAL.command.Command;
import VASSAL.command.NullCommand;
import VASSAL.counters.Deck;
import VASSAL.counters.Decorator;
import VASSAL.counters.GamePiece;
import vassalbridge.impl.MiniHttpServer.HttpException;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.function.Predicate;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Here I Stand card classification, 2-player (D) deck purging, and
 * fog-of-war-safe Response/Combat card eligibility checking.
 */
public final class HisCardRules {
  private static final Pattern CARD_SVG_NUM_PATTERN =
      Pattern.compile("HIS-(\\d+)(?:-2P)?\\.svg", Pattern.CASE_INSENSITIVE);

  private HisCardRules() {}

  public static int extractCardNumber(GamePiece p) {
    String img = PieceSerializer.findSvgImageName(p);
    if (img != null) {
      Matcher m = CARD_SVG_NUM_PATTERN.matcher(img);
      if (m.find()) {
        try {
          return Integer.parseInt(m.group(1));
        } catch (NumberFormatException ignored) {}
      }
    }
    return -1;
  }

  public static boolean isTwoPlayerDiplomacyCard(GamePiece p) {
    int num = extractCardNumber(p);
    if (num >= 200) return true;
    String nm = PieceSerializer.safeName(p, true);
    if (nm != null && nm.trim().endsWith("(D)")) return true;
    GamePiece innermost = Decorator.getInnermost(p);
    return innermost != null && innermost.getName() != null && innermost.getName().trim().endsWith("(D)");
  }

  public static boolean isMandatoryEventCard(GamePiece p) {
    for (Map<String, Object> cmd : PieceSerializer.extractKeyCommands(p)) {
      String nm = String.valueOf(cmd.getOrDefault("name", "")).toLowerCase(Locale.ROOT);
      if (nm.contains("mandatory")) return true;
    }
    int num = extractCardNumber(p);
    // All 500th Anniversary Mandatory Event card numbers (8..23, 113..114)
    return (num >= 8 && num <= 23) || num == 113 || num == 114;
  }

  public static int purgeTwoPlayerDiplomacyFromDeck(Deck cardsDeck) {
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
    Deck diploDeck = DestinationResolver.resolveLiveDeck(diploDp);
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
    DestinationResolver.repaintAllMaps();
    return stray.size();
  }

  /**
   * Fog-of-war-safe server-side Response/Combat card gate for `./his react`.
   * Inspects ONLY non-locked AI hands internally and returns ONLY side names that hold at least
   * one trigger-matching card — never card names, IDs, or counts, and NEVER inspects the human hand.
   */
  public static Map<String, Object> checkReactionEligibility(
      Map<String, Object> body,
      boolean lockHumanHand,
      String seatedSide,
      Predicate<VASSAL.build.module.Map> humanLockedPrivateMap) {
    String trigger = PieceSerializer.normalizeKey(Json.str(body, "trigger"));
    if (PieceSerializer.isBlank(trigger)) {
      throw new HttpException(400, "Provide 'trigger' (move, charles_transfer, piracy, naval_move, "
          + "naval_intercept, naval_avoid, naval_combat, naval_combat_post, assault, assault_post, "
          + "field_battle_step1, field_battle_combat, field_battle_post, event, papal_bull_cranmer, "
          + "debate_german, halleys_comet)");
    }
    String actorSide = DestinationResolver.resolveSideName(Json.str(body, "actor"));
    boolean hasLeader = Json.bool(body, "hasLeader", false);
    boolean isMandatory = Json.bool(body, "isMandatory", false);
    boolean isNonPapalHome = Json.bool(body, "isNonPapalHome", false);
    boolean includeAttacker = Json.bool(body, "includeAttacker", false);
    boolean includeHalleys = Json.bool(body, "includeHalleys", false);
    boolean hasMercs = Json.bool(body, "hasMercs", true);
    boolean hasHapsburgRegulars3 = Json.bool(body, "hasHapsburgRegulars3", true);
    boolean checkMercResponses = Json.bool(body, "checkMercResponses", true);

    Set<String> combatSides = new LinkedHashSet<>();
    for (String s : Json.readIdList(body, "combatSides", "combatSide")) {
      String r = DestinationResolver.resolveSideName(s);
      if (r != null) combatSides.add(r);
    }
    Set<String> defenderSides = new LinkedHashSet<>();
    for (String s : Json.readIdList(body, "defenderSides", "defenderSide")) {
      String r = DestinationResolver.resolveSideName(s);
      if (r != null) defenderSides.add(r);
    }
    Set<String> threatenedSides = new LinkedHashSet<>();
    for (String s : Json.readIdList(body, "threatenedSides", "threatenedSide")) {
      String r = DestinationResolver.resolveSideName(s);
      if (r != null) threatenedSides.add(r);
    }
    Set<String> onlySides = new LinkedHashSet<>();
    for (String s : Json.readIdList(body, "sides", "side")) {
      String r = DestinationResolver.resolveSideName(s);
      if (r != null) onlySides.add(r);
    }

    // Optional private per-side muted card titles from `.his-runtime.json` standing watch rules
    Map<String, Set<String>> excludedCardsBySide = new LinkedHashMap<>();
    Object rawExcl = body.get("excludeCardsBySide");
    if (rawExcl instanceof Map<?, ?>) {
      for (Map.Entry<?, ?> entry : ((Map<?, ?>) rawExcl).entrySet()) {
        String sideName = DestinationResolver.resolveSideName(
            entry.getKey() == null ? null : String.valueOf(entry.getKey()));
        if (sideName == null) continue;
        Set<String> muted = new LinkedHashSet<>();
        Object val = entry.getValue();
        if (val instanceof List<?>) {
          for (Object item : (List<?>) val) {
            if (item != null) {
              String norm = PieceSerializer.normalizeKey(String.valueOf(item));
              if (!norm.isEmpty()) muted.add(norm);
            }
          }
        }
        if (!muted.isEmpty()) {
          excludedCardsBySide.put(sideName.toLowerCase(Locale.ROOT), muted);
        }
      }
    }

    boolean combatHasOttoman = PieceSerializer.containsIgnoreCase(combatSides, "Ottoman");
    boolean combatHasHapsburgs = PieceSerializer.containsIgnoreCase(combatSides, "Hapsburgs");
    boolean lutherAlive = isLutherAlive();

    List<String> eligibleSides = new ArrayList<>();
    boolean humanSkipped = false;

    for (VASSAL.build.module.Map m : DestinationResolver.getAllMaps()) {
      if (!(m instanceof PlayerHand)) continue;
      String handSide = DestinationResolver.resolveHandSide(m);
      if (handSide == null) continue;
      if (humanLockedPrivateMap.test(m)
          || (lockHumanHand && seatedSide != null && seatedSide.equalsIgnoreCase(handSide))) {
        humanSkipped = true;
        continue;
      }
      if (!onlySides.isEmpty() && !PieceSerializer.containsIgnoreCase(onlySides, handSide)) continue;

      Set<String> mutedCards = excludedCardsBySide.get(handSide.toLowerCase(Locale.ROOT));
      if (mutedCards != null && (mutedCards.contains("*") || mutedCards.contains("all"))) {
        continue;
      }

      boolean isActor = (actorSide != null && actorSide.equalsIgnoreCase(handSide));
      boolean inCombat = combatSides.isEmpty() || PieceSerializer.containsIgnoreCase(combatSides, handSide);
      boolean isDefender = defenderSides.isEmpty()
          ? (!isActor && inCombat)
          : PieceSerializer.containsIgnoreCase(defenderSides, handSide);
      boolean isThreatened = threatenedSides.isEmpty()
          || PieceSerializer.containsIgnoreCase(threatenedSides, handSide);

      boolean matched = false;
      for (GamePiece p : PieceSerializer.collectHandPieces(m)) {
        if (mutedCards != null && isCardMuted(p, mutedCards)) {
          continue;
        }
        if (pieceMatchesReactionTrigger(
            p, handSide, trigger, isActor, hasLeader,
            isMandatory, isNonPapalHome, includeAttacker, inCombat, includeHalleys,
            hasMercs, hasHapsburgRegulars3, checkMercResponses, isDefender,
            isThreatened, combatHasOttoman, combatHasHapsburgs, lutherAlive)) {
          matched = true;
          break;
        }
      }
      if (matched) {
        eligibleSides.add(handSide);
      }
    }

    Map<String, Object> out = new LinkedHashMap<>();
    out.put("ok", true);
    out.put("trigger", trigger);
    out.put("eligibleSides", eligibleSides);
    out.put("humanSkipped", humanSkipped);
    return out;
  }

  private static boolean isCardMuted(GamePiece p, Set<String> mutedCards) {
    String normTitle = PieceSerializer.normalizeKey(PieceSerializer.safeName(p, true));
    if (!normTitle.isEmpty() && mutedCards.contains(normTitle)) return true;
    int num = extractCardNumber(p);
    if (num > 0 && mutedCards.contains(String.valueOf(num))) return true;
    return false;
  }

  private static boolean isLutherAlive() {
    boolean foundTargetMap = false;
    for (VASSAL.build.module.Map m : DestinationResolver.getAllMaps()) {
      String mapName = m.getMapName();
      boolean isReligionMap = "Religion".equalsIgnoreCase(mapName);
      boolean isMainMap = "Map".equalsIgnoreCase(mapName);
      if (!isReligionMap && !isMainMap) continue;
      foundTargetMap = true;
      for (GamePiece p : PieceSerializer.collectFlatPieces(m, false)) {
        GamePiece inner = Decorator.getInnermost(p);
        String bn = inner != null ? inner.getName() : PieceSerializer.strProp(p, "BasicName");
        if (bn == null || !"Luther".equalsIgnoreCase(bn.trim())) continue;
        // On "Map", require DebateVal so the Wittenberg reformer marker does not mask a burned Luther
        if (isMainMap && PieceSerializer.isBlank(PieceSerializer.strProp(p, "DebateVal"))) {
          continue;
        }
        String loc = PieceSerializer.strProp(p, "LocationName");
        if (loc == null || !"offboard".equalsIgnoreCase(loc.trim())) {
          return true;
        }
      }
    }
    return !foundTargetMap; // safe fallback if map names differ
  }

  public static boolean pieceMatchesReactionTrigger(
      GamePiece p, String side, String trigger, boolean isActor, boolean hasLeader,
      boolean isMandatory, boolean isNonPapalHome, boolean includeAttacker,
      boolean inCombat, boolean includeHalleys,
      boolean hasMercs, boolean hasHapsburgRegulars3, boolean checkMercResponses,
      boolean isDefender, boolean isThreatened, boolean combatHasOttoman,
      boolean combatHasHapsburgs, boolean lutherAlive) {
    int num = extractCardNumber(p);
    String normTitle = PieceSerializer.normalizeKey(PieceSerializer.safeName(p, true));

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
        // Only wake Landsknechts / Swiss Mercenaries on moves with contested/threatened targets;
        // field_battle_step1 & assault still check them directly.
        if (checkMercResponses && isThreatened && (isLandsknechts || isSwissMercs)) return true;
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
        if (isDefender && hasMercs && isMercRestless) return true;
        return false;
      case "assault_post":
        return isSiegeArt;
      case "field_battle_step1":
        return isLandsknechts || isSwissMercs;
      case "field_battle_combat":
        if (!inCombat) return false;
        if (isActor && !includeAttacker) return false;
        if (isArquebusiers || isFieldArt || isSurprise) return true;
        if (isMercBribed) {
          return hasMercs && !"Ottoman".equalsIgnoreCase(side) && !combatHasOttoman;
        }
        if (isTercios) {
          return "Hapsburgs".equalsIgnoreCase(side) || (combatHasHapsburgs && hasHapsburgRegulars3);
        }
        return false;
      case "field_battle_post":
        return inCombat && "Ottoman".equalsIgnoreCase(side) && isJanissaries;
      case "event":
        if (isActor || isMandatory || isNonPapalHome) return false;
        return lutherAlive && "Protestant".equalsIgnoreCase(side) && isWartburg;
      case "papal_bull_cranmer":
        if (isActor) return false;
        if (lutherAlive && "Protestant".equalsIgnoreCase(side) && isWartburg) return true;
        if ("England".equalsIgnoreCase(side) && isCromwell) return true;
        return false;
      case "debate_german":
        return lutherAlive && "Protestant".equalsIgnoreCase(side) && isHereIStand;
      case "halleys_comet":
        return !isActor && isHalleys;
      default:
        throw new HttpException(400, "Unknown reaction trigger '" + trigger + "'");
    }
  }
}
