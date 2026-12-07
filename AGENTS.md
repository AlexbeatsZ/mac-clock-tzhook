# tzhook — AGENTS

## Goal
类似 Windhawk 时钟 Hook：只改 macOS 菜单栏、通知中心（含日历/提醒通知生成）、桌面与通知中心小组件及原生时间类 App（不含 `Dock` 进程） 的**显示**时区，不改系统时区（`/etc/localtime` 与终端/普通程序保持系统时区）。

## Current State
- 2026-12-07：移除 `Dock` 注入目标（`tzhook_core.py` 与 `tzhook-watch.swift`），直接目标降为 15 个；原因见 Durable Lessons。
- 2026-12-06 v0.3.1：加固防停顿（`T` 状态）保护并修复静态小组件误匹配第三方同名扩展。
  - `run_lldb` 改为 `stdin=DEVNULL` 并在 `finally` 及 `SIGTERM`/`SIGINT` 退出路径中检查目标进程状态，若残留 `T`（`SIGSTOP`）立即 `SIGCONT` 恢复；`apply_all` 每次同步也会自检并恢复处于 `T` 状态的直接目标；`tzhook-watch` 增加 `SIGTERM` 优雅回收子进程 `sync`；静态小组件扩展限制为 `/System/` 路径，避免误匹配 Microsoft Outlook 同名 `CalendarWidgetExtension`。
- 2026-12-06 v0.3.0：**零轮询事件驱动**重构（`tzhook-watch.swift` + `tzhook_core.py` + `tzhook.sh`）。
  - 彻底移除定时轮询循环：原生 Swift 无头守护程序 `tzhook-watch`（以 `Local Development Code Signing` + 固定 identifier `io.github.alexbeatsz.tzhook-watch` 签名，`NSApplication.setActivationPolicy(.prohibited)` 无 Dock 图标）仅响应内核与系统框架事件，空闲时 100% 阻塞在 `CFRunLoop`/`kqueue` 上，0% CPU、0 定时唤醒：
    1. `NSWorkspace.didLaunchApplicationNotification`：监听 `ControlCenter`/`NotificationCenter`/`chronod`/`Dock`/`com.apple.dock.extra`/`UserNotificationCenter` 及 `Calendar`/`Clock`/`Reminders`/`Weather` 启动；无关 App 启动直接过滤忽略。
    2. `DispatchSource.makeProcessSource(.exit)`（`kqueue EVFILT_PROC NOTE_EXIT`）：对每个已注入目标 PID 注册内核退出事件，崩溃/重启后立刻调度一次 `tzhook_core.py sync` 重注入。
    3. `DispatchSource.makeFileSystemObjectSource`（`kqueue EVFILT_VNODE`）：监听 `.state` 内容变更与 `com.apple.notificationcenterui.plist` 的 `widgets.instances` 变更（忽略 `last-analytics-stamp` 等无关写入）。
    4. `NSWorkspace.didWakeNotification`、`sessionDidBecomeActiveNotification`、`NSSystemTimeZoneDidChangeNotification`。
  - `.pids.json` 改为按 `pid` 键索引（修复 `CalendarWidgetExtension` 等多实例小组件扩展同名互覆导致重复注入的问题），并修复单元素 `NSArray`（`__NSSingleObjectArrayI`）结果解析误判。
  - 全链路注入动作保持：`setenv("TZ", zone, 1)` + `tzset()` + `CFTimeZoneResetSystem()` + `[NSTimeZone resetSystemTimeZone]` + `[NSTimeZone setDefaultTimeZone:...]` + 进程内 `NSSystemTimeZoneDidChangeNotification` / `NSCalendarDayChangedNotification`。
  - 覆盖范围：16 个直接目标（菜单栏/通知中心/日历与提醒守护进程/Dock/原生时间类 App）+ 6 个静态小组件扩展 + 动态发现的所有已配置桌面/通知中心小组件扩展（经 `chronod` 15s 自动失效 `DeliverEvent` 断言唤醒后注入，再经 `CHSChronoServicesConnection` 强制刷新时间线）。
- 运行环境：macOS 26.6.2 Apple Silicon，SIP 自定义配置（Filesystem/Debugging/NVRAM 保护关闭），系统时区 `America/Los_Angeles`，tzhook 当前状态 `Asia/Taipei`。
- 状态文件 `.state`、`.pids.json`、`.inject.lock`、`watch.log` 及编译产物 `tzhook-watch` 均已 gitignore。
- 自启：`~/Library/LaunchAgents/io.github.alexbeatsz.tzhook.plist`（仓库内副本 `launchagent.plist`）跑 `tzhook.sh watch`（`exec` 至 `tzhook-watch`），日志 `watch.log`。卸载：`launchctl bootout gui/501/io.github.alexbeatsz.tzhook` 并删除该 plist。

## Active Work
- 无阻塞项。已有已投递到通知中心数据库的历史通知文案（如注入 `calaccessd` 前已生成的日历通知）不会回溯改写，仅影响注入后新生成的通知。

## Build / Run / Test
- 编译并签名 `tzhook-watch`：
  ```bash
  swiftc -O -framework AppKit -framework Foundation tzhook-watch.swift -o tzhook-watch
  codesign --force --sign "Local Development Code Signing" --identifier "io.github.alexbeatsz.tzhook-watch" tzhook-watch
  codesign -d -r- tzhook-watch   # 确认含 certificate leaf
  ```
- 语法检查：`bash -n tzhook.sh && /usr/bin/python3 -m py_compile tzhook_core.py`。
- 状态查询：`./tzhook.sh status`（快速只读）或 `./tzhook.sh status --verify`（主动探测 live `systemTimeZone`）。

## Durable Lessons
- 仅调用 `[NSTimeZone setDefaultTimeZone:]` 在 macOS 26 / Swift Foundation 中**不会**改变 `TimeZone.current`、`NSTimeZone.system`、`CFTimeZoneCopySystem()` 或 `localtime_r()`，必须配合 `setenv("TZ", ...)` + `tzset()` + `CFTimeZoneResetSystem()` + `[NSTimeZone resetSystemTimeZone]`。
- `arm64e` 系统进程内用 `lldb` 调用 C 函数时，禁止把符号强转为 C 函数指针调用（如 `((int(*)(...))setenv)(...)`），会触发 PAC `EXC_BAD_ACCESS`；直接写 `(int)setenv(...)` / `(void)tzset()` 即可。
- WidgetKit `.appex` 小组件扩展空闲时会被 RunningBoard 冻结（Mach suspend），必须先在 `chronod` 内申请 `RBSDomainAttribute`（domain `com.apple.chronod`，name `DeliverEvent`，自带 15 秒自动失效）唤醒，每批不超过 2 个进程，并设硬超时与 `SIGCONT` 兜底。
- 同一小组件扩展（如 `CalendarWidgetExtension`）可同时运行多个实例进程，状态追踪必须按 `pid` 而非进程名做主键。
- ObjC 单元素 `@[ x ]` 的类名是 `__NSSingleObjectArrayI` 而非 `__NSArrayI`，解析 `lldb` 输出时不要硬编码 `<__NSArray`。
- `com.apple.notificationcenterui.plist` 会被系统定期写入 `last-analytics-stamp`，监听小组件变更时必须比较解析后的 `widgets.instances`，不能只看文件 `mtime`。
- 通知中心的日历提醒文本与图标日期由 `calaccessd`（链接 `CalendarNotification.framework`）生成并投递给 `usernotificationsd`。
- 无特权用户进程调用 `RBSProcessMonitor` 无法读取其他进程状态（需 `com.apple.runningboard.process-state`），因此采用 `NSWorkspace` + `kqueue(EVFILT_PROC, NOTE_EXIT)` + `kqueue(EVFILT_VNODE)` 组合实现零轮询事件驱动。
- Calendar 主窗口仍建议保留原生「时区支持」并选台北（`lastViewsTimeZone=Asia/Taipei`），该设置独立持久化，`reset` 不会清除。
- `launchctl setenv TZ` 不会传给 ControlCenter 且会污染普通用户进程，此路不通。
- **不要注入 App 启动器进程（`Dock`）**：注入的 `setenv("TZ")` 会随 LaunchServices 启动请求带进新 App 的 launchd job 环境（`launchctl print gui/501/application.<bundle>...` 可见 `TZ =>`），从 Dock 打开的 App（如 Claude 及其子 shell）全部变成目标时区，违背"普通程序保持系统时区"。排查时 `launchctl getenv TZ` 为空、`ps eww` 看不到 Dock 运行期 setenv，容易误判。`open -a` 从带 TZ 的 shell 启动不会传递 TZ。
