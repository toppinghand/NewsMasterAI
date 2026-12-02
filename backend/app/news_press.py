"""Extract the publisher's article records embedded in its public news listing."""

import json
import re
from html.parser import HTMLParser
from urllib.parse import quote


class DeepSeekChanges(HTMLParser):
    """Read dated headings and their first paragraph within the publisher's change log."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.article = False
        self.date = None
        self.anchor = ""
        self.field = ""
        self.text = []
        self.rows = []

    def handle_starttag(self, tag, attrs):
        if tag == "article":
            self.article = True
        if not self.article:
            return
        anchor = dict(attrs).get("id", "")
        if tag == "h2":
            match = re.fullmatch(r"(?:时间|date)-(\d{4}-\d{2}-\d{2})", anchor)
            self.date = match[1] if match else None
            self.anchor = ""
        if tag == "h3":
            self.anchor = anchor
            self.field, self.text = "h3", []
        elif tag == "p" and self.anchor and self.rows and not self.rows[-1][2]:
            self.field, self.text = "p", []

    def handle_data(self, data):
        if self.field:
            self.text.append(data)

    def handle_endtag(self, tag):
        if tag == "article":
            self.article = False
        if tag != self.field:
            return
        value = " ".join("".join(self.text).replace("\u200b", "").split())
        if self.date and self.anchor and value:
            if tag == "h3":
                title = value if "deepseek" in value.casefold() else "DeepSeek · " + value
                self.rows.append(
                    [
                        title,
                        "#" + quote(self.anchor, safe=""),
                        "",
                        self.date + "T00:00:00+08:00",
                        None,
                        "DeepSeek",
                        "",
                    ]
                )
            elif self.rows:
                self.rows[-1][2] = value
        self.field, self.text = "", []


class NewsScripts(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.chunks = []
        self.in_script = False

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.in_script = True

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_script = False

    def handle_data(self, data):
        if self.in_script and data.startswith("self.__next_f.push("):
            try:
                obj, _ = json.JSONDecoder().raw_decode(data[len("self.__next_f.push(") :])
            except ValueError:
                return
            if len(obj) > 1 and isinstance(obj[1], str):
                self.chunks.append(obj[1])


def anthropic_records(data):
    page = NewsScripts()
    page.feed(data.decode("utf-8", "replace"))
    text = "".join(page.chunks)
    found = {}
    decoder = json.JSONDecoder()
    for m in re.finditer(r'\{"(?:_id|_type)":', text):
        try:
            obj, _ = decoder.raw_decode(text, m.start())
        except ValueError:
            continue
        if obj.get("articleType") != "news" or not obj.get("title"):
            continue
        slug = (obj.get("slug") or {}).get("current", "")
        published = obj.get("publishedOn", "")
        if not re.fullmatch(r"[a-z0-9-]+", slug) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(published)):
            continue
        summary = obj.get("summary")
        if not isinstance(summary, str) or summary.startswith("$"):
            summary = ""
        rec = (
            obj["title"],
            "/news/" + slug,
            summary,
            published + "T00:00:00Z",
            obj.get("_updatedAt"),
            "",
            "",
        )
        if slug not in found or summary:
            found[slug] = rec
    return sorted(found.values(), key=lambda r: r[3], reverse=True)[:40]


class XinhuaPage(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.articles = {}
        self.meta = {}
        self.url = None
        self.text = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta" and attrs.get("name") in ("publishdate", "description"):
            self.meta[attrs["name"]] = attrs.get("content", "")
        if tag == "a":
            link = attrs.get("href", "")
            self.url = (
                link
                if re.fullmatch(r"https://www\.news\.cn/world/\d{8}/[a-z0-9]{32}/c\.html", link)
                else None
            )
            self.text = []

    def handle_data(self, data):
        if self.url:
            self.text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.url:
            title = " ".join("".join(self.text).split())
            if len(title) >= 5:
                self.articles.setdefault(self.url, title)
            self.url = None


def xinhua_listing(data):
    parser = XinhuaPage()
    parser.feed(data.decode("utf8", "replace"))
    # The URL directory orders the candidates. Publication time comes from
    # the article's publisher metadata, independently of the URL.
    urls = sorted(parser.articles, key=lambda url: url.split("/")[-3], reverse=True)[:3]
    return [(parser.articles[u], u, "", None, None, "新华网", "") for u in urls]


def xinhua_meta(data):
    parser = XinhuaPage()
    parser.feed(data.decode("utf8", "replace"))
    return parser.meta
