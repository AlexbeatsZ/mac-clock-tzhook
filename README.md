# tzhook

只改 macOS 菜单栏时钟、通知中心（含日历/提醒通知）、桌面与通知中心小组件及苹果原生时间类 App **显示**用的时区，不改系统时区（终端与普通程序保持系统原时区）。

```bash
./tzhook.sh set Asia/Taipei   # 设置并立即刷新所有目标与小组件时间线
./tzhook.sh reset             # 还原为系统时区
./tzhook.sh status            # 查看状态与已配置小组件（加 --verify 实时回读）
./tzhook.sh sync              # 按当前状态对尚未同步的新进程执行一次增量注入
./tzhook.sh watch             # 事件驱动常驻守卫（运行 tzhook-watch，零轮询）
```

## 覆盖范围
- **菜单栏与控制中心**：`ControlCenter`、`com.apple.weather.menu`
- **通知中心与通知生成**：`NotificationCenter`、`usernotificationsd`、`UserNotificationCenter`、`calaccessd`（日历通知时间与图标日期）、`CalendarNotificationContentExtension_OSX`、`remindd`、`mobiletimerd`
- **桌面与通知中心小组件**：`chronod`、`WorldClockWidget`、`CalendarWidgetExtension`、`WeatherWidget`、`RemindersWidgetExtension`、`ScreenTimeWidgetExtension`、`StocksWidget`，以及从 `com.apple.notificationcenterui.plist` 动态发现的任意已配置小组件扩展
- **Dock 辅助与原生时间类 App**：`com.apple.dock.extra`、`Calendar`、`Clock`、`Reminders`、`Weather`

> 不注入 `Dock` 进程本身：Dock 是 App 启动器，注入的 `TZ` 环境变量会被从 Dock 打开的 App 继承（如 Claude 及其终端都变成目标时区）。代价是 Dock 上日历/时钟图标按系统时区显示。

## 原理
1. **全链路时区注入**：用 `lldb` 附加到目标进程，依次执行 `setenv("TZ", ...)`、`tzset()`、`CFTimeZoneResetSystem()`、`[NSTimeZone resetSystemTimeZone]`、`[NSTimeZone setDefaultTimeZone:...]`，并派发进程内 `NSSystemTimeZoneDidChangeNotification` 与 `NSCalendarDayChangedNotification`，同时覆盖 Swift `TimeZone.current`、Foundation/CoreFoundation 与 C 标准库。
2. **小组件唤醒与重绘**：对空闲时被 RunningBoard 冻结的 WidgetKit `.appex` 扩展，先通过 `chronod` 申请 `com.apple.chronod` / `DeliverEvent`（15 秒自动失效）唤醒断言再注入，最后经 `NotificationCenter` 的 `CHSChronoServicesConnection` 触发 `CHSTimelineReloadRequest` 立即重绘小组件。
3. **零轮询事件驱动守卫 (`tzhook-watch`)**：使用原生 Swift 程序结合 `NSWorkspace.didLaunchApplicationNotification`（App 与 UI 服务启动）、`kqueue EVFILT_PROC NOTE_EXIT`（已追踪进程退出/重启）、`kqueue EVFILT_VNODE`（`.state` 与小组件列表实际变更）及系统唤醒/时区事件驱动同步，空闲时 0 轮询、0% CPU。

## 构建、要求与自启
- 要求：SIP 关闭 Debugging Restrictions（恢复模式 `csrutil enable --without debug`），已安装 Xcode（提供 `/usr/bin/lldb`、`/usr/bin/python3` 与 `swiftc`）。不需要 `-arm64e_preview_abi` 启动参数，也不修改系统文件。
- 构建并签名 `tzhook-watch`：
  ```bash
  swiftc -O -framework AppKit -framework Foundation tzhook-watch.swift -o tzhook-watch
  codesign --force --sign "Local Development Code Signing" --identifier "io.github.alexbeatsz.tzhook-watch" tzhook-watch
  codesign -d -r- tzhook-watch
  ```
- 自启：把 `launchagent.plist`（按需修改路径）放到 `~/Library/LaunchAgents/` 后执行 `launchctl bootstrap gui/$(id -u) <plist>`。
- 苹果日历主窗口如已开启「设置 → 高级 → 时区支持」并选定视图时区，该设置独立持久化，`reset` 不会清除日历内的视图选择。
