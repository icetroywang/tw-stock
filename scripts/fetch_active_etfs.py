#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TW-Pro Active ETF Daily Holdings Scraper & Snapshot Diff Engine.

Supports all Taiwan-listed TW & US/Overseas active equity ETFs (e.g. 00980A..00992A, 00400A..00406A).
Outputs unified JSON schema under data/aetf/ (latest.json, index.json, history/*.json, snapshots/*.json).

Usage:
  python scripts/fetch_active_etfs.py --out-dir data/aetf
  python scripts/fetch_active_etfs.py --seed-demo --out-dir data/aetf
  python scripts/fetch_active_etfs.py --self-test
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

TST = timezone(timedelta(hours=8))

# Curated registry covering Taiwan active equity ETFs (TW + US/Overseas).
KNOWN_ACTIVE_ETFS: dict[str, dict[str, str]] = {
    # 台灣股票型主動式 ETF
    "00980A": {"name": "主動野村臺灣優選", "shortName": "野村臺灣優選", "issuer": "野村投信", "market": "TW"},
    "00981A": {"name": "主動統一台股增長", "shortName": "統一台股增長", "issuer": "統一投信", "market": "TW"},
    "00982A": {"name": "主動群益台灣強棒", "shortName": "群益台灣強棒", "issuer": "群益投信", "market": "TW"},
    "00984A": {"name": "主動安聯台灣高息", "shortName": "安聯台灣高息", "issuer": "安聯投信", "market": "TW"},
    "00985A": {"name": "主動野村台灣50",   "shortName": "野村台灣50",   "issuer": "野村投信", "market": "TW"},
    "00987A": {"name": "主動台新優勢成長", "shortName": "台新優勢成長", "issuer": "台新投信", "market": "TW"},
    "00991A": {"name": "主動復華未來50",   "shortName": "復華未來50",   "issuer": "復華投信", "market": "TW"},
    "00992A": {"name": "主動群益科技創新", "shortName": "群益科技創新", "issuer": "群益投信", "market": "TW"},
    "00400A": {"name": "主動國泰動能高息", "shortName": "國泰動能高息", "issuer": "國泰投信", "market": "TW"},
    "00401A": {"name": "主動摩根台灣鑫收", "shortName": "摩根台灣鑫收", "issuer": "摩根投信", "market": "TW"},
    "00403A": {"name": "主動統一升級50",   "shortName": "統一升級50",   "issuer": "統一投信", "market": "TW"},
    "00406A": {"name": "主動中信台灣收益", "shortName": "中信台灣收益", "issuer": "中國信託投信", "market": "TW"},
    # 海外 / 美股主動式 ETF
    "00983A": {"name": "主動中信ARK創新",       "shortName": "中信ARK創新",     "issuer": "中國信託投信", "market": "US"},
    "00986A": {"name": "主動台新龍頭成長",       "shortName": "台新龍頭成長",     "issuer": "台新投信",     "market": "US"},
    "00988A": {"name": "主動統一全球創新",       "shortName": "統一全球創新",     "issuer": "統一投信",     "market": "US"},
    "00989A": {"name": "主動摩根大美國領先科技", "shortName": "摩根美國科技",     "issuer": "摩根投信",     "market": "US"},
    "00990A": {"name": "主動元大AI新經濟",       "shortName": "元大AI新經濟",     "issuer": "元大投信",     "market": "US"},
}

ACTIVE_ETF_RE = re.compile(r"^00\d{3}A$")
TW_STOCK_CODE_RE = re.compile(r"^\d{4,6}[A-Za-z]?$")
DEFAULT_USD_TWD = 32.5
DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
}

US_NAME_HINTS = (
    "美國", "全球", "海外", "ARK", "AI新經濟", "龍頭成長", "大美國", "美股",
    "日本", "歐洲", "亞洲", "亞半導體", "未來龍頭",
)


def now_tst_iso() -> str:
    return datetime.now(TST).isoformat(timespec="seconds")


def clean_num(val: Any) -> float | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s in ("--", "-", "N/A", "nan", "None"):
        return None
    s = s.replace(",", "").replace("%", "").replace("+", "").replace("元", "").replace("$", "").strip()
    # Handle parentheses negative numbers like (123.4)
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1].strip()
    try:
        return float(s)
    except ValueError:
        return None


def normalize_stock_code(raw: str) -> str:
    s = str(raw or "").strip().upper()
    s = re.sub(r"\.(TW|TWO|TT)$", "", s)
    s = re.sub(r"\s+(TT|US)$", "", s)
    # Keep non-TW/US suffixes such as JP, HK, KS, LN so 4-digit JP/HK codes stay classified as overseas!
    return re.sub(r"\s+", " ", s).strip()


def split_name_code(raw: str) -> tuple[str, str]:
    """
    Split combined cells such as '台積電(2330.TW)', 'NVDA(NVDA.US)', or '2330 台積電'.
    Returns (code, name).
    """
    s = str(raw or "").strip()
    if not s:
        return "", ""
    # Pattern: Name(CODE) or Name（CODE）
    m = re.match(r"^(.+?)\s*[(（]\s*([A-Za-z0-9._\-\s]+?)\s*[)）]\s*$", s)
    if m:
        name_part = m.group(1).strip()
        code_part = normalize_stock_code(m.group(2))
        if code_part and any(ch.isalnum() for ch in code_part):
            return code_part, (name_part or code_part)
    # Pattern: CODE Name
    m2 = re.match(r"^([A-Za-z0-9._-]+)\s+(.+)$", s)
    if m2:
        code_part = normalize_stock_code(m2.group(1))
        name_part = m2.group(2).strip()
        if code_part:
            return code_part, (name_part or code_part)
    return normalize_stock_code(s), s


def extract_date_from_text(text: str) -> str | None:
    # Western YYYY/MM/DD or YYYY-MM-DD
    m = re.search(r"(20\d{2})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})", text)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    # ROC YYY/MM/DD (e.g. 115/12/29)
    m = re.search(r"(?<!\d)(1\d{2})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})", text)
    if m:
        y, mo, d = int(m.group(1)) + 1911, int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    return None


def holdings_hash(holdings: list[dict[str, Any]]) -> str:
    canonical = sorted(
        [(str(h.get("code", "")), int(round(float(h.get("shares") or 0)))) for h in holdings]
    )
    return hashlib.sha256(json.dumps(canonical, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def infer_market_from_holdings(
    holdings: list[dict[str, Any]],
    fallback: str = "TW",
    tw_price_map: dict[str, float] | None = None,
) -> str:
    # Never let bare 4-digit JP/HK/KR tickers override a known overseas ETF.
    if fallback == "US":
        return "US"
    if not holdings:
        return fallback
    if tw_price_map:
        tw_cnt = sum(1 for h in holdings if str(h.get("code", "")) in tw_price_map)
        return "TW" if (tw_cnt / len(holdings)) >= 0.4 else "US"
    tw_cnt = sum(1 for h in holdings if TW_STOCK_CODE_RE.match(str(h.get("code", ""))))
    return "TW" if (tw_cnt / len(holdings)) >= 0.5 else "US"


# Lightweight stdlib HTML table extractor so --self-test works even without bs4/lxml.
class _SimpleTableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._in_table = 0
        self._in_row = False
        self._in_cell = False
        self._cur_table: list[list[str]] = []
        self._cur_row: list[str] = []
        self._cur_cell: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "table":
            if self._in_table == 0:
                self._cur_table = []
            self._in_table += 1
        elif t == "tr" and self._in_table == 1:
            self._in_row = True
            self._cur_row = []
        elif t in ("td", "th") and self._in_row and self._in_table == 1:
            self._in_cell = True
            self._cur_cell = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._in_cell and self._in_table == 1:
            self._in_cell = False
            txt = re.sub(r"\s+", " ", "".join(self._cur_cell)).strip()
            self._cur_row.append(txt)
        elif t == "tr" and self._in_row and self._in_table == 1:
            self._in_row = False
            if any(c for c in self._cur_row):
                self._cur_table.append(self._cur_row)
        elif t == "table" and self._in_table > 0:
            self._in_table -= 1
            if self._in_table == 0 and self._cur_table:
                self.tables.append(self._cur_table)

    def handle_data(self, data: str) -> None:
        if self._in_cell and self._in_table == 1:
            self._cur_cell.append(data)


def _extract_tables(html_text: str) -> list[list[list[str]]]:
    try:
        from bs4 import BeautifulSoup  # type: ignore

        soup = BeautifulSoup(html_text, "lxml")
        tables: list[list[list[str]]] = []
        for tbl in soup.find_all("table"):
            # Skip outer wrapper tables that directly contain nested data tables
            rows_out: list[list[str]] = []
            for tr in tbl.find_all("tr", recursive=True):
                # Ensure row belongs to this table directly
                parent_tbl = tr.find_parent("table")
                if parent_tbl is not tbl:
                    continue
                cells = [
                    re.sub(r"\s+", " ", c.get_text(" ", strip=True)).strip()
                    for c in tr.find_all(["th", "td"], recursive=False)
                ]
                if any(cells):
                    rows_out.append(cells)
            if rows_out:
                tables.append(rows_out)
        return tables
    except Exception:
        parser = _SimpleTableParser()
        parser.feed(html_text)
        return parser.tables


def _match_header_indices(header_row: list[str]) -> dict[str, int] | None:
    idx_map: dict[str, int] = {}
    for i, raw in enumerate(header_row):
        h = re.sub(r"\s+", "", raw)
        if any(k in h for k in ("代號", "代碼", "Ticker", "Symbol")) and "code" not in idx_map:
            idx_map["code"] = i
        elif any(k in h for k in ("名稱", "標的", "股票", "個股")) and "name" not in idx_map:
            idx_map["name"] = i
        elif any(k in h for k in ("比例", "權重", "比重", "Weight")) and "weight" not in idx_map:
            idx_map["weight"] = i
        elif any(k in h for k in ("股數", "持股數", "單位", "張數", "Shares")) and "shares" not in idx_map:
            idx_map["shares"] = i
            if "張" in h:
                idx_map["is_lots"] = 1
        elif any(k in h for k in ("市值", "金額")) and "mv" not in idx_map:
            idx_map["mv"] = i
    if "weight" in idx_map and ("code" in idx_map or "name" in idx_map) and ("shares" in idx_map or "mv" in idx_map):
        return idx_map
    return None


def decode_nuxt_value(nd: list[Any], idx: Any, depth: int = 0) -> Any:
    """
    Decode Nuxt 3 __NUXT_DATA__ (devalue format).
    CRITICAL: Only dereference integer indices when traversing container slots (list/dict).
    Once nd[idx] resolves to a primitive literal (int/float/str/bool/None), STOP and return it
    directly so small integers like shares=500 are NEVER double-dereferenced.
    """
    if depth > 10 or not isinstance(idx, int) or idx < 0 or idx >= len(nd):
        return idx
    val = nd[idx]
    if isinstance(val, list):
        if len(val) == 2 and val[0] in ("ShallowReactive", "Reactive", "Ref", "ShallowRef", "Set"):
            return decode_nuxt_value(nd, val[1], depth + 1)
        return [decode_nuxt_value(nd, x, depth + 1) for x in val]
    if isinstance(val, dict):
        return {k: decode_nuxt_value(nd, v, depth + 1) for k, v in val.items()}
    return val


def parse_etfinfo_holdings_html(
    html_text: str, default_market: str = "TW"
) -> tuple[str | None, list[dict[str, Any]], str, dict[str, Any]]:
    """
    Parse https://etfinfo.tw/etf/{code}/holdings.
    Primary: Nuxt 3 __NUXT_DATA__ JSON (full daily holdings + latestMarket AUM/NAV/premium).
    Fallback: <tr class="holding-row"> HTML table + 快照 YYYY-MM-DD text.
    """
    as_of_date: str | None = None
    holdings_by_code: dict[str, dict[str, Any]] = {}
    market_info: dict[str, Any] = {}

    # 1) Primary: __NUXT_DATA__
    m_nd = re.search(r'id="__NUXT_DATA__"[^>]*>(.*?)</script>', html_text, re.S)
    if m_nd:
        try:
            nd = json.loads(m_nd.group(1))
            if isinstance(nd, list):
                # Extract latestMarket (aum, nav, price, premium, beneficiaries)
                m_idx = next(
                    (i for i, x in enumerate(nd) if isinstance(x, dict) and "aum" in x and "nav" in x),
                    None,
                )
                if m_idx is not None:
                    m_obj = decode_nuxt_value(nd, m_idx)
                    if isinstance(m_obj, dict):
                        aum_raw = clean_num(m_obj.get("aum"))
                        nav_raw = clean_num(m_obj.get("nav"))
                        price_raw = clean_num(m_obj.get("price"))
                        prem_raw = clean_num(m_obj.get("premium"))
                        bene_raw = clean_num(m_obj.get("beneficiaries"))
                        if prem_raw is None and nav_raw and nav_raw > 0 and price_raw and price_raw > 0:
                            prem_raw = ((price_raw - nav_raw) / nav_raw) * 100.0
                        market_info = {
                            "aumYi": round(aum_raw / 1e8, 2) if (aum_raw and aum_raw > 0) else None,
                            "nav": round(nav_raw, 4) if (nav_raw and nav_raw > 0) else None,
                            "etfPrice": round(price_raw, 4) if (price_raw and price_raw > 0) else None,
                            "premiumPct": round(prem_raw, 2) if prem_raw is not None else None,
                            "beneficiaries": int(round(bene_raw)) if (bene_raw and bene_raw > 0) else None,
                            "units": round(aum_raw / nav_raw, 2)
                            if (aum_raw and aum_raw > 0 and nav_raw and nav_raw > 0)
                            else None,
                        }

                h_idx = next(
                    (i for i, x in enumerate(nd) if isinstance(x, dict) and "snapshotDate" in x and "holdings" in x),
                    None,
                )
                if h_idx is not None:
                    h_obj = decode_nuxt_value(nd, h_idx)
                    if isinstance(h_obj, dict):
                        raw_dt = h_obj.get("snapshotDate")
                        if isinstance(raw_dt, str) and raw_dt:
                            as_of_date = extract_date_from_text(raw_dt) or raw_dt[:10]
                        raw_list = h_obj.get("holdings") or []
                        if isinstance(raw_list, list):
                            for item in raw_list:
                                if not isinstance(item, dict):
                                    continue
                                asset_type = str(item.get("assetType") or "stock").lower()
                                unit = str(item.get("unit") or "").strip()
                                if asset_type not in ("stock", "etf", "equity", ""):
                                    continue
                                if unit == "口":
                                    continue
                                raw_code = str(item.get("code") or "").strip()
                                raw_name = str(item.get("name") or raw_code).strip()
                                if not raw_code or raw_code.startswith("TX:"):
                                    continue
                                code = normalize_stock_code(raw_code)
                                shares_val = item.get("shares")
                                if not isinstance(shares_val, (int, float)):
                                    shares_val = clean_num(shares_val)
                                weight_val = item.get("weight")
                                if not isinstance(weight_val, (int, float)):
                                    weight_val = clean_num(weight_val)
                                if (shares_val is None or shares_val <= 0) and (weight_val is None or weight_val <= 0):
                                    continue
                                holdings_by_code[code] = {
                                    "code": code,
                                    "name": raw_name or code,
                                    "shares": int(round(float(shares_val or 0))),
                                    "weight": round(float(weight_val or 0.0), 4),
                                }
        except Exception:
            pass

    # 2) Fallback: HTML <tr class="holding-row">
    if not holdings_by_code:
        if not as_of_date:
            plain = re.sub(r"<script[^>]*>.*?</script>", " ", html_text, flags=re.S)
            plain = re.sub(r"<[^>]+>", " ", plain)
            m_snap = re.search(r"快照[^\d]{0,8}((?:20\d{2})\s*[-/]\s*\d{1,2}\s*[-/]\s*\d{1,2})", plain)
            if m_snap:
                as_of_date = extract_date_from_text(m_snap.group(1))
        for tr_m in re.finditer(r'<tr class="holding-row"[^>]*>(.*?)</tr>', html_text, re.S):
            tr_html = tr_m.group(1)
            code_m = re.search(r'class="stock-code-link[^"]*"[^>]*>(?:<!--\[-->)?([^<]+)(?:<!--\]-->)?', tr_html)
            name_m = re.search(r'class="stock-name-sub"[^>]*>([^<]+)', tr_html)
            if not code_m:
                continue
            code = normalize_stock_code(code_m.group(1))
            name = (name_m.group(1).strip() if name_m else code) or code
            if not code or code.startswith("TX:"):
                continue
            cells = [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", tr_html, re.S)]
            weight_val: float | None = None
            shares_val: float | None = None
            for cell in cells:
                if weight_val is None and re.fullmatch(r"[\d.,]+\s*%", cell):
                    weight_val = clean_num(cell)
                elif weight_val is not None and shares_val is None and re.fullmatch(r"[\d,]+(?:\.\d+)?", cell):
                    shares_val = clean_num(cell)
                    break
            if (shares_val is None or shares_val <= 0) and (weight_val is None or weight_val <= 0):
                continue
            holdings_by_code[code] = {
                "code": code,
                "name": name,
                "shares": int(round(float(shares_val or 0))),
                "weight": round(float(weight_val or 0.0), 4),
            }

    holdings = list(holdings_by_code.values())
    market = infer_market_from_holdings(holdings, fallback=default_market)
    return as_of_date, holdings, market, market_info


def fetch_etf_holdings_etfinfo(
    session: Any, code: str, default_market: str
) -> tuple[str | None, list[dict[str, Any]], str, dict[str, Any]]:
    url = f"https://etfinfo.tw/etf/{code}/holdings"
    html_text = fetch_text_with_retry(session, url, timeout=20, retries=2, delay=0.8)
    as_of_date, holdings, market, market_info = parse_etfinfo_holdings_html(html_text, default_market=default_market)
    if not holdings:
        raise RuntimeError(f"etfinfo.tw returned empty holdings for {code}")
    return as_of_date, holdings, market, market_info


def parse_moneydj_holdings_html(html_text: str, default_market: str = "TW") -> tuple[str | None, list[dict[str, Any]], str]:
    """
    Parse MoneyDJ Basic0007a.xdjhtm / Basic0007.xdjhtm holdings HTML.
    Returns (as_of_date, holdings_list, inferred_market).
    """
    plain = re.sub(r"<[^>]+>", " ", html_text)
    plain = re.sub(r"\s+", " ", plain)
    as_of_date = None
    m_date = re.search(r"(?:資料日期|持股日期|日期|更新日期)[^0-9]{0,10}((?:20\d{2}|1\d{2})\s*[-/年]\s*\d{1,2}\s*[-/月]\s*\d{1,2})", plain)
    if m_date:
        as_of_date = extract_date_from_text(m_date.group(1))
    if not as_of_date:
        as_of_date = extract_date_from_text(plain)

    tables = _extract_tables(html_text)
    holdings_by_code: dict[str, dict[str, Any]] = {}

    for tbl in tables:
        if len(tbl) < 2:
            continue
        header_idx = -1
        cols: dict[str, int] | None = None
        for r_i, row in enumerate(tbl[:4]):
            matched = _match_header_indices(row)
            if matched:
                header_idx = r_i
                cols = matched
                break
        if cols is None:
            continue

        is_lots = cols.get("is_lots", 0) == 1
        for row in tbl[header_idx + 1 :]:
            max_needed = max(v for k, v in cols.items() if k != "is_lots")
            if len(row) <= max_needed:
                continue

            raw_code = row[cols["code"]] if "code" in cols else ""
            raw_name = row[cols["name"]] if "name" in cols else ""
            code = normalize_stock_code(raw_code)
            name = raw_name.strip()

            # MoneyDJ often puts "台積電(2330.TW)" into the name/code cell!
            if "(" in raw_code or "（" in raw_code:
                parsed_c, parsed_n = split_name_code(raw_code)
                code = parsed_c
                if not name or name == raw_code.strip():
                    name = parsed_n
            if not code and name:
                code, name = split_name_code(name)
            elif ("(" in name or "（" in name) and (not raw_code or code == normalize_stock_code(name)):
                code, name = split_name_code(name)
            elif not TW_STOCK_CODE_RE.match(code) and ("(" in code or "（" in code):
                code, name = split_name_code(code)
            if not code and name:
                code = name
            if not code or code in ("合計", "總計", "TOTAL", "CASH", "現金"):
                continue
            if any(skip in name for skip in ("合計", "總計", "現金", "保證金")):
                continue

            weight = clean_num(row[cols["weight"]]) if "weight" in cols else None
            raw_shares = clean_num(row[cols["shares"]]) if "shares" in cols else None
            mv = clean_num(row[cols["mv"]]) if "mv" in cols else None

            if raw_shares is None and weight is None:
                continue
            shares = int(round((raw_shares or 0.0) * (1000 if is_lots else 1)))
            if shares <= 0 and (weight is None or weight <= 0):
                continue

            item: dict[str, Any] = {
                "code": code,
                "name": name or code,
                "shares": shares,
                "weight": round(weight, 4) if weight is not None else 0.0,
            }
            if mv is not None:
                item["marketValue"] = mv
            holdings_by_code[code] = item

    holdings = list(holdings_by_code.values())
    market = infer_market_from_holdings(holdings, fallback=default_market)
    return as_of_date, holdings, market


def fetch_json_with_retry(session: Any, url: str, timeout: int = 20, retries: int = 3, delay: float = 1.0) -> Any:
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            resp = session.get(url, headers=DEFAULT_HEADERS, timeout=timeout)
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            last_err = e
            if attempt < retries - 1:
                time.sleep(delay * (attempt + 1))
    raise RuntimeError(f"GET JSON failed ({url}): {last_err}")


def fetch_text_with_retry(session: Any, url: str, timeout: int = 20, retries: int = 3, delay: float = 1.0) -> str:
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            resp = session.get(url, headers=DEFAULT_HEADERS, timeout=timeout)
            resp.raise_for_status()
            # Prefer UTF-8, fall back to apparent encoding for Big5 pages
            if resp.encoding and resp.encoding.lower() in ("iso-8859-1", "ascii"):
                resp.encoding = resp.apparent_encoding or "utf-8"
            return resp.text
        except Exception as e:
            last_err = e
            if attempt < retries - 1:
                time.sleep(delay * (attempt + 1))
    raise RuntimeError(f"GET text failed ({url}): {last_err}")


def discover_active_etfs_and_prices(
    session: Any,
) -> tuple[dict[str, dict[str, str]], dict[str, float], dict[str, str], dict[str, dict[str, float]]]:
    """
    Returns (etf_registry, tw_price_map, tw_name_map, tw_stats_map).
    tw_stats_map[code] = {"volLots": float, "chgPct": float}.
    Auto-discovers any newly listed ^00\\d{3}A$ active equity ETF from TWSE & TPEx OpenAPI.
    """
    registry = {k: dict(v) for k, v in KNOWN_ACTIVE_ETFS.items()}
    price_map: dict[str, float] = {}
    name_map: dict[str, str] = {}
    stats_map: dict[str, dict[str, float]] = {}

    # TWSE
    try:
        twse_rows = fetch_json_with_retry(session, "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", timeout=20, retries=2)
        if isinstance(twse_rows, list):
            for r in twse_rows:
                code = str(r.get("Code", "")).strip().upper()
                name = str(r.get("Name", "")).strip()
                close = clean_num(r.get("ClosingPrice"))
                chg = clean_num(r.get("Change"))
                vol_sh = clean_num(r.get("TradeVolume"))
                if not code:
                    continue
                if name:
                    name_map[code] = name
                if close and close > 0:
                    price_map[code] = close
                    stat: dict[str, float] = {}
                    if vol_sh is not None and vol_sh >= 0:
                        stat["volLots"] = round(vol_sh / 1000.0, 2)
                    if chg is not None:
                        prev_c = close - chg
                        if prev_c > 0:
                            stat["chgPct"] = round((chg / prev_c) * 100.0, 2)
                    if stat:
                        stats_map[code] = stat
                if ACTIVE_ETF_RE.match(code) and code not in registry:
                    market = "US" if any(h in name for h in US_NAME_HINTS) else "TW"
                    short = re.sub(r"^主動", "", name).strip() or code
                    registry[code] = {"name": name or code, "shortName": short, "issuer": "", "market": market}
    except Exception as e:
        print(f"[WARN] TWSE discovery skipped: {e}", file=sys.stderr)

    # TPEx
    try:
        tpex_rows = fetch_json_with_retry(session, "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes", timeout=20, retries=2)
        if isinstance(tpex_rows, list):
            for r in tpex_rows:
                code = str(r.get("SecuritiesCompanyCode", "")).strip().upper()
                name = str(r.get("CompanyName", "")).strip()
                close = clean_num(r.get("Close"))
                chg = clean_num(r.get("Change"))
                vol_sh = clean_num(r.get("TradingShares"))
                if not code:
                    continue
                if name:
                    name_map.setdefault(code, name)
                if close and close > 0:
                    price_map.setdefault(code, close)
                    if code not in stats_map:
                        stat = {}
                        if vol_sh is not None and vol_sh >= 0:
                            stat["volLots"] = round(vol_sh / 1000.0, 2)
                        if chg is not None:
                            prev_c = close - chg
                            if prev_c > 0:
                                stat["chgPct"] = round((chg / prev_c) * 100.0, 2)
                        if stat:
                            stats_map[code] = stat
                if ACTIVE_ETF_RE.match(code) and code not in registry:
                    market = "US" if any(h in name for h in US_NAME_HINTS) else "TW"
                    short = re.sub(r"^主動", "", name).strip() or code
                    registry[code] = {"name": name or code, "shortName": short, "issuer": "", "market": market}
    except Exception as e:
        print(f"[WARN] TPEx discovery skipped: {e}", file=sys.stderr)

    return registry, price_map, name_map, stats_map


def fetch_etf_holdings_finmind(
    session: Any, code: str, token: str
) -> tuple[str | None, list[dict[str, Any]], str, dict[str, Any]] | None:
    if not token:
        return None
    start_date = (datetime.now(TST) - timedelta(days=14)).strftime("%Y-%m-%d")
    url = (
        f"https://api.finmindtrade.com/api/v4/data?"
        f"dataset=TaiwanStockActiveETFHolding&data_id={code}&start_date={start_date}&token={token}"
    )
    try:
        data = fetch_json_with_retry(session, url, timeout=15, retries=1)
        rows = data.get("data") if isinstance(data, dict) else None
        if not rows:
            return None
        latest_date = max(str(r.get("date", "")) for r in rows if r.get("date"))
        if not latest_date:
            return None
        holdings: list[dict[str, Any]] = []
        for r in rows:
            if str(r.get("date", "")) != latest_date:
                continue
            cid = normalize_stock_code(r.get("component_stock_id", ""))
            if not cid:
                continue
            shares = int(round(clean_num(r.get("shares")) or 0))
            weight = round(clean_num(r.get("weight")) or 0.0, 4)
            mv = clean_num(r.get("market_value"))
            item: dict[str, Any] = {
                "code": cid,
                "name": str(r.get("component_stock_name") or cid).strip(),
                "shares": shares,
                "weight": weight,
            }
            if mv is not None:
                item["marketValue"] = mv
            holdings.append(item)
        if not holdings:
            return None
        market = infer_market_from_holdings(holdings, fallback=KNOWN_ACTIVE_ETFS.get(code, {}).get("market", "TW"))
        return latest_date, holdings, market, {}
    except Exception:
        return None


def fetch_etf_holdings_moneydj(
    session: Any, code: str, default_market: str
) -> tuple[str | None, list[dict[str, Any]], str, dict[str, Any]]:
    urls = [
        f"https://www.moneydj.com/ETF/X/Basic/Basic0007a.xdjhtm?etfid={code}.TW",
        f"https://www.moneydj.com/ETF/X/Basic/Basic0007.xdjhtm?etfid={code}.TW",
    ]
    last_err: Exception | None = None
    for url in urls:
        try:
            html_text = fetch_text_with_retry(session, url, timeout=20, retries=2, delay=0.8)
            as_of_date, holdings, market = parse_moneydj_holdings_html(html_text, default_market=default_market)
            if holdings:
                return as_of_date, holdings, market, {}
        except Exception as e:
            last_err = e
    raise RuntimeError(f"MoneyDJ returned empty holdings for {code}: {last_err}")


def _parse_iso_date(d: str | None) -> datetime | None:
    if not d:
        return None
    try:
        return datetime.strptime(str(d)[:10], "%Y-%m-%d")
    except ValueError:
        return None


def _is_dirty_legacy_holdings(holdings: list[dict[str, Any]]) -> bool:
    return any("(" in str(h.get("code", "")) or "（" in str(h.get("code", "")) for h in holdings)


def compute_streaks(
    snapshots: list[tuple[str, dict[str, Any]]],
    etf_code: str,
    curr_as_of_date: str,
    curr_holdings: list[dict[str, Any]],
    curr_source: str = "etfinfo",
) -> dict[str, int]:
    """
    Walk backward through consecutive compatible snapshots (adjacent gap <= 7 days)
    and return consecutive buy (+2, +3...) or sell (-2, -3...) day streaks per stock code.
    """
    series: list[tuple[datetime, dict[str, int]]] = []
    seen_dates: set[str] = set()

    curr_dt = _parse_iso_date(curr_as_of_date)
    if curr_dt is None:
        return {}
    curr_map = {normalize_stock_code(h["code"]): int(round(float(h.get("shares") or 0))) for h in curr_holdings}
    series.append((curr_dt, curr_map))
    seen_dates.add(curr_as_of_date[:10])

    for _, snap_doc in reversed(snapshots):
        entry = snap_doc.get("etfs", {}).get(etf_code)
        if not entry or not entry.get("holdings"):
            continue
        s_src = entry.get("source")
        if s_src and curr_source and s_src != curr_source:
            continue
        if _is_dirty_legacy_holdings(entry["holdings"]):
            continue
        s_date = str(entry.get("asOfDate") or snap_doc.get("date") or "")[:10]
        if not s_date or s_date in seen_dates or s_date >= curr_as_of_date[:10]:
            continue
        s_dt = _parse_iso_date(s_date)
        if s_dt is None:
            continue
        if (series[-1][0] - s_dt).days > 7:
            break
        s_map = {normalize_stock_code(h["code"]): int(round(float(h.get("shares") or 0))) for h in entry["holdings"]}
        series.append((s_dt, s_map))
        seen_dates.add(s_date)
        if len(series) >= 11:
            break

    if len(series) < 2:
        return {}

    streaks: dict[str, int] = {}
    all_codes = set(series[0][1].keys()) | set(series[1][1].keys())
    for sc in all_codes:
        d0 = series[0][1].get(sc, 0) - series[1][1].get(sc, 0)
        if d0 == 0:
            continue
        sign = 1 if d0 > 0 else -1
        cnt = 1
        for i in range(1, len(series) - 1):
            di = series[i][1].get(sc, 0) - series[i + 1][1].get(sc, 0)
            if (sign > 0 and di > 0) or (sign < 0 and di < 0):
                cnt += 1
            else:
                break
        streaks[sc] = sign * cnt
    return streaks


def compute_etf_diff(
    meta: dict[str, str],
    code: str,
    curr_date: str,
    curr_holdings: list[dict[str, Any]],
    prev_snapshot: dict[str, Any] | None,
    tw_price_map: dict[str, float],
    tw_name_map: dict[str, str],
    usd_twd: float = DEFAULT_USD_TWD,
    market_info: dict[str, Any] | None = None,
    tw_stats_map: dict[str, dict[str, float]] | None = None,
    streaks: dict[str, int] | None = None,
    source_name: str = "etfinfo",
) -> dict[str, Any]:
    """
    Compare current holdings snapshot against previous snapshot for a single ETF.
    Computes sharesChgPct, diffWeight, real AUM-based estValueYi (including US),
    activeSignal ('active' vs 'flow' subscription noise), streakDays, nearCap, and pressureLevel.
    """
    market = meta.get("market", "TW")
    unit = "張" if market == "TW" else "股"
    mi = market_info or {}
    prev_mi = (prev_snapshot.get("marketInfo") or {}) if prev_snapshot else {}
    stats_map = tw_stats_map or {}
    streak_map = streaks or {}

    aum_yi = clean_num(mi.get("aumYi"))
    nav = clean_num(mi.get("nav"))
    etf_price = clean_num(mi.get("etfPrice"))
    premium_pct = clean_num(mi.get("premiumPct"))
    beneficiaries = int(mi["beneficiaries"]) if mi.get("beneficiaries") else None
    units = clean_num(mi.get("units"))
    prev_aum_yi = clean_num(prev_mi.get("aumYi"))
    prev_units = clean_num(prev_mi.get("units"))

    unit_chg_pct: float | None = None
    if units and units > 0 and prev_units and prev_units > 0:
        unit_chg_pct = round(((units - prev_units) / prev_units) * 100.0, 2)

    total_w = sum(float(h.get("weight") or 0.0) for h in curr_holdings)
    # Guard against partial top-10 fallbacks (e.g. MoneyDJ) reporting misleading 80%+ cash buffer
    if source_name == "moneydj" or (len(curr_holdings) <= 10 and total_w < 50.0):
        cash_buffer_pct: float | None = None
    else:
        cash_buffer_pct = round(max(0.0, 100.0 - total_w), 2)

    # Weight rank among current holdings (1 = largest position)
    sorted_curr = sorted(curr_holdings, key=lambda h: float(h.get("weight") or 0.0), reverse=True)
    weight_rank_map = {normalize_stock_code(h["code"]): idx + 1 for idx, h in enumerate(sorted_curr)}

    prev_date = prev_snapshot.get("asOfDate") if prev_snapshot else None
    prev_holdings_list = prev_snapshot.get("holdings", []) if prev_snapshot else []

    curr_map = {normalize_stock_code(h["code"]): h for h in curr_holdings}
    prev_map = {normalize_stock_code(h["code"]): h for h in prev_holdings_list}
    all_codes = sorted(set(curr_map.keys()) | set(prev_map.keys()))

    # First pass: compute medianSharesChgPct among existing holdings for subscription-flow drift detection
    existing_pcts: list[float] = []
    if prev_snapshot:
        for sc in all_codes:
            ch, ph = curr_map.get(sc), prev_map.get(sc)
            cs = int(round(float(ch.get("shares") or 0))) if ch else 0
            ps = int(round(float(ph.get("shares") or 0))) if ph else 0
            if cs > 0 and ps > 0 and cs != ps:
                existing_pcts.append(((cs - ps) / ps) * 100.0)
    median_chg_pct: float | None = None
    if existing_pcts:
        s_pcts = sorted(existing_pcts)
        mid = len(s_pcts) // 2
        median_chg_pct = s_pcts[mid] if len(s_pcts) % 2 == 1 else (s_pcts[mid - 1] + s_pcts[mid]) / 2.0

    drift = 0.0
    if unit_chg_pct is not None:
        drift = unit_chg_pct
    elif median_chg_pct is not None and len(existing_pcts) >= 5:
        drift = median_chg_pct

    rows: list[dict[str, Any]] = []
    net_est_yi = 0.0
    has_any_est = False
    sell_count = 0

    for sc in all_codes:
        ch = curr_map.get(sc)
        ph = prev_map.get(sc)

        curr_shares = int(round(float(ch.get("shares") or 0))) if ch else 0
        prev_shares = int(round(float(ph.get("shares") or 0))) if ph else 0
        diff_shares = curr_shares - prev_shares

        curr_w = round(float(ch.get("weight") or 0.0), 4) if ch else 0.0
        prev_w = round(float(ph.get("weight") or 0.0), 4) if ph else 0.0
        diff_w = round(curr_w - prev_w, 4)

        if not prev_snapshot:
            action = "hold"
            diff_shares = 0
            diff_w = 0.0
            shares_chg_pct: float | None = 0.0
        elif prev_shares == 0 and curr_shares > 0:
            action = "new"
            shares_chg_pct = None
        elif prev_shares > 0 and curr_shares == 0:
            action = "clear"
            shares_chg_pct = -100.0
        elif diff_shares > 0:
            action = "add"
            shares_chg_pct = round((diff_shares / prev_shares) * 100.0, 2) if prev_shares > 0 else None
        elif diff_shares < 0:
            action = "reduce"
            shares_chg_pct = round((diff_shares / prev_shares) * 100.0, 2) if prev_shares > 0 else None
        else:
            action = "hold"
            shares_chg_pct = 0.0

        if action in ("reduce", "clear"):
            sell_count += 1

        # Subscription-flow noise classification
        if action in ("new", "clear"):
            active_signal = "active"
        elif action == "hold":
            active_signal = "hold"
        elif (
            shares_chg_pct is not None
            and abs(drift) >= 0.5
            and (shares_chg_pct * drift > 0)
            and abs(shares_chg_pct - drift) <= max(2.5, abs(drift) * 0.45)
        ):
            active_signal = "flow"
        else:
            active_signal = "active"

        is_tw_stock = bool(TW_STOCK_CODE_RE.match(sc) and (market == "TW" or sc in tw_price_map))

        # Name fallback
        name = (ch or {}).get("name") or (ph or {}).get("name") or tw_name_map.get(sc) or sc
        if is_tw_stock and name == sc and sc in tw_name_map:
            name = tw_name_map[sc]

        # Price & real estimated value (in 億 TWD) for BOTH TW and US/Overseas
        price: float | None = None
        if is_tw_stock and sc in tw_price_map:
            price = round(float(tw_price_map[sc]), 2)
        else:
            ref_h = ch if (ch and ch.get("marketValue") and curr_shares > 0) else (
                ph if (ph and ph.get("marketValue") and prev_shares > 0) else None
            )
            if ref_h:
                denom = curr_shares if ref_h is ch else prev_shares
                raw_p = float(ref_h["marketValue"]) / float(denom)
                if raw_p > 0:
                    price = round(raw_p, 2)

        est_yi: float | None = None
        if not prev_snapshot:
            est_yi = 0.0
        elif diff_shares == 0:
            est_yi = 0.0
        elif is_tw_stock and price is not None:
            est_yi = round((diff_shares * price) / 1e8, 4)
        elif action == "new" and aum_yi and curr_w > 0:
            est_yi = round(aum_yi * (curr_w / 100.0), 4)
        elif action == "clear" and prev_aum_yi and prev_w > 0:
            est_yi = round(-prev_aum_yi * (prev_w / 100.0), 4)
        elif curr_shares > 0 and curr_w > 0 and aum_yi:
            est_yi = round((diff_shares / curr_shares) * aum_yi * (curr_w / 100.0), 4)
        elif prev_shares > 0 and prev_w > 0 and prev_aum_yi:
            est_yi = round((diff_shares / prev_shares) * prev_aum_yi * (prev_w / 100.0), 4)
        elif price is not None:
            raw_val = diff_shares * price
            est_yi = round((raw_val * usd_twd) / 1e8, 4) if ref_has_usd_hint(ch or ph) else round(raw_val / 1e8, 4)

        if prev_snapshot and est_yi is not None and diff_shares != 0:
            net_est_yi += est_yi
            has_any_est = True

        if market == "TW":
            lots = round(curr_shares / 1000.0, 2)
            prev_lots = round(prev_shares / 1000.0, 2)
            diff_lots = round(diff_shares / 1000.0, 2)
        else:
            lots = None
            prev_lots = None
            diff_lots = None

        st_stat = stats_map.get(sc, {}) if is_tw_stock else {}
        stock_chg_pct = st_stat.get("chgPct")
        daily_vol_lots = st_stat.get("volLots")
        streak_days = int(streak_map.get(sc, 0)) if prev_snapshot else 0
        near_cap = bool(curr_w >= 9.0 and sc != "2330")

        rows.append(
            {
                "code": sc,
                "name": name,
                "isTwStock": is_tw_stock,
                "action": action,
                "activeSignal": active_signal,
                "shares": curr_shares,
                "prevShares": prev_shares,
                "diffShares": diff_shares,
                "lots": lots,
                "prevLots": prev_lots,
                "diffLots": diff_lots,
                "sharesChgPct": shares_chg_pct,
                "weight": round(curr_w, 2),
                "prevWeight": round(prev_w, 2),
                "diffWeight": round(diff_w, 2),
                "weightRank": weight_rank_map.get(sc) if curr_shares > 0 else None,
                "price": price,
                "estValueYi": est_yi,
                "stockChgPct": stock_chg_pct,
                "dailyVolLots": daily_vol_lots,
                "streakDays": streak_days,
                "nearCap": near_cap,
            }
        )

    broad_sell_ratio = round(sell_count / max(1, len(prev_holdings_list)), 3) if prev_snapshot else 0.0
    cash_low_5 = cash_buffer_pct is not None and cash_buffer_pct <= 5.0
    cash_low_4 = cash_buffer_pct is not None and cash_buffer_pct <= 4.0
    if (
        (unit_chg_pct is not None and unit_chg_pct <= -1.0)
        or (prev_snapshot and broad_sell_ratio >= 0.6)
        or (premium_pct is not None and premium_pct <= -0.5 and cash_low_5)
    ):
        pressure_level = "red"
    elif (
        (premium_pct is not None and premium_pct <= -0.3)
        or (unit_chg_pct is not None and unit_chg_pct <= -0.3)
        or (premium_pct is not None and premium_pct < 0 and cash_low_4)
    ):
        pressure_level = "yellow"
    else:
        pressure_level = "green"

    action_rank = {"new": 0, "clear": 1, "add": 2, "reduce": 3, "hold": 4}
    rows.sort(
        key=lambda r: (
            action_rank.get(r["action"], 9),
            -(abs(r["estValueYi"]) if r["estValueYi"] is not None else 0.0),
            -abs(r["diffWeight"]),
            -r["weight"],
        )
    )

    return {
        "code": code,
        "name": meta.get("name", code),
        "shortName": meta.get("shortName", meta.get("name", code)),
        "issuer": meta.get("issuer", ""),
        "market": market,
        "unit": unit,
        "asOfDate": curr_date,
        "prevDate": prev_date,
        "aumYi": aum_yi,
        "aumRank": None,
        "aumSharePct": None,
        "nav": nav,
        "etfPrice": etf_price,
        "premiumPct": premium_pct,
        "beneficiaries": beneficiaries,
        "units": units,
        "unitChgPct": unit_chg_pct,
        "cashBufferPct": cash_buffer_pct,
        "broadSellRatio": broad_sell_ratio,
        "medianSharesChgPct": round(median_chg_pct, 2) if median_chg_pct is not None else None,
        "pressureLevel": pressure_level,
        "netEstValueYi": round(net_est_yi, 3) if has_any_est else 0.0,
        "holdingCount": len(curr_holdings),
        "status": "ok" if prev_snapshot else "baseline",
        "holdings": rows,
    }


def attach_aum_ranks(etfs_out: list[dict[str, Any]]) -> None:
    """Rank ETFs by aumYi descending separately within TW and US/Overseas markets."""
    for mkt in ("TW", "US"):
        grp = [e for e in etfs_out if e.get("market") == mkt]
        total_aum = sum(float(e.get("aumYi") or 0.0) for e in grp)
        grp_sorted = sorted(grp, key=lambda e: -(float(e.get("aumYi") or -1.0)))
        for idx, e in enumerate(grp_sorted):
            aum = e.get("aumYi")
            if aum is not None and aum > 0:
                e["aumRank"] = idx + 1
                e["aumSharePct"] = round((float(aum) / total_aum) * 100.0, 2) if total_aum > 0 else 0.0
            else:
                e["aumRank"] = None
                e["aumSharePct"] = None
    etfs_out.sort(key=lambda e: (e.get("market") != "TW", -(float(e.get("aumYi") or 0.0)), e.get("code", "")))


def ref_has_usd_hint(h: dict[str, Any] | None) -> bool:
    if not h:
        return False
    cur = str(h.get("currency", "")).upper()
    return cur == "USD"


def load_all_snapshots(snap_dir: Path) -> list[tuple[str, dict[str, Any]]]:
    if not snap_dir.exists():
        return []
    out: list[tuple[str, dict[str, Any]]] = []
    for p in sorted(snap_dir.glob("*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            dt = str(data.get("date") or p.stem)
            out.append((dt, data))
        except Exception:
            continue
    out.sort(key=lambda x: x[0])
    return out


def find_prev_etf_snapshot(
    snapshots: list[tuple[str, dict[str, Any]]],
    etf_code: str,
    curr_as_of_date: str,
    curr_holdings: list[dict[str, Any]],
    curr_source: str = "etfinfo",
) -> dict[str, Any] | None:
    """
    Duplicate-day & legacy-mismatch protection:
    - Strictly earlier asOfDate than curr_as_of_date
    - Skip snapshots older than 10 calendar days (prevents 12/30 vs 11/30 false diffs)
    - Skip snapshots from a different data source (e.g. moneydj vs etfinfo)
    - Skip legacy snapshots containing dirty bracketed codes like 'Tesla(TSLA.US)'
    """
    curr_hash = holdings_hash(curr_holdings)
    curr_dt = _parse_iso_date(curr_as_of_date)
    for _, snap_doc in reversed(snapshots):
        etf_map = snap_doc.get("etfs", {})
        entry = etf_map.get(etf_code)
        if not entry or not entry.get("holdings"):
            continue
        s_src = entry.get("source")
        if s_src and curr_source and s_src != curr_source:
            continue
        if _is_dirty_legacy_holdings(entry["holdings"]):
            continue
        s_date = str(entry.get("asOfDate") or snap_doc.get("date") or "")[:10]
        if s_date and curr_as_of_date and s_date < curr_as_of_date[:10]:
            s_dt = _parse_iso_date(s_date)
            if curr_dt and s_dt and (curr_dt - s_dt).days > 10:
                continue
            return entry
        if not s_date or not curr_as_of_date:
            if holdings_hash(entry["holdings"]) != curr_hash:
                return entry
    return None


def prune_old_json_files(directory: Path, keep: int) -> None:
    files = sorted(directory.glob("*.json"))
    if len(files) <= keep:
        return
    for p in files[: len(files) - keep]:
        try:
            p.unlink()
        except OSError:
            pass


def save_outputs(
    out_dir: Path,
    payload: dict[str, Any],
    snapshot_etfs: dict[str, Any] | None = None,
    write_snapshot: bool = True,
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    hist_dir = out_dir / "history"
    snap_dir = out_dir / "snapshots"
    hist_dir.mkdir(parents=True, exist_ok=True)
    snap_dir.mkdir(parents=True, exist_ok=True)

    date_str = payload["date"]

    # Write latest.json
    (out_dir / "latest.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # Write history/{date}.json
    if not payload.get("isDemo"):
        (hist_dir / f"{date_str}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        prune_old_json_files(hist_dir, keep=60)

    # Write snapshots grouped by each ETF's OWN asOfDate so multi-wave updates
    # (e.g. Wave 1 on 2026-12-31, Wave 2 still on 2026-12-30) NEVER clobber prior-day snapshots!
    if write_snapshot and snapshot_etfs:
        by_date: dict[str, dict[str, Any]] = {}
        for code, entry in snapshot_etfs.items():
            snap_dt = str(entry.get("asOfDate") or date_str)[:10]
            by_date.setdefault(snap_dt, {})[code] = entry
        for snap_dt, entries_map in by_date.items():
            snap_path = snap_dir / f"{snap_dt}.json"
            existing: dict[str, Any] = {"date": snap_dt, "etfs": {}}
            if snap_path.exists():
                try:
                    existing = json.loads(snap_path.read_text(encoding="utf-8"))
                except Exception:
                    existing = {"date": snap_dt, "etfs": {}}
            existing_etfs = existing.setdefault("etfs", {})
            for code, entry in entries_map.items():
                existing_etfs[code] = entry
            snap_path.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
        prune_old_json_files(snap_dir, keep=90)

    # Update index.json
    hist_dates = sorted({p.stem for p in hist_dir.glob("*.json")}, reverse=True)
    if date_str not in hist_dates:
        hist_dates.insert(0, date_str)
    index_payload = {
        "updatedAt": payload["generatedAt"],
        "latestDate": date_str,
        "dates": hist_dates[:60],
    }
    (out_dir / "index.json").write_text(json.dumps(index_payload, ensure_ascii=False, indent=2), encoding="utf-8")


def build_demo_payload() -> dict[str, Any]:
    """
    Build a realistic initial seed dataset covering all 12 TW + 5 US active ETFs.
    Includes consensus examples aligned with Taiwan active ETF market structure.
    """
    date_str = "2026-12-29"
    prev_date = "2026-12-28"

    def tw_h(code: str, name: str, prev_lots: int, curr_lots: int, prev_w: float, curr_w: float, price: float) -> dict[str, Any]:
        diff_lots = curr_lots - prev_lots
        if prev_lots == 0 and curr_lots > 0:
            action = "new"
            chg_pct = None
        elif prev_lots > 0 and curr_lots == 0:
            action = "clear"
            chg_pct = -100.0
        elif diff_lots > 0:
            action = "add"
            chg_pct = round((diff_lots / prev_lots) * 100.0, 2)
        elif diff_lots < 0:
            action = "reduce"
            chg_pct = round((diff_lots / prev_lots) * 100.0, 2)
        else:
            action = "hold"
            chg_pct = 0.0
        return {
            "code": code,
            "name": name,
            "action": action,
            "shares": curr_lots * 1000,
            "prevShares": prev_lots * 1000,
            "diffShares": diff_lots * 1000,
            "lots": curr_lots,
            "prevLots": prev_lots,
            "diffLots": diff_lots,
            "sharesChgPct": chg_pct,
            "weight": round(curr_w, 2),
            "prevWeight": round(prev_w, 2),
            "diffWeight": round(curr_w - prev_w, 2),
            "price": price,
            "estValueYi": round((diff_lots * 1000 * price) / 1e8, 3),
        }

    def us_h(code: str, name: str, prev_sh: int, curr_sh: int, prev_w: float, curr_w: float, price_usd: float) -> dict[str, Any]:
        diff_sh = curr_sh - prev_sh
        if prev_sh == 0 and curr_sh > 0:
            action = "new"
            chg_pct = None
        elif prev_sh > 0 and curr_sh == 0:
            action = "clear"
            chg_pct = -100.0
        elif diff_sh > 0:
            action = "add"
            chg_pct = round((diff_sh / prev_sh) * 100.0, 2)
        elif diff_sh < 0:
            action = "reduce"
            chg_pct = round((diff_sh / prev_sh) * 100.0, 2)
        else:
            action = "hold"
            chg_pct = 0.0
        return {
            "code": code,
            "name": name,
            "action": action,
            "shares": curr_sh,
            "prevShares": prev_sh,
            "diffShares": diff_sh,
            "lots": None,
            "prevLots": None,
            "diffLots": None,
            "sharesChgPct": chg_pct,
            "weight": round(curr_w, 2),
            "prevWeight": round(prev_w, 2),
            "diffWeight": round(curr_w - prev_w, 2),
            "price": price_usd,
            "estValueYi": round((diff_sh * price_usd * DEFAULT_USD_TWD) / 1e8, 3),
        }

    raw_etfs: dict[str, list[dict[str, Any]]] = {
        # TW Active ETFs (12)
        "00981A": [
            tw_h("6223", "旺矽", 100, 120, 2.35, 2.78, 860.0),
            tw_h("3596", "智易", 360, 0, 1.45, 0.00, 165.0),
            tw_h("2049", "上銀", 220, 0, 1.12, 0.00, 260.0),
            tw_h("2330", "台積電", 1800, 1800, 9.65, 9.72, 1050.0),
        ],
        "00406A": [
            tw_h("2308", "台達電", 900, 1200, 4.10, 5.42, 940.0),
            tw_h("2345", "智邦", 420, 700, 3.80, 5.95, 1580.0),
            tw_h("6223", "旺矽", 310, 560, 1.95, 3.45, 860.0),
            tw_h("2330", "台積電", 2400, 2750, 7.80, 8.95, 1050.0),
            tw_h("2454", "聯發科", 650, 830, 5.10, 6.45, 1350.0),
            tw_h("2317", "鴻海", 3200, 4400, 4.20, 5.60, 198.0),
            tw_h("2382", "廣達", 1500, 2100, 3.40, 4.70, 295.0),
            tw_h("2357", "華碩", 380, 520, 2.10, 2.85, 720.0),
            tw_h("3017", "奇鋐", 540, 790, 2.75, 3.92, 695.0),
            tw_h("2383", "台光電", 480, 680, 2.15, 3.04, 618.0),
            tw_h("6669", "緯穎", 110, 165, 1.85, 2.76, 2480.0),
            tw_h("2881", "富邦金", 2800, 3600, 2.40, 3.08, 91.2),
            tw_h("2603", "長榮", 1200, 1560, 2.25, 2.90, 224.0),
            tw_h("1476", "儒鴻", 580, 220, 1.62, 0.62, 540.0),
        ],
        "00403A": [
            tw_h("2059", "川湖", 0, 17, 0.00, 1.48, 1580.0),
            tw_h("2308", "台達電", 0, 50, 0.00, 2.65, 940.0),
            tw_h("2891", "中信金", 0, 1500, 0.00, 3.25, 38.9),
            tw_h("2313", "華通", 0, 500, 0.00, 2.12, 74.0),
            tw_h("2345", "智邦", 260, 370, 5.10, 6.85, 1580.0),
            tw_h("8299", "群聯", 92, 101, 2.88, 3.16, 560.0),
            tw_h("6285", "啟碁", 190, 0, 1.42, 0.00, 148.0),
            tw_h("6196", "帆宣", 1, 0, 0.01, 0.00, 162.0),
            tw_h("6805", "富世達", 320, 160, 2.55, 1.28, 790.0),
        ],
        "00991A": [
            tw_h("2330", "台積電", 1200, 1200, 9.80, 9.80, 1050.0),
            tw_h("2454", "聯發科", 480, 480, 6.40, 6.40, 1350.0),
        ],
        "00982A": [
            tw_h("5536", "聖暉*", 220, 276, 1.85, 2.34, 385.0),
            tw_h("6510", "精測", 27, 0, 0.92, 0.00, 810.0),
            tw_h("3105", "穩懋", 620, 364, 1.75, 1.02, 138.0),
            tw_h("2330", "台積電", 950, 950, 8.95, 8.95, 1050.0),
        ],
        "00992A": [
            tw_h("2313", "華通", 0, 1900, 0.00, 3.65, 74.0),
            tw_h("3653", "健策", 85, 105, 3.12, 3.84, 1380.0),
            tw_h("3665", "貿聯-KY", 384, 0, 3.95, 0.00, 610.0),
            tw_h("3017", "奇鋐", 410, 410, 5.20, 5.20, 695.0),
        ],
        "00400A": [
            tw_h("5536", "聖暉*", 410, 543, 2.40, 3.18, 385.0),
            tw_h("2881", "富邦金", 3100, 3100, 5.60, 5.60, 91.2),
            tw_h("2882", "國泰金", 2900, 2900, 4.15, 4.15, 68.8),
        ],
        "00985A": [
            tw_h("2353", "宏碁", 0, 9877, 0.00, 3.42, 41.5),
            tw_h("3665", "貿聯-KY", 240, 406, 2.15, 3.64, 610.0),
            tw_h("2027", "大成鋼", 1600, 1351, 1.98, 1.67, 36.2),
            tw_h("2330", "台積電", 2600, 2600, 10.20, 10.20, 1050.0),
        ],
        "00980A": [
            tw_h("2330", "台積電", 1500, 1580, 9.40, 9.88, 1050.0),
            tw_h("3443", "創意", 140, 165, 2.95, 3.46, 1360.0),
            tw_h("2303", "聯電", 2200, 1850, 2.10, 1.76, 44.5),
        ],
        "00984A": [
            tw_h("2886", "兆豐金", 3200, 3600, 4.35, 4.88, 40.4),
            tw_h("2884", "玉山金", 4100, 4100, 3.85, 3.85, 28.1),
            tw_h("2609", "陽明", 1400, 1100, 2.20, 1.73, 76.2),
        ],
        "00987A": [
            tw_h("3661", "世芯-KY", 95, 118, 4.12, 5.08, 3050.0),
            tw_h("3324", "雙鴻", 210, 265, 2.40, 3.02, 685.0),
            tw_h("3037", "欣興", 980, 740, 2.65, 1.98, 156.0),
        ],
        "00401A": [
            tw_h("2891", "中信金", 3500, 4200, 4.15, 4.96, 38.9),
            tw_h("2412", "中華電", 1600, 1600, 5.20, 5.20, 124.5),
            tw_h("1216", "統一", 1100, 920, 2.48, 2.06, 83.2),
        ],
        # US / Overseas Active ETFs (5)
        "00983A": [
            us_h("TSLA", "Tesla Inc.", 48000, 54500, 9.15, 10.35, 425.0),
            us_h("PLTR", "Palantir Tech", 120000, 145000, 5.80, 6.95, 78.5),
            us_h("COIN", "Coinbase Global", 35000, 29000, 4.45, 3.68, 268.0),
            us_h("ROKU", "Roku Inc.", 42000, 0, 2.15, 0.00, 74.0),
        ],
        "00986A": [
            us_h("NVDA", "NVIDIA Corp.", 95000, 108000, 8.85, 9.95, 138.0),
            us_h("MSFT", "Microsoft Corp.", 32000, 34500, 7.20, 7.72, 430.0),
            us_h("TSM", "TSMC ADR", 0, 18000, 0.00, 2.10, 202.0),
            us_h("AAPL", "Apple Inc.", 41000, 38500, 5.30, 4.96, 252.0),
        ],
        "00988A": [
            us_h("AVGO", "Broadcom Inc.", 28000, 33500, 6.10, 7.28, 238.0),
            us_h("NVDA", "NVIDIA Corp.", 82000, 91000, 8.40, 9.25, 138.0),
            us_h("META", "Meta Platforms", 16000, 18200, 5.45, 6.18, 608.0),
            us_h("AMZN", "Amazon.com", 36000, 36000, 4.80, 4.80, 224.0),
        ],
        "00989A": [
            us_h("NVDA", "NVIDIA Corp.", 110000, 122000, 9.60, 10.55, 138.0),
            us_h("AVGO", "Broadcom Inc.", 22000, 26000, 5.35, 6.32, 238.0),
            us_h("MSFT", "Microsoft Corp.", 29000, 29000, 7.80, 7.80, 430.0),
            us_h("INTC", "Intel Corp.", 55000, 0, 1.05, 0.00, 20.5),
        ],
        "00990A": [
            us_h("NVDA", "NVIDIA Corp.", 135000, 148000, 9.20, 10.05, 138.0),
            us_h("PLTR", "Palantir Tech", 95000, 118000, 4.10, 5.08, 78.5),
            us_h("TSM", "TSMC ADR", 24000, 29000, 3.85, 4.62, 202.0),
            us_h("AMD", "AMD Inc.", 31000, 24000, 2.75, 2.12, 124.0),
        ],
    }

    # Enrich demo data with realistic AUM, premium, unitChgPct, cashBufferPct, streaks, flow noise, daily stats & pressureLevel
    demo_meta_map: dict[str, dict[str, Any]] = {
        "00981A": {"aumYi": 2461.4, "nav": 20.40, "etfPrice": 20.33, "premiumPct": -0.34, "unitChgPct": -0.45, "cashBufferPct": 3.4, "pressureLevel": "yellow"},
        "00406A": {"aumYi": 2017.8, "nav": 6.24,  "etfPrice": 6.26,  "premiumPct": 0.32,  "unitChgPct": 1.65,  "cashBufferPct": 5.8, "pressureLevel": "green"},
        "00403A": {"aumYi": 642.5,  "nav": 12.18, "etfPrice": 12.21, "premiumPct": 0.25,  "unitChgPct": 0.80,  "cashBufferPct": 4.9, "pressureLevel": "green"},
        "00982A": {"aumYi": 518.2,  "nav": 11.92, "etfPrice": 11.84, "premiumPct": -0.67, "unitChgPct": -1.32, "cashBufferPct": 2.9, "pressureLevel": "red"},
        "00985A": {"aumYi": 388.0,  "nav": 11.45, "etfPrice": 11.46, "premiumPct": 0.09,  "unitChgPct": 0.30,  "cashBufferPct": 4.2, "pressureLevel": "green"},
        "00980A": {"aumYi": 294.6,  "nav": 11.20, "etfPrice": 11.19, "premiumPct": -0.09, "unitChgPct": 0.12,  "cashBufferPct": 4.6, "pressureLevel": "green"},
        "00992A": {"aumYi": 215.4,  "nav": 11.65, "etfPrice": 11.60, "premiumPct": -0.43, "unitChgPct": -0.58, "cashBufferPct": 3.8, "pressureLevel": "yellow"},
        "00400A": {"aumYi": 182.0,  "nav": 10.22, "etfPrice": 10.23, "premiumPct": 0.10,  "unitChgPct": 0.22,  "cashBufferPct": 6.1, "pressureLevel": "green"},
        "00984A": {"aumYi": 154.3,  "nav": 10.34, "etfPrice": 10.33, "premiumPct": -0.10, "unitChgPct": -0.08, "cashBufferPct": 5.5, "pressureLevel": "green"},
        "00991A": {"aumYi": 128.0,  "nav": 10.50, "etfPrice": 10.49, "premiumPct": -0.10, "unitChgPct": 0.00,  "cashBufferPct": 4.8, "pressureLevel": "green"},
        "00401A": {"aumYi": 96.5,   "nav": 10.12, "etfPrice": 10.11, "premiumPct": -0.10, "unitChgPct": 0.05,  "cashBufferPct": 6.4, "pressureLevel": "green"},
        "00987A": {"aumYi": 74.8,   "nav": 10.90, "etfPrice": 10.92, "premiumPct": 0.18,  "unitChgPct": 0.42,  "cashBufferPct": 5.1, "pressureLevel": "green"},
        "00988A": {"aumYi": 367.3,  "nav": 13.68, "etfPrice": 13.65, "premiumPct": -0.22, "unitChgPct": 0.35,  "cashBufferPct": 4.2, "pressureLevel": "green"},
        "00990A": {"aumYi": 248.6,  "nav": 11.35, "etfPrice": 11.37, "premiumPct": 0.18,  "unitChgPct": 0.72,  "cashBufferPct": 3.9, "pressureLevel": "green"},
        "00989A": {"aumYi": 142.0,  "nav": 10.82, "etfPrice": 10.80, "premiumPct": -0.18, "unitChgPct": 0.12,  "cashBufferPct": 4.5, "pressureLevel": "green"},
        "00986A": {"aumYi": 68.4,   "nav": 10.44, "etfPrice": 10.40, "premiumPct": -0.38, "unitChgPct": -0.25, "cashBufferPct": 3.6, "pressureLevel": "yellow"},
        "00983A": {"aumYi": 7.8,    "nav": 11.64, "etfPrice": 11.65, "premiumPct": 0.09,  "unitChgPct": 0.00,  "cashBufferPct": 4.1, "pressureLevel": "green"},
    }
    demo_tw_stats: dict[str, tuple[float, float]] = {
        "2330": (42800, 1.45), "2308": (14975, 2.85), "2345": (5200, 5.62), "6223": (1850, 6.45),
        "2313": (28500, 3.12), "5536": (1420, 4.18), "2454": (8900, 1.12), "2317": (51200, 0.51),
        "2382": (22400, 1.38), "2357": (6400, 0.98), "3017": (9600, 3.25), "2383": (7200, 2.15),
        "6669": (1950, 4.85), "2881": (31500, 0.66), "2882": (26800, 0.44), "2891": (44000, 0.78),
        "2603": (18200, -0.88), "2609": (24500, -2.15), "2059": (1180, 5.20), "8299": (2650, 1.95),
        "3665": (4120, -1.78), "3653": (1680, 3.45), "2353": (68500, 2.46), "3443": (3150, 2.90),
        "2303": (48200, -1.11), "2886": (19500, 0.50), "2884": (24100, 0.36), "3661": (2100, 6.12),
        "3324": (3400, 2.68), "3037": (18400, -1.89), "2412": (9800, 0.40), "1216": (8600, -0.72),
        "2027": (15200, -1.36), "1476": (1620, -2.85), "3105": (7400, -3.45), "6805": (2280, -2.60),
        "3596": (2900, -3.12), "2049": (3100, -2.05), "6285": (3850, -1.65), "6196": (2400, -0.92),
        "6510": (980, -2.75),
    }
    demo_streaks: dict[tuple[str, str], int] = {
        ("00406A", "2308"): 4, ("00406A", "2345"): 3, ("00406A", "6223"): 3,
        ("00981A", "6223"): 2, ("00982A", "5536"): 3, ("00400A", "5536"): 2,
        ("00988A", "NVDA"): 4, ("00989A", "NVDA"): 3, ("00990A", "PLTR"): 3,
        ("00982A", "3105"): -3, ("00981A", "3596"): -2,
    }

    action_rank = {"new": 0, "clear": 1, "add": 2, "reduce": 3, "hold": 4}
    etfs_out: list[dict[str, Any]] = []
    for code, meta in KNOWN_ACTIVE_ETFS.items():
        em = demo_meta_map.get(code, {})
        raw_list = raw_etfs.get(code, [])
        # Weight rank among current holdings
        curr_sorted = sorted([x for x in raw_list if x["shares"] > 0], key=lambda r: -float(r["weight"]))
        w_rank = {x["code"]: i + 1 for i, x in enumerate(curr_sorted)}
        enriched: list[dict[str, Any]] = []
        for h in raw_list:
            hc = dict(h)
            is_tw = meta["market"] == "TW"
            hc["isTwStock"] = is_tw
            hc["weightRank"] = w_rank.get(hc["code"]) if hc["shares"] > 0 else None
            hc["streakDays"] = demo_streaks.get((code, hc["code"]), 0)
            hc["nearCap"] = bool(hc["weight"] >= 9.0 and hc["code"] != "2330")
            if is_tw and hc["code"] in demo_tw_stats:
                vol, chg = demo_tw_stats[hc["code"]]
                hc["dailyVolLots"] = vol
                hc["stockChgPct"] = chg
            else:
                hc["dailyVolLots"] = None
                hc["stockChgPct"] = None
            # Mark a few minor passive-proportional additions as "flow"
            if code == "00406A" and hc["code"] in ("2330", "2454", "2881", "2603"):
                hc["activeSignal"] = "flow"
            elif hc["action"] == "hold":
                hc["activeSignal"] = "hold"
            else:
                hc["activeSignal"] = "active"
            enriched.append(hc)

        holdings = sorted(
            enriched,
            key=lambda r: (
                action_rank.get(r["action"], 9),
                -(abs(r["estValueYi"]) if r["estValueYi"] is not None else 0.0),
                -abs(r["diffWeight"]),
            ),
        )
        net_yi = round(sum(float(h["estValueYi"] or 0.0) for h in holdings), 3)
        sell_cnt = sum(1 for h in holdings if h["action"] in ("reduce", "clear"))
        prev_cnt = sum(1 for h in holdings if (h.get("prevShares") or 0) > 0)
        etfs_out.append(
            {
                "code": code,
                "name": meta["name"],
                "shortName": meta["shortName"],
                "issuer": meta["issuer"],
                "market": meta["market"],
                "unit": "張" if meta["market"] == "TW" else "股",
                "asOfDate": date_str,
                "prevDate": prev_date,
                "aumYi": em.get("aumYi"),
                "aumRank": None,
                "aumSharePct": None,
                "nav": em.get("nav"),
                "etfPrice": em.get("etfPrice"),
                "premiumPct": em.get("premiumPct"),
                "beneficiaries": None,
                "units": round((em["aumYi"] * 1e8) / em["nav"], 2) if (em.get("aumYi") and em.get("nav")) else None,
                "unitChgPct": em.get("unitChgPct"),
                "cashBufferPct": em.get("cashBufferPct", 4.5),
                "broadSellRatio": round(sell_cnt / max(1, prev_cnt), 3),
                "medianSharesChgPct": None,
                "pressureLevel": em.get("pressureLevel", "green"),
                "netEstValueYi": net_yi,
                "holdingCount": len(holdings),
                "status": "ok",
                "holdings": holdings,
            }
        )

    attach_aum_ranks(etfs_out)
    tw_count = sum(1 for e in etfs_out if e["market"] == "TW")
    us_count = sum(1 for e in etfs_out if e["market"] == "US")
    return {
        "schemaVersion": 1,
        "generatedAt": now_tst_iso(),
        "date": date_str,
        "prevDate": prev_date,
        "source": "demo-seed",
        "isDemo": True,
        "usdTwd": DEFAULT_USD_TWD,
        "etfs": etfs_out,
        "meta": {
            "totalEtfs": len(etfs_out),
            "twCount": tw_count,
            "usCount": us_count,
            "errors": [],
        },
    }


def run_live(out_dir: Path, limit: int = 0, only_codes: list[str] | None = None) -> int:
    import requests  # type: ignore

    session = requests.Session()
    token = os.environ.get("FINMIND_TOKEN", "").strip()
    today = datetime.now(TST).strftime("%Y-%m-%d")
    snap_dir = out_dir / "snapshots"
    prev_snapshots = load_all_snapshots(snap_dir)

    registry, tw_price_map, tw_name_map, tw_stats_map = discover_active_etfs_and_prices(session)
    if only_codes:
        want = {c.strip().upper() for c in only_codes if c.strip()}
        registry = {k: v for k, v in registry.items() if k in want}
    elif limit and limit > 0:
        registry = dict(list(registry.items())[:limit])
    print(f"[INFO] Discovered {len(registry)} active ETFs ({sum(1 for v in registry.values() if v['market']=='TW')} TW, {sum(1 for v in registry.values() if v['market']=='US')} US)")

    etfs_out: list[dict[str, Any]] = []
    snapshot_etfs: dict[str, Any] = {}
    errors: list[dict[str, str]] = []
    dates_seen: list[str] = []
    prev_dates_seen: list[str] = []

    for code, meta in registry.items():
        try:
            default_mkt = meta.get("market", "TW")
            used_source = "finmind"
            fetched = fetch_etf_holdings_finmind(session, code, token) if token else None
            if fetched is None:
                try:
                    used_source = "etfinfo"
                    fetched = fetch_etf_holdings_etfinfo(session, code, default_mkt)
                except Exception as e_info:
                    print(f"[WARN] {code} etfinfo.tw fallback to MoneyDJ: {e_info}", file=sys.stderr)
                    used_source = "moneydj"
                    fetched = fetch_etf_holdings_moneydj(session, code, default_mkt)
            as_of_date, holdings, inferred_market, market_info = fetched
            curr_date = as_of_date or today
            meta = dict(meta)
            meta["market"] = (
                infer_market_from_holdings(holdings, fallback=default_mkt, tw_price_map=tw_price_map)
                if holdings
                else default_mkt
            )

            prev_snap = find_prev_etf_snapshot(prev_snapshots, code, curr_date, holdings, curr_source=used_source)
            streaks = compute_streaks(prev_snapshots, code, curr_date, holdings, curr_source=used_source)
            diff_obj = compute_etf_diff(
                meta=meta,
                code=code,
                curr_date=curr_date,
                curr_holdings=holdings,
                prev_snapshot=prev_snap,
                tw_price_map=tw_price_map,
                tw_name_map=tw_name_map,
                usd_twd=DEFAULT_USD_TWD,
                market_info=market_info,
                tw_stats_map=tw_stats_map,
                streaks=streaks,
                source_name=used_source,
            )
            etfs_out.append(diff_obj)
            snapshot_etfs[code] = {
                "code": code,
                "name": meta["name"],
                "market": meta["market"],
                "source": used_source,
                "asOfDate": curr_date,
                "marketInfo": market_info,
                "holdings": holdings,
            }
            dates_seen.append(curr_date)
            if diff_obj.get("prevDate"):
                prev_dates_seen.append(str(diff_obj["prevDate"]))
            print(
                f"[OK] {code} {meta['shortName']} ({meta['market']}): {len(holdings)} holdings "
                f"@ {curr_date} (aum={diff_obj.get('aumYi')}億, prev={diff_obj.get('prevDate')}, p={diff_obj.get('pressureLevel')})"
            )
        except Exception as e:
            err_msg = str(e)
            errors.append({"code": code, "error": err_msg})
            print(f"[ERR] {code}: {err_msg}", file=sys.stderr)
            # Preserve latest known snapshot entry on transient error
            last_known = None
            for _, snap_doc in reversed(prev_snapshots):
                if code in snap_doc.get("etfs", {}):
                    last_known = snap_doc["etfs"][code]
                    break
            if last_known:
                etfs_out.append(
                    {
                        "code": code,
                        "name": meta.get("name", code),
                        "shortName": meta.get("shortName", code),
                        "issuer": meta.get("issuer", ""),
                        "market": last_known.get("market", meta.get("market", "TW")),
                        "unit": "張" if last_known.get("market", meta.get("market", "TW")) == "TW" else "股",
                        "asOfDate": last_known.get("asOfDate"),
                        "prevDate": None,
                        "netEstValueYi": 0.0,
                        "holdingCount": len(last_known.get("holdings", [])),
                        "status": "stale",
                        "holdings": [],
                    }
                )
        time.sleep(0.6)

    if not snapshot_etfs:
        print("[FATAL] No ETF holdings fetched successfully; aborting write.", file=sys.stderr)
        return 1

    attach_aum_ranks(etfs_out)

    # Use the latest trading date seen so Wave 1 updates reflect immediately
    report_date = max(dates_seen) if dates_seen else today
    prev_report_date = max(set(prev_dates_seen), key=prev_dates_seen.count) if prev_dates_seen else None
    tw_count = sum(1 for e in etfs_out if e["market"] == "TW")
    us_count = sum(1 for e in etfs_out if e["market"] == "US")

    payload = {
        "schemaVersion": 1,
        "generatedAt": now_tst_iso(),
        "date": report_date,
        "prevDate": prev_report_date,
        "source": "github-actions",
        "isDemo": False,
        "usdTwd": DEFAULT_USD_TWD,
        "etfs": etfs_out,
        "meta": {
            "totalEtfs": len(etfs_out),
            "twCount": tw_count,
            "usCount": us_count,
            "errors": errors,
        },
    }
    save_outputs(out_dir, payload, snapshot_etfs=snapshot_etfs, write_snapshot=True)
    print(f"[DONE] Wrote {out_dir / 'latest.json'} ({len(etfs_out)} ETFs, {len(errors)} errors)")
    return 0


def run_self_test() -> int:
    print("[SELF-TEST] Running Active ETF scraper & diff engine tests...")

    # 1. TW HTML table parsing (including ROC date)
    tw_html = """
    <html><body>
      <div>資料日期: 115/12/29</div>
      <table>
        <tr><th>代號</th><th>名稱</th><th>比例(%)</th><th>股數</th></tr>
        <tr><td>2330.TW</td><td>台積電</td><td>9.50%</td><td>1,800,000</td></tr>
        <tr><td>6223.TWO</td><td>旺矽</td><td>2.78</td><td>120,000</td></tr>
        <tr><td>合計</td><td>合計</td><td>12.28%</td><td></td></tr>
      </table>
    </body></html>
    """
    dt, holdings, market = parse_moneydj_holdings_html(tw_html, default_market="TW")
    assert dt == "2026-12-29", f"Expected ROC date 2026-12-29, got {dt}"
    assert market == "TW", f"Expected market TW, got {market}"
    assert len(holdings) == 2, f"Expected 2 TW holdings, got {len(holdings)}"
    assert holdings[0]["code"] == "2330" and holdings[0]["shares"] == 1800000 and holdings[0]["weight"] == 9.5
    assert holdings[1]["code"] == "6223" and holdings[1]["shares"] == 120000
    print("  [PASS] TW MoneyDJ HTML parser (ROC date, .TW/.TWO norm, total row skip)")

    # 2. US HTML table parsing
    us_html = """
    <html><body>
      <p>持股日期：2026/12/29</p>
      <table>
        <tr><th>Ticker</th><th>名稱</th><th>權重(%)</th><th>Shares</th></tr>
        <tr><td>NVDA</td><td>NVIDIA Corp.</td><td>10.05%</td><td>148,000</td></tr>
        <tr><td>TSLA</td><td>Tesla Inc.</td><td>8.12%</td><td>54,500</td></tr>
      </table>
    </body></html>
    """
    dt_us, h_us, m_us = parse_moneydj_holdings_html(us_html, default_market="US")
    assert dt_us == "2026-12-29" and m_us == "US" and len(h_us) == 2
    assert h_us[0]["code"] == "NVDA" and h_us[0]["shares"] == 148000
    print("  [PASS] US MoneyDJ HTML parser")

    # 3. Diff calculation: new / add / reduce / clear / hold + weight Δ% + sharesChgPct
    prev_snap = {
        "asOfDate": "2026-12-28",
        "holdings": [
            {"code": "2330", "name": "台積電", "shares": 1000000, "weight": 8.00},
            {"code": "6223", "name": "旺矽", "shares": 100000, "weight": 2.00},
            {"code": "3596", "name": "智易", "shares": 360000, "weight": 1.50},
            {"code": "2317", "name": "鴻海", "shares": 500000, "weight": 3.00},
        ],
    }
    curr_h = [
        {"code": "2330", "name": "台積電", "shares": 1000000, "weight": 8.10},  # hold
        {"code": "6223", "name": "旺矽", "shares": 120000, "weight": 2.45},    # add (+20%, +0.45%)
        {"code": "2317", "name": "鴻海", "shares": 400000, "weight": 2.40},    # reduce (-20%, -0.60%)
        {"code": "2308", "name": "台達電", "shares": 50000, "weight": 2.65},   # new (None, +2.65%)
    ]
    diff = compute_etf_diff(
        meta=KNOWN_ACTIVE_ETFS["00981A"],
        code="00981A",
        curr_date="2026-12-29",
        curr_holdings=curr_h,
        prev_snapshot=prev_snap,
        tw_price_map={"2330": 1050.0, "6223": 860.0, "3596": 165.0, "2317": 198.0, "2308": 940.0},
        tw_name_map={},
    )
    by_code = {r["code"]: r for r in diff["holdings"]}
    assert by_code["2308"]["action"] == "new" and by_code["2308"]["sharesChgPct"] is None and by_code["2308"]["diffWeight"] == 2.65
    assert by_code["3596"]["action"] == "clear" and by_code["3596"]["sharesChgPct"] == -100.0 and by_code["3596"]["diffLots"] == -360.0
    assert by_code["6223"]["action"] == "add" and by_code["6223"]["sharesChgPct"] == 20.0 and by_code["6223"]["diffWeight"] == 0.45
    assert by_code["2317"]["action"] == "reduce" and by_code["2317"]["sharesChgPct"] == -20.0 and by_code["2317"]["diffWeight"] == -0.6
    assert by_code["2330"]["action"] == "hold" and by_code["2330"]["diffLots"] == 0.0
    print("  [PASS] Diff engine (new / clear / add / reduce / hold, sharesChgPct & diffWeight)")

    # 4. Duplicate-day protection
    snaps = [
        ("2026-12-28", {"date": "2026-12-28", "etfs": {"00981A": {"asOfDate": "2026-12-28", "holdings": prev_snap["holdings"]}}}),
        ("2026-12-29", {"date": "2026-12-29", "etfs": {"00981A": {"asOfDate": "2026-12-29", "holdings": curr_h}}}),
    ]
    picked = find_prev_etf_snapshot(snaps, "00981A", "2026-12-29", curr_h)
    assert picked is not None and picked["asOfDate"] == "2026-12-28", f"Expected 2026-12-28, got {picked}"
    print("  [PASS] Duplicate-day protection (skips same asOfDate)")

    # 5. Demo payload schema validation + temp save_outputs roundtrip
    demo = build_demo_payload()
    assert demo["schemaVersion"] == 1 and demo["meta"]["twCount"] == 12 and demo["meta"]["usCount"] == 5
    for e in demo["etfs"]:
        assert e["market"] in ("TW", "US")
        assert e["unit"] == ("張" if e["market"] == "TW" else "股")
        for h in e["holdings"]:
            assert h["action"] in ("new", "add", "reduce", "clear", "hold")
            if e["market"] == "US":
                assert h["lots"] is None
            else:
                assert h["lots"] is not None
    with tempfile.TemporaryDirectory() as td:
        tmp_out = Path(td) / "aetf"
        save_outputs(tmp_out, demo, write_snapshot=False)
        assert (tmp_out / "latest.json").exists()
        assert (tmp_out / "index.json").exists()
        idx_obj = json.loads((tmp_out / "index.json").read_text(encoding="utf-8"))
        assert idx_obj["latestDate"] == demo["date"]
    print("  [PASS] Demo payload & JSON schema roundtrip (12 TW + 5 US ETFs)")
    # 6. MoneyDJ combined cell "台積電(2330.TW)" parsing
    mdj_bracket = """
    <html><body>
      <div>資料日期: 2026/12/30</div>
      <table>
        <tr><th>股票名稱</th><th>比例(%)</th><th>股數</th></tr>
        <tr><td>台積電(2330.TW)</td><td>17.58%</td><td>20,216,000</td></tr>
        <tr><td>奇鋐(3017.TW)</td><td>7.88%</td><td>7,732,000</td></tr>
      </table>
    </body></html>
    """
    dt_b, h_b, m_b = parse_moneydj_holdings_html(mdj_bracket, default_market="TW")
    assert m_b == "TW" and h_b[0]["code"] == "2330" and h_b[0]["name"] == "台積電", f"Bracket parse failed: {m_b}, {h_b}"
    print("  [PASS] MoneyDJ combined Name(CODE.TW) parser classifies TW accurately")

    # 7. etfinfo.tw __NUXT_DATA__ parser (guards against double-deref on small int shares!) & JP overseas code
    fake_nd = [
        {"snapshotDate": 1, "holdings": 2},
        "2026-12-30",
        [3, 4, 5],
        {"code": 6, "name": 7, "weight": 8, "shares": 9, "unit": 10, "assetType": 11},
        {"code": 12, "name": 13, "weight": 14, "shares": 15, "unit": 10, "assetType": 11},
        {"code": 16, "name": 17, "weight": 18, "shares": 19, "unit": 20, "assetType": 21},
        "2330", "台積電", 17.86, 5, "股", "stock",  # shares=5 (< len(fake_nd)) MUST stay 5!
        "3017", "奇鋐", 7.67, 7732000,
        "TX:2027-01:B", "台指期貨", 4.88, 12, "口", "future",
    ]
    nuxt_html = f'<script type="application/json" id="__NUXT_DATA__">{json.dumps(fake_nd, ensure_ascii=False)}</script>'
    dt_n, h_n, m_n, mi_n = parse_etfinfo_holdings_html(nuxt_html, default_market="TW")
    assert dt_n == "2026-12-30" and m_n == "TW" and len(h_n) == 2, f"Nuxt parse failed: {dt_n}, {m_n}, {h_n}"
    assert h_n[0]["code"] == "2330" and h_n[0]["shares"] == 5, f"Double-deref bug! got shares={h_n[0]['shares']}"
    print("  [PASS] etfinfo.tw __NUXT_DATA__ parser (skips futures, no small-int double-deref)")

    # 8. Japanese 4-digit ticker "7203 JP" must stay US (overseas), NOT TW!
    jp_nd = [
        {"snapshotDate": 1, "holdings": 2},
        "2026-12-29",
        [3],
        {"code": 4, "name": 5, "weight": 6, "shares": 7, "unit": 8, "assetType": 9},
        "7203 JP", "Toyota", 8.5, 10000, "股", "stock",
    ]
    dt_j, h_j, m_j, _ = parse_etfinfo_holdings_html(
        f'<script type="application/json" id="__NUXT_DATA__">{json.dumps(jp_nd, ensure_ascii=False)}</script>',
        default_market="US",
    )
    assert m_j == "US" and h_j[0]["code"] == "7203 JP", f"Expected JP ticker as US, got {m_j}, {h_j}"
    print("  [PASS] Overseas 4-digit code (7203 JP) stays classified as US/overseas")

    # 9. Baseline snapshot must report diffShares=0, diffWeight=0, estValueYi=0
    base_diff = compute_etf_diff(
        meta=KNOWN_ACTIVE_ETFS["00981A"],
        code="00981A",
        curr_date="2026-12-30",
        curr_holdings=curr_h,
        prev_snapshot=None,
        tw_price_map={"2330": 1050.0},
        tw_name_map={},
    )
    assert base_diff["status"] == "baseline" and base_diff["netEstValueYi"] == 0.0
    assert all(r["diffShares"] == 0 and r["diffWeight"] == 0.0 and r["action"] == "hold" for r in base_diff["holdings"])
    print("  [PASS] Baseline snapshot keeps diffShares=0 / diffWeight=0 / status=baseline")

    # 10. Legacy 11/30 (>10 days) & dirty bracketed snapshots must be ignored
    legacy_snaps = [
        ("2026-11-30", {"date": "2026-11-30", "etfs": {"00983A": {"asOfDate": "2026-11-30", "holdings": [{"code": "TSLA", "shares": 100, "weight": 8.0}]}}}),
        ("2026-12-28", {"date": "2026-12-28", "etfs": {"00983A": {"asOfDate": "2026-12-28", "source": "moneydj", "holdings": [{"code": "Tesla(TSLA.US)", "shares": 100, "weight": 8.0}]}}}),
    ]
    assert find_prev_etf_snapshot(legacy_snaps, "00983A", "2026-12-30", [{"code": "TSLA", "shares": 120, "weight": 8.5}], curr_source="etfinfo") is None
    print("  [PASS] Legacy 11/30 (>10d), cross-source & bracketed snapshots rejected cleanly")

    # 11. latestMarket AUM/NAV/premium decoding + US estValueYi from AUM * weight% + flow noise + pressureLevel
    lm_nd = [
        {"aum": 1, "nav": 2, "price": 3, "premium": 4, "beneficiaries": 5},
        10000000000, 10.0, 9.93, -0.7, 50000,
        {"snapshotDate": 7, "holdings": 8},
        "2026-12-30",
        [9],
        {"code": 10, "name": 11, "weight": 12, "shares": 13, "unit": 14, "assetType": 15},
        "TSLA US", "特斯拉公司", 10.0, 100000, "股", "stock",
    ]
    _, _, _, lm_info = parse_etfinfo_holdings_html(
        f'<script type="application/json" id="__NUXT_DATA__">{json.dumps(lm_nd, ensure_ascii=False)}</script>',
        default_market="US",
    )
    assert lm_info["aumYi"] == 100.0 and lm_info["premiumPct"] == -0.7 and lm_info["units"] == 1000000000.0
    us_diff = compute_etf_diff(
        meta=KNOWN_ACTIVE_ETFS["00983A"],
        code="00983A",
        curr_date="2026-12-30",
        curr_holdings=[
            {"code": "TSLA", "name": "特斯拉公司", "shares": 102000, "weight": 10.0},
            {"code": "NVDA", "name": "輝達", "shares": 120000, "weight": 8.0},
        ],
        prev_snapshot={
            "asOfDate": "2026-12-29",
            "marketInfo": {"aumYi": 98.0, "units": 980000000.0},
            "holdings": [
                {"code": "TSLA", "name": "特斯拉公司", "shares": 100000, "weight": 9.8},
                {"code": "NVDA", "name": "輝達", "shares": 100000, "weight": 6.5},
            ],
        },
        tw_price_map={},
        tw_name_map={},
        market_info={"aumYi": 100.0, "nav": 10.0, "etfPrice": 9.93, "premiumPct": -0.7, "units": 1000000000.0},
    )
    us_by = {r["code"]: r for r in us_diff["holdings"]}
    assert us_by["TSLA"]["activeSignal"] == "flow", f"Expected TSLA flow, got {us_by['TSLA']}"
    assert us_by["NVDA"]["activeSignal"] == "active", f"Expected NVDA active, got {us_by['NVDA']}"
    assert us_by["TSLA"]["estValueYi"] is not None and us_by["TSLA"]["estValueYi"] > 0
    assert us_by["TSLA"]["nearCap"] is True
    assert us_diff["pressureLevel"] == "yellow"
    print("  [PASS] latestMarket AUM/NAV/premium, US estValueYi, flow noise & pressureLevel")

    # 12. attach_aum_ranks ranks TW and US independently
    sample_rank = [
        {"code": "A", "market": "TW", "aumYi": 100.0},
        {"code": "B", "market": "TW", "aumYi": 300.0},
        {"code": "C", "market": "US", "aumYi": 50.0},
        {"code": "D", "market": "US", "aumYi": 150.0},
    ]
    attach_aum_ranks(sample_rank)
    rm = {x["code"]: x for x in sample_rank}
    assert rm["B"]["aumRank"] == 1 and rm["B"]["aumSharePct"] == 75.0
    assert rm["D"]["aumRank"] == 1 and rm["D"]["aumSharePct"] == 75.0
    assert rm["A"]["aumRank"] == 2 and rm["C"]["aumRank"] == 2
    print("  [PASS] attach_aum_ranks ranks TW and US separately with share%")

    # 13. Multi-wave snapshot bucketing: Wave 1 (12-31) must NOT clobber Wave 1's 12-30 snapshot
    with tempfile.TemporaryDirectory() as td:
        tmp_out = Path(td) / "aetf"
        snap_dir = tmp_out / "snapshots"
        snap_dir.mkdir(parents=True, exist_ok=True)
        (snap_dir / "2026-12-30.json").write_text(
            json.dumps(
                {
                    "date": "2026-12-30",
                    "etfs": {
                        "00981A": {"code": "00981A", "asOfDate": "2026-12-30", "holdings": [{"code": "2330", "shares": 1000, "weight": 10.0}]},
                        "00406A": {"code": "00406A", "asOfDate": "2026-12-30", "holdings": [{"code": "2330", "shares": 500, "weight": 8.0}]},
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        mixed_payload = dict(demo)
        mixed_payload["isDemo"] = False
        mixed_payload["date"] = "2026-12-31"
        mixed_snaps = {
            "00981A": {"code": "00981A", "asOfDate": "2026-12-31", "holdings": [{"code": "2330", "shares": 1200, "weight": 10.5}]},
            "00406A": {"code": "00406A", "asOfDate": "2026-12-30", "holdings": [{"code": "2330", "shares": 500, "weight": 8.0}]},
        }
        save_outputs(tmp_out, mixed_payload, snapshot_etfs=mixed_snaps, write_snapshot=True)
        d30 = json.loads((snap_dir / "2026-12-30.json").read_text(encoding="utf-8"))
        d31 = json.loads((snap_dir / "2026-12-31.json").read_text(encoding="utf-8"))
        assert d30["etfs"]["00981A"]["holdings"][0]["shares"] == 1000, "2026-12-30 00981A was clobbered!"
        assert d31["etfs"]["00981A"]["holdings"][0]["shares"] == 1200, "2026-12-31 00981A missing!"
        assert "00406A" not in d31["etfs"], "2026-12-30 00406A leaked into 2026-12-31!"
    print("  [PASS] Multi-wave snapshot bucketing preserves prior-day snapshots")

    # 14. Partial top-10 MoneyDJ fallback must set cashBufferPct=None (not misleading 81%+)
    mdj_partial = [{"code": f"S{i}", "name": f"S{i}", "shares": 1000, "weight": 1.9} for i in range(10)]
    mdj_diff = compute_etf_diff(
        meta=KNOWN_ACTIVE_ETFS["00988A"],
        code="00988A",
        curr_date="2026-12-30",
        curr_holdings=mdj_partial,
        prev_snapshot=None,
        tw_price_map={},
        tw_name_map={},
        source_name="moneydj",
    )
    assert mdj_diff["cashBufferPct"] is None, f"Expected None cashBufferPct for MoneyDJ partial, got {mdj_diff['cashBufferPct']}"
    full_h = [{"code": f"F{i}", "name": f"F{i}", "shares": 1000, "weight": 3.1} for i in range(30)]
    full_diff = compute_etf_diff(
        meta=KNOWN_ACTIVE_ETFS["00988A"],
        code="00988A",
        curr_date="2026-12-30",
        curr_holdings=full_h,
        prev_snapshot=None,
        tw_price_map={},
        tw_name_map={},
        source_name="etfinfo",
    )
    assert full_diff["cashBufferPct"] == 7.0, f"Expected 7.0 cashBufferPct for full holdings, got {full_diff['cashBufferPct']}"
    print("  [PASS] Partial MoneyDJ top-10 sets cashBufferPct=None; full holdings keep real cash buffer")

    print("[SELF-TEST] All 14 test suites passed!")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="TW-Pro Active ETF Daily Holdings Scraper")
    parser.add_argument("--out-dir", default="data/aetf", help="Output directory for JSON files")
    parser.add_argument("--self-test", action="store_true", help="Run offline unit tests")
    parser.add_argument("--seed-demo", action="store_true", help="Generate initial demo latest.json & index.json")
    parser.add_argument("--limit", type=int, default=0, help="Limit number of ETFs to fetch (for smoke testing)")
    parser.add_argument("--codes", default="", help="Comma-separated ETF codes to fetch (for smoke testing)")
    args = parser.parse_args()

    if args.self_test:
        return run_self_test()

    out_dir = Path(args.out_dir)
    if args.seed_demo:
        demo = build_demo_payload()
        save_outputs(out_dir, demo, write_snapshot=False)
        print(f"[SEED] Wrote demo {out_dir / 'latest.json'} & {out_dir / 'index.json'} ({demo['meta']['totalEtfs']} ETFs)")
        return 0

    only_codes = [c for c in args.codes.split(",") if c.strip()] if args.codes else None
    return run_live(out_dir, limit=args.limit, only_codes=only_codes)


if __name__ == "__main__":
    raise SystemExit(main())
