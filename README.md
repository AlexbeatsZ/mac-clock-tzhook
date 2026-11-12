# tzhook

只改 macOS 菜单栏时钟和通知中心**显示**用的时区，不改系统时区，其他程序不受影响。

```bash
./tzhook.sh set Asia/Tokyo   # 设置
./tzhook.sh reset            # 还原为系统时区
./tzhook.sh status
./tzhook.sh watch            # 常驻：控制中心/通知中心重启后自动重设
```

原理：用 lldb 附加到 ControlCenter 和 NotificationCenter，调用 `+[NSTimeZone setDefaultTimeZone:]` 并发一次时区变更通知。

要求：SIP 关闭 Debugging Restrictions（恢复模式 `csrutil enable --without debug`），已安装 Xcode（提供 lldb）。不需要 `-arm64e_preview_abi` 启动参数，也不需要注入框架。

自启：把 `launchagent.plist`（先改里面的路径）放到 `~/Library/LaunchAgents/` 后 `launchctl bootstrap gui/$(id -u) <plist>`。
