# NewsMasterAI 全球新闻工作台

在 Windows 本机阅读公开新闻、追踪事件、生成中文界面简报。浏览器、PyCharm 和 Codex 可以关闭。服务从本机主动采集新闻，管理入口只在回环地址监听。

## 启动

在普通用户 PowerShell 中执行。首次安装需要已获准的 Python 3.11 或更高版本、带 npm 的 Node.js 22.12 或更高版本和访问公开软件包仓库的网络。当前机器已建立虚拟环境并构建前端。

```powershell
Set-Location D:\PycharmProjects\NewsMasterAI
.\setup.ps1
.\start.ps1
.\status.ps1
```

浏览器打开 [NewsMasterAI 本机工作台](http://127.0.0.1:8765)。日常使用直接运行 `start.ps1`。端口被占用时可以在当前 PowerShell 设置 `$env:NEWSMASTER_PORT='8766'` 后重试。同一次安装的启停、检查和登录任务应使用一致的端口。

```powershell
.\stop.ps1
.\restart.ps1
```

如果未找到运行时，可以明确指定路径。

```powershell
.\setup.ps1 -PythonPath 'D:\anaconda3\python.exe' -NpmPath 'D:\NodeJS\npm.cmd'
```

## 首次阅读

- 在「全球要闻」看焦点、最新动态和 AI 情报。每条报道保留出版社名称和原文链接。首次启动需要等候各公开源返回。
- 打开事件可以对照来源、查看时间线、收藏和添加标签。按 `/` 搜索，知识库可筛收藏、标签及阅读历史。
- 在「自定义追踪」填写关键词。逗号分隔多个备选组，组内加号表示所有词都须匹配。可以选择来源、检查间隔、最低重要性、是否推送。
- 「每日简报」提供北京时间 08:00 的早报、19:30 的晚报和周日 10:00 的周报。简要版及完整版均可导出 Markdown、HTML 和邮件草稿。需要在公司外阅读时，打开 EML 草稿，用获准的邮件账户填写收件人并自行发送。手动生成及停机后补录的过期简报保存在本机。
- 「管理」中可以查看失败源及其最近成功时间、调整频率、检查任务队列、创建快照、更改模型和预算。
- 无云端分析时，页面显示源站的原标题和摘要。来源未公布的发生时间留空。模型成功处理且验证引用后，阅读页采用中文结果，保留原始证据。

## 启用模型或通知

默认保持付费分析和 Bark 发送关闭。要启用，请使用自己账户的实际订阅周期、赠送金额、模型列表和单价。详情见 [AI 预算与凭据](docs/AI_BUDGET.md)。Bark 在 iPhone 安装并取得 device key 后按同一文档配置，再在通知中心由本人发送测试通知。

密钥可放在当前 Windows 用户的环境变量，或在仅该用户和受信任管理员可读的文件中保存。复制 `.env.example` 为本机 `.env` 后通过本地编辑器填写。也可将 `NEWSMASTER_ENV_FILE` 指向项目之外、访问权限受限的文件。更新密钥需要重启进程。浏览器设置页只显示是否已配置。请勿将密钥贴入聊天、脚本参数、公开仓库或问题报告。

## 开发与验收

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts\browser_qa.py
.\.venv\Scripts\python.exe scripts\lifecycle_qa.py
```

浏览器验收使用本机 Microsoft Edge 和真实新闻库的隔离副本。生命周期验收单独启动临时服务，拉取少量公开新闻，运行两段一分钟采样，再验证故障恢复。测试不需要实际模型或推送密钥。

## 文档

- [2026-12-02 独立验收与使用建议](docs/FINAL_ACCEPTANCE.md) 汇总本轮缺陷修复、真实采集、费用与通知的验证边界、Windows 运行结果及页面前后对照。[逐项验收](docs/ACCEPTANCE_MATRIX.md) · [回归与复验命令](docs/REGRESSION_REPORT.md)
- [实测交付报告](docs/DELIVERY.md) 汇总来源、采集量、测试、开销和未验收项。
- [架构与数据库](docs/ARCHITECTURE.md) 和 [Windows 运维手册](docs/WINDOWS.md) 说明服务、备份、迁移、更新和卸载。
- [新闻源报告](docs/SOURCES.md)、[真实界面截图](docs/screenshots/home.png)、[界面设计](docs/DESIGN.md)。
- [需求验收矩阵](docs/REQUIREMENTS_MATRIX.md)、[测试报告](docs/TEST_REPORT.md)、[审查记录](docs/REVIEW_REPORT.md)、[已知限制](docs/KNOWN_ISSUES.md) 和 [下一步](docs/NEXT_ACTIONS.md)。

