import { useState, type FormEvent } from "react";
import { BellRing, RefreshCw } from "lucide-react";
import {
  api,
  Heading,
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
  retry_at?: string;
  event_id?: number;
  digest_id?: number;
  error?: string;
}
interface Budget {
  settings: BudgetCfg;
  spent_usd: number;
  held_usd: number;
  available_usd: number;
  daily_usd: number;
  projected_usd: number;
  days_remaining: number;
  active: boolean;
  usage: Usage[];
  by_model: { model: string; calls: number; cost_usd: number }[];
}
const budgetLabels = {
  limit_usd: "周期额度",
  regular_usd: "常规分析预算",
  reserve_usd: "突发事件储备",
  buffer_usd: "安全缓冲",
  external_spent_usd: "其他应用已用",
  manual_remaining_usd: "手工核对余额（可留空）",
};
const states: Record<string, string> = {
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
  failed: "失败",
  queued: "排队中",
  sending: "发送中",
  expired: "已过期",
};
function BudgetForm({ cfg, refresh }: { cfg: BudgetCfg; refresh: () => void }) {
  const cmd = useCommand(),
    [rechecked, setRechecked] = useState(false);
  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const entries = new FormData(e.currentTarget),
      patch: Record<string, unknown> = {};
    for (const k of Object.keys(cfg) as (keyof BudgetCfg)[]) {
      if (!entries.has(k)) continue;
      const v = String(entries.get(k)),
        value = k.startsWith("cycle") ? v : v === "" ? null : Number(v);
      if (value !== cfg[k] || (k === "manual_remaining_usd" && rechecked))
        patch[k] = value;
    }
    await cmd.run(async () => {
      if (Object.keys(patch).length) await api("/budget", "PUT", patch);
      setRechecked(false);
      refresh();
    }, "周期预算已保存");
  }
  return (
    <details className="panel">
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
                required={k !== "manual_remaining_usd" || rechecked}
                type="number"
                min={k === "buffer_usd" ? 5 : 0}
                step="0.000001"
                defaultValue={cfg[k] ?? ""}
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
    d = b.data;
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
        <button onClick={b.refresh}>
          <RefreshCw size={14} />
          刷新
        </button>
      </Heading>
      <div className="stats">
        {Object.entries({
          本地已计费: money(d.spent_usd),
          "已预留 / 待核对": money(d.held_usd),
          当前可用预算: money(d.available_usd),
          今日常规预算: money(d.daily_usd),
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
        {money(d.projected_usd)} · 安全缓冲 {money(d.settings.buffer_usd)}
      </p>
      <p className="hint">
        此处按本机账本控制请求。共享账户的其他应用也可能产生费用，请按平台账单更新余额。
      </p>
      <BudgetForm cfg={d.settings} refresh={b.refresh} />
      <Section title="各模型成本">
        {d.by_model.length ? (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>模型</th>
                  <th>调用次数</th>
                  <th>已计费</th>
                </tr>
              </thead>
              <tbody>
                {d.by_model.map((v) => (
                  <tr key={v.model}>
                    <td>{v.model}</td>
                    <td>{v.calls}</td>
                    <td>{money(v.cost_usd)}</td>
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
interface Tier {
  tier: number;
  model: string;
  input_price: number;
  cached_price: number;
  output_price: number;
  max_output_tokens: number;
  daily_limit: number;
  reasoning: string;
}
interface ModelConfig {
  enabled: boolean;
  key_configured: boolean;
  base_url: string;
  tiers: Tier[];
  verified_models: string[];
  verified_at?: string;
}
const costs: Record<
  | "input_price"
  | "cached_price"
  | "output_price"
  | "max_output_tokens"
  | "daily_limit",
  string
> = {
  input_price: "输入单价",
  cached_price: "缓存输入单价",
  output_price: "输出单价",
  max_output_tokens: "最大输出 Token",
  daily_limit: "每日事件上限",
};
function ModelForm({ d, refresh }: { d: ModelConfig; refresh: () => void }) {
  const cmd = useCommand();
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
    }));
    await cmd.run(async () => {
      await api("/models", "PUT", {
        enabled: f.has("enable"),
        base_url: String(f.get("base")).trim(),
        tiers,
      });
      refresh();
    }, "模型配置已保存");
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
        <form className="editor" onSubmit={save}>
          <div className="form-grid">
            <label>
              OpenAI API 地址
              <input
                name="base"
                type="url"
                required
                defaultValue={d.base_url}
              />
            </label>
          </div>
          <p className="hint">
            价格按美元 / 百万 Token
            填写。模型名称采用账户核实结果，密钥通过本机私有配置读取。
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
                {Object.entries(costs).map(([k, l]) => (
                  <label key={k}>
                    {l}
                    <input
                      type="number"
                      name={k + t.tier}
                      min={k === "max_output_tokens" ? 128 : 0}
                      max={
                        k === "max_output_tokens"
                          ? 16000
                          : k === "daily_limit"
                            ? 20000
                            : 10000
                      }
                      step={k.includes("price") ? "any" : "1"}
                      required
                      defaultValue={t[k as keyof typeof costs]}
                    />
                  </label>
                ))}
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
                    }).map(([v, l]) => (
                      <option value={v} key={v}>
                        {l}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
            </fieldset>
          ))}
          <div className="checks">
            <label>
              <input name="enable" type="checkbox" defaultChecked={d.enabled} />
              授权在当前预算内自动发起付费分析
            </label>
          </div>
          <p className="hint">
            首次启用或重新启用时，也会补分析最近 36 小时内最多 50
            条高分事件。补分析仅写入本机，不推送到手机。
          </p>
          <button className="primary" disabled={cmd.busy}>
            保存模型配置
          </button>
        </form>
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
function PaidTest({ d }: { d: ModelConfig }) {
  const valid = d.tiers.filter(
    (t) =>
      t.model &&
      d.verified_models.includes(t.model) &&
      t.input_price > 0 &&
      t.output_price > 0,
  );
  const [choice, choose] = useState(0),
    [confirmed, setConfirm] = useState(false),
    [result, setResult] = useState<TestResult | null>(null),
    cmd = useCommand();
  const tier = valid.find((t) => t.tier === choice) || valid[0];
  return (
    <details className="panel">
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
            <button disabled={cmd.busy} onClick={() => setConfirm(true)}>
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
export function Models() {
  const m = useData<ModelConfig>("/models");
  return m.error ? (
    <State error={m.error} retry={m.refresh} />
  ) : !m.data ? (
    <State loading />
  ) : (
    <>
      <ModelForm d={m.data} refresh={m.refresh} />
      <PaidTest d={m.data} />
    </>
  );
}
interface NoticeCfg {
  enabled: boolean;
  quiet_start: string;
  quiet_end: string;
  break_quiet: boolean;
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
    next_at?: string;
    url?: string;
  }[];
}
function NoticeForm({ cfg, refresh }: { cfg: NoticeCfg; refresh: () => void }) {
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
      });
      refresh();
    }, "推送设置已保存");
  }
  return (
    <details className="panel">
      <summary>推送规则与免打扰</summary>
      <form onSubmit={save} className="form-content">
        <div className="form-grid">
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
            disabled={cmd.busy || !d.key_configured || !d.settings.enabled}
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
          <div className="status-line">
            <span className={"signal " + (d.settings.enabled ? "good" : "")}>
              {d.settings.enabled ? "推送已启用" : "推送已关闭"}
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
