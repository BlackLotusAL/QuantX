"""Freqtrade REST API v1 Adapter implementing QuantEnginePort."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional

import httpx

from shared.decimal_utils import ZERO, to_decimal


class FreqtradeRestAdapter:
    """Thin HTTP client talking to the Freqtrade Sidecar REST API."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8080",
        username: str = "",
        password: str = "",
        timeout: float = 0.5,
        health_cache_ttl: float = 10.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.auth = (username, password) if username else None
        self.timeout = timeout
        self.health_cache_ttl = health_cache_ttl
        self._health_cache: Optional[tuple[float, dict[str, Any]]] = None

    def _client(self) -> httpx.Client:
        return httpx.Client(base_url=self.base_url, auth=self.auth, timeout=self.timeout, trust_env=False)

    def health_check(self, force: bool = False) -> dict[str, Any]:
        import time

        now = time.monotonic()
        if not force and self._health_cache and (now - self._health_cache[0]) < self.health_cache_ttl:
            return self._health_cache[1]
        try:
            with self._client() as c:
                ping = c.get("/api/v1/ping")
                if ping.status_code != 200:
                    res = {"status": "OFFLINE", "url": self.base_url, "error": f"HTTP {ping.status_code}"}
                    self._health_cache = (now, res)
                    return res
                cfg_resp = c.get("/api/v1/show_config")
                cfg = cfg_resp.json() if cfg_resp.status_code == 200 else {}
                mode = "DRY-RUN" if cfg.get("dry_run", True) else "LIVE"
                if cfg.get("state") == "stopped":
                    mode = "STOPPED"
                res = {
                    "status": mode,
                    "url": self.base_url,
                    "strategy": cfg.get("strategy"),
                    "timeframe": cfg.get("timeframe"),
                    "trading_mode": cfg.get("trading_mode"),
                    "stake_currency": cfg.get("stake_currency", "USDT"),
                }
                self._health_cache = (now, res)
                return res
        except Exception as exc:
            res = {"status": "OFFLINE", "url": self.base_url, "error": str(exc)}
            self._health_cache = (now, res)
            return res

    def get_balance_usdt(self) -> Optional[Decimal]:
        try:
            with self._client() as c:
                resp = c.get("/api/v1/balance")
                if resp.status_code != 200:
                    return None
                data = resp.json()
                # Freqtrade /api/v1/balance provides `total` in stake currency
                return to_decimal(data.get("total"))
        except Exception:
            return None

    def get_open_positions(self) -> list[dict[str, Any]]:
        """Fetch active open positions including nominal leverage & liquidation distance."""
        try:
            with self._client() as c:
                resp = c.get("/api/v1/status")
                if resp.status_code != 200:
                    return []
                trades = resp.json()
                out = []
                for t in trades:
                    curr = to_decimal(t.get("current_rate"))
                    liq = to_decimal(t.get("liquidation_price"))
                    liq_buf_pct = ZERO
                    if curr > ZERO and liq > ZERO:
                        liq_buf_pct = abs(curr - liq) / curr * Decimal("100")
                    out.append(
                        {
                            "trade_id": t.get("trade_id"),
                            "pair": t.get("pair"),
                            "is_short": bool(t.get("is_short", False)),
                            "leverage": t.get("leverage", 1.0),
                            "stake_amount": str(to_decimal(t.get("stake_amount"))),
                            "open_rate": str(to_decimal(t.get("open_rate"))),
                            "current_rate": str(curr),
                            "liquidation_price": str(liq),
                            "liquidation_buffer_pct": f"{liq_buf_pct:.2f}",
                            "profit_abs": str(to_decimal(t.get("profit_abs"))),
                            "profit_pct": str(to_decimal(t.get("profit_pct"))),
                        }
                    )
                return out
        except Exception:
            return []

    def get_all_trades(self, limit: int = 500) -> list[dict[str, Any]]:
        with self._client() as c:
            resp = c.get("/api/v1/trades", params={"limit": limit})
            resp.raise_for_status()
            data = resp.json()
            return data.get("trades", []) if isinstance(data, dict) else data

    def stop_buy(self) -> bool:
        try:
            with self._client() as c:
                resp = c.post("/api/v1/stopbuy")
                return resp.status_code == 200
        except Exception:
            return False

    def force_exit_all(self) -> bool:
        try:
            with self._client() as c:
                resp = c.post("/api/v1/forceexit", json={"tradeid": "all"})
                return resp.status_code == 200
        except Exception:
            return False

    def start(self) -> bool:
        try:
            with self._client() as c:
                resp = c.post("/api/v1/start")
                return resp.status_code == 200
        except Exception:
            return False
