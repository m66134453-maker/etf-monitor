import os
import re
import json
import time
import random
import datetime
import argparse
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

PREMIUM_THRESHOLD = 0.50     # 溢价率预警线 (%)（有 IOPV 数据时生效）
DISCOUNT_THRESHOLD = -0.50   # 折价率预警线 (%)（有 IOPV 数据时生效）
PCT_THRESHOLD = 1.50         # 涨跌幅异动预警线 (%)（无 IOPV 数据时生效）
MIN_TURNOVER = 100_000_000   # 最小成交额门槛 (1亿元)
MIN_NET_FLOW = 50_000_000    # 显著净申赎提示门槛 (5000万元)
# =================================================

RAW_BARK_URL = os.environ.get("BARK_URL", "").strip()
IS_MANUAL_RUN = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
HISTORY_FILE = "shares_history.json"
MAX_HISTORY_DATES = 10       # 每个交易所最多保留最近 10 个统计日的份额记录

# 攻防阵营定义（未列出的代码会自动按名称关键词归类）
CAMP_BY_CODE = {
    # 进攻：高弹性成长、中小盘、科技、券商
    "159915": "attack",
    "588000": "attack",
    "512480": "attack",
    "512880": "attack",
    "512100": "attack",
    # 防守：红利、低波、银行、黄金避险
    "510880": "defense",
    "512890": "defense",
    "512800": "defense",
    "518880": "defense",
    # 核心宽基：大盘底盘风向
    "510300": "core",
    "563360": "core",
    "510500": "core",
    "510050": "core",
    # 跨境观察：港美股独立走势
    "513180": "cross",
    "513050": "cross",
    "513100": "cross",
    # 独立赛道
    "512010": "other",
}

CAMP_META = {
    "attack":  {"label": "进攻", "title": "🔥 进攻阵营", "desc": "成长 / 科技 / 券商 / 中小盘", "color": "#dc2626", "bg": "#fef2f2"},
    "defense": {"label": "防守", "title": "🛡️ 防守阵营", "desc": "红利 / 低波 / 银行 / 黄金",   "color": "#2563eb", "bg": "#eff6ff"},
    "core":    {"label": "宽基", "title": "⚖️ 核心宽基", "desc": "大盘底盘风向",               "color": "#475569", "bg": "#f8fafc"},
    "cross":   {"label": "跨境", "title": "🌏 跨境观察", "desc": "港股 / 美股独立参考",        "color": "#7c3aed", "bg": "#f5f3ff"},
    "other":   {"label": "其他", "title": "🧩 独立赛道", "desc": "医药等独立轮动行业",         "color": "#0d9488", "bg": "#f0fdfa"},
}

CAMP_ORDER = ["attack", "defense", "core", "cross", "other"]


def classify_camp(code: str, name: str) -> str:
    code_s = str(code).strip()
    if code_s in CAMP_BY_CODE:
        return CAMP_BY_CODE[code_s]
    name_s = str(name)
    if is_cross_border_etf(code_s, name_s):
        return "cross"
    if any(k in name_s for k in ("红利", "低波", "银行", "黄金", "国债", "政金债", "短融", "货币", "高股息", "公用", "电力", "煤炭")):
        return "defense"
    if any(k in name_s for k in ("创业板", "科创", "半导体", "芯片", "证券", "券商", "科技", "人工", "AI", "军工", "新能源", "电池", "光伏", "计算机", "通信", "游戏", "传媒", "软件", "中证1000", "中证2000", "机器人", "算力")):
        return "attack"
    if any(k in name_s for k in ("沪深300", "上证50", "A500", "A50", "中证500", "MSCI")):
        return "core"
    return "other"


def format_amount(val: float) -> str:
    val_abs = abs(val)
    if val_abs >= 1e8:
        return f"{val / 1e8:g}亿元"
    if val_abs >= 1e4:
        return f"{val / 1e4:g}万元"
    return f"{val:g}元"


def format_yi_signed(val: float) -> str:
    if abs(val) >= 1e8:
        return f"{val / 1e8:+.2f}亿"
    if abs(val) >= 1e4:
        return f"{val / 1e4:+.0f}万"
    return f"{val:+.0f}元"


def format_shares_signed(val: float) -> str:
    if abs(val) >= 1e8:
        return f"{val / 1e8:+.2f}亿份"
    if abs(val) >= 1e4:
        return f"{val / 1e4:+.0f}万份"
    return f"{val:+.0f}份"


def is_cross_border_etf(code: str, name: str) -> bool:
    keywords = ("纳指", "恒生", "中概", "标普", "日经", "海外", "德国", "法国", "越南", "印度", "美国", "亚太", "港股")
    code_s = str(code).strip()
    return code_s.startswith("513") or code_s == "159920" or any(k in str(name) for k in keywords)


def normalize_date_str(val) -> str:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return ""
    s = str(val).strip()
    m = re.search(r"(\d{4})[-/年]?(\d{2})[-/月]?(\d{2})", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return ""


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


# ================= 历史份额持久化 =================

def load_shares_history() -> dict:
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                data.setdefault("sse", {})
                data.setdefault("szse", {})
                data.setdefault("meta", {})
                return data
        except Exception as e:
            print(f"读取 {HISTORY_FILE} 失败，将重新初始化: {e}")
    return {"sse": {}, "szse": {}, "meta": {}}


def trim_history(history: dict):
    for exch in ("sse", "szse"):
        dates = sorted(history.get(exch, {}).keys())
        if len(dates) > MAX_HISTORY_DATES:
            for d in dates[:-MAX_HISTORY_DATES]:
                history[exch].pop(d, None)


def save_shares_history(history: dict):
    trim_history(history)
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, separators=(",", ":"))
    print(f"份额记录已保存至 {HISTORY_FILE}（SSE {len(history.get('sse', {}))} 天, SZSE {len(history.get('szse', {}))} 天）")


def snapshots_are_identical(snap_a: dict, snap_b: dict) -> bool:
    """判断两份份额快照是否完全未更新，避免假期/未发布时写入假零变动"""
    common = [c for c in snap_a if c in snap_b and snap_a[c] > 0 and snap_b[c] > 0]
    if len(common) < 5:
        return False
    same = sum(1 for c in common if abs(snap_a[c] - snap_b[c]) < 1.0)
    return (same / len(common)) >= 0.995


def normalize_to_shares(raw_map: dict, price_map: dict, declared_unit: str = "", label: str = "") -> dict:
    """将交易所返回的原始份额统一换算为「份」，并通过大盘ETF规模做安全校验"""
    if not raw_map:
        return {}

    matched_aum = []
    for code, val in raw_map.items():
        price = price_map.get(code)
        if price and price > 0 and val and val > 0:
            matched_aum.append(val * price)

    if len(matched_aum) < 3:
        factor = 10000.0 if declared_unit == "wan" else (1e8 if declared_unit == "yi" else 1.0)
        print(f"[{label}] 匹配价格样本较少 ({len(matched_aum)})，按声明单位 {declared_unit or 'share'} (x{factor:g}) 处理")
        return {c: round(v * factor, 2) for c, v in raw_map.items() if v > 0}

    matched_aum.sort(reverse=True)
    top3 = matched_aum[:min(3, len(matched_aum))]
    top3_median = top3[len(top3) // 2]

    factor = None
    if 1e9 <= top3_median <= 1e13:
        factor = 1.0
        unit_name = "份"
    elif 1e5 <= top3_median < 5e8:
        factor = 10000.0
        unit_name = "万份"
    elif 10 <= top3_median < 1e5:
        factor = 1e8
        unit_name = "亿份"
    else:
        print(f"[{label}] 警告：头部 ETF 估算规模异常 (top3_median={top3_median:.2f})，放弃本次入库以防单位错误")
        return {}

    print(f"[{label}] 单位校验通过：识别为「{unit_name}」(x{factor:g})，头部估算规模约 {top3_median * factor / 1e8:.1f} 亿")
    return {c: round(v * factor, 2) for c, v in raw_map.items() if v > 0}


# ================= 上交所 / 深交所份额采集 =================

def fetch_sse_shares_for_date(date_dash: str, price_map: dict) -> tuple[str, dict]:
    """拉取上交所某日 ETF 总份额（优先 AKShare，失败后直连上交所公开接口）"""
    date_compact = date_dash.replace("-", "")
    raw_map = {}
    actual_date = ""

    # 方式 1：AKShare
    if hasattr(ak, "fund_etf_scale_sse"):
        try:
            df = ak.fund_etf_scale_sse(date=date_compact)
            if df is not None and not df.empty:
                cols = list(df.columns)
                code_col = next((c for c in cols if "代码" in str(c)), None)
                share_col = next((c for c in cols if "份额" in str(c) or "规模" in str(c)), None)
                date_col = next((c for c in cols if "日期" in str(c)), None)
                if code_col and share_col:
                    for _, row in df.iterrows():
                        code_m = re.search(r"(\d{6})", str(row[code_col]))
                        if not code_m:
                            continue
                        code = code_m.group(1)
                        val_s = str(row[share_col]).replace(",", "").strip()
                        try:
                            val = float(val_s)
                        except ValueError:
                            continue
                        if val > 0:
                            raw_map[code] = val
                        if date_col and not actual_date:
                            actual_date = normalize_date_str(row[date_col])
                    if raw_map:
                        print(f"[SSE] AKShare 获取 {actual_date or date_dash} 共 {len(raw_map)} 只 ETF（列: {share_col}）")
                        declared = "yi" if "亿" in str(share_col) else ("wan" if "万" in str(share_col) else "")
                        return (actual_date or date_dash), normalize_to_shares(raw_map, price_map, declared, "SSE")
        except Exception as e:
            print(f"[SSE] AKShare {date_dash} 失败: {e}")

    # 方式 2：直连上交所公开接口
    url = "https://query.sse.com.cn/commonQuery.do"
    params = {
        "sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
        "STAT_DATE": date_dash,
        "isPagination": "true",
        "pageHelp.pageSize": "2000",
        "pageHelp.pageNo": "1",
        "pageHelp.beginPage": "1",
        "pageHelp.endPage": "1",
    }
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": "https://www.sse.com.cn/",
        "Accept": "application/json, text/javascript, */*; q=0.01",
    }
    try:
        resp = requests.get(url, params=params, headers=headers, timeout=15)
        resp.raise_for_status()
        payload = resp.json()
        rows = (payload.get("pageHelp") or {}).get("data") or payload.get("result") or []
        for item in rows:
            code_raw = str(item.get("SEC_CODE", "")).strip()
            code_m = re.search(r"(\d{6})", code_raw)
            if not code_m:
                continue
            code = code_m.group(1)
            vol_raw = str(item.get("TOT_VOL", "")).replace(",", "").strip()
            try:
                val = float(vol_raw)
            except ValueError:
                continue
            if val > 0:
                raw_map[code] = val
            if not actual_date and item.get("STAT_DATE"):
                actual_date = normalize_date_str(item.get("STAT_DATE"))
        if raw_map:
            print(f"[SSE] 直连获取 {actual_date or date_dash} 共 {len(raw_map)} 只 ETF")
            return (actual_date or date_dash), normalize_to_shares(raw_map, price_map, "wan", "SSE")
    except Exception as e:
        print(f"[SSE] 直连 {date_dash} 失败: {e}")

    return "", {}


def sync_sse_history(history: dict, price_map: dict, now_bjt: datetime.datetime) -> bool:
    """回溯最近 12 天，确保至少拥有最新 2 个公开日的上交所份额数据"""
    sse_store = history.setdefault("sse", {})
    had_two = len(sse_store) >= 2
    found_new = False
    found_dates = set()

    for offset in range(0, 12):
        d = (now_bjt - datetime.timedelta(days=offset)).date()
        if d.weekday() >= 5:
            continue
        date_dash = d.strftime("%Y-%m-%d")
        if date_dash in sse_store and had_two and offset > 0:
            # 已有该日记录且历史够两天，无需重复向后扫太多
            found_dates.add(date_dash)
            if len(found_dates) >= 2:
                break
            continue

        actual_date, snap = fetch_sse_shares_for_date(date_dash, price_map)
        if snap and actual_date:
            prev_keys = sorted(k for k in sse_store.keys() if k < actual_date)
            if actual_date not in sse_store:
                if prev_keys and snapshots_are_identical(snap, sse_store[prev_keys[-1]]):
                    print(f"[SSE] {actual_date} 与 {prev_keys[-1]} 份额完全相同，跳过重复写入")
                else:
                    sse_store[actual_date] = snap
                    found_new = True
                    print(f"[SSE] 已新增 {actual_date} 份额快照（{len(snap)} 只）")
            found_dates.add(actual_date)
            if len(found_dates) >= 2 and had_two:
                break
            if len(sse_store) >= 2 and offset >= 3 and len(found_dates) >= 2:
                break
        time.sleep(0.5)

    history.setdefault("meta", {})["sse_status"] = (
        "ok" if len(sse_store) >= 2 else ("init" if len(sse_store) == 1 else "unavailable")
    )
    return found_new


def fetch_szse_shares_latest(price_map: dict) -> tuple[str, dict]:
    """拉取深交所最新 ETF 份额快照（CATALOGID=1945）"""
    url = "https://www.szse.cn/api/report/ShowReport/data"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": "https://www.szse.cn/market/product/list/etfList/index.html",
        "X-Request-Type": "ajax",
        "X-Requested-With": "XMLHttpRequest",
    }
    raw_map = {}
    declared_unit = ""
    actual_date = ""

    try:
        for page in range(1, 20):
            params = {
                "SHOWTYPE": "JSON",
                "CATALOGID": "1945",
                "TABKEY": "tab1",
                "PAGENO": str(page),
                "random": str(random.random()),
            }
            resp = requests.get(url, params=params, headers=headers, timeout=15)
            resp.raise_for_status()
            payload = resp.json()
            if not payload or not isinstance(payload, list):
                break
            tab = payload[0]
            meta = tab.get("metadata") or {}
            cols = meta.get("cols") or {}
            if not declared_unit and isinstance(cols, dict):
                col_text = str(cols.get("dqgm", "")) + " " + " ".join(
                    str(v) for k, v in cols.items() if "规模" in str(v) or "份额" in str(v)
                )
                if "亿" in col_text:
                    declared_unit = "yi"
                elif "万" in col_text:
                    declared_unit = "wan"
                elif "份" in col_text:
                    declared_unit = "share"

            if not actual_date and meta.get("subname"):
                actual_date = normalize_date_str(meta.get("subname"))

            rows = tab.get("data") or []
            if not rows:
                break

            for item in rows:
                # 在常见字段中提取 6 位深市 ETF 代码
                code = ""
                for key in ("sys_key", "jjdm", "证券代码", "基金代码"):
                    raw_c = re.sub(r"<[^>]+>", "", str(item.get(key, "")))
                    m = re.search(r"\b(1[568]\d{4})\b", raw_c)
                    if m:
                        code = m.group(1)
                        break
                if not code:
                    continue

                vol_raw = re.sub(r"<[^>]+>", "", str(item.get("dqgm", ""))).replace(",", "").strip()
                try:
                    val = float(vol_raw)
                except ValueError:
                    continue
                if val > 0:
                    raw_map[code] = val

            page_count = int(meta.get("pagecount") or 1)
            if page >= page_count:
                break
            time.sleep(0.3)

        if raw_map:
            print(f"[SZSE] 获取最新份额快照共 {len(raw_map)} 只 ETF（声明单位: {declared_unit or 'auto'}）")
            return actual_date, normalize_to_shares(raw_map, price_map, declared_unit, "SZSE")
    except Exception as e:
        print(f"[SZSE] 直连获取失败: {e}")

    return "", {}


def guess_szse_stat_date(now_bjt: datetime.datetime) -> str:
    """深交所列表若不返回统计日期：交易日 15:00 后记为当日，否则回退上一工作日"""
    d = now_bjt.date()
    if d.weekday() < 5 and now_bjt.time() >= datetime.time(15, 0):
        return d.strftime("%Y-%m-%d")
    d -= datetime.timedelta(days=1)
    while d.weekday() >= 5:
        d -= datetime.timedelta(days=1)
    return d.strftime("%Y-%m-%d")


def sync_szse_history(history: dict, price_map: dict, now_bjt: datetime.datetime) -> bool:
    szse_store = history.setdefault("szse", {})
    actual_date, snap = fetch_szse_shares_latest(price_map)
    found_new = False

    if snap:
        stat_date = actual_date or guess_szse_stat_date(now_bjt)
        prev_dates = sorted(szse_store.keys())
        if prev_dates and snapshots_are_identical(snap, szse_store[prev_dates[-1]]):
            print(f"[SZSE] 最新快照与 {prev_dates[-1]} 完全相同，暂未检测到更新")
        else:
            if stat_date not in szse_store:
                found_new = True
            szse_store[stat_date] = snap
            print(f"[SZSE] 已保存 {stat_date} 份额快照（{len(snap)} 只）")

    history.setdefault("meta", {})["szse_status"] = (
        "ok" if len(szse_store) >= 2 else ("init" if len(szse_store) == 1 else "unavailable")
    )
    return found_new


def get_etf_share_info(code: str, ref_price: float, history: dict) -> dict:
    """提取某只 ETF 最近两个可用统计日的份额变化与估算净申赎金额"""
    exch = "sse" if str(code).strip().startswith("5") else "szse"
    store = history.get(exch, {})
    dates = sorted(store.keys(), reverse=True)
    matched = [(d, store[d][code]) for d in dates if code in store[d] and store[d][code] > 0]

    if not matched:
        return {"status": "none", "exch": exch}
    if len(matched) == 1:
        return {
            "status": "init",
            "exch": exch,
            "curr_date": matched[0][0],
            "curr_shares": matched[0][1],
            "prev_date": "",
            "delta_shares": None,
            "net_flow": None,
        }

    curr_date, curr_shares = matched[0]
    prev_date, prev_shares = matched[1]
    delta_shares = curr_shares - prev_shares
    net_flow = delta_shares * ref_price if (ref_price and ref_price > 0) else None
    return {
        "status": "ok",
        "exch": exch,
        "curr_date": curr_date,
        "prev_date": prev_date,
        "curr_shares": curr_shares,
        "delta_shares": delta_shares,
        "net_flow": net_flow,
    }


# ================= 行情拉取与推送 =================

def fetch_etf_data():
    """优先东方财富，海外 IP 受限时自动切换新浪财经"""
    try:
        print("尝试拉取东方财富 ETF 数据...")
        df = ak.fund_etf_spot_em()
        df["代码"] = df["代码"].astype(str).str.strip().str.zfill(6)
        return df, "eastmoney"
    except Exception as e:
        print(f"东方财富接口不可用 ({e})，自动切换至新浪财经...")

    for i in range(3):
        try:
            df = ak.fund_etf_category_sina(symbol="ETF基金")
            df["代码"] = df["代码"].astype(str).str.replace(r"^(sh|sz)", "", regex=True).str.strip().str.zfill(6)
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


# ================= 网页渲染模块 =================

def build_plain_hint(
    *,
    has_row_iopv: bool,
    prem: float,
    pct: float,
    turnover: float,
    cross_border: bool,
    min_t_label: str,
    net_flow,
    share_same_day: bool,
) -> tuple[str, str]:
    """返回 (标签HTML, 一句话白话解读)"""
    if turnover < MIN_TURNOVER:
        return "", f"成交不足 {min_t_label}，参考意义较弱"

    # 若盘后份额日期与当前行情日一致，优先识别「真流入 vs 假热闹」
    if share_same_day and net_flow is not None:
        if pct >= 0.8 and net_flow <= -MIN_NET_FLOW:
            return '<span class="tag warn">警惕假热闹</span>', "价涨但份额净赎回，可能有大资金逢高兑现"
        if pct >= 0.8 and net_flow >= MIN_NET_FLOW:
            return '<span class="tag hot">真金白银流入</span>', "价格上涨且份额净申购，场内外买气同步"
        if pct <= -0.8 and net_flow >= MIN_NET_FLOW:
            return '<span class="tag buy">越跌越买</span>', "价格下跌但份额逆势净申购，有资金低位承接"
        if pct <= -0.8 and net_flow <= -MIN_NET_FLOW:
            return '<span class="tag cold">资金撤离</span>', "价格下跌且份额净赎回，短期卖压共振"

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


def build_camp_panel_html(rows_data: list) -> tuple[str, str]:
    """构建「一屏看懂今天资金在进攻还是防守」卡片，并返回给 Bark 用的简短结论"""
    buckets = {k: [] for k in CAMP_ORDER}
    for item in rows_data:
        buckets[item["camp"]].append(item)

    def camp_stats(items: list) -> dict:
        if not items:
            return {"count": 0, "avg_pct": None, "turnover": 0.0, "net_flow": None, "leader": None}
        pcts = [x["pct"] for x in items if x["pct"] is not None]
        avg_pct = sum(pcts) / len(pcts) if pcts else None
        turnover = sum(x["turnover"] for x in items)
        flows = [x["net_flow"] for x in items if x["net_flow"] is not None]
        net_flow = sum(flows) if flows else None
        leader = max(items, key=lambda x: x["pct"] if x["pct"] is not None else -999)
        return {"count": len(items), "avg_pct": avg_pct, "turnover": turnover, "net_flow": net_flow, "leader": leader}

    atk = camp_stats(buckets["attack"])
    dfn = camp_stats(buckets["defense"])
    core = camp_stats(buckets["core"])
    cross = camp_stats(buckets["cross"])

    if atk["avg_pct"] is None or dfn["avg_pct"] is None:
        return (
            '<div class="camp-card"><div class="camp-title">🧭 攻防风向标</div>'
            '<div class="camp-sub">当前关注池未同时包含进攻与防守代表 ETF，暂无法对比攻防强弱。</div></div>',
            "",
        )

    diff = atk["avg_pct"] - dfn["avg_pct"]
    # 将差值映射到 [15%, 85%] 进度条区间
    atk_width = max(15.0, min(85.0, 50.0 + (diff / 2.5) * 35.0))
    dfn_width = 100.0 - atk_width

    if diff >= 0.50:
        verdict = "偏进攻（成长/弹性领跑）"
        verdict_color = "#dc2626"
        verdict_bg = "#fef2f2"
        verdict_icon = "🔥"
        verdict_hint = "今天资金更愿意博高弹性方向，风险偏好偏高。"
    elif diff <= -0.50:
        verdict = "偏防守（红利/避险抗跌）"
        verdict_color = "#2563eb"
        verdict_bg = "#eff6ff"
        verdict_icon = "🛡️"
        verdict_hint = "今天资金偏好稳健与避险，注意追高弹性板块的风险。"
    else:
        verdict = "攻守均衡（震荡分化）"
        verdict_color = "#475569"
        verdict_bg = "#f1f5f9"
        verdict_icon = "⚖️"
        verdict_hint = "进攻与防守拉开差距不大，市场处于存量轮动或观望。"

    def flow_line(s: dict) -> str:
        if s["net_flow"] is None:
            return "份额净申赎：待更新"
        c = "#d93025" if s["net_flow"] > 0 else ("#188038" if s["net_flow"] < 0 else "#475569")
        return f'最新份额估算：<strong style="color:{c};">{format_yi_signed(s["net_flow"])}</strong>'

    def pct_span(v) -> str:
        if v is None:
            return "--"
        c = "#d93025" if v > 0 else ("#188038" if v < 0 else "#334155")
        return f'<strong style="color:{c};">{v:+.2f}%</strong>'

    def leader_line(s: dict) -> str:
        if not s["leader"] or s["leader"]["pct"] is None:
            return ""
        return f'领跑：{html_lib.escape(s["leader"]["name"])} ({s["leader"]["pct"]:+.2f}%)'

    mini_pills = []
    for label, st in (("⚖️ 核心宽基", core), ("🌏 跨境观察", cross)):
        if st["count"] > 0:
            fl = f" | 份额 {format_yi_signed(st['net_flow'])}" if st["net_flow"] is not None else ""
            mini_pills.append(
                f'<div class="mini-pill">{label}（{st["count"]}只）：均涨 {pct_span(st["avg_pct"])} · 成交 {st["turnover"]/1e8:.1f}亿{fl}</div>'
            )
    pills_html = f'<div class="mini-strip">{"".join(mini_pills)}</div>' if mini_pills else ""

    panel_html = f"""
    <div class="camp-card">
        <div class="camp-head">
            <div class="camp-title">🧭 一屏看懂：今天资金在「进攻」还是「防守」？</div>
            <div class="verdict-badge" style="color:{verdict_color};background:{verdict_bg};">{verdict_icon} {verdict}</div>
        </div>
        <div class="camp-sub">{verdict_hint}（攻防均涨差值：<strong>{diff:+.2f}%</strong>）</div>
        <div class="balance-labels">
            <span style="color:#dc2626;">🔥 进攻均涨 {atk["avg_pct"]:+.2f}%</span>
            <span style="color:#2563eb;">防守均涨 {dfn["avg_pct"]:+.2f}% 🛡️</span>
        </div>
        <div class="balance-bar">
            <div class="bar-atk" style="width:{atk_width:.1f}%;"></div>
            <div class="bar-dfn" style="width:{dfn_width:.1f}%;"></div>
        </div>
        <div class="camp-grid">
            <div class="camp-box atk-box">
                <div class="cb-head">🔥 进攻阵营 <small>({atk["count"]}只)</small></div>
                <div class="cb-main">均涨跌 {pct_span(atk["avg_pct"])} · 成交 <strong>{atk["turnover"]/1e8:.1f}亿</strong></div>
                <div class="cb-meta">{flow_line(atk)}</div>
                <div class="cb-meta">{leader_line(atk)}</div>
            </div>
            <div class="camp-box dfn-box">
                <div class="cb-head">🛡️ 防守阵营 <small>({dfn["count"]}只)</small></div>
                <div class="cb-main">均涨跌 {pct_span(dfn["avg_pct"])} · 成交 <strong>{dfn["turnover"]/1e8:.1f}亿</strong></div>
                <div class="cb-meta">{flow_line(dfn)}</div>
                <div class="cb-meta">{leader_line(dfn)}</div>
            </div>
        </div>
        {pills_html}
    </div>"""

    bark_line = f"[攻防] {verdict_icon} {verdict}（进攻{atk['avg_pct']:+.2f}% vs 防守{dfn['avg_pct']:+.2f}%）"
    return panel_html, bark_line


def build_flow_rank_html(rows_data: list, history: dict) -> str:
    """构建「盘后真实净申赎 Top 3 / 净赎回 Top 3」模块"""
    with_flow = [x for x in rows_data if x["net_flow"] is not None]
    if not with_flow:
        sse_st = history.get("meta", {}).get("sse_status", "unknown")
        szse_st = history.get("meta", {}).get("szse_status", "unknown")
        if sse_st == "init" or szse_st == "init":
            msg = "已成功完成首日份额建档！交易所将在下一个交易日盘后公布新份额，届时会自动显示真实的净申购 / 净赎回金额。"
        else:
            msg = "暂未拉取到可对比的连续两天官方份额数据（可能交易所盘后尚未更新，或海外网络临时超时），将在 21:00 与次日 08:40 定时自动重试。"
        return f'<div class="flow-card"><div class="flow-title">🏦 盘后真实份额动向</div><div class="flow-empty">{msg}</div></div>'

    inflows = sorted([x for x in with_flow if x["net_flow"] > 0], key=lambda x: x["net_flow"], reverse=True)[:3]
    outflows = sorted([x for x in with_flow if x["net_flow"] < 0], key=lambda x: x["net_flow"])[:3]

    def fmt_list(items: list, color: str) -> str:
        if not items:
            return '<div class="flow-none">暂无</div>'
        out = []
        for x in items:
            date_tag = f'{x["curr_date"][5:]}' if x["curr_date"] else ""
            out.append(
                f'<div class="flow-item">'
                f'<span><strong>{html_lib.escape(x["name"])}</strong> <small class="code">{x["code"]} · {date_tag}</small></span>'
                f'<span style="color:{color};font-weight:bold;white-space:nowrap;">约 {format_yi_signed(x["net_flow"])}<br>'
                f'<small style="font-weight:normal;color:#64748b;">{format_shares_signed(x["delta_shares"])}</small></span>'
                f'</div>'
            )
        return "".join(out)

    # 统计对比日期范围说明
    sse_dates = sorted(history.get("sse", {}).keys())
    szse_dates = sorted(history.get("szse", {}).keys())
    parts = []
    if len(sse_dates) >= 2:
        parts.append(f"上交所 {sse_dates[-1]} 较 {sse_dates[-2]}")
    elif len(sse_dates) == 1:
        parts.append(f"上交所 {sse_dates[-1]}（首日建档）")
    if len(szse_dates) >= 2:
        parts.append(f"深交所 {szse_dates[-1]} 较 {szse_dates[-2]}")
    elif len(szse_dates) == 1:
        parts.append(f"深交所 {szse_dates[-1]}（首日建档）")
    date_desc = "；".join(parts)

    return f"""
    <div class="flow-card">
        <div class="flow-title">🏦 盘后真实份额动向（按估算净申赎金额排序）</div>
        <div class="flow-sub">官方披露对比：{date_desc}（金额为「份额增减 × 参考价」估算，红色=净申购流入，绿色=净赎回撤离）</div>
        <div class="flow-grid">
            <div class="flow-col">
                <div class="fc-head" style="color:#d93025;">🔥 真实净申购 Top 3</div>
                {fmt_list(inflows, "#d93025")}
            </div>
            <div class="flow-col">
                <div class="fc-head" style="color:#188038;">❄️ 真实净赎回 Top 3</div>
                {fmt_list(outflows, "#188038")}
            </div>
        </div>
    </div>"""


def build_summary_html(rows_data: list, alert_names: list, has_iopv: bool) -> str:
    total = len(rows_data)
    if total == 0:
        return "<p>暂未拉取到有效行情数据，请稍后刷新查看。</p>"

    valid_pct = [x for x in rows_data if x["pct"] is not None]
    up_cnt = sum(1 for x in valid_pct if x["pct"] > 0)
    down_cnt = sum(1 for x in valid_pct if x["pct"] < 0)
    flat_cnt = len(valid_pct) - up_cnt - down_cnt

    if valid_pct and up_cnt >= len(valid_pct) * 0.65:
        mood = "整体偏暖"
    elif valid_pct and down_cnt >= len(valid_pct) * 0.65:
        mood = "整体偏弱"
    else:
        mood = "涨跌分化"

    line1 = f"关注池共 <strong>{total}</strong> 只：红盘 <strong>{up_cnt}</strong> 只、绿盘 <strong>{down_cnt}</strong> 只（平盘 {flat_cnt} 只），{mood}。"

    parts2 = []
    if valid_pct:
        top_up = max(valid_pct, key=lambda x: x["pct"])
        top_down = min(valid_pct, key=lambda x: x["pct"])
        parts2.append(f"领涨 <strong>{html_lib.escape(top_up['name'])}</strong>（{top_up['pct']:+.2f}%）")
        parts2.append(f"领跌 <strong>{html_lib.escape(top_down['name'])}</strong>（{top_down['pct']:+.2f}%）")
    if rows_data:
        top_turn = max(rows_data, key=lambda x: x["turnover"])
        parts2.append(f"最活跃 <strong>{html_lib.escape(top_turn['name'])}</strong>（{top_turn['turnover']/1e8:.2f}亿）")
    line2 = "；".join(parts2) + "。" if parts2 else ""

    if alert_names:
        shown = "、".join(alert_names[:4])
        suffix = f" 等共 {len(alert_names)} 只" if len(alert_names) > 4 else f"（共 {len(alert_names)} 只）"
        line3 = f"⚠️ <strong>当前重点异动</strong>：{shown}{suffix}。"
    else:
        mode_note = "溢价/折价" if has_iopv else "放量涨跌"
        line3 = f"✅ <strong>当前重点异动</strong>：暂无触发{mode_note}预警的 ETF，盘面相对平稳。"

    return "".join(f"<p>{x}</p>" for x in (line1, line2, line3) if x)


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>场内 ETF 实时流向与攻防看板</title>
    <style>
        * { box-sizing: border-box; }
        body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #f3f5f9; color: #1e293b; margin: 0; padding: 12px; line-height: 1.5; }
        .container { max-width: 900px; margin: 0 auto; background: #fff; border-radius: 14px; padding: 16px; box-shadow: 0 2px 12px rgba(15,23,42,0.06); }
        h2 { margin: 0 0 4px 0; font-size: 20px; }
        .meta { color: #64748b; font-size: 12.5px; margin-bottom: 14px; }

        /* 攻防卡片 */
        .camp-card { border: 1px solid #e2e8f0; border-radius: 12px; padding: 14px; margin-bottom: 14px; background: #fafcff; }
        .camp-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px; }
        .camp-title { font-weight: 700; font-size: 15px; }
        .verdict-badge { padding: 3px 10px; border-radius: 999px; font-size: 12.5px; font-weight: 700; }
        .camp-sub { font-size: 12.5px; color: #475569; margin: 6px 0 10px 0; }
        .balance-labels { display: flex; justify-content: space-between; font-size: 12px; font-weight: 600; margin-bottom: 4px; }
        .balance-bar { display: flex; height: 10px; border-radius: 999px; overflow: hidden; background: #e2e8f0; margin-bottom: 12px; }
        .bar-atk { background: linear-gradient(90deg, #ef4444, #f97316); transition: width 0.3s; }
        .bar-dfn { background: linear-gradient(90deg, #60a5fa, #2563eb); transition: width 0.3s; }
        .camp-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
        .camp-box { border-radius: 10px; padding: 10px 12px; font-size: 12.5px; }
        .atk-box { background: #fef2f2; border: 1px solid #fecaca; }
        .dfn-box { background: #eff6ff; border: 1px solid #bfdbfe; }
        .cb-head { font-weight: 700; font-size: 13.5px; margin-bottom: 4px; }
        .cb-head small { font-weight: 400; color: #64748b; }
        .cb-main { margin-bottom: 3px; }
        .cb-meta { color: #475569; font-size: 12px; margin-top: 2px; }
        .mini-strip { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
        .mini-pill { background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 5px 10px; font-size: 12px; color: #334155; }

        /* 盘后真实份额动向卡片 */
        .flow-card { border: 1px solid #e2e8f0; border-radius: 12px; padding: 14px; margin-bottom: 14px; background: #fff; }
        .flow-title { font-weight: 700; font-size: 14.5px; }
        .flow-sub { font-size: 12px; color: #64748b; margin: 4px 0 10px 0; }
        .flow-empty { font-size: 12.5px; color: #64748b; margin-top: 6px; background: #f8fafc; padding: 10px; border-radius: 8px; }
        .flow-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
        .fc-head { font-size: 12.5px; font-weight: 700; margin-bottom: 6px; }
        .flow-item { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; font-size: 12.5px; padding: 6px 0; border-bottom: 1px dashed #f1f5f9; }
        .flow-item:last-child { border-bottom: none; }
        .flow-none { font-size: 12px; color: #94a3b8; }

        /* 概览与筛选 */
        .summary { background: #f0f6ff; border-left: 4px solid #2563eb; border-radius: 8px; padding: 9px 12px; margin-bottom: 12px; font-size: 13px; color: #1e293b; }
        .summary p { margin: 3px 0; }
        .filter-bar { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }
        .filter-btn { border: 1px solid #cbd5e1; background: #fff; color: #334155; border-radius: 999px; padding: 4px 12px; font-size: 12px; cursor: pointer; }
        .filter-btn.active { background: #1e293b; color: #fff; border-color: #1e293b; }

        /* 表格 */
        .table-wrap { overflow-x: auto; }
        table { width: 100%; border-collapse: collapse; font-size: 13.5px; min-width: 540px; }
        th, td { padding: 10px 6px; text-align: left; border-bottom: 1px solid #eef2f6; vertical-align: top; }
        th { color: #64748b; font-weight: 600; font-size: 12px; white-space: nowrap; }
        .code { color: #94a3b8; font-size: 11.5px; }
        .camp-chip { display: inline-block; padding: 1px 5px; border-radius: 4px; font-size: 10.5px; font-weight: 600; margin-left: 4px; vertical-align: middle; }
        .hint { color: #64748b; font-size: 11.5px; margin-top: 3px; line-height: 1.35; }
        .tag { display: inline-block; padding: 1px 5px; border-radius: 4px; font-size: 10.5px; color: #fff; margin-left: 4px; vertical-align: middle; }
        .hot { background: #dc2626; }
        .cold { background: #16a34a; }
        .warn { background: #d97706; }
        .buy { background: #0891b2; }

        /* 指南 */
        .guide { margin-top: 16px; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 10px; padding: 10px 14px; font-size: 12.5px; color: #475569; }
        .guide summary { cursor: pointer; font-weight: 700; color: #1e293b; outline: none; }
        .guide ul { margin: 8px 0 4px 0; padding-left: 18px; }
        .guide li { margin: 6px 0; }
        .note { margin-top: 8px; padding-top: 8px; border-top: 1px dashed #cbd5e1; color: #64748b; font-size: 12px; }

        @media (max-width: 600px) {
            .camp-grid, .flow-grid { grid-template-columns: 1fr; }
        }
    </style>
</head>
<body>
    <div class="container">
        <h2>📊 场内 ETF 实时流向与攻防看板</h2>
        <div class="meta">最后更新：__UPDATE_TIME__ | 行情源：__SOURCE_LABEL____SHARE_DATE_NOTE__</div>
        __CAMP_PANEL_HTML__
        __FLOW_RANK_HTML__
        <div class="summary">__SUMMARY_HTML__</div>
        __FILTER_BAR_HTML__
        <div class="table-wrap">
            <table>
                <thead>__THEAD_HTML__</thead>
                <tbody>__ROWS_HTML__</tbody>
            </table>
        </div>
        <details class="guide" open>
            <summary>💡 看不懂指标？30 秒大白话速览（点击可收起）</summary>
            <ul>
                <li><strong>进攻 vs 防守</strong>：比较进攻阵营（创业板、科创50、半导体、证券、中证1000）与防守阵营（红利、低波、银行、黄金）的<strong>平均涨跌幅差值</strong>。进攻明显跑赢说明风险偏好偏高；防守更抗跌说明资金偏好避险求稳。</li>
                <li><strong>盘后真实份额增减 / 估算净申赎</strong>：来自上交所/深交所盘后官方披露的真实基金份额变化，再乘以参考价估算出资金净流入/流出金额。<strong>这才是区分“盘中假热闹”和“大资金真申购”的关键</strong>（盘中期间展示的是上一统计日的披露结果，注意核对列内小字日期）。</li>
                <li><strong>警惕假热闹 / 越跌越买</strong>（统计日与当前行情日一致时自动标注）：大涨但份额减少 = 警惕有人逢高赎回；下跌但份额大增 = 有资金逆势低位承接。</li>
                <li><strong>IOPV 与实时溢价率</strong>：IOPV 是盘中参考“实际值”，<strong>红色 + 号（溢价）</strong>表示买价贵了（跨境 ETF 尤其要当心高溢价），<strong>绿色 - 号（折价）</strong>表示卖价便宜了。</li>
                <li><strong>放量预警门槛</strong>：成交额 ≥ <strong>__MIN_T_LABEL__</strong> 且溢价 ≥ <strong>+__PREM_TH__%</strong> / 折价 ≤ <strong>__DISC_TH__%</strong>（无 IOPV 时按涨跌 <strong>±__PCT_TH__%</strong>）。</li>
            </ul>
            <div class="note">
                提示：所有盘中指标反映场内买卖情绪，真实份额变动以交易所盘后/次日开盘前披露为准。本页面仅作个人行情观察参考，不构成任何投资建议。
            </div>
        </details>
    </div>
    <script>
        function filterCamp(camp, btn) {
            document.querySelectorAll('.filter-btn').forEach(function(b) { b.classList.remove('active'); });
            btn.classList.add('active');
            document.querySelectorAll('tbody tr').forEach(function(tr) {
                tr.style.display = (camp === 'all' || tr.getAttribute('data-camp') === camp) ? '' : 'none';
            });
        }
    </script>
</body>
</html>"""


def generate_html(df: pd.DataFrame, update_time: str, today_date: str, source: str, has_iopv: bool, history: dict) -> tuple[str, list]:
    """生成完整网页看板，同时返回给 Bark 复盘用的攻防摘要与行数据"""
    min_t_label = format_amount(MIN_TURNOVER)
    sort_col = "实时溢价率" if has_iopv else "涨跌幅"
    df_sorted = df.sort_values(by=sort_col, ascending=False, na_position="last")

    rows_data = []
    rows_html = ""
    alert_names = []
    camp_counts = {k: 0 for k in CAMP_ORDER}

    for _, r in df_sorted.iterrows():
        code_str = str(r["代码"]).strip()
        raw_name = str(r["名称"])
        safe_name = html_lib.escape(raw_name)
        camp = classify_camp(code_str, raw_name)
        camp_counts[camp] += 1
        cm = CAMP_META[camp]
        cross_border = is_cross_border_etf(code_str, raw_name)

        pct = float(r["涨跌幅"]) if pd.notna(r["涨跌幅"]) else None
        price = float(r["最新价"]) if pd.notna(r["最新价"]) else None
        prev_close = float(r["昨收"]) if ("昨收" in r and pd.notna(r["昨收"])) else None
        ref_price = price if (price and price > 0) else (prev_close if (prev_close and prev_close > 0) else 0.0)
        turnover = float(r["成交额"]) if pd.notna(r["成交额"]) else 0.0
        turnover_yi = turnover / 1e8

        iopv = r["IOPV实时估值"]
        prem = r["实时溢价率"]
        has_row_iopv = bool(has_iopv and pd.notna(iopv) and iopv > 0 and pd.notna(prem))

        share_info = get_etf_share_info(code_str, ref_price, history)
        share_same_day = bool(share_info["status"] == "ok" and share_info["curr_date"] == today_date)

        badge, hint_text = build_plain_hint(
            has_row_iopv=has_row_iopv,
            prem=float(prem) if has_row_iopv else 0.0,
            pct=pct if pct is not None else 0.0,
            turnover=turnover,
            cross_border=cross_border,
            min_t_label=min_t_label,
            net_flow=share_info.get("net_flow"),
            share_same_day=share_same_day,
        )

        if badge:
            if has_row_iopv and not (share_same_day and ("假热闹" in badge or "越跌越买" in badge or "真金白银" in badge or "资金撤离" in badge)):
                alert_names.append(f"{safe_name}（溢价 {float(prem):+.2f}%）")
            elif pct is not None:
                alert_names.append(f"{safe_name}（涨跌 {pct:+.2f}%）")

        rows_data.append({
            "code": code_str,
            "name": raw_name,
            "camp": camp,
            "pct": pct,
            "price": price,
            "turnover": turnover,
            "curr_date": share_info.get("curr_date", ""),
            "prev_date": share_info.get("prev_date", ""),
            "delta_shares": share_info.get("delta_shares"),
            "net_flow": share_info.get("net_flow"),
        })

        # 份额列 HTML
        if share_info["status"] == "ok" and share_info["delta_shares"] is not None:
            nf = share_info["net_flow"]
            ds = share_info["delta_shares"]
            sc = "#d93025" if ds > 0 else ("#188038" if ds < 0 else "#64748b")
            nf_text = f"约 {format_yi_signed(nf)}" if nf is not None else format_shares_signed(ds)
            sub_date = share_info["curr_date"][5:] if share_info["curr_date"] else ""
            share_td = (
                f'<td style="color:{sc};font-weight:600;white-space:nowrap;">{nf_text}'
                f'<br><small style="font-weight:normal;color:#64748b;">{format_shares_signed(ds)} · {sub_date}</small></td>'
            )
        elif share_info["status"] == "init":
            share_td = f'<td style="color:#94a3b8;font-size:12px;">首日建档<br><small>{share_info["curr_date"][5:]}</small></td>'
        else:
            share_td = '<td style="color:#94a3b8;font-size:12px;">待更新</td>'

        pct_color = "#d93025" if (pct is not None and pct > 0) else ("#188038" if (pct is not None and pct < 0) else "#333")
        price_text = f"{price:.3f}" if price is not None else "--"
        pct_text = f"{pct:+.2f}%" if pct is not None else "--"
        camp_chip = f'<span class="camp-chip" style="color:{cm["color"]};background:{cm["bg"]};">{cm["label"]}</span>'
        name_td = f'<td><strong>{safe_name}</strong>{camp_chip}<br><span class="code">{html_lib.escape(code_str)}</span> {badge}<div class="hint">{hint_text}</div></td>'

        if has_iopv:
            if has_row_iopv:
                prem_f = float(prem)
                prem_text = f"{prem_f:+.2f}%"
                prem_color = "#d93025" if prem_f >= PREMIUM_THRESHOLD else ("#188038" if prem_f <= DISCOUNT_THRESHOLD else "#333")
                iopv_sub = f'<small style="color:#94a3b8;font-weight:normal;">估 {float(iopv):.3f}</small>'
            else:
                prem_text = "--"
                prem_color = "#94a3b8"
                iopv_sub = '<small style="color:#94a3b8;font-weight:normal;">--</small>'

            rows_html += f"""
            <tr data-camp="{camp}">
                {name_td}
                <td style="color:{prem_color};font-weight:bold;white-space:nowrap;">{prem_text}<br>{iopv_sub}</td>
                <td style="color:{pct_color};white-space:nowrap;">{price_text}<br><small>{pct_text}</small></td>
                <td style="white-space:nowrap;">{turnover_yi:.2f}亿</td>
                {share_td}
            </tr>"""
        else:
            amp_text = f"{r['日内振幅']:.2f}%" if pd.notna(r["日内振幅"]) else "--"
            low_v = r.get("最低")
            high_v = r.get("最高")
            range_text = f"{low_v:.3f}-{high_v:.3f}" if (pd.notna(low_v) and pd.notna(high_v) and low_v > 0) else ""
            rows_html += f"""
            <tr data-camp="{camp}">
                {name_td}
                <td style="color:{pct_color};font-weight:bold;white-space:nowrap;">{price_text}<br><small>{pct_text}</small></td>
                <td style="white-space:nowrap;">{amp_text}<br><small style="color:#94a3b8;">{range_text}</small></td>
                <td style="white-space:nowrap;">{turnover_yi:.2f}亿</td>
                {share_td}
            </tr>"""

    if has_iopv:
        thead_html = "<tr><th>ETF 名称 & 解读</th><th>溢价率 / IOPV</th><th>现价 / 涨跌</th><th>成交额</th><th>盘后份额变动</th></tr>"
    else:
        thead_html = "<tr><th>ETF 名称 & 解读</th><th>现价 / 涨跌</th><th>振幅 / 区间</th><th>成交额</th><th>盘后份额变动</th></tr>"

    camp_panel_html, bark_camp_line = build_camp_panel_html(rows_data)
    flow_rank_html = build_flow_rank_html(rows_data, history)
    summary_html = build_summary_html(rows_data, alert_names, has_iopv)

    filter_btns = [f'<button class="filter-btn active" onclick="filterCamp(\'all\', this)">全部 ({len(rows_data)})</button>']
    for k in CAMP_ORDER:
        if camp_counts[k] > 0:
            filter_btns.append(
                f'<button class="filter-btn" onclick="filterCamp(\'{k}\', this)">{CAMP_META[k]["label"]} ({camp_counts[k]})</button>'
            )
    filter_bar_html = f'<div class="filter-bar">{"".join(filter_btns)}</div>'

    source_map = {
        "eastmoney": "东方财富",
        "sina+tencent": "新浪财经 + 腾讯IOPV",
        "sina": "新浪财经（备用源）",
    }
    sse_dates = sorted(history.get("sse", {}).keys())
    share_date_note = f" | 份额最新：{sse_dates[-1]}" if sse_dates else ""

    html_doc = (
        HTML_TEMPLATE
        .replace("__UPDATE_TIME__", update_time)
        .replace("__SOURCE_LABEL__", source_map.get(source, source))
        .replace("__SHARE_DATE_NOTE__", share_date_note)
        .replace("__CAMP_PANEL_HTML__", camp_panel_html)
        .replace("__FLOW_RANK_HTML__", flow_rank_html)
        .replace("__SUMMARY_HTML__", summary_html)
        .replace("__FILTER_BAR_HTML__", filter_bar_html)
        .replace("__THEAD_HTML__", thead_html)
        .replace("__ROWS_HTML__", rows_html)
        .replace("__MIN_T_LABEL__", min_t_label)
        .replace("__PREM_TH__", f"{PREMIUM_THRESHOLD:.2f}")
        .replace("__DISC_TH__", f"{DISCOUNT_THRESHOLD:.2f}")
        .replace("__PCT_TH__", f"{PCT_THRESHOLD:.2f}")
    )

    with open("index.html", "w", encoding="utf-8") as f:
        f.write(html_doc)
    print(f"网页 index.html 生成成功！（含IOPV: {has_iopv}）")
    return bark_camp_line, rows_data


def send_shares_recap_bark(now_str: str, bark_camp_line: str, rows_data: list, history: dict, force: bool):
    """盘后份额更新成功后，推送一条简洁的真实净申赎复盘"""
    with_flow = [x for x in rows_data if x["net_flow"] is not None]
    if not with_flow:
        if force:
            send_bark(f"ℹ️ ETF 份额同步完成 ({now_str})", "已完成本次检查（可能处于首日建档或交易所暂未发布新数据），请打开网页看板查看详情。")
        return

    sse_dates = sorted(history.get("sse", {}).keys())
    szse_dates = sorted(history.get("szse", {}).keys())
    marker = f"sse:{sse_dates[-1] if sse_dates else ''}|szse:{szse_dates[-1] if szse_dates else ''}"
    meta = history.setdefault("meta", {})
    if not force and meta.get("last_notified_marker") == marker:
        print("该日期的盘后复盘已推送过，跳过重复发送。")
        return

    inflows = sorted([x for x in with_flow if x["net_flow"] > 0], key=lambda x: x["net_flow"], reverse=True)[:3]
    outflows = sorted([x for x in with_flow if x["net_flow"] < 0], key=lambda x: x["net_flow"])[:3]

    lines = []
    if bark_camp_line:
        lines.append(bark_camp_line)
    if inflows:
        lines.append("\n🔥 真实净申购 Top 3：")
        for x in inflows:
            lines.append(f"• {x['name']}({x['code']}) 约{format_yi_signed(x['net_flow'])} ({format_shares_signed(x['delta_shares'])})")
    if outflows:
        lines.append("\n❄️ 真实净赎回 Top 3：")
        for x in outflows:
            lines.append(f"• {x['name']}({x['code']}) 约{format_yi_signed(x['net_flow'])} ({format_shares_signed(x['delta_shares'])})")

    send_bark(f"🏦 ETF 盘后真实资金复盘 ({now_str})", "\n".join(lines))
    meta["last_notified_marker"] = marker


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["intraday", "shares", "all"], default="all")
    args = parser.parse_args()

    beijing_tz = datetime.timezone(datetime.timedelta(hours=8))
    now_bjt = datetime.datetime.now(beijing_tz)
    now_str = now_bjt.strftime("%Y-%m-%d %H:%M")
    today_date = now_bjt.strftime("%Y-%m-%d")

    history = load_shares_history()

    # 1. 拉取全市场行情（同时提供价格基准用于份额单位校验与金额估算）
    df, source = fetch_etf_data()
    for col in ["最新价", "涨跌幅", "成交额", "IOPV实时估值", "昨收", "最高", "最低"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    price_map = {}
    for _, row in df.iterrows():
        c = str(row["代码"]).strip()
        p = row.get("最新价")
        if pd.isna(p) or p <= 0:
            p = row.get("昨收")
        if pd.notna(p) and p > 0:
            price_map[c] = float(p)

    # 2. 按模式决定是否同步交易所真实份额
    new_share_found = False
    if args.mode in ("shares", "all"):
        sse_new = sync_sse_history(history, price_map, now_bjt)
        szse_new = sync_szse_history(history, price_map, now_bjt)
        new_share_found = sse_new or szse_new
        history.setdefault("meta", {})["last_sync"] = now_str
        save_shares_history(history)
    elif not os.path.exists(HISTORY_FILE):
        save_shares_history(history)

    # 3. 过滤关注池并补齐 IOPV
    if WATCHLIST:
        target_df = df[df["代码"].isin(WATCHLIST)].copy()
    else:
        target_df = df.sort_values(by="成交额", ascending=False).head(50).copy()

    target_df = target_df[target_df["最新价"].notna()].copy()
    if "IOPV实时估值" not in target_df.columns:
        target_df["IOPV实时估值"] = float("nan")

    if source == "sina":
        iopv_map = fetch_tencent_iopv(target_df["代码"].tolist())
        if iopv_map:
            def _match_iopv(row):
                val = iopv_map.get(str(row["代码"]).strip())
                price = row["最新价"]
                if val is not None and pd.notna(price) and price > 0 and 0.5 <= (val / price) <= 2.0:
                    return val
                return float("nan")

            target_df["IOPV实时估值"] = target_df.apply(_match_iopv, axis=1)
            if target_df["IOPV实时估值"].notna().any():
                source = "sina+tencent"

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
    bark_camp_line, rows_data = generate_html(target_df, now_str, today_date, source, has_iopv, history)

    # 4. 推送消息
    if args.mode == "shares":
        if new_share_found or IS_MANUAL_RUN:
            send_shares_recap_bark(now_str, bark_camp_line, rows_data, history, force=IS_MANUAL_RUN)
            save_shares_history(history)
        return

    # intraday / all 模式推送盘中异动
    alerts = []
    for _, row in target_df.iterrows():
        if pd.isna(row["成交额"]) or row["成交额"] < MIN_TURNOVER:
            continue
        code_str = str(row["代码"]).strip()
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
        body = (f"{bark_camp_line}\n\n" if bark_camp_line else "") + "\n\n".join(alerts[:8])
        send_bark(f"📊 ETF 异动提醒 ({now_str})", body)
    elif args.mode == "all" or IS_MANUAL_RUN:
        send_shares_recap_bark(now_str, bark_camp_line, rows_data, history, force=True)
        save_shares_history(history)


if __name__ == "__main__":
    main()
