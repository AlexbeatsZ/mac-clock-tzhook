# tzhook — AGENTS

## Goal
类似 Windhawk 时钟 Hook：只改 macOS 菜单栏时钟、通知中心（及其承载的小组件）和苹果日历显示用的时区，不改系统时区。

## Current State
- 2026-11-16 v0.1.0：TARGETS 新增 Calendar；原 LaunchAgent 已重载，运行状态 Asia/Taipei。苹果日历开启原生时区支持并选台北，lastViewsTimeZone=Asia/Taipei；实际课程日期与 08:00/09:55 起止显示已核对。系统仍 America/Los_Angeles，整机重启未测。
- 单文件 `tzhook.sh`（set/reset/status/watch），macOS 26.6.2 Apple Silicon 实测：菜单栏时钟随 set/reset 立即切换。
- 本机 SIP 为自定义配置（Filesystem/Debugging/NVRAM 保护关闭）。
- 状态文件 `.state`（当前时区）、`.pid.<进程>`（上次设置时的 pid）在项目目录内，已 gitignore。
- 自启：`~/Library/LaunchAgents/io.github.alexbeatsz.tzhook.plist`（仓库内副本 `launchagent.plist`，路径写死本机项目目录）跑 `watch`，日志 `watch.log`。卸载：`launchctl bootout gui/501/io.github.alexbeatsz.tzhook` 并删除该 plist。
- 未做：小组件扩展进程（如 WorldClockWidget）未注入，「数字时钟」小组件仍按自身城市设置显示。

## Build / Run / Test
- 无需构建。验证：`./tzhook.sh set Europe/London` 后读菜单栏时钟（AX `com.apple.menuextra.clock` 的 AXValue）应为伦敦时间；`reset` 后恢复。

## Durable Lessons
- Calendar 的 defaultTimeZone 影响时间描述，但已打开的日期分组可缓存旧视图时区。必须同时使用日历原生「时区支持」和主窗口时区选择器固定视图；该设置独立持久化，脚本 reset 不会还原它。
- `launchctl setenv TZ` 不会传给 ControlCenter（launchd 给它的环境只有固定几项），此路不通。
- SIP 关掉 Debugging Restrictions 后，Xcode 的 lldb 可直接附加系统进程并执行 ObjC 表达式，不需要 arm64e 预览 ABI 启动参数，也不需要开发者模式。
- `setDefaultTimeZone:` 改的是 defaultTimeZone；`localTimeZone` 名称仍显示系统时区，但时钟格式化跟随 default。传 nil 即还原。
- 之前的覆盖层方案见 GitHub AlexbeatsZ/MenuClock（只能管菜单栏时钟）。
