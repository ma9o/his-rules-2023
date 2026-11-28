#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
VENGINE_JAR="${VENGINE_JAR:-/Applications/VASSAL.app/Contents/Resources/Java/Vengine.jar}"

# Locate javac (JAVA_HOME, Homebrew OpenJDK, or PATH)
find_javac() {
  if [[ -n "${JAVA_HOME:-}" && -x "$JAVA_HOME/bin/javac" ]]; then
    echo "$JAVA_HOME/bin/javac"
    return
  fi
  for candidate in \
    /opt/homebrew/opt/openjdk/bin/javac \
    /opt/homebrew/opt/openjdk@21/bin/javac \
    /opt/homebrew/opt/openjdk@17/bin/javac \
    /usr/local/opt/openjdk/bin/javac \
    /usr/local/opt/openjdk@21/bin/javac; do
    if [[ -x "$candidate" ]]; then
      echo "$candidate"
      return
    fi
  done
  if command -v javac >/dev/null 2>&1; then
    echo "javac"
    return
  fi
  echo "ERROR: Could not find javac. Install OpenJDK (e.g. brew install openjdk@21) or set JAVA_HOME." >&2
  exit 1
}

VMOD_PATH=""
DO_RELOAD=0
BRIDGE_PORT="${VASSAL_BRIDGE_PORT:-18421}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --install)
      VMOD_PATH="${2:-}"
      if [[ -z "$VMOD_PATH" ]]; then
        echo "Usage: $0 [--install /path/to/Here_I_Stand_500th_3.5.0.vmod] [--reload]" >&2
        exit 1
      fi
      shift 2
      ;;
    --reload)
      DO_RELOAD=1
      shift
      ;;
    --port)
      BRIDGE_PORT="${2:-}"
      shift 2
      ;;
    -h|--help)
      echo "Usage: $0 [--install /path/to/module.vmod] [--reload] [--port 18421]"
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      echo "Usage: $0 [--install /path/to/module.vmod] [--reload] [--port 18421]" >&2
      exit 1
      ;;
  esac
done

JAVAC="$(find_javac)"

if [[ ! -f "$VENGINE_JAR" ]]; then
  echo "ERROR: Vengine.jar not found at $VENGINE_JAR (override with VENGINE_JAR=...)" >&2
  exit 1
fi

BUILD_DIR="$SCRIPT_DIR/build"
STAGE_DIR="$BUILD_DIR/stage"
IMPL_OUT_DIR="$STAGE_DIR/impl"
DIST_DIR="$SCRIPT_DIR/dist"
OUT_VMDX="$DIST_DIR/vassal-http-bridge.vmdx"

rm -rf "$BUILD_DIR"
mkdir -p "$STAGE_DIR" "$IMPL_OUT_DIR" "$DIST_DIR"

echo "Compiling permanent 1-file shell with $JAVAC against $VENGINE_JAR..."
"$JAVAC" \
  --release 17 \
  -encoding UTF-8 \
  -cp "$VENGINE_JAR" \
  -d "$STAGE_DIR" \
  "$SCRIPT_DIR"/src/vassalbridge/HttpBridgeExtension.java

echo "Compiling hot-reloadable impl/ classes..."
"$JAVAC" \
  --release 17 \
  -encoding UTF-8 \
  -cp "$VENGINE_JAR" \
  -d "$IMPL_OUT_DIR" \
  "$SCRIPT_DIR"/src/vassalbridge/impl/*.java

cp "$SCRIPT_DIR/resources/buildFile.xml" "$STAGE_DIR/buildFile.xml"
cp "$SCRIPT_DIR/resources/extensiondata" "$STAGE_DIR/extensiondata"

# Atomic zip creation so a live VASSAL instance watching the .vmdx never reads a half-written archive
TMP_VMDX="$DIST_DIR/.vassal-http-bridge.vmdx.tmp"
rm -f "$TMP_VMDX"
(cd "$STAGE_DIR" && zip -qr "$TMP_VMDX" .)
mv -f "$TMP_VMDX" "$OUT_VMDX"

echo "Built $OUT_VMDX"

RELOAD_TARGET="$OUT_VMDX"

if [[ -n "$VMOD_PATH" ]]; then
  if [[ ! -f "$VMOD_PATH" ]]; then
    echo "ERROR: Module file not found: $VMOD_PATH" >&2
    exit 1
  fi
  EXT_DIR="${VMOD_PATH%.*}_ext"
  mkdir -p "$EXT_DIR"
  TMP_INST="$EXT_DIR/.vassal-http-bridge.vmdx.tmp"
  cp "$OUT_VMDX" "$TMP_INST"
  mv -f "$TMP_INST" "$EXT_DIR/vassal-http-bridge.vmdx"
  RELOAD_TARGET="$EXT_DIR/vassal-http-bridge.vmdx"
  echo "Installed extension to $RELOAD_TARGET"
fi

if [[ "$DO_RELOAD" -eq 1 ]]; then
  echo "Hot-reloading live bridge on http://127.0.0.1:${BRIDGE_PORT} from $RELOAD_TARGET..."
  PAYLOAD="$(python3 -c 'import json, sys; print(json.dumps({"path": sys.argv[1]}))' "$RELOAD_TARGET")"
  RESP="$(curl -sS -w '\n%{http_code}' -X POST "http://127.0.0.1:${BRIDGE_PORT}/api/bridge/reload" \
    -H 'Content-Type: application/json' \
    -d "$PAYLOAD")"
  HTTP_CODE="${RESP##*$'\n'}"
  BODY="${RESP%$'\n'*}"
  echo "$BODY"
  if [[ "$HTTP_CODE" -lt 200 || "$HTTP_CODE" -ge 300 ]]; then
    echo "ERROR: Hot reload failed (HTTP $HTTP_CODE)." >&2
    exit 1
  fi
fi
