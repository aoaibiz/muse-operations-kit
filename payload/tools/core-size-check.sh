#!/usr/bin/env bash
# core-size-check.sh — 常時読みの核の大きさを上限と照合する。
# 使い方: core-size-check.sh [上限AGENTS 上限MEMORY 上限TOOLS]
# 測る場所: $CORE_DIR（既定 $HOME）。ファイルが無い時は MISSING を出して exit 1
# （測れていない物を合格にしない）。
# 既定の上限: AGENTS 10500 / MEMORY 5000 / TOOLS 1500 バイト。
# 定期チェック（毎朝の定期点検等）から呼ぶ想定。
set -u
DIR="${CORE_DIR:-$HOME}"
cap_a="${1:-10500}"
cap_m="${2:-5000}"
cap_t="${3:-1500}"
fail=0
check() {
  file="$1"; cap="$2"
  if ! test -f "$file"; then
    echo "MISSING: $file"
    fail=1
    return
  fi
  size=$(wc -c < "$file")
  size=$(printf '%s' "$size" | tr -d ' ')
  if test "$size" -gt "$cap"; then
    echo "OVER: $file = ${size}B (cap ${cap}B) — move detail to scene files before adding"
    fail=1
  else
    echo "ok: $file = ${size}B / ${cap}B"
  fi
}
check "$DIR/AGENTS.md" "$cap_a"
check "$DIR/MEMORY.md" "$cap_m"
check "$DIR/TOOLS.md" "$cap_t"
exit $fail
