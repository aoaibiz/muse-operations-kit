#!/usr/bin/env bash
# report-gate.sh — 「完了」の報告を出す前の関門。
# 使い方:
#   report-gate.sh record <key> <本番で確かめた証拠（URLや記録の場所）> [money:<課金・決済の道の実測の記録>]
#   report-gate.sh check  <key> [--money]
# check は、証拠の記録がある時だけ exit 0。お金が絡む件は --money で
# 「課金・決済の道の実測」の記録も必須になる。記録が無ければ exit 1（＝完了で出すな）。
# 記録の場所: $REPORT_GATE_STORE（既定 ~/.muse-ops/report-gate-records.tsv）
# キー・証拠にタブ・改行があれば断る（台帳の行の偽造を防ぐ）。
set -u
STORE="${REPORT_GATE_STORE:-$HOME/.muse-ops/report-gate-records.tsv}"
mkdir -p "$(dirname "$STORE")"
touch "$STORE"
# 書き込みは mkdir の錠で直列化する（flock は macOS に標準で無いため使わない）
LOCKDIR="$STORE.lockdir"
lock_acquire() {
  if [ -L "$LOCKDIR" ]; then echo "NG: store lock path is a symlink: $LOCKDIR" >&2; exit 2; fi
  if [ -e "$LOCKDIR" ] && [ ! -d "$LOCKDIR" ]; then echo "NG: store lock path is not a directory: $LOCKDIR" >&2; exit 2; fi
  local n=0 total=0
  while ! mkdir "$LOCKDIR" 2>/dev/null; do
    n=$((n+1)); total=$((total+1))
    if [ $total -gt 1200 ]; then echo "NG: store is locked" >&2; exit 2; fi
    if [ $n -gt 100 ]; then
      n=0
      if [ -n "$(find "$LOCKDIR" -maxdepth 0 -mmin +1 2>/dev/null)" ]; then
        if ! rmdir "$LOCKDIR" 2>/dev/null; then echo "NG: store lock is not an empty directory: $LOCKDIR" >&2; exit 2; fi
      fi
    fi
    sleep 0.1 2>/dev/null || sleep 1
  done
}
lock_release() { rmdir "$LOCKDIR" 2>/dev/null || true; }
cmd="${1:-}"
key="${2:-}"
case "$key" in
  *$'\t'*|*$'\n'*) echo "NG: tab/newline not allowed in key" >&2; exit 2 ;;
esac
case "$cmd" in
  record)
    evidence="${3:-}"
    money="${4:-}"
    case "$key" in "") echo "usage: report-gate.sh record <key> <evidence> [money:<record>]" >&2; exit 2;; esac
    case "$evidence" in "") echo "NG: evidence is empty" >&2; exit 1;; esac
    case "$evidence" in *$'\t'*|*$'\n'*) echo "NG: tab/newline not allowed in evidence" >&2; exit 2;; esac
    case "$money" in *$'\t'*|*$'\n'*) echo "NG: tab/newline not allowed in money record" >&2; exit 2;; esac
    now=$(date +%Y-%m-%dT%H:%M:%S%z)
    ok=""
    attempt=0
    while [ $attempt -lt 10 ]; do
      attempt=$((attempt+1))
      lock_acquire
      trap lock_release EXIT
      tmp=$(mktemp "$STORE.tmp.XXXXXX")
      if ! K="$key" awk -F '\t' '($1 "") != (ENVIRON["K"] "")' "$STORE" > "$tmp"; then
        rm -f "$tmp"; lock_release; trap - EXIT
        echo "NG: store is not readable: $STORE" >&2; exit 2
      fi
      if ! printf '%s\t%s\t%s\t%s\n' "$key" "$now" "$evidence" "$money" >> "$tmp"; then
        rm -f "$tmp"; lock_release; trap - EXIT
        echo "NG: could not append the new line to the copy" >&2; exit 2
      fi
      if ! mv "$tmp" "$STORE"; then
        rm -f "$tmp"; lock_release; trap - EXIT
        echo "NG: could not replace the store: $STORE" >&2; exit 2
      fi
      lock_release
      trap - EXIT
      if K="$key" awk -F '\t' '($1 "") == (ENVIRON["K"] "") {f=1} END {exit !f}' "$STORE"; then ok=1; break; fi
      sleep 0.2 2>/dev/null || sleep 1
    done
    case "$ok" in "") echo "NG: record did not stick for $key" >&2; exit 2;; esac
    echo "recorded: $key"
    ;;
  check)
    case "$key" in "") echo "usage: report-gate.sh check <key> [--money]" >&2; exit 2;; esac
    row=$(K="$key" awk -F '\t' '($1 "") == (ENVIRON["K"] "") {print; exit}' "$STORE")
    case "$row" in "") echo "NG: no verification record for $key"; exit 1;; esac
    evidence=$(printf '%s' "$row" | cut -f3)
    case "$evidence" in "") echo "NG: evidence field is empty"; exit 1;; esac
    case "${3:-}" in
      --money)
        money=$(printf '%s' "$row" | cut -f4)
        case "$money" in "") echo "NG: no money-path verification record (record with money:<record>)"; exit 1;; esac
        ;;
    esac
    echo "OK: $row"
    ;;
  *) echo "usage: report-gate.sh record|check ..." >&2; exit 2;;
esac
