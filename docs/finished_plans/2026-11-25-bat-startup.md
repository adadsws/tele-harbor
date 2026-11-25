# BAT 启动故障调试

2026-11-25：本次启动故障诊断与提示修复已完成；范围不包含重新验收下载、历史完整性或双击窗口显示。

## 原因与改动

当日两份真实日志在启动 Chrome 时返回 ProcessSingleton 锁定失败及 Windows 共享冲突 0x20，说明登录目录当时被另一实例占用。BAT 的依赖准备没有记录失败；错误发生在 Python 调用 Chrome 后。保留现有 BAT 和 Chrome 独占机制，在启动异常处理中增加原因与恢复步骤，不结束占用进程、不删除锁文件或登录资料。

首次空白隔离复现只收到 Playwright 的 TargetClosedError 和 Chrome 退出码 21，未返回 ProcessSingleton 文字，首次匹配因此失败。按 [Chromium 退出码定义](https://chromium.googlesource.com/chromium/src/+/main/content/public/common/result_codes.cc) 补充识别：仅在 Chrome 持久目录启动错误中将精确退出码 21 解释为目录占用，普通页面关闭、其他退出码及普通异常不误报。完整诊断留在本机日志，终端只显示恢复提示和日志位置。

## 验收

| 来源 | 输入 | 预期过程与结果 | 实际结论 |
| --- | --- | --- | --- |
| 真实故障及预测变体 | ProcessSingleton 错误、启动退出码 21、其他浏览器错误、退出码 210/1 | 占用才显示恢复提示；退出 1，保留详细日志，不输出完整浏览器启动参数 | 离线通过 |
| 实际项目入口 | 根目录 `download.bat --help`、无效参数 | 不启动浏览器，退出码分别为 0、2，写入退出记录 | 通过，分别 1.26 秒 |
| 当前真实配置 | 根目录 BAT，`--debug-window hidden`，输入 `q` | 使用当前登录会话到达群组菜单，退出并关闭 Chrome；不选择群组下载，配置不变 | 通过，退出 0，48.69 秒 |
| 空白隔离实测 | 持有 Chrome profile 后运行同配置 BAT | 复用 Chrome 保护，明确提示目录不可用并退出 1 | 修复后通过，2.52 秒 |
| 空白隔离实测 | 正常关闭持有者后重跑相同 BAT | 成功启动 Chrome；空白目录无登录，明确提示未登录并退出 1 | 通过，32.63 秒；不算账号登录通过 |
| 本机配置保护 | 实测前后配置状态与 SHA-256 | 保持一致，空白目录回归不使用原 profile、不扫描或下载消息 | 通过 |

最终离线入口 `python -m unittest discover -s tests -p "test_*.py" -q`：261 项通过，24.848 秒。实际 BAT 回归入口见 [项目规范](../AGENT_CONTEXT.md#评测与验收)。

本机证据：

- `~temp/logs/bat-debug-offline.log`：最终离线结果。
- `~temp/tests/bat-root-entry-20261125/result.json`：原入口帮助及参数退出码。
- `~temp/tests/bat-root-entry-20261125/actual-menu-result.json`：当前配置的实际菜单及正常退出；控制台留在同目录 `actual-menu.log`，不公开群组信息。
- `~temp/tests/bat-startup-20261125-163836-979860/`：首次占用提示匹配失败及释放后重开结果，保留失败记录。
- `~temp/tests/bat-startup-20261125-164000-753891/`：修复后帮助、占用、重开结果及控制台/诊断日志。

此前尝试对原登录目录做完整元数据盘点，因耗时主动停止，未进入复制或启动步骤；该尝试不记作保护验收通过。随后改为空白隔离目录完成占用回归，并另外用当前配置的根目录 BAT 验证现有登录会话和菜单正常启动、退出。真实下载、首次登录交互、可见双击窗口和五项完整业务验收本轮未验证；不把本次启动回归外推为下载通过。正常启动会更新 Chrome 会话资料，不声称原 profile 逐字节不变；本机配置 SHA-256 前后一致。

历史未确认事项沿用 [结案索引](2026-11-08-remaining-verification.md)，本次不自动重开或改判。
