import { useState } from "react";
import { Check, ChevronRight } from "lucide-react";
import {
  api,
  go,
  Heading,
  money,
  safeUrl,
  Section,
  stamp,
  State,
  useCommand,
  useData,
} from "./shared";
import { ConnectionPanel, type Connections } from "./connections";
import {
  BudgetForm,
  NoticeForm,
  PaidTest,
  states,
  type Budget,
  type ModelConfig,
  type NoticeCfg,
} from "./paid";
import { PreferencesForm, type Preferences } from "./manage";
import { AutoAuthorization, RecommendationsPanel } from "./modelProgram";

type Progress = { step: number; completed: boolean; dismissed: boolean };
const steps = [
  "本机与采集",
  "OpenAI 连接",
  "模型与定价",
  "分析方案",
  "额度与账期",
  "Bark 设备",
  "兴趣与通知",
  "单次付费验收",
  "结果与待办",
  "自动分析授权",
];
export function SetupInvite() {
  const onboarding = useData<Progress>("/onboarding"),
    cmd = useCommand(),
    d = onboarding.data;
  if (!d || d.completed || d.dismissed) return null;
  return (
    <div className="setup-invite">
      <div>
        <strong>配置个人新闻工作台</strong>
        <span>
          步骤 {d.step}/10 · {steps[d.step - 1]}
        </span>
      </div>
      <div className="actions">
        <a href="#/onboarding" className="text-link">
          继续设置 <ChevronRight size={15} />
        </a>
        <button
          disabled={cmd.busy}
          onClick={() =>
            cmd.run(async () => {
              await api("/onboarding", "PATCH", { dismissed: true });
              onboarding.refresh();
            })
          }
        >
          稍后再说
        </button>
      </div>
      {cmd.feedback}
    </div>
  );
}

function StepsContent({ step }: { step: number }) {
  const cmd = useCommand(),
    [version, setVersion] = useState(0),
    refresh = () => setVersion((v) => v + 1);
  const models = useData<ModelConfig>(
    [3, 4, 8, 9, 10].includes(step) ? "/models" : null,
    version,
  );
  const budget = useData<Budget>(
    [5, 9].includes(step) ? "/budget" : null,
    version,
  );
  const notices = useData<{
    settings: NoticeCfg;
    items: { status: string; device_confirmed_at?: string }[];
  }>([7, 9].includes(step) ? "/notifications" : null, version);
  const pref = useData<Preferences>(step === 7 ? "/settings" : null, version);
  const conn = useData<Connections>(
    step === 9 ? "/connections" : null,
    version,
  );
  const report = useData<{
    counts: {
      articles: number;
      events: number;
      sources: number;
      healthy_sources: number;
    };
    last_collect?: string;
    now: string;
  }>(step === 1 ? "/dashboard" : null, version);
  const price = useData<{
    tiers: {
      tier: number;
      model: string;
      input_price: number;
      cached_price: number;
      output_price: number;
    }[];
    notes: string[];
    price_url: string;
    catalog_version: string;
    capabilities: Record<
      string,
      {
        context_window: number;
        max_output_tokens: number;
        responses: boolean;
        reasoning: string[];
        structured_outputs: boolean;
      }
    >;
  }>(step === 3 ? "/models/recommendations?mode=balanced" : null, version);
  const failure = [models, budget, notices, pref, conn, report, price].find(
    (x) => x.error,
  );
  if (failure) return <State error={failure.error} retry={failure.refresh} />;
  switch (step) {
    case 1:
      return report.data ? (
        <Section title="采集与存储">
          <dl className="kv">
            <dt>本机服务</dt>
            <dd>已连接 · {stamp(report.data.now)}</dd>
            <dt>归档</dt>
            <dd>
              {report.data.counts.articles} 篇报道 / {report.data.counts.events}{" "}
              个事件
            </dd>
            <dt>来源</dt>
            <dd>
              {report.data.counts.healthy_sources} 个健康 /{" "}
              {report.data.counts.sources} 个配置
            </dd>
            <dt>最近采集</dt>
            <dd>{stamp(report.data.last_collect, "full")}</dd>
          </dl>
          <p className="hint">
            未启用模型时，标题与摘要取自公开来源；分类、评分、聚类和简报编排由本地程序完成。
          </p>
        </Section>
      ) : (
        <State loading />
      );
    case 2:
      return <ConnectionPanel service="openai" />;
    case 3:
      return models.data && price.data ? (
        <Section title="账户可见模型与价格">
          <p>
            目录已核实 {models.data.verified_models.length} 个
            ID。生成权限、参数兼容与实际计费需要单独的小额验收。
          </p>
          <button
            disabled={cmd.busy || !models.data.key_configured}
            onClick={() =>
              cmd.run(async () => {
                await api("/models/verify", "POST", {});
                refresh();
              }, "模型目录已刷新")
            }
          >
            核实可用模型
          </button>
          {cmd.feedback}
          {!!models.data.verified_models.length && (
            <details className="panel">
              <summary>查看已核实的模型 ID</summary>
              <div className="form-content records">
                {models.data.verified_models.map((id) => {
                  const cap = price.data?.capabilities?.[id];
                  const trial = models.data?.generation_trials?.find(
                    (t) => t.model === id,
                  );
                  return (
                    <article key={id}>
                      <strong>{id}</strong>
                      <p>
                        {cap
                          ? "官方文档支持 " +
                            (cap.responses
                              ? "Responses 文本生成"
                              : "文本生成待核实") +
                            " · 上下文 " +
                            cap.context_window.toLocaleString() +
                            " / 最大输出 " +
                            cap.max_output_tokens.toLocaleString() +
                            " Token · 推理等级 " +
                            (cap.reasoning.join("、") || "待核实")
                          : "当前目录只证实模型可见，文本生成及参数能力待核实。"}
                      </p>
                      <small>
                        {trial
                          ? "本凭据实际生成已验证 · " +
                            stamp(trial.verified_at, "full")
                          : "本凭据实际生成尚待单次验收"}
                      </small>
                    </article>
                  );
                })}
              </div>
            </details>
          )}
          <div className="records">
            {price.data.tiers
              .filter((t) => t.model)
              .map((t) => (
                <article key={t.tier}>
                  <b>{t.model}</b>
                  <p>
                    每百万 Token · 输入 {money(t.input_price, true)} / 缓存{" "}
                    {money(t.cached_price, true)} / 输出{" "}
                    {money(t.output_price, true)}
                  </p>
                </article>
              ))}
          </div>
          <p className="hint">
            {price.data.notes.join(" ")} 定价版本 {price.data.catalog_version}{" "}
            {safeUrl(price.data.price_url) && (
              <a
                href={safeUrl(price.data.price_url)}
                target="_blank"
                rel="noreferrer"
              >
                查看来源 ↗
              </a>
            )}
          </p>
        </Section>
      ) : (
        <State loading />
      );
    case 4:
      return <RecommendationsPanel refresh={refresh} version={version} />;
    case 5:
      return budget.data ? (
        <>
          <p>
            请按 API 账户实际到账额度与有效期填写。ChatGPT 订阅消息数不计入 API
            余额。
          </p>
          <BudgetForm
            key={
              budget.data.settings.cycle_start +
              "/" +
              budget.data.settings.cycle_end
            }
            cfg={{
              ...budget.data.settings,
              platform_spent_usd: budget.data.platform_spent_usd,
            }}
            refresh={refresh}
            expanded
          />
        </>
      ) : (
        <State loading />
      );
    case 6:
      return (
        <>
          <ConnectionPanel service="bark" />
          <a href="#/notifications" className="text-link">
            前往通知中心测试单条推送
          </a>
        </>
      );
    case 7:
      return pref.data && notices.data ? (
        <>
          <PreferencesForm p={pref.data} refresh={refresh} />
          <NoticeForm cfg={notices.data.settings} refresh={refresh} expanded />
        </>
      ) : (
        <State loading />
      );
    case 8:
      return models.data ? (
        <PaidTest d={models.data} expanded />
      ) : (
        <State loading />
      );
    case 9: {
      if (!models.data || !budget.data || !conn.data || !notices.data)
        return <State loading />;
      const rows = [
        ["OpenAI 凭据", conn.data.openai.configured ? "已配置" : "未配置"],
        [
          "模型目录",
          models.data.verified_at
            ? "已验证 · " + stamp(models.data.verified_at)
            : "尚待验证",
        ],
        [
          "平台余额",
          budget.data.account_status === "stale"
            ? "已超过 7 天，待重新核对"
            : budget.data.account_confirmed
              ? "已人工核对"
              : "尚待核对",
        ],
        [
          "本周期本地账单",
          money(budget.data.spent_usd, true) +
            " · " +
            budget.data.usage.length +
            " 笔近期请求",
        ],
        ["Bark 设备", conn.data.bark.configured ? "已配置" : "未配置"],
        [
          "手机收件",
          notices.data.items.some((i) => i.device_confirmed_at)
            ? "已由用户确认"
            : "尚待设备确认",
        ],
        ["自动分析", models.data.enabled ? "已授权" : "需要用户授权"],
      ];
      return (
        <Section title="当前工作台状态">
          <dl className="kv">
            {rows.map(([k, v]) => (
              <div key={k}>
                <dt>{k}</dt>
                <dd>{v}</dd>
              </div>
            ))}
          </dl>
          {budget.data.usage.some((u) => u.job_kind === "test") ? (
            <div className="records">
              {budget.data.usage
                .filter((u) => u.job_kind === "test")
                .slice(0, 4)
                .map((u) => (
                  <article key={u.id}>
                    <strong>{u.model}</strong>
                    <p>
                      {stamp(u.created_at, "full")} ·{" "}
                      {states[u.status] || u.status} ·{" "}
                      {money(u.actual_usd, true)}
                    </p>
                    <small>
                      输入 {u.input_tokens ?? "—"} / 缓存命中{" "}
                      {u.cached_tokens ?? "—"} / 输出 {u.output_tokens ?? "—"} /
                      其中推理 {u.reasoning_tokens ?? "—"} Token · 耗时{" "}
                      {u.elapsed_ms ?? "—"} 毫秒
                    </small>
                  </article>
                ))}
            </div>
          ) : (
            <p className="hint">近期账本尚无单次付费验收记录。</p>
          )}
          <a className="text-link" href="#/budget">
            打开费用中心核对明细
          </a>
        </Section>
      );
    }
    case 10:
      return models.data ? (
        <AutoAuthorization d={models.data} refresh={refresh} />
      ) : (
        <State loading />
      );
    default:
      return null;
  }
}
export function Onboarding() {
  const data = useData<Progress>("/onboarding"),
    cmd = useCommand(),
    d = data.data;
  async function move(step: number, finish = false, later = false) {
    await cmd.run(async () => {
      await api("/onboarding", "PATCH", {
        step,
        dismissed: later,
        ...(finish ? { completed: true } : {}),
      });
      if (finish || later) go("/");
      else data.refresh();
    }, "进度已保存");
  }
  return (
    <>
      <Heading
        title="首次使用向导"
        desc="各项配置请在对应表单内保存。可跳过暂未配置的服务，随时返回本机保存的步骤。"
      >
        {d && (
          <button disabled={cmd.busy} onClick={() => move(d.step, false, true)}>
            保存并稍后继续
          </button>
        )}
      </Heading>
      {!d ? (
        <State error={data.error} loading={!data.error} retry={data.refresh} />
      ) : (
        <div className="setup-grid">
          <aside className="setup-index">
            <label className="step-select">
              前往步骤
              <select
                value={d.step}
                disabled={cmd.busy}
                onChange={(e) => move(Number(e.target.value))}
              >
                {steps.map((label, i) => (
                  <option key={label} value={i + 1}>
                    {i + 1}. {label}
                  </option>
                ))}
              </select>
            </label>
            <ol>
              {steps.map((label, i) => (
                <li key={label}>
                  <button
                    disabled={cmd.busy}
                    aria-current={d.step === i + 1 ? "step" : undefined}
                    onClick={() => move(i + 1)}
                  >
                    <span>{String(i + 1).padStart(2, "0")}</span>
                    {label}
                  </button>
                </li>
              ))}
            </ol>
          </aside>
          <article className="setup-content">
            <div className="setup-progress">
              <small>
                第 {d.step} 步 / {steps.length}
              </small>
              <progress value={d.step} max={steps.length} />
            </div>
            {![2, 6].includes(d.step) && <h2>{steps[d.step - 1]}</h2>}
            <StepsContent key={d.step} step={d.step} />
            <div className="setup-controls">
              {d.step > 1 && (
                <button disabled={cmd.busy} onClick={() => move(d.step - 1)}>
                  上一步
                </button>
              )}
              {d.step < 10 ? (
                <button
                  className="primary"
                  disabled={cmd.busy}
                  onClick={() => move(d.step + 1)}
                >
                  下一步 <ChevronRight size={15} />
                </button>
              ) : (
                <button
                  className="primary"
                  disabled={cmd.busy}
                  onClick={() => move(d.step, true)}
                >
                  完成向导 <Check size={15} />
                </button>
              )}
            </div>
            {cmd.feedback}
          </article>
        </div>
      )}
    </>
  );
}
