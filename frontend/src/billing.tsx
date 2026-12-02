import { api, money, Section, stamp, useCommand, useData } from "./shared";
import type { Budget, ModelConfig } from "./paid";

const levels: Record<string, string> = {
  paused: "暂停收费",
  economy: "节省运行",
  normal: "正常预算",
};
const tasks: Record<string, string> = {
  news: "新闻分析",
  event: "事件分析",
  manual: "人工分析",
  test: "单次验收",
  digest: "简报",
  backfill: "历史补分析",
  analysis: "新闻分析",
  digest_analysis: "简报分析",
  analysis_only: "历史分析",
  history: "历史补分析",
};
export function BillingInsights({
  d,
  refresh,
}: {
  d: Budget;
  refresh: () => void;
}) {
  const ledger = d.daily_series || [],
    models = useData<ModelConfig>("/models"),
    cmd = useCommand();
  const today = new Intl.DateTimeFormat("sv-SE", {
    timeZone: "Asia/Shanghai",
  }).format(new Date());
  const current = ledger.find((s) => s.day === today);
  const dayMs = 86400000;
  const last = Math.min(
    Date.parse(today),
    Date.parse(d.settings.cycle_end) - dayMs,
  );
  const first = Math.max(Date.parse(d.settings.cycle_start), last - 30 * dayMs);
  const actualDays = new Map(ledger.map((s) => [s.day, s]));
  const series = Array.from(
    { length: Math.max(0, Math.floor((last - first) / dayMs) + 1) },
    (_, i) => {
      const day = new Date(first + i * dayMs).toISOString().slice(0, 10);
      return actualDays.get(day) || { day, cost_usd: 0, calls: 0 };
    },
  );
  const max = Math.max(0, ...series.map((s) => s.cost_usd));
  const mode = d.degradation_level
    ? levels[d.degradation_level] || d.degradation_level
    : "待核对";
  return (
    <div className="billing-insights">
      <div className="reading-grid">
        <div>
          <Section title="每日 API 费用">
            {max > 0 ? (
              <div className="cost-chart">
                <p className="hint">
                  已结算金额，美元 / 北京时间自然日。最高 {money(max, true)}。
                </p>
                <div
                  className="cost-bars"
                  role="img"
                  aria-label={"本周期每日已结算费用，最高 " + money(max, true)}
                >
                  {series.map((s) => (
                    <div
                      key={s.day}
                      title={
                        s.day +
                        " · " +
                        money(s.cost_usd, true) +
                        " · " +
                        s.calls +
                        " 次"
                      }
                    >
                      <i style={{ height: (100 * s.cost_usd) / max + "%" }} />
                    </div>
                  ))}
                </div>
                <div className="chart-axis">
                  <span>{series[0]?.day}</span>
                  <span>{series.at(-1)?.day}</span>
                </div>
                <details className="panel">
                  <summary>逐日金额与次数</summary>
                  <div className="form-content">
                    <dl className="kv">
                      {series.map((s) => (
                        <div key={s.day}>
                          <dt>{s.day}</dt>
                          <dd>
                            {money(s.cost_usd, true)} · {s.calls} 次
                          </dd>
                        </div>
                      ))}
                    </dl>
                  </div>
                </details>
              </div>
            ) : (
              <p className="empty-chart">
                所示账期最近 31 天暂无已结算费用，计费入账后会显示真实趋势。
              </p>
            )}
          </Section>
          <Section title="分析成本">
            {d.by_channel?.length ? (
              <dl className="kv">
                {d.by_channel.map((row) => (
                  <div key={row.channel}>
                    <dt>{row.channel || "未分类"}</dt>
                    <dd>
                      {money(row.cost_usd, true)} · {row.calls} 次
                    </dd>
                  </div>
                ))}
              </dl>
            ) : (
              <p className="hint">尚无可按新闻类别归集的账单。</p>
            )}
            {Boolean(d.by_task?.length) && (
              <details className="panel">
                <summary>按任务查看</summary>
                <div className="form-content">
                  <dl className="kv">
                    {d.by_task?.map((row) => (
                      <div key={row.job_kind}>
                        <dt>{tasks[row.job_kind] || row.job_kind}</dt>
                        <dd>
                          {money(row.cost_usd, true)} · {row.calls} 次
                        </dd>
                      </div>
                    ))}
                  </dl>
                </div>
              </details>
            )}
          </Section>
        </div>
        <aside>
          <Section title="账户与运行状态">
            <dl className="kv">
              <dt>平台余额核对</dt>
              <dd>
                {d.account_status === "stale"
                  ? "超过 7 天未复核，已额外保留 25%"
                  : d.account_confirmed
                    ? "已人工核对"
                    : "待用户核对"}
              </dd>
              <dt>最近核对</dt>
              <dd>
                {d.last_reconciled_at
                  ? stamp(d.last_reconciled_at, "full")
                  : "尚无记录"}
              </dd>
              <dt>平台记录支出</dt>
              <dd>{money(d.platform_spent_usd, true)}</dd>
              <dt>平台与本地差额</dt>
              <dd>{money(d.platform_difference_usd, true)}</dd>
              <dt>其他应用支出</dt>
              <dd>{money(d.settings.external_spent_usd, true)}</dd>
              <dt>今日已计费</dt>
              <dd>{money(current?.cost_usd ?? 0, true)}</dd>
              <dt>平均每事件成本</dt>
              <dd>{money(d.average_event_usd, true)}</dd>
              <dt>预计额度耗尽</dt>
              <dd>{d.estimated_exhaustion_date || "暂无预测"}</dd>
              <dt>预算策略</dt>
              <dd>{mode}</dd>
              {d.first_day_remaining_usd != null && (
                <>
                  <dt>首日在当前预算内可用</dt>
                  <dd>
                    {money(
                      Math.min(d.first_day_remaining_usd, d.available_usd),
                      true,
                    )}
                  </dd>
                </>
              )}
            </dl>
            <p className="hint">
              本机停止阈值只控制此应用的请求。平台账户余额、赠送额度与有效期以账户账单为准。
            </p>
            {models.data?.enabled && (
              <button
                disabled={cmd.busy}
                onClick={() =>
                  cmd.run(async () => {
                    await api("/models", "PUT", { enabled: false });
                    models.refresh();
                    refresh();
                  }, "自动付费分析已暂停")
                }
              >
                暂停收费分析
              </button>
            )}
            {cmd.feedback}
          </Section>
        </aside>
      </div>
      <details className="panel">
        <summary>历史账期与预算预警</summary>
        <div className="form-content">
          {d.cycles?.length ? (
            <dl className="kv">
              {d.cycles.map((c) => (
                <div key={c.cycle_start + "-" + c.cycle_end}>
                  <dt>
                    {c.cycle_start} 至 {c.cycle_end}
                  </dt>
                  <dd>
                    额度 {money(c.limit_usd)} · {c.calls} 次请求 · 入账{" "}
                    {money(c.cost_usd, true)}
                  </dd>
                </div>
              ))}
            </dl>
          ) : (
            <p className="hint">尚无历史账期记录。</p>
          )}
          {d.alerts?.length ? (
            <ol>
              {d.alerts.map((a, i) => (
                <li key={i}>
                  {stamp(a.created_at, "full")} · {a.body}
                </li>
              ))}
            </ol>
          ) : (
            <p className="hint">尚无预算预警。</p>
          )}
        </div>
      </details>
    </div>
  );
}
