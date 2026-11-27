"""只读汇总原件日期和已验证恢复结果，逐次生成本机 CSV，不改下载状态。"""
import argparse
import csv
import json
from collections import Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path

from matrix_harness.isolation import write_json


def generate(checked):
    originals = json.loads(checked.read_text(encoding='utf-8'))
    latest = {}
    for file in sorted(checked.parent.glob('restore-*/results.json')):
        try:
            rows = json.loads(file.read_text(encoding='utf-8'))
        except json.JSONDecodeError:
            continue  # 写入中的快照不冒称已完成，下次读取仍可恢复。
        for row in rows:
            latest[(row['peer'], row['mid'])] = row
    report = checked.parent / 'reports' / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    report.mkdir(parents=True)
    output = []
    for row in originals:
        result = latest.get((row['peer'], row['mid']))
        if row['excluded']:
            state = '旧专项已停止，本轮仅核对元数据'
        elif row.get('origin'):
            state = '另一次隔离试跑发现，本地已有完整副本；失败偏移本轮可读'
        elif result:
            state = {'restored':'本轮完整恢复并通过独立校验',
                     'still_500':'本轮仍失败：500 UNKNOWN，保留后续实测资格',
                     'unconfirmed':'本轮尚未恢复，原因另列'}[result['outcome']]
        else:
            state = '本轮复查原失败偏移可读，等待或正在完整续传'
        edited=row['server'].get('edit_date',0)
        output.append(dict(group=row['group'], peer=row['peer'],
                           original_mid=int(row['mid']) % (1 << 32), mid=row['mid'],
                           url=f'https://web.telegram.org/k/#{row["peer"]}?message={int(row["mid"]) % (1 << 32)}',
                           published=row['server_published_shanghai'],
                           edited=datetime.fromtimestamp(edited,timezone(timedelta(hours=8))).isoformat()
                           if edited else '',
                           size=row['size'], status=state,
                           error_type=result.get('error_type','') if result else '',
                           independent_chunks_verified=result.get('independent_chunks_verified',False)
                           if result else False))
    with (report/'发布日期与恢复状态.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.writer(stream)
        writer.writerow(['群组序号','群ID','原消息号','内部消息号','原消息链接',
                         '服务器发布日期（上海时间）','服务器编辑时间（上海时间）',
                         '完整大小（字节）','本轮状态','错误类型','独立分片核验通过'])
        for row in output:
            writer.writerow(row.values())
    targets=[r for r in originals if not r['excluded'] and not r.get('origin')]
    outcomes=Counter(latest.get((r['peer'],r['mid']),{}).get('outcome','pending') for r in targets)
    summary={'formal_targets':len(targets),'outcomes':dict(outcomes),
             'all_attempted':outcomes.get('pending',0)==0,
             'date_counts':dict(Counter(r['published'][:10] for r in output)),
             'report':str(report/'发布日期与恢复状态.csv')}
    write_json(report/'summary.json',summary)
    print(json.dumps(summary,ensure_ascii=False),flush=True)
    return summary


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--checked',type=Path,required=True)
    generate(parser.parse_args().checked)
