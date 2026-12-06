#!/bin/bash
# tzhook: 只改 macOS 菜单栏、通知中心、日历/提醒/时钟及桌面与通知中心小组件的显示时区，不改系统时区。
# 原理：用 lldb 附加到目标进程，设置 TZ + tzset + CFTimeZoneResetSystem + NSTimeZone reset/default 并发通知；
#       小组件扩展先经 chronod 获取 15 秒 RunningBoard 唤醒断言再注入，最后通过 ChronoServices 刷新时间线。
#       watch 模式使用事件驱动原生程序 tzhook-watch（NSWorkspace + kqueue NOTE_EXIT + EVFILT_VNODE），零轮询。
set -uo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
if [ "${1:-}" = "watch" ]; then
  if [ ! -x "$DIR/tzhook-watch" ]; then
    echo "缺少 $DIR/tzhook-watch，请先编译并签名（见 README.md）。" >&2
    exit 1
  fi
  exec "$DIR/tzhook-watch"
fi
exec /usr/bin/python3 "$DIR/tzhook_core.py" "$@"
