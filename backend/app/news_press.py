"""Extract the publisher's article records embedded in its public news listing."""

import json
import re
from html.parser import HTMLParser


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
