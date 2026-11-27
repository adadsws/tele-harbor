# Download and resume

[简体中文](DOWNLOADS.md) · [English](DOWNLOADS_EN.md)

## Start downloading

1. Double-click `download.bat`.
2. [Choose a mode](MODES_EN.md), then select one group or “下载全部群组” (Download all groups). Check mode displays “检查” (Check).
3. Follow the progress and “保存到” output path. The example uses `downloaded` inside the project; your configuration sets the actual location.

To add your first group, see [Manage groups](GROUPS_EN.md).

## Stop and continue

- Press `Ctrl+C` during a task and wait for the exit message before closing the window.
- Next time, select the same group and use a download mode to continue.
- Enter `0` in the main menu to exit; follow other prompts to go back.

Check the console and logs for failures. A download-failure TXT explanation means the original attachment is still unfinished. Keep program records and temporary downloads; see [Data and file management](DATA_EN.md).

“已处理” counts attempted work, including reuse and failures. It does not mean every attachment succeeded. A segment or group with failures is labelled unfinished. The summary separates new, reused and failed attachments from unfinished message checks and other runtime errors; full details remain in the group log.

Server 5xx errors, expired file references and exhausted transfer timeouts trigger at most one download-page rebuild. The program checks the attachment identity again and resumes from committed chunks. A separately closed download page can also recover while the main session remains open; closing the whole Chrome session stops the task without restarting the browser. Persistent `500 UNKNOWN` errors remain failed, retain their notes and partial downloads, and allow other attachments to continue. Recovery cannot guarantee that Telegram will provide the original bytes.

Fast mode trusts previous completion records. If a completed file was moved away, it leaves the other files in that message in place and does not automatically redownload the missing file. Use Exact or Check mode to review missing files. Concurrent path, permission or sharing changes during a move stop processing and preserve the current state.

Existing completed text follows the same rule: Fast mode does not recheck old TXT paths at the end. Server message metadata, unfinished downloads and newly saved content still receive their normal checks. Reply links affect publication readiness, without changing how Fast mode trusts completed content.

Skipping completed content does not rebuild empty folders or directories containing only `段内清单.json`. A segment manifest is saved after local text, media or a failure note exists. Existing manifests still reject updates that would drop known members. Separate cleanup uses recoverable archival; Fast downloads do not scan all user directories for old shells.

Published files never move back to staging because a group member fails or a reply target is missing. A group may temporarily span both roots. Missing attachments stay in staging until the group is ready to merge forward. Identical generated helper copies may be archived recoverably; real filename conflicts still stop without overwriting either file.

[Back to project README](../../README_EN.md)
