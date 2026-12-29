"""用踩蘑菇国服公开数据构建图鉴的命令行入口。

用法：python tools/build_catalog.py --data cmg_data.json --zh cmg_zh.json --out assets/catalog.json
数据文件可在程序内通过“更新图鉴数据”自动下载。
"""

import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from wfatlas.cn_builder import build  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description="构建国服图鉴目录")
    parser.add_argument("--data", required=True, help="踩蘑菇 data.min.json 路径")
    parser.add_argument("--zh", required=True, help="踩蘑菇 zh.json 路径")
    parser.add_argument("--out", default=os.path.join(ROOT, "assets", "catalog.json"))
    args = parser.parse_args()
    info = build(args.data, args.zh, args.out)
    print(f"写入 {os.path.abspath(args.out)}")
    print(f"条目 {info['total']}，{info['size_mb']:.1f} MB，版本 {info['version']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
