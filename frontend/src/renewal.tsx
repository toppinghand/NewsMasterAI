import { useEffect, useState, type FormEvent } from "react";
import { api, money, State, useCommand } from "./shared";

export interface Renewal {
  due: boolean;
  start: string;
  end: string;
  previous_limit_usd: number;
  suggested_grant_usd?: number;
  regular_usd: number;
  reserve_usd: number;
  regular_weight?: number;
  reserve_weight?: number;
  buffer_usd: number;
  anchor_day: number;
  skipped_cycles: number;
  token: string;
}

// 自然日由北京时间决定。页面在后台时浏览器可能暂停定时器。
function useRenewalRefresh(refresh: () => void) {
  useEffect(() => {
    const dayMs = 86_400_000;
    let timer: number;
    function schedule() {
      const toMidnight = dayMs - ((Date.now() + 8 * 3_600_000) % dayMs);
      timer = window.setTimeout(() => {
        refresh();
        schedule();
      }, toMidnight + 100);
    }
    function resume() {
      if (document.visibilityState === "visible") {
        window.clearTimeout(timer);
        refresh();
        schedule();
      }
    }
    schedule();
    document.addEventListener("visibilitychange", resume);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", resume);
    };
  }, [refresh]);
}

function amountInCents(value: string) {
  if (!/^(?:\d+(?:\.\d{0,2})?|\.\d{1,2})$/.test(value)) return null;
  const cents = Math.round(Number(value) * 100);
  return Number.isSafeInteger(cents) && cents <= 100_000_000 ? cents : null;
}

type Confirmation = {
  token: string;
  grant_usd: number;
  remaining_usd?: number;
};
function RenewalDetails({
  draft,
  blocked,
  confirm,
}: {
  draft: Renewal;
  blocked: boolean;
  confirm: (body: Confirmation) => void;
}) {
  const suggested = String(
    draft.suggested_grant_usd ?? draft.previous_limit_usd,
  );
  const [grant, setGrant] = useState(() =>
      amountInCents(suggested) === null ? "" : suggested,
    ),
    [remaining, setRemaining] = useState(""),
    [adjusted, setAdjusted] = useState(false);
  const grantCents = amountInCents(grant),
    remainingCents = amountInCents(remaining);
  const bufferCents = Math.round(draft.buffer_usd * 100);
  const canSubmit =
    grantCents !== null &&
    grantCents > 0 &&
    (!adjusted || (remainingCents !== null && remainingCents <= grantCents));
  const regular = draft.regular_weight ?? draft.regular_usd;
  const reserve = draft.reserve_weight ?? draft.reserve_usd;
  const regularRatio =
    regular + reserve > 0 ? regular / (regular + reserve) : 65 / 95;
  const pct = (n: number) =>
    n.toLocaleString("zh-CN", { style: "percent", maximumFractionDigits: 2 });
  const pool =
    grantCents === null ? null : Math.max(0, grantCents - bufferCents);
  const raw = (pool ?? 0) * regularRatio;
  const regularCents = Math.round(raw + Number.EPSILON * Math.max(1, raw) * 2);
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!canSubmit || blocked || grantCents === null) return;
    confirm({
      token: draft.token,
      grant_usd: grantCents / 100,
      ...(adjusted && remainingCents !== null
        ? { remaining_usd: remainingCents / 100 }
        : {}),
    });
  }
  return (
    <>
      <p className="renewal-period">
        <strong>{draft.start}</strong>
        <span>至</span>
        <strong>{draft.end}</strong>
        <small>北京时间，结束日不含</small>
      </p>
      <p className="hint">
        每月按 {draft.anchor_day} 日对齐，遇短月取月末。先预留{" "}
        {money(draft.buffer_usd)} 安全缓冲，其余按常规分析 {pct(regularRatio)}
        、突发储备 {pct(1 - regularRatio)} 分配。
      </p>
      {draft.skipped_cycles > 0 && (
        <p className="hint">
          已跳过 {draft.skipped_cycles} 个过期账期，本次只核对上述账期。
        </p>
      )}
      {draft.due ? (
        <form className="renewal-form" onSubmit={submit}>
          <p>
            {amountInCents(suggested) === null
              ? "请按平台记录填写本期实际到账金额。"
              : "金额已按上期额度预填，请核对平台实际到账。如有折算，请修改金额。"}
            确认只更新本机预算，自动付费分析沿用已有开关。
            {draft.suggested_grant_usd != null &&
              draft.suggested_grant_usd !== draft.previous_limit_usd &&
              "上期限额 " +
                money(draft.previous_limit_usd, true) +
                "，已向下取整到美分。"}
          </p>
          <div className="form-grid">
            <label>
              本期实际到账（美元）
              <input
                required
                type="number"
                inputMode="decimal"
                min=".01"
                max="1000000"
                step=".01"
                value={grant}
                onChange={(e) => setGrant(e.target.value)}
                placeholder="按平台到账记录填写"
              />
            </label>
          </div>
          {grantCents === 0 ? (
            <p className="hint">尚未到账可保留草稿，到账后再确认。</p>
          ) : (
            grant !== "" &&
            grantCents === null && (
              <p className="warn">
                请输入 $0.01 至 $1,000,000.00，最多两位小数。
              </p>
            )
          )}
          <label className="consent-line">
            <input
              type="checkbox"
              checked={adjusted}
              onChange={(e) => {
                setAdjusted(e.target.checked);
                setRemaining("");
              }}
            />
            本期额度已使用，填写平台实际剩余余额
          </label>
          {adjusted && (
            <div className="form-grid">
              <label>
                实际剩余余额（美元）
                <input
                  required
                  type="number"
                  inputMode="decimal"
                  min="0"
                  max={grantCents === null ? undefined : grantCents / 100}
                  step=".01"
                  value={remaining}
                  onChange={(e) => setRemaining(e.target.value)}
                  placeholder="可填 0，最高为本期到账金额"
                />
              </label>
            </div>
          )}
          {adjusted &&
            remaining !== "" &&
            (remainingCents === null ||
              (grantCents !== null && remainingCents > grantCents)) && (
              <p className="warn">
                剩余余额须在 0 与实际到账金额之间，最多两位小数。
              </p>
            )}
          {grantCents !== null && grantCents > 0 && pool !== null && (
            <p className="hint">
              {grantCents < bufferCents
                ? "本期到账不足 " +
                  money(draft.buffer_usd) +
                  "，将全部保留，常规与储备可用预算均为 $0.00。"
                : "按本次到账预计分配，常规分析 " +
                  money(regularCents / 100) +
                  "，突发储备 " +
                  money((pool - regularCents) / 100) +
                  "，安全缓冲 " +
                  money(draft.buffer_usd) +
                  "。"}
            </p>
          )}
          <button className="primary" disabled={blocked || !canSubmit}>
            确认到账并启用本期预算
          </button>
        </form>
      ) : (
        <p className="hint">
          按当前账期 {money(draft.previous_limit_usd)} 估算，常规分析{" "}
          {money(draft.regular_usd)}，突发储备 {money(draft.reserve_usd)}
          。到期后按平台实际到账金额确认，草稿不会增加当前可用预算。
        </p>
      )}
    </>
  );
}

export function BudgetRenewal({
  draft,
  error,
  refresh,
}: {
  draft?: Renewal;
  error?: string;
  refresh: () => void;
}) {
  useRenewalRefresh(refresh);
  const cmd = useCommand(),
    [lockedDraft, setLockedDraft] = useState<Renewal>();
  async function confirm(body: Confirmation) {
    if (!draft || !draft.due || draft === lockedDraft) return;
    await cmd.run(async () => {
      setLockedDraft(draft);
      try {
        await api("/budget/renewal/confirm", "POST", body);
      } catch (error) {
        const detail =
          error instanceof Error ? error.message : "未收到确认结果";
        throw Error(
          detail +
            "。已请求重新读取本机账期。请先核对当前账期和可用额度，再决定是否重新提交。",
        );
      } finally {
        refresh();
      }
    }, "到账确认已处理，请查看当前账期及可用预算。");
  }
  return (
    <section
      className={"panel renewal-panel" + (draft?.due ? " renewal-due" : "")}
      aria-label="预算续期"
    >
      <div className="renewal-heading">
        <h2>
          {!draft ? "预算续期" : draft.due ? "本期到账待确认" : "下期预算预览"}
        </h2>
        <button type="button" onClick={refresh} disabled={cmd.busy}>
          刷新草稿
        </button>
      </div>
      {error ? (
        <State error={error} retry={refresh} />
      ) : !draft ? (
        <State loading />
      ) : (
        <RenewalDetails
          key={draft.token}
          draft={draft}
          blocked={cmd.busy || draft === lockedDraft}
          confirm={confirm}
        />
      )}
      {cmd.feedback}
      {cmd.message.includes("本机连接设置") && (
        <a className="text-link" href="#/settings">
          前往系统设置
        </a>
      )}
    </section>
  );
}
