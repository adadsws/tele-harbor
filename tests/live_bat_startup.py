"""在空白隔离目录中复现 Chrome 占用，验证真实 BAT 的提示和关闭后重开。"""

import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path

from playwright.async_api import async_playwright

from telegg.local_config import CONFIG_FILE, load_paths
from matrix_harness.execution import run_bat
from matrix_harness.isolation import (configure, prepare_runtime, protected_state,
                                      write_json)


async def verify(suite):
    project = Path(__file__).resolve().parents[1]
    paths = load_paths()
    roots = {'config': CONFIG_FILE}
    if any(suite.is_relative_to(paths[key]) or paths[key].is_relative_to(suite)
           for key in ('output', 'staging', 'partials', 'scan_records', 'chrome_profile')):
        raise ValueError('隔离测试根与原数据目录重叠，未启动测试')
    before = protected_state(roots, [CONFIG_FILE])
    suite.mkdir(parents=True)
    runtime, profile = prepare_runtime(project, suite, suite / 'empty-profile')
    configure(runtime, suite / 'work', profile, '-1000000001')
    # 仅验证启动与未登录处理，不读取真实群组清单，也不进行下载或扫描。
    config_file = runtime / 'config/config.local.json'
    config = json.loads(config_file.read_text(encoding='utf-8'))
    config['groups'] = []
    write_json(config_file, config)

    def launch(name, extra_args=()):
        return run_bat(runtime, suite / f'{name}.log', None, 'fast', set(),
                       timeout=120, limit=None, input_bytes=b'q\n\n', extra_args=extra_args)

    help_result = await asyncio.to_thread(launch, 'help', ('--help',))
    help_console = help_result.pop('_console')
    help_result['passed'] = help_result['exit'] == 0 and '--debug-window' in help_console
    async with async_playwright() as playwright:
        holder = await playwright.chromium.launch_persistent_context(
            user_data_dir=str(profile), channel='chrome', headless=True,
            accept_downloads=True, viewport=None)
        try:
            collision = await asyncio.to_thread(launch, 'occupied')
        finally:
            await holder.close()
    collision_console = collision.pop('_console')
    collision['passed'] = (collision['exit'] == 1 and collision['normal_exit_logged']
                           and '[登录目录不可用]' in collision_console
                           and '先关闭先前的下载窗口' in collision_console)
    recovery = await asyncio.to_thread(launch, 'reopened')
    recovery_console = recovery.pop('_console')
    # 空白 profile 没有账号；到达登录检查且明确报未登录，证明占用已释放。
    recovery['passed'] = (recovery['exit'] == 1 and recovery['normal_exit_logged']
                          and '[登录未就绪]' in recovery_console
                          and '[登录目录不可用]' not in recovery_console)
    unchanged = before == protected_state(roots, [CONFIG_FILE])
    result = dict(help=help_result, occupied=collision, reopened=recovery,
                  original_config_unchanged=unchanged, original_profile_used=False)
    result['passed'] = unchanged and all(item['passed'] for item in
                                        (help_result, collision, recovery))
    write_json(suite / 'result.json', result)
    print(json.dumps({'suite': str(suite), **result}, ensure_ascii=False), flush=True)
    return 0 if result['passed'] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true', help='使用空白登录目录进行有界 BAT 实测')
    args = parser.parse_args()
    if not args.run:
        parser.print_help()
        return
    suite = (Path(__file__).resolve().parents[1] / '~temp/tests' /
             datetime.now().strftime('bat-startup-%Y%m%d-%H%M%S-%f'))
    raise SystemExit(asyncio.run(verify(suite)))


if __name__ == '__main__':
    main()
