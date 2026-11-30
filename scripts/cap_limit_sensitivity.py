"""卫星单笔上限敏感性分析: 24万/32万/40万/48万 对收益与资金占用的影响。

用法: python scripts/cap_limit_sensitivity.py
一次性加载数据, 用绝对金额上限(换算成比例)跑回测, 并叠加真实现金约束。
"""
import sys, io, re
from contextlib import redirect_stdout
sys.path.insert(0, ".")
import backtest as bt

prices, pe_data, trade_dates = bt.load_all_data()
start, end = "20240506", "20260428"
actual_start = next((d for d in trade_dates if d >= start), None)


def parse(report):
    def g(pat):
        m = re.search(pat, report)
        return float(m.group(1)) if m else None
    return {
        "ann": g(r"年化收益率:\s*([+-]?[\d.]+)%"),
        "dd": g(r"最大回撤:\s*([\d.]+)%"),
        "trades": int(g(r"交易次数:\s*(\d+)") or 0),
    }


CAPS = [240000, 320000, 400000, 480000]  # 绝对金额上限
CASH = 1135446.19  # 真实可用现金(货币B余额)

print("=" * 92)
print("  卫星单笔上限敏感性分析 (TOTAL_CAPITAL=200万基数, 2024-05~2026-04)")
print("=" * 92)
print(f"  {'单笔上限':>10s} {'占比':>7s} {'年化':>9s} {'回撤':>8s} {'笔数':>6s} "
      f"{'3只需资金':>11s} {'真实现金够?':>12s}")
print("  " + "-" * 86)

rows = []
for cap in CAPS:
    ratio = cap / bt.TOTAL_CAPITAL
    bt.BT_SINGLE_MAX_RATIO = ratio
    bt.BT_MA20_RULES = True
    bt.BT_MOMENTUM_PERSIST = True
    bt.BT_ROTATION_BUFFER = True
    engine = bt.BacktestEngine(prices, pe_data, trade_dates, actual_start, end)
    with redirect_stdout(io.StringIO()):
        report = engine.run()
    m = parse(report)
    need = cap * 3  # 满配3只卫星需要的资金
    enough = "够" if need <= CASH else f"❌差¥{(need-CASH)/1e4:.1f}万"
    rows.append((cap, m, need))
    print(f"  {cap/1e4:>9.0f}万 {ratio:>6.0%} {m['ann']:>+8.2f}% {m['dd']:>7.2f}% "
          f"{m['trades']:>6d} {need/1e4:>10.0f}万 {enough:>12s}")

print("  " + "-" * 86)
print()
base = rows[0][1]
print("=" * 92)
print("  相对 24万上限 的变化")
print("=" * 92)
for cap, m, need in rows[1:]:
    print(f"  {cap/1e4:>3.0f}万上限: 年化 {base['ann']:+.2f}% → {m['ann']:+.2f}% "
          f"({m['ann']-base['ann']:+.2f}pp)  回撤 {base['dd']:.2f}% → {m['dd']:.2f}%  "
          f"满配3只需¥{need/1e4:.0f}万 (真实现金¥{CASH/1e4:.1f}万)")
print()
print("  注1: 若单笔上限≥40万, 卫星120万÷3只=40万, 上限不再构成约束 → 等同旧口径26.70%")
print(f"  注2: 真实可用现金仅¥{CASH/1e4:.1f}万, 40万×3=120万远超现金 → 实盘买不起3只满配")
print(f"  注3: 真实现金够买 40万×{int(CASH//400000)}只 或 24万×{int(CASH//240000)}只")
