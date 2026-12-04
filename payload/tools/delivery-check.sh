#!/usr/bin/env bash
# delivery-check.sh — 成果物（アプリ・ページ・文書）の完了報告前のチェック関門。
# 使い方:
#   delivery-check.sh record <slug> <field=value> [<field=value> ...]
#   delivery-check.sh check  <slug>
# check は、必須フィールドが全部そろい、値が空でない時だけ exit 0。
# 必須フィールドは $DELIVERY_FIELDS（既定 "design,widths,tapped,overflow,verified_at,definition,evidence"）。
# 記録の場所: $DELIVERY_STORE（既定 ~/.muse-ops/delivery-records.tsv）
# 記録は slug・時刻の後に、フィールドを1つずつタブ区切りで保存する。値に空白が
# 含まれても、別のフィールドとして数えられることはない（空白区切りで読まない）。
# slug・値にタブ・改行があれば断る（台帳の行の偽造を防ぐ）。
# 書き込みは mkdir の錠で直列化する（同時に書いても行が消えない）。
# flock は macOS に標準で無いため使わない。
# 趣旨: 「作った側のできた」と「本番で最後まで通した」は別物。定義（definition）と
# 本番の証拠（evidence）が無い完了報告を、道具の側で止める。
set -u
STORE="${DELIVERY_STORE:-$HOME/.muse-ops/delivery-records.tsv}"
FIELDS="${DELIVERY_FIELDS:-design,widths,tapped,overflow,verified_at,definition,evidence}"
mkdir -p "$(dirname "$STORE")"
touch "$STORE"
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
slug="${2:-}"
case "$slug" in
  *$'\t'*|*$'\n'*) echo "NG: tab/newline not allowed in slug" >&2; exit 2 ;;
esac
case "$cmd" in
  record)
    case "$slug" in "") echo "usage: delivery-check.sh record <slug> <field=value>..." >&2; exit 2;; esac
    shift 2
    for kv in "$@"; do
      case "$kv" in
        *$'\t'*|*$'\n'*) echo "NG: tab/newline not allowed in values" >&2; exit 2 ;;
        *=*) ;;
        *) echo "NG: field=value expected: $kv" >&2; exit 2 ;;
      esac
    done
    now=$(date +%Y-%m-%dT%H:%M:%S%z)
    # Write, then read back: if the line is not in the store (a racing
    # writer won the rename), write it again. A record that silently
    # disappears is worse than a slow one.
    ok=""
    attempt=0
    while [ $attempt -lt 10 ]; do
      attempt=$((attempt+1))
      lock_acquire
      trap lock_release EXIT
      tmp=$(mktemp "$STORE.tmp.XXXXXX")
      # The copy of the existing lines must succeed before anything is
      # replaced: if the store cannot be read, stop with the reason and
      # leave the store untouched (never rewrite from an empty copy).
      if ! S="$slug" awk -F '\t' '($1 "") != (ENVIRON["S"] "")' "$STORE" > "$tmp"; then
        rm -f "$tmp"; lock_release; trap - EXIT
        echo "NG: store is not readable: $STORE" >&2; exit 2
      fi
      line="$slug"$'\t'"$now"
      for kv in "$@"; do line+=$'\t'"$kv"; done
      if ! printf '%s\n' "$line" >> "$tmp"; then
        rm -f "$tmp"; lock_release; trap - EXIT
        echo "NG: could not append the new line to the copy" >&2; exit 2
      fi
      if ! mv "$tmp" "$STORE"; then
        rm -f "$tmp"; lock_release; trap - EXIT
        echo "NG: could not replace the store: $STORE" >&2; exit 2
      fi
      lock_release
      trap - EXIT
      if S="$slug" awk -F '\t' '($1 "") == (ENVIRON["S"] "") {f=1} END {exit !f}' "$STORE"; then ok=1; break; fi
      sleep 0.2 2>/dev/null || sleep 1
    done
    case "$ok" in "") echo "NG: record did not stick for $slug" >&2; exit 2;; esac
    echo "recorded: $slug"
    ;;
  check)
    case "$slug" in "") echo "usage: delivery-check.sh check <slug>" >&2; exit 2;; esac
    row=$(S="$slug" awk -F '\t' '($1 "") == (ENVIRON["S"] "") {print; exit}' "$STORE")
    case "$row" in "") echo "NG: no delivery record for $slug"; exit 1;; esac
    missing=""
    fields_list=$(printf '%s' "$FIELDS" | tr ',' ' ')
    for f in $fields_list; do
      # タブ区切りの各欄を field=value として読む。値の中の空白は欄を分けけない。
      found=$(printf '%s' "$row" | awk -F '\t' -v want="$f=" '
        { for (i = 3; i <= NF; i++) {
            if (index($i, want) == 1 && length($i) > length(want)) { print "1"; exit }
          } }')
      case "$found" in "") missing="$missing $f" ;; esac
    done
    case "$missing" in
      "") echo "OK: $row" ;;
      *) echo "NG: missing or empty fields:$missing"; exit 1 ;;
    esac
    ;;
  *) echo "usage: delivery-check.sh record|check ..." >&2; exit 2;;
esac
