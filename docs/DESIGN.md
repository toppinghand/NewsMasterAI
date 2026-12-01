# NewsMasterAI 界面设计

使用者每天有 5～10 分钟阅读新闻。首页把能打开的报道放在第一屏，时间、消息类型和来源放在标题附近。专题、比较原文、任务诊断在下一层。

## 三种方向

| 方向 | 观察与取舍 |
| --- | --- |
| 国际新闻报刊 | Financial Times 的首页将领衔报道与分栏标题拉开字号层次。借鉴这种阅读顺序，用纸色、炭黑、朱红和细分隔线组织首页，避免把每条新闻放进相同的卡片。 |
| 专业情报终端 | Bloomberg Markets 将频道导航与随时间变化的数据并排。适合把时间线、来源状态和开支明细压缩在可扫描的表格内。密集数字会增加首次进入首页的阅读压力。 |
| 个人阅读工作台 | 以搜索、收藏、追踪、简报为入口。适合长期使用，但首次进入时读者仍然需要直接看到发生了什么。 |

选择报刊方向作为主要阅读界面，账户配置与采集运维采用紧凑表单及表格。交互采用同一组按钮、焦点样式和状态反馈。页面路由可收藏且支持浏览器后退，导航与操作可通过键盘完成。[Financial Times 首页](https://www.ft.com/) · [Bloomberg Markets](https://www.bloomberg.com/markets)

全球栏目插画独立标为栏目题图，新闻信息来自本机采集。字体采用本地衬线与无衬线字体栈，产品运行时不加载外部字体、远程新闻图片或第三方统计脚本。

## 三轮产品验收

| 轮次 | 实际操作 | 发现及修改 |
| --- | --- | --- |
| 第一轮 · 布局与功能 | 用 Windows Edge 访问本机 FastAPI 提供的生产构建。先打开真实采集首页，再用 1440 和 390 像素窗口比较焦点、侧栏、时间与菜单。 | 手机上的采集时间换成较短的北京时间格式。窄屏菜单可横向浏览，管理入口常驻；正文与侧栏按宽度重排。 |
| 第二轮 · 内容与可读性 | 逐条读焦点报道和最新动态，核对实际来源、时间字段、模型结果和原文。查看 800 像素源管理表及深色费用页。 | 最新动态在候选的 36 条事件中每个来源最多展示两条，完整事件流保留全部。已翻译的标题与摘要优先呈现；缺失发布时间的记录显示收录时间；来源只提供日期时保留日级精度。栏目图片从 944,379 字节优化为 194,332 字节。 |
| 第三轮 · 全流程 | 在隔离本机数据库内用真实 Edge 操作搜索、标签、收藏、阅读历史、规则、简报导出、调度备份、费用与通知表单。对生产只执行 GET，在 390、800、1440 像素检查 13 页，合计 39 个视图。 | 区分当前进展与历史分析，展开已采集正文；简报可查模型综合分析。管理页加入来源下次采集时间、账单核对、保留预览，删除与单次付费测试均需确认。读者复核还发现 Anthropic 栏目索引混入事件流，采集模块据此修正解析。 |

39 个生产视图均已验证标题、文档宽度、加载完成状态及页面脚本异常。来源表格在手机窗口内独立横向滚动。开发者同时目检了桌面首页、手机首页、窄屏新闻源及深色费用中心。[桌面首页](screenshots/ui-review/home-wide.png) · [手机首页](screenshots/ui-review/home-mobile.png) · [新闻源](screenshots/ui-review/sources-narrow.png) · [深色费用中心](screenshots/ui-review/budget-dark.png)

### 可复验的浏览器测试

安装完成后在 `frontend` 目录运行 `npm run build` 与 `npm run test:e2e`。开发机若未将 npm 添加到 PATH，可运行 `& 'D:\NodeJS\npm.cmd' run test:e2e`。测试默认使用本机 Edge，在 18765 端口启动临时 FastAPI 服务，使用单独数据库，关闭采集调度且不加载用户的私有密钥。10 个用例覆盖读写持久化、API 拒绝、失败恢复、确认和下载。结构化模型输出及单次付费确认使用明确的浏览器测试适配器，本次真实 API 费用为零。

实际部署开启后，在 `frontend` 目录运行 `..\.venv\Scripts\python.exe tests\capture_live.py --sweep` 可再生成上述四张截图，并对所有页面执行三档宽度的只读检查。该命令需要 Python Playwright 与本机 Edge。

### 视觉素材

首页栏目题图保存在 `frontend/public/atlas.jpg`，使用 Codex 内置 imagegen 生成，再缩小至 850 × 567 像素。最终提示词如下。

> Use case: illustration-story. An original print editorial illustration for a personal global news desk. A beautiful tactile midcentury scientific atlas globe, Earth viewed from an angle, sweeping finely engraved curved latitude/longitude lines, subtly recognizable continents of Asia and Africa in dense dark ink stipple. The sphere fills most of the wide frame with a small cropped rim on the far right, two thin orbit lines, one small vivid vermilion orange eclipse disk behind it at upper left. Background warm off-white newsprint, high contrast soft black ink and orange accent. Intaglio engraving on paper, pure flat graphic, no gradients or shadows under object, no stand. Horizontal 3:2 image, restrained premium international literary magazine cover illustration. No lettering, numbers, labels, legends, borders, flags, people or brands. No actual news event or live data depicted.
