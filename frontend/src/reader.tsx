import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { HistoryPanel } from "./modelProgram";
import { EditorialTools } from "./editorial";
import {
  ArrowLeft,
  ArrowRight,
  ArrowUpRight,
  Bookmark,
  BookOpen,
  FileText,
  Search,
  ThumbsDown,
  ThumbsUp,
} from "lucide-react";
import {
  address,
  api,
  beijingDate,
  cnChannels,
  editions,
  EventList,
  go,
  Heading,
  kinds,
  Meta,
  Pager,
  publication,
  safeUrl,
  Section,
  splitList,
  stamp,
  storyExcerpt,
  State,
  Tabs,
  useCommand,
  useData,
  type Article,
  type Digest,
  type EventRow,
  type Items,
} from "./shared";

interface Overview {
  counts: {
    events: number;
    articles: number;
    sources: number;
    healthy_sources: number;
  };
  last_collect?: string;
  now: string;
}
export function Home({ setup }: { setup?: ReactNode }) {
  const [version, setVersion] = useState(Date.now);
  useEffect(() => {
    const interval = 300_000;
    let last = Date.now();
    let timer: number;
    const schedule = () => {
      window.clearTimeout(timer);
      if (document.hidden) return;
      const now = Date.now();
      if (
        now - last >= interval ||
        now < last ||
        beijingDate(now) !== beijingDate(last)
      ) {
        last = now;
        setVersion(now);
      }
      const toMidnight = 86_400_000 - ((now + 8 * 3_600_000) % 86_400_000);
      timer = window.setTimeout(
        schedule,
        Math.min(interval - (now - last), toMidnight),
      );
    };
    schedule();
    document.addEventListener("visibilitychange", schedule);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", schedule);
    };
  }, []);
  const dash = useData<Overview>("/dashboard", version),
    home = useData<{
      date: string;
      focus: EventRow | null;
      highlights: EventRow[];
      highlights_period: "24h" | "archive";
    }>("/home-news", version),
    recent = useData<Items<EventRow>>("/events?limit=36&sort=recent", version),
    ai = useData<Items<EventRow>>(
      "/events?scope=ai&limit=4&sort=score",
      version,
    );
  const selection =
    home.data?.date === beijingDate(version) ? home.data : undefined;
  const main = selection?.focus;
  const counts = new Map<string, number>();
  const wire = (recent.data?.items || [])
    .filter((e) => {
      const count = counts.get(e.source_name) || 0;
      counts.set(e.source_name, count + 1);
      return count < 2;
    })
    .slice(0, 6);
  return (
    <>
      <Heading
        titleInNavigation
        title="全球要闻"
        desc={
          dash.data?.last_collect
            ? "最近采集 " + stamp(dash.data.last_collect) + "（北京时间）"
            : undefined
        }
      >
        <a className="button" href="#/digests">
          <BookOpen size={16} />
          阅读简报
        </a>
      </Heading>
      {setup}
      <div className="front-grid">
        <div className="front-main">
          <div className="section-heading">
            <h2>焦点报道</h2>
            <span className="micro">北京时间今日 · 重要性最高</span>
          </div>
          {home.error ? (
            <State error={home.error} retry={home.refresh} />
          ) : main ? (
            <div className="lead">
              <div className="lead-story">
                <Meta e={main} />
                <h2>
                  <a href={"#/event/" + main.id}>
                    {main.title_zh || main.title}
                  </a>
                </h2>
                {(main.summary_zh || main.summary) && (
                  <p className="lead-summary">{storyExcerpt(main)}</p>
                )}
                <div className="lead-links">
                  <a href={"#/event/" + main.id} className="read-link">
                    阅读事件
                    <ArrowRight size={16} />
                  </a>
                  {main.independent_count != null &&
                    main.independent_count > 1 && (
                      <a
                        href={"#/event/" + main.id + "?tab=sources"}
                        className="text-link"
                      >
                        对照 {main.independent_count} 个独立来源
                      </a>
                    )}
                </div>
              </div>
              <figure className="atlas">
                <img src="/atlas.jpg" alt="原创版画风格的地球栏目插画" />
                <figcaption>栏目插画</figcaption>
              </figure>
            </div>
          ) : selection ? (
            <State title="今日暂无焦点报道">
              {dash.data?.counts?.articles === 0 ? (
                <>
                  <p>尚未收录新闻。可查看新闻源的采集状态。</p>
                  <a className="text-link" href="#/sources">
                    查看新闻源 <ArrowRight size={15} />
                  </a>
                </>
              ) : (
                "目前尚无已确认在北京时间今天发布的候选报道。"
              )}
            </State>
          ) : (
            <State loading />
          )}
          <Section title="重点新闻" href="/channels?sort=published">
            {selection?.highlights.length ? (
              <>
                {selection.highlights_period === "archive" && (
                  <p className="hint">
                    近 24 小时暂无其他重点报道，以下为历史精选。
                  </p>
                )}
                <EventList items={selection.highlights} />
              </>
            ) : selection ? (
              <State title="暂无更多重点新闻" />
            ) : home.error ? (
              <p className="hint">重点新闻暂时无法读取。</p>
            ) : (
              <State loading />
            )}
          </Section>
        </div>
        <aside>
          <Section title="最新动态" href="/events" action="事件流">
            {recent.error ? (
              <State error={recent.error} retry={recent.refresh} />
            ) : wire.length ? (
              <ol className="wire">
                {wire.map((e) => (
                  <li key={e.id}>
                    <time
                      title={publication(
                        e.updated_at,
                        e.updated_at === e.published_at
                          ? e.published_precision
                          : undefined,
                        true,
                      )}
                    >
                      {publication(
                        e.updated_at,
                        e.updated_at === e.published_at
                          ? e.published_precision
                          : undefined,
                      )}
                      {!e.published_at ? " 收录" : ""}
                    </time>
                    <a href={"#/event/" + e.id}>{e.title_zh || e.title}</a>
                    <small>{e.source_name}</small>
                  </li>
                ))}
              </ol>
            ) : (
              <State loading={!recent.data} title="暂无动态" />
            )}
          </Section>
          <Section title="AI 行业情报" href="/ai" action="专题">
            {ai.error ? (
              <State error={ai.error} retry={ai.refresh} />
            ) : ai.data?.items.length ? (
              <div className="mini-list">
                {ai.data.items.map((e) => (
                  <a href={"#/event/" + e.id} key={e.id}>
                    <small>{e.topic || e.confidence}</small>
                    {e.title_zh || e.title}
                  </a>
                ))}
              </div>
            ) : (
              <State loading={!ai.data} title="暂无 AI 报道" />
            )}
          </Section>
        </aside>
      </div>
    </>
  );
}
const aiTopics = [
  "模型发布",
  "价格与额度",
  "开发工具",
  "研究评测",
  "算力芯片",
  "多模态",
  "行业合作",
  "公司动态",
];
export function Listing({
  view,
  params,
}: {
  view: "ai" | "channels" | "library" | "events";
  params: URLSearchParams;
}) {
  const q = params.get("q") || "",
    page = Math.max(1, Number(params.get("page")) || 1),
    channel = params.get("channel") || "",
    tab = params.get("tab") || "all",
    readingHistory = view === "library" && tab === "history",
    sort = params.get("sort") || (view === "events" ? "recent" : "score"),
    topic = params.get("topic") || "",
    days = ["1", "7", "30"].includes(params.get("days") || "")
      ? params.get("days")!
      : "",
    kind = params.get("kind") || "",
    tag = params.get("tag") || "";
  const [input, setInput] = useState(q),
    [showOfficial, setShowOfficial] = useState(false),
    [tagInput, setTagInput] = useState(tag);
  useEffect(() => {
    setInput(q);
    setTagInput(tag);
  }, [q, tag, view]);
  function change(changes: Record<string, string | number>) {
    go(
      address("/" + view, {
        ...Object.fromEntries(params),
        page: 1,
        ...changes,
      }),
    );
  }
  const feed = useData<Items<EventRow>>(
    address("/events", {
      q,
      channel,
      page,
      limit: 15,
      sort,
      scope:
        view === "ai"
          ? "ai"
          : tab === "history"
            ? "history"
            : view === "library"
              ? "archive"
              : "all",
      saved: tab === "saved" ? "true" : null,
      topic,
      kind,
      tag,
      days,
    }),
  );
  const official = useData<Items<EventRow>>(
    view === "ai" ? "/events?scope=ai&kind=official&sort=recent&limit=4" : null,
  );
  const title = {
    ai: "AI 行业情报",
    channels: "新闻频道",
    library: "新闻知识库",
    events: "事件追踪",
  }[view];
  const desc = {
    ai: "模型发布、产品价格与研究进展，按消息来源查阅。",
    channels: "按主题查阅已采集的全球报道。",
    library: "检索新闻全文，回看收藏、标签和阅读记录。",
    events:
      (sort === "published"
        ? "按报道时间从新到旧排列"
        : sort === "score"
          ? "按重要性排列"
          : "按最近更新排列") + "，打开事件可查看来源与进展时间线。",
  }[view];
  return (
    <>
      <Heading titleInNavigation title={title} desc={desc}>
        {q && (
          <a
            className="button"
            href={"#" + address("/tracking", { keyword: q })}
          >
            追踪此关键词
          </a>
        )}
      </Heading>
      {view === "library" && (
        <Tabs
          label="知识库范围"
          value={tab}
          onChange={(v) => change({ tab: v })}
          items={Object.entries({
            all: "全部报道",
            saved: "我的收藏",
            history: "阅读历史",
          })}
        />
      )}
      {view === "ai" && (
        <div className="company-line" aria-label="公司筛选">
          <span>公司追踪</span>
          {[
            "OpenAI",
            "Anthropic",
            "Google DeepMind",
            "DeepSeek",
            "xAI",
            "Meta AI",
            "通义千问",
            "Kimi",
            "智谱",
          ].map((name) => (
            <a
              key={name}
              href={
                "#" +
                address("/ai", {
                  ...Object.fromEntries(params),
                  q: name,
                  page: 1,
                })
              }
              aria-current={name === q ? "true" : undefined}
            >
              {name}
            </a>
          ))}
        </div>
      )}
      <form
        className="filters"
        onSubmit={(e) => {
          e.preventDefault();
          change({ q: input.trim(), tag: tagInput.trim() });
        }}
      >
        <label className="searchbox">
          <Search size={17} />
          <input
            aria-label="搜索新闻"
            placeholder={
              view === "ai" ? "搜索公司、模型或产品" : "搜索标题、正文或实体"
            }
            value={input}
            onChange={(e) => setInput(e.target.value)}
          />
        </label>
        {view === "library" && (
          <input
            className="tag-filter"
            aria-label="标签筛选"
            placeholder="按标签筛选"
            value={tagInput}
            onChange={(e) => setTagInput(e.target.value)}
          />
        )}
        <button type="submit">搜索</button>
        {view === "ai" ? (
          <>
            <select
              aria-label="AI 主题"
              value={topic}
              onChange={(e) => change({ topic: e.target.value })}
            >
              <option value="">全部主题</option>
              {aiTopics.map((t) => (
                <option key={t}>{t}</option>
              ))}
            </select>
            <select
              aria-label="来源类型"
              value={kind}
              onChange={(e) => change({ kind: e.target.value })}
            >
              <option value="">全部来源类型</option>
              {Object.entries(kinds).map(([v, t]) => (
                <option value={v} key={v}>
                  {t}
                </option>
              ))}
            </select>
          </>
        ) : (
          <select
            aria-label="频道"
            value={channel}
            onChange={(e) => change({ channel: e.target.value })}
          >
            <option value="">全部频道</option>
            {cnChannels.map((t) => (
              <option key={t}>{t}</option>
            ))}
          </select>
        )}
        <select
          aria-label="更新时间范围"
          value={days}
          onChange={(e) => change({ days: e.target.value })}
        >
          <option value="">全部时间</option>
          <option value="1">近 24 小时更新</option>
          <option value="7">近 7 天更新</option>
          <option value="30">近 30 天更新</option>
        </select>
        <select
          aria-label="排序"
          value={readingHistory ? "read_at" : sort}
          disabled={readingHistory}
          onChange={(e) => change({ sort: e.target.value })}
        >
          {readingHistory ? (
            <option value="read_at">最近阅读</option>
          ) : (
            <>
              <option value="score">重要优先</option>
              <option value="recent">最近更新</option>
              <option value="published">报道时间从新到旧</option>
            </>
          )}
        </select>
      </form>
      <div className={view === "ai" ? "intelligence-grid" : "archive-stream"}>
        <div>
          <div className="result-count">
            {feed.data
              ? (feed.data.total ?? feed.data.items.length) + " 条事件"
              : feed.error
                ? "读取失败"
                : "正在查询…"}
          </div>
          {feed.error ? (
            <State error={feed.error} retry={feed.refresh} />
          ) : !feed.data ? (
            <State loading />
          ) : feed.data.items.length ? (
            <>
              <EventList items={feed.data.items} />
              <Pager
                page={page}
                total={feed.data.total || 0}
                size={15}
                change={(p) => change({ page: p })}
              />
            </>
          ) : (
            <State
              title={
                tab === "saved"
                  ? "暂无收藏"
                  : tab === "history"
                    ? "暂无阅读记录"
                    : "未找到匹配的事件"
              }
            >
              {q || tag || kind || topic || days || channel ? (
                <a href={"#" + address("/" + view, { tab: params.get("tab") })}>
                  清除筛选
                </a>
              ) : tab === "saved" ? (
                "打开事件，点击「收藏」即可在这里找到。"
              ) : (
                <a href="#/sources">查看新闻源状态</a>
              )}
            </State>
          )}
        </div>
        {view === "ai" && (
          <aside
            className={"official-desk" + (showOfficial ? " expanded" : "")}
          >
            <button
              className="official-toggle"
              aria-expanded={showOfficial}
              aria-controls="official-stories"
              onClick={() => setShowOfficial(!showOfficial)}
            >
              含官方信源的最新事件 {showOfficial ? "−" : "+"}
            </button>
            <div id="official-stories">
              <Section
                title="含官方信源的最新事件"
                href={address("/ai", { kind: "official", sort: "recent" })}
                action="查看全部"
              >
                {official.error ? (
                  <State error={official.error} retry={official.refresh} />
                ) : official.data?.items.length ? (
                  <ol className="wire">
                    {official.data.items.map((item) => (
                      <li key={item.id}>
                        <time>
                          {item.published_at
                            ? publication(
                                item.published_at,
                                item.published_precision,
                              )
                            : stamp(item.updated_at) + " 收录"}
                        </time>
                        <a href={"#/event/" + item.id}>
                          {item.title_zh || item.title}
                        </a>
                        <small>{item.source_name}</small>
                      </li>
                    ))}
                  </ol>
                ) : (
                  <State loading={!official.data} title="暂无官方动态" />
                )}
              </Section>
            </div>
          </aside>
        )}
      </div>
    </>
  );
}
interface Analysis {
  tier: number;
  revision: number;
  model: string;
  provenance?: string;
  created_at: string;
  result: {
    title_zh?: string;
    summary_zh?: string;
    claims?: { kind: string; text: string; source_ids: number[] }[];
  };
  sources: { id: number; url: string; title: string; name: string }[];
}
const claimKinds: Record<string, string> = {
  confirmed: "已核实事实",
  reported: "单方报道",
  viewpoint: "来源观点",
  inference: "AI 推断",
  rumor: "未经证实",
  question: "待核实问题",
};
function AnalysisEntries({ items }: { items: Analysis[] }) {
  return (
    <>
      {items.map((entry, i) => (
        <div className="analysis" key={i}>
          <div className="meta">
            <strong>
              {(
                {
                  openai: "OpenAI 实际生成",
                  compatible: "兼容模型生成",
                  adapter: "测试适配器",
                  legacy: "历史记录 · 来源待核",
                } as Record<string, string>
              )[entry.provenance || "legacy"] || "历史记录 · 来源待核"}
            </strong>{" "}
            · 版本 {entry.revision} · 第 {entry.tier} 级 · {entry.model} ·{" "}
            {stamp(entry.created_at)}
          </div>
          {entry.result.claims?.map((c, j) => (
            <div className="claim" key={j}>
              <b>{claimKinds[c.kind] || c.kind}</b>
              <p>{c.text}</p>
              {c.source_ids.map((k) => {
                const s = entry.sources.find((v) => v.id === k);
                return s && safeUrl(s.url) ? (
                  <a
                    key={k}
                    target="_blank"
                    rel="noreferrer"
                    href={safeUrl(s.url)}
                  >
                    {s.name || s.title} ↗{" "}
                  </a>
                ) : null;
              })}
            </div>
          ))}
        </div>
      ))}
    </>
  );
}
export function DigestEvent({
  articleId,
  tab,
}: {
  articleId: number;
  tab: string;
}) {
  const result = useData<{ event_id: number }>(
    "/articles/" + articleId + "/event",
  );
  return result.data ? (
    <Detail id={result.data.event_id} tab={tab} />
  ) : (
    <State
      error={result.error}
      loading={!result.error}
      retry={result.refresh}
    />
  );
}
interface AnalysisStatus {
  state: string;
  reason?: string;
  job_id?: number;
  label: string;
  detail: string;
  revision: number;
  analysis_id: number | null;
  failed_usage_id?: number;
  validation_failure?: ValidationFailure | null;
}
interface ValidationFailure {
  usage_id: number;
  reason: string;
  issue: {
    path: string;
    reason: string;
    source_id?: number;
    reported_id?: number;
    allowed_ids?: number[];
    extra_field?: string;
    quote?: string;
    source_title?: string;
    source_excerpt?: string;
  } | null;
}

function FailureDetail({
  failure,
  current,
}: {
  failure: ValidationFailure;
  current: boolean;
}) {
  const issue = failure.issue;
  const position = issue?.path.match(
    /^claims\[(\d+)\](?:\.(?:source_ids|evidence)\[(\d+)\])?/,
  );
  const body = issue ? (
    <div className="form-content">
      <p>
        {position && (
          <>
            第 {Number(position[1]) + 1} 条说法
            {position[2] !== undefined && (
              <> · 第 {Number(position[2]) + 1} 条引用</>
            )}{" "}
            ·{" "}
          </>
        )}
        字段 <code>{issue.path}</code>
      </p>
      <p>{issue.reason}</p>
      {issue.extra_field && (
        <p>
          额外字段 <code>{issue.extra_field}</code>
        </p>
      )}
      {issue.reported_id !== undefined && (
        <p>模型返回的来源编号 {issue.reported_id}</p>
      )}
      {issue.allowed_ids && (
        <p>本次提供的来源编号 {issue.allowed_ids.join("、")}</p>
      )}
      {issue.source_id !== undefined && <p>引用的来源编号 {issue.source_id}</p>}
      {issue.quote && (
        <>
          <strong>模型引用的文字</strong>
          <blockquote>{issue.quote}</blockquote>
        </>
      )}
      {issue.source_title && (
        <>
          <strong>送给模型的来源标题</strong>
          <p>{issue.source_title}</p>
        </>
      )}
      {issue.source_excerpt !== undefined && (
        <>
          <strong>送给模型的来源摘录</strong>
          <p>{issue.source_excerpt || "来源仅提供标题。"}</p>
        </>
      )}
    </div>
  ) : (
    <p className="hint">旧记录仅保留失败类别，未记录具体字段或引文。</p>
  );
  return current ? (
    body
  ) : (
    <details className="panel">
      <summary>
        上次校验失败 · 请求 {failure.usage_id} · {failure.reason}
      </summary>
      {body}
    </details>
  );
}
const statusRefreshDelay = (status?: AnalysisStatus) =>
  status?.analysis_id ? 30_000 : 4_000;
const retryFailedRead = (data?: unknown) => (data === undefined ? 4_000 : 0);
const refreshUntilTranslation = (event?: EventRow) =>
  !event ? 4_000 : event.title_zh || event.summary_zh ? 0 : 60_000;

export function Detail({ id, tab }: { id: number; tab: string }) {
  const status = useData<AnalysisStatus>(
    "/analysis-status/" + id,
    0,
    statusRefreshDelay,
  );
  const contentVersion = status.data
    ? `${status.data.revision}/${status.data.analysis_id ?? ""}`
    : "";
  const item = useData<
      EventRow & {
        articles: Article[];
        editorial_history?: {
          id: number;
          action: string;
          reason: string;
          created_at: string;
          undone_at?: string;
        }[];
        related?: {
          id: number;
          title: string;
          channel: string;
          updated_at: string;
        }[];
        timeline: {
          at: string;
          title: string;
          summary?: string;
          revision: number;
          article_id: number;
        }[];
      }
    >(
      "/events/" + id,
      contentVersion,
      status.data?.state === "failed"
        ? refreshUntilTranslation
        : retryFailedRead,
    ),
    analysis = useData<Items<Analysis>>(
      "/events/" + id + "/analysis",
      contentVersion,
      retryFailedRead,
    ),
    cmd = useCommand(),
    e = item.data;
  const [tagText, setTags] = useState(""),
    [editing, setEditing] = useState(false);
  useEffect(() => {
    setEditing(false);
    if (id > 0)
      api("/events/" + id + "/feedback", "POST", { action: "read" }).catch(
        () => {},
      );
  }, [id]);
  async function feedback(action: string, tags?: string[]) {
    const ok = await cmd.run(
      () => api("/events/" + id + "/feedback", "POST", { action, tags }),
      "已更新阅读偏好",
    );
    if (ok) {
      setEditing(false);
      item.refresh();
    }
  }
  if (!e)
    return (
      <State error={item.error} retry={item.refresh} loading={!item.error} />
    );
  const latest =
      analysis.data?.items.filter((r) => r.revision === e.revision) || [],
    historical =
      analysis.data?.items.filter((r) => r.revision !== e.revision) || [],
    a = latest[0],
    reviewed = e.translation_source === "reviewed_source",
    reviewUrl = reviewed ? safeUrl(e.translation_source_url) : undefined,
    titleZh = reviewed ? e.title_zh : a?.result?.title_zh || e.title_zh,
    summaryZh = reviewed ? e.summary_zh : a?.result?.summary_zh || e.summary_zh,
    section = ["overview", "sources", "timeline"].includes(tab)
      ? tab
      : "overview";
  return (
    <article className="detail">
      <a className="crumb" href="#/events">
        <ArrowLeft size={14} />
        返回事件列表
      </a>
      <Meta e={e} />
      <h1>{titleZh || e.title}</h1>
      {titleZh && titleZh !== e.title && <p className="original">{e.title}</p>}
      <div className="detail-meta">
        <span>{e.confidence}</span>
        {reviewed &&
          (reviewUrl ? (
            <a
              className="text-link"
              href={reviewUrl}
              target="_blank"
              rel="noreferrer"
              title="查看核译使用的原文"
            >
              原文核译 <ArrowUpRight size={12} />
            </a>
          ) : (
            <span>原文核译</span>
          ))}
        {e.evidence_type && (
          <span title={e.evidence_basis}>{e.evidence_type}</span>
        )}
        {status.data && (
          <span className="analysis-status" title={status.data.detail}>
            {status.data.label}
          </span>
        )}
        <span>重要性 {Math.round(e.score)}</span>
        <span>{e.independent_count ?? "—"} 个独立来源</span>
      </div>
      <div className="actions reader-actions">
        <button
          disabled={cmd.busy}
          aria-pressed={Boolean(e.saved)}
          onClick={() => feedback(e.saved ? "unsave" : "save")}
        >
          <Bookmark size={15} fill={e.saved ? "currentColor" : "none"} />
          {e.saved ? "已收藏" : "收藏"}
        </button>
        <button
          disabled={cmd.busy}
          aria-pressed={e.feedback === "like"}
          onClick={() => feedback(e.feedback === "like" ? "clear" : "like")}
        >
          <ThumbsUp size={15} />
          喜欢
        </button>
        <button
          disabled={cmd.busy}
          aria-pressed={e.feedback === "dislike"}
          onClick={() =>
            feedback(e.feedback === "dislike" ? "clear" : "dislike")
          }
        >
          <ThumbsDown size={15} />
          不感兴趣
        </button>
        <button
          onClick={() => {
            setTags((e.tags || []).join("，"));
            setEditing(!editing);
          }}
        >
          编辑标签
        </button>
      </div>
      {editing && (
        <form
          className="filters"
          onSubmit={(s) => {
            s.preventDefault();
            feedback("tags", splitList(tagText));
          }}
        >
          <input
            aria-label="事件标签"
            value={tagText}
            placeholder="多个标签用逗号隔开"
            onChange={(v) => setTags(v.target.value)}
          />
          <button disabled={cmd.busy}>保存标签</button>
        </form>
      )}
      {cmd.feedback}
      {e.tags?.length ? (
        <div className="pills">
          {e.tags.map((t) => (
            <a key={t} href={"#" + address("/library", { tag: t })}>
              {t}
            </a>
          ))}
        </div>
      ) : null}
      <Tabs
        label="事件视图"
        items={Object.entries({
          overview: "报道概览",
          sources: "来源对照 · " + e.articles.length,
          timeline: "事件时间线",
        })}
        value={section}
        onChange={(v) => go(address("/event/" + id, { tab: v }))}
      />
      {section === "overview" ? (
        <div className="reading-grid">
          <div>
            <Section title={summaryZh ? "中文摘要" : "来源摘要"}>
              <p className="reading-copy">
                {summaryZh || e.summary || "来源未提供摘要。请查看原始报道。"}
              </p>
              {safeUrl(e.origin_url) && (
                <a
                  className="text-link"
                  target="_blank"
                  rel="noreferrer"
                  href={safeUrl(e.origin_url)}
                >
                  查看原始报道
                  <ArrowUpRight size={16} />
                </a>
              )}
            </Section>
            {e.articles.length > 1 && (
              <Section
                title="报道来源"
                href={address("/event/" + id, { tab: "sources" })}
                action="对照报道"
              >
                <ol className="evidence-index">
                  {e.articles.slice(0, 3).map((article) => (
                    <li key={article.id}>
                      <span>{article.source_name}</span>
                      {safeUrl(article.url) ? (
                        <a
                          target="_blank"
                          rel="noreferrer"
                          href={safeUrl(article.url)}
                        >
                          {article.title} <ArrowUpRight size={13} />
                        </a>
                      ) : (
                        article.title
                      )}
                    </li>
                  ))}
                </ol>
              </Section>
            )}
            <Section title="分析与核实">
              {status.data && <p className="hint">{status.data.detail}</p>}
              {status.data?.validation_failure && (
                <FailureDetail
                  failure={status.data.validation_failure}
                  current={
                    status.data.failed_usage_id ===
                    status.data.validation_failure.usage_id
                  }
                />
              )}
              {analysis.error ? (
                <State error={analysis.error} retry={analysis.refresh} />
              ) : !analysis.data ? (
                <State loading />
              ) : latest.length ? (
                <AnalysisEntries items={latest} />
              ) : status.data?.state === "automatic_paused" ? (
                <>
                  <p>可在下方展开「按需分析此事件」，预览本篇的分析费用。</p>
                  <a className="text-link" href="#/settings">
                    系统设置 → 自动付费授权
                  </a>
                </>
              ) : status.data?.state === "budget_paused" ? (
                status.data.reason === "daily_limit" ? (
                  <a href="#/settings">查看模型的每日调用上限</a>
                ) : (
                  <a href="#/budget">查看费用中心</a>
                )
              ) : status.data?.job_id ? (
                <a href={"#" + address("/ops", { job: status.data.job_id })}>
                  查看任务记录
                </a>
              ) : status.data?.state === "failed" ? (
                <a href="#/budget">查看模型请求记录</a>
              ) : (
                <p className="subtle">
                  当前进展尚无 AI 分析。可在模型设置查看配置和授权状态。
                </p>
              )}
              {historical.length > 0 && (
                <details className="panel">
                  <summary>历史版本分析 · {historical.length} 份</summary>
                  <div className="form-content">
                    <AnalysisEntries items={historical} />
                  </div>
                </details>
              )}
            </Section>
            <HistoryPanel key={id} eventId={id} />
          </div>
          <aside>
            <Section title="事件资料">
              <dl className="kv">
                <dt>所属地区</dt>
                <dd>{e.region || "待提取"}</dd>
                <dt>事件发生</dt>
                <dd>
                  {e.occurred_at ? stamp(e.occurred_at, "full") : "来源未明确"}
                </dd>
                <dt>最近更新</dt>
                <dd>
                  {publication(
                    e.updated_at,
                    e.updated_at === e.published_at
                      ? e.published_precision
                      : undefined,
                    true,
                  )}
                </dd>
                <dt>主题</dt>
                <dd>{e.topic || e.channel}</dd>
              </dl>
              {e.entities?.length ? (
                <div className="pills">
                  {e.entities.map((t) => (
                    <a key={t} href={"#" + address("/library", { q: t })}>
                      {t}
                    </a>
                  ))}
                </div>
              ) : null}
            </Section>
            {Boolean(e.related?.length) && (
              <Section title="相关历史">
                <div className="mini-list">
                  {e.related?.map((r) => (
                    <a key={r.id} href={"#/event/" + r.id}>
                      <small>
                        {r.channel} · {stamp(r.updated_at)}
                      </small>
                      {r.title}
                    </a>
                  ))}
                </div>
              </Section>
            )}
            {e.score_reasons && (
              <Section title="评分依据">
                <dl className="kv">
                  {Object.entries(e.score_reasons).map(([k, v]) => (
                    <div key={k}>
                      <dt>{k}</dt>
                      <dd>{String(v)}</dd>
                    </div>
                  ))}
                </dl>
              </Section>
            )}
          </aside>
        </div>
      ) : section === "sources" ? (
        <Section title="各来源报道">
          {e.articles.map((a) => (
            <article className="source-article" key={a.id}>
              <div className="meta">
                {a.source_name} · {kinds[a.kind] || a.kind}
                {a.agency ? " · " + a.agency : ""}
              </div>
              <h3>{a.title}</h3>
              {a.evidence_type && (
                <p className="hint">
                  {a.evidence_type} · {a.evidence_basis}
                </p>
              )}
              <p>{a.summary}</p>
              {a.observed_via && a.observed_via.length > 1 && (
                <p className="hint">
                  同一篇报道也收录于{" "}
                  {a.observed_via
                    .filter((name) => name !== a.source_name)
                    .join("、")}
                </p>
              )}
              {a.content && a.content !== a.summary && (
                <details className="panel">
                  <summary>阅读采集正文</summary>
                  <div className="form-content reading-copy">{a.content}</div>
                </details>
              )}
              <div className="meta">
                <span>
                  发布{" "}
                  {publication(a.published_at, a.published_precision, true)}
                </span>
                <span>采集 {stamp(a.collected_at, "full")}</span>
                {a.announced_at && (
                  <span>
                    公布{" "}
                    {publication(a.announced_at, a.announced_precision, true)}
                  </span>
                )}
                {a.occurred_at && (
                  <span>事件发生 {stamp(a.occurred_at, "full")}</span>
                )}
                {a.updated_at && (
                  <span>
                    更新{" "}
                    {publication(
                      a.updated_at,
                      a.updated_at === a.published_at
                        ? a.published_precision
                        : undefined,
                      true,
                    )}
                  </span>
                )}
              </div>
              {safeUrl(a.url) && (
                <a
                  href={safeUrl(a.url)}
                  target="_blank"
                  rel="noreferrer"
                  className="text-link"
                >
                  访问来源
                  <ArrowUpRight size={15} />
                </a>
              )}
            </article>
          ))}
        </Section>
      ) : (
        <Section title="进展时间线">
          {e.timeline.length ? (
            <ol className="wire evidence-timeline">
              {e.timeline.map((t) => {
                const article = e.articles.find(
                  (item) => item.id === t.article_id,
                );
                const url = safeUrl(article?.url);
                return (
                  <li key={t.revision}>
                    <div className="meta">
                      <time>
                        {publication(
                          t.at,
                          t.at === article?.published_at
                            ? article.published_precision
                            : undefined,
                          true,
                        )}
                      </time>
                      <span>进展 {t.revision}</span>
                    </div>
                    <strong>{t.title}</strong>
                    {t.summary && t.summary !== t.title && <p>{t.summary}</p>}
                    {url && article && (
                      <a
                        className="text-link"
                        href={url}
                        target="_blank"
                        rel="noreferrer"
                      >
                        {article.source_name}
                        <ArrowUpRight size={14} />
                      </a>
                    )}
                  </li>
                );
              })}
            </ol>
          ) : (
            <State title="暂无进展记录" />
          )}
        </Section>
      )}
      <EditorialTools
        eventId={id}
        articles={e.articles}
        history={e.editorial_history || []}
        refresh={item.refresh}
      />
    </article>
  );
}
export function Markdown({ text }: { text: string }) {
  // Only render the headings, links and lists used by local digests. Imported text stays in React text nodes.
  return (
    <div className="digest-body">
      {text
        .split(/\r?\n/)
        .filter((l) => l.trim())
        .map((line, i) => {
          const title = /^(#{1,4})\s+(.+)/.exec(line);
          const raw = title ? title[2] : line.replace(/^[-*]\s+/, "• ");
          const parts = raw
            .split(/(\[[^\]]+\]\(https?:\/\/[^\s)]+\))/g)
            .map((s, j) => {
              const link = /^\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)$/.exec(s);
              return link && safeUrl(link[2]) ? (
                <a
                  key={j}
                  href={safeUrl(link[2])}
                  target="_blank"
                  rel="noreferrer"
                >
                  {link[1]} ↗
                </a>
              ) : (
                s
              );
            });
          return title ? <h3 key={i}>{parts}</h3> : <p key={i}>{parts}</p>;
        })}
    </div>
  );
}
export function Digests({ selected }: { selected: number }) {
  const list = useData<Items<Digest>>("/digests"),
    id = selected || list.data?.items[0]?.id || 0,
    detail = useData<Digest>(id ? "/digests/" + id : null),
    cloud = useData<Items<Analysis>>(
      id ? "/digests/" + id + "/analysis" : null,
    ),
    cmd = useCommand(),
    [kind, setKind] = useState("morning"),
    [edition, setEdition] = useState("brief");
  async function generate(e: FormEvent) {
    e.preventDefault();
    await cmd.run(async () => {
      const result = await api<{ id: number }>("/digests", "POST", { kind });
      list.refresh();
      if (result.id === id) detail.refresh();
      else if (result.id) go("/digests/" + result.id);
    }, "简报已生成");
  }
  return (
    <>
      <Heading
        titleInNavigation
        title="每日简报"
        desc="北京时间 08:00 早报、19:30 晚报，每周日 10:00 周报。"
      />
      <form className="filters" onSubmit={generate}>
        <label>
          手动生成
          <select value={kind} onChange={(e) => setKind(e.target.value)}>
            {Object.entries(editions).map(([v, t]) => (
              <option value={v} key={v}>
                {t}
              </option>
            ))}
          </select>
        </label>
        <button className="primary" disabled={cmd.busy}>
          <FileText size={16} />
          {cmd.busy ? "正在生成…" : "生成简报"}
        </button>
      </form>
      {cmd.feedback}
      {list.error ? (
        <State error={list.error} retry={list.refresh} />
      ) : !list.data ? (
        <State loading />
      ) : (
        <div className="digest-layout">
          {list.data.items.length > 0 && (
            <label className="digest-picker">
              历史简报
              <select
                value={id}
                onChange={(e) => go("/digests/" + e.target.value)}
              >
                {list.data.items.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.title} · {stamp(d.created_at, "clock")}
                  </option>
                ))}
              </select>
            </label>
          )}
          <aside>
            <Section title="历史简报">
              {list.data.items.length ? (
                list.data.items.map((d) => (
                  <a
                    className={
                      "digest-index " + (id === d.id ? "selected" : "")
                    }
                    key={d.id}
                    href={"#/digests/" + d.id}
                  >
                    <small>{stamp(d.created_at, "full")}</small>
                    <strong>{d.title}</strong>
                  </a>
                ))
              ) : (
                <State title="暂无历史简报" />
              )}
            </Section>
          </aside>
          <div>
            {id ? (
              detail.error ? (
                <State error={detail.error} retry={detail.refresh} />
              ) : !detail.data ? (
                <State loading />
              ) : (
                <>
                  <div className="meta">
                    {editions[detail.data.kind]} ·{" "}
                    {stamp(detail.data.created_at)}
                  </div>
                  <h2 className="digest-title">{detail.data.title}</h2>
                  <div className="action-row">
                    <Tabs
                      label="简报篇幅"
                      value={edition}
                      onChange={setEdition}
                      items={Object.entries({
                        brief: "简要版",
                        full: "完整版",
                      })}
                    />
                    <div className="actions">
                      {["md", "html", "eml"].map((f) => (
                        <a
                          key={f}
                          className="text-link"
                          href={address("/api/digests/" + id + "/export", {
                            format: f,
                            edition,
                          })}
                          download
                          title={
                            f === "eml"
                              ? "下载无收件人的邮件草稿，打开后可自行填写并发送"
                              : undefined
                          }
                        >
                          {f === "eml"
                            ? "邮件草稿 EML"
                            : "导出 " + f.toUpperCase()}
                        </a>
                      ))}
                    </div>
                  </div>
                  {edition === "brief" &&
                  detail.data.items?.length &&
                  detail.data.items.every(
                    (item) => item && Number.isInteger(item.id) && item.title,
                  ) ? (
                    <>
                      <p className="digest-window">
                        {detail.data.brief
                          .split(/\r?\n/)
                          .find((line) => line.startsWith("北京时间"))}
                      </p>
                      <ol className="digest-short">
                        {detail.data.items.slice(0, 10).map((item) => (
                          <li key={item.id}>
                            <a
                              className="digest-headline"
                              href={
                                "#" +
                                address("/event/" + item.id, {
                                  article: item.article_id,
                                })
                              }
                            >
                              {item.title}
                            </a>
                            <div className="meta">
                              {item.channel && (
                                <span className="channel">{item.channel}</span>
                              )}
                              {safeUrl(item.url) ? (
                                <a
                                  href={safeUrl(item.url)}
                                  target="_blank"
                                  rel="noreferrer"
                                >
                                  {item.source_name} <ArrowUpRight size={12} />
                                </a>
                              ) : (
                                <span>{item.source_name}</span>
                              )}
                            </div>
                          </li>
                        ))}
                      </ol>
                    </>
                  ) : (
                    <Markdown
                      text={
                        (edition === "brief"
                          ? detail.data.brief
                          : detail.data.body
                        )
                          ?.replace(/^# [^\n]*\n/, "")
                          .trimStart() || "本时段暂无可收录事件。"
                      }
                    />
                  )}
                  <Section title="综合分析">
                    {cloud.error ? (
                      <State error={cloud.error} retry={cloud.refresh} />
                    ) : !cloud.data ? (
                      <State loading />
                    ) : cloud.data.items.length ? (
                      <AnalysisEntries items={cloud.data.items} />
                    ) : (
                      <p className="subtle">本期尚无模型综合分析。</p>
                    )}
                  </Section>
                </>
              )
            ) : (
              <State title="还没有可阅读的简报">
                可以手动生成当前时段简报，也可等待下次定时生成。
              </State>
            )}
          </div>
        </div>
      )}
    </>
  );
}
