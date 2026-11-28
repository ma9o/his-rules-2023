package vassalbridge.impl;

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
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Observes VASSAL's Chatter Swing document to capture all chat, dice rolls,
 * card plays, and movement reports into an append-only indexed log.
 * Stores entries/sequence counters in JDK-typed sharedState so hot reloads
 * preserve logSeq and history seamlessly without duplicating Chatter lines.
 */
public final class ChatLogMonitor {
  private static final int MAX_ENTRIES = 5000;

  private final List<Object[]> entries;
  private final AtomicLong nextSeq;
  private final AtomicBoolean seeded;

  private Document attachedDoc;
  private DocumentListener attachedListener;
  private volatile boolean closed;

  public ChatLogMonitor() {
    this(new ConcurrentHashMap<>());
  }

  @SuppressWarnings("unchecked")
  public ChatLogMonitor(Map<String, Object> sharedState) {
    this.entries = (List<Object[]>) sharedState.computeIfAbsent("logEntries", k -> new ArrayList<Object[]>());
    this.nextSeq = (AtomicLong) sharedState.computeIfAbsent("logNextSeq", k -> new AtomicLong(1L));
    this.seeded = (AtomicBoolean) sharedState.computeIfAbsent("logSeeded", k -> new AtomicBoolean(false));
  }

  public void attach(Chatter chatter) {
    if (chatter == null || closed) return;
    Runnable r = () -> attachOnEdt(chatter);
    if (SwingUtilities.isEventDispatchThread()) {
      r.run();
    } else {
      SwingUtilities.invokeLater(r);
    }
  }

  public void attachOnEdt(Chatter chatter) {
    if (chatter == null || closed) return;
    JTextPane pane = findTextPane(chatter);
    if (pane == null) return;
    Document doc = pane.getDocument();
    if (doc == null || doc == attachedDoc) return;

    detachOnEdt();
    attachedDoc = doc;

    // Seed existing Chatter text once per VASSAL session (never duplicate on hot reload)
    if (seeded.compareAndSet(false, true)) {
      try {
        String existing = doc.getText(0, doc.getLength());
        appendRawText(existing);
      } catch (BadLocationException ignored) {}
    }

    attachedListener = new DocumentListener() {
      @Override
      public void insertUpdate(DocumentEvent e) {
        if (closed) return;
        try {
          String inserted = e.getDocument().getText(e.getOffset(), e.getLength());
          appendRawText(inserted);
        } catch (BadLocationException ignored) {}
      }

      @Override
      public void removeUpdate(DocumentEvent e) {}

      @Override
      public void changedUpdate(DocumentEvent e) {}
    };
    doc.addDocumentListener(attachedListener);
  }

  public void detachOnEdt() {
    if (attachedDoc != null && attachedListener != null) {
      attachedDoc.removeDocumentListener(attachedListener);
    }
    attachedDoc = null;
    attachedListener = null;
  }

  public void wakeWaiters() {
    closed = true;
    synchronized (entries) {
      entries.notifyAll();
    }
  }

  public void shutdown() {
    wakeWaiters();
    if (SwingUtilities.isEventDispatchThread()) {
      detachOnEdt();
    } else {
      SwingUtilities.invokeLater(this::detachOnEdt);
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

  public void appendRawText(String raw) {
    if (raw == null || raw.isEmpty()) return;
    String[] lines = raw.split("\\r?\\n");
    long now = System.currentTimeMillis();
    synchronized (entries) {
      boolean added = false;
      for (String line : lines) {
        String trimmed = line.trim();
        if (trimmed.isEmpty()) continue;
        long seq = nextSeq.getAndIncrement();
        entries.add(new Object[] { Long.valueOf(seq), Long.valueOf(now), trimmed });
        added = true;
      }
      if (entries.size() > MAX_ENTRIES) {
        int excess = entries.size() - MAX_ENTRIES;
        entries.subList(0, excess).clear();
      }
      if (added) {
        entries.notifyAll();
      }
    }
  }

  public long latestSeq() {
    synchronized (entries) {
      return nextSeq.get() - 1L;
    }
  }

  public List<Map<String, Object>> getSince(long sinceSeq, int limit) {
    synchronized (entries) {
      List<Map<String, Object>> out = new ArrayList<>();
      for (Object[] row : entries) {
        long seq = ((Long) row[0]).longValue();
        if (seq > sinceSeq) {
          Map<String, Object> m = new LinkedHashMap<>();
          m.put("seq", seq);
          m.put("ts", row[1]);
          m.put("text", row[2]);
          out.add(m);
        }
      }
      if (limit > 0 && out.size() > limit) {
        return new ArrayList<>(out.subList(out.size() - limit, out.size()));
      }
      return out;
    }
  }

  public List<String> getTextsSince(long sinceSeq) {
    synchronized (entries) {
      List<String> out = new ArrayList<>();
      for (Object[] row : entries) {
        long seq = ((Long) row[0]).longValue();
        if (seq > sinceSeq) {
          out.add((String) row[2]);
        }
      }
      return out;
    }
  }

  public List<Map<String, Object>> waitForNew(long sinceSeq, long timeoutMs, int limit) {
    long clampedTimeout = Math.max(0L, Math.min(timeoutMs, 55_000L));
    long deadline = System.currentTimeMillis() + clampedTimeout;
    synchronized (entries) {
      while (!closed && (nextSeq.get() - 1L) <= sinceSeq) {
        long remaining = deadline - System.currentTimeMillis();
        if (remaining <= 0) break;
        try {
          entries.wait(remaining);
        } catch (InterruptedException ie) {
          Thread.currentThread().interrupt();
          break;
        }
      }
      return getSince(sinceSeq, limit);
    }
  }
}
