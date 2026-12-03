import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type FormEvent,
} from "react";
import { BellRing, RefreshCw } from "lucide-react";
import { ConnectionPanel } from "./connections";
import {
  AutoAuthorization,
  HistoryPanel,
  RecommendationsPanel,
} from "./modelProgram";
import {
  BillingInsights,
  BudgetPacing,
  pacingLabels,
  type DailyPacing,
} from "./billing";
import { BudgetRenewal, type Renewal } from "./renewal";
import {
  api,
  beijingDate,
  Heading,
  maxTierConcurrency,
  maxNetworkConcurrency,
  money,
  safeUrl,
  Section,
  stamp,
  State,
  useCommand,
  useData,
} from "./shared";

type BudgetCfg = {
  cycle_start: string;
  cycle_end: string;
  limit_usd: number;
  regular_usd: number;
  reserve_usd: number;
  buffer_usd: number;
  external_spent_usd: number;
  manual_remaining_usd: number | null;
  platform_spent_usd?: number | null;
  daily_pacing?: DailyPacing;
};
interface Usage {
  id: number;
  model: string;
  status: string;
  input_tokens: number | null;
  cached_tokens: number | null;
  output_tokens: number | null;
  reasoning_tokens: number | null;
  estimated_usd: number;
  actual_usd: number | null;
  tool_cost_usd: number;
  created_at: string;
  request_id?: string;
  job_kind?: string;
  elapsed_ms?: number;
  cache_write_tokens?: number;
  retry_at?: string;
  event_id?: number;
  digest_id?: number;
  error?: string;
}
export interface Budget {
  settings: BudgetCfg;
  pacing?: {
    mode: DailyPacing;
    applied: boolean;
    baseline_days: number;
    today_events: number | null;
    typical_events: number | null;
    multiplier: number;
  };
  spent_usd: number;
  held_usd: number;
  available_usd: number;
  daily_usd: number;
  projected_usd: number;
  days_remaining: number;
  active: boolean;
  usage: Usage[];
  by_model: { model: string; calls: number; cost_usd: number }[];
  daily_series?: { day: string; cost_usd: number; calls: number }[];
  by_task?: { job_kind: string; cost_usd: number; calls: number }[];
  by_channel?: { channel: string; cost_usd: number; calls: number }[];
  totals?: Record<string, number>;
  last_reconciled_at?: string;
  platform_spent_usd?: number | null;
  platform_difference_usd?: number | null;
  first_day_remaining_usd?: number | null;
  account_confirmed?: boolean;
  account_status?: string;
  cycles?: {
    cycle_start: string;
    cycle_end: string;
    limit_usd: number;
    calls: number;
    cost_usd: number;
  }[];
  average_event_usd?: number | null;
  estimated_exhaustion_date?: string | null;
  degradation_level?: string;
  alerts?: { created_at: string; body: string }[];
}
const budgetLabels = {
  limit_usd: "周期额度",
  regular_usd: "常规分析预算",
  reserve_usd: "突发事件储备",
  buffer_usd: "安全缓冲",
  external_spent_usd: "其他应用已用",
  manual_remaining_usd: "手工核对余额（可留空）",
  platform_spent_usd: "平台账单累计支出（可留空）",
};
export const states: Record<string, string> = {
  reconciled: "已人工核对",
  invalid_output: "输出无效",
  cancelled: "已取消",
  reserved: "已预留",
  uncertain: "待核对",
  rejected: "请求被拒",
  success: "成功",
  invalid: "输出无效",
  sent: "Bark 已接收",
  retry: "等待重试",
  retryable: "等待重试",
  incompatible: "该模型拒绝请求",
  quota_exhausted: "平台额度不足",
  batch_wait: "待集中推送",
  grouped: "已纳入汇总",
  failed: "失败",
  queued: "排队中",
  sending: "发送中",
  expired: "已过期",
};
export function BudgetForm({
  cfg,
  refresh,
  expanded = false,
}: {
  cfg: BudgetCfg;
  refresh: () => void;
  expanded?: boolean;
}) {
  const cmd = useCommand(),
    [originalCycle] = useState(() => ({
      start: cfg.cycle_start,
      end: cfg.cycle_end,
    })),
    [rechecked, setRechecked] = useState(false);
  const [pacingChoice, setPacingChoice] = useState<DailyPacing | null>(null);
  const savedPacing = cfg.daily_pacing ?? "even";
  const editedAmounts = useRef(new Set<string>());
  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const entries = new FormData(e.currentTarget),
      patch: Record<string, unknown> = {};
    for (const k of [
      ...Object.keys(budgetLabels),
      "cycle_start",
      "cycle_end",
    ] as (keyof BudgetCfg)[]) {
      if (!entries.has(k)) continue;
      if (
        k in budgetLabels &&
        !editedAmounts.current.has(k) &&
        !(k === "manual_remaining_usd" && rechecked)
      )
        continue;
      const v = String(entries.get(k)),
        value = k.startsWith("cycle") ? v : v === "" ? null : Number(v);
      if (
        value !== (cfg[k] ?? null) ||
        (k === "manual_remaining_usd" && rechecked)
      )
        patch[k] = value;
    }
    if (pacingChoice !== null && pacingChoice !== savedPacing)
      patch.daily_pacing = pacingChoice;
    await cmd.run(async () => {
      if (Object.keys(patch).length) {
        const saved = await api<Budget>("/budget", "PUT", {
          ...patch,
          expected_cycle: originalCycle,
        });
        if (
          patch.daily_pacing &&
          saved?.settings?.daily_pacing !== patch.daily_pacing
        )
          throw Error("服务尚未确认日预算分配模式，请刷新后查看。");
      }
      setPacingChoice(null);
      editedAmounts.current.clear();
      setRechecked(false);
      refresh();
    }, "周期预算已保存");
  }
  return (
    <details className="panel" open={expanded || undefined}>
      <summary>编辑订阅周期与预算</summary>
      <form className="form-content" onSubmit={save}>
        <p className="hint">
          金额单位为美元。手工余额来自账户页面，后续开支按本地账本估算。
        </p>
        <div className="form-grid">
          <label>
            周期开始（含）
            <input
              name="cycle_start"
              type="date"
              required
              defaultValue={cfg.cycle_start}
            />
          </label>
          <label>
            周期结束（不含）
            <input
              name="cycle_end"
              type="date"
              required
              defaultValue={cfg.cycle_end}
            />
          </label>
          <label>
            常规日预算分配模式
            <select
              name="daily_pacing"
              value={pacingChoice ?? savedPacing}
              onChange={(e) => setPacingChoice(e.target.value as DailyPacing)}
            >
              <option value="even">{pacingLabels.even}</option>
              <option value="news_volume">{pacingLabels.news_volume}</option>
            </select>
          </label>
          {(
            Object.entries(budgetLabels) as [
              keyof typeof budgetLabels,
              string,
            ][]
          ).map(([k, t]) => (
            <label key={k}>
              {t}
              <input
                name={k}
                required={
                  k === "manual_remaining_usd"
                    ? rechecked
                    : k !== "platform_spent_usd"
                }
                type="number"
                min={k === "buffer_usd" ? 5 : 0}
                step="0.000001"
                defaultValue={cfg[k] ?? ""}
                onChange={() => editedAmounts.current.add(k)}
              />
            </label>
          ))}
        </div>
        <div className="checks">
          <label>
            <input
              type="checkbox"
              checked={rechecked}
              onChange={(e) => setRechecked(e.target.checked)}
            />
            已重新核对账户余额，以本次余额为准
          </label>
        </div>
        <button className="primary" disabled={cmd.busy}>
          保存预算
        </button>
        {cmd.feedback}
      </form>
    </details>
  );
}
function Reconcile({ r, refresh }: { r: Usage; refresh: () => void }) {
  const cmd = useCommand(),
    [amount, setAmount] = useState("");
  if (
    r.status !== "uncertain" &&
    !(
      r.status === "reserved" &&
      Date.now() - new Date(r.created_at).valueOf() > 300000
    )
  )
    return null;
  return (
    <form
      className="editor"
      onSubmit={(e) => {
        e.preventDefault();
        cmd.run(async () => {
          await api("/budget/usage/" + r.id + "/reconcile", "POST", {
            actual_usd: Number(amount),
          });
          refresh();
        }, "账单金额已核对");
      }}
    >
      <h3>核对未知费用</h3>
      <p className="hint">
        请先查阅 OpenAI 平台账单。保存后会释放该笔预留并更新本地可用预算。
      </p>
      <label>
        实际计费（美元）{" "}
        <input
          aria-label="账单实际计费（美元）"
          type="number"
          min="0"
          max="1000000"
          step="0.000001"
          required
          value={amount}
          onChange={(e) => setAmount(e.target.value)}
        />
      </label>{" "}
      <button disabled={cmd.busy}>按账单确认</button>
      {cmd.feedback}
    </form>
  );
}
export function BudgetPage() {
  const b = useData<Budget>("/budget"),
    renewal = useData<Renewal>("/budget/renewal"),
    d = b.data;
  const refresh = useCallback(() => {
    b.refresh();
    renewal.refresh();
  }, [b.refresh, renewal.refresh]);
  useEffect(() => {
    if (d?.settings.daily_pacing !== "news_volume") return;
    const now = Date.now();
    const nextHour = now + 3_600_000 - (now % 3_600_000);
    if (beijingDate(nextHour) !== beijingDate(now)) return; // The renewal panel already refreshes at Beijing midnight.
    const timer = window.setTimeout(
      () => {
        if (!document.hidden) b.refresh();
      },
      nextHour - now + 100,
    );
    return () => window.clearTimeout(timer);
  }, [d, b.refresh]);
  if (!d)
    return (
      <>
        <Heading title="API 费用中心" />
        <State error={b.error} retry={b.refresh} loading={!b.error} />
      </>
    );
  return (
    <>
      <Heading
        title="API 费用中心"
        desc={
          d.settings.cycle_start +
          " 至 " +
          d.settings.cycle_end +
          "（结束日不含） · 本地账本估算"
        }
      >
        <button onClick={refresh}>
          <RefreshCw size={14} />
          刷新
        </button>
      </Heading>
      <div className="stats">
        {Object.entries({
          本地已计费: money(d.spent_usd),
          "已预留 / 待核对": money(d.held_usd),
          当前可用预算: money(d.available_usd),
          今日剩余常规预算: money(d.daily_usd),
        }).map(([t, v]) => (
          <div key={t}>
            <span>{t}</span>
            <strong>{v}</strong>
          </div>
        ))}
      </div>
      <div
        className="budget-bar"
        role="meter"
        aria-label="已占周期额度"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.min(
          100,
          Math.round(
            ((d.spent_usd + d.held_usd + d.settings.external_spent_usd) /
              Math.max(0.01, d.settings.limit_usd)) *
              100,
          ),
        )}
      >
        <i
          style={{
            width:
              Math.min(
                100,
                ((d.spent_usd + d.held_usd + d.settings.external_spent_usd) /
                  Math.max(0.01, d.settings.limit_usd)) *
                  100,
              ) + "%",
          }}
        />
      </div>
      <p className="hint">
        {d.active
          ? "周期剩余 " + d.days_remaining + " 天"
          : "当前日期在预算周期之外"}{" "}
        · 周期额度 {money(d.settings.limit_usd)} · 预计周期消耗{" "}
        {money(d.projected_usd)} · 常规分析 {money(d.settings.regular_usd)} ·
        突发储备 {money(d.settings.reserve_usd)} · 安全缓冲{" "}
        {money(d.settings.buffer_usd)}
      </p>
      <BudgetPacing d={d} />
      <p className="hint">
        此处按本机账本控制请求。共享账户的其他应用也可能产生费用，请按平台账单更新余额。
      </p>
      <BudgetRenewal
        draft={renewal.data}
        error={renewal.error}
        refresh={refresh}
      />
      <BudgetForm
        key={d.settings.cycle_start + "/" + d.settings.cycle_end}
        cfg={{
          ...d.settings,
          platform_spent_usd: d.platform_spent_usd ?? null,
        }}
        refresh={refresh}
      />
      <BillingInsights d={d} refresh={b.refresh} />
      <Section title="各模型成本">
        {d.by_model.length ? (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>模型</th>
                  <th>调用次数</th>
                  <th>已计费</th>
                  <th>费用占比</th>
                </tr>
              </thead>
              <tbody>
                {d.by_model.map((v) => (
                  <tr key={v.model}>
                    <td>{v.model}</td>
                    <td>{v.calls}</td>
                    <td>{money(v.cost_usd, true)}</td>
                    <td>
                      {d.spent_usd > 0 && (
                        <progress
                          className="model-share"
                          aria-label={v.model + "费用占比"}
                          value={v.cost_usd}
                          max={d.spent_usd}
                        />
                      )}
                      {d.spent_usd > 0
                        ? ((100 * v.cost_usd) / d.spent_usd).toFixed(1) + "%"
                        : "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <State title="本周期暂无模型调用">
            <a href="#/settings">查看模型设置</a>
          </State>
        )}
      </Section>
      <Section title="请求明细">
        {d.usage.length ? (
          <div className="records">
            {d.usage.map((r) => (
              <details key={r.id} className="usage">
                <summary>
                  {r.model} · {stamp(r.created_at)} ·{" "}
                  {states[r.status] || r.status} ·{" "}
                  {money(r.actual_usd ?? r.estimated_usd, true)}
                </summary>
                <dl className="inline-kv">
                  {Object.entries({
                    "输入 Token": r.input_tokens,
                    缓存输入: r.cached_tokens,
                    缓存写入: r.cache_write_tokens,
                    "请求耗时（毫秒）": r.elapsed_ms,
                    "输出 Token": r.output_tokens,
                    "其中推理 Token": r.reasoning_tokens,
                    预留估算: money(r.estimated_usd, true),
                    实际费用: money(r.actual_usd, true),
                    工具费: money(r.tool_cost_usd, true),
                    "请求 ID": r.request_id,
                  }).map(([k, v]) => (
                    <div key={k}>
                      <dt>{k}</dt>
                      <dd>{v ?? "—"}</dd>
                    </div>
                  ))}
                </dl>
                {r.error && <p>{r.error}</p>}
                {r.status === "retryable" && r.retry_at && (
                  <p className="hint">
                    允许重试时间 {stamp(r.retry_at, "full")}（北京时间）
                  </p>
                )}
                {r.event_id && <a href={"#/event/" + r.event_id}>对应事件</a>}
                {r.digest_id && (
                  <a href={"#/digests/" + r.digest_id}>对应简报</a>
                )}
                <Reconcile r={r} refresh={b.refresh} />
              </details>
            ))}
          </div>
        ) : (
          <p className="subtle">
            产生 API 请求后，这里会记录 Token、请求状态和费用。
          </p>
        )}
      </Section>
    </>
  );
}
export interface Tier {
  tier: number;
  model: string;
  input_price: number;
  cached_price: number;
  output_price: number;
  max_output_tokens: number;
  daily_limit: number;
  reasoning: string;
  max_input_tokens?: number;
  timeout_seconds?: number;
  retries?: number;
  concurrency?: number;
  allow_fallback?: boolean;
  price_checked_at?: string;
  cache_write_price?: number;
}
export interface ModelConfig {
  enabled: boolean;
  tier1_budget_only?: boolean;
  key_configured: boolean;
  base_url: string;
  tiers: Tier[];
  verified_models: string[];
  verified_at?: string;
  daily_usage?: {
    date: string;
    tiers: {
      tier: number;
      used: number;
      limit: number;
      digest?: { used: number; limit: number };
    }[];
  };
  generation_trials?: {
    model: string;
    reasoning: string;
    verified_at: string;
    provenance: string;
  }[];
}
const costs: Record<
  | "input_price"
  | "cached_price"
  | "output_price"
  | "max_output_tokens"
  | "max_input_tokens"
  | "timeout_seconds"
  | "retries"
  | "concurrency"
  | "daily_limit",
  string
> = {
  input_price: "输入单价",
  cached_price: "缓存输入单价",
  output_price: "输出单价",
  max_output_tokens: "最大输出 Token",
  daily_limit: "每日调用上限",
  max_input_tokens: "最大输入 Token",
  timeout_seconds: "请求超时（秒）",
  retries: "明确未计费时的重试次数",
  concurrency: `并发上限（1～${maxTierConcurrency}）`,
};
function DailyModelUsage({
  usage,
  tier,
  newsByBudget,
}: {
  usage: ModelConfig["daily_usage"];
  tier: number;
  newsByBudget: boolean;
}) {
  const row =
    usage?.date === beijingDate(Date.now())
      ? usage.tiers.find((item) => item.tier === tier)
      : undefined;
  const count = (n: number, limit: number) =>
    `${n} / ${limit} 次${n >= limit ? "（已达上限）" : ""}`;
  return (
    <small id={"daily-usage-" + tier}>
      {!row ? (
        "今日调用次数尚未读取"
      ) : tier === 1 && newsByBudget ? (
        <>
          今日一级共登记 {row.used} 次，普通新闻按预算执行。
          <br />
          按次任务上限 {row.limit} 次{row.used >= row.limit && "（已达上限）"}。
        </>
      ) : (
        <>
          {tier === 3 ? "今日非简报" : "今日已登记"}{" "}
          {count(row.used, row.limit)}
          {tier === 3 && (
            <>
              <br />
              简报单独计数{" "}
              {row.digest
                ? count(row.digest.used, row.digest.limit)
                : "尚未读取"}
            </>
          )}
        </>
      )}
    </small>
  );
}
function TierOneBudgetMode({
  active,
  refresh,
}: {
  active: boolean;
  refresh: () => void;
}) {
  const cmd = useCommand();
  const budget = useData<{ daily_usd?: number | null }>(
    active ? "/budget" : null,
    0,
    modelRefreshDelay,
  );
  const remaining = budget.data?.daily_usd;
  const budgetText = budget.error
    ? "暂未读取"
    : typeof remaining === "number"
      ? " " + money(remaining, true)
      : budget.data
        ? "暂未读取"
        : "读取中…";
  async function setMode(on: boolean) {
    await cmd.run(
      async () => {
        try {
          const saved = await api<ModelConfig>("/models", "PUT", {
            tier1_budget_only: on,
          });
          if (saved.tier1_budget_only !== on)
            throw Error("服务尚未确认新的翻译模式，请刷新后查看。");
        } finally {
          refresh();
        }
      },
      on
        ? "普通新闻翻译已改按当日剩余常规预算执行。"
        : "普通新闻翻译已恢复每日调用次数上限。",
    );
  }
  return (
    <div>
      <label className="consent-line">
        <input
          type="checkbox"
          role="switch"
          checked={active}
          disabled={cmd.busy}
          aria-describedby="tier1-budget-info"
          onChange={(e) => void setMode(e.currentTarget.checked)}
        />
        一级新闻翻译按剩余常规预算
      </label>
      <p className="hint" id="tier1-budget-info">
        开启后，普通新闻翻译可超过一级每日次数上限，按当日剩余常规预算执行。一级手工验收、简报与通用历史批次仍按一级总次数判断。切换即保存，自动付费分析沿用已有授权。
      </p>
      {active && (
        <p className="hint">
          本机今日剩余常规预算{budgetText}。
          <a className="text-link" href="#/budget">
            查看费用中心
          </a>
        </p>
      )}
      {cmd.feedback}
    </div>
  );
}
function ModelForm({ d, refresh }: { d: ModelConfig; refresh: () => void }) {
  const cmd = useCommand();
  function fieldsFor(tier: number) {
    return Object.entries(
      tier === 1 && d.tier1_budget_only
        ? { ...costs, daily_limit: "按次任务每日调用上限" }
        : costs,
    );
  }
  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    const tiers = d.tiers.map((t) => ({
      ...t,
      ...Object.fromEntries(
        Object.keys(costs).map((k) => [k, Number(f.get(k + t.tier))]),
      ),
      model: String(f.get("model" + t.tier) || "").trim(),
      reasoning: String(f.get("reason" + t.tier) || ""),
      cache_write_price: f.get("cacheWrite" + t.tier)
        ? Number(f.get("cacheWrite" + t.tier))
        : null,
      allow_fallback: f.has("fallback" + t.tier),
      price_checked_at: f.has("priceConfirm" + t.tier)
        ? new Intl.DateTimeFormat("sv-SE", {
            timeZone: "Asia/Shanghai",
          }).format(new Date())
        : ["model", "input_price", "cached_price", "output_price"].some(
              (k) =>
                String(f.get(k + t.tier) ?? "") !==
                String(t[k as keyof Tier] ?? ""),
            ) ||
            String(f.get("cacheWrite" + t.tier) ?? "") !==
              String(t.cache_write_price ?? "")
          ? null
          : t.price_checked_at,
    }));
    await cmd.run(async () => {
      await api("/models", "PUT", {
        tiers,
        enabled: false,
      });
      refresh();
    }, "模型配置已保存，自动付费分析已暂停");
  }
  return (
    <div>
      <Section title="三级模型">
        <div className="action-row">
          <p className="hint">
            {d.key_configured ? "已读取 API 凭据" : "尚未配置 OPENAI_API_KEY"} ·
            已核实 {d.verified_models.length} 个模型
            {d.verified_at ? " · " + stamp(d.verified_at) : ""}
          </p>
          <button
            disabled={cmd.busy || !d.key_configured}
            onClick={() =>
              cmd.run(async () => {
                await api("/models/verify", "POST");
                refresh();
              }, "账户可用模型列表已更新")
            }
          >
            <RefreshCw size={14} />
            核实可用模型
          </button>
        </div>
        <TierOneBudgetMode
          active={d.tier1_budget_only === true}
          refresh={refresh}
        />
        <details className="panel">
          <summary>
            <span>手动配置与价格核对</span> · 每日调用用量
          </summary>
          <form className="editor form-content" onSubmit={save}>
            <p className="hint">
              手工参数按美元 / 百万 Token
              填写。保存后自动分析暂停，请在核对配置后单独授权。
            </p>
            <p className="hint">
              调用次数按北京时间当天的本机账本统计，包含已预留、失败和重试的请求。分母为已保存的每日上限。
            </p>
            <p className="hint">
              并发上限按级设置。若希望三级同时各运行 {maxTierConcurrency}{" "}
              个任务，请在「阅读与存储偏好」中将后台并发数设为{" "}
              {maxNetworkConcurrency}。新闻采集也会占用后台名额。
            </p>
            <datalist id="models">
              {d.verified_models.map((v) => (
                <option key={v} value={v} />
              ))}
            </datalist>
            {d.tiers.map((t) => (
              <fieldset key={t.tier}>
                <legend>
                  {
                    [
                      "",
                      "一级 · 翻译与摘要",
                      "二级 · 多来源分析",
                      "三级 · 深度研究",
                    ][t.tier]
                  }
                </legend>
                <div className="form-grid weights">
                  <label>
                    模型 ID
                    <input
                      name={"model" + t.tier}
                      defaultValue={t.model}
                      list="models"
                      placeholder="从账户可用模型中选择"
                      autoComplete="off"
                    />
                  </label>
                  {fieldsFor(t.tier).map(([k, l]) => (
                    <label key={k}>
                      {l}
                      <input
                        type="number"
                        name={k + t.tier}
                        aria-label={k === "daily_limit" ? l : undefined}
                        aria-describedby={
                          k === "daily_limit"
                            ? "daily-usage-" + t.tier
                            : undefined
                        }
                        min={
                          (
                            {
                              max_output_tokens: 128,
                              max_input_tokens: 4096,
                              timeout_seconds: 5,
                              concurrency: 1,
                            } as Record<string, number>
                          )[k] ?? 0
                        }
                        max={
                          (
                            {
                              max_output_tokens: 16000,
                              max_input_tokens: 64000,
                              timeout_seconds: 120,
                              retries: 2,
                              concurrency: maxTierConcurrency,
                              daily_limit: 20000,
                            } as Record<string, number>
                          )[k]
                        }
                        step={k.includes("price") ? "any" : "1"}
                        placeholder={k.includes("price") ? "待核实" : undefined}
                        required={!k.includes("price")}
                        defaultValue={
                          k.includes("price") &&
                          !t.model &&
                          !t[k as keyof typeof costs]
                            ? ""
                            : (t[k as keyof typeof costs] ??
                              (
                                {
                                  max_input_tokens: 12000,
                                  timeout_seconds: 45,
                                  retries: 1,
                                  concurrency: 1,
                                } as Record<string, number>
                              )[k])
                        }
                      />
                      {k === "daily_limit" && (
                        <DailyModelUsage
                          usage={d.daily_usage}
                          tier={t.tier}
                          newsByBudget={d.tier1_budget_only === true}
                        />
                      )}
                    </label>
                  ))}
                  <label>
                    缓存写入单价（如适用）
                    <input
                      type="number"
                      name={"cacheWrite" + t.tier}
                      min="0.000001"
                      step="any"
                      defaultValue={t.cache_write_price ?? ""}
                    />
                  </label>
                  <label>
                    推理等级
                    <select
                      name={"reason" + t.tier}
                      defaultValue={t.reasoning || ""}
                    >
                      {Object.entries({
                        "": "模型默认",
                        none: "无",
                        low: "低",
                        medium: "中",
                        high: "高",
                        xhigh: "极高",
                        max: "最大",
                      }).map(([v, l]) => (
                        <option value={v} key={v}>
                          {l}
                        </option>
                      ))}
                    </select>
                  </label>
                </div>
                <div className="checks">
                  <label>
                    <input
                      type="checkbox"
                      name={"fallback" + t.tier}
                      defaultChecked={t.allow_fallback ?? true}
                    />
                    允许安全降级
                  </label>
                  <label>
                    <input type="checkbox" name={"priceConfirm" + t.tier} />
                    已根据官方定价核实本级价格
                  </label>
                </div>
                <p className="hint">
                  价格核对日期 {t.price_checked_at || "待核实"}
                </p>
              </fieldset>
            ))}
            <button className="primary" disabled={cmd.busy}>
              {d.enabled ? "保存模型配置并暂停自动分析" : "保存模型配置"}
            </button>
          </form>
        </details>
        {cmd.feedback}
      </Section>
    </div>
  );
}
interface TestResult {
  status: string;
  model?: string;
  event_id?: number;
  result?: { title_zh?: string; summary_zh?: string };
  error?: string;
}
export function PaidTest({
  d,
  expanded = false,
}: {
  d: ModelConfig;
  expanded?: boolean;
}) {
  const valid = d.tiers.filter(
    (t) =>
      t.model &&
      d.verified_models.includes(t.model) &&
      t.input_price > 0 &&
      t.output_price > 0,
  );
  const [eventId, setEventId] = useState(""),
    [choice, choose] = useState(0),
    [confirmed, setConfirm] = useState(false),
    [result, setResult] = useState<TestResult | null>(null),
    cmd = useCommand();
  const tier = valid.find((t) => t.tier === choice) || valid[0];
  return (
    <details className="panel" open={expanded || undefined}>
      <summary>真实模型验收</summary>
      <div className="form-content">
        <p>
          使用已核实并保存的模型分析一条本地公开新闻。每个预算周期的真实验收累计上限为
          1 美元，账单会记入本机费用中心。
        </p>
        {d.key_configured && tier ? (
          <>
            <label>
              验收模型{" "}
              <select
                value={tier.tier}
                onChange={(e) => {
                  choose(Number(e.target.value));
                  setConfirm(false);
                }}
              >
                {valid.map((t) => (
                  <option key={t.tier} value={t.tier}>
                    第 {t.tier} 级 · {t.model}
                  </option>
                ))}
              </select>
            </label>{" "}
            <label>
              样本事件编号（可留空）
              <input
                type="number"
                min="1"
                step="1"
                value={eventId}
                onChange={(e) => {
                  setEventId(e.target.value);
                  setConfirm(false);
                }}
              />
            </label>
            <button
              disabled={
                cmd.busy ||
                Boolean(
                  eventId &&
                  (!Number.isSafeInteger(Number(eventId)) ||
                    Number(eventId) < 1),
                )
              }
              onClick={() => setConfirm(true)}
            >
              准备真实测试
            </button>
            {confirmed && (
              <div className="confirm">
                <strong>授权使用 {tier.model} 发起一次可能计费的请求？</strong>
                <button disabled={cmd.busy} onClick={() => setConfirm(false)}>
                  取消
                </button>
                <button
                  className="primary"
                  disabled={cmd.busy}
                  onClick={() =>
                    cmd.run(async () => {
                      setResult(null);
                      setConfirm(false);
                      const r = await api<TestResult>("/models/test", "POST", {
                        tier: tier.tier,
                        ...(eventId ? { event_id: Number(eventId) } : {}),
                      });
                      setResult(r);
                      if (r.error) throw Error(r.error);
                    }, "验收请求已处理")
                  }
                >
                  授权本次付费测试
                </button>
              </div>
            )}
          </>
        ) : (
          <p className="hint">
            配置 API 密钥、核实账户模型并保存价格后，可在此进行单次真实测试。
          </p>
        )}
        {cmd.feedback}
        {result && (
          <div className="records">
            <article>
              <b>测试状态 · {states[result.status] || result.status}</b>
              {result.result?.title_zh && <h3>{result.result.title_zh}</h3>}
              <p>{result.result?.summary_zh}</p>
              {result.event_id && (
                <a href={"#/event/" + result.event_id}>查看对应事件</a>
              )}
            </article>
          </div>
        )}
      </div>
    </details>
  );
}
const modelRefreshDelay = () =>
  Math.min(30_000, 86_400_000 - ((Date.now() + 8 * 3_600_000) % 86_400_000));
export function Models() {
  const [version, setVersion] = useState(0);
  const m = useData<ModelConfig>("/models", version, modelRefreshDelay);
  const reload = () => setVersion((v) => v + 1);
  return m.error && !m.data ? (
    <State error={m.error} retry={m.refresh} />
  ) : !m.data ? (
    <State loading />
  ) : (
    <>
      {m.error && (
        <p className="notice bad" role="status">
          模型状态刷新失败。{m.error}
        </p>
      )}
      <RecommendationsPanel refresh={reload} version={version} />
      <AutoAuthorization d={m.data} refresh={reload} />
      <ModelForm
        key={JSON.stringify(m.data.tiers)}
        d={m.error ? { ...m.data, daily_usage: undefined } : m.data}
        refresh={reload}
      />
      <HistoryPanel />
      <PaidTest d={m.data} />
    </>
  );
}
export interface NoticeCfg {
  enabled: boolean;
  quiet_start: string;
  quiet_end: string;
  break_quiet: boolean;
  a_mode?: "immediate" | "digest";
  daily_limit: number;
  s_score: number;
  a_score: number;
}
interface NoticeData {
  settings: NoticeCfg;
  key_configured: boolean;
  items: {
    id: number;
    title: string;
    body: string;
    priority: string;
    status: string;
    attempts: number;
    error?: string;
    created_at: string;
    sent_at?: string;
    device_confirmed_at?: string;
    requested_at?: string;
    claimed_at?: string;
    next_at?: string;
    url?: string;
  }[];
}
export function NoticeForm({
  cfg,
  refresh,
  expanded = false,
}: {
  cfg: NoticeCfg;
  refresh: () => void;
  expanded?: boolean;
}) {
  const cmd = useCommand();
  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    await cmd.run(async () => {
      await api("/notifications/settings", "PUT", {
        enabled: f.has("enabled"),
        quiet_start: f.get("start"),
        quiet_end: f.get("end"),
        daily_limit: Number(f.get("max")),
        s_score: Number(f.get("s")),
        a_score: Number(f.get("a")),
        break_quiet: f.has("urgent"),
        a_mode: f.get("a_mode"),
      });
      refresh();
    }, "推送设置已保存");
  }
  return (
    <details className="panel" open={expanded || undefined}>
      <summary>推送规则与免打扰</summary>
      <form onSubmit={save} className="form-content">
        <div className="form-grid">
          <label>
            A 级通知方式
            <select name="a_mode" defaultValue={cfg.a_mode || "immediate"}>
              <option value="immediate">立即推送</option>
              <option value="digest">仅进入简报</option>
            </select>
          </label>
          <label>
            免打扰开始
            <input
              type="time"
              name="start"
              defaultValue={cfg.quiet_start}
              required
            />
          </label>
          <label>
            免打扰结束
            <input
              type="time"
              name="end"
              defaultValue={cfg.quiet_end}
              required
            />
          </label>
          <label>
            每日推送上限
            <input
              required
              type="number"
              name="max"
              min="0"
              max="200"
              defaultValue={cfg.daily_limit}
            />
          </label>
          <label>
            S 级阈值
            <input
              required
              type="number"
              name="s"
              min="0"
              max="100"
              defaultValue={cfg.s_score}
            />
          </label>
          <label>
            A 级阈值
            <input
              required
              type="number"
              name="a"
              min="0"
              max="100"
              defaultValue={cfg.a_score}
            />
          </label>
        </div>
        <div className="checks">
          <label>
            <input
              type="checkbox"
              name="urgent"
              defaultChecked={cfg.break_quiet}
            />
            允许 S 级消息突破免打扰
          </label>
          <label>
            <input
              type="checkbox"
              name="enabled"
              defaultChecked={cfg.enabled}
            />
            启用 Bark 手机推送
          </label>
        </div>
        <button className="primary" disabled={cmd.busy}>
          保存推送规则
        </button>
        {cmd.feedback}
      </form>
    </details>
  );
}
export function Notifications() {
  const n = useData<NoticeData>("/notifications"),
    cmd = useCommand(),
    [confirm, setConfirm] = useState(false),
    [testStatus, setTestStatus] = useState(""),
    d = n.data;
  return (
    <>
      <Heading
        title="通知中心"
        desc="Bark 接收请求后，手机是否收到通知需在设备上确认。"
      >
        {d && (
          <button
            disabled={cmd.busy || !d.key_configured}
            onClick={() => setConfirm(true)}
          >
            <BellRing size={15} />
            测试推送
          </button>
        )}
      </Heading>
      {n.error ? (
        <State error={n.error} retry={n.refresh} />
      ) : !d ? (
        <State loading />
      ) : (
        <>
          <ConnectionPanel service="bark" onChange={n.refresh} />
          <div className="status-line">
            <span className={"signal " + (d.settings.enabled ? "good" : "")}>
              {d.settings.enabled ? "自动推送已启用" : "自动推送已关闭"}
            </span>
            <span>
              {d.key_configured
                ? "已读取 Bark 凭据"
                : "尚未配置 BARK_DEVICE_KEY"}
            </span>
          </div>
          {confirm && (
            <div className="confirm">
              <strong>向配置的 iPhone 发送一条真实测试通知？</strong>
              <button onClick={() => setConfirm(false)}>取消</button>
              <button
                disabled={cmd.busy}
                onClick={() =>
                  cmd.run(async () => {
                    const r = await api<{ status?: string; error?: string }>(
                      "/notifications/test",
                      "POST",
                    );
                    setConfirm(false);
                    setTestStatus(
                      states[r.status || ""] || r.status || "待核对",
                    );
                    n.refresh();
                    if (r.status === "failed")
                      throw Error(r.error || "发送失败");
                  }, "测试请求已处理，请核对投递记录与手机")
                }
              >
                发送测试
              </button>
            </div>
          )}
          {cmd.feedback}
          {testStatus && <p className="hint">本次测试状态 · {testStatus}</p>}
          <NoticeForm cfg={d.settings} refresh={n.refresh} />
          <Section title="投递记录">
            {d.items.length ? (
              <div className="records">
                {d.items.map((r) => (
                  <article key={r.id}>
                    <div className="meta">
                      {r.priority} 级 · {states[r.status] || r.status} ·{" "}
                      {stamp(r.created_at, "full")}
                    </div>
                    <h3>{r.title}</h3>
                    <p>{r.body}</p>
                    <small>
                      尝试 {r.attempts} 次
                      {r.sent_at && " · Bark 接收 " + stamp(r.sent_at)}
                      {r.status === "retry" &&
                        r.next_at &&
                        " · 下次重试 " + stamp(r.next_at, "full")}
                    </small>
                    {r.status === "sent" &&
                      (r.device_confirmed_at ? (
                        <p className="hint">
                          用户已在手机确认 ·{" "}
                          {stamp(r.device_confirmed_at, "full")}
                        </p>
                      ) : (
                        <button
                          disabled={cmd.busy}
                          onClick={() =>
                            cmd.run(async () => {
                              await api(
                                "/notifications/" + r.id + "/confirm-receipt",
                                "POST",
                                {},
                              );
                              n.refresh();
                            }, "已记录用户确认收件")
                          }
                        >
                          我已在 iPhone 收到
                        </button>
                      ))}
                    {r.error && <p className="warn">{r.error}</p>}
                    {safeUrl(r.url) && (
                      <a href={safeUrl(r.url)} rel="noreferrer" target="_blank">
                        来源链接 ↗
                      </a>
                    )}
                  </article>
                ))}
              </div>
            ) : (
              <State title="暂无投递记录">
                启用推送后，符合规则的事件会在此记录投递状态。
              </State>
            )}
          </Section>
        </>
      )}
    </>
  );
}
