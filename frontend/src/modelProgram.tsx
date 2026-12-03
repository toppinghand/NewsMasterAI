import { useState } from "react";
import {
  api,
  money,
  safeUrl,
  Section,
  State,
  useCommand,
  useData,
} from "./shared";
import type { ModelConfig, Tier } from "./paid";

type Mode = "economy" | "balanced" | "quality";
const modes: Record<Mode, string> = {
  economy: "节省模式",
  balanced: "均衡模式",
  quality: "高质量模式",
};
interface Recommendations {
  mode: Mode;
  tiers: Tier[];
  notes: string[];
  catalog_version: string;
  price_url: string;
  available: boolean;
  capabilities: Record<
    string,
    {
      context_window: number;
      max_output_tokens: number;
      reasoning: string[];
      structured_outputs: boolean;
      responses: boolean;
      url: string;
      service_tier?: string;
      reasoning_billing?: string;
      tool_cost_usd?: number;
    }
  >;
}
export function RecommendationsPanel({
  refresh,
  version = 0,
}: {
  refresh: () => void;
  version?: number;
}) {
  const [mode, setMode] = useState<Mode>("balanced"),
    cmd = useCommand();
  const state = useData<Recommendations>(
    "/models/recommendations?mode=" + mode,
    version,
  );
  const d = state.data;
  return (
    <Section title="三级模型推荐">
      <div className="mode-strip" role="group" aria-label="分析方案">
        {(Object.entries(modes) as [Mode, string][]).map(([key, label]) => (
          <button
            key={key}
            aria-pressed={mode === key}
            onClick={() => setMode(key)}
          >
            {label}
          </button>
        ))}
      </div>
      {state.error ? (
        <State error={state.error} retry={state.refresh} />
      ) : !d ? (
        <State loading />
      ) : (
        <>
          {d.tiers.length > 0 && (
            <div className="tier-deck">
              {d.tiers.map((t) => (
                <div key={t.tier}>
                  <small>
                    {
                      [
                        "",
                        "一级 · 翻译与筛选",
                        "二级 · 对比与背景",
                        "三级 · 深度分析",
                      ][t.tier]
                    }
                  </small>
                  <h3>{t.model || "待核实"}</h3>
                  <p>
                    {t.input_price > 0 && t.output_price > 0
                      ? "每百万 Token · 输入 " +
                        money(t.input_price, true) +
                        " / 输出 " +
                        money(t.output_price, true)
                      : "价格待核实"}
                  </p>
                  <small>
                    缓存输入{" "}
                    {t.cached_price > 0
                      ? money(t.cached_price, true)
                      : "待核实"}{" "}
                    ·{" "}
                    {t.tier === 1
                      ? "方案建议的按次任务上限"
                      : "方案建议每日调用上限"}{" "}
                    {t.daily_limit} 次
                  </small>
                  {d.capabilities[t.model] && (
                    <p className="hint">
                      上下文{" "}
                      {d.capabilities[t.model].context_window?.toLocaleString()}{" "}
                      Token ·{" "}
                      {d.capabilities[t.model].structured_outputs
                        ? "支持结构化输出"
                        : "结构化输出待验证"}
                      {" · 单次输出上限 "}
                      {t.max_output_tokens} Token
                      {" · 推理计价 "}
                      {d.capabilities[t.model].reasoning_billing || "待核实"}
                      {" · 服务层 "}
                      {d.capabilities[t.model].service_tier || "待核实"}
                      {" · 本方案工具费 "}
                      {money(d.capabilities[t.model].tool_cost_usd, true)}
                      {" · 缓存写入 "}
                      {t.cache_write_price == null
                        ? "无独立报价"
                        : money(t.cache_write_price, true)}
                      {safeUrl(d.capabilities[t.model].url) && (
                        <>
                          {" "}
                          ·{" "}
                          <a
                            href={safeUrl(d.capabilities[t.model].url)}
                            target="_blank"
                            rel="noreferrer"
                          >
                            模型规格 ↗
                          </a>
                        </>
                      )}
                    </p>
                  )}
                </div>
              ))}
            </div>
          )}
          {d.notes?.map((note, i) => (
            <p className="hint" key={i}>
              {note}
            </p>
          ))}
          {d.catalog_version && (
            <p className="hint">
              定价版本 {d.catalog_version}{" "}
              {safeUrl(d.price_url) && (
                <a
                  className="text-link"
                  href={safeUrl(d.price_url)}
                  target="_blank"
                  rel="noreferrer"
                >
                  查看定价来源 ↗
                </a>
              )}
            </p>
          )}
          <button
            className="primary"
            disabled={cmd.busy || !d.available}
            onClick={() =>
              cmd.run(async () => {
                await api("/models/recommendations/apply", "POST", { mode });
                refresh();
              }, "推荐参数已应用，自动付费分析保持关闭")
            }
          >
            一键应用推荐配置
          </button>
        </>
      )}
      {cmd.feedback}
    </Section>
  );
}

export function AutoAuthorization({
  d,
  refresh,
}: {
  d: ModelConfig;
  refresh: () => void;
}) {
  const [consent, setConsent] = useState(false),
    cmd = useCommand();
  return (
    <Section title="自动付费授权">
      <p className="hint">
        当前{d.enabled ? "已开启" : "已关闭"}
        。启用后只分析新到达的新闻，历史新闻须单独预览和授权。
      </p>
      {!d.enabled && (
        <label className="consent-line">
          <input
            type="checkbox"
            checked={consent}
            onChange={(e) => setConsent(e.target.checked)}
          />
          授权在当前预算内自动发起付费分析
        </label>
      )}
      <button
        disabled={cmd.busy || (!d.enabled && !consent)}
        onClick={() =>
          cmd.run(
            async () => {
              await api("/models", "PUT", { enabled: !d.enabled });
              setConsent(false);
              refresh();
            },
            d.enabled ? "自动付费分析已暂停" : "已授权分析新到达的新闻",
          )
        }
      >
        {d.enabled ? "暂停自动付费分析" : "确认启用自动分析"}
      </button>
      {cmd.feedback}
    </Section>
  );
}

interface Preview {
  count: number;
  model: string;
  estimated_input_tokens: number;
  estimated_output_tokens: number;
  min_usd: number;
  max_estimated_usd: number;
  max_usd: number;
  preview_token: string;
  exclusions?: { event_id: number; reason: string }[];
  paid_retry?: {
    event_id: number;
    revision: number;
    reason: string;
    usage_id: number;
    charged_usd: number;
  } | null;
}
interface Batch {
  id: number;
  status: string;
  total: number;
  done: number;
  failed: number;
  max_usd: number;
  spent_usd: number;
  notify: boolean;
}
const batchStates: Record<string, string> = {
  pending: "等待执行",
  running: "处理中",
  paused: "已暂停",
  cancelled: "已取消",
  done: "已完成",
  completed: "已完成",
  failed: "失败",
  active: "处理中",
  queued: "等待执行",
};
const recentTaskLimit = 3;
const batchRefreshDelay = (data?: { items: Batch[] }) =>
  !data ||
  data.items.some((b) =>
    ["pending", "active", "running", "queued"].includes(b.status),
  )
    ? 4_000
    : 30_000;

export function HistoryPanel({ eventId }: { eventId?: number }) {
  const [hours, setHours] = useState("6"),
    [opened, setOpened] = useState(false),
    [showEarlier, setShowEarlier] = useState(false),
    [ids, setIds] = useState(eventId ? String(eventId) : ""),
    [manual, setManual] = useState(Boolean(eventId)),
    [limit, setLimit] = useState("0.25"),
    [notify, setNotify] = useState(false),
    [confirmedRetry, setConfirmedRetry] = useState(false),
    [preview, setPreview] = useState<Preview | null>(null);
  const path = eventId
    ? "/analysis/backfills?limit=" + recentTaskLimit
    : "/analysis/backfills";
  const cmd = useCommand(),
    tasks = useData<{ items: Batch[] }>(
      opened ? path : null,
      0,
      batchRefreshDelay,
    );
  const items = tasks.data?.items ?? [];
  const visibleTasks = showEarlier ? items : items.slice(0, recentTaskLimit);
  function requestBody() {
    const event_ids = manual
      ? ids
          .split(/[，,、\s]+/)
          .filter(Boolean)
          .map(Number)
      : undefined;
    if (
      manual &&
      (!event_ids?.length ||
        event_ids.some((n) => !Number.isSafeInteger(n) || n < 1))
    )
      throw Error("请输入有效事件编号，多个编号用逗号分隔。");
    if (!Number.isFinite(Number(limit)) || Number(limit) <= 0)
      throw Error("请输入正数预算。");
    return { hours: Number(hours), event_ids, max_usd: Number(limit), notify };
  }
  return (
    <details
      className="panel history-panel"
      onToggle={(e) => setOpened(e.currentTarget.open)}
    >
      <summary>{eventId ? "按需分析此事件" : "历史新闻补分析"}</summary>
      <div className="form-content">
        <p className="hint">
          先查看候选事件和费用估算，确认后才建立任务。任务使用周期内可用的本地预算。
        </p>
        <div className="form-grid">
          <label>
            历史范围
            <select
              value={manual ? "manual" : hours}
              onChange={(e) => {
                setManual(e.target.value === "manual");
                if (e.target.value !== "manual") setHours(e.target.value);
                setPreview(null);
              }}
            >
              <option value="6">最近 6 小时重要事件</option>
              <option value="24">最近 24 小时重要事件</option>
              <option value="36">最近 36 小时重要事件</option>
              <option value="manual">手动指定事件</option>
            </select>
          </label>
          {manual && (
            <label>
              事件编号
              <input
                value={ids}
                onChange={(e) => {
                  setIds(e.target.value);
                  setPreview(null);
                }}
              />
            </label>
          )}
          <label>
            任务预算上限（美元）
            <input
              type="number"
              min="0.000001"
              step="any"
              value={limit}
              onChange={(e) => {
                setLimit(e.target.value);
                setPreview(null);
              }}
            />
          </label>
        </div>
        <label className="consent-line">
          <input
            type="checkbox"
            checked={notify}
            onChange={(e) => {
              setNotify(e.target.checked);
              setPreview(null);
            }}
          />
          允许该批历史新闻按当前规则发送手机通知
        </label>
        <button
          disabled={cmd.busy}
          onClick={() =>
            cmd.run(async () => {
              setPreview(null);
              setConfirmedRetry(false);
              setPreview(
                await api<Preview>(
                  "/analysis/backfills/preview",
                  "POST",
                  requestBody(),
                ),
              );
            }, "预览已更新")
          }
        >
          预览数量与费用
        </button>
        {preview && (
          <div className="history-preview">
            <strong>
              {preview.count} 个候选事件{preview.model && " · " + preview.model}
            </strong>
            {preview.exclusions?.map((item) => (
              <p key={item.event_id}>
                事件 {item.event_id} · {item.reason}
              </p>
            ))}
            {!preview.count && !preview.exclusions?.length && (
              <p>所选范围内没有符合补分析条件的事件。</p>
            )}
            {preview.paid_retry && (
              <p>
                事件 {preview.paid_retry.event_id} 第{" "}
                {preview.paid_retry.revision} 版上次分析失败。
                {preview.paid_retry.reason}（请求 {preview.paid_retry.usage_id}
                ，已计费 {money(preview.paid_retry.charged_usd, true)}）
              </p>
            )}
            {preview.count > 0 && (
              <p>
                预计输入 {preview.estimated_input_tokens} / 输出{" "}
                {preview.estimated_output_tokens} Token，费用{" "}
                {money(preview.min_usd, true)} 至{" "}
                {money(preview.max_estimated_usd, true)}。任务上限{" "}
                {money(preview.max_usd, true)}。
              </p>
            )}
            {preview.paid_retry &&
              preview.count > 0 &&
              (preview.max_estimated_usd > preview.max_usd ? (
                <p>任务预算低于本次重试预估上限，请调整后重新预览。</p>
              ) : (
                <label className="consent-line">
                  <input
                    type="checkbox"
                    checked={confirmedRetry}
                    onChange={(e) => setConfirmedRetry(e.currentTarget.checked)}
                  />
                  我已核对上次费用，同意本次重试另行计费，最多{" "}
                  {money(preview.max_estimated_usd, true)}。
                </label>
              ))}
            <button
              disabled={
                cmd.busy ||
                !preview.count ||
                (!!preview.paid_retry &&
                  (!confirmedRetry ||
                    preview.max_estimated_usd > preview.max_usd))
              }
              onClick={() =>
                cmd.run(async () => {
                  await api("/analysis/backfills", "POST", {
                    ...requestBody(),
                    preview_token: preview.preview_token,
                    confirmed_retry_usage_id: preview.paid_retry?.usage_id,
                  });
                  setPreview(null);
                  tasks.refresh();
                }, "已授权历史分析任务")
              }
            >
              {preview.paid_retry ? "确认付费并重试一次" : "授权此批次付费分析"}
            </button>
          </div>
        )}
        {cmd.feedback}
        <div className="action-row">
          <h3>历史任务</h3>
          <button onClick={tasks.refresh}>刷新任务</button>
        </div>
        {tasks.error ? (
          <State error={tasks.error} retry={tasks.refresh} />
        ) : !tasks.data ? (
          opened ? (
            <State loading />
          ) : null
        ) : visibleTasks.length ? (
          visibleTasks.map((t) => (
            <article className="batch-row" key={t.id}>
              <strong>
                任务 {t.id} · {batchStates[t.status] || t.status}
              </strong>
              <p>
                完成 {t.done}/{t.total} · 失败 {t.failed} · 已计费{" "}
                {money(t.spent_usd, true)} / {money(t.max_usd, true)}
              </p>
              <div className="actions">
                {(["pending", "active", "running", "queued"].includes(t.status)
                  ? ["pause", "cancel"]
                  : t.status === "paused"
                    ? ["resume", "cancel"]
                    : []
                ).map((action) => (
                  <button
                    key={action}
                    disabled={cmd.busy}
                    onClick={() =>
                      cmd.run(async () => {
                        await api(
                          "/analysis/backfills/" + t.id + "/" + action,
                          "POST",
                          {},
                        );
                        tasks.refresh();
                      }, "任务状态已更新")
                    }
                  >
                    {
                      {
                        pause: "暂停",
                        resume: "恢复已授权任务",
                        cancel: "取消任务",
                      }[action]
                    }
                  </button>
                ))}
              </div>
            </article>
          ))
        ) : (
          <p className="hint">尚无历史分析任务。</p>
        )}
        {!eventId && items.length > recentTaskLimit && (
          <button
            type="button"
            aria-expanded={showEarlier}
            onClick={() => setShowEarlier(!showEarlier)}
          >
            {showEarlier ? "仅看最近三条" : "查看更早任务"}
          </button>
        )}
      </div>
    </details>
  );
}
