"""Module 2 Free News & Quote Adapter (Binance Announcements + AkShare/Eastmoney + TickFlow.free)."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from shared.contracts import PortfolioSnapshotItem


_DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) QuantX/0.3",
    "Accept": "application/json, text/plain, */*",
}


def _http_get_json(url: str, timeout: float = 3.0) -> Any:
    req = urllib.request.Request(url, headers=_DEFAULT_HEADERS, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw)


def _ts_ms_to_iso(ts_ms: int | float) -> str:
    try:
        dt = datetime.fromtimestamp(float(ts_ms) / 1000.0, tz=timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class FreeNewsAndQuoteAdapter:
    """Default pluggable `NewsAndQuotePort` backed by free public sources.

    Combines:
      1. Binance Official Announcements CMS + Public 24h Ticker
      2. AkShare (if installed) / Eastmoney public fast-news & quote APIs
      3. TickFlow.free() (if installed) / Yahoo public chart quote fallback
    All requests are short-timeout and fail-soft so offline usage never blocks.
    """

    def __init__(self, timeout: float = 3.0, tickflow_api_key: str = "") -> None:
        self.timeout = timeout
        self.tickflow_api_key = tickflow_api_key
        self.last_diagnostics: dict[str, Any] = {"sources_ok": [], "sources_failed": []}

    def fetch_recent_news(self, symbols: list[str], hours: int = 48) -> list[dict[str, Any]]:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=max(1, hours))
        clean_syms = [s.upper().strip() for s in symbols if s and s.strip()]
        ok_sources: list[str] = []
        failed_sources: list[str] = []
        items: list[dict[str, Any]] = []

        tasks = {
            "binance_announcements": self._fetch_binance_announcements,
            "eastmoney_cls_flash": self._fetch_cn_flash_news,
        }

        with ThreadPoolExecutor(max_workers=3) as pool:
            futs = {pool.submit(fn): name for name, fn in tasks.items()}
            for fut in as_completed(futs):
                name = futs[fut]
                try:
                    rows = fut.result()
                    if rows:
                        ok_sources.append(name)
                        items.extend(rows)
                    else:
                        failed_sources.append(f"{name}:empty")
                except Exception as exc:
                    failed_sources.append(f"{name}:{type(exc).__name__}")

        # Filter by recency and prioritize symbol-matching items
        filtered: list[dict[str, Any]] = []
        for it in items:
            pub = it.get("published_at", "")
            try:
                dt = datetime.fromisoformat(pub.replace("Z", "+00:00"))
                if dt < cutoff:
                    continue
            except Exception:
                pass
            title_up = (it.get("title", "") + " " + it.get("summary", "")).upper()
            matched = [s for s in clean_syms if s in title_up or s.split(".")[0] in title_up]
            it["matched_symbols"] = matched
            filtered.append(it)

        filtered.sort(key=lambda x: (len(x.get("matched_symbols", [])) > 0, x.get("published_at", "")), reverse=True)
        self.last_diagnostics = {"sources_ok": ok_sources, "sources_failed": failed_sources}
        return filtered[:20]

    def fetch_latest_quotes(self, items: list[PortfolioSnapshotItem]) -> dict[str, dict[str, Any]]:
        """Best-effort free quote refresh keyed by symbol."""
        quotes: dict[str, dict[str, Any]] = {}
        seen: set[str] = set()
        targets: list[PortfolioSnapshotItem] = []
        for it in items:
            if it.symbol not in seen and it.symbol not in ("USDT", "USDC", "U", "USD1", "HKD_A_ACC", "GAOTENG_USD_MMF"):
                seen.add(it.symbol)
                targets.append(it)

        # Try optional TickFlow.free() first for equities if installed
        tf_quotes = self._try_tickflow_quotes(targets)
        quotes.update(tf_quotes)

        remaining = [t for t in targets if t.symbol not in quotes][:12]
        if not remaining:
            return quotes

        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = {pool.submit(self._fetch_single_quote, it): it.symbol for it in remaining}
            for fut in as_completed(futs):
                sym = futs[fut]
                try:
                    q = fut.result()
                    if q:
                        quotes[sym] = q
                except Exception:
                    continue
        return quotes

    def _fetch_binance_announcements(self) -> list[dict[str, Any]]:
        url = (
            "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query"
            "?type=1&catalogId=48&pageNo=1&pageSize=10"
        )
        data = _http_get_json(url, timeout=self.timeout)
        articles = (data.get("data") or {}).get("catalogs") or []
        out: list[dict[str, Any]] = []
        for cat in articles:
            for art in cat.get("articles") or []:
                code = art.get("code", "")
                title = (art.get("title") or "").strip()
                if not title:
                    continue
                out.append(
                    {
                        "source": "Binance 官方公告",
                        "title": title,
                        "summary": title,
                        "url": f"https://www.binance.com/en/support/announcement/{code}" if code else "https://www.binance.com/en/support/announcement",
                        "published_at": _ts_ms_to_iso(art.get("releaseDate", 0)),
                    }
                )
        return out

    def _fetch_cn_flash_news(self) -> list[dict[str, Any]]:
        # 1. Try optional AkShare if user installed it
        try:
            import akshare as ak  # type: ignore

            df = ak.stock_info_global_cls()
            out: list[dict[str, Any]] = []
            for _, row in df.head(12).iterrows():
                title = str(row.get("标题") or row.get("内容") or "").strip()
                if not title:
                    continue
                pub_date = str(row.get("发布日期") or "")
                pub_time = str(row.get("发布时间") or "00:00:00")
                out.append(
                    {
                        "source": "AkShare 财联社快讯",
                        "title": title[:140],
                        "summary": str(row.get("内容") or title)[:260],
                        "url": "https://www.cls.cn/telegraph",
                        "published_at": f"{pub_date}T{pub_time}+08:00" if pub_date else datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    }
                )
            if out:
                return out
        except Exception:
            pass

        # 2. Fallback: Eastmoney public 7x24 global finance telegraph JSON
        url = "https://np-listapi.eastmoney.com/comm/web/getFastNewsList?client=web&biz=web_724&fastColumn=102&sortEnd=&pageSize=10&req_trace=1"
        data = _http_get_json(url, timeout=self.timeout)
        rows = (data.get("data") or {}).get("fastNewsList") or []
        out = []
        for row in rows:
            title = (row.get("title") or row.get("summary") or "").strip()
            if not title:
                continue
            code = row.get("code", "")
            show_time = (row.get("showTime") or "").strip()
            pub_iso = show_time.replace(" ", "T") + "+08:00" if show_time else datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            out.append(
                {
                    "source": "东方财富 7x24 快讯",
                    "title": title[:140],
                    "summary": (row.get("summary") or title)[:260],
                    "url": f"https://finance.eastmoney.com/a/{code}.html" if code else "https://kuaixun.eastmoney.com/",
                    "published_at": pub_iso,
                }
            )
        return out

    def _try_tickflow_quotes(self, items: list[PortfolioSnapshotItem]) -> dict[str, dict[str, Any]]:
        try:
            from tickflow import TickFlow  # type: ignore

            tf = TickFlow(api_key=self.tickflow_api_key) if self.tickflow_api_key else TickFlow.free()
            quotes: dict[str, dict[str, Any]] = {}
            for it in items:
                if it.currency not in ("CNY", "HKD", "USD"):
                    continue
                try:
                    snap = tf.quote(it.symbol)
                    if snap and getattr(snap, "price", None):
                        quotes[it.symbol] = {
                            "price": str(snap.price),
                            "change_pct": str(getattr(snap, "change_pct", "0")),
                            "source": "TickFlow.free",
                            "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        }
                except Exception:
                    continue
            return quotes
        except Exception:
            return {}

    def _fetch_single_quote(self, item: PortfolioSnapshotItem) -> Optional[dict[str, Any]]:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        sym = item.symbol.upper().strip()

        # Crypto via Binance public 24h ticker
        if item.currency == "USDT":
            pair = sym if sym.endswith("USDT") else f"{sym}USDT"
            url = f"https://api.binance.com/api/v3/ticker/24hr?symbol={urllib.parse.quote(pair)}"
            data = _http_get_json(url, timeout=self.timeout)
            if "lastPrice" in data:
                return {
                    "price": str(data["lastPrice"]),
                    "change_pct": str(data.get("priceChangePercent", "0")),
                    "source": "Binance Ticker",
                    "fetched_at": now,
                }
            return None

        # A-share / ETF via Eastmoney public quote
        if item.currency == "CNY" and sym.isdigit() and len(sym) == 6:
            secid = f"1.{sym}" if sym.startswith(("5", "6", "9")) else f"0.{sym}"
            url = f"https://push2.eastmoney.com/api/qt/stock/get?secid={secid}&fields=f43,f170,f58"
            data = _http_get_json(url, timeout=self.timeout).get("data") or {}
            raw_p = data.get("f43")
            if isinstance(raw_p, (int, float)) and raw_p > 0:
                # ETFs (15/51/58) use 1/1000 scale, stocks use 1/100
                div = 1000.0 if sym.startswith(("15", "51", "56", "58")) else 100.0
                chg = data.get("f170", 0)
                chg_pct = round(chg / 100.0, 2) if isinstance(chg, (int, float)) else 0.0
                return {
                    "price": f"{raw_p / div:.4f}".rstrip("0").rstrip("."),
                    "change_pct": str(chg_pct),
                    "source": "东方财富行情",
                    "fetched_at": now,
                }
            return None

        # HK / US via Yahoo public chart API
        if item.currency in ("HKD", "USD"):
            ysym = sym
            if sym.endswith(".HK") and len(sym.split(".")[0]) == 5 and sym.startswith("0"):
                ysym = sym[1:]  # 09988.HK -> 9988.HK
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(ysym)}?range=5d&interval=1d"
            data = _http_get_json(url, timeout=self.timeout)
            meta = (((data.get("chart") or {}).get("result") or [{}])[0]).get("meta") or {}
            price = meta.get("regularMarketPrice")
            prev = meta.get("chartPreviousClose") or price
            if price:
                chg_pct = ((price - prev) / prev * 100.0) if prev else 0.0
                return {
                    "price": f"{price:.4f}".rstrip("0").rstrip("."),
                    "change_pct": f"{chg_pct:.2f}",
                    "source": "Yahoo Public",
                    "fetched_at": now,
                }
        return None
