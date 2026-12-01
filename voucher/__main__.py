"""命令行入口: python3 -m voucher <资料包> <命令> [订单]。"""

import argparse
import json
import sys

from .ledger import Ledger
from . import views


def main(argv=None):
    parser = argparse.ArgumentParser(prog="voucher", description="券规则、套餐与结算追查工具")
    parser.add_argument("package", help="资料包路径")
    parser.add_argument(
        "command",
        choices=["rules", "offers", "orders", "settle", "teller", "trace"],
        help="rules 规则结构 / offers 套餐与承诺 / orders 订单列表 / "
        "settle 结算认定 / teller 柜员权益 / trace 差额追索",
    )
    parser.add_argument("order", nargs="?", help="订单编号(如 P1)")
    args = parser.parse_args(argv)

    ledger = Ledger.from_package(args.package)
    if args.command == "rules":
        result = views.rules_view(ledger)
    elif args.command == "offers":
        result = views.offers_view(ledger)
    elif args.command == "orders":
        result = views.orders_view(ledger)
    else:
        if not args.order:
            parser.error(f"{args.command} 需要订单编号")
        try:
            settlement = ledger.settle(args.order)
        except KeyError as exc:
            parser.error(str(exc))
        if args.command == "settle":
            result = views.settle_view(settlement)
        elif args.command == "teller":
            result = views.teller_view(settlement)
        else:
            result = views.trace_view(ledger, settlement)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    sys.exit(main())
