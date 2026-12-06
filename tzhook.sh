#!/bin/bash
# tzhook: 只改 macOS 菜单栏、通知中心、日历/提醒/时钟及桌面与通知中心小组件的显示时区，不改系统时区。
# 原理：用 lldb 附加到目标进程，设置 TZ + tzset + CFTimeZoneResetSystem + NSTimeZone reset/default 并发通知；
#       小组件扩展先经 chronod 获取 15 秒 RunningBoard 唤醒断言再注入，最后通过 ChronoServices 刷新时间线。
set -uo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
exec /usr/bin/python3 "$DIR/tzhook_core.py" "$@"
