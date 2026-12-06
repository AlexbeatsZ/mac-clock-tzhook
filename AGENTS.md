# tzhook — AGENTS

## Goal
类似 Windhawk 时钟 Hook：只改 macOS 菜单栏、通知中心（含日历/提醒通知生成）、桌面与通知中心小组件、Dock 及原生时间类 App 的**显示**时区，不改系统时区（`/etc/localtime` 与终端/普通程序保持系统时区）。

## Current State
- 2026-12-06 v0.2.0：重写为 `tzhook.sh` + `tzhook_core.py`（仅用内置 `/usr/bin/python3` 标准库）。
  - 注入动作升级为全链路覆盖：`setenv("TZ", zone, 1)` + `tzset()` + `CFTimeZoneResetSystem()` + `[NSTimeZone resetSystemTimeZone]` + `[NSTimeZone setDefaultTimeZone:...]` + 进程内 `NSSystemTimeZoneDidChangeNotification` / `NSCalendarDayChangedNotification`。同时覆盖 Swift `TimeZone.current` / `autoupdatingCurrent`、`NSTimeZone.system` / `default` / `local`、`CFTimeZoneCopySystem` 与 C `localtime_r`。
  - 覆盖范围扩展至 16 个直接目标（`ControlCenter`、`NotificationCenter`、`chronod`、`usernotificationsd`、`UserNotificationCenter`、`calaccessd`、`CalendarNotificationContentExtension_OSX`、`remindd`、`mobiletimerd`、`Dock`、`com.apple.dock.extra`、`com.apple.weather.menu`、`Calendar`、`Clock`、`Reminders`、`Weather`）+ 6 个静态小组件扩展（`WorldClockWidget`、`CalendarWidgetExtension`、`WeatherWidget`、`RemindersWidgetExtension`、`ScreenTimeWidgetExtension`、`StocksWidget`）+ 从 `com.apple.notificationcenterui.plist` 动态发现的任意已配置桌面/通知中心小组件扩展。
  - 小组件扩展通过 `chronod` 获取 15 秒自动失效的 RunningBoard `DeliverEvent` 断言唤醒后注入，再通过 `NotificationCenter` 内的 `CHSChronoServicesConnection` 发送 `CHSTimelineReloadRequest` 强制重绘。
  - `watch` 轮询间隔 2 秒，带文件锁 `.inject.lock`（避免与手动 `set`/`reset` 并发 attach 冲突）、失败退避重试与小组件 plist 变更检测。
- 运行环境：macOS 26.6.2 Apple Silicon，SIP 自定义配置（Filesystem/Debugging/NVRAM 保护关闭），系统时区 `America/Los_Angeles`，tzhook 当前状态 `Asia/Taipei`。
- 状态文件 `.state`、`.pids.json`、`.inject.lock`、`watch.log` 在项目目录内，已 gitignore。
- 自启：`~/Library/LaunchAgents/io.github.alexbeatsz.tzhook.plist`（仓库内副本 `launchagent.plist`）跑 `watch`，日志 `watch.log`。卸载：`launchctl bootout gui/501/io.github.alexbeatsz.tzhook` 并删除该 plist。

## Active Work
- 无阻塞项。已有已投递到通知中心数据库的历史通知文案（如注入 `calaccessd` 前已生成的日历通知）不会回溯改写，仅影响注入后新生成的通知。

## Build / Run / Test
- 无需构建。语法检查：`bash -n tzhook.sh && /usr/bin/python3 -m py_compile tzhook_core.py`。
- 状态查询：`./tzhook.sh status`（快速只读）或 `./tzhook.sh status --verify`（主动探测 live `systemTimeZone`）。
- 验证：核对菜单栏时钟 AX、桌面小组件 AX（`NotificationCenter` 窗口下的数字时钟/城市时钟/天气逐小时预报）、`calaccessd` 内 `CALNDateStringUtils._dateTimeFormatter`，以及 `date` 仍为系统时区。

## Durable Lessons
- 仅调用 `[NSTimeZone setDefaultTimeZone:]` 在 macOS 26 / Swift Foundation 中**不会**改变 `TimeZone.current`、`NSTimeZone.system`、`CFTimeZoneCopySystem()` 或 `localtime_r()`，导致通知中心宿主渲染的 SwiftUI 数字时钟小组件及基于系统时区的组件仍显示系统时区。必须配合 `setenv("TZ", ...)` + `tzset()` + `CFTimeZoneResetSystem()` + `[NSTimeZone resetSystemTimeZone]`。
- `arm64e` 系统进程内用 `lldb` 调用 C 函数时，禁止把符号强转为 C 函数指针调用（如 `((int(*)(...))setenv)(...)`），会触发 PAC `EXC_BAD_ACCESS`；直接写 `(int)setenv(...)` / `(void)tzset()` 即可。
- WidgetKit `.appex` 小组件扩展空闲时会被 RunningBoard 冻结（Mach suspend），直接 `lldb expr` 执行目标代码会无限挂起；必须先在 `chronod` 内申请 `RBSDomainAttribute`（domain `com.apple.chronod`，name `DeliverEvent`，自带 15 秒自动失效）唤醒，每批不超过 2 个进程，并设硬超时与 `SIGCONT` 兜底。
- 通知中心里的日历日程提醒文本（如 `今天 08:00`）与图标日期由 `calaccessd`（链接 `CalendarNotification.framework`）生成并投递给 `usernotificationsd`，而非在 `NotificationCenter` 内格式化；注入 `calaccessd` 后其缓存的 `CALNDateStringUtils` 与 `CalDateLocalization` 会随 `NSSystemTimeZoneDidChangeNotification` 自动切到目标时区。
- Calendar 主窗口仍建议保留原生「时区支持」并选台北（`lastViewsTimeZone=Asia/Taipei`），该设置独立持久化，`reset` 不会清除。
- `launchctl setenv TZ` 不会传给 ControlCenter，且会污染普通用户进程，此路不通。
