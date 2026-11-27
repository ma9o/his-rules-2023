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

JAVAC="$(find_javac)"
JAR_BIN="$(dirname "$JAVAC")/jar"
if [[ ! -x "$JAR_BIN" ]]; then
  JAR_BIN="jar"
fi

if [[ ! -f "$VENGINE_JAR" ]]; then
  echo "ERROR: Vengine.jar not found at $VENGINE_JAR (override with VENGINE_JAR=...)" >&2
  exit 1
fi

BUILD_DIR="$SCRIPT_DIR/build"
CLASSES_DIR="$BUILD_DIR/classes"
DIST_DIR="$SCRIPT_DIR/dist"
OUT_VMDX="$DIST_DIR/vassal-http-bridge.vmdx"

rm -rf "$BUILD_DIR"
mkdir -p "$CLASSES_DIR" "$DIST_DIR"

echo "Compiling with $JAVAC against $VENGINE_JAR..."
"$JAVAC" \
  --release 17 \
  -encoding UTF-8 \
  -cp "$VENGINE_JAR" \
  -d "$CLASSES_DIR" \
  "$SCRIPT_DIR"/src/vassalbridge/*.java

cp "$SCRIPT_DIR/resources/buildFile.xml" "$CLASSES_DIR/buildFile.xml"
cp "$SCRIPT_DIR/resources/extensiondata" "$CLASSES_DIR/extensiondata"

rm -f "$OUT_VMDX"
(cd "$CLASSES_DIR" && zip -qr "$OUT_VMDX" .)

echo "Built $OUT_VMDX"

if [[ "${1:-}" == "--install" ]]; then
  VMOD_PATH="${2:-}"
  if [[ -z "$VMOD_PATH" ]]; then
    echo "Usage: $0 --install /path/to/Here_I_Stand_500th_3.5.0.vmod" >&2
    exit 1
  fi
  if [[ ! -f "$VMOD_PATH" ]]; then
    echo "ERROR: Module file not found: $VMOD_PATH" >&2
    exit 1
  fi
  EXT_DIR="${VMOD_PATH%.*}_ext"
  mkdir -p "$EXT_DIR"
  cp "$OUT_VMDX" "$EXT_DIR/vassal-http-bridge.vmdx"
  echo "Installed extension to $EXT_DIR/vassal-http-bridge.vmdx"
fi
