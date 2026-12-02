# 架构与数据库

浏览器通过同一回环地址访问 React 静态构建和 FastAPI JSON 端点。运行不依赖 Node 服务。Python 使用 SQLAlchemy 管理连接池，SQLite 使用 WAL、外键、busy_timeout 和 BEGIN IMMEDIATE 短写事务。数据库路径默认 data/news.db，隔离运行通过 NEWSMASTER_DATA_DIR 切换目录。

```mermaid
flowchart LR
    feeds[公开新闻源] --> collect[HTTPX 增量采集]
    collect --> indexed[报道归档与全文索引]
    indexed --> events[聚合事件与时间线]
    events --> tasks[本地持久任务]
    tasks --> rules[追踪与定时简报]
    tasks --> costs[事务预算预留]
    costs --> model[已授权 OpenAI]
    model --> citations[校验来源及引文]
    events --> outbox[通知队列]
    citations --> outbox
    rules --> outbox
    outbox --> phone[已授权 Bark]
    events --> api[FastAPI]
    rules --> api
    citations --> api
    api --> reader[React 阅读工作台]
```

## 业务边界

- news_net 限制可访问的公开地址、端口、响应体、超时和重定向，按目标地址校验 DNS 和 TLS。news_parse 等适配器处理 RSS、Atom、公告页、GitHub 和公开 JSON。采集保留来源提供的摘要或正文。没有原文的记录链接回出版社。
- news_store 和 news_language 将规范 URL、内容指纹、SimHash、实体、产品、动作与时间窗口用于事件匹配。不同 URL 可保留为同一事件的来源。事件版本只在出现实质变化时递增。对应检测的边界见来源报告与测试。
- intelligence 模块分为云端传输、预算账本、响应校验和通知投递。候选模型须经账户列表核验；原子预留在出站前提交，账单不明保留预留。外部响应通过来源号和原文摘录回查。
- APScheduler 定期唤醒调度器。业务进度、截止时间、队列、重试及租约均写入 SQLite。休眠恢复按北京时间补最近七天的漏发简报。队列按优先级和积压阈值派工；采集与模型失败分别记录。
- 工作进程处理 API 与异步调度，监督进程负责工作进程退出后的退避重启。PowerShell 即使退出，独立进程仍可运行。两个文件锁和每次启动唯一的实例标志限定停止信号的作用范围。
- 简报按发布时间或来源提供的更新时间从本地归档生成，缺失二者的条目不进入自动简报。历史简报保留当时收录条目及链接的快照。晨晚重复抑制依赖事件版本。用户规则按来源与关键词组合匹配，初次建规则生成历史但不补发旧通知。

## 持久化实体

| 数据 | 表或字段 | 一致性 |
| --- | --- | --- |
| 来源与报道 | sources、articles、article_feeds | 来源地址、报道 URL 唯一，单源采集租约，错误、ETag、下次请求时间持久化。article_feeds 保存多个订阅发现同一报道的关联，独立来源数另按报道署名和转载关系计算 |
| 全文搜索 | article_fts、增删改触发器 | FTS5 trigram 支持连续子串，短词走兼容路径；中文 AI 结果与标签补充检索 |
| 事件、实体、评分 | events、event_keys、event_timeline | 文章外键关联事件，特征与评分解释 JSON 化，版本化保存进展 |
| 个人阅读 | events.saved、feedback、tags、read_at、app_settings | 书签、喜欢、标签、历史和频道权重均本地保存 |
| 追踪 | tracking_rules、tracking_matches | 每条规则、事件和版本只匹配一次 |
| 简报 | digests | 自动日期与种类唯一；保存条目快照、简要/完整版及来源 |
| 分析与花费 | ai_analyses、api_usage、intelligence_settings | 请求 ID、时间、模型、Token 类型、状态、预留和实际估算在同一账本 |
| 消息 | notifications | 独立 outbox、幂等键、待发送与送达待核对状态 |
| 运维 | jobs、event_receipts、audit_logs、health_records、intelligence_audit | 任务键唯一，审计记录配置项名称，写入重放安全的处理进度 |

## 迁移与扩展

2026-12-02 上线前升级增加以下边界。

| 模块 | 运行行为与数据 |
| --- | --- |
| credentials、windows_vault、local_session | 服务地址、密钥、绑定版本存为同一条 Windows 用户凭据，每个数据目录独立命名。敏感写入校验回环、Host、Origin、同源会话及 CSRF 令牌。签发会话时核对客户端 TCP 连接所属 Windows 用户。普通业务库仅保存绑定摘要和测试状态。 |
| intelligence_catalog、intelligence_batches、intelligence_store | 账户目录与官方费率、能力取交集。首次自动授权记下报道和简报水位，历史任务独立预览和授权，记录事件修订与批次封顶。新旧工作项共用预留和结果账本。 |
| first_run、ai_analyses.provenance | app_settings 保存十步进度。每个事件修订独立标记实际传输来源与预算决策。旧结果回填 legacy，模拟传输标 adapter。 |
| news_facts、news_edits、news_quality | 事实特征用于聚类，人工合并和拆分保留变更记录。归档清理保护涉及整理的事件。source_fetch_days 记录每天实际抓取尝试与成功次数。 |
| observations、scheduler | 工作进程约每五分钟记录 CPU、RSS、队列、数据库大小及增量计数。按小时刷新三个滚动窗口，按北京时间日期保留报告。跨进程或间隔过长的区段计为缺测。 |

数据库结构通过 init 中的幂等 DDL 和版本检查建立，遇到新于程序的数据库版本会停止。扩充旧表的功能应提供保留数据的列迁移并补测试。应用层统一从 db 模块获得短生命周期连接；全文索引、PRAGMA、SQLite 日期和冲突语法在转为 PostgreSQL 前需替换并做迁移验收。事件搜索收口于 news.list_events，可扩展候选事件检索并继续复用原有筛选、来源核验及详情端点。通知接入遵循 NotificationProvider 协议。

有关联的历史事件通过 news_related.RelatedIndex 协议查找。默认实现使用索引中的双语实体和产品特征；后续语义索引可以实现该协议，保留原有可核验的事件和来源 ID。

调度与备份分别依据 [APScheduler 3 用户指南](https://apscheduler.readthedocs.io/en/3.x/userguide.html) 和 [SQLite 在线备份 API](https://sqlite.org/backup.html)。

