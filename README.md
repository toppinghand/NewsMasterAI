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
- Bark 新闻卡片优先使用该版本的中文分析或同一事件的中文报道。暂缺中文时，卡片会说明原因并保留原文链接。部分媒体的订阅只提供标题和导语，可点链接到出版方网站阅读原文。
- 在「自定义追踪」填写关键词。逗号分隔多个备选组，组内加号表示所有词都须匹配。点规则的「查看进展」可查看已采集新闻的匹配结果和最近检查时间。
- 「每日简报」提供北京时间 08:00 的早报、19:30 的晚报和周日 10:00 的周报。简要版及完整版均可导出 Markdown、HTML 和邮件草稿。需要在公司外阅读时，打开 EML 草稿，用获准的邮件账户填写收件人并自行发送。手动生成及停机后补录的过期简报保存在本机。
- 「管理」中可以查看失败源及其最近成功时间、调整频率、检查任务队列、创建快照、更改模型和预算。
- 无云端分析时，页面显示源站的原标题和摘要。来源未公布的发生时间留空。模型成功处理且验证引用后，阅读页采用中文结果，保留原始证据。
- 费用中心按美元记录预算，各级模型还设有每日调用次数上限，按北京时间零点重新计数。事件的「分析与核实」会说明触发的限制；手机收到后台故障提醒时，可到「管理 → 系统运维」按任务编号查询。

## 新闻源自检

后台服务每 6 小时检查所有已启用的新闻源，关闭浏览器后也会运行。最近一次采集成功或出版方确认订阅没有更新，都算有效记录。失败或逾期的来源会在允许的时间复查，暂停的来源会跳过。可以在「管理 → 新闻源管理」查看上次和下次自检时间、各来源的错误原因与恢复情况。[打开新闻源管理](http://127.0.0.1:8765/#/sources)

## 启用模型或通知

打开[首次使用向导](http://127.0.0.1:8765/#/onboarding)。第二步或[系统设置](http://127.0.0.1:8765/#/settings)可保存 OpenAI API Key，凭据进入当前用户的 Windows 凭据管理器并立即生效。模型目录核验、应用推荐、单次生成和自动分析分别授权。默认仅处理启用后新增的新闻。[凭据、额度和首次测试教程](docs/AI_BUDGET.md)

在向导第六步或[通知中心](http://127.0.0.1:8765/#/notifications)保存 Bark 设备 Key 或完整推送地址。测试推送由用户单独确认。手机实际收到后可在投递记录登记。运行面板提供 24 小时、72 小时和 7 天窗口的采样覆盖率。

## 开发与验收

本次生产升级的回归结果、前后聚类指标、实际源健康、截图及外部待验事项见[正式使用前验收报告](docs/PRODUCTION_ACCEPTANCE.md)。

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

