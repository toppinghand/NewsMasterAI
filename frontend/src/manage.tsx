import { useState, type FormEvent } from "react";
import {
  ArrowDownToLine,
  ArrowUpRight,
  Database,
  Edit3,
  Pause,
  Play,
  Plus,
  RefreshCw,
  Save,
  Trash2,
} from "lucide-react";
import {
  address,
  api,
  cnChannels,
  go,
  publication,
  Heading,
  kinds,
  maxNetworkConcurrency,
  safeUrl,
  Section,
  splitList,
  stamp,
  State,
  useCommand,
  useData,
  type Items,
  type Rule,
  type Source,
} from "./shared";
import { Models } from "./paid";
import { ConnectionPanel } from "./connections";
import { SourceQuality, Observations } from "./editorial";
import {
  describeFeedError,
  SourceCheckResult,
  SourceHealthSummary,
  type SourceCheck,
  type SourceHealth,
} from "./sourceHealth";

const values = (f: HTMLFormElement) => new FormData(f);
const str = (v: FormData, k: string) => String(v.get(k) ?? "");
const number = (v: FormData, k: string) => Number(str(v, k));
type Mutate = (work: () => Promise<unknown>, msg?: string) => Promise<boolean>;

function RuleForm({
  item,
  keyword,
  sources,
  submit,
  close,
  busy,
}: {
  item?: Rule;
  keyword?: string;
  sources: Source[];
  submit: (f: Omit<Rule, "id">) => void;
  close: () => void;
  busy: boolean;
}) {
  return (
    <form
      className="editor"
      onSubmit={(e) => {
        e.preventDefault();
        const f = values(e.currentTarget);
        submit({
          name: str(f, "name").trim(),
          keywords: splitList(str(f, "keywords")),
          sources: f.getAll("source").map(Number),
          interval_minutes: number(f, "interval"),
          min_score: number(f, "score"),
          enabled: f.has("enabled"),
          notify: f.has("notify"),
        });
      }}
    >
      <h3>{item ? "编辑追踪规则" : "新建追踪规则"}</h3>
      <div className="form-grid">
        <label>
          名称
          <input
            name="name"
            defaultValue={item?.name ?? keyword}
            required
            maxLength={80}
          />
        </label>
        <label>
          关键词组合
          <input
            name="keywords"
            defaultValue={item?.keywords.join("，") ?? keyword}
            required
            placeholder="例如 OpenAI+模型，ChatGPT+额度"
          />
        </label>
        <label>
          检查间隔（分钟）
          <input
            type="number"
            name="interval"
            min="1"
            max="10080"
            defaultValue={item?.interval_minutes || 15}
            required
          />
        </label>
        <label>
          最低重要性
          <input
            type="number"
            min="0"
            max="100"
            name="score"
            defaultValue={item?.min_score ?? 0}
            required
          />
        </label>
      </div>
      <p className="hint">
        逗号分隔不同组合，组合内以 + 连接必须同时出现的关键词。
      </p>
      <fieldset>
        <legend>来源范围 · 留空表示全部来源</legend>
        <div className="checks">
          {sources.map((s) => (
            <label key={s.id}>
              <input
                type="checkbox"
                name="source"
                value={s.id}
                defaultChecked={item?.sources.includes(s.id)}
              />
              {s.name}
            </label>
          ))}
        </div>
      </fieldset>
      <div className="checks">
        <label>
          <input
            type="checkbox"
            name="enabled"
            defaultChecked={item?.enabled ?? true}
          />
          启用规则
        </label>
        <label>
          <input
            type="checkbox"
            name="notify"
            defaultChecked={item?.notify ?? false}
          />
          有重要进展时推送
        </label>
      </div>
      <div className="actions">
        <button className="primary" disabled={busy}>
          保存规则
        </button>
        <button type="button" onClick={close}>
          取消
        </button>
      </div>
    </form>
  );
}
interface MatchedVersion {
  id: number;
  matched_revision: number;
  matched_at: string;
  title: string;
  summary: string;
  source_name: string;
  published_at?: string;
  published_precision?: string;
  origin_url?: string;
}
function MatchList({ items }: { items: MatchedVersion[] }) {
  return (
    <div className="event-list">
      {items.map((m) => (
        <article key={m.id + "-" + m.matched_revision}>
          <div>
            <div className="meta">
              <span className="channel">进展版本 {m.matched_revision}</span>
              <span>匹配于 {stamp(m.matched_at, "full")}</span>
            </div>
            <a
              className="list-title"
              href={"#/event/" + m.id + "?tab=timeline"}
            >
              {m.title}
            </a>
            {m.summary && <p className="clamp2">{m.summary}</p>}
            <div className="meta">
              {safeUrl(m.origin_url) ? (
                <a
                  href={safeUrl(m.origin_url)}
                  target="_blank"
                  rel="noreferrer"
                >
                  {m.source_name} ↗
                </a>
              ) : (
                <span>{m.source_name}</span>
              )}
              {m.published_at && (
                <time>
                  发布于{" "}
                  {publication(m.published_at, m.published_precision, true)}
                </time>
              )}
            </div>
          </div>
        </article>
      ))}
    </div>
  );
}
const refreshMinute = () => 60_000;

function RuleSchedule({ rule }: { rule: Rule }) {
  const last = Date.parse(rule.last_checked || "");
  const next = Number.isFinite(last)
    ? last + rule.interval_minutes * 60_000
    : null;
  return (
    <dl className="inline-kv">
      <div>
        <dt>最近检查（北京时间）</dt>
        <dd>
          {rule.last_checked ? stamp(rule.last_checked, "full") : "尚未检查"}
        </dd>
      </div>
      <div>
        <dt>预计下次检查（北京时间）</dt>
        <dd>
          {!rule.enabled
            ? "已暂停"
            : next === null
              ? "等待首次检查"
              : stamp(new Date(next).toISOString(), "full") +
                (next <= Date.now() ? " · 等待调度" : "")}
        </dd>
      </div>
    </dl>
  );
}

export function Tracking({
  keyword,
  ruleId,
}: {
  keyword: string;
  ruleId: string | null;
}) {
  const rules = useData<Items<Rule>>(
      "/tracking",
      0,
      ruleId === null ? undefined : refreshMinute,
    ),
    sources = useData<Items<Source>>("/sources"),
    cmd = useCommand(),
    [draftKeyword, setDraftKeyword] = useState(keyword),
    [edit, setEdit] = useState<number | null>(keyword ? 0 : null),
    [del, setDel] = useState<number | null>(null);
  const items = rules.data?.items || [];
  const chosen = items.find((r) => String(r.id) === ruleId);
  const records = useData<Items<MatchedVersion>>(
    chosen ? "/tracking/" + chosen.id + "/events" : null,
    chosen?.last_checked || "",
  );
  async function save(rule: Omit<Rule, "id">) {
    await cmd.run(async () => {
      const saved = await api<{ id: number }>(
        edit ? "/tracking/" + edit : "/tracking",
        edit ? "PATCH" : "POST",
        rule,
      );
      setEdit(null);
      rules.refresh();
      if (chosen && !edit) go(address("/tracking", { rule: saved.id }));
      else records.refresh();
    }, "追踪规则已保存");
  }
  return (
    <>
      <Heading
        titleInNavigation
        title="自定义追踪"
        desc="按关键词、来源和重要性跟进关心的话题。"
      >
        <button
          className="primary"
          onClick={() => {
            setDraftKeyword("");
            setEdit(0);
          }}
        >
          <Plus size={15} />
          新建规则
        </button>
      </Heading>
      {cmd.feedback}
      {edit !== null &&
        (sources.error ? (
          <State error={sources.error} retry={sources.refresh} />
        ) : !sources.data ? (
          <State loading />
        ) : (
          <RuleForm
            key={edit + ":" + draftKeyword}
            item={items.find((r) => r.id === edit)}
            keyword={edit === 0 ? draftKeyword : undefined}
            sources={sources.data.items}
            busy={cmd.busy}
            close={() => setEdit(null)}
            submit={save}
          />
        ))}
      {rules.error && rules.data && (
        <p className="notice bad" role="status">
          追踪状态刷新失败，以下为上次读取的结果。{rules.error}
        </p>
      )}
      {rules.error && !rules.data ? (
        <State error={rules.error} retry={rules.refresh} />
      ) : !rules.data ? (
        <State loading />
      ) : ruleId !== null && !chosen ? (
        <State title="未找到这条追踪规则">
          <a className="text-link" href="#/tracking">
            查看全部追踪规则
          </a>
        </State>
      ) : items.length ? (
        <div className="rule-list">
          {(chosen ? [chosen] : items).map((r) => (
            <article key={r.id}>
              <div className="meta">
                {r.enabled ? "追踪中" : "已暂停"} · 每 {r.interval_minutes} 分钟
                · 阈值 {r.min_score}
              </div>
              <h3>
                {chosen ? (
                  r.name
                ) : (
                  <a href={"#" + address("/tracking", { rule: r.id })}>
                    {r.name}
                  </a>
                )}
              </h3>
              <p>{r.keywords.join(" / ")}</p>
              <div className="actions">
                <button
                  aria-expanded={!!chosen}
                  onClick={() =>
                    go(
                      chosen
                        ? "/tracking"
                        : address("/tracking", { rule: r.id }),
                    )
                  }
                >
                  {chosen ? "返回全部规则" : "查看进展"}
                </button>
                <button onClick={() => setEdit(r.id)}>
                  <Edit3 size={14} />
                  编辑
                </button>
                <button
                  disabled={cmd.busy}
                  onClick={() =>
                    cmd.run(
                      async () => {
                        await api("/tracking/" + r.id, "PATCH", {
                          enabled: !r.enabled,
                        });
                        rules.refresh();
                      },
                      r.enabled ? "规则已暂停" : "规则已启用",
                    )
                  }
                >
                  {r.enabled ? <Pause size={14} /> : <Play size={14} />}{" "}
                  {r.enabled ? "暂停" : "启用"}
                </button>
                <button
                  aria-label={"删除规则 " + r.name}
                  onClick={() => setDel(r.id)}
                >
                  <Trash2 size={14} />
                </button>
              </div>
              {del === r.id && (
                <div className="confirm">
                  <strong>删除「{r.name}」及其匹配记录？</strong>
                  <button onClick={() => setDel(null)}>取消</button>
                  <button
                    className="danger"
                    disabled={cmd.busy}
                    onClick={() =>
                      cmd.run(async () => {
                        await api("/tracking/" + r.id, "DELETE");
                        setDel(null);
                        if (chosen) go("/tracking");
                        rules.refresh();
                      }, "已删除规则")
                    }
                  >
                    确认删除
                  </button>
                </div>
              )}
              {chosen && (
                <Section title="匹配事件">
                  <RuleSchedule rule={r} />
                  {records.error ? (
                    <State error={records.error} retry={records.refresh} />
                  ) : !records.data ? (
                    <State loading />
                  ) : records.data.items.length ? (
                    <MatchList items={records.data.items} />
                  ) : (
                    <State
                      title={
                        r.last_checked ? "暂无匹配进展" : "尚未完成首次检查"
                      }
                    >
                      {r.last_checked
                        ? "已检查的新闻标题和摘要中，没有符合这条规则的进展。"
                        : "首次检查会匹配近 30 天内更新或收录的新闻标题和摘要。"}
                      {!r.enabled && "规则已暂停。"}
                    </State>
                  )}
                </Section>
              )}
            </article>
          ))}
        </div>
      ) : (
        <State title="尚未创建追踪规则">
          点击「新建规则」，添加想持续跟进的公司、技术或事件。
        </State>
      )}
    </>
  );
}
function SourceRow({
  s,
  check,
  healthUnavailable,
  run,
  busy,
  reload,
}: {
  s: Source;
  check?: SourceCheck;
  healthUnavailable: boolean;
  run: Mutate;
  busy: boolean;
  reload: () => void;
}) {
  const [interval, setInterval] = useState(String(s.interval_minutes));
  async function collect() {
    await run(async () => {
      const r = await api<{ status: string; error?: string; added?: number }>(
        "/sources/" + s.id + "/collect",
        "POST",
      );
      reload();
      if (["paused", "busy", "backoff"].includes(r.status))
        throw Error(
          (
            {
              paused: "该来源已暂停",
              busy: "采集任务正在执行",
              backoff: "来源处于退避窗口，请等待下次采集",
            } as Record<string, string>
          )[r.status],
        );
      if (["error", "failed"].includes(r.status))
        throw Error(r.error || "采集失败，请查看来源状态");
    }, "采集已处理，请查看最近结果");
  }
  return (
    <tr>
      <td>
        <b>{s.name}</b>
        <small>
          {s.channel} · {kinds[s.kind] || s.kind}
        </small>
        {safeUrl(s.url) && (
          <a
            className="text-link"
            href={safeUrl(s.url)}
            target="_blank"
            rel="noreferrer"
          >
            订阅地址
            <ArrowUpRight size={12} />
          </a>
        )}
      </td>
      <td>
        <SourceCheckResult
          enabled={s.enabled}
          check={check}
          unavailable={healthUnavailable}
        />
      </td>
      <td>
        {s.last_error ? (
          <>
            <span className="signal warn">上次采集异常</span>
            <small>
              {!s.enabled ||
              (check?.state === "failed" && check.reason.endsWith(s.last_error))
                ? s.last_error
                : describeFeedError(s.last_error)}
            </small>
          </>
        ) : (
          <span className={"signal " + (s.last_success ? "good" : "")}>
            {s.last_success ? "已连通" : "尚无采集记录"}
          </span>
        )}
        {s.last_success && <small>最近连通 {stamp(s.last_success)}</small>}
        {s.last_success && s.last_count != null && (
          <small>最近采集返回 {s.last_count} 条</small>
        )}
      </td>
      <td>
        <form
          className="inline"
          onSubmit={(e) => {
            e.preventDefault();
            run(async () => {
              await api("/sources/" + s.id, "PATCH", {
                interval_minutes: Number(interval),
              });
              reload();
            }, "采集频率已更新");
          }}
        >
          <input
            value={interval}
            onChange={(v) => setInterval(v.target.value)}
            type="number"
            min="5"
            max="10080"
            required
            aria-label={s.name + "采集间隔（分钟）"}
          />
          <button
            aria-label={"保存 " + s.name + " 采集间隔"}
            disabled={busy || interval === String(s.interval_minutes)}
          >
            <Save size={14} />
          </button>
        </form>
        {s.enabled && s.next_fetch && (
          <small>下次采集 {stamp(s.next_fetch)}</small>
        )}
      </td>
      <td>
        <div className="actions">
          <button
            disabled={busy}
            onClick={() =>
              run(
                async () => {
                  await api("/sources/" + s.id, "PATCH", {
                    enabled: !s.enabled,
                  });
                  reload();
                },
                s.enabled ? "已暂停来源" : "已启用来源",
              )
            }
          >
            {s.enabled ? "暂停" : "启用"}
          </button>
          <button disabled={busy || !s.enabled} onClick={collect}>
            采集
          </button>
        </div>
      </td>
    </tr>
  );
}
export function Sources() {
  const list = useData<Items<Source>>("/sources", 0, refreshMinute),
    health = useData<SourceHealth>("/sources/health", 0, refreshMinute),
    cmd = useCommand(),
    [open, setOpen] = useState(false),
    [filter, setFilter] = useState("");
  const checks = new Map(health.data?.items.map((item) => [item.id, item]));
  function refresh() {
    list.refresh();
    health.refresh();
  }
  async function add(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = values(e.currentTarget);
    if (
      await cmd.run(
        () =>
          api("/sources", "POST", {
            name: str(f, "name"),
            url: str(f, "url"),
            channel: str(f, "channel"),
            kind: str(f, "kind"),
            interval_minutes: number(f, "interval"),
          }),
        "已添加新闻源",
      )
    ) {
      setOpen(false);
      refresh();
    }
  }
  const shown = list.data?.items.filter((s) =>
    (s.name + " " + s.channel).toLowerCase().includes(filter.toLowerCase()),
  );
  return (
    <>
      <Heading
        title="新闻源管理"
        desc="查看公开订阅源的定时自检结果，调整各来源的采集频率。"
      >
        <button className="primary" onClick={() => setOpen(!open)}>
          <Plus size={15} />
          添加新闻源
        </button>
      </Heading>
      <Section title="定时自检">
        {health.error && (
          <p className="notice bad" role="status">
            自检状态读取失败。{health.error}
            {health.data && " · 以下为上次读取的结果。"}
          </p>
        )}
        {health.data ? (
          <SourceHealthSummary report={health.data} />
        ) : !health.error ? (
          <State loading />
        ) : null}
      </Section>
      <SourceQuality />
      {cmd.feedback}
      {open && (
        <form className="editor" onSubmit={add}>
          <h3>添加公开 RSS / Atom 来源</h3>
          <div className="form-grid">
            <label>
              名称
              <input required name="name" maxLength={80} />
            </label>
            <label>
              订阅地址
              <input required name="url" type="url" placeholder="https://" />
            </label>
            <label>
              频道
              <select name="channel">
                {cnChannels.map((t) => (
                  <option key={t}>{t}</option>
                ))}
              </select>
            </label>
            <label>
              来源类型
              <select name="kind" defaultValue="media">
                {Object.entries(kinds).map(([v, t]) => (
                  <option key={v} value={v}>
                    {t}
                  </option>
                ))}
              </select>
            </label>
            <label>
              采集间隔（分钟）
              <input
                required
                type="number"
                name="interval"
                min="5"
                max="10080"
                defaultValue={15}
              />
            </label>
          </div>
          <div className="actions">
            <button className="primary" disabled={cmd.busy}>
              保存新闻源
            </button>
            <button type="button" onClick={() => setOpen(false)}>
              取消
            </button>
          </div>
        </form>
      )}
      <div className="filters">
        <input
          aria-label="筛选新闻源"
          placeholder="按名称或频道筛选"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        />
        <button disabled={cmd.busy} onClick={refresh}>
          <RefreshCw size={14} />
          刷新状态
        </button>
      </div>
      {list.error && list.data && (
        <p className="notice bad" role="status">
          来源列表刷新失败，以下为上次读取的采集设置。{list.error}
        </p>
      )}
      {list.error && !list.data ? (
        <State error={list.error} retry={refresh} />
      ) : !shown ? (
        <State loading />
      ) : !shown.length ? (
        <State title={filter ? "没有匹配的来源" : "尚未添加新闻源"} />
      ) : (
        <div className="table-scroll">
          <table aria-label="来源状态与采集设置">
            <thead>
              <tr>
                <th>来源与频道</th>
                <th>自检结果</th>
                <th>采集状态</th>
                <th>间隔（分钟）</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((s) => (
                <SourceRow
                  key={s.id + "-" + s.interval_minutes}
                  s={s}
                  check={checks.get(s.id)}
                  healthUnavailable={!!health.error}
                  busy={cmd.busy}
                  run={cmd.run}
                  reload={refresh}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
export interface Preferences {
  channel_weights: Record<string, number>;
  blocked_topics: string[];
  disk_budget_gb: number;
  network_workers: number;
  backup_keep_days: number;
}
export function PreferencesForm({
  p,
  refresh,
}: {
  p: Preferences;
  refresh: () => void;
}) {
  const cmd = useCommand();
  const [advanced, setAdvanced] = useState(false),
    [weights, setWeights] = useState(p.channel_weights);
  return (
    <form
      className="editor"
      onSubmit={(e) => {
        e.preventDefault();
        const f = values(e.currentTarget),
          channel_weights = { ...weights };
        cmd.run(async () => {
          await api("/settings", "PATCH", {
            channel_weights,
            blocked_topics: splitList(str(f, "blocked")),
            disk_budget_gb: number(f, "disk"),
            network_workers: number(f, "workers"),
            backup_keep_days: number(f, "days"),
          });
          refresh();
        });
      }}
    >
      <h3>阅读与存储偏好</h3>
      <div className="form-grid">
        <label>
          屏蔽主题
          <input
            name="blocked"
            defaultValue={p.blocked_topics.join("，")}
            placeholder="多个主题用逗号隔开"
          />
        </label>
        <label>
          数据库容量预算（GB）
          <input
            required
            type="number"
            name="disk"
            min=".05"
            max="500"
            step=".01"
            defaultValue={p.disk_budget_gb}
          />
        </label>
        <label>
          后台并发数（1～{maxNetworkConcurrency}）
          <input
            required
            type="number"
            name="workers"
            min="1"
            max={maxNetworkConcurrency}
            defaultValue={p.network_workers}
          />
        </label>
        <label>
          自动备份保留天数
          <input
            required
            type="number"
            name="days"
            min="2"
            max="180"
            defaultValue={p.backup_keep_days}
          />
        </label>
      </div>
      <fieldset>
        <legend>频道权重</legend>
        <p className="hint">
          重点关注提高排序分；降低优先级仍可阅读。仅归档从普通推荐流移除，搜索与指定频道仍可找到，重大公共新闻保留。
        </p>
        <label className="consent-line">
          <input
            type="checkbox"
            checked={advanced}
            onChange={(e) => setAdvanced(e.target.checked)}
          />
          高级数字权重
        </label>
        <div className="form-grid weights">
          {cnChannels.map((c) => (
            <label key={c}>
              {c}
              {advanced ? (
                <input
                  type="number"
                  name={c}
                  min="0"
                  max="2"
                  step="any"
                  value={weights[c] ?? 1}
                  onChange={(e) =>
                    setWeights({ ...weights, [c]: Number(e.target.value) })
                  }
                  required
                />
              ) : (
                <select
                  value={weights[c] ?? 1}
                  onChange={(e) =>
                    setWeights({ ...weights, [c]: Number(e.target.value) })
                  }
                >
                  {![0, 0.5, 1, 1.5].includes(weights[c] ?? 1) && (
                    <option value={weights[c]}>自定义 · {weights[c]}</option>
                  )}
                  <option value={1.5}>重点关注</option>
                  <option value={1}>正常关注</option>
                  <option value={0.5}>降低优先级</option>
                  <option value={0}>仅归档</option>
                </select>
              )}
            </label>
          ))}
        </div>
      </fieldset>
      <button disabled={cmd.busy} className="primary">
        保存偏好
      </button>
      {cmd.feedback}
    </form>
  );
}
export function Settings() {
  const p = useData<Preferences>("/settings");
  const [version, setVersion] = useState(0);
  return (
    <>
      <Heading
        title="系统设置"
        desc="管理本地阅读偏好、存储预算与三级 AI 模型。"
      >
        <a className="button" href="#/onboarding">
          首次使用向导
        </a>
      </Heading>
      <ConnectionPanel
        service="openai"
        onChange={() => setVersion((v) => v + 1)}
      />
      <Models key={version} />
      {p.error ? (
        <State error={p.error} retry={p.refresh} />
      ) : p.data ? (
        <PreferencesForm p={p.data} refresh={p.refresh} />
      ) : (
        <State loading />
      )}
    </>
  );
}
type RecordData = Record<string, string | number | boolean | null>;
interface Ops {
  jobs: RecordData[];
  logs: (RecordData | string)[];
  backups: (RecordData | string)[];
  health: RecordData;
  queue: Record<string, number>;
}
const labels: Record<string, string> = {
  storage_state: "磁盘状态",
  queue_state: "队列状态",
  digest_cursor: "简报调度位置",
  bytes: "文件大小",
  db_bytes: "数据库大小",
  free_bytes: "磁盘可用空间",
  last_wake: "上次恢复调度",
  finished_at: "结束时间",
  status: "状态",
  created_at: "创建时间",
  updated_at: "更新时间",
  at: "时间",
  level: "级别",
  message: "消息",
  action: "操作",
  details: "详情",
  kind: "任务类型",
  id: "编号",
  error: "错误",
  attempts: "尝试次数",
  due_at: "到期时间",
  run_at: "执行时间",
  size: "大小",
  name: "名称",
  size_bytes: "字节数",
  queue_depth: "积压任务",
  database_mb: "数据库（MB）",
  db_mb: "数据库（MB）",
  disk_free_gb: "可用磁盘（GB）",
  last_tick: "最近调度",
  uptime_seconds: "已运行（秒）",
  scheduler: "调度器",
  time: "时间",
  available_at: "可执行时间",
  disk_budget_gb: "容量预算（GB）",
  path: "位置",
  modified_at: "修改时间",
  last_error: "错误",
  pending: "等待中",
  running: "执行中",
  done: "完成",
  failed: "失败",
};
function display(k: string, v: unknown) {
  if (v == null) return "—";
  if (
    ["bytes", "db_bytes", "free_bytes"].includes(k) &&
    Number.isFinite(Number(v))
  )
    return Number(v) > 1e9
      ? (Number(v) / 1073741824).toFixed(2) + " GB"
      : (Number(v) / 1048576).toFixed(2) + " MB";
  if (typeof v === "object") return JSON.stringify(v);
  if (typeof v === "boolean") return v ? "是" : "否";
  if (
    typeof v === "string" &&
    (k.endsWith("_at") || ["at", "time", "last_tick", "last_wake"].includes(k))
  ) {
    const formatted = stamp(v, "full");
    if (formatted !== "—") return formatted;
  }
  return String(v);
}
function rows(
  items: (RecordData | string)[] | undefined,
  action?: (r: RecordData) => React.ReactNode,
) {
  if (!items?.length) return <State title="暂无记录" />;
  return (
    <div className="records">
      {items.map((r, i) =>
        typeof r === "string" ? (
          <article key={i}>{r}</article>
        ) : (
          <article key={i}>
            <dl className="inline-kv">
              {Object.entries(r)
                .filter(([k, v]) => v != null && k !== "payload")
                .map(([k, v]) => (
                  <div key={k}>
                    <dt>{labels[k] || k}</dt>
                    <dd>{display(k, v)}</dd>
                  </div>
                ))}
            </dl>
            {action?.(r)}
          </article>
        ),
      )}
    </div>
  );
}
function Retention({ refresh }: { refresh: () => void }) {
  const [days, setDays] = useState("365"),
    [plan, setPlan] = useState<{ days: number; eligible: number } | null>(null),
    [removed, setRemoved] = useState<number | null>(null),
    cmd = useCommand();
  return (
    <details className="panel">
      <summary>清理历史归档</summary>
      <form
        className="form-content"
        onSubmit={(e) => {
          e.preventDefault();
          cmd.run(async () => {
            setRemoved(null);
            setPlan(await api("/ops/retention?days=" + Number(days)));
          }, "预览已更新");
        }}
      >
        <p>保留收藏、阅读反馈、追踪、简报、分析及费用依据涉及的事件。</p>
        <label>
          保留天数{" "}
          <input
            type="number"
            value={days}
            onChange={(e) => {
              setPlan(null);
              setDays(e.target.value);
            }}
            min="30"
            max="3650"
            required
          />
        </label>{" "}
        <button disabled={cmd.busy}>预览可清理数量</button>
        {plan && (
          <div className="confirm">
            <strong>{plan.eligible} 个事件符合清理条件</strong>
            {plan.eligible > 0 && (
              <button
                className="danger"
                type="button"
                disabled={cmd.busy}
                onClick={() =>
                  cmd.run(async () => {
                    const r = await api<{ removed: number }>(
                      "/ops/retention",
                      "POST",
                      { days: plan.days, confirm: true },
                    );
                    setRemoved(r.removed);
                    setPlan(null);
                    refresh();
                  }, "清理完成")
                }
              >
                确认永久清理
              </button>
            )}
          </div>
        )}
        {cmd.feedback}
        {removed !== null && <p>已清理 {removed} 个事件。</p>}
      </form>
    </details>
  );
}
export function Operations({ job }: { job: string }) {
  const ops = useData<Ops>(address("/ops", { job_id: job })),
    cmd = useCommand(),
    [pane, setPane] = useState("jobs");
  async function act(path: string, msg: string) {
    await cmd.run(async () => {
      await api("/ops/" + path, "POST");
      ops.refresh();
    }, msg);
  }
  return (
    <>
      <Heading
        title="系统运维"
        desc="查看调度、存储与任务状态，维护本机数据库。"
      >
        <button onClick={ops.refresh}>
          <RefreshCw size={14} />
          刷新
        </button>
        <button
          className="primary"
          disabled={cmd.busy}
          onClick={() => act("backup", "一致性备份已完成")}
        >
          <ArrowDownToLine size={15} />
          立即备份
        </button>
      </Heading>
      {cmd.feedback}
      {ops.error ? (
        <State error={ops.error} retry={ops.refresh} />
      ) : !ops.data ? (
        <State loading />
      ) : (
        <>
          <Section title="运行状态">
            <dl className="health">
              {Object.entries(ops.data.health || {}).map(([k, v]) => (
                <div key={k}>
                  <dt>{labels[k] || k}</dt>
                  <dd>{display(k, v)}</dd>
                </div>
              ))}
            </dl>
            <p className="hint">
              队列内等待 {ops.data.queue?.pending || 0} 项，执行{" "}
              {ops.data.queue?.running || 0} 项，失败{" "}
              {ops.data.queue?.failed || 0} 项。
            </p>
          </Section>
          <Observations />
          <div className="action-row">
            <div className="tabs" role="group" aria-label="运维记录">
              {Object.entries({
                jobs: "任务队列",
                logs: "操作日志",
                backups: "数据备份",
              }).map(([k, t]) => (
                <button
                  key={k}
                  className={pane === k ? "active" : ""}
                  aria-pressed={pane === k}
                  onClick={() => setPane(k)}
                >
                  {t}
                </button>
              ))}
            </div>
            <button
              disabled={cmd.busy}
              onClick={() => act("optimize", "数据库索引已优化")}
            >
              <Database size={14} />
              优化索引
            </button>
          </div>
          {pane === "jobs" && (
            <form
              className="filters"
              onSubmit={(e) => {
                e.preventDefault();
                const id = str(values(e.currentTarget), "job").trim();
                go(address("/ops", { job: id }));
              }}
            >
              <label>
                任务编号
                <input
                  name="job"
                  inputMode="numeric"
                  pattern="[1-9][0-9]{0,14}"
                  maxLength={15}
                  defaultValue={job}
                  placeholder="输入通知中的编号"
                  required
                />
              </label>
              <button>查找任务</button>
              {job && <a href="#/ops">返回全部任务</a>}
            </form>
          )}
          {pane === "jobs" && job && !ops.data.jobs.length ? (
            <State title={`未找到任务 ${job}`} />
          ) : pane === "jobs" ? (
            rows(ops.data.jobs, (r) =>
              r.status === "failed" ? (
                <button
                  disabled={cmd.busy}
                  onClick={() => act("retry/" + r.id, "任务已加入重试队列")}
                >
                  重试任务
                </button>
              ) : null,
            )
          ) : (
            rows(pane === "logs" ? ops.data.logs : ops.data.backups)
          )}
          <Retention refresh={ops.refresh} />
        </>
      )}
    </>
  );
}
