import { useEffect, useRef, useState, type FormEvent } from "react";
import { KeyRound, ShieldCheck } from "lucide-react";
import { api, Section, stamp, State, useCommand, useData } from "./shared";

export type Service = "openai" | "bark";
export interface Connection {
  base_url: string;
  configured: boolean;
  source: string;
  sources: string[];
  masked?: string;
  last_test_at?: string;
  status: string;
  message?: string;
}
export type Connections = Record<Service, Connection>;
const services = {
  openai: {
    title: "OpenAI API 连接",
    field: "API Key",
    official: "https://api.openai.com/v1",
  },
  bark: {
    title: "Bark 设备连接",
    field: "设备 Key 或完整推送地址",
    official: "https://api.day.app",
  },
};
const statusNames: Record<string, string> = {
  ok: "连接验证通过",
  success: "连接验证通过",
  verified: "已验证",
  failed: "连接异常",
  error: "连接异常",
  untested: "尚待验证",
  not_tested: "尚待验证",
  pending: "尚待验证",
  configured: "已配置",
  missing: "未配置",
  local_valid: "本机配置已验证",
  unconfigured: "未配置",
  unchecked: "尚待验证",
  unverified: "尚待验证",
  local_checked: "本机配置已验证",
};
const sourceNames: Record<string, string> = {
  credential_manager: "Windows 凭据管理器",
  windows: "Windows 凭据管理器",
  vault: "Windows 凭据管理器",
  environment: "环境变量",
  process_env: "进程环境变量",
  user_env: "Windows 用户环境变量",
  dotenv: "私有配置文件",
  env_file: "私有配置文件",
  none: "未配置",
};

export function ConnectionPanel({
  service,
  onChange,
}: {
  service: Service;
  onChange?: () => void;
}) {
  const state = useData<Connections>("/connections");
  if (!state.data)
    return (
      <State error={state.error} loading={!state.error} retry={state.refresh} />
    );
  const cfg = state.data[service];
  return (
    <ConnectionEditor
      key={service}
      service={service}
      cfg={cfg}
      refresh={() => {
        state.refresh();
        onChange?.();
      }}
    />
  );
}

function ConnectionEditor({
  service,
  cfg,
  refresh,
}: {
  service: Service;
  cfg: Connection;
  refresh: () => void;
}) {
  const meta = services[service];
  const input = useRef<HTMLInputElement>(null);
  const [endpoint, setEndpoint] = useState(cfg.base_url || meta.official);
  const [confirmEndpoint, setConfirmEndpoint] = useState(false),
    [remove, setRemove] = useState(false);
  const [barkOrigin, setBarkOrigin] = useState("");
  const cmd = useCommand();
  const base = "/connections/" + service;
  useEffect(() => {
    setEndpoint(cfg.base_url || meta.official);
  }, [cfg.base_url, meta.official]);
  const thirdParty =
    (barkOrigin || endpoint.trim()).replace(/\/+$/, "") !== meta.official;
  let hostLabel = "所填写的第三方服务";
  try {
    hostLabel = new URL(barkOrigin || endpoint).origin;
  } catch {}
  useEffect(() => {
    setConfirmEndpoint(false);
  }, [endpoint, barkOrigin]);
  function readBarkOrigin(value: string) {
    if (service !== "bark" || !/^https?:\/\//i.test(value)) return "";
    try {
      const u = new URL(value);
      const path = u.pathname
        .replace(/\/+$/, "")
        .split("/")
        .slice(0, -1)
        .join("/");
      return u.origin + path;
    } catch {
      return "";
    }
  }
  async function save(e: FormEvent) {
    e.preventDefault();
    await cmd.run(async () => {
      const key = input.current?.value.trim() || "";
      if (!key) throw Error("请重新输入要保存的" + meta.field + "。");
      let base_url = endpoint.trim(),
        secret = key;
      if (service === "bark" && /^https?:\/\//i.test(key)) {
        let url: URL;
        try {
          url = new URL(key);
        } catch {
          throw Error("请检查 Bark 应用提供的 HTTPS 地址。");
        }
        const parts = url.pathname.split("/").filter(Boolean);
        if (
          url.protocol !== "https:" ||
          url.username ||
          url.password ||
          url.search ||
          url.hash ||
          parts.length < 1
        )
          throw Error("请粘贴只含服务器地址和设备 Key 的 HTTPS 推送地址。");
        const embedded =
          url.origin +
          (parts.length > 1 ? "/" + parts.slice(0, -1).join("/") : "");
        if (
          endpoint.trim().replace(/\/+$/, "") !== meta.official &&
          endpoint.trim().replace(/\/+$/, "") !== embedded
        )
          throw Error("完整推送地址与填写的服务器地址不一致，请核对后保存。");
        base_url = embedded;
        secret = parts[parts.length - 1];
      }
      if (base_url.replace(/\/+$/, "") !== meta.official && !confirmEndpoint)
        throw Error("请先确认自定义服务地址。");
      await api(base, "PUT", {
        base_url,
        key: secret,
        confirm_third_party: confirmEndpoint,
      });
      if (input.current) input.current.value = "";
      setBarkOrigin("");
      setConfirmEndpoint(false);
      refresh();
    }, "凭据已保存，设置已生效");
  }
  return (
    <Section title={meta.title}>
      <div className="connection-status">
        <ShieldCheck size={18} />
        <div>
          <strong>{cfg.configured ? "凭据已配置" : "尚未配置凭据"}</strong>
          <small>
            {cfg.configured
              ? [sourceNames[cfg.source] || cfg.source, cfg.masked]
                  .filter(Boolean)
                  .join(" · ")
              : cfg.source && cfg.source !== "未配置" && cfg.source !== "none"
                ? sourceNames[cfg.source] || cfg.source
                : "可继续使用本地新闻采集与阅读"}
          </small>
        </div>
        {cfg.configured && (
          <span>{statusNames[cfg.status] || cfg.status || "尚待验证"}</span>
        )}
      </div>
      {cfg.sources?.length > 1 && (
        <p className="hint">
          检测到多个配置来源，按优先顺序使用：
          {cfg.sources.map((s) => sourceNames[s] || s).join(" → ")}。
        </p>
      )}
      <form className="connection-form" onSubmit={save} autoComplete="off">
        <div className="form-grid">
          <label>
            {service === "openai" ? "API 服务地址" : "Bark 服务地址"}
            <input
              value={endpoint}
              type="url"
              required
              onChange={(e) => setEndpoint(e.target.value)}
              autoComplete="off"
            />
          </label>
          <label>
            {meta.field}
            <input
              ref={input}
              type="password"
              required
              autoComplete="new-password"
              spellCheck={false}
              onChange={(e) => setBarkOrigin(readBarkOrigin(e.target.value))}
              placeholder={
                cfg.configured
                  ? "重新输入可更换现有凭据"
                  : "在此输入，仅提交给本机服务"
              }
            />
          </label>
        </div>
        {thirdParty && (
          <div className="confirm">
            <label>
              <input
                type="checkbox"
                required
                checked={confirmEndpoint}
                onChange={(e) => setConfirmEndpoint(e.target.checked)}
              />
              我授权将本次输入的凭据发送到 {hostLabel}。
            </label>
          </div>
        )}
        <div className="actions">
          <button className="primary" disabled={cmd.busy}>
            <KeyRound size={15} />
            {cfg.configured ? "更换密钥" : "保存密钥"}
          </button>
          <button
            type="button"
            disabled={cmd.busy || !cfg.configured}
            onClick={() =>
              cmd.run(
                async () => {
                  try {
                    await api(base + "/test", "POST", {});
                  } finally {
                    refresh();
                  }
                },
                service === "openai"
                  ? "连接测试已完成，请查看连接状态"
                  : "本机配置检查已完成",
              )
            }
          >
            {service === "openai" ? "测试连接" : "检查本机配置"}
          </button>
          {cfg.configured && (
            <button
              type="button"
              onClick={() => setRemove(true)}
              disabled={cmd.busy}
            >
              删除密钥
            </button>
          )}
        </div>
      </form>
      {remove && (
        <div className="confirm">
          <strong>
            删除本机保存的{service === "openai" ? " API Key" : "设备 Key"}？
          </strong>
          <button onClick={() => setRemove(false)}>取消</button>
          <button
            className="danger"
            disabled={cmd.busy}
            onClick={() =>
              cmd.run(async () => {
                await api(base, "DELETE");
                if (input.current) input.current.value = "";
                setRemove(false);
                refresh();
              }, "凭据已删除")
            }
          >
            确认删除密钥
          </button>
        </div>
      )}
      {cmd.feedback}
      <p className="hint">
        {service === "openai"
          ? "测试连接只核查模型目录。保存凭据后，仍需单独授权付费分析。"
          : "本机检查不会发出通知。发送测试需单独确认，手机收到后可回填收件记录。"}
      </p>
      {cfg.last_test_at && (
        <p className="hint">
          上次检查 {stamp(cfg.last_test_at, "full")} ·{" "}
          {cfg.message || statusNames[cfg.status] || cfg.status}
        </p>
      )}
      {service === "bark" && (
        <details className="panel">
          <summary>iPhone 配置步骤</summary>
          <ol className="setup-steps">
            <li>在 iPhone 安装 Bark，首次打开时允许通知。</li>
            <li>复制 Bark 首页的服务器与设备 Key，在上方保存。</li>
            <li>
              点击「测试推送」并确认发送一条通知，随后检查手机。自动推送可保持关闭。
            </li>
            <li>
              手机收到后，回到投递记录确认收件；未收到可检查专注模式与系统通知权限。
            </li>
          </ol>
        </details>
      )}
    </Section>
  );
}
