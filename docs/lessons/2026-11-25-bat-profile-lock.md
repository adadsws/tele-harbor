# Chrome 登录目录占用提示

- 本项目的 Playwright 1.61.0 有两种真实启动占用表现：ProcessSingleton 明文错误，或没有 stderr、仅包含 Chrome 退出码 21 的 TargetClosedError。应限定持久目录启动场景并兼容两者，不以普通页面关闭判断目录占用。
- 使用空白隔离 profile 持有者复现占用，再正常关闭持有者并重跑 BAT；空白 profile 后续未登录是预期拒绝，不算真实登录通过。当前真实配置的菜单另行输入退出指令验证，避免把复制和盘点庞大登录目录当作启动调试前置条件。
- 本次输入、过程、结果及失败后重测证据见 [调试记录](../finished_plans/2026-11-25-bat-startup.md)。
