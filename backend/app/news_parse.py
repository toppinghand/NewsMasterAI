"""Translate RSS, Atom and documented JSON endpoints into a common article record."""

import calendar
from io import BytesIO
import json
import re
from datetime import datetime, timezone
from html import escape
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import feedparser

from .news_net import canonical_url
from .news_press import DeepSeekChanges, anthropic_records, xinhua_listing

UTC = timezone.utc


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        if tag in ("p", "br", "li", "div", "tr"):
            self.out.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        if tag in ("p", "li", "div", "tr"):
            self.out.append(" ")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def plain(value, limit=1600):
    parser = PlainText()
    parser.feed(str(value or "")[:100000])
    return re.sub(r"\s+", " ", "".join(parser.out)).strip()[:limit]


def iso(val):
    if not val:
        return None
    if isinstance(val, tuple):
        dt = datetime.fromtimestamp(calendar.timegm(val), UTC)
    else:
        try:
            dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
            if not dt.tzinfo:
                return None
        except (ValueError, TypeError, OverflowError):
            return None
    if not 1990 <= dt.year <= 2100:
        return None
    return dt.astimezone(UTC).isoformat(timespec="seconds")


class GitHubReleasePage(HTMLParser):
    """Read stable announcements from the publisher's latest redirect or filtered public list."""

    def __init__(self, url, latest):
        super().__init__()
        path = urlsplit(url)
        route = re.fullmatch(r"/([^/]+/[^/]+)/releases(?:/tag/(.+))?/?", path.path)
        if path.hostname != "github.com" or not route or bool(route[2]) != latest:
            raise ValueError("GitHub 未返回预期的发布页面")
        self.repo = route[1]
        self.latest = latest
        self.rows = []
        self.card = self._card(url) if latest else None
        self.filter_verified = False
        self.embedded = False
        self.section_depth = self.notes_depth = 0
        self.title_link = self.release_time_next = False

    def _card(self, url=""):
        row = {"url": url, "title": "", "notes": [], "published": None, "prerelease": False}
        self.rows.append(row)
        return row

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script":
            self.embedded = a.get("data-target") == "react-app.embeddedData"
        if not self.latest and tag == "section":
            if self.card is not None:
                self.section_depth += 1
            elif "data-release-anchor" in a:
                self.card = self._card()
                self.section_depth = 1
        if self.card is None:
            return
        if self.notes_depth:
            self.notes_depth += int(tag == "div")
            if tag in {"p", "li", "div", "br", "h2", "h3", "h4"}:
                self.card["notes"].append(" ")
        elif tag == "div" and a.get("data-test-selector") == "body-content":
            self.notes_depth = 1
        elif self.latest and tag == "meta" and a.get("property") == "og:title":
            title, sep, repo = (a.get("content") or "").removeprefix("Release ").rpartition(" · ")
            if sep and repo.casefold() == self.repo.casefold():
                self.card["title"] = title
        elif not self.latest and tag == "a" and not self.card["url"]:
            href = a.get("href") or ""
            if href.casefold().startswith("/" + self.repo.casefold() + "/releases/tag/"):
                self.card["url"] = "https://github.com" + href
                self.title_link = True
        elif tag == "relative-time" and self.release_time_next:
            self.card["published"] = a.get("datetime")
            self.release_time_next = False

    def handle_data(self, text):
        if self.embedded and not self.latest:
            try:
                payload = json.loads(text)["payload"]["releasesIndexRoute"]
                if isinstance(payload, dict) and payload.get("filterPhrase") == "prerelease:false":
                    self.filter_verified = True
            except (ValueError, KeyError, TypeError):
                pass
        if self.card is None:
            return
        if self.notes_depth:
            self.card["notes"].append(escape(text))
        elif self.title_link:
            self.card["title"] += text
        elif text.strip():
            if text.strip() == "Pre-release":
                self.card["prerelease"] = True
            self.release_time_next = text.strip() == "released this"

    def handle_endtag(self, tag):
        if tag == "script":
            self.embedded = False
        if tag == "a":
            self.title_link = False
        if tag == "div" and self.notes_depth:
            self.notes_depth -= 1
        if tag == "section" and self.section_depth:
            self.section_depth -= 1
            if not self.section_depth:
                self.card = None
                self.notes_depth = 0
                self.title_link = self.release_time_next = False

    def records(self, data, source_name):
        self.feed(data.decode("utf-8", errors="replace"))
        self.close()
        if not self.latest and not self.filter_verified:
            raise ValueError("GitHub 页面未确认稳定版过滤条件")
        prefix = source_name.removeprefix("GitHub · ") + " · "
        return [
            (prefix + r["title"], r["url"], "".join(r["notes"]), r["published"], None, "", "")
            for r in self.rows
            if r["title"].strip() and r["url"] and not r["prerelease"]
        ]


def parse(data, adapter, url, source_name):
    records = []
    occurrences = {}
    if adapter in {"rss", "github_commits_atom"}:
        # Never pass a URL or local path to feedparser. Only the verified bytes are parsed.
        parsed = feedparser.parse(BytesIO(data))
        if not parsed.get("version") or (parsed.bozo and not parsed.entries):
            raise ValueError("返回内容不是可识别的 RSS 或 Atom")
        for e in parsed.entries[:60]:
            content = (e.get("content") or [{}])[0].get("value", "")
            title = e.get("title")
            summary = e.get("summary") or content
            if adapter == "github_commits_atom":
                repo = "/".join(urlsplit(url).path.strip("/").split("/")[:2])
                link = urlsplit(e.get("link") or "")
                if (
                    not title
                    or link.hostname != "github.com"
                    or not re.fullmatch("/" + re.escape(repo) + r"/commit/[0-9a-f]{40,64}", link.path, re.I)
                ):
                    continue
                title = source_name.removeprefix("GitHub · ") + " · " + title
            author = e.get("author", "")
            if (
                e.get("ev_startdate")
                and parsed.get("namespaces", {}).get("ev") == "http://purl.org/rss/1.0/modules/event/"
            ):
                when = iso(e.get("ev_startdate"))
                if when and when <= datetime.now(UTC).isoformat(timespec="seconds"):
                    occurrences[canonical_url(urljoin(url, e.get("link") or ""))] = when
            records.append(
                (
                    title,
                    e.get("link") or "",
                    summary,
                    dict.get(e, "published_parsed"),
                    dict.get(e, "updated_parsed"),
                    author,
                    content,
                )
            )
    elif adapter in {"github_stable_list", "github_latest"}:
        records = GitHubReleasePage(url, adapter == "github_latest").records(data, source_name)
    elif adapter in ("release", "commits", "gdelt", "hn"):
        try:
            doc = json.loads(data)
            if adapter == "hn":
                for a in doc["hits"][:50]:
                    records.append(
                        (
                            a["title"],
                            "https://news.ycombinator.com/item?id=" + str(int(a["objectID"])),
                            a.get("story_text") or a.get("url"),
                            a["created_at"],
                            None,
                            a.get("author"),
                            "",
                        )
                    )
            elif adapter == "gdelt":
                items = doc["articles"]
                for a in items[:60]:
                    # GDELT's seendate is its observation time, not the publisher's dateline.
                    records.append((a["title"], a["url"], "", None, None, "", ""))
            else:
                if adapter == "release" and isinstance(doc, dict) and "tag_name" in doc:
                    doc = [doc]
                if not isinstance(doc, list):
                    raise ValueError()
                for a in doc[:30]:
                    if adapter == "release":
                        if a.get("draft") or a.get("prerelease"):
                            continue
                        title = source_name.split(" · ")[-1] + " · " + (a.get("name") or a["tag_name"])
                        records.append((title, a["html_url"], a.get("body"), a["published_at"], None, "", ""))
                    else:
                        commit = a["commit"]
                        title = source_name.split(" · ")[-1] + " · " + commit["message"].splitlines()[0]
                        records.append(
                            (
                                title,
                                a["html_url"],
                                commit["message"],
                                commit["committer"]["date"],
                                None,
                                "",
                                "",
                            )
                        )
        except (KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
            raise ValueError("公开 JSON 接口结构异常") from exc
    elif adapter == "xinhua":
        records = xinhua_listing(data)
    elif adapter == "anthropic":
        records = anthropic_records(data)
        if not records:
            raise ValueError("新闻索引缺少可识别的文章链接")
    elif adapter == "deepseek_changes":
        page = DeepSeekChanges()
        page.feed(data.decode("utf-8", "replace"))
        records = page.rows[:40]
    else:
        raise ValueError("未知采集适配器")
    output = []
    seen = set()
    for title, link, summary, published, updated, author, content in records:
        target = canonical_url(urljoin(url, link)) if link else ""
        if target and adapter == "deepseek_changes":
            # Each dated entry has its own publisher-defined HTML anchor on this single page.
            target += link
        title = plain(title, 350)
        if target and target not in seen and title:
            seen.add(target)
            published_at = iso(published)
            updated_at = iso(updated)
            output.append(
                dict(
                    title=title,
                    url=target,
                    summary=plain(summary),
                    published_at=published_at,
                    updated_at=updated_at,
                    occurred_at=occurrences.get(target),
                    published_precision="day" if adapter in ("anthropic", "deepseek_changes") else "instant",
                    author=plain(author, 160),
                    content=plain(content, 12000),
                )
            )
    if not output:
        raise ValueError("订阅源未返回有效新闻条目")
    return output


def agency(source, article):
    domain = urlsplit(article["url"]).hostname.removeprefix("www.")
    # Syndication and attribution: several publishers may carry the same dispatch.
    line = article["author"] + " " + article["summary"][:130]
    wires = {
        "Reuters": r"(?:by |source[:：] |©\s*|\()Reuters\b|^Reuters\b|\(路透\)|来源[：:]\s*路透|路透社.{0,5}电",
        "AP": r"Associated Press|\(AP\)|美联社.{0,5}电",
        "AFP": r"Agence France.Presse|\(AFP\)|法新社.{0,5}电",
        "新华社": r"新华社.{0,14}[日电]|新华社快讯[：:]|来源[：:]\s*新华社",
        "中新社": r"中新社.{0,14}[日电]|中新网.{0,14}日电|中国新闻网",
    }
    for name, pattern in wires.items():
        if re.search(pattern, line.strip(), re.I):
            return name
    if domain in ("news.cn", "xinhuanet.com") or domain.endswith((".news.cn", ".xinhuanet.com")):
        return "新华社"
    if "chinanews.com" in domain:
        return "中新社"
    if domain.endswith(".people.com.cn") or domain == "people.com.cn":
        return "人民网"
    if domain in ("deepmind.google", "blog.google", "research.google") or domain.endswith(".google.com"):
        return "Google"
    if source["kind"] == "official" and domain == "github.com":
        return "GitHub / " + urlsplit(article["url"]).path.split("/")[1].casefold()
    if source["kind"] == "aggregator":
        return domain
    # Use a publisher-level key for a family's subfeeds.
    return urlsplit(source["url"]).hostname.removeprefix("www.")
