# Install and sign in

[简体中文](SETUP.md) · [English](SETUP_EN.md)

1. Install Python 3.11 or later and Google Chrome.
2. Copy the [example configuration](../../config/config.example.json) as `config.local.json` in the same folder. Keep an existing configuration; check for an unwanted `.txt` suffix.
3. Double-click `download.bat`, wait for setup, then sign in to Telegram in the browser that opens.
4. Follow [Manage groups](GROUPS_EN.md) to add a group.

The first run needs internet access for setup. Use an account that can view your target groups.

Preparation identifies the browser driver, Chrome, page connection, sign-in check and group-name lookup. Steps taking over five seconds keep showing elapsed time; local diagnostic logs record their duration. Names come from the signed-in page's cache first; only missing names require opening individual chats. Preparation before the menu is not a download.

The `chrome_profile` location is independent of downloads, staging and partial files. If the Chrome window itself is slow to appear, check profile I/O first. Before changing its location, close this project's Chrome, copy the sign-in data, retain the old directory and a configuration backup, then verify sign-in and the actual entry point. Rebuildable caches do not justify clearing account data.

If the sign-in profile is unavailable, close the earlier download window and its Chrome before restarting. Multiple download instances cannot share one profile. If all such windows are closed, check write permissions for the profile directory; keep its lock files and sign-in data intact.

Example paths are relative to the project root: finished files use `downloaded`; staging and partials use `downloading/groups` and `downloading/partials`; sign-in and scan state use `.local/chrome-profile` and `.local/telegram-state/scan-records`; test artifacts use `~temp/tests`. You can change these in the configuration.

If a proxy is required, add `"proxy": "http://127.0.0.1:10808"` to local configuration, or run `download.bat --proxy http://127.0.0.1:10808`. Use the actual local listener address and port. HTTP, HTTPS and SOCKS5 are supported. Omit the setting or use `null` to retain Chrome's default network configuration. This affects only Chrome launched by this program, without changing Windows proxy settings.

[Back to project README](../../README_EN.md)
