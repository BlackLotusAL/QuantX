"""Shared human-readable symbol name resolver (no module coupling)."""

from __future__ import annotations

SYMBOL_NAME_FALLBACK: dict[str, str] = {
    "BTC": "比特币 Bitcoin",
    "ETH": "以太坊 Ethereum",
    "BNB": "币安币 BNB",
    "USDT": "泰达币 Tether",
    "USDC": "美元稳定币 USDC",
    "U": "United Stables 稳定币",
    "USD1": "USD1 稳定币",
    "SOL": "Solana",
    "OKSOL": "OKX 质押 SOL",
    "DOGE": "狗狗币 Dogecoin",
    "ORDI": "Ordinals (ORDI)",
    "ILV": "Illuvium (ILV)",
    "GRAM": "Gram (TON生态)",
    "SUI": "Sui",
    "ICP": "Internet Computer",
    "QQQ": "纳指100 ETF",
    "QQQB": "纳指100 代币化资产",
    "09988.HK": "阿里巴巴-W",
    "07709.HK": "南方东英SK海力士(2x做多)",
    "GAOTENG_USD_MMF": "高腾微金美元货币基金",
    "HKD_A_ACC": "港元货币基金 (A类累积)",
    "159941": "纳指ETF (广发)",
    "513500": "标普500ETF (博时)",
    "159516": "半导体设备ETF (国泰)",
    "518880": "黄金ETF (华安)",
    "159326": "电网设备ETF (华夏)",
    "588000": "科创50ETF (华夏)",
    "513010": "恒生科技ETF (易方达)",
    "002985": "北摩高科",
    "161725": "招商中证白酒指数(LOF)A",
    "000689": "前海开源新经济混合A",
    "011102": "天弘中证光伏产业指数A",
    "007360": "易方达中短期美元债(QDII)A",
    "100050": "富国全球债券(QDII)A",
}


def resolve_asset_name(symbol: str, db_name: str = "") -> str:
    clean = (db_name or "").strip()
    if clean and clean.upper() != symbol.upper():
        return clean
    if symbol in SYMBOL_NAME_FALLBACK:
        return SYMBOL_NAME_FALLBACK[symbol]
    base = symbol.replace("USDT", "").replace("-SWAP", "").replace("-USDT", "")
    if base in SYMBOL_NAME_FALLBACK:
        return SYMBOL_NAME_FALLBACK[base]
    return clean or symbol
