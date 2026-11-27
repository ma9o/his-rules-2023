package vassalbridge;

import VASSAL.build.module.Chatter;

import javax.swing.JTextPane;
import javax.swing.SwingUtilities;
import javax.swing.event.DocumentEvent;
import javax.swing.event.DocumentListener;
import javax.swing.text.BadLocationException;
import javax.swing.text.Document;
import java.awt.Component;
import java.awt.Container;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Observes VASSAL's Chatter Swing document to capture all chat, dice rolls,
 * card plays, and movement reports into an append-only indexed log.
 */
public final class ChatLogMonitor {
  private static final int MAX_ENTRIES = 5000;

  public static final class LogEntry {
    public final long seq;
    public final long timestampMs;
    public final String text;

    public LogEntry(long seq, long timestampMs, String text) {
      this.seq = seq;
      this.timestampMs = timestampMs;
      this.text = text;
    }

    public Map<String, Object> toMap() {
      Map<String, Object> m = new LinkedHashMap<>();
      m.put("seq", seq);
      m.put("ts", timestampMs);
      m.put("text", text);
      return m;
    }
  }

  private final List<LogEntry> entries = new ArrayList<>();
  private long nextSeq = 1;
  private Document attachedDoc;

  public void attach(Chatter chatter) {
    if (chatter == null) return;
    Runnable r = () -> {
      JTextPane pane = findTextPane(chatter);
      if (pane == null) return;
      Document doc = pane.getDocument();
      if (doc == null || doc == attachedDoc) return;
      attachedDoc = doc;

      // Seed with any existing lines already in the chatter
      try {
        String existing = doc.getText(0, doc.getLength());
        appendRawText(existing);
      } catch (BadLocationException ignored) {}

      doc.addDocumentListener(new DocumentListener() {
        @Override
        public void insertUpdate(DocumentEvent e) {
          try {
            String inserted = e.getDocument().getText(e.getOffset(), e.getLength());
            appendRawText(inserted);
          } catch (BadLocationException ignored) {}
        }

        @Override
        public void removeUpdate(DocumentEvent e) {}

        @Override
        public void changedUpdate(DocumentEvent e) {}
      });
    };
    if (SwingUtilities.isEventDispatchThread()) {
      r.run();
    } else {
      SwingUtilities.invokeLater(r);
    }
  }

  private static JTextPane findTextPane(Container root) {
    for (Component c : root.getComponents()) {
      if (c instanceof JTextPane) {
        return (JTextPane) c;
      }
      if (c instanceof Container) {
        JTextPane found = findTextPane((Container) c);
        if (found != null) return found;
      }
    }
    return null;
  }

  private synchronized void appendRawText(String raw) {
    if (raw == null || raw.isEmpty()) return;
    String[] lines = raw.split("\\r?\\n");
    long now = System.currentTimeMillis();
    boolean added = false;
    for (String line : lines) {
      String trimmed = line.trim();
      if (trimmed.isEmpty()) continue;
      entries.add(new LogEntry(nextSeq++, now, trimmed));
      added = true;
    }
    if (entries.size() > MAX_ENTRIES) {
      int excess = entries.size() - MAX_ENTRIES;
      entries.subList(0, excess).clear();
    }
    if (added) {
      notifyAll();
    }
  }

  public synchronized long latestSeq() {
    return nextSeq - 1;
  }

  public synchronized List<Map<String, Object>> getSince(long sinceSeq, int limit) {
    List<Map<String, Object>> out = new ArrayList<>();
    for (LogEntry e : entries) {
      if (e.seq > sinceSeq) {
        out.add(e.toMap());
      }
    }
    if (limit > 0 && out.size() > limit) {
      return new ArrayList<>(out.subList(out.size() - limit, out.size()));
    }
    return out;
  }

  public synchronized List<String> getTextsSince(long sinceSeq) {
    List<String> out = new ArrayList<>();
    for (LogEntry e : entries) {
      if (e.seq > sinceSeq) {
        out.add(e.text);
      }
    }
    return out;
  }

  public synchronized List<Map<String, Object>> waitForNew(long sinceSeq, long timeoutMs, int limit) {
    long clampedTimeout = Math.max(0L, Math.min(timeoutMs, 55_000L));
    long deadline = System.currentTimeMillis() + clampedTimeout;
    while (latestSeq() <= sinceSeq) {
      long remaining = deadline - System.currentTimeMillis();
      if (remaining <= 0) break;
      try {
        wait(remaining);
      } catch (InterruptedException ie) {
        Thread.currentThread().interrupt();
        break;
      }
    }
    return getSince(sinceSeq, limit);
  }
}
