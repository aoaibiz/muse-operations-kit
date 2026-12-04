#!/usr/bin/env bash
# stall-watch.sh — 「道具が判定し、止まった時だけ AI を起こす」見張りの型。
# 状態ファイルの更新時刻だけを見て、閾値を超えて止まっていれば wake、平常なら silent。
# 実行環境のフック機構（変化した時だけ担当を起こす仕組み）から定期的に呼ぶ想定。
# 必須の環境変数:
#   WATCH_STATUS_FILE   状態ファイルのパス（担当が動くたびに書き直す物）
# 任意:
#   WATCH_STALL_MIN     停滞とみなす分数（既定 90）
#   WATCH_PROGRESS_MARK 進行中を示す文字列（既定は空 = 進行中の印を見ない）
#   WATCH_BLOCK_MARKS   詰まり・判断待ちを示す文字列（カンマ区切り・既定なし）
#                       単数形の WATCH_BLOCK_MARK も使える（両方あれば単数形を優先）
#   WATCH_DONE_MARK     完了を示す文字列（既定なし）。在れば silent（見張りを終える合図は呼ぶ側で扱う）
# 出力: 最後に wake か silent のどちらか1行を出す（呼び出し側が解釈する）。
set -u
STATUS_FILE="${WATCH_STATUS_FILE:?set WATCH_STATUS_FILE}"
STALL_MIN="${WATCH_STALL_MIN:-90}"
PROGRESS_MARK="${WATCH_PROGRESS_MARK:-}"
BLOCK_MARKS="${WATCH_BLOCK_MARK:-${WATCH_BLOCK_MARKS:-}}"
DONE_MARK="${WATCH_DONE_MARK:-}"

if ! test -f "$STATUS_FILE"; then
  echo "silent: status file not found"
  exit 0
fi

if test -n "$DONE_MARK"; then
  if grep -q "$DONE_MARK" "$STATUS_FILE"; then
    echo "silent: done mark present"
    exit 0
  fi
fi

if test -n "$PROGRESS_MARK"; then
  if ! grep -q "$PROGRESS_MARK" "$STATUS_FILE"; then
    echo "silent: not marked in-progress"
    exit 0
  fi
fi

if test -n "$BLOCK_MARKS"; then
  old_ifs="$IFS"; IFS=','
  for mark in $BLOCK_MARKS; do
    if grep -q "$mark" "$STATUS_FILE"; then
      IFS="$old_ifs"
      echo "silent: a blocker is recorded ($mark)"
      exit 0
    fi
  done
  IFS="$old_ifs"
fi

MTIME=$(stat -c %Y "$STATUS_FILE" 2>/dev/null || stat -f %m "$STATUS_FILE")
NOW=$(date +%s)
AGE_MIN=$(( (NOW - MTIME) / 60 ))
if test "$AGE_MIN" -ge "$STALL_MIN"; then
  echo "wake: status file has not moved for ${AGE_MIN} minutes (threshold ${STALL_MIN})"
  exit 0
fi
echo "silent: moved ${AGE_MIN} minutes ago"
