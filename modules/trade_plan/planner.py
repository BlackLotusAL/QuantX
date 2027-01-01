"""Module 2 Core Service: Privacy-Guarded Structured TradePlan Generator & Review Workflow.

Architectural Invariants:
  1. Reads holdings EXCLUSIVELY through `PortfolioQueryPort.get_portfolio_snapshot()` (never queries `pms_*`).
  2. Enforces strict Privacy-by-Schema before any LLM call (0 PII, 0 absolute capital totals, 0 qty).
  3. Zero exchange API keys and zero order execution logic.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Optional

from shared.symbols import resolve_asset_name
from modules.trade_plan.llm_client import OpenAICompatibleLLMClient
from modules.trade_plan.sources import FreeNewsAndQuoteAdapter
from modules.trade_plan.store import SQLiteTradePlanStore
from shared.contracts import (
    PlanAction,
    PlanOutcomeTag,
    PlanReasonItem,
    PlanStatus,
    PortfolioSnapshotItem,
    TradePlanItem,
)
from shared.decimal_utils import fmt_dec, to_decimal
from shared.ports import LLMClientPort, NewsAndQuotePort, PortfolioQueryPort


ALLOWED_SNAPSHOT_KEYS = frozenset(
    {
        "account",
        "symbol",
        "market",
        "currency",
        "avg_cost",
        "reference_price",
        "unrealized_pnl_pct",
        "group_weight_pct",
    }
)

FORBIDDEN_PRIVACY_KEYS = frozenset(
    {
        "qty",
        "quantity",
        "market_value",
        "cost_basis",
        "total_assets",
        "net_deposit",
        "cash_balance",
        "unrealized_pnl",
        "realized_pnl",
        "account_number",
        "card_no",
        "id_card",
        "email",
        "phone",
        "password",
    }
)

ACCOUNT_TO_VENUE: dict[str, str] = {
    "binance": "Binance",
    "binance_spot": "Binance",
    "binance_futures": "Binance",
    "binance_quant": "Binance",
    "okx": "OKX",
    "okx_trading": "OKX",
    "okx_funding": "OKX",
    "za_bank": "ZA Bank",
    "eastmoney": "东方财富",
    "ant_fund": "蚂蚁基金",
}

STABLE_SKIP_SYMBOLS = frozenset({"USDT", "USDC", "U", "USD1", "HKD_A_ACC", "GAOTENG_USD_MMF"})

TRADE_PLAN_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["plans"],
    "properties": {
        "plans": {
            "type": "array",
            "items": {
                "type": "object",
                "required": [
                    "venue",
                    "target_symbol",
                    "currency",
                    "action",
                    "reference_price",
                    "suggested_position_pct",
                    "stop_loss_price",
                    "take_profit_price",
                    "bull_reasons",
                    "bear_reasons",
                    "invalidation_condition",
                ],
                "properties": {
                    "venue": {"type": "string", "enum": ["Binance", "OKX", "ZA Bank", "东方财富", "蚂蚁基金"]},
                    "target_symbol": {"type": "string"},
                    "currency": {"type": "string", "enum": ["CNY", "HKD", "USD", "USDT"]},
                    "action": {"type": "string", "enum": ["BUY", "ADD", "HOLD", "TRIM", "EXIT"]},
                    "reference_price": {"type": "string"},
                    "suggested_position_pct": {"type": "number"},
                    "stop_loss_price": {"type": "string"},
                    "take_profit_price": {"type": "string"},
                    "bull_reasons": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["point"],
                            "properties": {
                                "point": {"type": "string"},
                                "source_url": {"type": "string"},
                                "source_name": {"type": "string"},
                                "published_at": {"type": "string"},
                            },
                        },
                    },
                    "bear_reasons": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["point"],
                            "properties": {
                                "point": {"type": "string"},
                                "source_url": {"type": "string"},
                                "source_name": {"type": "string"},
                                "published_at": {"type": "string"},
                            },
                        },
                    },
                    "invalidation_condition": {"type": "string"},
                },
            },
        }
    },
}

SYSTEM_PROMPT = (
    "你是 QuantX 个人金融终端的主观投研分析师。你仅输出结构化交易计划，不执行任何下单。\n"
    "严格要求：\n"
    "1. 只返回合法 JSON 对象：{\"plans\": [...]}，不要附加任何解释或 Markdown。\n"
    "2. 每个 plan 必须包含字段：venue (Binance/OKX/ZA Bank/东方财富/蚂蚁基金), target_symbol, currency, "
    "action (BUY/ADD/HOLD/TRIM/EXIT), reference_price (字符串小数), suggested_position_pct (同币种组内仓位变化比例数字), "
    "stop_loss_price (字符串小数), take_profit_price (字符串小数), bull_reasons (数组，元素含 point/source_url/source_name/published_at), "
    "bear_reasons (数组，元素含 point), invalidation_condition (清晰的逻辑证伪条件)。\n"
    "3. 严禁虚构不存在的信源 URL；若资讯列表中有匹配条目必须引用原 URL 与发布时间，若无外部资讯则基于持仓盈亏与权重结构给出客观分析并留空 source_url。\n"
    "4. 不同币种组完全独立，禁止做跨币种汇率换算。"
)


def sanitize_portfolio_for_llm(items: list[PortfolioSnapshotItem]) -> list[dict[str, str]]:
    """Enforce strict Privacy-by-Schema before building any external LLM prompt."""
    sanitized: list[dict[str, str]] = []
    for item in items:
        dumped = item.model_dump()
        clean = {k: str(dumped[k]) for k in ALLOWED_SNAPSHOT_KEYS if k in dumped}
        # Defensive invariant assertion
        leaked = set(clean.keys()) & FORBIDDEN_PRIVACY_KEYS
        if leaked:
            raise ValueError(f"Privacy violation: forbidden keys detected {leaked}")
        sanitized.append(clean)
    return sanitized


def _venue_from_account(account: str) -> str:
    a = (account or "").lower()
    if a in ACCOUNT_TO_VENUE:
        return ACCOUNT_TO_VENUE[a]
    if a.startswith("binance"):
        return "Binance"
    if a.startswith("okx"):
        return "OKX"
    return "Binance"


def _normalize_venue(raw: str, fallback_account: str = "") -> str:
    valid = {"Binance", "OKX", "ZA Bank", "东方财富", "蚂蚁基金"}
    if raw in valid:
        return raw
    low = (raw or "").strip().lower()
    if "binance" in low or "币安" in low:
        return "Binance"
    if "okx" in low or "欧易" in low:
        return "OKX"
    if "za" in low or "众安" in low:
        return "ZA Bank"
    if "eastmoney" in low or "东方财富" in low:
        return "东方财富"
    if "ant" in low or "蚂蚁" in low:
        return "蚂蚁基金"
    return _venue_from_account(fallback_account)


def _new_plan_id() -> str:
    date_tag = datetime.now(timezone.utc).strftime("%Y%m%d")
    return f"PLAN-{date_tag}-{uuid.uuid4().hex[:6].upper()}"


class TradePlanService:
    """Orchestrates Module 2: Snapshot Read -> Free Sources -> Structured Plan Generation -> Store."""

    def __init__(
        self,
        store: SQLiteTradePlanStore,
        portfolio_query: PortfolioQueryPort,
        news_adapter: Optional[NewsAndQuotePort] = None,
        llm_client: Optional[LLMClientPort] = None,
    ) -> None:
        self.store = store
        self.portfolio_query = portfolio_query
        self.news_adapter = news_adapter or FreeNewsAndQuoteAdapter()
        self.llm_client = llm_client
        # Recorded in memory for transparency & P2 privacy contract testing
        self.last_llm_request_payload: Optional[dict[str, Any]] = None

    @property
    def llm_configured(self) -> bool:
        if self.llm_client is None:
            return False
        if isinstance(self.llm_client, OpenAICompatibleLLMClient):
            return self.llm_client.is_configured
        return True

    @property
    def llm_model(self) -> str:
        if isinstance(self.llm_client, OpenAICompatibleLLMClient):
            return self.llm_client.model if self.llm_client.is_configured else ""
        return type(self.llm_client).__name__ if self.llm_client else ""

    def list_plans(
        self,
        status: Optional[str] = None,
        venue: Optional[str] = None,
        symbol: Optional[str] = None,
        limit: int = 100,
    ) -> list[TradePlanItem]:
        return self.store.list_plans(status=status, venue=venue, symbol=symbol, limit=limit)

    def get_plan(self, plan_id: str) -> Optional[TradePlanItem]:
        return self.store.get_plan(plan_id)

    def decide_plan(self, plan_id: str, status: PlanStatus, decision_note: str = "") -> Optional[TradePlanItem]:
        return self.store.update_decision(plan_id, status=status, decision_note=decision_note)

    def review_plan(
        self,
        plan_id: str,
        outcome_tag: Optional[PlanOutcomeTag],
        outcome_note: str = "",
    ) -> Optional[TradePlanItem]:
        return self.store.update_review(plan_id, outcome_tag=outcome_tag, outcome_note=outcome_note)

    def delete_plan(self, plan_id: str) -> bool:
        return self.store.delete_plan(plan_id)

    def status_summary(self) -> dict[str, Any]:
        counts = self.store.counts_by_status()
        return {
            "counts": counts,
            "llm_configured": self.llm_configured,
            "llm_model": self.llm_model,
        }

    def generate_plans(
        self,
        symbols: Optional[list[str]] = None,
        focus_note: str = "",
        hours: int = 48,
        max_plans: int = 3,
        use_live_sources: bool = True,
    ) -> dict[str, Any]:
        # 1. Read strictly desensitized snapshot via PortfolioQueryPort
        raw_snapshot = self.portfolio_query.get_portfolio_snapshot()
        selected = self._select_target_holdings(raw_snapshot, symbols=symbols, max_plans=max_plans)
        sanitized_snapshot = sanitize_portfolio_for_llm(selected)

        # 2. Fetch free news & quotes (fail-soft)
        target_syms = [it["symbol"] for it in sanitized_snapshot]
        if symbols:
            for s in symbols:
                su = s.strip().upper()
                if su and su not in target_syms:
                    target_syms.append(su)

        recent_news: list[dict[str, Any]] = []
        latest_quotes: dict[str, dict[str, Any]] = {}
        if use_live_sources:
            try:
                recent_news = self.news_adapter.fetch_recent_news(target_syms, hours=hours)
            except Exception:
                recent_news = []
            try:
                latest_quotes = self.news_adapter.fetch_latest_quotes(selected)
            except Exception:
                latest_quotes = {}

        # Merge fresh quote reference price into sanitized payload (still zero qty / zero capital!)
        enriched_snapshot = []
        for row in sanitized_snapshot:
            q = latest_quotes.get(row["symbol"])
            enriched = dict(row)
            if q and q.get("price"):
                enriched["reference_price"] = str(q["price"])
            enriched_snapshot.append(enriched)

        # 3. Assemble privacy-checked payload
        llm_payload: dict[str, Any] = {
            "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "portfolio_snapshot": enriched_snapshot,
            "requested_symbols": [s.strip().upper() for s in (symbols or []) if s.strip()],
            "focus_note": focus_note.strip(),
            "recent_news": recent_news[:12],
        }
        self.last_llm_request_payload = llm_payload

        # 4. Call configured LLMClientPort OR fallback cleanly to offline structured planner
        mode = "llm"
        warning = ""
        raw_plans: list[dict[str, Any]] = []

        if self.llm_configured and self.llm_client is not None:
            try:
                user_prompt = json.dumps(llm_payload, ensure_ascii=False, indent=2)
                result = self.llm_client.generate_json(SYSTEM_PROMPT, user_prompt, TRADE_PLAN_JSON_SCHEMA)
                raw_plans = result.get("plans") or []
                if not raw_plans and "target_symbol" in result:
                    raw_plans = [result]
            except Exception as exc:
                mode = "fallback"
                warning = f"LLM 调用失败，已降级为本地规则生成（{exc}）"
                raw_plans = self._build_fallback_plans(enriched_snapshot, recent_news, symbols=symbols, max_plans=max_plans)
        else:
            mode = "offline_rule"
            raw_plans = self._build_fallback_plans(enriched_snapshot, recent_news, symbols=symbols, max_plans=max_plans)

        # 5. Validate against strict TradePlanItem Pydantic contract & persist
        acct_lookup = {it["symbol"].upper(): it["account"] for it in enriched_snapshot}
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        validated: list[TradePlanItem] = []

        for raw in raw_plans[: max(1, max_plans)]:
            sym = str(raw.get("target_symbol") or "").strip().upper()
            if not sym:
                continue
            venue = _normalize_venue(str(raw.get("venue") or ""), acct_lookup.get(sym, ""))
            ccy = str(raw.get("currency") or "USDT").strip().upper()
            if ccy not in ("CNY", "HKD", "USD", "USDT"):
                ccy = "USDT"
            try:
                action = PlanAction(str(raw.get("action") or "HOLD").strip().upper())
            except ValueError:
                action = PlanAction.HOLD

            ref_p = fmt_dec(to_decimal(raw.get("reference_price"), default=Decimal("0")), 4)
            sl_p = fmt_dec(to_decimal(raw.get("stop_loss_price"), default=Decimal("0")), 4)
            tp_p = fmt_dec(to_decimal(raw.get("take_profit_price"), default=Decimal("0")), 4)
            pos_pct = float(raw.get("suggested_position_pct") or 0.0)

            bull = [
                PlanReasonItem(
                    point=str(r.get("point", "")).strip(),
                    source_url=str(r.get("source_url", "")).strip(),
                    source_name=str(r.get("source_name", "")).strip(),
                    published_at=str(r.get("published_at", "")).strip(),
                )
                if isinstance(r, dict)
                else PlanReasonItem(point=str(r).strip())
                for r in (raw.get("bull_reasons") or [])
                if (isinstance(r, dict) and r.get("point")) or (not isinstance(r, dict) and str(r).strip())
            ]
            bear = [
                PlanReasonItem(
                    point=str(r.get("point", "")).strip(),
                    source_url=str(r.get("source_url", "")).strip(),
                    source_name=str(r.get("source_name", "")).strip(),
                    published_at=str(r.get("published_at", "")).strip(),
                )
                if isinstance(r, dict)
                else PlanReasonItem(point=str(r).strip())
                for r in (raw.get("bear_reasons") or [])
                if (isinstance(r, dict) and r.get("point")) or (not isinstance(r, dict) and str(r).strip())
            ]

            validated.append(
                TradePlanItem(
                    id=_new_plan_id(),
                    created_at=now_iso,
                    venue=venue,  # type: ignore[arg-type]
                    target_symbol=sym,
                    asset_name=resolve_asset_name(sym),
                    currency=ccy,
                    action=action,
                    reference_price=ref_p,
                    suggested_position_pct=round(pos_pct, 2),
                    stop_loss_price=sl_p,
                    take_profit_price=tp_p,
                    bull_reasons=bull or [PlanReasonItem(point="持仓权重与趋势结构支撑当前计划")],
                    bear_reasons=bear or [PlanReasonItem(point="需防范流动性波动与短期回撤风险")],
                    invalidation_condition=str(raw.get("invalidation_condition") or f"日线收盘有效跌破止损位 {sl_p}").strip(),
                    status=PlanStatus.PENDING,
                    updated_at=now_iso,
                )
            )

        saved = self.store.insert_plans(validated)
        diagnostics = getattr(self.news_adapter, "last_diagnostics", {})
        return {
            "mode": mode,
            "warning": warning,
            "generated_count": len(saved),
            "news_fetched": len(recent_news),
            "quotes_refreshed": len(latest_quotes),
            "sources": diagnostics,
            "plans": [p.model_dump() for p in saved],
        }

    def _select_target_holdings(
        self,
        snapshot: list[PortfolioSnapshotItem],
        symbols: Optional[list[str]],
        max_plans: int,
    ) -> list[PortfolioSnapshotItem]:
        if symbols:
            wanted = {s.strip().upper() for s in symbols if s.strip()}
            matched = [it for it in snapshot if it.symbol.upper() in wanted]
            if matched:
                return matched[: max(1, max_plans)]

        # Exclude stablecoins / cash-equivalent MMFs when auto-selecting top active positions
        active = [it for it in snapshot if it.symbol.upper() not in STABLE_SKIP_SYMBOLS]
        if not active:
            active = list(snapshot)

        # Pick highest-weight positions across distinct currencies first for balanced cross-market coverage
        active.sort(key=lambda x: to_decimal(x.group_weight_pct), reverse=True)
        picked: list[PortfolioSnapshotItem] = []
        seen_ccy: set[str] = set()
        for it in active:
            if it.currency not in seen_ccy:
                picked.append(it)
                seen_ccy.add(it.currency)
            if len(picked) >= max_plans:
                break
        for it in active:
            if len(picked) >= max_plans:
                break
            if it not in picked:
                picked.append(it)
        return picked

    def _build_fallback_plans(
        self,
        snapshot: list[dict[str, str]],
        recent_news: list[dict[str, Any]],
        symbols: Optional[list[str]],
        max_plans: int,
    ) -> list[dict[str, Any]]:
        """Deterministic rule-based plan generator when no LLM API key is configured yet."""
        targets = list(snapshot)
        if not targets:
            # Handle empty portfolio or custom requested symbol cleanly
            fallback_syms = [s.strip().upper() for s in (symbols or ["BTC"]) if s.strip()]
            for sym in fallback_syms[:max_plans]:
                ccy = "CNY" if sym.isdigit() else ("HKD" if sym.endswith(".HK") else ("USDT" if sym in ("BTC", "ETH", "SOL", "BNB") else "USD"))
                acct = "eastmoney" if ccy == "CNY" else ("za_bank" if ccy in ("HKD", "USD") else "binance")
                targets.append(
                    {
                        "account": acct,
                        "symbol": sym,
                        "market": "CRYPTO" if ccy == "USDT" else "EQUITY",
                        "currency": ccy,
                        "avg_cost": "0",
                        "reference_price": "100",
                        "unrealized_pnl_pct": "0",
                        "group_weight_pct": "10.00",
                    }
                )

        plans: list[dict[str, Any]] = []
        for it in targets[:max_plans]:
            sym = it["symbol"]
            ccy = it["currency"]
            venue = _venue_from_account(it["account"])
            ref = to_decimal(it.get("reference_price"), default=Decimal("0"))
            cost = to_decimal(it.get("avg_cost"), default=Decimal("0"))
            if ref <= 0:
                ref = cost if cost > 0 else Decimal("1")
            pnl_pct = to_decimal(it.get("unrealized_pnl_pct"), default=Decimal("0"))
            weight = to_decimal(it.get("group_weight_pct"), default=Decimal("0"))

            # Structured risk-reward decision heuristic
            if pnl_pct >= Decimal("20") and weight >= Decimal("25"):
                action = "TRIM"
                pos_pct = -5.0
                sl = ref * Decimal("0.93")
                tp = ref * Decimal("1.12")
                invalidation = f"放量突破 {fmt_dec(ref * Decimal('1.08'), 4)} 且基本面催化持续则暂停减仓"
            elif pnl_pct <= Decimal("-12") and weight < Decimal("20"):
                action = "ADD"
                pos_pct = 5.0
                sl = ref * Decimal("0.90")
                tp = ref * Decimal("1.18")
                invalidation = f"有效跌破止损位 {fmt_dec(sl, 4)} 且连续 3 日无法收回则放弃加仓"
            elif cost <= 0:
                action = "HOLD"
                pos_pct = 0.0
                sl = ref * Decimal("0.92")
                tp = ref * Decimal("1.15")
                invalidation = f"价格跌破 {fmt_dec(sl, 4)} 触发防守评估"
            else:
                action = "HOLD"
                pos_pct = 0.0
                sl = ref * Decimal("0.92")
                tp = ref * Decimal("1.15")
                invalidation = f"收盘有效跌破 {fmt_dec(sl, 4)} 或同币种权重超 35% 时重新评估"

            # Attach matched live free news with exact source URL & published timestamp
            matched_news = [
                n for n in recent_news
                if sym in (n.get("matched_symbols") or []) or sym.split(".")[0] in (n.get("title", "").upper())
            ]
            bull_reasons: list[dict[str, str]] = []
            for n in matched_news[:2]:
                bull_reasons.append(
                    {
                        "point": n.get("title", ""),
                        "source_url": n.get("url", ""),
                        "source_name": n.get("source", ""),
                        "published_at": n.get("published_at", ""),
                    }
                )
            if not bull_reasons:
                bull_reasons.append(
                    {
                        "point": f"同币种组内当前权重 {fmt_dec(weight, 2)}%，浮盈亏 {fmt_dec(pnl_pct, 2)}%，维持清晰盈亏比框架",
                        "source_url": "",
                        "source_name": "本地持仓结构",
                        "published_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    }
                )

            bear_reasons = [
                {
                    "point": f"若市场情绪转弱跌破 {fmt_dec(sl, 4)}，需严格执行纪律防止回撤扩大",
                    "source_url": "",
                    "source_name": "风控边界",
                    "published_at": "",
                }
            ]
            if weight >= Decimal("25"):
                bear_reasons.append(
                    {
                        "point": f"单一标的在 {ccy} 组内占比达 {fmt_dec(weight, 2)}%，存在集中度波动风险",
                        "source_url": "",
                        "source_name": "仓位集中度",
                        "published_at": "",
                    }
                )

            plans.append(
                {
                    "venue": venue,
                    "target_symbol": sym,
                    "currency": ccy,
                    "action": action,
                    "reference_price": fmt_dec(ref, 4),
                    "suggested_position_pct": pos_pct,
                    "stop_loss_price": fmt_dec(sl, 4),
                    "take_profit_price": fmt_dec(tp, 4),
                    "bull_reasons": bull_reasons,
                    "bear_reasons": bear_reasons,
                    "invalidation_condition": invalidation,
                }
            )
        return plans
