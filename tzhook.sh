#!/bin/bash
# tzhook: 只改「控制中心」(菜单栏时钟) 、「通知中心」(通知、小组件宿主) 和「日历」进程内的显示时区，不改系统时区。
# 原理：用 lldb 附加到进程，调用 +[NSTimeZone setDefaultTimeZone:]。需要 SIP 关闭 Debugging Restrictions，且装有 Xcode。
set -uo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
STATE="$DIR/.state"
TARGETS=(ControlCenter NotificationCenter Calendar)

apply_one() { # <process name> <zone or empty>
  local pid; pid=$(pgrep -x "$1" | head -1) || true
  [ -z "$pid" ] && { echo "$1: 未运行"; return 1; }
  local tzexpr='nil'
  [ -n "$2" ] && tzexpr="[NSTimeZone timeZoneWithName:@\"$2\"]"
  local out
  out=$(lldb --batch -p "$pid" \
    -o "expr -l objc -- (void)[NSTimeZone setDefaultTimeZone:$tzexpr]" \
    -o 'expr -l objc -- (void)[[NSNotificationCenter defaultCenter] postNotificationName:@"NSSystemTimeZoneDidChangeNotification" object:nil]' \
    -o 'expr -l objc -O -- [[NSTimeZone defaultTimeZone] name]' \
    -o detach 2>&1)
  local now; now=$(printf '%s\n' "$out" | grep -A1 'defaultTimeZone\] name' | tail -1)
  echo "$1 (pid $pid): $now"
  echo "$pid" > "$DIR/.pid.$1"
}

apply_all() { local rc=0; for t in "${TARGETS[@]}"; do apply_one "$t" "$1" || rc=1; done; return $rc; }

case "${1:-status}" in
  set)
    zone="${2:?用法: tzhook.sh set <时区ID，如 Asia/Tokyo>}"
    [ -e "/usr/share/zoneinfo/$zone" ] || { echo "未知时区: $zone"; exit 1; }
    echo "$zone" > "$STATE"; apply_all "$zone" ;;
  reset)
    rm -f "$STATE"; apply_all "" ;;
  watch) # 常驻：目标进程重启（pid 变化）后重新设置
    while true; do
      if [ -f "$STATE" ]; then
        zone=$(cat "$STATE")
        for t in "${TARGETS[@]}"; do
          pid=$(pgrep -x "$t" | head -1) || true
          [ -n "$pid" ] && [ "$pid" != "$(cat "$DIR/.pid.$t" 2>/dev/null)" ] && { sleep 2; apply_one "$t" "$zone"; }
        done
      fi
      sleep 5
    done ;;
  status)
    echo "系统时区: $(readlink /etc/localtime | sed 's|.*/zoneinfo/||')"
    echo "tzhook 时区: $(cat "$STATE" 2>/dev/null || echo 未设置)" ;;
  *) echo "用法: tzhook.sh set <时区>|reset|watch|status"; exit 1 ;;
esac
