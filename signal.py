# -*- coding: utf-8 -*-
"""创50 ÷ 红利低波 轮动策略 v2.2 · 每日手动操作提醒（零第三方依赖）。

只做三件事：抓官方日线 -> 从全历史重算状态机 -> 发「明日操作指令」邮件并存档。
不下单、不自动交易；所有买卖由人手动执行。

环境变量（GitHub Actions 里放 Secrets）：
  SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, MAIL_TO
本地直接 `python signal.py` 可无邮件运行（只打印并写 reports/）。
"""
import csv
import json
import os
import smtplib
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

BASE = Path(__file__).resolve().parent
CFG = json.loads((BASE / "config.json").read_text(encoding="utf-8"))
PRICES = BASE / "data" / "prices.csv"
REPORTS = BASE / "reports"
REPORTS.mkdir(exist_ok=True)
UA = {"User-Agent": "Mozilla/5.0 (compatible; daily-signal-bot/1.0)"}

EM_URL = ("https://push2his.eastmoney.com/api/qt/stock/kline/get"
          "?secid=0.{code}&fields1=f1,f2,f3&fields2=f51,f53"
          "&klt=101&fqt=0&beg={beg}&end=20500101")
CSI_URL = ("https://www.csindex.com.cn/csindex-home/perf/index-perf"
           "?indexCode={code}&startDate={beg}&endDate={end}")
CNI_URL = ("https://www.cnindex.com.cn/market/market/getIndexDailyDataWithDataFormat"
           "?indexCode=CN2673&startDate={beg}&endDate={end}&frequency=day")


def http_json(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def today_bj():
    return datetime.now(timezone(timedelta(hours=8))).date()


def fetch_day(day_str):
    """取指定自然日(YYYYMMDD)价格与全收益共四条指数的收盘价。"""
    beg = (datetime.strptime(day_str, "%Y%m%d") - timedelta(days=12)).strftime("%Y%m%d")
    em = http_json(EM_URL.format(code=CFG["growth_index"], beg=beg))
    pg = {}
    for line in em["data"]["klines"]:
        d, c = line.split(",")
        pg[d.replace("-", "")] = float(c)
    csi = http_json(CSI_URL.format(code=CFG["div_index"], beg=beg, end=day_str))
    pd = {r["tradeDate"]: float(r["close"]) for r in csi.get("data", [])}
    csi_tr = http_json(CSI_URL.format(code="H20269", beg=beg, end=day_str))
    qtr = {r["tradeDate"]: float(r["close"]) for r in csi_tr.get("data", [])}
    # CNI_URL 的日期格式带横杠
    cni = http_json(CNI_URL.format(
        beg=(datetime.strptime(day_str, "%Y%m%d") - timedelta(days=12)).strftime("%Y-%m-%d"),
        end=datetime.strptime(day_str, "%Y%m%d").strftime("%Y-%m-%d")))
    ptr = {r[0].replace("-", ""): float(r[5]) for r in cni.get("data", {}).get("data", [])}
    return pg, pd, ptr, qtr


def load_prices():
    rows = {}
    with open(PRICES, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            rows[r["date"]] = (float(r["close_growth"]), float(r["close_div"]))
    return rows


def append_daily(rows):
    """等待今日收盘数据发布并追加；非交易日或数据未发布返回 (rows, status)。"""
    day = today_bj()
    day_str = day.strftime("%Y%m%d")
    if day.weekday() >= 5:
        return rows, "非交易日（周末），不发送"
    last = max(rows)
    if day_str <= last:
        return rows, "今日数据已入库或尚未到新交易日"
    retries = int(CFG["fetch_retries"])
    interval = int(CFG["fetch_interval_sec"])
    pg = pd = ptr = qtr = {}
    for k in range(retries):
        try:
            pg, pd, ptr, qtr = fetch_day(day_str)
            if all(day_str in x for x in (pg, pd, ptr, qtr)):
                break
        except Exception as e:
            print("第 %d 次抓取失败: %s" % (k + 1, e), flush=True)
        if k < retries - 1:
            time.sleep(interval)
    if not all(day_str in x for x in (pg, pd, ptr, qtr)):
        return rows, "ALERT: 截至 %s 官方指数未发布今日收盘（399673=%s, H30269=%s, CN2673=%s, H20269=%s），请手动核对，本日不发操作指令" % (
            datetime.now(timezone(timedelta(hours=8))).strftime("%H:%M"),
            pg.get(day_str), pd.get(day_str), ptr.get(day_str), qtr.get(day_str))
    # 数据 sanity check：防口径跳变
    prev_g, prev_d = rows[last]
    dg = pg[day_str] / prev_g - 1
    dd = pd[day_str] / prev_d - 1
    if abs(dg) > CFG["close_jump_alert"] or abs(dd) > CFG["close_jump_alert"]:
        return rows, "ALERT: 单日涨跌幅异常（创50 %+.2f%%, 红利 %+.2f%%），疑似数据源变更，暂停执行并人工核对" % (
            dg * 100, dd * 100)
    rows[day_str] = (pg[day_str], pd[day_str])
    with open(PRICES, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["date", "close_growth", "close_div"])
        for d in sorted(rows):
            w.writerow([d, rows[d][0], rows[d][1]])
    tr_path = BASE / "data" / "tr_prices.csv"
    tr_rows = load_tr_prices()
    tr_rows[day_str] = (ptr[day_str], qtr[day_str])
    with open(tr_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["date", "close_growth_tr", "close_div_tr"])
        for d in sorted(tr_rows):
            w.writerow([d, tr_rows[d][0], tr_rows[d][1]])
    return rows, "OK"


def load_tr_prices():
    out = {}
    path = BASE / "data" / "tr_prices.csv"
    if path.exists():
        with open(path, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                out[r["date"]] = (float(r["close_growth_tr"]), float(r["close_div_tr"]))
    return out


def ma_of(arr, w):
    out = [None] * len(arr)
    s = 0.0
    for i, v in enumerate(arr):
        s += v
        if i >= w:
            s -= arr[i - w]
        if i >= w - 1:
            out[i] = s / w
    return out


def replay(rows):
    """从全历史重算 v2 状态机（exec_lag=1，与 code/macro_lib.py 一致），返回截至最新一日的完整状态。"""
    dates = sorted(rows)
    P = [rows[d][0] for d in dates]
    Q = [rows[d][1] for d in dates]
    R = [p / q for p, q in zip(P, Q)]
    N = len(dates)
    maP = ma_of(P, CFG["ma_len"])

    e, stop, t1, t2, t3 = CFG["p_entry"], CFG["p_stop"], CFG["p_tp1"], CFG["p_tp2"], CFG["p_tp3"]
    pc, pca, confirm = CFG["p_clear"], CFG["p_clear_all"], CFG["confirm"]
    win, pause_frac, def_days = CFG["dca_win"], CFG["pause_frac"], CFG["def_scale_in"]
    unit = CFG["capital"] / win

    state = "WAIT"
    used = 0.0
    tp = 0
    stopped = False
    plan_days = 0
    cl = cs = c1 = c2 = c3 = cc = cca = 0
    pend = []
    last_executed = []

    for i in range(N):
        s = R[i]
        skip_dca = False
        # 1) 执行前一日排队的信号
        for act, _ in pend:
            if act == "START":
                plan_days = 0
                used = 1.0
                state = "DCA"
                tp = 0
                stopped = False
                skip_dca = True
                last_executed.append(act)
            elif act == "STOP":
                state = "HOLD"
                stopped = True
                last_executed.append(act)
            elif act == "RESUME":
                state = "DCA"
                stopped = False
                last_executed.append(act)
            elif act in ("TP1", "TP2", "TP3"):
                tp = max(tp, int(act[2]))
                state = "HOLD"
                stopped = True
                last_executed.append(act)
            elif act == "CLEAR":
                plan_days = def_days
                state = "WAIT"
                tp = 0
                stopped = False
                used = 0.0
                last_executed.append(act)
        pend = []

        # 2) 连续满足天数计数器
        cl = cl + 1 if s < e else 0
        cs = cs + 1 if s > stop else 0
        c1 = c1 + 1 if s > t1 else 0
        c2 = c2 + 1 if s > t2 else 0
        c3 = c3 + 1 if s > t3 else 0
        cc = cc + 1 if s < pc else 0
        cca = cca + 1 if s < pca else 0

        # 3) 生成当日收盘信号 -> 次日执行
        actions = []
        if state == "WAIT" and cl >= confirm:
            actions.append(("START", s)); cl = 0
        elif state == "DCA" and cs >= confirm:
            actions.append(("STOP", s)); cs = 0
        elif state == "HOLD" and stopped and tp == 0 and cl >= confirm and used < win:
            actions.append(("RESUME", s)); cl = 0
        tp_now = tp
        if state in ("DCA", "HOLD") and tp_now < 3:
            fired = False
            for cond, nxt, lab in [(c1 >= confirm, 1, "TP1"), (c2 >= confirm, 2, "TP2"), (c3 >= confirm, 3, "TP3")]:
                if cond and tp_now < nxt:
                    actions.append((lab, s)); tp_now = nxt; fired = True
            if fired:
                tp = tp_now; state = "HOLD"; stopped = True; c1 = c2 = c3 = 0
        clear_hit = (cca >= confirm) if (tp >= 3 and pca is not None) else (cc >= confirm)
        if tp >= 1 and clear_hit:
            actions = [a for a in actions if not a[0].startswith("TP")]
            actions.append(("CLEAR", s))
        if actions:
            pend = actions

        # 4) 当日普通定投（次日成交模式）
        if state == "DCA" and not pend and not skip_dca and used < win and s <= stop and plan_days == 0:
            frac = pause_frac if (maP[i] is not None and P[i] < maP[i]) else 1.0
            if frac > 0:
                used += frac
        if state == "DCA" and used >= win:
            state = "HOLD"; stopped = True
        # 5) 防御腿分批建仓
        if plan_days > 0:
            plan_days -= 1

    return dict(date=dates[-1], R=s, P=P[-1], Q=Q[-1], ma200=maP[-1],
                state=state, used=used, tp=tp, plan_days=plan_days,
                pend=[a for a, _ in pend], last_executed=last_executed,
                R_hist=R, counters=dict(买入确认=cl, 停投确认=cs, 止盈1=c1, 止盈2=c2, 止盈3=c3, 清仓确认=cc))


def load_position():
    """读取用户可配置的初始/持仓数据（docs/position.json），缺省回退到 config.json。"""
    pos = dict(capital=CFG["capital"], dca_win=CFG["dca_win"],
               unit_amount=CFG["unit_amount"], half_unit_amount=CFG["half_unit_amount"],
               state=None, used=None, tp=None, plan_days=None, as_of=None)
    pfile = BASE / "docs" / "position.json"
    if pfile.exists():
        try:
            d = json.loads(pfile.read_text(encoding="utf-8"))
            pos.update({k: d[k] for k in pos if k in d and d[k] is not None})
        except Exception as e:
            print("position.json 解析失败，使用默认配置: %s" % e)
    return pos


def instruction(st, pos=None):
    """把状态翻译成明天的手动操作清单；金额与已投份数以用户配置为准。"""
    pos = pos or load_position()
    lines = []
    pend = st["pend"]
    unit = pos["unit_amount"]
    half = pos["half_unit_amount"]
    used = pos["used"] if pos["used"] is not None else st["used"]
    win = pos["dca_win"]
    g, d, cash = CFG["growth_etf"], CFG["div_etf"], CFG["cash_fund"]
    if "START" in pend:
        lines.append("1) 卖出全部 %s（一次卖光，最多 3 日）" % d)
        lines.append("2) 资金先放 %s" % cash)
        lines.append("3) 当天买入 1 份 = %.0f 元 %s（第 1/500 份）" % (unit, g))
    elif "CLEAR" in pend:
        lines.append("1) 卖出全部剩余 %s（可 3~5 日等额卖，禁止等反弹）" % g)
        lines.append("2) 清仓款与现金合并，分 %d 个交易日等额买回 %s" % (CFG["def_scale_in"], d))
    elif any(a.startswith("TP") for a in pend):
        n = [a for a in pend if a.startswith("TP")][0]
        lines.append("1) 卖出 1/3 当前 %s 持仓，换入 %s（%s 触发）" % (g, d, n))
    elif "STOP" in pend:
        lines.append("暂停定投，持有不动；等待 R 跌回 %.3f 且未投满 500 份时恢复" % CFG["p_entry"])
    elif "RESUME" in pend:
        lines.append("恢复定投，按下方定投金额买入 %s" % g)
    if st["plan_days"] > 0 and "START" not in pend:
        lines.append("· 继续 60 日建仓：今日买入剩余清仓款的 1/%d（约 %s），买 %s" % (st["plan_days"], d, d))
    if st["state"] == "DCA" and not pend and st["used"] < win and st["R"] <= CFG["p_stop"] and st["plan_days"] == 0:
        below_ma = (st["ma200"] is not None and st["P"] < st["ma200"])
        amt = half if below_ma else unit
        tag = "（创50 < MA200，半速）" if below_ma else "（全速）"
        lines.append("· 常规定投：买 %.0f 元 %s %s，累计已投 %.1f/%d 份" % (amt, g, tag, used, win))
    if not lines:
        lines.append("今日不操作，保持当前持仓与现金。")
    return lines


def _stats(nav):
    import math, statistics
    n = len(nav)
    cagr = (nav[-1] / nav[0]) ** (242 / n) - 1
    rets = [nav[i] / nav[i - 1] - 1 for i in range(1, n)]
    sd = statistics.pstdev(rets) if len(rets) > 2 else 1e-9
    sharpe = (sum(rets) / len(rets) - 0.02 / 242) / sd * math.sqrt(242)
    peak = nav[0]; mdd = 0.0
    for v in nav:
        peak = max(peak, v); mdd = min(mdd, v / peak - 1)
    return dict(cagr=round(cagr * 100, 2), sharpe=round(sharpe, 2), mdd=round(mdd * 100, 2))


def compute_curves(rows, tr_rows, pos):
    """回算三条净值线（红利全收益 / 创50全收益 / 本策略）与关键信号事件。

    策略口径与 tr_retest.py 的 (d) 混合口径一致：信号=价格比值 R，盈亏=全收益指数，
    cost=0，exec_lag=1，cash 年化 2.3%。起始归一化为 100。
    """
    dates = sorted(set(rows) & set(tr_rows))
    N = len(dates)
    Pp = [rows[d][0] for d in dates]; Qp = [rows[d][1] for d in dates]
    P = [tr_rows[d][0] for d in dates]; Q = [tr_rows[d][1] for d in dates]
    R = [a / b for a, b in zip(Pp, Qp)]
    maP = ma_of(Pp, CFG["ma_len"])
    e, stop = CFG["p_entry"], CFG["p_stop"]
    t1, t2, t3 = CFG["p_tp1"], CFG["p_tp2"], CFG["p_tp3"]
    pc, pca, confirm = CFG["p_clear"], CFG["p_clear_all"], CFG["confirm"]
    win, def_days, pause_frac = CFG["dca_win"], CFG["def_scale_in"], CFG["pause_frac"]
    money = (1.023) ** (1 / 242) - 1
    start_cap = float(pos.get("capital", 1_000_000.0))
    H, C, cash = start_cap / Q[0], 0.0, 0.0
    state, unit, used, tp, stopped = "WAIT", 0.0, 0.0, 0, False
    plan, pend = None, None
    cl = cs = c1 = c2 = c3 = cc = cca = 0
    nav = []; events = []; weights = []
    unit_user = pos["unit_amount"]; half_user = pos["half_unit_amount"]

    for i in range(N):
        s = R[i]; skip_dca = False
        if pend:
            for act, _ in pend:
                if act == "START":
                    cash += H * Q[i]; H = 0.0; plan = None
                    unit = cash / win
                    amt = min(unit, cash); C += amt / P[i]; cash -= amt
                    used = 1.0; state = "DCA"; tp = 0; stopped = False; skip_dca = True
                    note = "定投开始：卖光红利，买 1 份 %d 元 %s；计划 %d 份、半速 %d 元" % (
                        unit_user, CFG["growth_etf"], win, half_user)
                elif act == "STOP":
                    state = "HOLD"; stopped = True; note = "停投：持有不动，等待跌回 %.3f 恢复" % e
                elif act == "RESUME":
                    state = "DCA"; stopped = False; note = "恢复定投：每份 %d 元（半速 %d 元）" % (unit_user, half_user)
                elif act in ("TP1", "TP2", "TP3"):
                    nxt = int(act[2])
                    if C > 0:
                        sell = C / 3.0; pr = sell * P[i]; C -= sell; H += pr / Q[i]
                    tp = max(tp, nxt); state = "HOLD"; stopped = True
                    note = "止盈第 %d 档：卖 1/3 创50 换红利" % nxt
                elif act == "CLEAR":
                    cash += C * P[i]; C = 0.0; plan = {"days": def_days}
                    state = "WAIT"; tp = 0; stopped = False; used = 0.0
                    note = "清仓：卖光剩余创50，分 %d 日买回红利" % def_days
                else:
                    continue
                events.append(dict(date=dates[i], action=act, R=round(s, 4),
                                   used=round(used, 1), note=note))
            pend = None
        cl = cl + 1 if s < e else 0
        cs = cs + 1 if s > stop else 0
        c1 = c1 + 1 if s > t1 else 0
        c2 = c2 + 1 if s > t2 else 0
        c3 = c3 + 1 if s > t3 else 0
        cc = cc + 1 if s < pc else 0
        cca = cca + 1 if s < pca else 0
        if plan and plan["days"] > 0:
            amt = min(cash / plan["days"], cash); H += amt / Q[i]; cash -= amt
            plan["days"] -= 1
            if plan["days"] == 0: plan = None
        actions = []
        if state == "WAIT" and cl >= confirm:
            actions.append(("START", s)); cl = 0
        elif state == "DCA" and cs >= confirm:
            actions.append(("STOP", s)); cs = 0
        elif state == "HOLD" and stopped and tp == 0 and cl >= confirm and used < win:
            actions.append(("RESUME", s)); cl = 0
        tp_now = tp
        if state in ("DCA", "HOLD") and tp_now < 3:
            fired = False
            for cond, nxt, lab in [(c1 >= confirm, 1, "TP1"), (c2 >= confirm, 2, "TP2"), (c3 >= confirm, 3, "TP3")]:
                if cond and tp_now < nxt:
                    actions.append((lab, s)); tp_now = nxt; fired = True
            if fired:
                tp = tp_now; state = "HOLD"; stopped = True; c1 = c2 = c3 = 0
        clear_hit = (cca >= confirm) if (tp >= 3 and pca is not None) else (cc >= confirm)
        if tp >= 1 and clear_hit:
            actions = [a for a in actions if not a[0].startswith("TP")]
            actions.append(("CLEAR", s))
        if actions: pend = actions
        if state == "DCA" and not pend and not skip_dca and used < win and s <= stop and not plan:
            frac = pause_frac if (maP[i] is not None and Pp[i] < maP[i]) else 1.0
            amt = unit * frac
            if cash >= amt and amt > 0:
                C += amt / P[i]; cash -= amt; used += frac
        if state == "DCA" and used >= win:
            state = "HOLD"; stopped = True
        cash *= 1 + money
        v = H * Q[i] + C * P[i] + cash
        nav.append(v)
        weights.append([round(C * P[i] / v, 5), round(H * Q[i] / v, 5), round(cash / v, 5)])
    div_tr = [v / Q[0] * 100 for v in Q]
    growth_tr = [v / P[0] * 100 for v in P]
    strat = [v / nav[0] * 100 for v in nav]
    def _round_attr(ret, g, dv, avg_cash, avg_gw, months):
        """按确定性规则生成本轮盈亏状态、主要影响因素与原因说明。"""
        st = "盈利" if ret >= 0 else "亏损"
        f = []
        if (g - ret) * 100 > 8 and avg_gw < 0.45:
            f.append("⚠️ 慢买保费（跑输创50）：区间平均创50敞口仅 %.0f%%、现金 %.0f%%，创50同期 %+.1f%% 而策略 %+.1f%%——建仓偏慢错过部分主升/反弹段，是体感换收益的设计代价" % (avg_gw * 100, avg_cash * 100, g * 100, ret * 100))
        if (ret - g) * 100 > 8 and (ret - dv) * 100 > 8:
            f.append("✅ 避跌+高位止盈：区间创50 %+.1f%%、红利 %+.1f%%，策略 %+.1f%%——低敞口避开深跌、分档止盈兑现是主要贡献" % (g * 100, dv * 100, ret * 100))
        if g < 0 and dv > 0:
            f.append("🛡 红利腿对冲：创50 %+.1f%% 的下跌由红利 %+.1f%% 与现金利息对冲" % (g * 100, dv * 100))
        if g < 0 and dv < 0 and ret > 0:
            f.append("🛡 双腿皆跌仍为正：低敞口 + 现金利息 %.1f%%/年 保住正收益" % (2.3))
        if not f:
            f.append("➖ 常规轮动：策略 %+.1f%% 介于两腿（创50 %+.1f%% / 红利 %+.1f%%）之间，为慢买摊成本与再平衡的常规结果" % (ret * 100, g * 100, dv * 100))
        factor = f[0].split("：")[0]
        reason = "；".join(f)
        return st, factor, reason

    rounds = []
    cur = None
    def _mk_round(n, s, e):
        i0 = dates.index(s)
        i1 = dates.index(e) if e else N - 1
        ret = strat[i1] / strat[i0] - 1
        g = P[i1] / P[i0] - 1
        dv = Q[i1] / Q[i0] - 1
        seg_w = weights[i0:i1 + 1]
        avg_gw = sum(w[0] for w in seg_w) / max(1, len(seg_w))
        avg_cash = sum(w[2] for w in seg_w) / max(1, len(seg_w))
        seg = strat[i0:i1 + 1]
        pk = seg[0]; mdd = 0.0
        for v in seg:
            pk = max(pk, v); mdd = min(mdd, v / pk - 1)
        months = (i1 - i0) / 21.0
        st, factor, reason = _round_attr(ret, g, dv, avg_cash, avg_gw, months)
        return {"n": n, "s": s, "e": e,
                "ret": round(ret * 100, 1), "pnl": round(ret * start_cap),
                "days": i1 - i0, "months": round(months, 1),
                "state": st, "factor": factor, "reason": reason,
                "g": round(g * 100, 1), "dv": round(dv * 100, 1),
                "avg_gw": round(avg_gw * 100, 1), "avg_cash": round(avg_cash * 100, 1),
                "mdd": round(mdd * 100, 1)}
    for ev in events:
        if ev["action"] == "START":
            cur = ev["date"]
        elif ev["action"] == "CLEAR" and cur:
            rounds.append(_mk_round(len(rounds) + 1, cur, ev["date"]))
            cur = None
    if cur:
        rounds.append(_mk_round(len(rounds) + 1, cur, None))

    return {
        "dates": dates,
        "div_tr": [round(x, 3) for x in div_tr],
        "growth_tr": [round(x, 3) for x in growth_tr],
        "strategy": [round(x, 3) for x in strat],
        "weights": weights,
        "stats": {"div_tr": _stats(div_tr), "growth_tr": _stats(growth_tr), "strategy": _stats(strat)},
        "events": events,
        "rounds": rounds,
        "dca_info": {"unit_amount": unit_user, "half_unit_amount": half_user,
                     "dca_win": pos["dca_win"], "capital": pos["capital"],
                     "used": pos["used"] if pos["used"] is not None else 0},
    }


def write_site_data(rows, st, ops, now, pos=None):
    """生成静态仪表盘数据（docs/data.json），供 GitHub Pages 前端实时叠加行情使用。"""
    dates = sorted(rows)
    r_all = [rows[d][0] / rows[d][1] for d in dates]
    win = 726  # 近3年滚动分位
    hist = []
    for i, d in enumerate(dates):
        lo = max(0, i - win)
        window = r_all[lo:i]
        pct = (sum(1 for v in window if v < r_all[i]) / len(window) * 100) if window else 50.0
        hist.append([d, round(r_all[i], 6), round(pct, 2), rows[d][0], rows[d][1]])
    data = {
        "updated_at": now,
        "date": st["date"],
        "thresholds": {k: CFG[k] for k in ("p_entry", "p_stop", "p_tp1", "p_tp2", "p_tp3", "p_clear", "p_clear_all")},
        "live_codes": {"growth": "0.399673", "div": "2.H30269"},
        "state": {"state": st["state"], "used": st["used"], "tp": st["tp"],
                  "plan_days": st["plan_days"], "R": round(st["R"], 6),
                  "P": st["P"], "Q": st["Q"], "ma200": st["ma200"]},
        "instruction": ops,
        "position": pos,
        "curves": compute_curves(rows, load_tr_prices(), pos),
        "history": hist,
    }
    out = BASE / "docs" / "data.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def send_mail(subject, body):
    host, port = os.getenv("SMTP_HOST"), os.getenv("SMTP_PORT", "465")
    user, pwd, to = os.getenv("SMTP_USER"), os.getenv("SMTP_PASS"), os.getenv("MAIL_TO")
    if not (host and user and pwd and to):
        return False
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = user
    msg["To"] = to
    msg.set_content(body, charset="utf-8")
    port = int(port)
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=30) as s:
            s.login(user, pwd); s.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=30) as s:
            s.starttls(); s.login(user, pwd); s.send_message(msg)
    return True


def main():
    dry = "--dry-run" in sys.argv
    rows = load_prices()
    if dry:
        status = "OK（dry-run：只用本地已入库数据）"
    else:
        rows, status = append_daily(rows)
    now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    if status != "OK" and not dry:
        print(status)
        if status.startswith("ALERT"):
            send_mail("[创50红利轮动] 数据告警 · 暂停执行", status + "\n\n时间：" + now)
        return
    st = replay(rows)
    pos = load_position()
    ops = instruction(st, pos)
    r = st["R"]
    pct = sum(1 for v in st["R_hist"] if v < r) / len(st["R_hist"]) * 100
    ma_tag = "低于" if (st["ma200"] and st["P"] < st["ma200"]) else "高于"
    def gap(target):
        return "%+.1f%%" % ((target / r - 1) * 100)
    head = ("【%s · 手动操作提醒】\n数据日期：%s-%s-%s ｜ 发送时间：%s（北京时间）\n"
            "本邮件只提供信号，不代下单；所有买卖请你手动执行。\n\n"
            "一、明日操作指令（T+1，按 %s 收盘信号）\n%s\n\n"
            "二、当前状态\n"
            "  R = 399673 ÷ H30269 = %.4f（历史 %.1f%% 分位）\n"
            "  创50 %.2f %s MA200(%.2f) ｜ 红利 %.2f\n"
            "  状态：%s ｜ 已投 %.1f/%d 份 ｜ 止盈档位 %d/3 ｜ 60日建仓剩余 %d 日\n\n"
            "三、距离下一触发（相对当前 R 需要变动的幅度）\n"
            "  买入/恢复 %.3f（需%s，当前%s）\n"
            "  停投 %.3f（需%s）｜止盈① %.3f（需%s）｜止盈② %.3f（需%s）｜止盈③ %.3f（需%s）\n"
            "  清仓：未走完三档 %.3f（需%s）／走完三档 %.3f（需%s）\n\n"
            "四、纪律提醒\n"
            "  · 红利侧 START 当天卖光，不等反弹；现金只放 %s（O-4）\n"
            "  · 分层预案 O-7 暂不启用；启用条件与规则见手册 §5\n"
            "  · R 只用官方价格指数算，绝不用 ETF 价格或全收益指数\n"
            "  · 每周日看一次账户，不因 1~2 年跑输改参数\n"
            "  · 仅供研究参考，不构成投资建议\n"
            % (CFG["strategy_name"], st["date"][:4], st["date"][4:6], st["date"][6:], now,
               st["date"], "\n".join(ops), r, pct, st["P"], ma_tag, st["ma200"], st["Q"],
               pos["state"] or st["state"], pos["used"] if pos["used"] is not None else st["used"],
               pos["dca_win"], pos["tp"] if pos["tp"] is not None else st["tp"],
               pos["plan_days"] if pos["plan_days"] is not None else st["plan_days"],
               CFG["p_entry"], gap(CFG["p_entry"]), "已低于" if r < CFG["p_entry"] else "未触发",
               CFG["p_stop"], gap(CFG["p_stop"]),
               CFG["p_tp1"], gap(CFG["p_tp1"]),
               CFG["p_tp2"], gap(CFG["p_tp2"]),
               CFG["p_tp3"], gap(CFG["p_tp3"]),
               CFG["p_clear"], gap(CFG["p_clear"]),
               CFG["p_clear_all"], gap(CFG["p_clear_all"]),
               CFG["cash_fund"]))
    report = BASE / "reports" / (st["date"] + ".md")
    report.write_text(head, encoding="utf-8")
    write_site_data(rows, st, ops, now, pos)
    first = ops[0].split("，")[0]
    subject = "[创50红利轮动] %s 明日操作：%s | R=%.4f" % (st["date"], first, r)
    sent = send_mail(subject, head)
    print(head)
    print("邮件发送：" + ("成功" if sent else "未配置 SMTP"))


if __name__ == "__main__":
    main()
