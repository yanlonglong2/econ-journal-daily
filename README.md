# Econ Journal Daily（经济学权威期刊每日聚合网页）

面向西南财经大学《高水平学术期刊目录（2025年修订）》经济学学科 **60 本 A 及以上期刊**（50 本英文 ECONOMICS A+/A1/A2 + 10 本中文 经济学 A+/A）的全自动每日更新网页。

- **0 元服务器费用**：依托 GitHub Actions（每天自动抓取）+ GitHub Pages（免费托管静态网页）。
- **手机/电脑随时访问**：部署后会获得专属网址 `https://<你的GitHub用户名>.github.io/econ-journal-daily/`。
- **无缝衔接文献知识库**：每篇论文支持一键「复制笔记卡片（Markdown）」和「待精读收藏导出」。

---

## 5 分钟零成本上线步骤

### 第 1 步：新建公开仓库并上传代码
1. 登录 [GitHub](https://github.com/)（没有账号免费注册一个）。
2. 点击右上角 `+` → **New repository**，仓库名填 `econ-journal-daily`，选择 **Public**（免费使用 GitHub Pages 必需），点击 **Create repository**。
3. 将本项目解压后的**全部文件**（注意包含隐藏文件夹 `.github/workflows/daily_update.yml`）上传或 `git push` 到仓库根目录。

### 第 2 步：开启 GitHub Pages（免费网页托管）
1. 进入仓库的 **Settings** → 左侧点击 **Pages**。
2. 在 **Build and deployment** → **Branch** 下拉选择 `main`（文件夹保持 `/ (root)`），点击 **Save**。
3. 等待约 1 分钟，页面上方会出现你的专属网页地址。

### 第 3 步：立刻执行首次论文抓取
1. 进入仓库顶部的 **Actions** 标签页，左侧点击 **Daily Econ Journal Update**。
2. 点击右侧的 **Run workflow** → **Run workflow**。
3. 等待约 30 秒变绿后，刷新你的网页链接，即可看到 60 本期刊近 45 天的最新论文！此后系统将在**每天北京时间早上 7:00** 自动更新。

---

## 可选增强配置（在 Settings → Secrets and variables → Actions 中添加）

| Secret 名称 | 是否必填 | 作用说明 |
| :--- | :---: | :--- |
| `OPENALEX_API_KEY` | 强烈建议（免费） | 去 [openalex.org](https://openalex.org/) 30 秒免费注册账号，在 Settings 复制个人免费 API Key（每天免费 $1 额度，远超本脚本需求），可避免 GitHub 公共 IP 限流。 |
| `LLM_API_KEY` | 可选 | 填入 DeepSeek / 通义千问 / OpenAI 兼容接口的 API Key，自动为英文论文生成**中文标题 + 三行速览**（不填则完全免费显示英文原摘要）。 |
| `LLM_BASE_URL` | 可选 | 配合 `LLM_API_KEY` 使用，默认 `https://api.deepseek.com/v1`。 |
| `LLM_MODEL` | 可选 | 默认 `deepseek-chat`。 |
