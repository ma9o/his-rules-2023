package vassalbridge.impl;

import vassalbridge.impl.MiniHttpServer.HttpException;

import javax.swing.AbstractButton;
import javax.swing.JComboBox;
import javax.swing.JDialog;
import javax.swing.JLabel;
import javax.swing.JOptionPane;
import javax.swing.SwingUtilities;
import javax.swing.text.JTextComponent;
import java.awt.Component;
import java.awt.Container;
import java.awt.Window;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * Inspects and interacts with showing Swing JDialogs and JOptionPanes on the EDT.
 */
public final class DialogController {

  /**
   * Dismisses any currently showing Swing dialogs (e.g. welcome wizards before loading a save).
   */
  public void dismissShowingDialogs() {
    for (Window w : Window.getWindows()) {
      if (w instanceof JDialog && w.isShowing()) {
        w.setVisible(false);
        w.dispose();
      }
    }
  }

  public Map<String, Object> getDialogs() {
    List<Map<String, Object>> dialogs = new ArrayList<>();
    for (Window w : Window.getWindows()) {
      if (!(w instanceof JDialog) || !w.isShowing()) continue;
      JDialog d = (JDialog) w;
      List<String> texts = new ArrayList<>();
      List<AbstractButton> buttons = new ArrayList<>();
      List<JComboBox<?>> combos = new ArrayList<>();
      List<JTextComponent> inputs = new ArrayList<>();
      collectDialogWidgets(d, texts, buttons, combos, inputs);

      List<String> btnLabels = new ArrayList<>();
      for (AbstractButton b : buttons) {
        if (!b.isEnabled()) continue;
        String lbl = b.getText();
        if (!PieceSerializer.isBlank(lbl)) btnLabels.add(lbl.trim());
      }
      List<Map<String, Object>> comboInfo = new ArrayList<>();
      for (JComboBox<?> cb : combos) {
        Map<String, Object> ci = new LinkedHashMap<>();
        List<String> items = new ArrayList<>();
        for (int i = 0; i < cb.getItemCount(); i++) {
          Object item = cb.getItemAt(i);
          items.add(item == null ? "" : String.valueOf(item));
        }
        ci.put("items", items);
        Object sel = cb.getSelectedItem();
        ci.put("selected", sel == null ? null : String.valueOf(sel));
        comboInfo.add(ci);
      }

      Map<String, Object> info = new LinkedHashMap<>();
      info.put("title", d.getTitle());
      info.put("modal", d.isModal());
      info.put("texts", texts);
      info.put("buttons", btnLabels);
      if (!comboInfo.isEmpty()) info.put("combos", comboInfo);
      info.put("inputCount", inputs.size());
      dialogs.add(info);
    }
    Map<String, Object> out = new LinkedHashMap<>();
    out.put("ok", true);
    out.put("count", dialogs.size());
    out.put("dialogs", dialogs);
    return out;
  }

  public Map<String, Object> respondToDialog(Map<String, Object> body) {
    String titleFilter = Json.str(body, "title");
    String buttonReq = Json.str(body, "button");
    String selectReq = Json.str(body, "select");
    String textReq = Json.str(body, "text");
    boolean dismiss = Json.bool(body, "dismiss", false);

    JDialog target = findTargetDialog(titleFilter);

    List<String> texts = new ArrayList<>();
    List<AbstractButton> buttons = new ArrayList<>();
    List<JComboBox<?>> combos = new ArrayList<>();
    List<JTextComponent> inputs = new ArrayList<>();
    collectDialogWidgets(target, texts, buttons, combos, inputs);

    Object selectedObj = null;
    String selectedItem = null;
    if (!PieceSerializer.isBlank(selectReq)) {
      String want = selectReq.trim().toLowerCase(Locale.ROOT);
      Object[] hit = findAndSelectComboItem(combos, want, true);
      if (hit == null) {
        hit = findAndSelectComboItem(combos, want, false);
      }
      if (hit == null) {
        throw new HttpException(400, "No combo option matched select='" + selectReq + "'");
      }
      selectedObj = hit[0];
      selectedItem = (String) hit[1];
    } else if (!combos.isEmpty()) {
      selectedObj = combos.get(0).getSelectedItem();
      if (selectedObj != null) selectedItem = String.valueOf(selectedObj);
    }

    if (textReq != null) {
      for (JTextComponent tc : inputs) {
        if (tc.isEditable() && tc.isEnabled()) {
          tc.setText(textReq);
          break;
        }
      }
    }

    AbstractButton chosenBtn = PieceSerializer.isBlank(buttonReq) ? null : findMatchingButton(buttons, buttonReq);

    final JOptionPane optionPane = findOptionPane(target);
    Map<String, Object> out = new LinkedHashMap<>();
    out.put("ok", true);
    out.put("title", target.getTitle());
    if (selectedItem != null) out.put("selected", selectedItem);
    out.put("isOptionPane", optionPane != null);

    if (chosenBtn != null) {
      final AbstractButton btnToClick = chosenBtn;
      final String btnText = btnToClick.getText() == null ? "" : btnToClick.getText().trim();
      final Object inputVal = textReq != null ? textReq : selectedObj;
      out.put("clickedButton", btnText);
      SwingUtilities.invokeLater(() -> {
        if (optionPane != null) {
          if (inputVal != null) {
            optionPane.setInputValue(inputVal);
          }
          Object optVal = resolveOptionPaneValue(optionPane, btnText);
          if (optVal != null) {
            optionPane.setValue(optVal);
          } else {
            btnToClick.doClick(0);
          }
        } else {
          btnToClick.doClick(0);
        }
        if (target.isShowing()) {
          target.setVisible(false);
          target.dispose();
        }
      });
    } else if (dismiss) {
      out.put("dismissed", true);
      SwingUtilities.invokeLater(() -> {
        if (optionPane != null) {
          optionPane.setValue(JOptionPane.CLOSED_OPTION);
        }
        target.setVisible(false);
        target.dispose();
      });
    } else {
      throw new HttpException(400, "Provide 'button' (e.g. 'No' or 'OK') or 'dismiss': true");
    }
    return out;
  }

  private void collectDialogWidgets(
      Component comp,
      List<String> texts,
      List<AbstractButton> buttons,
      List<JComboBox<?>> combos,
      List<JTextComponent> inputs) {
    if (comp == null || !comp.isVisible()) return;
    if (comp instanceof JLabel) {
      String t = ((JLabel) comp).getText();
      if (!PieceSerializer.isBlank(t)) {
        String plain = t.replaceAll("<[^>]+>", " ").replaceAll("\\s+", " ").trim();
        if (!plain.isEmpty()) texts.add(plain);
      }
    } else if (comp instanceof AbstractButton) {
      buttons.add((AbstractButton) comp);
    } else if (comp instanceof JComboBox<?>) {
      combos.add((JComboBox<?>) comp);
    } else if (comp instanceof JTextComponent) {
      JTextComponent tc = (JTextComponent) comp;
      inputs.add(tc);
      String t = tc.getText();
      if (!PieceSerializer.isBlank(t)) texts.add(t.trim());
    }
    if (comp instanceof Container) {
      for (Component child : ((Container) comp).getComponents()) {
        collectDialogWidgets(child, texts, buttons, combos, inputs);
      }
    }
  }

  private JOptionPane findOptionPane(Component comp) {
    if (comp == null) return null;
    if (comp instanceof JOptionPane) return (JOptionPane) comp;
    if (comp instanceof Container) {
      for (Component child : ((Container) comp).getComponents()) {
        JOptionPane found = findOptionPane(child);
        if (found != null) return found;
      }
    }
    return null;
  }

  private static JDialog findTargetDialog(String titleFilter) {
    List<JDialog> modalMatches = new ArrayList<>();
    List<JDialog> otherMatches = new ArrayList<>();
    String wantTitle = PieceSerializer.isBlank(titleFilter)
        ? null
        : titleFilter.trim().toLowerCase(Locale.ROOT);
    for (Window w : Window.getWindows()) {
      if (!(w instanceof JDialog) || !w.isShowing()) continue;
      JDialog d = (JDialog) w;
      if (wantTitle != null) {
        String dt = d.getTitle() == null ? "" : d.getTitle();
        if (!dt.toLowerCase(Locale.ROOT).contains(wantTitle)) {
          continue;
        }
      }
      if (d.isModal()) modalMatches.add(d);
      else otherMatches.add(d);
    }
    List<JDialog> matching = !modalMatches.isEmpty() ? modalMatches : otherMatches;
    if (matching.isEmpty()) {
      throw new HttpException(404,
          "No showing JDialog found" + (PieceSerializer.isBlank(titleFilter) ? "" : " matching title '" + titleFilter + "'"));
    }
    return matching.get(matching.size() - 1);
  }

  private static Object[] findAndSelectComboItem(List<JComboBox<?>> combos, String want, boolean exact) {
    for (JComboBox<?> cb : combos) {
      for (int i = 0; i < cb.getItemCount(); i++) {
        Object raw = cb.getItemAt(i);
        String s = String.valueOf(raw);
        boolean matched = exact
            ? s.trim().equalsIgnoreCase(want)
            : s.toLowerCase(Locale.ROOT).contains(want);
        if (matched) {
          cb.setSelectedIndex(i);
          return new Object[] { raw, s };
        }
      }
    }
    return null;
  }

  private static AbstractButton findMatchingButton(List<AbstractButton> buttons, String buttonReq) {
    String wantBtn = buttonReq.trim();
    String low = wantBtn.toLowerCase(Locale.ROOT);
    AbstractButton exact = matchButton(buttons, wantBtn, low, true);
    if (exact != null) return exact;
    AbstractButton substr = matchButton(buttons, wantBtn, low, false);
    if (substr != null) return substr;
    List<String> avail = new ArrayList<>();
    for (AbstractButton b : buttons) {
      if (b.isEnabled() && !PieceSerializer.isBlank(b.getText())) avail.add(b.getText().trim());
    }
    throw new HttpException(400, "No button matched '" + buttonReq + "'. Available: " + avail);
  }

  private static AbstractButton matchButton(
      List<AbstractButton> buttons, String wantBtn, String low, boolean exact) {
    for (AbstractButton b : buttons) {
      if (!b.isEnabled() || b.getText() == null) continue;
      String text = b.getText();
      if (exact ? text.trim().equalsIgnoreCase(wantBtn) : text.toLowerCase(Locale.ROOT).contains(low)) {
        return b;
      }
    }
    return null;
  }

  private static Object resolveOptionPaneValue(JOptionPane optionPane, String btnText) {
    Object[] opts = optionPane.getOptions();
    if (opts != null) {
      for (Object o : opts) {
        if (o != null && String.valueOf(o).trim().equalsIgnoreCase(btnText)) {
          return o;
        }
      }
    }
    String low = btnText.toLowerCase(Locale.ROOT);
    if ("ok".equals(low) || "yes".equals(low)) return JOptionPane.OK_OPTION;
    if ("no".equals(low)) return JOptionPane.NO_OPTION;
    if ("cancel".equals(low)) return JOptionPane.CANCEL_OPTION;
    return null;
  }
}
