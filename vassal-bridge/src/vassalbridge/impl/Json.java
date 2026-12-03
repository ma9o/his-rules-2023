package vassalbridge.impl;

import java.lang.reflect.Array;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Minimal zero-dependency JSON parser and serializer.
 */
public final class Json {
  private Json() {}

  public static String stringify(Object value) {
    StringBuilder sb = new StringBuilder(256);
    writeValue(sb, value);
    return sb.toString();
  }

  @SuppressWarnings("unchecked")
  private static void writeValue(StringBuilder sb, Object value) {
    if (value == null) {
      sb.append("null");
    } else if (value instanceof String) {
      writeString(sb, (String) value);
    } else if (value instanceof Boolean) {
      sb.append(((Boolean) value) ? "true" : "false");
    } else if (value instanceof Number) {
      if (value instanceof Double) {
        double d = (Double) value;
        if (Double.isNaN(d) || Double.isInfinite(d)) {
          sb.append("null");
        } else {
          sb.append(value);
        }
      } else if (value instanceof Float) {
        float f = (Float) value;
        if (Float.isNaN(f) || Float.isInfinite(f)) {
          sb.append("null");
        } else {
          sb.append(value);
        }
      } else {
        sb.append(value);
      }
    } else if (value instanceof Map<?, ?>) {
      sb.append('{');
      boolean first = true;
      for (Map.Entry<?, ?> entry : ((Map<?, ?>) value).entrySet()) {
        if (!first) sb.append(',');
        first = false;
        writeString(sb, String.valueOf(entry.getKey()));
        sb.append(':');
        writeValue(sb, entry.getValue());
      }
      sb.append('}');
    } else if (value instanceof Iterable<?>) {
      sb.append('[');
      boolean first = true;
      for (Object item : (Iterable<?>) value) {
        if (!first) sb.append(',');
        first = false;
        writeValue(sb, item);
      }
      sb.append(']');
    } else if (value.getClass().isArray()) {
      sb.append('[');
      int len = Array.getLength(value);
      for (int i = 0; i < len; i++) {
        if (i > 0) sb.append(',');
        writeValue(sb, Array.get(value, i));
      }
      sb.append(']');
    } else {
      writeString(sb, String.valueOf(value));
    }
  }

  private static void writeString(StringBuilder sb, String s) {
    sb.append('"');
    for (int i = 0; i < s.length(); i++) {
      char c = s.charAt(i);
      switch (c) {
        case '"': sb.append("\\\""); break;
        case '\\': sb.append("\\\\"); break;
        case '\b': sb.append("\\b"); break;
        case '\f': sb.append("\\f"); break;
        case '\n': sb.append("\\n"); break;
        case '\r': sb.append("\\r"); break;
        case '\t': sb.append("\\t"); break;
        default:
          if (c < 0x20) {
            sb.append(String.format("\\u%04x", (int) c));
          } else {
            sb.append(c);
          }
      }
    }
    sb.append('"');
  }

  public static Object parse(String text) {
    if (text == null) return null;
    Parser p = new Parser(text);
    Object v = p.parseValue();
    p.skipWhitespace();
    if (!p.eof()) {
      throw new IllegalArgumentException("Unexpected trailing JSON content at index " + p.pos);
    }
    return v;
  }

  @SuppressWarnings("unchecked")
  public static Map<String, Object> parseObject(String text) {
    if (text == null || text.trim().isEmpty()) {
      return new LinkedHashMap<>();
    }
    Object parsed = parse(text);
    if (!(parsed instanceof Map<?, ?>)) {
      throw new IllegalArgumentException("Expected JSON object");
    }
    return (Map<String, Object>) parsed;
  }

  static String str(Map<String, Object> body, String key) {
    if (body == null) return null;
    Object v = body.get(key);
    return v == null ? null : String.valueOf(v);
  }

  static int integer(Map<String, Object> body, String key, int def) {
    if (body == null) return def;
    Object v = body.get(key);
    if (v == null) return def;
    if (v instanceof Number) return ((Number) v).intValue();
    try {
      return Integer.parseInt(String.valueOf(v).trim());
    } catch (NumberFormatException e) {
      return def;
    }
  }

  static boolean bool(Map<String, Object> body, String key, boolean def) {
    if (body == null) return def;
    Object v = body.get(key);
    if (v == null) return def;
    if (v instanceof Boolean) return (Boolean) v;
    String s = String.valueOf(v).trim();
    if ("true".equalsIgnoreCase(s) || "1".equals(s)) return true;
    if ("false".equalsIgnoreCase(s) || "0".equals(s)) return false;
    return def;
  }

  static List<String> readIdList(Map<String, Object> body, String pluralKey, String singularKey) {
    List<String> ids = new ArrayList<>();
    if (body == null) return ids;
    Object rawList = body.get(pluralKey);
    if (rawList instanceof Iterable<?>) {
      for (Object o : (Iterable<?>) rawList) {
        if (o != null && !String.valueOf(o).trim().isEmpty()) {
          ids.add(String.valueOf(o).trim());
        }
      }
    }
    String single = str(body, singularKey);
    if (single != null && !single.trim().isEmpty()) {
      ids.add(single.trim());
    }
    return ids;
  }

  private static final class Parser {
    private final String s;
    private int pos;

    Parser(String s) {
      this.s = s;
    }

    boolean eof() {
      return pos >= s.length();
    }

    void skipWhitespace() {
      while (pos < s.length()) {
        char c = s.charAt(pos);
        if (c == ' ' || c == '\t' || c == '\r' || c == '\n') {
          pos++;
        } else {
          break;
        }
      }
    }

    Object parseValue() {
      skipWhitespace();
      if (eof()) throw new IllegalArgumentException("Unexpected end of JSON");
      char c = s.charAt(pos);
      switch (c) {
        case '{': return parseObj();
        case '[': return parseArr();
        case '"': return parseStr();
        case 't': return parseLiteral("true", Boolean.TRUE);
        case 'f': return parseLiteral("false", Boolean.FALSE);
        case 'n': return parseLiteral("null", null);
        default:
          if (c == '-' || (c >= '0' && c <= '9')) {
            return parseNum();
          }
          throw new IllegalArgumentException("Unexpected character '" + c + "' at index " + pos);
      }
    }

    private Object parseLiteral(String lit, Object val) {
      if (s.startsWith(lit, pos)) {
        pos += lit.length();
        return val;
      }
      throw new IllegalArgumentException("Expected '" + lit + "' at index " + pos);
    }

    private Map<String, Object> parseObj() {
      pos++; // '{'
      Map<String, Object> map = new LinkedHashMap<>();
      skipWhitespace();
      if (!eof() && s.charAt(pos) == '}') {
        pos++;
        return map;
      }
      while (true) {
        skipWhitespace();
        if (eof() || s.charAt(pos) != '"') {
          throw new IllegalArgumentException("Expected string key at index " + pos);
        }
        String key = parseStr();
        skipWhitespace();
        if (eof() || s.charAt(pos) != ':') {
          throw new IllegalArgumentException("Expected ':' at index " + pos);
        }
        pos++;
        Object val = parseValue();
        map.put(key, val);
        skipWhitespace();
        if (eof()) throw new IllegalArgumentException("Unterminated JSON object");
        char c = s.charAt(pos);
        if (c == ',') {
          pos++;
        } else if (c == '}') {
          pos++;
          return map;
        } else {
          throw new IllegalArgumentException("Expected ',' or '}' at index " + pos);
        }
      }
    }

    private List<Object> parseArr() {
      pos++; // '['
      List<Object> list = new ArrayList<>();
      skipWhitespace();
      if (!eof() && s.charAt(pos) == ']') {
        pos++;
        return list;
      }
      while (true) {
        list.add(parseValue());
        skipWhitespace();
        if (eof()) throw new IllegalArgumentException("Unterminated JSON array");
        char c = s.charAt(pos);
        if (c == ',') {
          pos++;
        } else if (c == ']') {
          pos++;
          return list;
        } else {
          throw new IllegalArgumentException("Expected ',' or ']' at index " + pos);
        }
      }
    }

    private String parseStr() {
      pos++; // '"'
      StringBuilder sb = new StringBuilder();
      while (pos < s.length()) {
        char c = s.charAt(pos++);
        if (c == '"') {
          return sb.toString();
        }
        if (c == '\\') {
          if (pos >= s.length()) throw new IllegalArgumentException("Unterminated escape sequence");
          char esc = s.charAt(pos++);
          switch (esc) {
            case '"': sb.append('"'); break;
            case '\\': sb.append('\\'); break;
            case '/': sb.append('/'); break;
            case 'b': sb.append('\b'); break;
            case 'f': sb.append('\f'); break;
            case 'n': sb.append('\n'); break;
            case 'r': sb.append('\r'); break;
            case 't': sb.append('\t'); break;
            case 'u':
              if (pos + 4 > s.length()) throw new IllegalArgumentException("Incomplete unicode escape");
              int code = Integer.parseInt(s.substring(pos, pos + 4), 16);
              sb.append((char) code);
              pos += 4;
              break;
            default:
              throw new IllegalArgumentException("Invalid escape '\\" + esc + "' at index " + pos);
          }
        } else {
          sb.append(c);
        }
      }
      throw new IllegalArgumentException("Unterminated JSON string");
    }

    private Number parseNum() {
      int start = pos;
      if (s.charAt(pos) == '-') pos++;
      while (pos < s.length() && Character.isDigit(s.charAt(pos))) pos++;
      boolean isFloat = false;
      if (pos < s.length() && s.charAt(pos) == '.') {
        isFloat = true;
        pos++;
        while (pos < s.length() && Character.isDigit(s.charAt(pos))) pos++;
      }
      if (pos < s.length() && (s.charAt(pos) == 'e' || s.charAt(pos) == 'E')) {
        isFloat = true;
        pos++;
        if (pos < s.length() && (s.charAt(pos) == '+' || s.charAt(pos) == '-')) pos++;
        while (pos < s.length() && Character.isDigit(s.charAt(pos))) pos++;
      }
      String num = s.substring(start, pos);
      if (isFloat) {
        return Double.parseDouble(num);
      }
      long l = Long.parseLong(num);
      if (l >= Integer.MIN_VALUE && l <= Integer.MAX_VALUE) {
        return (int) l;
      }
      return l;
    }
  }
}
