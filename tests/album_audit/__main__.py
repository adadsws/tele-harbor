"""独立命令入口；只输出检查报告，不接入 download.bat。"""
import argparse
from pathlib import Path
from .run import audit

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--root',type=Path,required=True)
parser.add_argument('--max-files',type=int,default=0,help='小样本媒体数，0为全部；有界结果不能算全量')
parser.add_argument('--run',action='store_true')
args=parser.parse_args()
if args.max_files<0:parser.error('样本数量不得为负数')
if args.run:audit(args.root,args.max_files)
else:parser.print_help()
