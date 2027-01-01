# QuantX 模块三：云端 Freqtrade 与防过拟合策略挖掘手册

## 1. 架构与运行边界

- **运行方式**：纯云端部署（Google Cloud GCE 东京 `asia-northeast1-b`，非美区规避 Binance IP 451 限制），Docker Compose 编排：
  - `freqtrade`（常驻 7×24 Dry-run 模拟盘，SQLite 持久化账本）
  - `freqtrade-research`（按需启动的数据下载、Lookahead/Recursive 检验与批量回测容器，不干扰模拟盘）
  - `quantx-riskguard`（每 5 秒巡检当日回撤 ≥ 5% 自动触发 `/stopbuy` + `/forceexit all`）
  - `quantx-web`（QuantX 终端 UI 与策略注册表/防过拟合排行榜 API，仅监听 `127.0.0.1`，通过 IAP SSH 隧道访问）
- **交易标的**：Binance USD-M 永续合约 Top 12 高流动性主流币池（`BTC/ETH/SOL/BNB/XRP/DOGE/ADA/AVAX/LINK/SUI/ARB/OP`），双向做多/做空，显式计入 `0.05%` Taker 手续费与真实 8h 资金费率。
- **周期要求**：不做高频，严格限定 **`≥ 5m`**（`5m / 15m / 1h / 4h` 多周期并行筛选）。
- **硬风控底线**：所有策略强制继承 [`QuantXBaseStrategy`](file:///home/antigravity/BlackLotusAL/QuantX/modules/quant/base_strategy.py)，单笔止损风险严格锁死 `≤ 2%` 账户权益。

---

## 2. 100+ 候选策略防过拟合筛选漏斗（Anti-Overfitting Funnel）

当从 100 个甚至更多候选中挑选 1 个最优策略时，**单纯看最高 Sharpe 必然落入多重检验过拟合陷阱**。本系统强制执行四级淘汰漏斗：

### 阶段 A：数据物理隔离（3-Way Split）
假设下载最近 12–18 个月历史数据：
1. **IS 探索集（约 50%）**：用于观察因子逻辑、TradingView 思路移植与初步筛选。
2. **WFO 样本外验证集（约 30%）**：用于 `quantx eval` / `cloud_screen.sh` 批量打分，**禁止针对此窗口反复微调参数**。
3. **Lockbox 锁盒终审集（最近 20%）**：仅在 Top 3 候选准备晋级 30 天 Dry-run 前**一次性开箱验证**；若 Lockbox Sharpe 相对 WFO 衰减 > 40%，直接否决。

### 阶段 B：Gate 1 — 合规与零未来函数检查
- AST 静态审计：强制继承 `QuantXBaseStrategy`、`timeframe >= 5m`、严格负 `stoploss`、禁止绕过 `custom_stake_amount`、禁止 `shift(-k)` / `bfill` / `rolling(center=True)`。
- 实机 Freqtrade 检验：`freqtrade lookahead-analysis`（0 偏差） + `freqtrade recursive-analysis`（指标预热稳定性）。

### 阶段 C：Gate 2 — 样本外绩效 + 多重检验防过拟合指标
每轮评测自动记录至 `quant_eval_runs` 并累加**全局尝试次数 $N$**（跨所有策略，而非单策略计数）：

| 维度 | 指标 | 硬阈值 | 防御的风险 |
| :--- | :--- | :--- | :--- |
| 基础绩效 | OOS 年化 Sharpe | `≥ 1.20` | 收益风险比不足 |
| 风险控制 | OOS 最大回撤 | `≤ 20.0%` | 尾部爆仓/深套风险 |
| 统计显著性 | OOS 独立交易笔数 | `≥ 60` | 小样本偶然性 |
| **多重检验修正** | **Deflated Sharpe Ratio $P(\text{DSR})$** | **`≥ 0.95`**（按全局 $N$ 折减） | **100 选 1 樱桃采摘过拟合** |
| **跨期稳定性** | **Walk-Forward 4 段正收益占比** | **`≥ 60%`**（推荐 `≥ 75%`） | 只在单一牛/熊行情有效 |
| **收益集中度** | **剔除前 5% 最大盈利单后的净收益** | **`> 0%`** | 依赖 1–2 根极端插针暴富 |
| **成本/滑点压测** | **额外加扣 `+0.10%` 往返成本后 Sharpe** | **`≥ 0.80`** | 对手续费和盘口滑点极度敏感 |
| **去重多样性** | 与已入围策略日收益相关性 | `< 0.80` | 重复筛选同质化变体 |

### 阶段 D：Gate 3 — 30 天云端 Dry-Run 模拟盘验证
- 晋级策略通过 `quantx promote <StrategyName> --days 30` 登记进入 `DRY_RUN` 状态。
- 在云端东京节点连续运行 **≥ 30 天且 ≥ 30 笔完整闭环交易**。
- 满 30 天后，将过去 30 天的真实行情跑一次同窗口回测，核对 **Dry-run 实测净值 vs 同窗口回测净值偏差（滑点/成交率漂移）**；确认回撤可控、RiskGuard 无异常、滑点吻合后，方可讨论小资金接入实盘。

---

## 3. 首批 TradingView 种子策略池（8 个策略，覆盖 5 类 Alpha × 4 个周期）

位于 `freqtrade_data/user_data/strategies/candidates/`：

| 策略名 | 周期 | Alpha 家族 | TradingView 经典来源 |
| :--- | :---: | :--- | :--- |
| `TVSupertrendAdx15m` | `15m` | Trend | Supertrend + ADX + EMA200 Regime |
| `TVDonchianTurtle1h` | `1h` | Breakout | Turtle 20/10 Donchian Channel Breakout |
| `TVTtmSqueeze15m` | `15m` | VolatilitySqueeze | LazyBear TTM Squeeze Momentum |
| `TVBollingerRsiMeanRev5m` | `5m` | MeanReversion | Bollinger Bands + RSI + Low-ADX Filter |
| `TVMacdEma200Trend1h` | `1h` | Momentum | MACD Zero-Line Pullback + EMA200 |
| `TVChandelierExit4h` | `4h` | Trend | Everget Chandelier Exit 4h Swing |
| `TVVwapZscoreMeanRev15m` | `15m` | MeanReversion | Rolling 24h VWAP Z-Score Bands |
| `TVKeltnerBreakout5m` | `5m` | Breakout | Keltner Channel + Volume Z-Score Surge |

---

## 4. 每日至少 1 个新因子 / 新策略挖掘 SOP

建议每天固定执行以下 15 分钟闭环（可配合 `/schedule` 定时提醒或云端定时脚本）：

1. **先写假设，再写代码**：确定新因子/TradingView 思路所属 Alpha 家族（避免连续 10 天都在改均线参数），写清 `TV_SOURCE`、`ALPHA_FAMILY`、`HYPOTHESIS`。
2. **零未来函数落盘**：在 `freqtrade_data/user_data/strategies/candidates/` 新增策略文件，继承 `QuantXBaseStrategy`，周期 `≥ 5m`。
3. **云端自动化评测**：
   ```bash
   # 单个新策略评测（接入真实 Freqtrade 交易导出 + 严格防过拟合检查）
   uv run quantx eval <NewStrategy> --ft-export <export.zip> --strict-overfit

   # 或在云端批量执行全量筛选与排行榜更新
   OOS_TIMERANGE="20260901-20270101" bash deploy/gcp/cloud_screen.sh
   ```
4. **登记与淘汰**：查看 `uv run quantx leaderboard`，观察随着全局尝试数 $N$ 增加后各策略的 $P(\text{DSR})$ 变化，仅保留跨周期/跨币种稳健且低相关性的头部候选进入 30 天 Dry-run。
