"""
宽基"买入闸门" A/B 测算: AND(现行, PE低估且站上MA100) vs OR(改为或)

背景:
  strategy.check_core_etf_signals 现行: bullish 需 pe==buy AND ma=='up' 同时满足。
  用户拟改为 OR: 任一满足即买入。本脚本测算两种口径的历史表现差异。

数据口径 (重要):
  - 价格: 沪深300用指数000300.SH(2024-05起,连续干净); 中证500/上证50用ETF代码,
    并自动剔除 2026-01-23 的单位断裂(点位->ETF价格, -99.9%假跌)
  - PE百分位: index_valuation 按ETF代码存, 近5年滚动, <30% buy/>80% sell
  - MA100: 价格序列收盘 vs 100日均线
  - 收益: 用所选价格序列的日收益; 不含申赎费/滑点

用法:
  .venv/Scripts/python.exe scripts/core_gate_ab.py
"""
import sys
sys.path.insert(0, ".")

from datetime import datetime, timedelta
import requests
import config
from backtest import load_all_data

PE_BUY = config.PE_BUY_THRESHOLD
PE_SELL = config.PE_SELL_THRESHOLD
LOOKBACK_YEARS = config.PE_LOOKBACK_YEARS
MA_PERIOD = config.MA_PERIOD
MIN_HOLD = config.MIN_HOLD_DAYS

prices, pe_data, _ = load_all_data()

# 三只宽基都用干净的指数点位序列(2024-05起626条), 避免ETF价格的单位断裂
PRICE_CODE = {
    "510310.SH": "000300.SH",
    "510580.SH": "000905.SH",
    "510100.SH": "000016.SH",
}
# 数据库里只有000300.SH, 其余两只从Tushare补(仅内存使用, 不写库)
for ic in ["000905.SH", "000016.SH"]:
    if ic not in prices or len(prices[ic]) < 300:
        try:
            s = requests.Session()
            s.trust_env = False
            r = s.post("http://api.waditu.com", json={
                "api_name": "index_daily",
                "token": config.TUSHARE_TOKEN,
                "params": {"ts_code": ic, "start_date": "20240501", "end_date": "20261130"},
                "fields": "ts_code,trade_date,close,pct_chg",
            }, timeout=30).json()
            items = (r.get("data") or {}).get("items", [])
            seq = sorted(
                [{"date": it[1], "close": it[2], "pct_chg": it[3] if len(it) > 3 and it[3] else 0.0}
                 for it in items if it[2]],
                key=lambda x: x["date"],
            )
            if seq:
                prices[ic] = seq
                print(f"[Tushare] 补充 {ic} {len(seq)}条 ({seq[0]['date']}~{seq[-1]['date']})")
        except Exception as ex:
            print(f"[Tushare] {ic} 获取失败: {type(ex).__name__}: {ex}")


def clean_series(seq):
    """剔除单位断裂(相邻涨跌>20%), 保留最后一段连续数据"""
    cuts = [0]
    for i in range(1, len(seq)):
        p0, p1 = seq[i-1]["close"], seq[i]["close"]
        if p0 and (p1 / p0 - 1 > 0.2 or p1 / p0 - 1 < -0.2):
            cuts.append(i)
    start = cuts[-1]
    return seq[start:]


def pe_signal_at(ts_code, date):
    seq = pe_data.get(ts_code, [])
    valid = [p["pe_ttm"] for p in seq if p["date"] <= date and 0 < p["pe_ttm"] < 200]
    if len(valid) < 60:
        return None, None
    cutoff = (datetime.strptime(date, "%Y%m%d") - timedelta(days=LOOKBACK_YEARS * 365)).strftime("%Y%m%d")
    win = [p["pe_ttm"] for p in seq if cutoff <= p["date"] <= date and 0 < p["pe_ttm"] < 200]
    if len(win) < 60:
        return None, None
    cur = valid[-1]
    pct = sum(1 for v in win if v < cur) / len(win) * 100
    sig = "buy" if pct < PE_BUY else ("sell" if pct > PE_SELL else "hold")
    return sig, pct


def ma_signal_at(seq, i):
    if i + 1 < MA_PERIOD:
        return None
    window = seq[i - MA_PERIOD + 1:i + 1]
    ma = sum(p["close"] for p in window) / MA_PERIOD
    return "up" if seq[i]["close"] > ma else "down"


def simulate(seq, pe_code, gate):
    """gate: AND|OR|PE_ONLY|MA_ONLY|BUY_HOLD"""
    start = MA_PERIOD - 1
    eq, peak, max_dd = 1.0, 1.0, 0.0
    pos = 0.0
    last_buy_i = -10**9
    last_sell_i = -10**9
    buys = sells = 0
    days_in = 0
    daily = []
    trades = []

    for i in range(start, len(seq)):
        d = seq[i]["date"]
        if i > start:
            prev = seq[i-1]["close"]
            ret = seq[i]["close"] / prev - 1.0 if prev else 0.0
        else:
            ret = 0.0
        eq *= (1.0 + pos * ret)
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak)
        if pos > 0:
            days_in += 1

        pe_sig, pct = pe_signal_at(pe_code, d)
        ma_sig = ma_signal_at(seq, i)

        if gate == "BUY_HOLD":
            want_in = True
        elif gate == "AND":
            want_in = (pe_sig == "buy" and ma_sig == "up")
        elif gate == "OR":
            want_in = (pe_sig == "buy" or ma_sig == "up")
        elif gate == "OR_NO_SELL":
            # OR 但高估一票否决: 低估或站上MA100, 且未高估
            want_in = ((pe_sig == "buy" or ma_sig == "up") and pe_sig != "sell")
        elif gate == "PE_OR_MA_2OF":
            # 折中: 低估且站上MA100(AND) 或 极度低估(PE<20%)
            want_in = ((pe_sig == "buy" and ma_sig == "up") or
                       (pct is not None and pct < 20))
        elif gate == "PE_ONLY":
            want_in = (pe_sig == "buy")
        elif gate == "MA_ONLY":
            want_in = (ma_sig == "up")
        else:
            raise ValueError(gate)

        if want_in and pos == 0:
            pos = 1.0
            buys += 1
            last_buy_i = i
            trades.append((d, "BUY", seq[i]["close"], f"PE={pe_sig}({pct:.0f}%) MA={ma_sig}"))
        elif not want_in and pos > 0 and (i - last_buy_i) >= MIN_HOLD:
            pos = 0.0
            sells += 1
            last_sell_i = i
            trades.append((d, "SELL", seq[i]["close"], f"PE={pe_sig}({pct:.0f}%) MA={ma_sig}"))

        daily.append((d, eq))

    n = len(daily)
    years = n / 244.0
    ann = (eq ** (1.0 / years) - 1.0) * 100 if years > 0 and eq > 0 else 0.0
    return {
        "gate": gate, "ann": ann, "max_dd": max_dd * 100, "final": eq,
        "buys": buys, "sells": sells, "days_in": days_in, "n": n,
        "in_pct": days_in / n * 100 if n else 0,
        "start": daily[0][0] if daily else "-", "end": daily[-1][0] if daily else "-",
        "trades": trades, "daily": daily,
    }


def main():
    print("=" * 80)
    print("  宽基买入闸门 A/B 测算: AND(现行) vs OR(改后)")
    print("=" * 80)
    print(f"  PE低估<{PE_BUY}%  PE高估>{PE_SELL}%  MA{MA_PERIOD}  最短持有{MIN_HOLD}天")
    print("  净值: 单只宽基满仓择时(归一化=1), 不含申赎费")
    print()

    gates = ["AND", "OR", "OR_NO_SELL", "PE_OR_MA_2OF", "PE_ONLY", "MA_ONLY", "BUY_HOLD"]
    label = {
        "AND": "AND 现行(低估且站上MA100)",
        "OR": "OR  纯或(低估或站上MA100)",
        "OR_NO_SELL": "OR+高估否决(推荐候选)",
        "PE_OR_MA_2OF": "AND或极低估(<20%)",
        "PE_ONLY": "仅PE低估",
        "MA_ONLY": "仅站上MA100",
        "BUY_HOLD": "买入持有(基准)",
    }

    all_results = {}
    for etf in config.CORE_ETFS:
        ec = etf["code"]
        pcode = PRICE_CODE.get(ec, ec)
        raw = prices.get(pcode, [])
        seq = clean_series(raw)
        pe_code = ec  # 估值按ETF代码
        if len(seq) < MA_PERIOD + 30:
            print(f"[跳过] {etf['name']} 价格数据不足({len(seq)}条)")
            continue
        print(f"\n{'='*80}")
        print(f"  ● {etf['name']}  价格源={pcode}({len(seq)}条,{seq[0]['date']}~{seq[-1]['date']})  估值源={pe_code}")
        print(f"{'='*80}")
        print(f"  {'口径':<28s} {'年化':>8s} {'最大回撤':>9s} {'买入':>5s} {'卖出':>5s} {'在场占比':>9s}")
        print("  " + "-" * 72)
        res = {}
        for g in gates:
            r = simulate(seq, pe_code, g)
            res[g] = r
            print(f"  {label[g]:<28s} {r['ann']:>+7.2f}% {r['max_dd']:>8.2f}% "
                  f"{r['buys']:>5d} {r['sells']:>5d} {r['in_pct']:>8.1f}%")
        all_results[etf["name"]] = res
        print(f"  区间: {res['AND']['start']} ~ {res['AND']['end']}")
        # OR 口径的交易明细
        print("  OR 交易明细:")
        for t in res["OR"]["trades"][:12]:
            print(f"    {t[0]} {t[1]:<4s} 价{t[2]:.4f}  {t[3]}")

    print(f"\n{'='*80}")
    print("  宽基底仓组合 (按目标权重 17/13/10 加权) — 各口径整体表现")
    print("=" * 80)
    # 用各口径每日净值按权重合成组合净值
    weights = {e["name"]: e["target_weight"] / config.CORE_RATIO for e in config.CORE_ETFS}
    for g in gates:
        if g == "BUY_HOLD":
            continue
        port_vals = []
        names = [n for n in all_results if n in weights]
        n_days = len(all_results[names[0]][g]["daily"])
        for di in range(n_days):
            v = sum(weights[n] * all_results[n][g]["daily"][di][1] for n in names)
            port_vals.append(v)
        peak = port_vals[0]
        max_dd = 0.0
        for v in port_vals:
            peak = max(peak, v)
            max_dd = max(max_dd, (peak - v) / peak)
        years = n_days / 244.0
        ann = (port_vals[-1] ** (1.0 / years) - 1.0) * 100 if years > 0 else 0.0
        n_buys = sum(all_results[n][g]["buys"] for n in names)
        in_pct = sum(weights[n] * all_results[n][g]["in_pct"] for n in names)
        print(f"  {label[g]:<28s} 年化 {ann:>+7.2f}%  回撤 {max_dd*100:>6.2f}%  "
              f"总买入 {n_buys:>3d}次  加权在场 {in_pct:>5.1f}%")

    print(f"\n{'='*80}")
    print("  OR 相对 AND 的变化")
    print("=" * 80)
    for name, res in all_results.items():
        a, o = res["AND"], res["OR"]
        print(f"  {name:<12s} 年化 {a['ann']:+.2f}% → {o['ann']:+.2f}% ({o['ann']-a['ann']:+.2f}pp)  "
              f"回撤 {a['max_dd']:.1f}% → {o['max_dd']:.1f}%  买入 {a['buys']} → {o['buys']}")


if __name__ == "__main__":
    main()
