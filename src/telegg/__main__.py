"""BAT/CMD 入口：正常可见运行，自动调试可明确选择无窗口。"""

from __future__ import annotations

import argparse
import json
import asyncio
import os
import sys
import time
from contextlib import suppress
from pathlib import Path

from playwright.async_api import (async_playwright, Error as BrowserError,
                                  TimeoutError as BrowserTimeout)

from .browser import (audit_messages, download_group, open_group, wait_for_login, cached_group_names,
                       DownloadTransportUnavailable)
from .diagnostics import (detail, failure, log_location, start_log,
                          startup_step, startup_context)
from .errors import LocalDataError
from .group_menu import GROUPS_FILE, MODE_LABELS, choose_groups, load_groups, save_groups
from .extra_files import check_extra_files, loose_storage_files, storage_groups
from .layout_migration import migrate_group_layout
from .layout import group_id
from .local_config import checked_path, load_paths, load_proxy, checked_proxy
from .storage_review import inspect_group, finish_review
from .run_status import IssueCounts, summary_lines


def output_path(value: str) -> Path:
    """将路径拒绝原因直接交给参数解析器显示。"""
    try:
        return checked_path(value, '--output')
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def arguments(argv: list[str] | None = None) -> argparse.Namespace:
    paths = load_paths()
    load_groups()
    parser = argparse.ArgumentParser(description='使用可见 Chrome 从 Telegram Web 下载群组媒体；无需 API 凭据')
    parser.add_argument('groups', nargs='*', help='Telegram Web K 群组链接；留空进入群组选择菜单')
    parser.add_argument('--output', type=output_path,
                        default=paths['output'], help='输出根目录')
    parser.add_argument('--limit', type=int, help='每组仅处理最新 N 条消息，用于调试')
    parser.add_argument('--dry-run', action='store_true', help='只扫描并显示目录计划')
    parser.add_argument('--check-extra-files', action='store_true',
                        help='检查已下载缺失和额外文件，不下载新内容；结束后统一询问是否补齐/归档')
    parser.add_argument('--repair-downloading', action='store_true',
                        help='核对下载遗漏、修复失效路径并补发布完整暂存编组；--dry-run 只预览，不启动 Chrome')
    parser.add_argument('--install-recovered', type=Path,
                        help='从已验收隔离清单安装当前 failed 附件；不处理已完成/已移动文件，可加 --dry-run')
    parser.add_argument('--migrate-standalone-layout', action='store_true',
                        help='给已有无 group 消息增加前一相册定位层；可配 --dry-run 先预览')
    parser.add_argument('--layout-plan', type=Path, help='按此前预览清单执行单群布局迁移')
    parser.add_argument('--audit-messages', type=int, metavar='N', help='每群核对最新至少 N 条原消息并写扫描记录，不下载')
    parser.add_argument('--full-scan', action='store_true', help='忽略扫描断点，从最新端重新扫描完整历史')
    parser.add_argument('--rebuild-local', action='store_true',
                        help=argparse.SUPPRESS)
    parser.add_argument('--verify', choices=('fast', 'exact'), default='fast',
                        help='已有文件校验：fast 按消息编组标记快速跳过（默认），exact 逐文件重新计算 SHA-256')
    parser.add_argument('--debug-window', choices=('hidden', 'visible'), default='visible',
                        help='调试窗口：hidden 无可见 Chrome 窗口，visible 有可见窗口（正常 BAT 默认）')
    parser.add_argument('--proxy', type=checked_proxy, default=load_proxy(),
                        help='Chrome 本次使用的 HTTP/SOCKS5 代理；默认读取本机配置的可选 proxy')
    parser.add_argument('--login-only', action='store_true', help='只打开 Chrome 供首次登录')
    parser.add_argument('--pause-at-oldest', action='store_true', help=argparse.SUPPRESS)
    return parser.parse_args(argv)


async def run(argv: list[str] | None = None) -> int:
    args = arguments(argv)
    if args.limit is not None and args.limit < 1:
        raise ValueError('--limit 必须大于 0')
    if args.audit_messages is not None and args.audit_messages < 1:
        raise ValueError('--audit-messages 必须大于 0')
    if args.audit_messages is not None and (args.limit is not None or args.dry_run or args.full_scan):
        raise ValueError('--audit-messages 不可与 --limit、--dry-run、--full-scan 同用')
    if args.full_scan and args.limit is not None:
        raise ValueError('--full-scan 不可与 --limit 同时使用')
    if getattr(args, 'rebuild_local', False):
        raise ValueError('--rebuild-local 已停用；旧媒体复用功能已移除')
    if getattr(args, 'pause_at_oldest', False):
        raise ValueError('--pause-at-oldest 的旧网页暂停流程已停用；下载扫描使用服务器原始消息')
    if getattr(args, 'check_extra_files', False):
        validate_extra_options(args)
    migrating = getattr(args, 'migrate_standalone_layout', False)
    layout_plan = getattr(args, 'layout_plan', None)
    if layout_plan is not None and not migrating:
        raise ValueError('--layout-plan 只能与 --migrate-standalone-layout 同用')
    if migrating:
        if (args.limit is not None or args.audit_messages is not None or args.full_scan or
                args.login_only or getattr(args, 'check_extra_files', False)):
            raise ValueError('--migrate-standalone-layout 不可与限额、消息核验、全扫描、仅登录或额外文件检查同用')
        if layout_plan is not None:
            peer = json.loads(layout_plan.read_text(encoding='utf-8'))['peer']
            args.groups = [f'https://web.telegram.org/k/#{peer}']
        elif not args.groups:
            args.groups = [item.url for item in load_groups()]
    for url in args.groups:
        group_id(url)
    if getattr(args, 'install_recovered', None):
        if (args.limit is not None or args.audit_messages is not None or args.full_scan or args.login_only
                or migrating or getattr(args, 'check_extra_files', False) or getattr(args, 'repair_downloading', False)):
            raise ValueError('--install-recovered 不可与下载、检查或布局迁移任务混用')
        from .failed_recovery import install_recovered
        paths = load_paths()
        if args.output != paths['output']:
            raise ValueError('失败恢复只使用原本机业务根，不接受 --output 改写')
        report_path, report = await asyncio.to_thread(install_recovered, paths, args.install_recovered,
            apply=not args.dry_run, peers=[group_id(url) for url in args.groups] or None)
        print(f'[失败恢复] 核对 {len(report["jobs"])}，保护跳过 {len(report["skipped"])}，错误 {len(report["errors"])}', flush=True)
        print(f'[恢复报告] {report_path}', flush=True)
        return int(bool(report['errors']))
    if getattr(args, 'repair_downloading', False):
        if (args.limit is not None or args.audit_messages is not None or args.full_scan or
                args.login_only or migrating or getattr(args, 'check_extra_files', False)):
            raise ValueError('--repair-downloading 仅可与群链接、--output、--dry-run、--verify 和窗口参数同用')
        from .download_repair import repair_downloads
        paths = load_paths()
        paths.update(output=args.output, staging=extra_storage_paths(args.output)[0],
                     partials=extra_storage_paths(args.output)[1])
        report_path, report = await asyncio.to_thread(repair_downloads, paths,
            [group_id(url) for url in args.groups] or None, apply=not args.dry_run, exact=args.verify == 'exact')
        updates = sum(group.get('path_updates_applied', 0) for group in report['groups'])
        repairable = sum(sum(row['outcome'] == 'repairable' for row in group.get('path_repairs', []))
                         for group in report['groups'])
        print(f'[路径核对] 可修复 {repairable} 条，已更新 {updates} 条', flush=True)
        print(f'[暂存修复] {json.dumps(report["counts"], ensure_ascii=False)}', flush=True)
        print(f'[盘点报告] {report_path}', flush=True)
        return int(bool(report['errors'] or report['counts'].get('error')))
    hidden = getattr(args, 'debug_window', 'visible') == 'hidden'
    if args.login_only and hidden:
        raise ValueError('首次登录需要 --debug-window visible；无可见窗口模式不能交互登录')
    profile = load_paths()['chrome_profile']
    profile.mkdir(parents=True, exist_ok=True)
    print(f'[Chrome] {"无可见窗口调试" if hidden else "启动可见窗口"}，打开 Telegram Web。', flush=True)
    async with startup_context('启动浏览器驱动', async_playwright()) as playwright:
        context = await startup_step('启动 Chrome', playwright.chromium.launch_persistent_context(
            user_data_dir=str(profile), channel='chrome', headless=hidden,
            accept_downloads=True, viewport=None,
            **({'proxy': {'server': args.proxy}} if getattr(args, 'proxy', None) else {}),
        ))
        page = context.pages[0] if context.pages else await context.new_page()
        failures = total_messages = total_downloaded = total_existing = total_extra = 0
        task_started = time.monotonic()
        current_verify = 'extras' if getattr(args, 'check_extra_files', False) else getattr(args, 'verify', 'fast')

        def change_verify(mode: str) -> None:
            nonlocal current_verify
            current_verify = mode

        try:
            await startup_step('连接 Telegram 网页', page.goto(
                'https://web.telegram.org/k/', wait_until='domcontentloaded'))
            try:
                await startup_step('检查 Telegram 登录', wait_for_login(
                    page, timeout=15_000 if hidden else 300_000))
            except BrowserTimeout:
                if hidden:
                    print('[登录未就绪] 无可见窗口模式不自动开窗；'
                          '请使用 --debug-window visible 检查登录后重试。', flush=True)
                raise
            print('[准备] 环境就绪：Chrome 已打开，Telegram 已登录。', flush=True)
            if args.login_only:
                print('按 Enter 关闭 Chrome。', flush=True)
                await asyncio.to_thread(input)
                return 0
            if not args.groups:
                configured = load_groups()
                names = await startup_step('读取已缓存群组名称', cached_group_names(
                    page, [item.identity for item in configured])) if configured else {}
                for number, item in enumerate(configured, 1):
                    if item.identity in names:
                        continue
                    print(f'[准备] 正在读取群组名称 {number}/{len(configured)}', flush=True)
                    try:
                        names[item.identity] = await startup_step(
                            f'读取群组名称 {number}/{len(configured)}',
                            open_group(page, item.url, require_message=False))
                    except Exception as exc:
                        detail(f'群名读取失败 {item.identity}: {type(exc).__name__}: {exc}')
                        print('  一个群组的名称暂不可用，菜单将显示编号。', flush=True)
            while True:
                if args.groups:
                    groups = args.groups
                else:
                    groups = choose_groups(configured, lambda updated: save_groups(GROUPS_FILE, updated),
                                           names=names, verify_mode=current_verify,
                                           on_verify_change=change_verify)
                if groups is None:
                    print('已退出，正在关闭 Chrome。', flush=True)
                    return 1 if failures else 0
                reviewing = current_verify in ('exact','extras') and not migrating and args.audit_messages is None and not args.dry_run
                existing_reviews = {}
                download_failures = {}
                group_issues = {}
                if current_verify == 'extras':
                    validate_extra_options(args)
                if reviewing:
                    staging, partials = extra_storage_paths(args.output)
                    configured_ids = {item.identity for item in load_groups()}
                    selected_ids = {group_id(url) for url in groups}
                    if selected_ids == configured_ids:
                        extra_ids = storage_groups(args.output, staging, partials) - selected_ids
                        groups = [*groups, *(f'https://web.telegram.org/k/#{identity}' for identity in sorted(extra_ids))]
                print(f'[任务] 已选群组 {len(groups)} 个 · '
                      f'{"无 group 目录迁移预览" if migrating and args.dry_run else "无 group 目录迁移" if migrating else MODE_LABELS[current_verify]}', flush=True)
                loose = []
                if current_verify != 'extras':
                    print(f'[保存到] {args.output.resolve()}', flush=True)
                if reviewing:
                    try:
                        loose = await asyncio.to_thread(loose_storage_files, args.output, staging, partials)
                        total_extra += len(loose)
                    except Exception as exc:
                        failures += 1
                        failure('额外文件检查：下载根目录盘点失败')
                        print(f'[下载根目录检查失败] {exc}', file=sys.stderr, flush=True)
                for group_number, url in enumerate(groups, 1):
                    group_started = time.monotonic()
                    print(f'\n[群组 {group_number}/{len(groups)}] 正在打开', flush=True)
                    try:
                        if migrating:
                            paths = load_paths()
                            if args.output.resolve() != paths['output']:
                                raise ValueError('布局迁移仅操作本机配置指向的数据目录')
                            options = {'apply': not args.dry_run}
                            if layout_plan is not None:
                                options['preview'] = layout_plan
                            count, report = await migrate_group_layout(page, url, paths, **options)
                            print(f'[{"迁移预览" if args.dry_run else "迁移完成"}] {count} 个文件 · 清单：{report}', flush=True)
                            continue
                        if current_verify == 'extras':
                            # 与逐文件下载共用检查；这里不扫描/保存新增消息。
                            existing_reviews[url] = await inspect_group(page, url, args.output, staging, partials)
                            continue
                        if args.audit_messages is not None:
                            bubbles, sources = await audit_messages(page, url, args.audit_messages)
                            total_messages += sources
                            detail(f'群组 {group_id(url)} 核验页面消息块 {bubbles}，原消息 {sources}')
                            print(f'[群组 {group_number}/{len(groups)} 完成] '
                                  f'已核对 {sources} 条消息，未下载', flush=True)
                            continue
                        on_group_open = None
                        if not args.groups:
                            on_group_open = lambda title, identity=group_id(url): names.__setitem__(identity, title)
                        if reviewing:
                            existing_reviews[url] = await inspect_group(page, url, args.output, staging, partials)
                        counts = IssueCounts()
                        count, done, skipped, failed = await download_group(
                            page, url, args.output, args.limit, args.dry_run,
                            on_group_open, args.full_scan, getattr(args, 'pause_at_oldest', False),
                            current_verify == 'exact',
                            current_verify in ('fast','exact'),
                            reviewed=reviewing,
                            issues=counts,
                        )
                        group_issues[url] = counts
                        failures += failed
                        download_failures[url] = failed
                        total_messages += count
                        total_downloaded += done
                        total_existing += skipped
                        detail(f'GROUP_RESULT index={group_number} messages={count} '
                               f'downloaded={done} existing={skipped} failed={failed}')
                        label = f'群组 {group_number}/{len(groups)} ' + ('未完成' if failed else '完成')
                        print('\n'.join(summary_lines(label, count, done, skipped, failed, counts,
                                                     time.monotonic() - group_started)), flush=True)
                        if failed:
                            print(f'  [日志] {log_location()}', flush=True)
                    except Exception as exc:
                        failures += 1
                        download_failures[url] = download_failures.get(url,0)+1
                        report_group_error(exc, group_number, len(groups), url)
                if reviewing:
                    # 新下载可能改变记录/目录，流程结束后重新生成待确认清单。
                    print('[获取与检查流程完成] 正在汇总最终缺失和额外文件清单',flush=True)
                    reviews = []
                    complete_review = True
                    for url in groups:
                        if url not in existing_reviews and download_failures.get(url):
                            # 初次核验已失败，未开始下载；不再完整重读同一批媒体。
                            complete_review=False
                            continue
                        try:
                            prior = existing_reviews.get(url)
                            reviews.append(prior if current_verify == 'extras' and prior is not None else
                                           await inspect_group(page, url, args.output, staging, partials,previous=prior))
                        except Exception as exc:
                            complete_review = False
                            failures += 1
                            report_group_error(exc, groups.index(url)+1, len(groups), url)
                    if complete_review:
                        try:
                            loose = await asyncio.to_thread(loose_storage_files,args.output,staging,partials)
                            repair_failures, changed = await finish_review(page,reviews,loose)
                            failures += repair_failures
                            if changed and not repair_failures and current_verify == 'exact':
                                for review in reviews:
                                    retired_known = any(path in review.expected for path in review.extras)
                                    if not retired_known and not download_failures.get(review.url):
                                        continue
                                    print('[继续下载] 修正后继续本群未完成的新内容',flush=True)
                                    await inspect_group(page,review.url,args.output,staging,partials)
                                    counts = IssueCounts()
                                    count,done,skipped,failed = await download_group(
                                        page,review.url,args.output,args.limit,False,
                                        exact_verify=True,coarse_skip=True,reviewed=True,issues=counts)
                                    group_issues[review.url] = counts
                                    failures += failed-download_failures.get(review.url,0)
                                    total_messages += count
                                    total_downloaded += done
                                    total_existing += skipped
                        except Exception as exc:
                            failures += 1
                            print(f'[修正失败] {exc}；现场及已完成操作保留',file=sys.stderr,flush=True)
                    else:
                        print('[检查未完成] 不按不完整清单执行修正',flush=True)
                if migrating:
                    print(f'\n[布局迁移] 失败 {failures}；未下载附件，未覆盖现有文件', flush=True)
                elif current_verify == 'extras':
                    print(f'\n[本次检查] 检查/修正失败 {failures}；未下载新增消息或附件', flush=True)
                elif args.audit_messages is not None:
                    print(f'\n[本次总计] 已核对原消息 {total_messages}，失败 {failures}，未下载', flush=True)
                else:
                    counts = IssueCounts(sum(value.attachments for value in group_issues.values()),
                                         sum(value.verification for value in group_issues.values()))
                    print('\n' + '\n'.join(summary_lines('本次总计', total_messages, total_downloaded,
                          total_existing, failures, counts, time.monotonic() - task_started)), flush=True)
                if args.groups:
                    return 1 if failures else 0
                print('[菜单] 本次群组获取已结束，返回主菜单。', flush=True)
        finally:
            # Ctrl+C 可能先关闭 Playwright 驱动；清理报错不能掩盖原本的中断状态。
            with suppress(Exception):
                await context.close()


def extra_storage_paths(output: Path) -> tuple[Path, Path]:
    """成品、完整 downloading 与配置分片根使用同一套路径约定。"""
    paths = load_paths()
    if output.resolve() == paths['output']:
        return paths['staging'], paths['partials']
    base = output.resolve()
    return (base.parent / f'.{base.name}.telegg-staging',
            base.parent / f'.{base.name}.telegg-partials')


def validate_extra_options(args: argparse.Namespace) -> None:
    """检查必须覆盖本地涉及范围，拒绝会使其混入下载或截断范围的参数。"""
    if (args.limit is not None or args.audit_messages is not None or args.dry_run or
            args.full_scan or args.login_only):
        raise ValueError('--check-extra-files / 检查额外文件模式不可与 '
                         '--limit、--audit-messages、--dry-run、--full-scan、--login-only 同用')


def report_group_error(exc: Exception, number: int, total: int, url: str) -> None:
    failure(f'群组 {number}/{total} {group_id(url)} 失败')
    if isinstance(exc, LocalDataError):
        print(f'[本地数据错误] {exc}；已停止本群，未自动修复。', file=sys.stderr, flush=True)
    elif isinstance(exc, DownloadTransportUnavailable):
        print(f'[下载连接中断] {exc}', file=sys.stderr, flush=True)
    elif isinstance(exc, BrowserTimeout):
        print('[页面超时] Telegram 页面或目标群组未能及时就绪；本群已停止，已有文件和断点保留。',
              file=sys.stderr, flush=True)
    print(f'[群组 {number}/{total} 失败] 处理未完成，详情见 {log_location()}',
          file=sys.stderr, flush=True)


def profile_lock_error(exc: Exception) -> bool:
    """只识别 Chrome 启动时的独占失败，不将普通页面关闭误报为目录占用。"""
    if not isinstance(exc, BrowserError):
        return False
    message = str(exc)
    # Chromium 的退出码 21 为 PROFILE_IN_USE；部分实测只返回此码，没有 stderr。
    # 来源：https://chromium.googlesource.com/chromium/src/+/main/content/public/common/result_codes.cc
    return ('Failed to create a ProcessSingleton' in message or
            ('BrowserType.launch_persistent_context:' in message and
             '<process did exit: exitCode=21,' in message))


def run_exit_status() -> tuple[int, str]:
    """记录所有可处理的退出；窗口被强制结束时不伪造正常结束记录。"""
    try:
        code = asyncio.run(run())
        return code, 'incomplete' if code else 'completed'
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else int(bool(exc.code))
        return code, 'cli'
    except (KeyboardInterrupt, EOFError):
        print('已中断', file=sys.stderr)
        return 130, 'interrupted'
    except Exception as exc:
        failure('启动失败')
        # 复用 Chrome 自身的独占保护；不强杀其他实例或删除登录锁文件。
        if profile_lock_error(exc):
            print('[登录目录不可用] Chrome 无法锁定登录目录，通常是另一个下载窗口或 Chrome 正在使用。\n'
                  '请先关闭先前的下载窗口及其 Chrome，再重新运行 download.bat；'
                  '若已关闭，请检查登录目录的写入权限。', file=sys.stderr, flush=True)
        print(f'启动失败，请查看 {log_location()}', file=sys.stderr)
        return 1, 'error'


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='backslashreplace')
    start_log()
    detail(f'RUN_START pid={os.getpid()}')
    code, reason = run_exit_status()
    detail(f'RUN_EXIT pid={os.getpid()} code={code} reason={reason}')
    raise SystemExit(code)


if __name__ == '__main__':
    main()
