# 独立回归与故障注入

本轮于 2026-12-02 在 Windows 11 中文版 10.0.26300 x64 上进行。Python 为项目 venv 中的 3.13.9，Node 为 24.19.0，Windows PowerShell 为 5.1.26100.9818。生产源码、隔离服务和实际运行库分开验证。各 JSON 的时间戳采用 UTC，界面和简报采用北京时间。

## 三轮实测

| 轮次 | 操作及判定 |
|---|---|
| 基线 | 从 Git 归档独立启动并运行原有 108 项后端测试，全部通过。随后用新验收样本在同一基线上重跑，调度/归档/导出 6 项失败，预算/通知/模型出现并发超订及发送状态误判等失败。基线逐源 37/43，有 967 篇、954 个事件。前端使用真实档案快照，不写入用户阅读历史。 |
| 修复 | 给出能在原版本失败的用例，修代码、数据迁移及正常入口；复查相同输入和 UI。中间新闻快照为 40/47 个源返回内容，975 篇、962 个事件。实际单次网络条件发生变化，单次通过数不可用来推算长期在线率。 |
| 回归 | 在新空库及已有库副本重复测试，真实采集回归 41/47、1,000 篇、987 个事件。对 Windows 脚本、实际生产构建、SQLite 迁移、进程中断、真实 UI 与跨模块链路做黑盒复验。在项目正式运行库留存保护快照，换用新版并核对原编号及链接。 |

**真实链路。** 从 IT之家、中新网国内和中新网国际分别收到 60、30、30 条真实订阅项，从每个源选 1 篇新稿。选中报道涉及科技产品、中国空间站实验和国际人物消息。采集、SQLite 入库、事件编号、评分、分析记录、引用、队列去重及通知历史走正常代码；模型目录、文本生成和 Bark 服务用进程内适配器替代。每例的模拟账本为 0.00026 美元，实际模型及 Bark 调用各 0。真实页面展示另外用固定档案核对。[逐篇证据](audit-evidence/multi-source-flow.json)

**真实增量。** 美联储、DeepSeek 官方及 Kimi Code 的条件请求返回 304，持久隔离库维持 975 篇。故障来源保留明确的下次采集时间。BBC 在不同批次出现连接错误和实际成功，单独回归批次收到 25 条。最终全源批次的 6 个失败入口为 Hugging Face、Hacker News 主站、Reddit、GDELT、Al Jazeera 及 CNA。33 个来源有最近 30 日的出版记录；8 个可访问入口最新稿已超过 30 日，含人民网两个旧栏目及若干旧仓库。[最终采集记录](audit-evidence/news-live-regression.json) · [持久库恢复](audit-evidence/news-recovery.json)

最终源代码重跑后端全套 **160 项通过、0 失败**，用时 8.93 秒，FastAPI 测试客户端给出 1 条依赖弃用警告。Ruff 检查本轮后端、测试和检查脚本通过。[后端原始输出](audit-evidence/backend-tests.txt)

在真实新闻库保护快照的隔离副本上，以公开 HTTP 入口分别手动生成早报 15 条、晚报 15 条、周报 24 条。相同输入第二次生成均返回原 ID。三类简报 × 两种篇幅 × MD/HTML/EML 共 **18 个导出**均回查了标题和出处；邮件草稿没有收件人。此项验证本机生成和导出，08:00/19:30/周日 10:00 的触发时刻另以调度测试验证。[18 份导出检查](audit-evidence/digest-exports.json)

## 自动化与故障结果

| 条件 | 检查的业务断言 | 证据 |
|---|---|---|
| 源超时、空响应、异常 RSS、429、网络恢复 | 健康状态有具体失败、限流时间未被强制刷新覆盖；正常响应后能重新入库；条件请求未重复增加文章。 | `test_news.py`、`test_audit_recovery.py`；部分来源另有真实 304 观察 |
| 写入中断、写锁竞争、同 URL 新旧稿 | 整批事务回滚，ETag 不提前更新；下一次恢复读取可写入完整批次；写锁等待、旧内容重放后全文索引一致。 | `test_news_acceptance.py`、`test_workspace.py`、`test_audit_recovery.py` |
| 事件重复、不同产品、同事件连续更新 | ID、实质修订、来源归属、时间线、双语标题及标注负例。固定样本 12/12、另外 8 对 8/8、分类 8/8。967 和 975 篇的两个有重叠真实批次均无符合新增英葡窄规则的标题，实际召回率未知。 | [标注集](audit-evidence/news-labelled.json) · [实采适用范围](audit-evidence/news-disaster-archive.json) |
| 模型服务错误或 JSON/引用不合法 | 单次已知拒绝的降级，429 退避，未知计费保持预留；有用量但输出无效时仍结算，未经校验的结果不发布。 | `test_intelligence.py`、`test_intelligence_acceptance.py` |
| 多任务争用预算、余额耗尽 | 本地事务先验余额后预留，未知请求占用余额；测试总额、日限和模型降级；无凭据时公共采集正常。 | [修前](audit-evidence/intel-before.txt)、[修后](audit-evidence/intel-after.txt) |
| 重复任务、过期租约、进程突然退出 | 并发只认领一次，旧 worker 写回被挡；隔离服务故意终止工作进程后保留监督进程，自动换新 PID。 | `test_audit_recovery.py`、[实际中断](audit-evidence/windows-lifecycle.json) |
| 休眠、错过简报、跨日 | 模拟时钟下补档、防重、等待补采批次、慢源有界、晚报只纳入新进展。另在 975 篇真实档案副本上生成 15 条的早报，重复请求指向同 ID，简/全 EML 均有可点击原文。 | `test_workspace.py`、`test_audit_recovery.py` 及专项交叉复核 |
| 推送不可用、暂时 DNS 故障、未知送达 | 应重试时落入退避；发送后未确认则挂起。人工测试与自动日限分开，已认领/已接收的消息内容不被重写。 | [发件箱修前](audit-evidence/intel-outbox-before.txt)、[修后](audit-evidence/intel-after.txt) |
| 快照、恢复异常和磁盘不足 | 先验证快照、保留旧库，非法/外键异常不覆盖；模拟低空间及恢复中断时保护数据，恢复后关闭两种外发。真实脚本拒绝损坏文件后原实例仍可用。 | [脚本验收](audit-evidence/windows-upgrade.json) |
| 前端错误、空数据、小屏、下载 | 浏览器模拟接口 503、撤销拦截后正常读取。另以真实服务验证收藏、搜索、追踪、简报导出、来源、时间线、筛选、导航及宽度。 | [前端验收](UI_REVIEW.md)、[浏览器断言](audit-evidence/ui-after/independent-views.json) |

生产前端 TypeScript 与 Vite 构建通过。固定快照浏览器走查覆盖 17 个页面/子视图 × 3 档，另有业务流断言。使用 Edge 的 Playwright 测试共 15 项，通过 15 项，跳过 0 项，重试翻转 0 项。基线/最终各保存 31 张关键图片，中间轮另保存 2 张。浏览器视口模拟手机尺寸，未操作实际 iPhone。[前端测试结果](audit-evidence/ui-after/playwright.json)

最终聚类修复上线后，又在同一份最终源码上运行 15 项 Playwright（26.8 秒，通过 15 项）及当前正式库隔离副本的 51 项浏览器检查，均通过。51 项包含 39 个页面/尺寸检查和 12 个业务或交互检查，其中一次 503 为受控模拟。

## Windows、资源及正式实例

- 干净基线归档起始无 venv、node_modules、dist 和数据库。实际执行 `setup.ps1 -PythonPath D:\anaconda3\python.exe -NpmPath D:\NodeJS\npm.cmd`，安装依赖、构建及初始化成功。操作日志时间 09:48:50 至 09:50:12（约 81 秒）。隔离快进升级再实际调用 setup 构建候选版本。
- 隔离副本实际运行 `start.ps1`、重复启动、`status.ps1`、`backup.ps1`、`restart.ps1` 和 `stop.ps1`。另外从旧版做本地快进，升级/重启 58.74 秒，真实脚本还原旧快照及重启 15.38 秒；追踪规则、阅读偏好均保留。登录任务预览采用 WhatIf，未注册、删除系统任务，也未更改电源/网络策略。[升级与恢复详细记录](audit-evidence/windows-upgrade.json)
- 隔离监督进程及其子进程的两个 60 秒采样窗口。在 16 逻辑 CPU 的机器上，空闲单核折算 0.44%，整机折算 0.028%，RSS 136.9→137.1 MiB。启用四个公开源后，单核折算 1.67%，整机折算 0.104%，RSS 137.1→149.5 MiB，4 次请求新增 75 篇；SQLite 主库及伴随文件从 303,232 增到 2,696,952 字节。这一负载不代表每日增长率。[资源原始采样](audit-evidence/windows-lifecycle.json)
- 正式实例重启前已确认付费和 Bark 均关闭并建立一致性快照 `backups/newsmaster-20261202-095731-777d619f.sqlite3`。升级后以 HTTP 和 SQLite 双向核对，快照中的 1,259 篇文章、1,241 个事件和 3 份简报全部保留，原文章 ID/URL 配对无变化。源数 43→47。生产首页引用的两个静态文件逐字节等于本次 dist。30 日 OpenAI 查询当时命中 70 个事件；SQLite quick_check 为 ok、外键问题为 0。[正式库核对](audit-evidence/production.json)
- 最终英葡规则及索引迁移通过 76 项新闻专项回归后重新启动正式实例。10:10 的核验显示 1,282 篇、1,264 个事件，仍仅回环监听，旧快照缺失编号为 0，付费和通知仍关闭。[最终实例](audit-evidence/final-service.json)
- 正式实例在首轮上线后进行了独立 300 秒观察，每 30 秒采样一次，共 11 份有效记录。同一监督及工作进程持续运行，单核折算 CPU 0.823%，RSS 150.2～162.1 MiB，进程树句柄 574～594，数据库及伴随文件 16,250,336→17,338,016 字节。短期 RSS 有增长，尚不能判断内存泄漏或跨日稳态。[正式实例五分钟原始采样](audit-evidence/live-steady.json)
- 当前监听 `127.0.0.1:8765`。日常使用 `start.ps1` 和 `status.ps1`，需要安全停止时用 `stop.ps1`。对照基线与本次结果请使用独立工作目录和备份副本。[Windows 手册](WINDOWS.md)

## 重跑命令

从项目根目录执行。前两项使用隔离测试，逐源与多类新闻命令将实际访问公开来源，文章和来源可用性可能变化。第三方账户和手机不参与这些命令。

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts\browser_qa.py --out tmp\browser-recheck
.\.venv\Scripts\python.exe -m scripts.verify_sources --isolated-json tmp\sources-recheck.json
.\.venv\Scripts\python.exe -m backend.tests.verify_intelligence_public --source 'IT之家' --source '中新网 · 国内' --source '中新网 · 国际'
.\.venv\Scripts\python.exe scripts\lifecycle_qa.py --output tmp\windows-recheck.json
```

复验三类真实简报可运行 `.\.venv\Scripts\python.exe docs\audit-evidence\verify-digests.py 已有新闻快照路径`。命令创建隔离副本；快照须含当前简报时间窗口内的报道。

前端运行 `npm run build` 和 `npm run test:e2e`，执行目录为 `frontend`。生产账户费率、真实模型输出、iPhone 送达、实际锁屏、重启后登录触发及跨日资源稳定性均未据此签收。
