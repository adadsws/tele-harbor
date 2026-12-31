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

## Audit omissions and publish staging

To restore current failures only, preview a fully verified isolated recovery receipt with `download.bat --install-recovered <results.json> --dry-run`, then omit `--dry-run` to install. This command does not launch Chrome or read completed media. Only attachments still marked failed can be installed; completed, skipped or user-moved completed items are protected. It verifies committed chunks, identity, size and SHA-256, installs into the original staging layout and appends that one result. It does not reorganize groups, reconcile completed paths or download new messages.

Preview before applying:

```bat
download.bat --repair-downloading --dry-run
download.bat --repair-downloading
```

This local maintenance command does not open Chrome or download new messages. By default it covers scan records and actual storage groups, including groups removed from configuration; pass group URLs to narrow it. Reports under configured `test_artifacts/download-repair/` separate unprocessed sources, failures, missing recorded paths, unsupported content, invalid partial headers, loose files and staging blockers. Local inventory does not prove the server history has no omissions.

Stale paths require a unique same-name file with matching identity, size and completion evidence. The default can reuse an unchanged identity/size/mtime snapshot. `--verify exact` rereads committed chunks and SHA-256 for stale paths; changed file state requires rereading even in the default mode. Text must match the scan bytes. Preview leaves business state unchanged. Apply backs up the scan and appends path updates without changing success/failure states or moving published files back.

Publication rereads committed chunks, size and SHA-256 for every member and checks content, segment manifests and the reply component. Incomplete groups, uncertain boundaries, extra files and conflicts remain in place. Files merge forward without overwriting; interrupted multi-file moves do not promise transaction rollback. A later run can reconcile files moved before their result paths were committed.

All segments in a reply component are verified before any segment moves. A corrupt later member keeps the entire component in place while existing published files remain where they are. Each segment is checked again immediately before moving to catch changes after the component check.

Normal download recovery also handles complete files whose result was never committed, without depending on one browser error string. Polls, contacts, locations, plain link previews, dice state, giveaways and giveaway results are saved as metadata and do not require file attachments. Games, invoices, stories, embedded-media previews and unknown constructors still fail explicitly rather than claiming complete preservation. Dice animation assets are not downloaded as message attachments.

[Back to project README](../../README_EN.md)
