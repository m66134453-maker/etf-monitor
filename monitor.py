import os
import time
import datetime
import html as html_lib
import requests
import pandas as pd
import akshare as ak

# ================= 可自定义修改区 =================
# 默认精选 16 只代表性 ETF（涵盖宽基、行业、红利、黄金、跨境）
# 留空 [] 则自动展示并监控全市场成交额前 50 名
WATCHLIST = [
    # 核心宽基 & 成长宽基
    "510300", "563360", "510500", "512100", "159915", "588000",
    # 热门行业
    "512480", "512880", "512800", "512010",
    # 红利防御 & 黄金避险
    "510880", "512890", "518880",
    # 跨境类
    "513180", "513050", "513100",
]

PREMIUM_THRESHOLD = 0.50     # 溢价率预警线 (%)（有 IOPV 数据时生效，嫌频繁可调高到 1.00）
DISCOUNT_THRESHOLD = -0.50   # 折价率预警线 (%)（有 IOPV 数据时生效）
PCT_THRESHOLD = 1.50         # 涨跌幅异动预警线 (%)（无 IOPV 数据时生效）
MIN_TURNOVER = 100_000_000   # 最小成交额门槛 (1亿元)
# =================================================

RAW_BARK_URL = os.environ.get("BARK_URL", "").strip()
IS_MANUAL_RUN = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"


def format_amount(val: float) -> str:
    if val >= 1e8:
        return f"{val / 1e8:g}亿元"
    if val >= 1e4:
        return f"{val / 1e4:g}万元"
    return f"{val:g}元"


def is_cross_border_etf(code: str, name: str) -> bool:
    """粗略识别常见跨境/海外类 ETF，用于在解释中提示溢价风险"""
    keywords = ("纳指", "恒生", "中概", "标普", "日经", "海外", "德国", "法国", "越南", "印度", "美国", "亚太")
    return str(code).startswith("513") or any(k in str(name) for k in keywords)


def get_clean_bark_url(raw_url: str) -> str:
    if not raw_url:
        return ""
    parts = raw_url.rstrip("/").split("/")
    return "/".join(parts[:4]) if len(parts) >= 4 else raw_url.rstrip("/")


def send_bark(title: str, content: str):
    bark_url = get_clean_bark_url(RAW_BARK_URL)
    if not bark_url:
        print("未配置 BARK_URL，跳过推送。")
        return
    payload = {"title": title, "body": content, "group": "ETF实时监控"}
    resp = requests.post(bark_url, json=payload, timeout=15)
    resp.raise_for_status()
    print("Bark 推送成功！")


def fetch_etf_data():
    """优先东方财富，海外IP受限时自动切换新浪财经"""
    try:
        print("尝试拉取东方财富 ETF 数据...")
        df = ak.fund_etf_spot_em()
        return df, "eastmoney"
    except Exception as e:
        print(f"东方财富接口不可用 ({e})，自动切换至新浪财经...")

    for i in range(3):
        try:
            df = ak.fund_etf_category_sina(symbol="ETF基金")
            df["代码"] = df["代码"].astype(str).str.replace(r"^(sh|sz)", "", regex=True).str.strip()
            return df, "sina"
        except Exception as e:
            print(f"新浪接口第 {i+1} 次拉取失败: {e}")
            time.sleep(3)
    raise RuntimeError("所有数据源均拉取失败")


def fetch_tencent_iopv(codes: list) -> dict:
    """通过腾讯财经接口批量补充 ETF 的 IOPV（参考字段[78]）"""
    if not codes:
        return {}
    tx_codes = [("sh" + str(c).strip() if str(c).strip().startswith("5") else "sz" + str(c).strip()) for c in codes]
    result = {}
    headers = {"User-Agent": "Mozilla/5.0"}

    for start in range(0, len(tx_codes), 50):
        batch = tx_codes[start:start + 50]
        url = "https://qt.gtimg.cn/q=" + ",".join(batch)
        try:
            resp = requests.get(url, headers=headers, timeout=10)
            resp.encoding = "gbk"
            for line in resp.text.strip().splitlines():
                if "=" not in line or '"' not in line:
                    continue
                left, right = line.split("=", 1)
                code = left.strip()[-6:]
                body = right.strip().strip(";").strip('"')
                parts = body.split("~")
                if len(parts) > 78:
                    raw_iopv = parts[78].strip()
                    try:
                        val = float(raw_iopv)
                        if val > 0:
                            result[code] = val
                    except ValueError:
                        continue
        except Exception as e:
            print(f"腾讯 IOPV 补充拉取失败: {e}")
    return result


def build_plain_hint(
    *,
    has_row_iopv: bool,
    prem: float,
    pct: float,
    turnover: float,
    cross_border: bool,
    min_t_label: str,
) -> tuple[str, str]:
    """返回 (标签HTML, 一句话白话解读)"""
    if turnover < MIN_TURNOVER:
        return "", f"成交不足 {min_t_label}，参考意义较弱"

    if has_row_iopv:
        if prem >= 2.0:
            if cross_border:
                return '<span class="tag hot">高溢价</span>', "跨境类常见溢价偏高，买价明显贵于估值，小心溢价回落"
            return '<span class="tag hot">放量溢价</span>', "明显贵于估值，短线情绪偏热，留意回落风险"
        if prem >= PREMIUM_THRESHOLD:
            return '<span class="tag hot">放量溢价</span>', "买盘较急，成交价高于估值，关注是否持续"
        if prem <= DISCOUNT_THRESHOLD:
            return '<span class="tag cold">放量折价</span>', "卖盘偏重，成交价低于估值，短期承压"
        if prem >= 0.20:
            return "", "略贵于估值，情绪偏暖"
        if prem <= -0.20:
            return "", "略便宜于估值，买气偏弱"
        return "", "价格贴近估值，运行平稳"

    # 无 IOPV 时按涨跌幅解读
    if pct >= PCT_THRESHOLD:
        tail = "（跨境类留意场内溢价）" if cross_border else ""
        return '<span class="tag hot">放量拉升</span>', f"成交活跃且涨幅大，短期买气较强{tail}"
    if pct <= -PCT_THRESHOLD:
        return '<span class="tag cold">放量下挫</span>', "成交活跃且跌幅大，短期抛压较重"
    if pct >= 0.50:
        return "", "温和上涨，盘面偏强"
    if pct <= -0.50:
        return "", "温和回落，盘面偏弱"
    return "", "窄幅震荡，方向暂不明显"


def build_summary_html(df_sorted: pd.DataFrame, alert_names: list, has_iopv: bool) -> str:
    """生成顶部「一句话看懂当前盘面」"""
    total = len(df_sorted)
    if total == 0:
        return "<p>暂未拉取到有效行情数据，请稍后刷新查看。</p>"

    valid_pct = df_sorted[df_sorted["涨跌幅"].notna()]
    valid_turn = df_sorted[df_sorted["成交额"].notna()]

    up_cnt = int((valid_pct["涨跌幅"] > 0).sum())
    down_cnt = int((valid_pct["涨跌幅"] < 0).sum())
    flat_cnt = len(valid_pct) - up_cnt - down_cnt

    if up_cnt >= len(valid_pct) * 0.65 and len(valid_pct) > 0:
        mood = "整体偏暖"
    elif down_cnt >= len(valid_pct) * 0.65 and len(valid_pct) > 0:
        mood = "整体偏弱"
    else:
        mood = "涨跌分化"

    line1 = f"关注池共 <strong>{total}</strong> 只：红盘 <strong>{up_cnt}</strong> 只、绿盘 <strong>{down_cnt}</strong> 只（平盘 {flat_cnt} 只），{mood}。"

    parts2 = []
    if not valid_pct.empty:
        top_up = valid_pct.sort_values(by="涨跌幅", ascending=False).iloc[0]
        top_down = valid_pct.sort_values(by="涨跌幅", ascending=True).iloc[0]
        parts2.append(f"领涨 <strong>{html_lib.escape(str(top_up['名称']))}</strong>（{top_up['涨跌幅']:+.2f}%）")
        parts2.append(f"领跌 <strong>{html_lib.escape(str(top_down['名称']))}</strong>（{top_down['涨跌幅']:+.2f}%）")
    if not valid_turn.empty:
        top_turn = valid_turn.sort_values(by="成交额", ascending=False).iloc[0]
        parts2.append(f"最活跃 <strong>{html_lib.escape(str(top_turn['名称']))}</strong>（{top_turn['成交额']/1e8:.2f}亿）")
    line2 = "；".join(parts2) + "。" if parts2 else ""

    if alert_names:
        shown = "、".join(alert_names[:4])
        suffix = f" 等共 {len(alert_names)} 只" if len(alert_names) > 4 else f"（共 {len(alert_names)} 只）"
        line3 = f"⚠️ <strong>当前异动</strong>：{shown}{suffix}。"
    else:
        mode_note = "溢价/折价" if has_iopv else "放量涨跌"
        line3 = f"✅ <strong>当前异动</strong>：暂无触发{mode_note}预警的 ETF，盘面相对平稳。"

    lines_html = "".join(f"<p>{x}</p>" for x in (line1, line2, line3) if x)
    return lines_html


def generate_html(df: pd.DataFrame, update_time: str, source: str, has_iopv: bool):
    """生成带白话解读的自适应 ETF 看板网页 (index.html)"""
    min_t_label = format_amount(MIN_TURNOVER)

    if has_iopv:
        df_sorted = df.sort_values(by="实时溢价率", ascending=False, na_position="last")
        thead_html = """
                <tr>
                    <th>ETF 名称 & 解读</th>
                    <th>实时溢价率</th>
                    <th>现价 / 涨跌</th>
                    <th>IOPV</th>
                    <th>成交额</th>
                </tr>"""
    else:
        df_sorted = df.sort_values(by="涨跌幅", ascending=False, na_position="last")
        thead_html = """
                <tr>
                    <th>ETF 名称 & 解读</th>
                    <th>现价 / 涨跌</th>
                    <th>日内振幅</th>
                    <th>最低 - 最高</th>
                    <th>成交额</th>
                </tr>"""

    rows_html = ""
    alert_names = []

    for _, r in df_sorted.iterrows():
        code_str = str(r["代码"])
        raw_name = str(r["名称"])
        safe_name = html_lib.escape(raw_name)
        cross_border = is_cross_border_etf(code_str, raw_name)

        pct = float(r["涨跌幅"]) if pd.notna(r["涨跌幅"]) else 0.0
        pct_text = f"{r['涨跌幅']:+.2f}%" if pd.notna(r["涨跌幅"]) else "--"
        price_text = f"{r['最新价']:.3f}" if pd.notna(r["最新价"]) else "--"
        turnover = float(r["成交额"]) if pd.notna(r["成交额"]) else 0.0
        turnover_yi = turnover / 1e8
        pct_color = "#d93025" if (pd.notna(r["涨跌幅"]) and pct > 0) else ("#188038" if (pd.notna(r["涨跌幅"]) and pct < 0) else "#333")

        iopv = r["IOPV实时估值"]
        prem = r["实时溢价率"]
        has_row_iopv = bool(has_iopv and pd.notna(iopv) and iopv > 0 and pd.notna(prem))

        badge, hint_text = build_plain_hint(
            has_row_iopv=has_row_iopv,
            prem=float(prem) if has_row_iopv else 0.0,
            pct=pct,
            turnover=turnover,
            cross_border=cross_border,
            min_t_label=min_t_label,
        )
        if badge:
            if has_row_iopv:
                alert_names.append(f"{safe_name}（溢价 {float(prem):+.2f}%）")
            else:
                alert_names.append(f"{safe_name}（涨跌 {pct:+.2f}%）")

        hint_html = f'<div class="hint">{hint_text}</div>'

        if has_iopv:
            if has_row_iopv:
                prem_f = float(prem)
                prem_text = f"{prem_f:+.2f}%"
                iopv_text = f"{float(iopv):.3f}"
                prem_color = "#d93025" if prem_f >= PREMIUM_THRESHOLD else ("#188038" if prem_f <= DISCOUNT_THRESHOLD else "#333")
            else:
                prem_text = "--"
                iopv_text = "--"
                prem_color = "#999"

            rows_html += f"""
            <tr>
                <td><strong>{safe_name}</strong><br><span class="code">{html_lib.escape(code_str)}</span> {badge}{hint_html}</td>
                <td style="color:{prem_color};font-weight:bold;">{prem_text}</td>
                <td style="color:{pct_color};">{price_text}<br><small>{pct_text}</small></td>
                <td>{iopv_text}</td>
                <td>{turnover_yi:.2f}亿</td>
            </tr>"""
        else:
            amp_text = f"{r['日内振幅']:.2f}%" if pd.notna(r["日内振幅"]) else "--"
            low_v = r.get("最低")
            high_v = r.get("最高")
            range_text = f"{low_v:.3f} - {high_v:.3f}" if (pd.notna(low_v) and pd.notna(high_v) and low_v > 0) else "--"

            rows_html += f"""
            <tr>
                <td><strong>{safe_name}</strong><br><span class="code">{html_lib.escape(code_str)}</span> {badge}{hint_html}</td>
                <td style="color:{pct_color};font-weight:bold;">{price_text}<br><small>{pct_text}</small></td>
                <td>{amp_text}</td>
                <td><small>{range_text}</small></td>
                <td>{turnover_yi:.2f}亿</td>
            </tr>"""

    summary_html = build_summary_html(df_sorted, alert_names, has_iopv)

    source_map = {
        "eastmoney": "东方财富",
        "sina+tencent": "新浪财经 + 腾讯IOPV",
        "sina": "新浪财经（备用源）",
    }
    source_label = source_map.get(source, source)

    html_doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>场内 ETF 实时流向看板</title>
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #f5f7fa; color: #222; margin: 0; padding: 14px; line-height: 1.5; }}
        .container {{ max-width: 860px; margin: 0 auto; background: #fff; border-radius: 12px; padding: 16px; box-shadow: 0 2px 10px rgba(0,0,0,0.05); }}
        h2 {{ margin: 0 0 6px 0; font-size: 20px; }}
        .meta {{ color: #666; font-size: 13px; margin-bottom: 12px; }}
        .summary {{ background: #f0f6ff; border-left: 4px solid #2563eb; border-radius: 8px; padding: 10px 12px; margin-bottom: 14px; font-size: 13.5px; color: #1e293b; }}
        .summary p {{ margin: 4px 0; }}
        .table-wrap {{ overflow-x: auto; }}
        table {{ width: 100%; border-collapse: collapse; font-size: 14px; min-width: 460px; }}
        th, td {{ padding: 10px 6px; text-align: left; border-bottom: 1px solid #eee; vertical-align: top; }}
        th {{ color: #666; font-weight: 600; font-size: 12px; white-space: nowrap; }}
        .code {{ color: #888; font-size: 12px; }}
        .hint {{ color: #64748b; font-size: 11.5px; margin-top: 3px; line-height: 1.35; }}
        .tag {{ display: inline-block; padding: 1px 5px; border-radius: 4px; font-size: 11px; color: #fff; margin-left: 4px; vertical-align: middle; }}
        .hot {{ background: #d93025; }}
        .cold {{ background: #188038; }}
        .guide {{ margin-top: 16px; background: #fafafa; border: 1px solid #ececec; border-radius: 8px; padding: 10px 14px; font-size: 13px; color: #444; }}
        .guide summary {{ cursor: pointer; font-weight: 600; color: #222; outline: none; }}
        .guide ul {{ margin: 8px 0 4px 0; padding-left: 18px; }}
        .guide li {{ margin: 6px 0; }}
        .note {{ margin-top: 8px; padding-top: 8px; border-top: 1px dashed #e2e8f0; color: #666; font-size: 12px; }}
    </style>
</head>
<body>
    <div class="container">
        <h2>📊 场内 ETF 实时流向看板</h2>
        <div class="meta">最后更新：{update_time} | 数据源：{source_label}</div>
        <div class="summary">
            {summary_html}
        </div>
        <div class="table-wrap">
            <table>
                <thead>{thead_html}</thead>
                <tbody>{rows_html}</tbody>
            </table>
        </div>
        <details class="guide" open>
            <summary>💡 看不懂指标？30 秒大白话速览（点击可收起）</summary>
            <ul>
                <li><strong>IOPV（盘中参考净值）</strong>：这只 ETF 背后一篮子股票「实际值多少钱」的盘中估价，可以把它当成“标价参考线”。</li>
                <li><strong>实时溢价率</strong>：你现在买的价格和 IOPV 的差价比例。<strong>红色 + 号（溢价）</strong>说明大家抢着买、比实际值买贵了；<strong>绿色 - 号（折价）</strong>说明卖得急、卖便宜了。多数 A 股 ETF 平时在 ±0.2% 内晃动，跨境类 ETF 常因外汇额度偏紧而长期偏贵。</li>
                <li><strong>放量溢价 / 放量折价</strong>：当天成交额达到 <strong>{min_t_label}</strong> 且溢价 ≥ <strong>+{PREMIUM_THRESHOLD:.2f}%</strong> 或折价 ≤ <strong>{DISCOUNT_THRESHOLD:.2f}%</strong>。加“放量”门槛是为了过滤冷门小单乱晃，只提醒有真金白银参与的信号。</li>
                <li><strong>放量拉升 / 放量下挫</strong>（未取到 IOPV 时自动切换）：当天成交额 ≥ <strong>{min_t_label}</strong> 且涨跌幅达到 <strong>±{PCT_THRESHOLD:.2f}%</strong>，用来观察短期买卖强弱。</li>
                <li><strong>日内振幅 / 最低-最高</strong>（备用模式显示）：当天最高价和最低价波动幅度，数字越大说明多空分歧越大、走得越折腾。</li>
                <li><strong>成交额</strong>：当天累计买卖了多少钱。数字越大，说明关注度越高、平时挂单买卖越顺畅。</li>
            </ul>
            <div class="note">
                提示：上交所、深交所仅在收盘后公布 ETF 确切的份额变动，所以盘中的“放量/溢价/拉升”反映的是<strong>场内买卖情绪和价格热度</strong>，不等同于确切的大资金净申购。本页面仅作个人行情观察参考，不构成投资建议。
            </div>
        </details>
    </div>
</body>
</html>"""
    with open("index.html", "w", encoding="utf-8") as f:
        f.write(html_doc)
    print(f"网页 index.html 生成成功！（数据源: {source_label}, 含IOPV: {has_iopv}）")


def main():
    beijing_tz = datetime.timezone(datetime.timedelta(hours=8))
    now_str = datetime.datetime.now(beijing_tz).strftime("%Y-%m-%d %H:%M")

    df, source = fetch_etf_data()
    for col in ["最新价", "涨跌幅", "成交额", "IOPV实时估值", "昨收", "最高", "最低"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    if WATCHLIST:
        target_df = df[df["代码"].isin(WATCHLIST)].copy()
    else:
        target_df = df.sort_values(by="成交额", ascending=False).head(50).copy()

    target_df = target_df[target_df["最新价"].notna()].copy()

    if "IOPV实时估值" not in target_df.columns:
        target_df["IOPV实时估值"] = float("nan")

    # 新浪源下尝试通过腾讯接口补齐 IOPV
    if source == "sina":
        iopv_map = fetch_tencent_iopv(target_df["代码"].tolist())
        if iopv_map:
            def _match_iopv(row):
                val = iopv_map.get(str(row["代码"]))
                price = row["最新价"]
                # 合理性校验：IOPV 与现价比例应在 0.5~2 倍内，避免接口字段调整导致错位
                if val is not None and pd.notna(price) and price > 0 and 0.5 <= (val / price) <= 2.0:
                    return val
                return float("nan")

            target_df["IOPV实时估值"] = target_df.apply(_match_iopv, axis=1)
            if target_df["IOPV实时估值"].notna().any():
                source = "sina+tencent"

    # 计算实时溢价率与日内振幅
    target_df["实时溢价率"] = target_df.apply(
        lambda r: (r["最新价"] - r["IOPV实时估值"]) / r["IOPV实时估值"] * 100
        if (pd.notna(r["IOPV实时估值"]) and r["IOPV实时估值"] > 0)
        else float("nan"),
        axis=1,
    )
    target_df["日内振幅"] = target_df.apply(
        lambda r: (r["最高"] - r["最低"]) / r["昨收"] * 100
        if (pd.notna(r.get("最高")) and pd.notna(r.get("最低")) and pd.notna(r.get("昨收")) and r["昨收"] > 0)
        else float("nan"),
        axis=1,
    )

    has_iopv = bool(target_df["IOPV实时估值"].notna().any())
    generate_html(target_df, now_str, source, has_iopv)

    alerts = []
    for _, row in target_df.iterrows():
        if pd.isna(row["成交额"]) or row["成交额"] < MIN_TURNOVER:
            continue
        code_str = str(row["代码"])
        name_str = str(row["名称"])
        cross_border = is_cross_border_etf(code_str, name_str)
        signal = None
        if pd.notna(row["实时溢价率"]):
            prem = float(row["实时溢价率"])
            if prem >= 2.0 and cross_border:
                signal = f"🔥跨境高溢价 +{prem:.2f}%（留意回落）"
            elif prem >= PREMIUM_THRESHOLD:
                signal = f"🔥溢价 +{prem:.2f}%"
            elif prem <= DISCOUNT_THRESHOLD:
                signal = f"❄️折价 {prem:.2f}%"
        else:
            pct = row["涨跌幅"]
            if pd.notna(pct) and pct >= PCT_THRESHOLD:
                signal = f"🔥放量拉升 {pct:+.2f}%"
            elif pd.notna(pct) and pct <= -PCT_THRESHOLD:
                signal = f"❄️放量下挫 {pct:+.2f}%"

        if signal:
            pct_str = f"{row['涨跌幅']:+.2f}%" if pd.notna(row["涨跌幅"]) else "--"
            alerts.append(
                f"{name_str}({code_str}) {signal}\n"
                f"现价 {row['最新价']:.3f}({pct_str}) | 成交 {row['成交额']/1e8:.2f}亿"
            )

    if alerts:
        send_bark(f"📊 ETF流向异动 ({now_str})", "\n\n".join(alerts))
    elif IS_MANUAL_RUN:
        sort_col = "实时溢价率" if has_iopv else "涨跌幅"
        top5 = target_df.sort_values(by=sort_col, ascending=False, na_position="last").head(5)
        lines = [
            f"{r['名称']}({r['代码']})：涨跌 {r['涨跌幅']:+.2f}% | 成交 {r['成交额']/1e8:.2f}亿"
            for _, r in top5.iterrows()
        ]
        send_bark(f"✅ ETF监控升级成功 ({now_str})", "网页已更新！关注池前5：\n" + "\n".join(lines))


if __name__ == "__main__":
    main()
