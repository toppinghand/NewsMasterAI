import { Component, useEffect, useRef, useState, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import {
  Bookmark,
  Check,
  ChevronDown,
  ChevronUp,
  Moon,
  Search,
  Settings2,
  Sun,
  X,
} from "lucide-react";
import { address, go, State, useRoute } from "./shared";
import { Detail, DigestEvent, Digests, Home, Listing } from "./reader";
import { Operations, Settings, Sources, Tracking } from "./manage";
import { BudgetPage, Notifications } from "./paid";
import { Onboarding, SetupInvite } from "./onboarding";
import "./style.css";

const primary = [
  ["/", "全球要闻"],
  ["/ai", "AI 情报"],
  ["/channels", "新闻频道"],
  ["/events", "事件追踪"],
  ["/digests", "每日简报"],
  ["/tracking", "自定义追踪"],
  ["/library", "知识库"],
];
const administration = [
  ["/sources", "新闻源管理"],
  ["/budget", "API 费用中心"],
  ["/notifications", "通知中心"],
  ["/ops", "系统运维"],
  ["/settings", "系统设置"],
  ["/onboarding", "首次使用向导"],
];
const themeKey = "newsmaster-theme";
function initialTheme() {
  try {
    return (
      localStorage.getItem(themeKey) ||
      (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light")
    );
  } catch {
    return "light";
  }
}
function Shell() {
  const route = useRoute(),
    { path, params } = route,
    [theme, setTheme] = useState(initialTheme),
    [admin, setAdmin] = useState(false),
    [search, setSearch] = useState(false),
    [query, setQuery] = useState(""),
    menu = useRef<HTMLDivElement>(null),
    sections = useRef<HTMLDetailsElement>(null),
    trigger = useRef<HTMLButtonElement>(null),
    searchButton = useRef<HTMLButtonElement>(null),
    searchField = useRef<HTMLInputElement>(null);
  const family = "/" + (path.split("/")[1] || ""),
    active = family === "/event" ? "/events" : family,
    mobileSection =
      active === "/ai" || active === "/digests"
        ? undefined
        : primary.find(([v]) => v === active)?.[1],
    adminActive = administration.some(([v]) => v === active);
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try {
      localStorage.setItem(themeKey, theme);
    } catch {}
  }, [theme]);
  useEffect(() => {
    setAdmin(false);
    setSearch(false);
    if (sections.current) sections.current.open = false;
    const title =
      [...primary, ...administration].find(([v]) => v === active)?.[1] ||
      "新闻详情";
    document.title = title + " · NewsMasterAI";
    window.scrollTo(0, 0);
  }, [route.hash, active]);
  useEffect(() => {
    if (search) searchField.current?.focus();
  }, [search]);
  useEffect(() => {
    function esc(e: KeyboardEvent) {
      if (e.key === "Escape") {
        if (sections.current?.open) {
          sections.current.open = false;
          sections.current.querySelector("summary")?.focus();
        }
        if (admin) {
          setAdmin(false);
          trigger.current?.focus();
        }
        if (search) {
          setSearch(false);
          searchButton.current?.focus();
        }
      }
      if (
        e.key === "/" &&
        !e.altKey &&
        !e.ctrlKey &&
        !e.metaKey &&
        !["INPUT", "SELECT", "TEXTAREA"].includes(
          (e.target as HTMLElement).tagName,
        )
      ) {
        e.preventDefault();
        setSearch(true);
      }
    }
    function outer(e: PointerEvent) {
      if (sections.current && !sections.current.contains(e.target as Node))
        sections.current.open = false;
      if (menu.current && !menu.current.contains(e.target as Node))
        setAdmin(false);
    }
    document.addEventListener("keydown", esc);
    document.addEventListener("pointerdown", outer);
    return () => {
      document.removeEventListener("keydown", esc);
      document.removeEventListener("pointerdown", outer);
    };
  }, [admin, search]);
  let page: ReactNode;
  if (path === "/") page = <Home setup={<SetupInvite />} />;
  else if (path === "/onboarding") page = <Onboarding />;
  else if (["/ai", "/channels", "/library", "/events"].includes(path))
    page = (
      <Listing
        view={path.slice(1) as "ai" | "channels" | "library" | "events"}
        params={params}
      />
    );
  else if (/^\/event\/\d+$/.test(path))
    page = params.has("article") ? (
      <DigestEvent
        articleId={Number(params.get("article"))}
        tab={params.get("tab") || "overview"}
      />
    ) : (
      <Detail
        id={Number(path.split("/")[2])}
        tab={params.get("tab") || "overview"}
      />
    );
  else if (/^\/digests(?:\/\d+)?$/.test(path))
    page = <Digests selected={Number(path.split("/")[2]) || 0} />;
  else if (path === "/tracking") {
    const ruleId = params.get("rule");
    const keyword =
      ruleId === null ? (params.get("keyword") || "").trim().slice(0, 80) : "";
    page = <Tracking key={route.hash} keyword={keyword} ruleId={ruleId} />;
  } else if (path === "/sources") page = <Sources />;
  else if (path === "/budget") page = <BudgetPage />;
  else if (path === "/notifications") page = <Notifications />;
  else if (path === "/ops")
    page = <Operations key={route.hash} job={params.get("job") || ""} />;
  else if (path === "/settings") page = <Settings />;
  else
    page = (
      <State title="页面不存在">
        <a href="#/">返回全球要闻</a>
      </State>
    );
  const date = new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "long",
    day: "numeric",
    weekday: "long",
  }).format(new Date());
  return (
    <>
      <a
        className="skip"
        href="#content"
        onClick={(e) => {
          e.preventDefault();
          document.getElementById("content")?.focus();
        }}
      >
        跳至正文
      </a>
      <header>
        <div className="shell mast">
          <a className="brand" href="#/" aria-label="NewsMasterAI 首页">
            <span className="brand-mark" aria-hidden="true">
              <i />
              <i />
              <i />
            </span>
            <span>
              NewsMaster<span className="brand-ai">AI</span>
            </span>
          </a>
          <div className="mast-tools">
            <div className="dateline">
              <time>{date}</time>
              <span>
                <i />
                本机工作台
              </span>
            </div>
            <div className="tools">
              <button
                ref={searchButton}
                className={"icon " + (search ? "on" : "")}
                aria-label="全站搜索"
                aria-expanded={search}
                title="搜索（/）"
                onClick={() => {
                  setSearch(!search);
                  setAdmin(false);
                }}
              >
                <Search size={18} />
              </button>
              <a
                href="#/library?tab=saved"
                aria-label="我的收藏"
                title="我的收藏"
                className="icon"
              >
                <Bookmark size={18} />
              </a>
              <button
                className="icon"
                aria-label={theme === "dark" ? "切换浅色模式" : "切换深色模式"}
                title={theme === "dark" ? "切换浅色模式" : "切换深色模式"}
                onClick={() => setTheme(theme === "dark" ? "light" : "dark")}
              >
                {theme === "dark" ? <Sun size={18} /> : <Moon size={18} />}
              </button>
            </div>
          </div>
        </div>
        {search && (
          <form
            className="global-search shell"
            onSubmit={(e) => {
              e.preventDefault();
              go(address("/library", { q: query.trim() }));
              setSearch(false);
            }}
          >
            <Search size={17} />
            <input
              ref={searchField}
              aria-label="全站搜索关键词"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索已采集的报道、实体或主题"
            />
            <button type="submit">搜索</button>
            <button
              type="button"
              aria-label="关闭搜索"
              onClick={() => {
                setSearch(false);
                searchButton.current?.focus();
              }}
            >
              <X size={15} />
            </button>
          </form>
        )}
        <div className="navbar">
          <div className="shell nav-inner">
            <div className="mobile-nav" role="navigation" aria-label="新闻栏目">
              <details className="mobile-sections" ref={sections}>
                <summary
                  className={mobileSection ? "current" : undefined}
                  aria-label={
                    mobileSection
                      ? "切换新闻栏目，当前为" + mobileSection
                      : "新闻栏目"
                  }
                >
                  {mobileSection || "新闻栏目"} <ChevronDown size={13} />
                </summary>
                <div className="menu">
                  {primary.map(([v, t]) => (
                    <a
                      key={v}
                      href={"#" + v}
                      aria-current={active === v ? "page" : undefined}
                      onClick={() => {
                        if (sections.current) sections.current.open = false;
                      }}
                    >
                      {t}
                      {active === v && <Check size={14} />}
                    </a>
                  ))}
                </div>
              </details>
              <a
                href="#/ai"
                aria-current={active === "/ai" ? "page" : undefined}
              >
                AI 情报
              </a>
              <a
                href="#/digests"
                aria-current={active === "/digests" ? "page" : undefined}
              >
                每日简报
              </a>
            </div>
            <nav className="wide-nav" aria-label="新闻栏目">
              {primary.map(([v, t]) => (
                <a
                  className={active === v ? "current" : ""}
                  aria-current={active === v ? "page" : undefined}
                  href={"#" + v}
                  key={v}
                >
                  {t}
                </a>
              ))}
            </nav>
            <div className="manage-nav" ref={menu}>
              <button
                ref={trigger}
                aria-expanded={admin}
                aria-controls="manage-menu"
                className={"menu-trigger " + (admin || adminActive ? "on" : "")}
                onClick={() => setAdmin(!admin)}
              >
                <Settings2 size={15} />
                管理
                <ChevronDown size={13} />
              </button>
              {admin && (
                <div className="menu" id="manage-menu" aria-label="管理页面">
                  {administration.map(([v, t]) => (
                    <a
                      href={"#" + v}
                      key={v}
                      aria-current={active === v ? "page" : undefined}
                      onClick={() => setAdmin(false)}
                    >
                      {t}
                      {active === v && <Check size={14} />}
                    </a>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
      </header>
      <main id="content" tabIndex={-1} className="shell">
        <ErrorBoundary key={route.path}>{page}</ErrorBoundary>
      </main>
      <footer>
        <div className="shell">
          <span>NewsMasterAI</span>
          <a href="#/sources">新闻来源</a>
          <a href="#/ops">运行状态</a>
          <button
            onClick={() =>
              window.scrollTo({
                top: 0,
                behavior: matchMedia("(prefers-reduced-motion: reduce)").matches
                  ? "instant"
                  : "smooth",
              })
            }
          >
            返回顶部
            <ChevronUp size={13} />
          </button>
        </div>
      </footer>
    </>
  );
}
class ErrorBoundary extends Component<
  { children: ReactNode },
  { failed: boolean }
> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    return this.state.failed ? (
      <State
        error="页面数据格式异常"
        retry={() => this.setState({ failed: false })}
      />
    ) : (
      this.props.children
    );
  }
}
createRoot(document.getElementById("root")!).render(<Shell />);
