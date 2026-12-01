# 公开新闻源实测

UTC 记录时间 2026-12-01T15:54:45+00:00。实测使用本机生产采集入口及同一套 TLS、公开地址和限流规则。成功表示返回并解析真实新闻条目，304 表示服务器确认先前内容未变化。不同站点与订阅本身的时效另列，采集成功不等于该源持续发布新稿。

|来源与接口|频道|建议检查间隔|本轮结果|最近成功 UTC|当前订阅条数|已收录最新发布时间 UTC|样本发稿间隔中位数|失败原因 / 访问限制|备用来源|
|---|---|---:|---|---|---:|---|---|---|---|
|[联合国新闻 · 全球](https://news.un.org/feed/subscribe/en/news/all/rss.xml)|全球要闻|5 分钟|ok|2026-12-01T15:54:18+00:00|30|2026-11-30T12:00:00+00:00|24.0 小时|本次公开请求无需凭据|中新网 · 国际|
|[BBC World](https://feeds.bbci.co.uk/news/world/rss.xml)|全球要闻|5 分钟|failed|2026-12-01T15:49:32+00:00|26|2026-12-01T15:41:55+00:00|0.9 小时|连接或读取超时|Sky News · 世界|
|[Sky News · 世界](https://feeds.skynews.com/feeds/rss/world.xml)|全球要闻|5 分钟|unchanged|2026-12-01T15:54:17+00:00|6|2026-12-01T10:11:00+00:00|6.1 小时|本次公开请求无需凭据|NPR · 世界|
|[NPR · 世界](https://feeds.npr.org/1004/rss.xml)|国际政治|15 分钟|ok|2026-12-01T15:54:18+00:00|10|2026-12-01T12:12:59+00:00|3.4 小时|本次公开请求无需凭据|人民网 · 国际|
|[人民网 · 国际](https://www.people.com.cn/rss/world.xml)|国际政治|15 分钟|unchanged|2026-12-01T15:54:18+00:00|60|2025-06-05T00:00:00+00:00|样本不足|本次公开请求无需凭据|中新网 · 国际|
|[中新网 · 国际](https://www.chinanews.com.cn/rss/world.xml)|全球要闻|5 分钟|ok|2026-12-01T15:54:18+00:00|30|2026-12-01T15:46:37+00:00|0.3 小时|本次公开请求无需凭据|联合国新闻 · 全球|
|[中新网 · 国内](https://www.chinanews.com.cn/rss/china.xml)|中国动态|15 分钟|unchanged|2026-12-01T15:54:18+00:00|30|2026-12-01T15:29:24+00:00|0.1 小时|本次公开请求无需凭据|人民网 · 时政|
|[人民网 · 时政](https://www.people.com.cn/rss/politics.xml)|中国动态|15 分钟|unchanged|2026-12-01T15:54:19+00:00|60|2025-06-05T00:00:00+00:00|24.0 小时|本次公开请求无需凭据|中新网 · 国内|
|[中新网 · 社会](https://www.chinanews.com.cn/rss/society.xml)|社会新闻|15 分钟|unchanged|2026-12-01T15:54:19+00:00|30|2026-12-01T15:35:18+00:00|0.1 小时|本次公开请求无需凭据|中新网 · 国内|
|[美联储 · 新闻稿](https://www.federalreserve.gov/feeds/press_all.xml)|全球财经|15 分钟|unchanged|2026-12-01T15:54:19+00:00|20|2026-11-25T20:00:00+00:00|26.6 小时|本次公开请求无需凭据|欧洲央行|
|[欧洲央行](https://www.ecb.europa.eu/rss/press.html)|全球财经|15 分钟|ok|2026-12-01T15:54:19+00:00|15|2026-12-01T08:00:00+00:00|19.0 小时|本次公开请求无需凭据|美联储 · 新闻稿|
|[CNBC · 国际](https://www.cnbc.com/id/100727362/device/rss/rss.html)|全球财经|15 分钟|ok|2026-12-01T15:54:20+00:00|30|2026-12-01T15:37:08+00:00|0.6 小时|本次公开请求无需凭据|欧洲央行|
|[IT之家](https://www.ithome.com/rss/)|全球科技|10 分钟|ok|2026-12-01T15:54:20+00:00|60|2026-12-01T15:39:35+00:00|0.1 小时|本次公开请求无需凭据|少数派|
|[少数派](https://sspai.com/feed)|全球科技|15 分钟|ok|2026-12-01T15:54:20+00:00|10|2026-12-01T09:08:45+00:00|3.7 小时|本次公开请求无需凭据|IT之家|
|[OpenAI News](https://openai.com/news/rss.xml)|AI人工智能|5 分钟|ok|2026-12-01T15:54:22+00:00|60|2026-11-30T08:00:00+00:00|7.0 小时|本次公开请求无需凭据|GitHub · Codex|
|[Google DeepMind](https://deepmind.google/blog/rss.xml)|AI人工智能|5 分钟|unchanged|2026-12-01T15:54:21+00:00|60|2026-11-24T13:07:53+00:00|29.5 小时|本次公开请求无需凭据|Google AI|
|[Google AI](https://blog.google/technology/ai/rss/)|AI人工智能|5 分钟|ok|2026-12-01T15:54:23+00:00|20|2026-11-30T17:00:00+00:00|24.0 小时|本次公开请求无需凭据|Google DeepMind|
|[Anthropic · 新闻](https://www.anthropic.com/news)|AI人工智能|5 分钟|ok|2026-12-01T15:54:24+00:00|40|2026-11-20T00:00:00+00:00|72.0 小时|本次公开请求无需凭据|GitHub · Claude Code|
|[Hugging Face](https://huggingface.co/blog/feed.xml)|AI人工智能|10 分钟|failed|2026-12-01T15:33:22+00:00|60|2026-11-30T22:15:02+00:00|21.6 小时|连接或读取超时|arXiv · 人工智能|
|[GitHub · Claude Code](https://api.github.com/repos/anthropics/claude-code/releases?per_page=12)|AI人工智能|5 分钟|unchanged|2026-12-01T15:54:25+00:00|12|2026-11-30T22:30:49+00:00|25.9 小时|免密公开 API，受 GitHub 访客频率限制|Anthropic · 新闻|
|[GitHub · Codex](https://api.github.com/repos/openai/codex/releases/latest)|AI人工智能|5 分钟|ok|2026-12-01T15:54:26+00:00|1|2026-11-24T00:03:55+00:00|样本不足|免密公开 API，受 GitHub 访客频率限制|OpenAI News|
|[GitHub · DeepSeek](https://api.github.com/repos/deepseek-ai/DeepSeek-V3/commits?per_page=12)|开源项目|60 分钟|unchanged|2026-12-01T15:54:26+00:00|12|2025-08-28T03:24:26+00:00|11.5 小时|免密公开 API，受 GitHub 访客频率限制|IT之家|
|[GitHub · 通义千问](https://api.github.com/repos/QwenLM/Qwen3/commits?per_page=12)|开源项目|60 分钟|unchanged|2026-12-01T15:54:27+00:00|12|2026-01-09T03:05:46+00:00|97.6 小时|免密公开 API，受 GitHub 访客频率限制|IT之家|
|[arXiv · 人工智能](https://rss.arxiv.org/rss/cs.AI)|科学前沿|60 分钟|unchanged|2026-12-01T15:54:27+00:00|60|2026-12-01T05:00:00+00:00|样本不足|本次公开请求无需凭据|NASA · 新闻稿|
|[NASA · 新闻稿](https://www.nasa.gov/news-release/feed/)|科学前沿|60 分钟|unchanged|2026-12-01T15:54:29+00:00|10|2026-12-01T05:05:00+00:00|11.2 小时|本次公开请求无需凭据|arXiv · 人工智能|
|[GitHub · PyTorch](https://api.github.com/repos/pytorch/pytorch/releases?per_page=8)|开源项目|60 分钟|unchanged|2026-12-01T15:54:29+00:00|8|2026-10-28T17:09:49+00:00|847.1 小时|免密公开 API，受 GitHub 访客频率限制|Hugging Face|
|[Hacker News](https://news.ycombinator.com/rss)|全球科技|10 分钟|failed|—|0|—|样本不足|连接或读取超时|IT之家|
|[Reddit · 本地大模型](https://www.reddit.com/r/LocalLLaMA/new/.rss)|AI人工智能|15 分钟|failed|—|0|—|样本不足|连接或读取超时|Hacker News|
|[CoinDesk](https://www.coindesk.com/arc/outboundfeeds/rss/)|数字货币|15 分钟|failed|—|0|—|样本不足|ConnectError：连接、代理或 TLS 验证失败|CNBC · 国际|
|[Eurogamer](https://www.eurogamer.net/feed)|游戏娱乐|60 分钟|unchanged|2026-12-01T15:54:32+00:00|60|2026-12-01T15:18:20+00:00|1.0 小时|本次公开请求无需凭据|IT之家|
|[GDELT · 全球治理](https://api.gdeltproject.org/api/v2/doc/doc?query=%28diplomacy%20OR%20ceasefire%29&mode=artlist&maxrecords=30&timespan=24h&format=json)|国际政治|15 分钟|failed|—|0|—|样本不足|连接或读取超时|联合国新闻 · 全球|
|[联合国新闻 · 中文](https://news.un.org/feed/subscribe/zh/news/all/rss.xml)|全球要闻|5 分钟|ok|2026-12-01T15:54:37+00:00|30|2026-11-29T12:00:00+00:00|24.0 小时|本次公开请求无需凭据|联合国新闻 · 全球|
|[Al Jazeera · 全球](https://www.aljazeera.com/xml/rss/all.xml)|全球要闻|15 分钟|failed|—|0|—|样本不足|连接或读取超时|联合国新闻 · 全球|
|[CNA · 亚洲](https://www.channelnewsasia.com/api/v1/rss-outbound-feed?_format=xml&category=6511)|全球要闻|15 分钟|ok|2026-12-01T15:54:39+00:00|20|2026-12-01T14:12:58+00:00|0.9 小时|本次公开请求无需凭据|中新网 · 国际|
|[Agência Brasil](https://agenciabrasil.ebc.com.br/rss/ultimasnoticias/feed.xml)|全球要闻|15 分钟|ok|2026-12-01T15:54:40+00:00|10|2026-12-01T15:05:00+00:00|0.3 小时|本次公开请求无需凭据|联合国新闻 · 全球|
|[Africanews](https://www.africanews.com/feed/rss)|全球要闻|15 分钟|unchanged|2026-12-01T15:54:41+00:00|50|2026-12-01T15:23:19+00:00|0.8 小时|本次公开请求无需凭据|Al Jazeera · 全球|
|[Hacker News · Algolia](https://hn.algolia.com/api/v1/search_by_date?tags=story&hitsPerPage=25&numericFilters=points%3E20)|全球科技|15 分钟|ok|2026-12-01T15:54:41+00:00|25|2026-12-01T14:13:59+00:00|0.4 小时|本次公开请求无需凭据|Hacker News|
|[Cointelegraph](https://cointelegraph.com/rss)|数字货币|15 分钟|ok|2026-12-01T15:54:41+00:00|30|2026-12-01T13:53:35+00:00|0.9 小时|本次公开请求无需凭据|CoinDesk|
|[GitHub · Kimi](https://api.github.com/repos/MoonshotAI/Kimi-K2/commits?per_page=8)|开源项目|60 分钟|unchanged|2026-12-01T15:54:42+00:00|8|2025-10-31T03:23:46+00:00|145.8 小时|免密公开 API，受 GitHub 访客频率限制|IT之家|
|[GitHub · 智谱](https://api.github.com/repos/zai-org/GLM-4.5/commits?per_page=8)|开源项目|60 分钟|unchanged|2026-12-01T15:54:43+00:00|8|2026-02-01T08:28:10+00:00|12.9 小时|免密公开 API，受 GitHub 访客频率限制|IT之家|
|[GitHub · xAI SDK](https://api.github.com/repos/xai-org/xai-sdk-python/releases/latest)|开源项目|60 分钟|unchanged|2026-12-01T15:54:43+00:00|1|2026-10-23T19:47:17+00:00|样本不足|免密公开 API，受 GitHub 访客频率限制|IT之家|
|[Meta · 技术新闻](https://about.fb.com/news/feed/)|全球科技|10 分钟|unchanged|2026-12-01T15:54:43+00:00|10|2026-12-01T15:00:37+00:00|29.4 小时|本次公开请求无需凭据|IT之家|

|[新华网 · 国际](https://www.news.cn/world/)|国际政治|15 分钟|ok（补测）|2026-12-01T15:59:47+00:00|3|2026-12-01（北京时间，精确到日）|样本不足|公开栏目及文章出版元数据，无需凭据|中新网 · 国际|

第一轮全目录检查成功 35/42 个来源。其中 27 个来源的档案包含过去30日内发表的报道。档案累计 1029 篇独立 URL 的报道，聚合为 1018 个事件。

发布者订阅入口可用于核对来源。 [中国新闻网](https://www.chinanews.com/rss/) · [人民网](https://politics.people.com.cn/ywkx/GB/368825/index.html) · [欧洲央行](https://www.ecb.europa.eu/home/html/rss.en.html) · [BBC](https://operations.bbc.co.uk/platform/feeds/NewsHeadlinesWorldEdition.htm)

Reuters、AP 商业信息流未接入。系统记录可公开获取的订阅条目及其原文链接，识别注明的通讯社署名。精确原文时间缺失时保留空值；Anthropic 使用出版方提供的日期，published_precision=day。样本发稿间隔统计最近最多60个不同发稿时间，历史滞后源可查看最新时间。GDELT 搜索返回的是监测时间，不充当发布时间。GitHub 提交属于代码库动态，不代表正式产品发布。社区线索及未评审论文分别标记。

随后补接第 43 个来源新华网国际。单源实测取回三条当日新闻；将最后一次全目录检查与补测合计，近期验证 36/43 成功，开发期间有 38/43 个来源至少一次真正入库。北京时间 2026-12-02 00:00:43 核对，档案累计 1,033 篇报道、1,022 个事件。

## 指定候选与替代入口

新华网采用公开国际频道中直接链接的文章，每 15 分钟最多核验三个当前标题和原页面的 publishdate。只精确到日，原文中缺失的摘要留空。初始对照核验发现，新华网官方老 RSS 目录中的中文国际、时政 XML 返回 2022 年 12 月的链接，英文 World/China RSS 首项为 2018 年，均不作为实时新闻使用。商业供稿服务另需订阅。中新网、人民网转载中明确署名的新华社报道保留其通讯社归属。[新华网国际频道](https://www.news.cn/world/) · [官方 RSS 目录](https://www.xinhuanet.com/english/rss/) · [新华社供稿服务](https://www.news.cn/xinhuashe/ggjs.htm)

Reuters 与 AP 的内容分发 API 需要相应许可，本次未开通。国际覆盖使用联合国、BBC、Sky、NPR 及亚非拉媒体；经其他公开源取得且标注通讯社的报道显示署名。Hacker News 主站异常时保留其公开 Algolia 索引入口，CoinDesk 对应 Cointelegraph。两者均在目录中分别显示自己的访问状态。[Reuters 内容分发](https://reutersagency.com/content-delivery-platforms/content-delivery) · [AP Media API](https://developer.ap.org/ap-media-api/)

AI 公司消息根据入口分级。OpenAI、Google DeepMind、Anthropic 有官方新闻入口；DeepSeek、通义、Kimi、智谱的仓库提交以及 xAI SDK 只代表这些项目的开发动态。Meta 新闻室、官方产品仓库、一般媒体和社区消息分别保留出处。
