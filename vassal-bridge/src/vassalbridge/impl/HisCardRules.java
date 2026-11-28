package vassalbridge.impl;

import VASSAL.build.GameModule;
import VASSAL.build.module.Map;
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
import java.util.Set;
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
    for (java.util.Map<String, Object> cmd : PieceSerializer.extractKeyCommands(p)) {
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
    Deck diploDeck = BridgeService.resolveLiveDeck(diploDp);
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
    BridgeService.repaintAllMaps();
    return stray.size();
  }

  /**
   * Fog-of-war-safe server-side Response/Combat card gate for `msg.py react`.
   * Inspects ONLY non-locked AI hands internally and returns ONLY side names that hold at least
   * one trigger-matching card — never card names, IDs, or counts, and NEVER inspects the human hand.
   */
  public static java.util.Map<String, Object> checkReactionEligibility(
      BridgeService bridge, java.util.Map<String, Object> body) {
    String trigger = PieceSerializer.normalizeKey(BridgeService.str(body, "trigger"));
    if (PieceSerializer.isBlank(trigger)) {
      throw new HttpException(400, "Provide 'trigger' (move, charles_transfer, piracy, naval_move, "
          + "naval_intercept, naval_avoid, naval_combat, naval_combat_post, assault, assault_post, "
          + "field_battle_step1, field_battle_combat, field_battle_post, event, papal_bull_cranmer, "
          + "debate_german, halleys_comet)");
    }
    String actorSide = bridge.resolveSideName(BridgeService.str(body, "actor"));
    boolean hasLeader = BridgeService.bool(body, "hasLeader", false);
    boolean isMandatory = BridgeService.bool(body, "isMandatory", false);
    boolean isNonPapalHome = BridgeService.bool(body, "isNonPapalHome", false);
    boolean includeAttacker = BridgeService.bool(body, "includeAttacker", false);
    boolean includeHalleys = BridgeService.bool(body, "includeHalleys", false);

    Set<String> combatSides = new LinkedHashSet<>();
    for (String s : BridgeService.readIdList(body, "combatSides", "combatSide")) {
      String r = bridge.resolveSideName(s);
      if (r != null) combatSides.add(r);
    }
    Set<String> onlySides = new LinkedHashSet<>();
    for (String s : BridgeService.readIdList(body, "sides", "side")) {
      String r = bridge.resolveSideName(s);
      if (r != null) onlySides.add(r);
    }

    String seated = bridge.getSeatedSide();
    List<String> eligibleSides = new ArrayList<>();
    boolean humanSkipped = false;

    for (Map m : BridgeService.getAllMaps()) {
      if (!(m instanceof PlayerHand)) continue;
      String handSide = bridge.resolveHandSide(m);
      if (handSide == null) continue;
      if (bridge.isHumanLockedPrivateMap(m)
          || (bridge.isLockHumanHand() && seated != null && seated.equalsIgnoreCase(handSide))) {
        humanSkipped = true;
        continue;
      }
      if (!onlySides.isEmpty() && !BridgeService.containsIgnoreCase(onlySides, handSide)) continue;

      boolean isActor = (actorSide != null && actorSide.equalsIgnoreCase(handSide));
      boolean inCombat = combatSides.isEmpty() || BridgeService.containsIgnoreCase(combatSides, handSide);

      boolean matched = false;
      for (GamePiece p : PieceSerializer.collectHandPieces(m)) {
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

  public static boolean pieceMatchesReactionTrigger(
      GamePiece p, String side, String trigger, boolean isActor, boolean hasLeader,
      boolean isMandatory, boolean isNonPapalHome, boolean includeAttacker,
      boolean inCombat, boolean includeHalleys) {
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
}
