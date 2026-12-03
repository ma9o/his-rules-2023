package vassalbridge.impl;

import VASSAL.build.GameModule;
import VASSAL.build.module.Map;
import VASSAL.build.module.PieceWindow;
import VASSAL.build.module.GameState;
import VASSAL.build.module.map.DrawPile;
import VASSAL.build.module.map.boardPicker.Board;
import VASSAL.build.module.map.boardPicker.board.MapGrid;
import VASSAL.build.module.map.boardPicker.board.Region;
import VASSAL.build.module.map.boardPicker.board.RegionGrid;
import VASSAL.build.module.map.boardPicker.board.ZonedGrid;
import VASSAL.build.module.map.boardPicker.board.mapgrid.Zone;
import VASSAL.build.module.properties.MutableProperty;
import VASSAL.build.widget.PieceSlot;
import VASSAL.command.ChangeTracker;
import VASSAL.command.Command;
import VASSAL.counters.Deck;
import VASSAL.counters.Decorator;
import VASSAL.counters.DynamicProperty;
import VASSAL.counters.GamePiece;
import VASSAL.counters.Properties;
import VASSAL.counters.SetGlobalProperty;

import javax.swing.SwingUtilities;
import java.awt.Point;
import java.beans.PropertyChangeListener;
import java.lang.reflect.Field;
import java.util.List;
import java.util.Locale;

/**
 * Runtime patches for known quirks/bugs in Here I Stand (500th Anniversary Edition) 3.5.0.
 */
public final class HisQuirkPatcher {
  private MutableProperty attachedTurnProp;
  private PropertyChangeListener turnListener;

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
    for (Map m : DestinationResolver.getAllMaps()) {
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
    if (turnListener == null) {
      MutableProperty turnProp = gm.getMutableProperty("Turn");
      if (turnProp != null) {
        attachedTurnProp = turnProp;
        turnListener = evt -> {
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
        };
        turnProp.addMutablePropertyChangeListener(turnListener);
      }
    }
  }

  public void shutdown() {
    if (attachedTurnProp != null && turnListener != null) {
      attachedTurnProp.removeMutablePropertyChangeListener(turnListener);
    }
    attachedTurnProp = null;
    turnListener = null;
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

  private static void patchVpCaps(GameModule gm) {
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
      DrawPile mainPile = DestinationResolver.findDrawPileRequired("Cards");
      DrawPile varPile = DestinationResolver.findDrawPileRequired("Variable");
      Deck mainDeck = DestinationResolver.resolveLiveDeck(mainPile);
      Deck varDeck = DestinationResolver.resolveLiveDeck(varPile);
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
      String bn = inner != null ? inner.getName() : PieceSerializer.strProp(p, "BasicName");
      if (basicName.equals(bn)) {
        return Decorator.getOutermost(p);
      }
    }
    return null;
  }
}
