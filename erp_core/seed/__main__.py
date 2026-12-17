"""生成一份模拟数据集：python -m erp_core.seed --seed 42 --out data/dev"""

import argparse

from .dataset import generate, write


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--out", required=True, help="输出目录，已有的数据库会被重建")
    args = parser.parse_args()

    tables, truth = generate(args.seed)
    write(tables, truth, args.out)
    print(f"{args.out}：{len(tables['expense_report'])} 张报销单，{len(tables['expense_item'])} 条费用，{len(truth)} 条标注")


if __name__ == "__main__":
    main()
