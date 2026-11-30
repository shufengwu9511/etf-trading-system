"""整体策略回测 A/B 跑批: 一次加载数据, 多口径对比。

用法: python scripts/backtest_suite.py
每个变体通过改 backtest 模块级开关实现, 不落库、不改源码。
"""
import sys, os, re, io
from contextlib import redirect_stdout
sys.path.insert(0, ".")

import backtest as bt

# 一次性加载数据
prices, pe_data, trade_dates = bt.load_all_data()
start, end = "20240506", "20260428"
actual_start = next((d for d in trade_dates if d >= start), None)

# 基准
bm = bt.benchmark_buy_hold(prices, trade_dates, actual_start, end)


def parse_metrics(report):
    def g(pat):
        m = re.search(pat, report)
        return float(m.group(1)) if m else None
    return {
        "ann": g(r"年化收益率:\s*([+-]?[\d.]+)%"),
        "total": g(r"总收益率:\s*([+-]?[\d.]+)%"),
        "dd": g(r"最大回撤:\s*([\d.]+)%"),
        "trades": int(g(r"交易次数:\s*(\d+)") or 0),
        "win": g(r"卖出胜率:\s*([\d.]+)%"),
        "pl": g(r"盈亏比:\s*([\d.]+)"),
    }


# (名称, 开关字典) —— 以"12%单笔上限"(真实可执行口径)为新基线
CAP12 = {"BT_SINGLE_MAX_RATIO": 0.12}
VARIANTS = [
    ("① 回测旧口径(40万满配)", {}),
    ("② 实盘基线(12%上限)", dict(CAP12)),
    ("③ 12%+关MA20防守", dict(CAP12, BT_MA20_RULES=False)),
    ("④ 12%+关持续性过滤", dict(CAP12, BT_MOMENTUM_PERSIST=False)),
    ("⑤ 12%+关Top5缓冲", dict(CAP12, BT_ROTATION_BUFFER=False)),
    ("⑥ 10%上限(更保守)", {"BT_SINGLE_MAX_RATIO": 0.10}),
    ("⑦ 15%上限(更激进)", {"BT_SINGLE_MAX_RATIO": 0.15}),
]

DEFAULTS = {
    "BT_SINGLE_MAX_RATIO": None,
    "BT_MA20_RULES": True,
    "BT_MOMENTUM_PERSIST": True,
    "BT_ROTATION_BUFFER": True,
}

print("=" * 88)
print("  整体策略回测 A/B 对比 (2024-05-06 ~ 2026-04-28, 482交易日)")
print("=" * 88)
print(f"  基准沪深300买入持有: 年化{bm['annual_return']:+.2f}% 回撤{bm['max_drawdown']:.2f}%")
print()
print(f"  {'口径':<26s} {'年化':>8s} {'总收益':>9s} {'回撤':>8s} {'笔数':>6s} {'胜率':>7s} {'盈亏比':>7s}")
print("  " + "-" * 82)

results = {}
for name, switches in VARIANTS:
    # 重置默认
    for k, v in DEFAULTS.items():
        setattr(bt, k, v)
    # 应用变体
    for k, v in switches.items():
        setattr(bt, k, v)
    engine = bt.BacktestEngine(prices, pe_data, trade_dates, actual_start, end)
    with redirect_stdout(io.StringIO()):
        report = engine.run()
    m = parse_metrics(report)
    results[name] = m
    print(f"  {name:<26s} {m['ann']:>+7.2f}% {m['total']:>+8.2f}% {m['dd']:>7.2f}% "
          f"{m['trades']:>6d} {m['win']:>6.1f}% {m['pl']:>7.2f}")

print("  " + "-" * 82)
print()
print("=" * 88)
print("  各改动贡献 (相对当前基线)")
print("=" * 88)
base = results["② 实盘基线(12%上限)"]
for name, m in results.items():
    if name in ("② 实盘基线(12%上限)", "① 回测旧口径(40万满配)"):
        continue
    print(f"  {name:<26s} 年化 {base['ann']:+.2f}% → {m['ann']:+.2f}% ({m['ann']-base['ann']:+.2f}pp)  "
          f"回撤 {base['dd']:.2f}% → {m['dd']:.2f}%  笔数 {base['trades']} → {m['trades']}")
print()
print("  注: 回测未计入常规赎回费(实盘C/E类≥7天0, A类老仓0.5%), 实盘年化天然略低。")
print("  注: 回测宽基仅建仓日买入、不做PE/MA100择时; 宽基闸门A/B见 scripts/core_gate_ab.py。")
