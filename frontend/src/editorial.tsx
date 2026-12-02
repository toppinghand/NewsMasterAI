import { useState } from "react";
import {
  api,
  go,
  Section,
  stamp,
  State,
  useCommand,
  useData,
  type Article,
} from "./shared";

type Edit = {
  id: number;
  action: string;
  reason: string;
  created_at: string;
  undone_at?: string;
};
export function EditorialTools({
  eventId,
  articles,
  history,
  refresh,
}: {
  eventId: number;
  articles: Article[];
  history: Edit[];
  refresh: () => void;
}) {
  const [action, setAction] = useState("merge"),
    [other, setOther] = useState(""),
    [picked, setPicked] = useState<number[]>([]),
    [reason, setReason] = useState(""),
    [confirm, setConfirm] = useState(false),
    [undo, setUndo] = useState(0);
  const cmd = useCommand();
  const possible =
    reason.trim() &&
    (undo ||
      (action === "merge"
        ? Number.isSafeInteger(Number(other)) &&
          Number(other) > 0 &&
          Number(other) !== eventId
        : picked.length > 0 && picked.length < articles.length));
  return (
    <details className="panel">
      <summary>编辑事件归属与历史</summary>
      <div className="form-content">
        <p className="hint">
          当前事件编号 {eventId}
          。合并将两组报道归入一个事件；拆分会将选定报道移入新档案。编辑会保存理由和操作记录。
        </p>
        <div className="form-grid">
          <label>
            操作
            <select
              value={undo ? "undo" : action}
              onChange={(e) => {
                setUndo(0);
                setAction(e.target.value);
                setConfirm(false);
              }}
            >
              <option value="merge">合并其他事件到本事件</option>
              <option value="split">拆分选定报道</option>
              {undo > 0 && <option value="undo">撤销编辑 {undo}</option>}
            </select>
          </label>
          {!undo && action === "merge" && (
            <label>
              待合并事件编号
              <input
                type="number"
                min="1"
                value={other}
                onChange={(e) => {
                  setOther(e.target.value);
                  setConfirm(false);
                }}
              />
            </label>
          )}
        </div>
        {!undo && action === "split" && (
          <fieldset>
            <legend>移到新事件的报道</legend>
            {articles.map((a) => (
              <label className="consent-line" key={a.id}>
                <input
                  type="checkbox"
                  checked={picked.includes(a.id)}
                  onChange={(e) => {
                    setPicked(
                      e.target.checked
                        ? [...picked, a.id]
                        : picked.filter((id) => id !== a.id),
                    );
                    setConfirm(false);
                  }}
                />
                {a.source_name} · {a.title}
              </label>
            ))}
          </fieldset>
        )}
        <label className="reason-field">
          编辑理由
          <input
            value={reason}
            maxLength={300}
            onChange={(e) => {
              setReason(e.target.value);
              setConfirm(false);
            }}
            placeholder="说明支持本次变更的事实"
          />
        </label>
        <button
          disabled={!possible || cmd.busy}
          onClick={() => setConfirm(true)}
        >
          复核本次编辑
        </button>
        {confirm && (
          <div className="confirm">
            <strong>
              {undo
                ? "撤销所选归属编辑"
                : action === "merge"
                  ? "将事件 " + other + " 合并到 " + eventId
                  : "从本事件拆分 " + picked.length + " 篇报道"}
              ？
            </strong>
            <button onClick={() => setConfirm(false)}>返回修改</button>
            <button
              className="primary"
              disabled={cmd.busy || !possible}
              onClick={() =>
                cmd.run(async () => {
                  const changed = await api<{
                    event_id: number;
                    other_id?: number;
                  }>(
                    undo
                      ? "/event-edits/" + undo + "/undo"
                      : "/events/" + eventId + "/" + action,
                    "POST",
                    undo
                      ? { reason: reason.trim() }
                      : action === "merge"
                        ? { other_id: Number(other), reason: reason.trim() }
                        : { article_ids: picked, reason: reason.trim() },
                  );
                  setConfirm(false);
                  setUndo(0);
                  setReason("");
                  setOther("");
                  setPicked([]);
                  if (changed.event_id && changed.event_id !== eventId)
                    go("/event/" + changed.event_id);
                  else refresh();
                }, "事件归属已更新")
              }
            >
              确认写入
            </button>
          </div>
        )}
        {cmd.feedback}
        {history.length > 0 && (
          <ol className="editorial-history">
            {history.map((h) => (
              <li key={h.id}>
                <strong>
                  {h.action === "merge" ? "合并" : "拆分"} ·{" "}
                  {stamp(h.created_at, "full")}
                </strong>
                <p>{h.reason}</p>
                {h.undone_at ? (
                  <small>已撤销 · {stamp(h.undone_at, "full")}</small>
                ) : (
                  <button
                    onClick={() => {
                      setUndo(h.id);
                      setReason("");
                      setConfirm(false);
                    }}
                  >
                    准备撤销此编辑
                  </button>
                )}
              </li>
            ))}
          </ol>
        )}
      </div>
    </details>
  );
}

type Quality = {
  id: number;
  name: string;
  attempts: number;
  successes: number;
  success_rate: number | null;
  latest_published_at?: string;
  median_lag_hours: number | null;
  articles: number;
  duplicate_ratio: number | null;
  attributed_original_ratio: number | null;
  mean_score: number | null;
  regions: string[] | Record<string, number>;
  channels: string[] | Record<string, number>;
};
const percent = (value: number | null) =>
  value == null ? "—" : (100 * value).toFixed(1) + "%";
const coverage = (d: Quality["regions"]) =>
  Array.isArray(d) ? d.join("、") : Object.keys(d || {}).join("、");
export function SourceQuality() {
  const [open, setOpen] = useState(false),
    state = useData<{ days: number; items: Quality[] }>(
      open ? "/sources/quality?days=30" : null,
    );
  return (
    <details className="panel" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>近 30 天来源质量</summary>
      {open && (
        <div className="form-content">
          <p className="hint">
            成功率按留存的请求统计；原创归属和重复比例只反映已采样报道。缺少观测时显示“—”。
          </p>
          {state.error ? (
            <State error={state.error} retry={state.refresh} />
          ) : !state.data ? (
            <State loading />
          ) : (
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>新闻源</th>
                    <th>成功 / 尝试</th>
                    <th>访问成功率</th>
                    <th>中位延迟</th>
                    <th>重复率</th>
                    <th>已识别原创率</th>
                    <th>平均重要性</th>
                    <th>最近发布 / 地区与频道</th>
                  </tr>
                </thead>
                <tbody>
                  {state.data.items.map((r) => (
                    <tr key={r.id}>
                      <td>{r.name}</td>
                      <td>
                        {r.successes}/{r.attempts}
                      </td>
                      <td>{percent(r.success_rate)}</td>
                      <td>
                        {r.median_lag_hours == null
                          ? "—"
                          : r.median_lag_hours.toFixed(1) + " 小时"}
                      </td>
                      <td>{percent(r.duplicate_ratio)}</td>
                      <td>{percent(r.attributed_original_ratio)}</td>
                      <td>
                        {r.mean_score == null ? "—" : r.mean_score.toFixed(1)}
                      </td>
                      <td>
                        {stamp(r.latest_published_at)}
                        <small>
                          {coverage(r.regions)} {coverage(r.channels)}
                        </small>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </details>
  );
}

type ObservedField = keyof typeof observedLabels;
type Obs = {
  hours: number;
  status: string;
  observed_hours: number;
  coverage_pct: number;
  start: string;
  end: string;
  summary: Partial<Record<ObservedField, number | null>> & {
    model_calls?: Record<string, number>;
  };
  daily: unknown[];
};
const observedLabels = {
  articles: "新增报道",
  events: "新增事件",
  source_success_pct: "来源成功率（%）",
  collection_delay_seconds: "采集延迟（秒）",
  processing_delay_seconds: "处理延迟（秒）",
  ai_success_pct: "AI 成功率（%）",
  cost_usd: "本机已结算费用估算（美元）",
  held_usd: "已预留、待核对费用（美元）",
  budget_holds: "预算暂停次数",
  notification_accepted: "服务端接收",
  notification_device_confirmed: "用户已确认手机收件",
  notification_uncertain: "送达状态不明",
  notification_failed: "通知失败",
  duplicate_analysis: "重复分析",
  duplicate_notifications: "重复通知",
  queue_pending: "等待任务",
  db_bytes: "数据库大小（字节）",
  cpu_pct: "CPU（%）",
  rss_mib: "内存（MiB）",
  restarts: "服务重启",
  recoveries: "异常恢复",
};
export function Observations() {
  const [hours, setHours] = useState("24"),
    state = useData<Obs>("/observations?hours=" + hours),
    d = state.data;
  return (
    <Section title="长期运行观察">
      <div className="action-row">
        <label>
          观察窗口{" "}
          <select value={hours} onChange={(e) => setHours(e.target.value)}>
            <option value="24">24 小时</option>
            <option value="72">72 小时</option>
            <option value="168">7 天</option>
          </select>
        </label>
        <button onClick={state.refresh}>刷新观察</button>
      </div>
      {state.error ? (
        <State error={state.error} retry={state.refresh} />
      ) : !d ? (
        <State loading />
      ) : (
        <>
          <p>
            <b>
              {(
                {
                  collecting: "观察进行中",
                  complete: "已完成窗口观察",
                  gaps: "窗口中存在采样中断",
                } as Record<string, string>
              )[d.status] || d.status}
            </b>{" "}
            · 覆盖 {d.coverage_pct?.toFixed(1) ?? "—"}% · 已观察{" "}
            {d.observed_hours?.toFixed(2) ?? "—"} 小时
          </p>
          <p className="hint">
            北京时间 {stamp(d.start, "full")} 至 {stamp(d.end, "full")}
            。工作机断电或断网时，本机无法主动发出故障提醒。
          </p>
          <details className="panel">
            <summary>查看观测指标</summary>
            <div className="form-content">
              <dl className="kv">
                {Object.entries(observedLabels).map(([k, t]) => (
                  <div key={k}>
                    <dt>{t}</dt>
                    <dd>
                      {d.summary?.[k as ObservedField]?.toLocaleString(
                        "zh-CN",
                        { maximumFractionDigits: 6 },
                      ) ?? "尚无观测"}
                    </dd>
                  </div>
                ))}
              </dl>
              <h3>各模型调用次数</h3>
              {Object.keys(d.summary?.model_calls || {}).length ? (
                <dl className="kv">
                  {Object.entries(d.summary.model_calls || {}).map(
                    ([model, count]) => (
                      <div key={model}>
                        <dt>{model}</dt>
                        <dd>{count.toLocaleString("zh-CN")} 次</dd>
                      </div>
                    ),
                  )}
                </dl>
              ) : (
                <p className="hint">本窗口暂无模型调用记录。</p>
              )}
            </div>
          </details>
          <button
            onClick={() => {
              const file = new Blob([JSON.stringify(d, null, 2)], {
                type: "application/json",
              });
              const a = document.createElement("a");
              a.href = URL.createObjectURL(file);
              a.download = "newsmaster-observation-" + hours + "h.json";
              a.click();
              setTimeout(() => URL.revokeObjectURL(a.href), 1000);
            }}
          >
            导出本期观测报告
          </button>
        </>
      )}
    </Section>
  );
}
