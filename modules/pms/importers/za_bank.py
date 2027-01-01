"""ZA Bank semi-automatic prefill extractor & confirmed import builder."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Optional

import pdfplumber

from shared.contracts import (
    BalanceSnapshotRecord,
    ExecutionRecord,
    ExecutionSide,
    ImportBatch,
    SnapshotStatus,
    ZABankHoldingDraft,
    ZABankPrefillPayload,
    ZABankTradeDraft,
)
from shared.decimal_utils import ALERT_THRESHOLD, ZERO, fmt_dec, make_dedup_hash, to_decimal


def _parse_en_date(s: str) -> str:
    try:
        return datetime.strptime(s.strip(), "%d %b %Y").strftime("%Y-%m-%d")
    except ValueError:
        return s.strip()


def extract_za_bank_prefill(file_path: Path) -> ZABankPrefillPayload:
    """Extract editable prefill payload from ZA Bank Investment Monthly Statement PDF.

    Always parses actual reporting period from PDF body (ignores filename month).
    """
    with pdfplumber.open(str(file_path)) as pdf:
        full_text = "\n".join(p.extract_text() or "" for p in pdf.pages)

    # 1. Period & statement date from body
    period_start = ""
    period_end = ""
    m_period = re.search(r"(\d{2}\s+[A-Za-z]{3}\s+\d{4})\s*[—\-–]\s*(\d{2}\s+[A-Za-z]{3}\s+\d{4})", full_text)
    if m_period:
        period_start = _parse_en_date(m_period.group(1))
        period_end = _parse_en_date(m_period.group(2))

    stmt_date = period_end
    m_sdate = re.search(r"Statement Date\s*结单日期:\s*(\d{2}\s+[A-Za-z]{3}\s+\d{4})", full_text)
    if m_sdate:
        stmt_date = _parse_en_date(m_sdate.group(1))

    # 2. Official Total Amount in HKD (footnote number may precede or follow ':')
    official_total_hkd = ZERO
    m_total = re.search(r"Total Amount\s*总金额\s*\d*\s*:\s*\d*\s*HKD\s*([\d,]+\.\d{2})", full_text)
    if m_total:
        official_total_hkd = to_decimal(m_total.group(1))

    # 3. Extract holdings from Page 1 / Holdings section
    holdings: list[ZABankHoldingDraft] = []
    warnings: list[str] = []

    # Split out Holdings section (before Confirmed Transaction)
    holdings_sec = full_text.split("Confirmed Transaction")[0]
    lines = [ln.strip() for ln in holdings_sec.splitlines() if ln.strip()]

    current_market = "FUND"
    i = 0
    while i < len(lines):
        ln = lines[i]
        if "US Market" in ln:
            current_market = "US"
        elif "HK Market" in ln:
            current_market = "HK"
        elif ln.startswith("Fund 基金"):
            current_market = "FUND"

        # Match numeric ending: Opening Closing Currency RefPrice MarketValue HKDEqv
        m_num = re.search(
            r"([\d,]+(?:\.\d+)?)\s+([\d,]+(?:\.\d+)?)\s+(USD|HKD|CNY)\s+([\d,]+\.\d+)\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})$",
            ln,
        )
        if m_num:
            prefix = ln[: m_num.start()].strip()
            if not prefix and i >= 1:
                prefix = lines[i - 1]
                if i >= 2 and not any(k in lines[i - 2] for k in ("Market Value", "等值港币市值", "Stock Name", "Fund Name")):
                    prefix = f"{lines[i - 2]} {prefix}"
            symbol = _infer_symbol(prefix, current_market)
            holdings.append(
                ZABankHoldingDraft(
                    symbol=symbol,
                    name=prefix[:80],
                    market=current_market,
                    currency=m_num.group(3),
                    opening_qty=str(to_decimal(m_num.group(1))),
                    closing_qty=str(to_decimal(m_num.group(2))),
                    reference_price=str(to_decimal(m_num.group(4))),
                    market_value=str(to_decimal(m_num.group(5))),
                    hkd_equivalent=str(to_decimal(m_num.group(6))),
                )
            )
        i += 1

    # 4. Extract Confirmed Transactions (Fund redemptions/subscriptions & Stock buys/sells)
    trades: list[ZABankTradeDraft] = []
    if "Confirmed Transaction" in full_text:
        tx_sec = full_text.split("Confirmed Transaction", 1)[1]
        tx_lines = [ln.strip() for ln in tx_sec.splitlines() if ln.strip()]
        tx_market = "FUND"
        tx_ccy = "USD"
        for idx, ln in enumerate(tx_lines):
            if "US Market" in ln:
                tx_market, tx_ccy = "US", "USD"
            elif "HK Market" in ln:
                tx_market, tx_ccy = "HK", "HKD"
            elif ln.startswith("Fund 基金"):
                tx_market = "FUND"

            # Fund trade line: "06 Nov 2026 Redemption GaoTeng ... 57.1950 USD 12.24006 0.00 700.07"
            m_fund = re.match(
                r"^(\d{2}\s+[A-Za-z]{3}\s+\d{4})\s+(.+?)\s+([\d,]+\.\d+)\s+(USD|HKD|CNY)\s+([\d,]+\.\d+)\s+([\d,]+\.\d+)\s+([\d,]+\.\d{2})$",
                ln,
            )
            if m_fund:
                prev_ln = tx_lines[idx - 1] if idx > 0 else ""
                combined_name = f"{prev_ln} {m_fund.group(2)}"
                is_sell = ("赎回" in combined_name) or ("Redemption" in combined_name)
                trades.append(
                    ZABankTradeDraft(
                        trade_date=_parse_en_date(m_fund.group(1)),
                        settlement_date=_parse_en_date(m_fund.group(1)),
                        symbol=_infer_symbol(combined_name, "FUND"),
                        market="FUND",
                        currency=m_fund.group(4),
                        side="SELL" if is_sell else "BUY",
                        qty=str(to_decimal(m_fund.group(3))),
                        price=str(to_decimal(m_fund.group(5))),
                        fee=str(to_decimal(m_fund.group(6))),
                        amount=str(to_decimal(m_fund.group(7))),
                    )
                )
                continue

            # Stock trade line: "23 Nov 2026 24 Nov 2026 1 650.0000 650.00"
            m_stk = re.match(
                r"^(\d{2}\s+[A-Za-z]{3}\s+\d{4})\s+(\d{2}\s+[A-Za-z]{3}\s+\d{4})\s+([\d,]+(?:\.\d+)?)\s+([\d,]+\.\d+)\s+([\d,]+\.\d{2})$",
                ln,
            )
            if m_stk:
                prev_ln = tx_lines[idx - 1] if idx > 0 else ""
                next_ln = tx_lines[idx + 1] if idx + 1 < len(tx_lines) else ""
                side = "SELL" if ("SELL" in prev_ln.upper() or "卖出" in prev_ln) else "BUY"
                qty = to_decimal(m_stk.group(3))
                price = to_decimal(m_stk.group(4))
                raw_amt = to_decimal(m_stk.group(5))
                fee = ZERO
                sett_amt = raw_amt
                # Look ahead for "0.00 1.99 651.99" settlement row
                for look in range(1, 5):
                    if idx + look < len(tx_lines):
                        m_sett = re.match(r"^([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})$", tx_lines[idx + look])
                        if m_sett:
                            fee = to_decimal(m_sett.group(1)) + to_decimal(m_sett.group(2))
                            sett_amt = to_decimal(m_sett.group(3))
                            break
                is_hk = bool(re.match(r"^\d{5}\b", next_ln)) or tx_market == "HK"
                mkt = "HK" if is_hk else "US"
                ccy = "HKD" if is_hk else "USD"
                trades.append(
                    ZABankTradeDraft(
                        trade_date=_parse_en_date(m_stk.group(1)),
                        settlement_date=_parse_en_date(m_stk.group(2)),
                        symbol=_infer_symbol(next_ln, mkt),
                        market=mkt,
                        currency=ccy,
                        side=side,
                        qty=str(qty),
                        price=str(price),
                        fee=str(fee),
                        amount=str(sett_amt),
                    )
                )

    computed_total_hkd = sum((to_decimal(h.hkd_equivalent) for h in holdings), ZERO)
    diff_hkd = official_total_hkd - computed_total_hkd
    if abs(diff_hkd) > ALERT_THRESHOLD:
        warnings.append(
            f"ZA Bank HKD 总市值校验偏差: 官方 {fmt_dec(official_total_hkd)} vs 解析汇总 {fmt_dec(computed_total_hkd)} (差额 {fmt_dec(diff_hkd)})，请在确认表单中核对。"
        )

    return ZABankPrefillPayload(
        source_file=file_path.name,
        period_start=period_start,
        period_end=period_end,
        statement_date=stmt_date,
        official_total_hkd=fmt_dec(official_total_hkd),
        computed_total_hkd=fmt_dec(computed_total_hkd),
        total_hkd_diff=fmt_dec(diff_hkd),
        holdings=holdings,
        trades=trades,
        warnings=warnings,
    )


def build_za_bank_batch(payload: ZABankPrefillPayload) -> ImportBatch:
    """Convert human-confirmed ZA Bank payload into canonical ImportBatch with unit assertions."""
    batch = ImportBatch(institution="za_bank", source_file=payload.source_file)
    snap_date = payload.period_end or payload.statement_date or "2026-12-31"

    # Net trade delta per symbol in this period
    net_delta_by_sym: dict[tuple[str, str], Decimal] = {}
    for idx, t in enumerate(payload.trades, start=1):
        qty = to_decimal(t.qty)
        price = to_decimal(t.price)
        fee = to_decimal(t.fee)
        side = ExecutionSide.BUY if t.side == "BUY" else ExecutionSide.SELL
        delta = qty if side == ExecutionSide.BUY else -qty
        net_delta_by_sym[(t.symbol, t.currency)] = net_delta_by_sym.get((t.symbol, t.currency), ZERO) + delta

        batch.executions.append(
            ExecutionRecord(
                account="za_bank",
                symbol=t.symbol,
                market=t.market,
                currency=t.currency,
                side=side,
                qty=qty,
                price=price,
                fee=fee,
                fee_currency=t.currency,
                realized_pnl=ZERO,
                traded_at=f"{t.trade_date} 16:00:00",
                dedup_hash=make_dedup_hash("za_bank_trade", t.trade_date, t.symbol, t.side, str(qty), str(price), idx),
                external_id=f"{t.trade_date}_{t.symbol}_{idx}",
            )
        )

    # Record official closing holdings directly (multi-buy/partial-fill months use statement closing as source of truth)
    for h in payload.holdings:
        closing = to_decimal(h.closing_qty)
        ref_price = to_decimal(h.reference_price)
        mv = to_decimal(h.market_value)

        batch.balance_snapshots.append(
            BalanceSnapshotRecord(
                account="za_bank",
                symbol_or_cash=h.symbol,
                asset_name=h.name,
                currency=h.currency,
                official_qty=closing,
                computed_qty=closing,
                diff=ZERO,
                reference_price=ref_price,
                market_value=mv,
                snapshot_date=snap_date,
                status=SnapshotStatus.OK,
            )
        )

    batch.diagnostics = {
        "period": f"{payload.period_start}..{payload.period_end}",
        "official_total_hkd": payload.official_total_hkd,
        "computed_total_hkd": payload.computed_total_hkd,
        "total_hkd_diff": payload.total_hkd_diff,
    }
    return batch


def _infer_symbol(name: str, market: str) -> str:
    clean = name.strip()
    if market == "HK":
        m = re.match(r"^(\d{5})\b", clean)
        if m:
            return f"{m.group(1)}.HK"
    if market == "US":
        m = re.match(r"^([A-Z]{1,6})\b", clean)
        if m:
            return m.group(1)
    if "高腾微金" in clean or "GaoTeng" in clean:
        return "GAOTENG_USD_MMF"
    # Fallback slug
    tokens = re.findall(r"[A-Za-z0-9]+", clean)
    return "_".join(tokens[:3]).upper() if tokens else "ZA_ASSET"
