"""使用现有登录和隔离业务目录，通过未打 hook 的真实 BAT 下载已确认的最新相册。"""
import argparse
import json
from datetime import datetime
from pathlib import Path

from telegg.local_config import CONFIG_FILE, load_paths
from telegg.scan_record import ScanRecord
from telegg.verification_manifest import read_snapshot
from live_test_policy import assert_live_test_allowed
from check_all_modes_evidence import check_journal
from matrix_harness.execution import run_bat
from matrix_harness.isolation import configure, prepare_runtime, sha, write_json


def stamp(path):
    value = path.stat() if path.exists() else None
    return None if value is None else (value.st_size, value.st_mtime_ns, value.st_ino)


def execute(args):
    project = Path(__file__).resolve().parents[1]
    paths = load_paths()
    sample = next(row for row in json.loads(args.sample.read_text(encoding='utf-8'))
                  if row['index'] == args.group_index)
    first = sample['rows'][0]
    selected = ([r for r in sample['rows'] if r['album'] == first['album']]
                if first['album'] else [first])
    expected = {str((1 << 32) + row['id']): row['size'] for row in selected}
    for mid in expected:
        assert_live_test_allowed(sample['peer'], mid)
    suite = project / '~temp/tests' / datetime.now().strftime('bat-download-%Y%m%d-%H%M%S-%f')
    for key in ('output', 'staging', 'partials', 'scan_records', 'chrome_profile'):
        if suite.is_relative_to(paths[key]) or paths[key].is_relative_to(suite):
            raise ValueError('隔离测试目录与源数据重叠')
    original_record = paths['scan_records'] / f'{sample["peer"]}.jsonl'
    before = (sha(CONFIG_FILE), stamp(original_record))
    suite.mkdir(parents=True)
    runtime, _ = prepare_runtime(project, suite, suite / 'empty-profile')
    work = suite / 'work'
    configure(runtime, work, paths['chrome_profile'], sample['peer'])
    write_json(suite / 'code-sha256.json', {str(p.relative_to(project)): sha(p)
               for p in [project / 'download.bat', *(project / 'src').rglob('*.py')]})
    print(json.dumps({'suite': str(suite), 'expected_files': len(expected),
                      'expected_bytes': sum(expected.values())}), flush=True)
    result = run_bat(runtime, suite / 'console.log', sample['peer'], 'fast',
                     set(expected), timeout=args.timeout, limit=1)
    console = result.pop('_console')
    record = ScanRecord(work / 'scans' / f'{sample["peer"]}.jsonl')
    checks = []
    for mid, expected_size in expected.items():
        item = record.results.get(mid, {})
        path = Path(item.get('detail', ''))
        journal = work / 'partials' / sample['peer'] / f'{mid}.jsonl'
        snapshot = read_snapshot(journal.with_suffix('.verified.jsonl'))
        exists = path.is_file()
        digest = sha(path) if exists else None
        checks.append({'downloaded': item.get('status') == 'downloaded',
                       'size_matches': exists and path.stat().st_size == expected_size,
                       'chunks_verified': exists and journal.is_file() and check_journal(path, journal, mid),
                       'sha256_matches': bool(snapshot and digest == snapshot['sha256'])})
    result.update(files=checks, network_download_started='[下载] 新资源已开始' in console,
                  original_config_and_scan_unchanged=before == (sha(CONFIG_FILE), stamp(original_record)),
                  expected_files=len(expected), expected_bytes=sum(expected.values()))
    result['passed'] = (result['exit'] == 0 and result['stop'] is None
                        and result['network_download_started']
                        and result['original_config_and_scan_unchanged']
                        and all(all(row.values()) for row in checks))
    write_json(suite / 'result.json', result)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if result['passed'] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--sample', type=Path, required=True)
    parser.add_argument('--group-index', type=int, default=3)
    parser.add_argument('--timeout', type=int, default=600)
    args = parser.parse_args()
    if not args.run:
        parser.print_help()
        return
    raise SystemExit(execute(args))


if __name__ == '__main__':
    main()
