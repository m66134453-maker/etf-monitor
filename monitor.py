import os
import time
import datetime
import requests
import pandas as pd
import akshare as ak

# ================= 可自定义修改区 =================
# 关注池：留空 [] 则自动展示并监控全市场成交额前 50 的活跃 ETF
WATCHLIST = ["510300", "510500", "588000", "512480", "513050"]

PREMIUM_THRESHOLD = 0.30     # 溢价率预警线 (%)（东方财富数据源生效）
DISCOUNT_THRESHOLD = -0.30   # 折价率预警线 (%)（东方财富数据源生效）
PCT_THRESHOLD = 1.50         # 涨跌幅异动预警线 (%)（新浪备用源生效）
MIN_TURNOVER = 100_000_000   # 最小成交额门槛 (1亿元)
# =================================================

RAW_BARK_URL = os.environ.get("BARK_URL", "").strip()
IS_MANUAL_RUN = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"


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
    """优先拉取东方财富（含IOPV），若海外IP被拦截则自动切换新浪财经"""
    try:
        print("尝试拉取东方财富 ETF 数据...")
        df = ak.fund_etf_spot_em()
        return df, "eastmoney"
    except Exception as e:
        print(f"东方财富接口不可用 ({e})，自动切换至新浪财经数据源...")

    for i in range(3):
        try:
            df = ak.fund_etf_category_sina(symbol="ETF基金")
            # 新浪代码带 sh/sz 前缀，统一去掉以匹配 6 位数字代码
            df["代码"] = df["代码"].astype(str).str.replace(r"^(sh|sz)", "", regex=True)
            return df, "sina"
        except Exception as e:
            print(f"新浪接口第 {i+1} 次拉取失败: {e}")
            time.sleep(3)
    raise RuntimeError("所有数据源均拉取失败")


def generate_html(df: pd.DataFrame, update_time: str, source: str):
    """生成手机/电脑自适应的 ETF 看板网页 (index.html)"""
    sort_col = "实时溢价率" if source == "eastmoney" else "涨跌幅"
    df_sorted = df.sort_values(by=sort_col, ascending=False)
    rows_html = ""

    for _, r in df_sorted.iterrows():
        pct = r["涨跌幅"] if pd.notna(r["涨跌幅"]) else 0.0
        price = r["最新价"] if pd.notna(r["最新价"]) else 0.0
        turnover_yi = (r["成交额"] / 1e8) if pd.notna(r["成交额"]) else 0.0
        pct_color = "#d93025" if pct > 0 else ("#188038" if pct < 0 else "#333")

        badge = ""
        if source == "eastmoney":
            prem = r["实时溢价率"]
            prem_text = f"{prem:+.2f}%"
            iopv_text = f"{r['IOPV实时估值']:.3f}"
            prem_color = "#d93025" if prem >= PREMIUM_THRESHOLD else ("#188038" if prem <= DISCOUNT_THRESHOLD else "#333")
            if prem >= PREMIUM_THRESHOLD and r["成交额"] >= MIN_TURNOVER:
                badge = '<span class="tag hot">放量溢价</span>'
            elif prem <= DISCOUNT_THRESHOLD and r["成交额"] >= MIN_TURNOVER:
                badge = '<span class="tag cold">放量折价</span>'
        else:
            prem_text = "--"
            iopv_text = "--"
            prem_color = "#999"
            if pct >= PCT_THRESHOLD and r["成交额"] >= MIN_TURNOVER:
                badge = '<span class="tag hot">放量拉升</span>'
            elif pct <= -PCT_THRESHOLD and r["成交额"] >= MIN_TURNOVER:
                badge = '<span class="tag cold">放量下挫</span>'

        rows_html += f"""
        <tr>
            <td><strong>{r['名称']}</strong><br><span class="code">{r['代码']}</span> {badge}</td>
            <td style="color:{prem_color};font-weight:bold;">{prem_text}</td>
            <td style="color:{pct_color};">{price:.3f}<br><small>{pct:+.2f}%</small></td>
            <td>{iopv_text}</td>
            <td>{turnover_yi:.2f}亿</td>
        </tr>
        """

    source_label = "东方财富" if source == "eastmoney" else "新浪财经（备用源）"
    html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>场内 ETF 实时流向看板</title>
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #f5f7fa; color: #222; margin: 0; padding: 16px; }}
        .container {{ max-width: 800px; margin: 0 auto; background: #fff; border-radius: 12px; padding: 16px; box-shadow: 0 2px 10px rgba(0,0,0,0.05); }}
        h2 {{ margin: 0 0 6px 0; font-size: 20px; }}
        .meta {{ color: #666; font-size: 13px; margin-bottom: 16px; }}
        table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
        th, td {{ padding: 10px 6px; text-align: left; border-bottom: 1px solid #eee; }}
        th {{ color: #666; font-weight: 600; font-size: 12px; }}
        .code {{ color: #888; font-size: 12px; }}
        .tag {{ display: inline-block; padding: 1px 5px; border-radius: 4px; font-size: 11px; color: #fff; margin-left: 4px; }}
        .hot {{ background: #d93025; }}
        .cold {{ background: #188038; }}
    </style>
</head>
<body>
    <div class="container">
        <h2>📊 场内 ETF 实时流向看板</h2>
        <div class="meta">最后更新：{update_time} | 数据源：{source_label}</div>
        <table>
            <thead>
                <tr>
                    <th>ETF 名称</th>
                    <th>实时溢价率</th>
                    <th>现价 / 涨跌</th>
                    <th>IOPV</th>
                    <th>成交额</th>
                </tr>
            </thead>
            <tbody>
                {rows_html}
            </tbody>
        </table>
    </div>
</body>
</html>"""
    with open("index.html", "w", encoding="utf-8") as f:
        f.write(html)
    print("网页 index.html 生成成功！")


def main():
    beijing_tz = datetime.timezone(datetime.timedelta(hours=8))
    now_str = datetime.datetime.now(beijing_tz).strftime("%Y-%m-%d %H:%M")

    df, source = fetch_etf_data()
    for col in ["最新价", "涨跌幅", "成交额", "IOPV实时估值"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    if WATCHLIST:
        target_df = df[df["代码"].isin(WATCHLIST)].copy()
    else:
        target_df = df.sort_values(by="成交额", ascending=False).head(50).copy()

    if source == "eastmoney":
        target_df = target_df[(target_df["IOPV实时估值"] > 0) & (target_df["最新价"].notna())].copy()
        target_df["实时溢价率"] = (target_df["最新价"] - target_df["IOPV实时估值"]) / target_df["IOPV实时估值"] * 100
    else:
        target_df = target_df[target_df["最新价"].notna()].copy()
        target_df["实时溢价率"] = 0.0

    generate_html(target_df, now_str, source)

    alerts = []
    for _, row in target_df.iterrows():
        if pd.isna(row["成交额"]) or row["成交额"] < MIN_TURNOVER:
            continue
        signal = None
        if source == "eastmoney":
            prem = row["实时溢价率"]
            if prem >= PREMIUM_THRESHOLD:
                signal = f"🔥溢价 +{prem:.2f}%"
            elif prem <= DISCOUNT_THRESHOLD:
                signal = f"❄️折价 {prem:.2f}%"
        else:
            pct = row["涨跌幅"]
            if pct >= PCT_THRESHOLD:
                signal = f"🔥放量拉升 {pct:+.2f}%"
            elif pct <= -PCT_THRESHOLD:
                signal = f"❄️放量下挫 {pct:+.2f}%"

        if signal:
            alerts.append(
                f"{row['名称']}({row['代码']}) {signal}\n"
                f"现价 {row['最新价']:.3f}({row['涨跌幅']:+.2f}%) | 成交 {row['成交额']/1e8:.2f}亿"
            )

    if alerts:
        send_bark(f"📊 ETF流向异动 ({now_str})", "\n\n".join(alerts))
    elif IS_MANUAL_RUN:
        sort_col = "实时溢价率" if source == "eastmoney" else "涨跌幅"
        top5 = target_df.sort_values(by=sort_col, ascending=False).head(5)
        lines = [
            f"{r['名称']}({r['代码']})：涨跌 {r['涨跌幅']:+.2f}% | 成交 {r['成交额']/1e8:.2f}亿"
            for _, r in top5.iterrows()
        ]
        send_bark(f"✅ ETF监控测试成功 ({now_str})", "网页已更新！当前无异动，关注池前5：\n" + "\n".join(lines))


if __name__ == "__main__":
    main()
