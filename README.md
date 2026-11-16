# tzhook

只改 macOS 菜单栏时钟、通知中心和苹果日历**显示**用的时区，不改系统时区。

```bash
./tzhook.sh set Asia/Taipei   # 设置
./tzhook.sh reset            # 还原为系统时区
./tzhook.sh status
./tzhook.sh watch            # 常驻：控制中心/通知中心/日历重启后自动重设
```

原理：用 lldb 附加到 ControlCenter、NotificationCenter 和 Calendar，调用 `+[NSTimeZone setDefaultTimeZone:]` 并发一次时区变更通知。

要求：SIP 关闭 Debugging Restrictions（恢复模式 `csrutil enable --without debug`），已安装 Xcode（提供 lldb）。不需要 `-arm64e_preview_abi` 启动参数，也不需要注入框架。

自启：把 `launchagent.plist`（先改里面的路径）放到 `~/Library/LaunchAgents/` 后 `launchctl bootstrap gui/$(id -u) <plist>`。

苹果日历还有独立的视图时区：在「设置 → 高级」开启「时区支持」，再用主窗口右上角的时区选择器选台北。仅修改进程默认时区时，既有视图的日期分组可能仍缓存旧时区；独立选择后日期与时间才一致。该视图设置与脚本的 set/reset 分别保存，reset 不会清除日历内的选择。
