"""在已有 NewsMasterAI 快照的临时副本上通过 HTTP 生成三个档次的手动简报。"""

import argparse
from email import policy
from email.parser import BytesParser
import json
from pathlib import Path
import sys

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.browser_qa import isolated_service  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("snapshot", type=Path)
    options = parser.parse_args()
    records = []
    with (
        isolated_service(ROOT, options.snapshot.resolve()) as (url, _),
        httpx.Client(base_url=url + "/api/", trust_env=False, timeout=20) as api,
    ):
        for kind in ("morning", "evening", "weekly"):
            item = api.post("digests", json={"kind": kind}).raise_for_status().json()
            assert item["items"], f"{kind} 当前窗口没有报道"
            assert api.post("digests", json={"kind": kind}).json()["id"] == item["id"]
            exports = []
            for edition in ("brief", "full"):
                for fmt in ("md", "html", "eml"):
                    res = api.get(
                        f"digests/{item['id']}/export",
                        params={"edition": edition, "format": fmt},
                    ).raise_for_status()
                    if fmt == "eml":
                        msg = BytesParser(policy=policy.default).parsebytes(res.content)
                        assert msg["To"] is None and msg["X-Unsent"] == "1"
                        content = msg.get_body(preferencelist=("html",)).get_content()
                    else:
                        content = res.text
                    assert (
                        item["title"] in content and item["items"][0]["url"] in content
                    )
                    exports.append(f"{edition}.{fmt}")
            records.append(
                {
                    "kind": kind,
                    "id": item["id"],
                    "slot": item["slot"],
                    "count": len(item["items"]),
                    "first_source": item["items"][0]["url"],
                    "exports": exports,
                }
            )
    print(json.dumps(records, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
