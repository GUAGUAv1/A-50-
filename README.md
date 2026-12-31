# 创50 ÷ 红利低波 · 每日手动操作提醒（GitHub Actions + 邮件）

**只发信号，不下单。** 所有买卖由你本人手动执行。

## 文件说明

| 文件 | 作用 |
|---|---|
| `signal.py` | 主程序：抓数据 → 从全历史重算 v2 状态机 → 生成「明日操作指令」→ 发邮件 + 存档 |
| `config.json` | 阈值、50 万资金参数、标的、数据源与异常阈值 |
| `data/prices.csv` | 2014-06-18 起的官方日线种子（399673 + H30269），每天自动追加 |
| `reports/` | 每日指令 Markdown 存档 |
| `docs/index.html` | 实时仪表盘（GitHub Pages 页面） |
| `docs/data.json` | 每日自动生成的全历史比值、分位、状态与指令 |
| `docs/position.json` | **手动维护**的已投份数 / 止盈档位，Actions 不覆盖 |
| `.github/workflows/daily_signal.yml` | 北京时间每周一至周五 15:40 定时运行 |

## 部署步骤（约 10 分钟）

1. 在 GitHub 新建一个 **Private** 仓库（例如 `cyb50-div-reminder`），不要勾选 Initialize with README。
2. 把本目录的所有文件（含 `.github/` 隐藏目录、`data/prices.csv`）上传到仓库根目录。
3. 在仓库 `Settings → Secrets and variables → Actions → New repository secret` 添加 5 个密钥：

   | 名称 | 示例 | 说明 |
   |---|---|---|
   | `SMTP_HOST` | `smtp.qq.com` / `smtp.163.com` | 邮箱 SMTP 服务器 |
   | `SMTP_PORT` | `465` | 465 用 SSL，587 用 STARTTLS |
   | `SMTP_USER` | 你的邮箱地址 | 发件人 |
   | `SMTP_PASS` | 邮箱**授权码** | 不是登录密码；QQ/163 在邮箱设置里开启 SMTP 后生成 |
   | `MAIL_TO` | 你的邮箱地址 | 收件人，可与发件人相同 |

4. 打开 `Actions` 标签页 → 选中「每日手动操作提醒」→ 点 `Run workflow` 手动试跑一次。
5. 确认收到邮件后即启用；以后每个交易日 15:40 自动发。

## 数据源与风控

- 成长腿 399673：东方财富公开日线接口（价格指数，**非 ETF 价格**）
- 防御腿 H30269：中证指数官网 `index-perf` 接口（**官方价格指数，非全收益 H20269**）
- 若 15:40 官方尚未发布当日收盘，程序每 60 秒重试，最多 12 分钟；仍无数据则发「数据告警」邮件，**不发操作指令**。
- 若任一指数单日涨跌超过 10%，或抓不到数据，触发告警邮件并要求人工核对，防止重演 2026 年口径混用事故。
- 每次运行从 `data/prices.csv` 全历史重算状态机，漏跑、补跑、手动重跑结果完全一致，不依赖易失的中间状态文件。

## 本地测试

```bash
cd daily_signal_bot
python signal.py
```

不配 SMTP 时只在终端打印并写 `reports/`，不会发邮件。

## 网站（GitHub Pages，实时刷新 + 份数跟踪）

- 启用：仓库 `Settings → Pages → Build and deployment → Source: Deploy from a branch → Branch: main / docs`，保存后得到 `https://guaguav1.github.io/A-50-/`。
- 盘中每 30 秒通过东方财富 JSONP 实时取 399673 与 H30269 点位（零后端、零 CORS 代理、零密钥）；历史走势、近 3 年滚动分位、阈值距离、明日指令来自每日生成的 `docs/data.json`。
- **盘中实时值只用于观察，不产生交易信号**；信号仍以 15:00 官方收盘 + 连续 5 日确认 + T+1 为准。
- **初始数据可配置**（三种方式，任选）：
  1. 网页「初始数据配置」面板：改资金/总份数/每份金额/状态/已投份数/止盈档位/建仓剩余 → 「保存到本机」立即生效（localStorage，刷新保留）；
  2. 点「导出 position.json」下载配置文件，上传到仓库 `docs/` 后，**每日邮件的金额与已投份数也会同步**；
  3. 直接在 GitHub 网页编辑 `docs/position.json`（改资金 `capital`、每份 `unit_amount`、已投 `used`、档位 `tp`、状态 `state` 等）。
  每日自动任务只写 `docs/data.json`，**不会覆盖 `docs/position.json`**。初始默认值：50 万 / 500 份 / 每份 1,000 元 / 半速 500 元 / 已投 14.5 份 / DCA。

## 已知限制

- GitHub Actions 的定时任务在高峰期可能延迟 5~15 分钟；本程序内置重试，不影响收盘后使用。
- 私有仓库的 Actions 免费额度每月 2000 分钟，每日跑 1~2 分钟足够。
- 节假日不发送（依靠指数当日是否有新收盘价自动判断，无需维护交易日历）。

仅供研究参考，不构成投资建议。
