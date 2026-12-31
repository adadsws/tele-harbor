# 安装与登录

[简体中文](SETUP.md) · [English](SETUP_EN.md)

1. 安装 Python 3.11 或更高版本，以及 Google Chrome。
2. 复制 [配置示例](../../config/config.example.json)，在同一文件夹保存为 `config.local.json`。已有配置就继续使用，不要覆盖，也不要多出 `.txt` 后缀。
3. 双击 `download.bat`，等待准备完成，在打开的网页中登录 Telegram。
4. 按 [群组管理](GROUPS.md) 添加群组。

首次启动需要联网准备环境。请使用能查看目标群组的账号。

需要代理时，可在本机配置增加 `"proxy": "http://127.0.0.1:10808"`，或本次运行传 `download.bat --proxy http://127.0.0.1:10808`；地址和端口以本机代理软件实际监听为准。支持 HTTP、HTTPS 和 SOCKS5；配置为 `null` 或省略时沿用 Chrome 的默认网络设置。此项只影响程序启动的 Chrome，不修改 Windows 系统代理。

准备阶段会分别显示浏览器驱动、Chrome、网页连接、登录检查和群名读取；等待超过 5 秒会持续显示已等待时间，具体耗时记录在本机诊断日志中。群名优先读取已登录页面的缓存，缺失的名称才逐群连接；尚未出现菜单时不代表已经下载。

登录目录由 `chrome_profile` 独立配置，可与下载、暂存和断点分开放置。若 Chrome 窗口本身出现慢，应先核对登录目录的读写耗时；调整位置时先关闭本项目 Chrome，复制完整登录资料并保留原目录和配置备份，验证登录及实际入口后再使用新位置。缓存可重建，不要以清空账号资料代替排障。

若显示“登录目录不可用”，先关闭原先的下载窗口及其 Chrome，再重新启动。同一登录目录不能供多个下载实例同时使用；窗口都已关闭仍报错时，检查登录目录的写入权限，不要删除锁文件或登录资料。

示例路径均相对项目根目录：成品放在 `downloaded`，暂存和分片分别放在 `downloading/groups`、`downloading/partials`，登录与扫描状态分别放在 `.local/chrome-profile`、`.local/telegram-state/scan-records`，测试产物放在 `~temp/tests`。也可在配置中修改。

[返回项目 README](../../README.md)
