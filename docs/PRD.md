# QuantX 个人投资与量化终端 — 产品需求文档（PRD）

- **版本**：Final v1.0
- **项目目录**：`d:\Projects\QuantX`

---

## 1. 产品概述与系统边界

QuantX 是本地优先运行的个人投资与量化终端，后端基于 Python（FastAPI + SQLite），前端为暗色高密度金融终端 Web 界面，并集成 `Freqtrade` 作为 Binance 自动化量化底座。

系统由三个强解耦业务模块组成，各模块职责与边界严格隔离：

| 模块 | 核心职责 | 外部依赖边界 |
| :--- | :--- | :--- |
| **模块一：离线投资台账（PMS）** | 记录 5 大投资机构的月度账单与本地量化成交，按原币种核算持仓、移动加权平均成本、盈亏与余额校验。 | 100% 离线运行，不持有任何交易所 API Key。 |
| **模块二：主观交易计划（Trade Plan）** | 按需或定时抓取资讯与基础行情，读取脱敏持仓快照，由单一大模型生成结构化交易计划并支持采纳/驳回与人工复盘记录。 | 仅产出计划，无任何下单逻辑与交易所 API Key。 |
| **模块三：Binance 自动化量化（Quant）** | 面向 Binance 单一平台（数字货币现货/U 本位合约及平台美股相关标的，`≥ 5m` 周期），实现策略评测、Dry-run、实盘全自动交易与硬风控熔断。 | 全系统唯一持有 Binance API Key 的模块，独立于模块二运行。 |

---

## 2. 系统架构与模块化规范

系统采用 **模块化单体（Modular Monolith）+ 端口适配器（Ports & Adapters）** 架构：

1. **存储与通信边界**：全系统共用 1 个本地 SQLite 文件，严格按模块前缀分表（`pms_*` / `plan_*` / `quant_*`），禁止跨模块直接查询数据库表；模块间通信仅通过 `shared/contracts.py` 定义的数据契约。
2. **启动方式**：通过 `uv` 管理 Python 环境，单命令启动 FastAPI 后端并托管静态前端；`Freqtrade` 以独立 Sidecar 进程运行，通过 CLI 与 REST API 与 QuantX 交互。

```mermaid
flowchart TB
    subgraph Web["本地金融终端 UI"]
        U1["视图 1: 持仓台账"]
        U2["视图 2: 交易计划"]
        U3["视图 3: FreqUI 量化终端"]
    end

    subgraph Core["QuantX 核心 (FastAPI + 模块化单体)"]
        M1["modules/pms<br/>账单导入 / 均价与盈亏 / 余额断言"]
        M2["modules/trade_plan<br/>资讯摄取 / TradePlan 生成 / 人工复盘"]
        M3["modules/quant<br/>3闸门评测 CLI / RiskGuard 巡检"]
        DB[("SQLite<br/>pms_* | plan_* | quant_*")]
    end

    FT["Freqtrade Sidecar<br/>数据下载 / lookahead / 回测 / Dry-run / 实盘 / FreqUI"]
    BN["Binance API (Spot & USD-M Futures)"]

    U1 <--> M1
    U2 <--> M2
    U3 <--> FT

    M1 <--> DB
    M2 <--> DB
    M3 <--> DB

    M1 -.->|"只读契约: PortfolioSnapshot"| M2
    FT -.->|"一键同步量化成交"| M1
    M3 -->|"CLI: lookahead / backtesting"| FT
    M3 <-->|"REST API: 状态监控 / stopbuy / forceexit"| FT
    FT <--> BN
```

### 2.1 可插拔端口清单（`shared/ports.py`）

所有外部依赖通过 Python `Protocol` 抽象，允许在不改动核心业务逻辑的前提下替换底层实现：

| 所属模块 | 端口接口 | 默认实现 | 扩展实现（通过配置切换） |
| :--- | :--- | :--- | :--- |
| 模块一 | `StatementImporter` | Binance / OKX / 东方财富 / 蚂蚁基金自动插件 + ZA Bank 半自动导入 | 新增任意券商或交易所插件 |
| 模块一 | `LedgerRepo` | 本地 SQLite（`pms_*`） | PostgreSQL / DuckDB |
| 模块二 | `NewsAndQuotePort` | `Binance 公告` + `AkShare` + `TickFlow.free()` + LLM 原生 `web_search` | `TickFlow` 完整版 / 同花顺扶遥 / `Tushare Pro` |
| 模块二 | `LLMClientPort` | OpenAI 兼容协议客户端 | 任意兼容云端或本地推理模型 |
| 模块二/三 | `NotifierPort` | 本地 Web 状态与消息提示 | Telegram Bot / 飞书 Bot |
| 模块三 | `QuantEnginePort` | `Freqtrade` CLI & REST API | 其他支持标准执行契约的量化引擎 |

### 2.2 项目目录结构

```text
d:\Projects\QuantX\
├── docs/                        # PRD 与实证参考文档
├── shared/
│   ├── contracts.py             # 模块间共享数据契约 (PortfolioSnapshot 等)
│   └── ports.py                 # 抽象接口定义 (Protocol)
├── modules/
│   ├── pms/                     # 模块一: importers/, ledger.py, metrics.py
│   ├── trade_plan/              # 模块二: sources.py, planner.py, store.py
│   └── quant/                   # 模块三: eval_cli.py, risk_guard.py, base_strategy.py
├── api/                         # FastAPI 路由与静态文件托管
├── web/                         # 暗色金融终端静态前端 (视图 1 & 视图 2)
├── freqtrade_data/              # Freqtrade 配置、数据与策略目录
├── data/                        # 本地 SQLite 文件 (已 .gitignore)
├── .env.example                 # 环境变量模板 (.env 已 .gitignore)
└── pyproject.toml               # uv 依赖配置
```

---

## 3. 模块一：离线投资台账（PMS）

### 3.1 核算规则
1. **覆盖范围**：仅记录 5 大投资机构（`Binance`、`OKX`、`ZA Bank`、`东方财富`、`蚂蚁基金`）的资产与交易。
2. **原币种隔离**：每笔成交、现金流、持仓成本、市值与盈亏均按原始结算币种（`CNY` / `HKD` / `USD` / `USDT` / 加密币本位）独立存储与分组汇总，不做汇率换算。
3. **精度要求**：所有数量、价格与金额计算使用定点小数（Python `Decimal` / SQLite 字符串精确存储），禁止使用二进制浮点数。
4. **移动加权平均成本**：
   - **买入/加仓**：$\text{NewAvgCost} = \frac{Q_{\text{old}} \cdot C_{\text{old}} + Q_{\text{buy}} \cdot P_{\text{buy}} + \text{Fee}_{\text{buy}}}{Q_{\text{old}} + Q_{\text{buy}}}$
   - **部分卖出**：剩余持仓平均成本保持 $C_{\text{old}}$ 不变；本次已实现盈亏 $\text{RealizedPnL} = Q_{\text{sell}} \cdot (P_{\text{sell}} - C_{\text{old}}) - \text{Fee}_{\text{sell}}$。
   - **全部清仓**：持仓数量与平均成本重置为 `0`。
   - **永续合约**：按多/空方向维护开仓均价，独立归集 `realized_pnl`、资金费与手续费（保留扣费原币种，如 `USDT` 或 `BNB`）。
5. **估值与收益口径**：
   - **未实现盈亏与当前市值**：统一使用 `pms_balance_snapshots` 中最新导入账单的官方参考价（`reference_price`）计算，保持模块一完全离线。
   - **净投入累计收益率**：按原币种账户组汇总 `净投入本金 = 累计 DEPOSIT - 累计 WITHDRAW`，`累计盈亏 = 当前总资产 - 净投入本金`，`累计收益率 = 累计盈亏 / 净投入本金`（`INTERNAL_TRANSFER` 不计入投入或盈亏）。
6. **幂等与余额断言**：
   - 所有导入记录生成确定性指纹 `dedup_hash`，重复导入同一账单文件新增记录为 `0`。
   - 导入官方期末余额快照时，计算 `diff = official_qty - computed_qty`；若 `|diff| > 0.01`，该快照标记为 `ALERT` 并在界面高亮告警。

### 3.2 数据表结构（`pms_*`）

| 表名 | 核心字段 | 说明 |
| :--- | :--- | :--- |
| `pms_executions` | `id, account, symbol, market, currency, side (BUY/SELL/LONG_OPEN/LONG_CLOSE/SHORT_OPEN/SHORT_CLOSE), qty, price, fee, fee_currency, realized_pnl, traded_at, dedup_hash (UNIQUE)` | 买卖与合约成交明细，驱动均价与已实现盈亏计算 |
| `pms_cash_events` | `id, account, currency, event_type (DEPOSIT/WITHDRAW/INTERNAL_TRANSFER/FUNDING_FEE/DIVIDEND/INTEREST/STAKING), amount, occurred_at, dedup_hash (UNIQUE)` | 出入金、内部划转与各类收益/资金费流水 |
| `pms_balance_snapshots` | `id, account, symbol_or_cash, currency, official_qty, computed_qty, diff, reference_price, market_value, snapshot_date, status (OK/ALERT)` | 官方结单期末余额与参考价快照，用于断言校准与离线估值 |

### 3.3 五大机构导入规范

| 机构 | 导入方式 | 解析与对账规则 |
| :--- | :--- | :--- |
| **Binance（离线账单）** | 月度 CSV + 官方 PDF | `交易流水` 与 `合约历史` 按 `TradeID` 去重；`Simple Earn` 申赎归为 `INTERNAL_TRANSFER`；官方结单 PDF 期末数量与参考价写入 `pms_balance_snapshots`。 |
| **Binance（量化同步）** | 本地 Freqtrade 一键同步 | 读取本地 Freqtrade SQLite / REST API 成交记录，幂等写入 `pms_executions`（`account = binance_quant`）。 |
| **OKX** | 月度 CSV 自动导入 | 剥离首行元数据与 BOM；按数字 `id` 升序重排以保证余额递推 `0 mismatches`；按 `关联订单id` 归并双腿现货；资金费与 `OKSOL` 质押收益写入 `pms_cash_events`。 |
| **东方财富** | 月度加密 PDF 自动导入 | 从本地 `.env` / Keyring 读取密码由 `pypdf` 内存解密，`pdfplumber` 提取持仓与流水表格；`天天宝申购/赎回` 归为 `INTERNAL_TRANSFER`；拆分手续费、印花税与过户费。 |
| **蚂蚁基金** | 周期性 PDF 自动导入 | `pdfplumber` 表格坐标系提取，自动合并单元格内多行折行的订单号与时间；按 `确认日期` 与 `确认份额` 入账。 |
| **ZA Bank** | 半自动月度确认导入 | 解析正文真实账期（忽略文件名月份），文本预提取生成确认表单（或导入标准 CSV 模板），人工确认后校验期末总市值误差 `≤ 0.01`。 |

---

## 4. 模块二：主观交易计划（Trade Plan）

### 4.1 触发与数据源
- **触发方式**：支持界面一键按需生成（全组合或指定标的）及每日固定时间触发简报。
- **免费数据组合**：
  1. `Binance 官方公告` + `AkShare`（东财/财联社快讯、A 股与基金净值）+ `TickFlow.free()`（A 股/港股/美股日线与标的元数据）；
  2. 大模型原生 `web_search`（针对持仓与关注标的按需检索最新公告、财报与异动资讯）。

### 4.2 脱敏输入契约（`PortfolioSnapshot`）
模块二仅通过 `shared/contracts.py` 读取模块一提供的脱敏只读快照，字段严格限定为：
```json
[
  {
    "account": "za_bank",
    "symbol": "QQQ",
    "market": "US",
    "currency": "USD",
    "avg_cost": "651.99",
    "reference_price": "658.15",
    "unrealized_pnl_pct": "0.94",
    "group_weight_pct": "12.50"
  }
]
```
- `group_weight_pct` 为该标的在**同原币种持仓组内**的市值占比，不涉及跨币种汇率换算，且不包含任何个人身份信息或绝对资金总额。

### 4.3 结构化交易计划与人工复盘（`plan_items`）
调用单一强推理模型强制输出符合 JSON Schema 的 `TradePlan` 并落库至 `plan_items`：

| 字段 | 类型 / 枚举 | 说明 |
| :--- | :--- | :--- |
| `id` | `TEXT PK` | 计划唯一 ID |
| `created_at` | `TEXT` | 生成时间（UTC ISO-8601） |
| `venue` | `Binance \| OKX \| ZA Bank \| 东方财富 \| 蚂蚁基金` | 目标交易场所 |
| `target_symbol` | `TEXT` | 标的代码 |
| `currency` | `TEXT` | 标的原始计价币种 |
| `action` | `BUY \| ADD \| HOLD \| TRIM \| EXIT` | 明确操作建议 |
| `reference_price` | `TEXT (Decimal)` | 参考价格 |
| `suggested_position_pct` | `REAL` | 建议仓位变化比例（同币种组内 %） |
| `stop_loss_price` | `TEXT (Decimal)` | 止损价位 |
| `take_profit_price` | `TEXT (Decimal)` | 止盈目标价位 |
| `bull_reasons` | `JSON Array` | 看多论据列表（每条含原始信源 URL 与发布时间） |
| `bear_reasons` | `JSON Array` | 看空与风险反驳列表 |
| `invalidation_condition` | `TEXT` | 明确的逻辑证伪条件 |
| `status` | `PENDING \| ADOPTED \| REJECTED` | 人工审批状态（默认 `PENDING`） |
| `decision_note` | `TEXT` | 采纳/驳回备注 |
| `outcome_tag` | `HIT \| STOPPED \| MISSED \| AVOIDED \| NULL` | 人工复盘结果标签 |
| `outcome_note` | `TEXT` | 人工复盘文字总结 |

- 采纳并手动执行的计划，其实际成交与盈亏在下一次账单导入时自动体现于模块一台账。

---

## 5. 模块三：Binance 自动化量化（Quant）

### 5.1 执行底座规范（`Freqtrade` Sidecar）
- **交易范围**：仅对接 Binance（现货及 USD-M 永续合约，覆盖数字货币及平台美股相关标的），最小策略时间周期为 **`5m`**。
- **数据与回测**：使用 `freqtrade download-data --exchange binance --trading-mode futures` 下载历史 K 线及真实 4h/8h 历史资金费率；策略回测、Dry-run 与实盘共用同一份 `IStrategy` 实现，支持按需启用 `FreqAI`。
- **监控与操作**：直接复用 `Freqtrade` 原生 `FreqUI`。

### 5.2 AI 策略挖掘与 3 闸门评测 CLI（`quantx eval`）
外部 AI 编程助手或开发者在 `freqtrade_data/user_data/strategies/candidates/` 中编写策略；运行 `uv run quantx eval <strategy_name>` 执行自动化准入检验，并将结果写入 `quant_eval_runs`：

| 闸门 | 执行方式 | 准入标准 |
| :--- | :--- | :--- |
| **Gate 1：合规与防未来函数** | 静态检查策略继承 `QuantXBaseStrategy` + 运行 `freqtrade lookahead-analysis` | 继承基类校验通过，且未来函数检测偏差 `= 0` |
| **Gate 2：样本外扣费回测** | 在严格隔离的样本外（OOS）窗口运行 `freqtrade backtesting`（加载真实历史资金费率 + Taker 费率 `0.05%` + 滑点压测） | OOS 费后年化 Sharpe `≥ 1.2`、最大回撤 `≤ 20%`、独立交易数 `≥ 60` |
| **Gate 3：Dry-run 观察期** | `freqtrade trade --dry-run` 接入实时行情模拟撮合 | 连续运行 `≥ 14 天`（或 `≥ 30` 笔完整闭环），无异常且实盘滑点与回测吻合 |

### 5.3 硬风控体系（不限制杠杆倍数）
1. **杠杆策略**：不对合约杠杆倍数设硬上限；在终端界面展示当前名义杠杆与距离预估强平价的缓冲百分比。
2. **单笔最大风险 `≤ 2%`（前置硬约束）**：
   - 所有上线策略必须继承 `modules/quant/base_strategy.py` 中的 `QuantXBaseStrategy`；
   - 基类在 `custom_stake_amount()` 中按止损距离强制计算最大允许仓位，确保单笔触发止损的最大亏损不超过当前 Binance 量化账户权益的 **`2%`**。
3. **当日最大回撤 `≥ 5%` 全局熔断（`RiskGuard` 守护进程）**：
   - 独立脚本 `modules/quant/risk_guard.py` 每 5 秒通过 Freqtrade REST API 巡检账户当日（UTC 00:00 基准）已实现 + 未实现净回撤；
   - 一旦回撤达到或超过 **`5%`**，立即依次调用 `/api/v1/stopbuy` 停止全部新开仓并调用 `/api/v1/forceexit all` 平仓，将 `quant_risk_state.circuit_breaker_active` 置为 `1`（锁定至次日 UTC 00:00 或人工解除），并触发 `NotifierPort` 告警。

### 5.4 数据表结构（`quant_*`）

| 表名 | 核心字段 | 说明 |
| :--- | :--- | :--- |
| `quant_eval_runs` | `id, strategy_name, run_at, trial_index, gate1_passed, oos_sharpe, oos_max_dd, oos_trades, verdict (PASS/REJECT), report_json` | 记录策略评测流水与累计尝试次数，防止过拟合 |
| `quant_risk_state` | `trade_date_utc (PK), day_start_equity_usdt, current_equity_usdt, daily_drawdown_pct, circuit_breaker_active, triggered_at, updated_at` | 记录当日基准净值、实时回撤与熔断状态 |

---

## 6. 本地金融终端 Web UI 设计规范

前端由 FastAPI 直接托管（极简静态暗黑金融终端，无常驻 Node 开发服务），视觉对标 **Bloomberg Terminal / OpenBB Workspace / Koyfin / TradingView**：

1. **视觉与色彩体系**：
   - 主背景 `#0B0E11`、面板背景 `#12161E`、`1px` 网格边框 `#1F2633`、圆角 `2px–4px`，无阴影与装饰性渐变。
   - 金融语义色：涨跌色支持一键切换（绿涨红跌 / 红涨绿跌），告警与熔断使用琥珀/警示红（`#F59E0B` / `#EF4444`），激活与数据高亮使用冷青蓝（`#38BDF8`）。
2. **排版与数字规范**：
   - 数值字段统一使用等宽字体（`JetBrains Mono` / `IBM Plex Mono`，`font-variant-numeric: tabular-nums`），右对齐且小数位对齐；界面以高信息密度 Data Grid 为主。
3. **三视图结构**：
   - **顶部单行状态栏**：`QUANTX // TERMINAL` + 视图切换 `[1] PORTFOLIO` / `[2] TRADE PLANS` / `[3] QUANT (FreqUI)` + 右侧常驻 `Freqtrade` 运行灯、当日回撤百分比与 `RiskGuard` 熔断状态灯。
   - **视图 1（持仓台账）**：顶部按原币种分组的紧凑 KPI 条（总额、净投入、累计盈亏与收益率）+ 主区持仓明细 Data Grid（含账户、标的、数量、均价成本、官方参考价、市值、未实现盈亏）+ 侧滑抽屉（账单上传、ZA Bank 核对表单、余额断言校验结果、一键同步 Freqtrade 成交）。
   - **视图 2（交易计划）**：左侧计划列表（按 `PENDING / ADOPTED / REJECTED` 筛选）+ 右侧终端分栏详情（标的、动作、参考价、止损止盈、看多/看空依据、失效条件、原文链接、采纳/驳回按钮与复盘标签备注），顶部提供一键生成计划按钮。
   - **视图 3（量化终端）**：顶部展示 3 项实时风控与账户指标条（当日净值、回撤、熔断开关），主区嵌入或一键跳转 `FreqUI`。

---

## 7. 安全与隐私规范

1. **API 权限最小化**：仅 `Freqtrade` 持有 Binance API Key；权限严格限定为**读取 + 现货/合约交易**，禁止开启提现与万向划转，并强制绑定 IP 白名单；Testnet 与 Mainnet 配置文件严格隔离。
2. **本地凭证管理**：LLM API Key、Binance API Key 与东方财富 PDF 解密密码仅存于本地 `.env`（加入 `.gitignore`）或系统 Keyring，禁止写入代码库与运行日志。
3. **数据隐私隔离**：原始账单 100% 本地解析；发往云端大模型的上下文严格限定为 `PortfolioSnapshot` 脱敏字段，禁止传输个人身份信息、账户号与绝对资金总额。

---

## 8. 分阶段交付与客观验收标准

| 阶段 | 核心交付物 | 客观验收标准 |
| :--- | :--- | :--- |
| **P0：模块一 + 终端视图 1** | Python/FastAPI 脚手架（`uv`）、SQLite `pms_*` 建表、移动均价与余额断言引擎、5 机构导入（4 自动 + ZA Bank 半自动）、暗黑金融终端视图 1 | 1. 导入 5 机构真实账单：OKX 余额连续性 `0 mismatches`，Binance 合约已实现盈亏差 `0.00`，东方财富加密 PDF 与蚂蚁基金全量提取，ZA Bank 期末市值误差 `≤ 0.01`；<br>2. 同一账单重复导入 3 次新增记录 `= 0`；<br>3. 修改快照余额 `1.00` 触发 `ALERT` 告警并标红展示。 |
| **P1：模块三 + Freqtrade 闭环** | `Freqtrade` Sidecar 与 `FreqUI` 本地集成、`QuantXBaseStrategy`（2% 单笔风控）、`quantx eval` 3 闸门 CLI、`RiskGuard`（5% 当日熔断）、顶部风控状态灯、Freqtrade 成交一键同步至模块一 | 1. `quantx eval` 成功拦截故意注入未来函数的测试策略，正常示范策略（`≥ 5m`）通过并启动 Dry-run；<br>2. 模拟当日回撤达到 `5%`，`RiskGuard` 在 10 秒内触发 `/stopbuy` + `/forceexit all` 且顶部熔断灯变红；<br>3. Dry-run 成交幂等同步至 `pms_executions`。 |
| **P2：模块二 + 终端视图 2** | `NewsAndQuotePort` 免费源适配器、单一结构化 `TradePlan` 生成器、`plan_items` 持久化与终端视图 2（生成、采纳/驳回、人工复盘） | 1. 校验发往 LLM 的请求体严格符合 `PortfolioSnapshot` 脱敏契约（0 个人隐私与绝对资产总额）；<br>2. 一键生成符合 Schema 的结构化 `TradePlan` 并正确渲染至暗黑终端分栏；<br>3. 完整支持状态流转（`PENDING → ADOPTED/REJECTED`）及复盘标签/备注保存。 |
