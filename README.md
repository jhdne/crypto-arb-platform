# NEXUS ARB · 全网加密货币套利平台

全网多维加密货币套利挖掘、净利润拆解评估、窗口时间预估、综合评分排名与告警系统。支持 **CEX-CEX 跨所套利**、**DEX-DEX 同链/跨链套利**、**CEX-DEX 混合套利** 以及 **任意代币三角/多跳路径套利**。

## 核心能力

1. **权威数据源与标准化引擎 (`backend/connectors/` & `config/sources.json`)**
   - **CEX**：Binance Market Data (`data-api.binance.vision`)、OKX v5、Bybit v5、Coinbase Advanced Trade、Kraken Public REST。
   - **DEX & 预言机**：DexScreener、GeckoTerminal (CoinGecko Onchain v2)、DeFiLlama Coins Price Oracle，覆盖 Ethereum、Arbitrum、Base、BSC、Solana。
   - 内置令牌桶限流、熔断器、L2 订单簿深度滑点与 AMM ($x \cdot y = k$) 冲击成本建模、过期报价剔除与预言机偏离风控。
2. **全网多维套利挖掘与评估 (`backend/engine/`)**
   - 自动发现 CEX-CEX、DEX-DEX、CEX-DEX 与三角闭环路径。
   - 精确扣除双边交易费、滑点、链上 Gas 费与跨链桥接成本，计算真实净利润与 ROI。
   - 结合出块速度、做市竞争强度与流动性深度预估套利窗口期（`CRITICAL <5s` / `FAST` / `MODERATE`），按 0–100 综合评分排名并触发冷却去重告警。
3. **量化终端前端 (`frontend/index.html`)**
   - 零构建依赖单文件暗黑量化终端，支持 **仿真实时流** 与 **真实公网 API** 双模式切换、净利润瀑布图、多场所报价矩阵、执行方案一键复制与 Web Audio 告警音效。

## 本地快速启动

```bash
# 1. 运行全部单元测试与端到端验证（Python 3.11+，无需额外 pip 安装）
python3 -m unittest discover -s tests -v

# 2. 启动后端服务与前端终端
python3 -m backend.server
# 浏览器访问 http://localhost:8080
```

## Docker 一键部署

```bash
docker compose up -d --build
# 访问 http://localhost:8080
```

## GitHub 仓库部署与 GitHub Pages 托管

完整操作步骤（含仓库初始化推送、GitHub Actions CI 自动测试、GitHub Pages 一键发布公网前端）请参见 [docs/DEPLOYMENT_GUIDE.md](docs/DEPLOYMENT_GUIDE.md)。
