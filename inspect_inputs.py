"""读取资料交换包和原文索引。"""

import argparse
import json
from pathlib import Path


def read_records(path):
    """读取未经转写处理的包，保留原始文本和信封字段。"""
    return json.loads(path.read_text(encoding="utf-8"))["records"]


def main():
    """输出资料索引，或展开一个原始资料条目。"""
    parser = argparse.ArgumentParser(description="查看来件资料")
    parser.add_argument("package", type=Path, help="资料包路径")
    parser.add_argument("--record", help="资料编号")
    args = parser.parse_args()

    records = read_records(args.package)
    if args.record:
        match = next((record for record in records if record["id"] == args.record), None)
        if match is None:
            parser.error("包内没有该资料编号")
        result = match
    else:
        result = [
            {field: record[field] for field in ("id", "kind", "namespace", "title")}
            for record in records
        ]
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
