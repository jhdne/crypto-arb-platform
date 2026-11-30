# NEXUS ARB 部署与操作指南

本指南说明如何将本项目推送到 GitHub、启用自动化 CI 测试与 GitHub Pages 前端托管，以及如何在本地或服务器通过 Docker 部署完整服务。

---

## 一、推送到 GitHub 仓库

1. 在 GitHub 创建一个新仓库（例如 `nexus-arb-platform`）。
2. 解压本项目压缩包后，在项目根目录执行：

```bash
git init
git add .
git commit -m "feat: initialize NEXUS ARB multi-venue crypto arbitrage platform"
git branch -M main
git remote add origin https://github.com/<你的用户名>/nexus-arb-platform.git
git push -u origin main
```

---

## 二、启用 GitHub Pages 自动部署（免费公网访问前端终端）

1. 打开你的 GitHub 仓库页面，进入 **Settings → Pages**。
2. 在 **Build and deployment → Source** 下拉菜单中选择 **GitHub Actions**。
3. 每次推送代码到 `main` 分支，`.github/workflows/pages.yml` 会自动将 `frontend/index.html` 发布到 `https://<你的用户名>.github.io/nexus-arb-platform/`。
4. 同時 `.github/workflows/ci.yml` 会自动运行全套 Python 单元测试与集成测试。

---

## 三、本地 / 云服务器完整运行（含后端 API）

### 方式 A：直接运行（Python 3.11+，零第三方依赖）

```bash
cp .env.example .env
python3 -m unittest discover -s tests -v
python3 -m backend.server
```

启动后访问 `http://localhost:8080`，可用接口：
- `GET /`：前端量化终端
- `GET /api/health`：8 大权威数据源健康状态
- `GET /api/opportunities?notional=10000&min_profit=5&strategy=ALL`：全网套利机会排名与告警
- `GET /api/matrix`：全网多场所标准化报价矩阵

### 方式 B：Docker Compose 部署

```bash
docker compose up -d --build
```

---

## 四、前端控制台使用说明

1. **数据源模式切换**：右上角可在 **仿真实时流**（离线/演示可用）与 **真实公网 API**（直连 Binance & DexScreener 公开 CORS 接口，若网络受限自动平滑回退）间切换。
2. **参数调节**：调整 **单笔本金**（`$2,000`–`$50,000`）与 **最低净利门槛**，系统实时重算滑点与净利润并重新排名。
3. **机会拆解与复制**：点击任意排名行，右侧自动更新 **净利润瀑布图**、**窗口时间预估** 与 **逐腿执行明细**，点击「复制执行方案」即可一键导出。
4. **告警音效**：开启顶部「告警音效」后，当出现高分（`HIGH` / `CRITICAL`）套利机会时将自动触发提示音。
