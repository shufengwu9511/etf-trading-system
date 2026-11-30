#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
全池联接基金份额费率扫描 — 找出每只ETF是否存在更优的低费率份额。

背景: 2026-11-12 已做首轮核查并建立 redeem_fee.py。本脚本复扫当前池子,
对每只基金从全市场基金名称里枚举所有份额类别(A/C/E/Y/I/H...), 逐只抓
赎回费率 + 销售服务费, 输出「≥7天免赎回费 且 销售服务费最低」的最优份额,
与当前 fund_code 对比, 给出可替换建议。

注意:
  - fund_fee_em 必须串行抓 (多线程有 KeyError 竞态)
  - 只做扫描输出, 不改 config.py / redeem_fee.py / 数据库
"""
import sys, os, io, json, re, time
from datetime import datetime

if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

import requests
import akshare as ak
import config

# 份额后缀识别: 名称结尾的 A/C/E/Y/I/H/F 等单字母或 "A类" 之类
SUFFIX_RE = re.compile(r"(?:[A-Za-z](?:类)?)$")


def norm_name(name):
    """去掉份额后缀, 得到主干名, 用于聚合同一基金的不同份额。"""
    s = name.strip()
    # 反复去掉结尾的份额字母(可能连续如 "联接AC" 少见, 通常单个)
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"[（(]?[A-Za-z][)）]?$", "", s).strip()
        s = re.sub(r"(A类|C类|E类|Y类|I类|H类)$", "", s).strip()
    return s


def df_rows(df):
    """DataFrame → list of (col0, col1) 文本对。"""
    out = []
    if df is None or len(df) == 0:
        return out
    cols = list(df.columns)
    for _, r in df.iterrows():
        out.append((str(r[cols[0]]), str(r[cols[-1]])))
    return out


def fee_ge_7(rate_rows):
    """
    ≥7天且持有较短区间(如7~29/7~364天)的赎回费率, 返回 float 百分比。
    取「下界<=7 且上界>7」那一档; 若无上界(≥7天全免)也接受。
    """
    best = None
    for term, rate in rate_rows:
        m = re.search(r"大于等于\s*(\d+)\s*天", term)
        if not m:
            continue
        lo = int(m.group(1))
        if lo > 7:
            continue
        hi_m = re.search(r"(?:小于|小于等于)\s*(\d+)\s*天", term)
        hi = int(hi_m.group(1)) if hi_m else 10**9
        if hi <= 7:
            continue
        r = re.findall(r"[\d.]+", rate)
        if r:
            val = float(r[0])
            if best is None or hi < best[0]:
                best = (hi, val)
    return best[1] if best else None


def sales_fee(code):
    """天天基金 F10 费率页里的销售服务费率(年)。fund_fee_em 抓不到这个字段。"""
    try:
        url = f"http://fundf10.eastmoney.com/jjfl_{code}.html"
        r = requests.get(url, timeout=15, headers={
            "User-Agent": "Mozilla/5.0", "Referer": "http://fund.eastmoney.com/"})
        r.encoding = "utf-8"
        txt = r.text
        idx = txt.find("销售服务费率")
        if idx >= 0:
            seg = re.sub(r"<[^>]+>", " ", txt[idx:idx + 200])
            nums = re.findall(r"([\d.]+)%", seg)
            if nums:
                return float(nums[0])
    except Exception:
        pass
    return 0.0


def main():
    print("=" * 74)
    print("  全池联接基金份额费率扫描 — 寻找更优低费率替代")
    print("  运行时间:", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    print("=" * 74)

    # 当前池子
    pool = []
    for group in ("CORE_ETFS", "SATELLITE_ETFS"):
        for e in getattr(config, group, []):
            pool.append({"name": e["name"], "fund_code": str(e["fund_code"]), "cat": group})
    overrides = getattr(config, "BUY_FUND_CODE_OVERRIDES", {})
    print(f"\n  当前池子 {len(pool)} 只, 已有替代映射 {overrides}")

    # 全市场基金名称
    print("\n[1/3] 拉取全市场基金名称...")
    df = ak.fund_name_em()
    df = df[df["基金类型"].astype(str).str.contains("指数", na=False)]  # 只要指数型
    name_to_codes = {}
    for _, r in df.iterrows():
        nm = norm_name(str(r["基金简称"]))
        name_to_codes.setdefault(nm, []).append((str(r["基金代码"]), str(r["基金简称"])))
    print(f"      指数型基金 {len(df)} 只, 归一主干名 {len(name_to_codes)} 个")

    # 逐只: 找同主干的所有份额
    print("\n[2/3] 枚举每只基金的同类份额并串行抓费率...")
    results = []
    for i, item in enumerate(pool, 1):
        # 当前 fund_code 的主干名
        cur_full = None
        for nm, codes in name_to_codes.items():
            if any(c == item["fund_code"] for c, _ in codes):
                cur_full = nm
                break
        if not cur_full:
            # 用池子名字主干匹配
            cur_full = norm_name(item["name"])
        cands = name_to_codes.get(cur_full, [])
        # 确保当前代码在候选里
        if not any(c == item["fund_code"] for c, _ in cands):
            for nm, codes in name_to_codes.items():
                hit = [(c, f) for c, f in codes if c == item["fund_code"]]
                if hit:
                    cands = cands + hit
                    break
        print(f"\n  [{i}/{len(pool)}] {item['name']} 当前={item['fund_code']} 主干='{cur_full}' 候选份额 {len(cands)} 个")

        shares = []
        for code, full in cands:
            try:
                fee_df = ak.fund_fee_em(symbol=code, indicator="赎回费率")
                rate_rows = df_rows(fee_df)
                sfee = sales_fee(code)
                ge7 = fee_ge_7(rate_rows)
                shares.append({"code": code, "name": full, "ge7": ge7,
                               "sales_fee": sfee, "tiers": rate_rows})
                time.sleep(0.05)
            except Exception as ex:
                shares.append({"code": code, "name": full, "error": f"{type(ex).__name__}: {ex}"})
        results.append({**item, "canonical": cur_full, "shares": shares})

    # 输出
    print("\n" + "=" * 90)
    print("  [3/3] 扫描结果 — 每只基金份额对比 (≥7~29天赎回费 / 销售服务费 / 持有1年总成本)")
    print("=" * 90)
    print("  ⚠️ 总成本为粗略值: A类用「7~29天」那档赎回费, 但 L_180 类满180天/满730天后赎回费归零,")
    print("     长线持有实际更低; C/Y/E 销售服务费按年计提会持续累加。务必按真实持有期判断, 见报告。")
    print("  ⚠️ Y类(名称末位Y)为个人养老金账户专属, 普通账户不可购买, 仅列出供参考。")
    for item in results:
        print(f"\n  ● {item['name']} (当前买入码 {item['fund_code']}, {item['cat']})")
        ok = [s for s in item["shares"] if s.get("ge7") is not None]
        if not ok:
            print("      (未抓到费率数据)")
            continue
        # 持有1年总成本排序
        for s in ok:
            s["cost_1y"] = s["ge7"] + s["sales_fee"] * 1
            s["cost_2y"] = s["ge7"] + s["sales_fee"] * 2
        ok.sort(key=lambda s: (s["cost_1y"], s["ge7"]))
        for s in ok:
            mark = " ★当前" if s["code"] == item["fund_code"] else ""
            ovr = " ←替代中" if overrides.get(item["fund_code"]) == s["code"] else ""
            print(f"      {s['code']} {s['name']:<30s} 赎回费{s['ge7']:>5.2f}% "
                  f"销售服务{s['sales_fee']:.2f}%/年 1年{s['cost_1y']:.2f}% 2年{s['cost_2y']:.2f}%{mark}{ovr}")

    out = os.path.join(BASE_DIR, "data", "fee_alternatives_scan.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"scan_time": datetime.now().isoformat(), "results": results},
                  f, ensure_ascii=False, indent=1, default=str)
    print(f"\n  明细已保存: {out}")


if __name__ == "__main__":
    main()
