import {
  useCallback,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import {
  ArrowRight,
  ChevronLeft,
  ChevronRight,
  CircleAlert,
  Inbox,
  LoaderCircle,
  RefreshCw,
} from "lucide-react";

export const maxTierConcurrency = 16;
export const maxNetworkConcurrency = 3 * maxTierConcurrency;

export interface EventRow {
  id: number;
  title: string;
  title_zh?: string;
  summary_zh?: string;
  translation_source?: "reviewed_source";
  translation_source_url?: string;
  summary: string;
  channel: string;
  region?: string;
  score: number;
  confidence: string;
  updated_at: string;
  revision: number;
  source_count: number;
  independent_count?: number;
  source_name: string;
  origin_url?: string;
  entities?: string[];
  tags?: string[];
  saved: boolean;
  feedback?: string;
  occurred_at?: string;
  published_at?: string;
  published_precision?: string;
  topic?: string;
  score_reasons?: Record<string, number>;
  read_at?: string;
  evidence_type?: string;
  evidence_basis?: string;
}
export interface Article {
  id: number;
  title: string;
  summary: string;
  url: string;
  source_name: string;
  kind: string;
  content?: string;
  published_at?: string;
  published_precision?: string;
  collected_at?: string;
  updated_at?: string;
  agency?: string;
  observed_via?: string[];
  evidence_type?: string;
  evidence_basis?: string;
  announced_at?: string;
  announced_precision?: string;
  occurred_at?: string;
}
export interface Source {
  id: number;
  name: string;
  url: string;
  channel: string;
  kind: string;
  enabled: boolean;
  interval_minutes: number;
  last_success?: string;
  last_error?: string;
  last_count?: number;
  next_fetch?: string;
}
export interface Digest {
  id: number;
  kind: string;
  title: string;
  created_at: string;
  body: string;
  brief: string;
  items?: {
    id: number;
    title: string;
    url: string;
    source_name: string;
    channel?: string;
    article_id?: number;
  }[];
}
export interface Rule {
  id: number;
  name: string;
  keywords: string[];
  sources: number[];
  interval_minutes: number;
  min_score: number;
  notify: boolean;
  enabled: boolean;
  last_checked?: string | null;
}
export interface Items<T> {
  items: T[];
  total?: number;
}
export const kinds: Record<string, string> = {
  official: "官方公告",
  media: "新闻媒体",
  wire: "通讯社",
  community: "社区消息",
  research: "研究论文",
  aggregator: "新闻聚合",
};
export const editions: Record<string, string> = {
  morning: "早报",
  evening: "晚报",
  weekly: "周报",
};
export const cnChannels = [
  "全球要闻",
  "AI人工智能",
  "国际政治",
  "全球科技",
  "全球财经",
  "中国动态",
  "数字货币",
  "科学前沿",
  "开源项目",
  "社会新闻",
  "游戏娱乐",
];
export function stamp(
  v?: string | null,
  mode: "short" | "full" | "clock" = "short",
) {
  if (!v) return "—";
  const d = new Date(v);
  if (Number.isNaN(d.valueOf())) return "—";
  return new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai",
    hour12: false,
    ...(mode === "clock"
      ? {}
      : mode === "full"
        ? { year: "numeric", month: "2-digit", day: "2-digit" }
        : { month: "2-digit", day: "2-digit" }),
    hour: "2-digit",
    minute: "2-digit",
  }).format(d);
}
export const money = (n?: number | null, precise = false) =>
  n == null
    ? "—"
    : new Intl.NumberFormat("en-US", {
        style: "currency",
        currency: "USD",
        minimumFractionDigits: 2,
        maximumFractionDigits: precise || (n > 0 && n < 0.01) ? 6 : 2,
      }).format(n);
export function safeUrl(url?: string | null) {
  if (!url) return undefined;
  try {
    const u = new URL(url);
    return ["https:", "http:"].includes(u.protocol) &&
      !u.username &&
      !u.password
      ? u.href
      : undefined;
  } catch {
    return undefined;
  }
}
export function fmtError(d: unknown): string {
  if (typeof d === "string") return d;
  if (Array.isArray(d))
    return d
      .map((x) =>
        typeof x === "object" && x !== null && "msg" in x
          ? String(x.msg)
          : "参数错误",
      )
      .join("；");
  return "服务无法处理请求";
}
let pendingSession: Promise<string> | undefined;
function localSession() {
  if (!pendingSession) {
    pendingSession = fetch("/api/connections/session", {
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
    })
      .then(async (response) => {
        if (!response.ok)
          throw Error("无法建立本机管理会话，请刷新页面后重试。");
        const session = await response.json();
        if (typeof session.token !== "string" || !session.token)
          throw Error("本机管理会话无效，请刷新页面。");
        return session.token as string;
      })
      .finally(() => {
        pendingSession = undefined;
      });
  }
  return pendingSession;
}
export async function api<T>(
  path: string,
  method = "GET",
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  const headers = new Headers();
  if (body !== undefined) headers.set("Content-Type", "application/json");
  if (method !== "GET") headers.set("X-NewsMaster-Token", await localSession());
  const response = await fetch("/api" + path, {
    method,
    signal,
    headers,
    credentials: "same-origin",
    redirect: "error",
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await response.json().catch(() => null);
  if (!response.ok)
    throw Error(
      data?.detail
        ? fmtError(data.detail)
        : "请求失败（HTTP " + response.status + "）",
    );
  return data as T;
}
export function useData<T>(
  path: string | null,
  version: string | number = 0,
  refreshDelay?: (data?: T) => number,
) {
  const [revision, reload] = useState(0),
    [state, setState] = useState<{
      key: string | null;
      data?: T;
      error?: string;
    }>({ key: null });
  const refresh = useCallback(() => reload((i) => i + 1), []);
  useEffect(() => {
    if (!path) return;
    const url = path;
    const ac = new AbortController();
    let timer: number | undefined;
    let loading = false;
    setState((s) =>
      s.key === path ? { key: path, data: s.data } : { key: path },
    );
    async function read() {
      if (loading || ac.signal.aborted) return;
      loading = true;
      let data: T | undefined;
      try {
        data = await api<T>(url, "GET", undefined, ac.signal);
        if (!ac.signal.aborted) setState({ key: url, data });
      } catch (error) {
        if (!ac.signal.aborted)
          setState((s) => ({
            key: url,
            data: refreshDelay && s.key === url ? s.data : undefined,
            error: error instanceof Error ? error.message : String(error),
          }));
      } finally {
        loading = false;
        if (!ac.signal.aborted && refreshDelay && !document.hidden) {
          const delay = refreshDelay(data);
          if (delay > 0) timer = window.setTimeout(read, delay);
        }
      }
    }
    function visibilityChanged() {
      window.clearTimeout(timer);
      if (!document.hidden) void read();
    }
    void read();
    if (refreshDelay)
      document.addEventListener("visibilitychange", visibilityChanged);
    return () => {
      ac.abort();
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", visibilityChanged);
    };
  }, [path, revision, version, refreshDelay]);
  return {
    data: state.key === path ? state.data : undefined,
    error: state.key === path ? state.error : undefined,
    refresh,
  };
}
export function useCommand() {
  const [busy, setBusy] = useState(false),
    [message, setMessage] = useState(""),
    [failed, setFailed] = useState(false);
  const lock = useRef(false);
  async function run(work: () => Promise<unknown>, success = "已保存") {
    if (lock.current) return false;
    lock.current = true;
    setBusy(true);
    setMessage("");
    try {
      await work();
      setFailed(false);
      setMessage(success);
      return true;
    } catch (e) {
      setFailed(true);
      setMessage(e instanceof Error ? e.message : "请求失败");
      return false;
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  return {
    busy,
    run,
    message,
    feedback: message ? (
      <p
        role={failed ? "alert" : "status"}
        className={"notice " + (failed ? "bad" : "ok")}
      >
        {message}
      </p>
    ) : null,
  };
}
function listen(f: () => void) {
  window.addEventListener("hashchange", f);
  return () => window.removeEventListener("hashchange", f);
}
export function useRoute() {
  const hash = useSyncExternalStore(
    listen,
    () => location.hash.slice(1) || "/",
  );
  const [p, s] = hash.split("?");
  return {
    path: p.startsWith("/") ? p : "/",
    params: new URLSearchParams(s),
    hash,
  };
}
export function address(
  path: string,
  opts: Record<string, string | number | boolean | undefined | null> = {},
) {
  const p = new URLSearchParams();
  Object.entries(opts).forEach(([k, v]) => {
    if (v != null && String(v) !== "") p.set(k, String(v));
  });
  return path + (p.size ? "?" + p : "");
}
export const go = (to: string) => {
  location.hash = to;
};
export function State({
  error,
  retry,
  loading,
  title,
  children,
}: {
  error?: string;
  retry?: () => void;
  loading?: boolean;
  title?: string;
  children?: ReactNode;
}) {
  return (
    <section className="state" aria-live="polite">
      {error ? (
        <CircleAlert />
      ) : loading ? (
        <LoaderCircle className="spin" />
      ) : (
        <Inbox />
      )}
      <strong>
        {error ? "暂时无法读取" : loading ? "正在读取…" : title || "暂无记录"}
      </strong>
      {error && <p>{error}</p>}
      {children && <div>{children}</div>}
      {error && retry && (
        <button onClick={retry}>
          <RefreshCw size={14} />
          重试
        </button>
      )}
    </section>
  );
}
export function Section({
  title,
  href,
  action,
  children,
}: {
  title: string;
  href?: string;
  action?: string;
  children?: ReactNode;
}) {
  return (
    <section className="section">
      <div className="section-heading">
        <h2>{title}</h2>
        {href && (
          <a className="text-link" href={"#" + href}>
            {action || "查看全部"}
            <ArrowRight size={14} />
          </a>
        )}
      </div>
      {children}
    </section>
  );
}
export function Heading({
  title,
  desc,
  children,
  titleInNavigation = false,
}: {
  title: string;
  desc?: string;
  children?: ReactNode;
  titleInNavigation?: boolean;
}) {
  return (
    <div className={titleInNavigation ? "channel-head" : "page-head"}>
      <div>
        <h1 className={titleInNavigation ? "visually-hidden" : undefined}>
          {title}
        </h1>
        {desc && <p>{desc}</p>}
      </div>
      {children && <div className="actions">{children}</div>}
    </div>
  );
}
export function Pager({
  page,
  total,
  size,
  change,
}: {
  page: number;
  total: number;
  size: number;
  change: (n: number) => void;
}) {
  const max = Math.max(1, Math.ceil(total / size));
  return total > size ? (
    <div className="pager">
      <span>
        {total} 条事件 · 第 {page} / {max} 页
      </span>
      <button
        aria-label="上一页"
        disabled={page <= 1}
        onClick={() => change(page - 1)}
      >
        <ChevronLeft size={16} />
      </button>
      <button
        aria-label="下一页"
        disabled={page >= max}
        onClick={() => change(page + 1)}
      >
        <ChevronRight size={16} />
      </button>
    </div>
  ) : null;
}
const beijingDateFormat = new Intl.DateTimeFormat("sv-SE", {
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  timeZone: "Asia/Shanghai",
});
export function beijingDate(value: number | string) {
  const date = new Date(value);
  return Number.isFinite(date.valueOf()) ? beijingDateFormat.format(date) : "";
}
export function publication(v?: string, precision?: string, full = false) {
  if (precision === "day" && v) {
    const day = beijingDate(v);
    return day ? day + "（日期）" : "—";
  }
  return stamp(v, full ? "full" : "short");
}
export function Meta({ e }: { e: EventRow }) {
  return (
    <div className="meta">
      <span className="channel">{e.channel}</span>
      <span>{e.source_name || "来源待整理"}</span>
      <time>
        {e.published_at
          ? publication(e.published_at, e.published_precision)
          : stamp(e.updated_at) + " 收录"}
      </time>
    </div>
  );
}
export function storyExcerpt(event: EventRow) {
  if (event.summary_zh || !event.summary) return event.summary_zh || "";
  if (
    !/^https:\/\/github\.com\/[^/]+\/[^/]+\/releases\//i.test(
      event.origin_url || "",
    )
  )
    return event.summary;
  return event.summary
    .replace(
      /^#{1,6}\s+(?:what['’]s (?:new|changed)|changelog|release notes)\s*[-*:]?\s*/i,
      "",
    )
    .replace(/\[([^\]]+)\]\(https?:\/\/[^)]+\)/g, "$1")
    .replace(/`([^`]+)`/g, "$1");
}
export function EventList({ items }: { items: EventRow[] }) {
  return (
    <div className="event-list">
      {items.map((e) => (
        <article key={e.id}>
          <div>
            <div className="story-byline">
              <Meta e={e} />
              <span className="story-confidence">
                {e.confidence}
                {e.evidence_type && e.evidence_type !== e.confidence
                  ? " · " + e.evidence_type
                  : ""}
                {e.independent_count != null && e.independent_count > 1
                  ? " · " + e.independent_count + " 个独立来源"
                  : ""}
              </span>
            </div>
            <a className="list-title" href={"#/event/" + e.id}>
              {e.title_zh || e.title}
            </a>
            {(e.summary_zh || e.summary) && (
              <p className="clamp2">{storyExcerpt(e)}</p>
            )}
          </div>
        </article>
      ))}
    </div>
  );
}
export function Tabs({
  items,
  value,
  onChange,
  label,
}: {
  items: [string, string][];
  value: string;
  onChange: (v: string) => void;
  label: string;
}) {
  return (
    <div className="tabs" role="group" aria-label={label}>
      {items.map(([id, t]) => (
        <button
          type="button"
          key={id}
          aria-pressed={id === value}
          className={id === value ? "active" : ""}
          onClick={() => onChange(id)}
        >
          {t}
        </button>
      ))}
    </div>
  );
}
export const splitList = (s: string) =>
  s
    .split(/[,，、\n]/)
    .map((t) => t.trim())
    .filter(Boolean);
