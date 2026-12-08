package vassalbridge.impl;

import VASSAL.build.GameModule;
import VASSAL.counters.ActionButton;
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
import VASSAL.counters.Properties;
import VASSAL.counters.Stack;
import VASSAL.tools.NamedKeyStroke;

import org.w3c.dom.Document;
import org.w3c.dom.Element;
import org.w3c.dom.Node;
import org.w3c.dom.NodeList;

import javax.swing.KeyStroke;
import javax.xml.parsers.DocumentBuilder;
import javax.xml.parsers.DocumentBuilderFactory;
import java.awt.Point;
import java.io.InputStream;
import java.text.Normalizer;
import java.util.ArrayList;
import java.util.Collection;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.regex.Pattern;

/**
 * Serializes VASSAL maps and pieces to JSON-friendly maps, extracts piece
 * traits/commands, caches card SVG rules text, and filters PlayerHand placeholders.
 */
public final class PieceSerializer {
  private static final Pattern COMBINING_MARKS = Pattern.compile("\\p{InCombiningDiacriticalMarks}+");
  private final ConcurrentHashMap<String, String> svgTextCache = new ConcurrentHashMap<>();

  public Map<String, Object> serializeMap(
      VASSAL.build.module.Map map, boolean unmask, String locationFilter, String zoneFilter,
      String searchFilter, boolean includeCommands, boolean groupByLocation) {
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

    List<GamePiece> pieces = collectFlatPieces(map, false);
    List<Map<String, Object>> piecesOut = new ArrayList<>();
    Map<String, List<Map<String, Object>>> byLocation =
        groupByLocation ? new LinkedHashMap<>() : null;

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

      Map<String, Object> pm = serializePiece(p, includeCommands, unmask);
      piecesOut.add(pm);
      if (byLocation != null) {
        String bucket = (loc != null && !loc.isEmpty()) ? loc : ((zn != null && !zn.isEmpty()) ? zn : "(unlocated)");
        byLocation.computeIfAbsent(bucket, k -> new ArrayList<>()).add(pm);
      }
    }

    Map<String, Object> out = new LinkedHashMap<>();
    out.put("pieceCount", piecesOut.size());
    if (byLocation != null) {
      out.put("byLocation", byLocation);
    }
    out.put("pieces", piecesOut);
    return out;
  }

  public Map<String, Object> serializePiece(GamePiece rawPiece, boolean includeCommands, boolean unmask) {
    GamePiece p = Decorator.getOutermost(rawPiece);
    Map<String, Object> m = new LinkedHashMap<>();
    m.put("id", p.getId());
    String nameStr = safeName(p, unmask);
    m.put("name", nameStr);

    GamePiece innermost = Decorator.getInnermost(p);
    String basicName = innermost != null ? innermost.getName() : strProp(p, "BasicName");
    m.put("basicName", basicName);

    VASSAL.build.module.Map map = p.getMap();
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

    Map<String, Object> props = extractPieceProperties(p, unmask);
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

    // Attach SVG card text automatically for cards (Home Cards, Main Deck, Diplomacy Deck)
    boolean isCard = "1".equals(String.valueOf(props.get("Card"))) || "1".equals(String.valueOf(props.get("Home")));
    if (isCard) {
      String img = findSvgImageName(p);
      if (img != null) {
        m.put("image", img);
        String cardText = readSvgTextCached(img);
        if (!isBlank(cardText)) {
          m.put("cardText", cardText);
        }
      }
    }

    if (includeCommands) {
      m.put("commands", extractKeyCommands(p));
    }
    return m;
  }

  public static String findSvgImageName(GamePiece p) {
    GamePiece innermost = Decorator.getInnermost(p);
    if (innermost instanceof BasicPiece) {
      Set<String> imgNames = new LinkedHashSet<>();
      ((BasicPiece) innermost).addLocalImageNames(imgNames);
      for (String img : imgNames) {
        if (img != null && img.toLowerCase(Locale.ROOT).endsWith(".svg")) {
          return img;
        }
      }
    }
    return null;
  }

  public String readSvgTextCached(String imageName) {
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

  public static void collectLeafText(Node node, StringBuilder out) {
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

  public static String safeName(GamePiece p, boolean unmask) {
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

  public static Map<String, Object> extractPieceProperties(GamePiece p, boolean unmask) {
    Map<String, Object> props = new LinkedHashMap<>();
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

  public static boolean isNoisyProp(String key) {
    return key.endsWith("Rpt") || "Layer".equals(key) || "InventoryOrder".equals(key);
  }

  public static final class ResolvedPieceCommand {
    public final String label;
    public final KeyStroke keyStroke;
    public final boolean actionButton;

    public ResolvedPieceCommand(String label, KeyStroke keyStroke, boolean actionButton) {
      this.label = label;
      this.keyStroke = keyStroke;
      this.actionButton = actionButton;
    }
  }

  public static List<Map<String, Object>> extractKeyCommands(GamePiece p) {
    List<Map<String, Object>> out = new ArrayList<>();
    Set<String> seen = new HashSet<>();
    Object raw = p.getProperty(Properties.KEY_COMMANDS);
    if (raw instanceof KeyCommand[]) {
      KeyCommand[] cmds = (KeyCommand[]) raw;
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

        Map<String, Object> m = new LinkedHashMap<>();
        m.put("name", name);
        if (namedKey != null) m.put("namedKey", namedKey);
        if (ks != null) m.put("keyStroke", ks.toString());
        out.add(m);
      }
    }

    // Also expose click-triggered ActionButton traits (e.g., Power Card KeyBoxUnrest ToggleUnrest).
    GamePiece cur = Decorator.getOutermost(p);
    while (cur instanceof Decorator) {
      if (cur instanceof ActionButton) {
        ActionButton ab = (ActionButton) cur;
        String desc = ab.getDescriptionField();
        List<NamedKeyStroke> strokes = ab.getNamedKeyStrokeList();
        if (strokes != null) {
          for (NamedKeyStroke nks : strokes) {
            if (nks == null || nks.isNull()) continue;
            KeyStroke ks = nks.getKeyStroke();
            if (ks == null) continue;
            String namedKey = nks.isNamed() ? nks.getName() : null;
            String name = !isBlank(desc) ? desc.trim() : (!isBlank(namedKey) ? namedKey : ks.toString());
            String dedup = name + "|" + (namedKey != null ? namedKey : String.valueOf(ks));
            if (!seen.add(dedup)) continue;

            Map<String, Object> m = new LinkedHashMap<>();
            m.put("name", name);
            if (namedKey != null) m.put("namedKey", namedKey);
            m.put("keyStroke", ks.toString());
            m.put("actionButton", true);
            out.add(m);
          }
        }
      }
      cur = ((Decorator) cur).getInner();
    }
    return out;
  }

  public static ResolvedPieceCommand resolvePieceCommand(GamePiece p, String commandName, String keyName) {
    KeyCommand matched = findMatchingKeyCommand(p, commandName, keyName);
    if (matched != null) {
      return new ResolvedPieceCommand(matched.getName(), resolveKeyStroke(matched), false);
    }

    String normCmd = isBlank(commandName) ? null : normalizeKey(commandName);
    String normKey = isBlank(keyName) ? null : normalizeKey(keyName);
    ResolvedPieceCommand ciMatch = null;
    ResolvedPieceCommand keyMatch = null;

    GamePiece cur = Decorator.getOutermost(p);
    while (cur instanceof Decorator) {
      if (cur instanceof ActionButton) {
        ActionButton ab = (ActionButton) cur;
        String desc = ab.getDescriptionField();
        String normDesc = isBlank(desc) ? null : normalizeKey(desc);
        List<NamedKeyStroke> strokes = ab.getNamedKeyStrokeList();
        if (strokes != null) {
          for (NamedKeyStroke nks : strokes) {
            if (nks == null || nks.isNull()) continue;
            KeyStroke ks = nks.getKeyStroke();
            if (ks == null) continue;
            String nk = nks.isNamed() ? nks.getName() : null;
            String normNk = isBlank(nk) ? null : normalizeKey(nk);
            String label = !isBlank(desc) ? desc.trim() : (!isBlank(nk) ? nk : ks.toString());

            if (commandName != null) {
              if ((!isBlank(desc) && commandName.equals(desc.trim())) || (nk != null && commandName.equals(nk))) {
                return new ResolvedPieceCommand(label, ks, true);
              }
              if (ciMatch == null && ((normDesc != null && normDesc.equals(normCmd)) || (normNk != null && normNk.equals(normCmd)))) {
                ciMatch = new ResolvedPieceCommand(label, ks, true);
              }
            }
            if (normKey != null && normNk != null && normNk.equals(normKey)) {
              keyMatch = new ResolvedPieceCommand(label, ks, true);
            } else if (normCmd != null && normNk != null && normNk.equals(normCmd) && keyMatch == null) {
              keyMatch = new ResolvedPieceCommand(label, ks, true);
            }
          }
        }
      }
      cur = ((Decorator) cur).getInner();
    }
    if (ciMatch != null) return ciMatch;
    return keyMatch;
  }

  public static KeyCommand findMatchingKeyCommand(GamePiece p, String commandName, String keyName) {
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

  public static KeyStroke resolveKeyStroke(KeyCommand kc) {
    if (kc == null) return null;
    KeyStroke ks = kc.getKeyStroke();
    if (ks == null && kc.getNamedKeyStroke() != null) {
      ks = kc.getNamedKeyStroke().getKeyStroke();
    }
    return ks;
  }

  public static List<GamePiece> collectFlatPieces(VASSAL.build.module.Map map, boolean includeDecks) {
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

  public static boolean isHandPlaceholderPiece(GamePiece p) {
    GamePiece inner = Decorator.getInnermost(p);
    String bn = inner != null ? inner.getName() : strProp(p, "BasicName");
    if (!isBlank(bn)) return false;
    String nm = safeName(p, true);
    if (!isBlank(nm)) return false;
    return Boolean.TRUE.equals(p.getProperty(Properties.NON_MOVABLE));
  }

  public static List<GamePiece> collectHandPieces(VASSAL.build.module.Map handMap) {
    List<GamePiece> raw = collectFlatPieces(handMap, false);
    List<GamePiece> out = new ArrayList<>(raw.size());
    for (GamePiece p : raw) {
      if (!isHandPlaceholderPiece(p)) {
        out.add(p);
      }
    }
    return out;
  }

  static String strProp(GamePiece p, String key) {
    Object v = p.getProperty(key);
    return v == null ? null : String.valueOf(v);
  }

  static boolean isBlank(String s) {
    return s == null || s.trim().isEmpty();
  }

  static String normalizeKey(String s) {
    if (s == null) return "";
    String decomposed = Normalizer.normalize(s, Normalizer.Form.NFD);
    String stripped = COMBINING_MARKS.matcher(decomposed).replaceAll("");
    return stripped.trim().toLowerCase(Locale.ROOT);
  }

  static boolean containsIgnoreCase(Collection<String> list, String needle) {
    if (needle == null) return false;
    for (String s : list) {
      if (needle.equalsIgnoreCase(s)) return true;
    }
    return false;
  }
}
