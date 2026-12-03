import { stamp } from "./shared";

type HealthState = "healthy" | "failed" | "stale" | "pending" | "disabled";
export interface SourceCheck {
  id: number;
  state: HealthState;
  issue_since: string | null;
  recovered_at: string | null;
  reason: string;
  next_probe_at: string | null;
  probe_state: "none" | "waiting" | "queued";
}
export interface SourceHealth {
  interval_minutes: number;
  last_checked_at: string | null;
  next_check_at: string | null;
  counts: Record<HealthState | "enabled" | "recovered", number>;
  items: SourceCheck[];
}

const labels: Record<HealthState, string> = {
  healthy: "正常",
  failed: "检查失败",
  stale: "验证逾期",
  pending: "待验证",
  disabled: "已暂停",
};
const feedErrors = new Map([
  ["HTTP 429", "来源限流，请等待自动复查"],
  ["HTTP 403 访客访问限流", "来源限制访客访问频率，请等待自动复查"],
  ["HTTP 404", "未找到订阅地址"],
  ["HTTP 410", "订阅地址已下线"],
]);
export function describeFeedError(reason: string) {
  const upstream = reason
    .replace(/^(?:最近一次采集失败[：:]|订阅复核失败[：:]|订阅返回)\s*/, "")
    .trim();
  const explanation = feedErrors.get(upstream);
  return explanation ? `${explanation}（${upstream}）` : reason;
}
function CheckedTime({ at }: { at: string }) {
  return <time dateTime={at}>{stamp(at, "full")}</time>;
}
export function SourceHealthSummary({ report }: { report: SourceHealth }) {
  const { interval_minutes, last_checked_at, next_check_at, counts } = report;
  const overdue =
    next_check_at != null && Date.parse(next_check_at) <= Date.now();
  return (
    <>
      <dl className="health">
        <div>
          <dt>自检周期</dt>
          <dd>
            每{" "}
            {interval_minutes % 60 === 0
              ? interval_minutes / 60 + " 小时"
              : interval_minutes + " 分钟"}
          </dd>
        </div>
        <div>
          <dt>上次自检（北京时间）</dt>
          <dd>
            {last_checked_at ? (
              <CheckedTime at={last_checked_at} />
            ) : (
              "尚未执行"
            )}
          </dd>
        </div>
        <div>
          <dt>预计下次自检（北京时间）</dt>
          <dd>
            {next_check_at ? (
              <CheckedTime at={next_check_at} />
            ) : (
              "等待首次调度"
            )}
            {overdue && " · 等待调度"}
          </dd>
        </div>
        <div>
          <dt>检查范围</dt>
          <dd>
            启用 {counts.enabled} 个来源 · 已暂停 {counts.disabled} 个
          </dd>
        </div>
      </dl>
      <p className="source-check-counts">
        <strong>启用来源状态</strong>
        <span>
          正常 {counts.healthy}
          {counts.recovered > 0 && `（含已恢复 ${counts.recovered}）`}
        </span>
        <span className={counts.failed ? "warn" : undefined}>
          失败 {counts.failed}
        </span>
        <span className={counts.stale ? "warn" : undefined}>
          验证逾期 {counts.stale}
        </span>
        <span>待验证 {counts.pending}</span>
      </p>
    </>
  );
}
export function SourceCheckResult({
  enabled,
  check,
  unavailable,
}: {
  enabled: boolean;
  check?: SourceCheck;
  unavailable: boolean;
}) {
  if (!enabled) return <span className="signal">已暂停自检</span>;
  if (!check || check.state === "disabled") {
    return <span>{unavailable ? "自检状态未读取" : "等待自检记录"}</span>;
  }
  const problem = check.state === "failed" || check.state === "stale";
  const recovered = check.state === "healthy" && check.recovered_at;
  return (
    <>
      <span
        className={
          "signal " +
          (problem ? "warn" : check.state === "healthy" ? "good" : "")
        }
      >
        {recovered ? "已恢复" : labels[check.state]}
      </span>
      {(problem || check.state === "pending") && check.reason && (
        <small>
          {check.state === "failed"
            ? describeFeedError(check.reason)
            : check.reason}
        </small>
      )}
      {problem && check.issue_since && (
        <small>
          异常始于 <CheckedTime at={check.issue_since} />
        </small>
      )}
      {recovered && (
        <small>
          恢复于 <CheckedTime at={recovered} />
        </small>
      )}
      {check.probe_state !== "none" && (
        <small>
          {check.probe_state === "queued" ? "复查已排队" : "等待复查"}
          {check.next_probe_at && (
            <>
              {" "}
              · <CheckedTime at={check.next_probe_at} />
            </>
          )}
        </small>
      )}
    </>
  );
}
