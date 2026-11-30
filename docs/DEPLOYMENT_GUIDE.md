# NEXUS ARB 详细部署指南（GitHub + 网上直接运行完整前后端）

先理清一个关键区别：
- **GitHub Pages** 只能托管**纯静态前端网页**（`frontend/index.html`），**不能运行 Python 后端**。
- 如果你要**完整项目（前端 + Python 后端 API + 2 小时定时巡检 + 策略回测引擎）直接在网上运行**，需要把 GitHub 仓库连接到 **Render（免费支持 Python Web 服务，推荐）**、**Railway** 或 **云服务器（Docker）**。

---

## 第一步：把代码推送到 GitHub（仅需一次）

1. 登录 [GitHub](https://github.com)，点击右上角 **`+`** → **`New repository`**，创建一个仓库（例如命名为 `nexus-arb-platform`，选 Public 或 Private 均可）。
2. 把本压缩包解压到本地电脑，打开终端进入解压后的 `crypto-arb-platform` 目录，依次执行：

```bash
git init
git add .
git commit -m "feat: init NEXUS ARB platform"
git branch -M main
git remote add origin https://github.com/<你的GitHub用户名>/nexus-arb-platform.git
git push -u origin main
```

---

## 第二步：如何把「完整前后端」直接部署到网上运行（推荐 Render，免费）

仓库根目录已内置 `render.yaml`，推送到 GitHub 后按以下步骤即可得到一个 **24 小时在线的公网 HTTPS 网址**（同时运行前端 + Python 后端）：

1. 打开 [Render](https://render.com) 并用 **GitHub 账号登录**。
2. 点击顶部 **`New +`** → 选择 **`Blueprint`**（或 **`Web Service`**）。
3. 授权并选择你刚才推送的 `nexus-arb-platform` 仓库。
4. Render 会自动读取仓库里的 `render.yaml`，自动运行测试并执行 `python3 -m backend.server` 启动服务（若选 `Web Service`，手动填 Start Command 为 `python3 -m backend.server` 即可）。
5. 等待约 1~2 分钟，页面顶部会出现你的公网访问链接，例如：
   - **`https://nexus-arb-platform.onrender.com`**
6. 打开这个链接就是完整在线运行的项目！你可以直接访问：
   - 主界面：`https://nexus-arb-platform.onrender.com/`
   - 套利机会 API：`https://nexus-arb-platform.onrender.com/api/opportunities`
   - 2h 数据源质量巡检 API：`https://nexus-arb-platform.onrender.com/api/sources/quality`
   - 新策略实验室 API：`https://nexus-arb-platform.onrender.com/api/strategies/lab`

> **如何添加 API KEY（1inch / 0x / Birdeye / Pyth）**：
> 在 Render 服务控制台左侧点击 **`Environment`** → **`Add Environment Variable`**，填入 `ONEINCH_API_KEY`、`ZEROX_API_KEY`、`BIRDEYE_API_KEY`、`PYTH_API_KEY` 后点击 **`Save Changes`**，服务会自动重启并激活对应高阶渠道。

---

## 第三步：如果只想用 GitHub Pages 托管纯前端，Source 设为 GitHub Actions 后链接在哪里？

如果你同时开启了 GitHub Pages（仅静态前端）：
1. 在 GitHub 仓库点击 **`Settings`** → 左侧 **`Pages`** → **`Build and deployment` → `Source`** 选择 **`GitHub Actions`**。
2. 点击仓库顶部的 **`Actions`** 标签页，可以看到工作流 **`Deploy Frontend to GitHub Pages`** 正在运行（变成绿色对勾 `✓` 表示部署成功，约需 30~60 秒）。
3. **公网链接在这里查看（两个地方都能看到）**：
   - **位置 A（Actions 页面）**：点进刚才绿色 `✓` 的工作流运行记录，在 **`deploy`** 那个框下方会直接显示一行蓝色链接（格式为 `https://<你的GitHub用户名>.github.io/<你的仓库名>/`）。
   - **位置 B（Settings → Pages 页面）**：部署成功后刷新 **`Settings → Pages`**，页面最上方会出现绿色提示框 **`Your site is live at https://<你的GitHub用户名>.github.io/<你的仓库名>/`**，点击 **`Visit site`** 即可打开。

---

## 第四步：备选方案 —— 自备云服务器（阿里云 / 腾讯云 / AWS / VPS）Docker 一键部署

如果你有自己的 Linux 服务器（已安装 Docker）：

```bash
git clone https://github.com/<你的GitHub用户名>/nexus-arb-platform.git
cd nexus-arb-platform
cp .env.example .env   # 可选：在 .env 中填入你的 API KEY
docker compose up -d --build
```

启动后在浏览器访问 `http://<你的服务器公网IP>:8080`（记得在服务器安全组放行 `8080` 端口）。
