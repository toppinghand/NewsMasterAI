"""Score the same labelled examples against two checkouts, using an empty database for each.

python docs/audit-evidence/news-evaluate.py PATH_TO_BASELINE PATH_TO_CURRENT OUTPUT.json
"""

import json
from pathlib import Path
import subprocess
import sys
import tempfile

FOOTER = (
    "Find out what changed in this announcement and read more from our technology coverage of this company."
)
PAIRS = [
    ("OpenAI launches GPT-8", "OpenAI 发布 GPT-8", True, ""),
    ("Google unveils Gemini 3.2 Pro in India", "谷歌在印度推出 Gemini 3.2 Pro", True, ""),
    ("Kim Jong Un meets Xi Jinping for talks", "习近平同金正恩会谈", True, ""),
    (
        "Mars rover sends first image from ancient river basin",
        "First image from ancient river basin sent by Mars rover",
        True,
        "",
    ),
    ("Fed cuts rates by 25 bps", "美联储降息25个基点", True, ""),
    ("Brazil floods close airport in Porto Alegre", "Enchentes em Porto Alegre fecham aeroporto", True, ""),
    ("OpenAI launches GPT-8", "OpenAI launches Sora 3", False, FOOTER),
    ("Google unveils Gemini 3.2 Pro", "Google unveils Gemini 3.2 Flash", False, FOOTER),
    ("OpenAI launches GPT-8", "OpenAI launches GPT-9", False, ""),
    ("Fed cuts interest rates", "Fed raises interest rates", False, ""),
    ("OpenAI raises prices for GPT-8", "OpenAI releases GPT-8", False, ""),
    ("Earthquake strikes northern Japan", "Energy prices rise in Europe", False, ""),
]
TOPICS = [
    ("Google launches Gemini 3.5 Pro", "AI人工智能", "模型发布"),
    ("Meta releases Llama 5 model", "AI人工智能", "模型发布"),
    ("xAI cuts Grok API prices", "AI人工智能", "价格与额度"),
    ("OpenAI doubles usage limits", "AI人工智能", "价格与额度"),
    ("OpenAI releases GPT-8", "AI人工智能", "模型发布"),
    ("Qwen Code · v0.29.2", "AI人工智能", "开发工具"),
    ("Gemini crypto exchange reports trading volumes", "数字货币", ""),
    ("Zoo welcomes a baby llama", "全球科技", ""),
]
# Additional assessment after the rule was written. None of these cities is in its vocabulary.
TRANSFER_PAIRS = [
    ("Landslides close port in Itajaí", "Deslizamentos fecham porto em Itajaí", True, ""),
    ("Bridge in Niterói reopens after floods", "Ponte reabre em Niterói após enchentes", True, ""),
    ("Floods close airport in Joinville", "Enchentes em Blumenau fecham aeroporto", False, ""),
    ("Floods close airport in Joinville", "Aeroporto reabre em Joinville após enchentes", False, ""),
    ("Earthquakes close bridge in Angra dos Reis", "Enchentes em Angra dos Reis fecham ponte", False, ""),
    ("Landslides close port in Paranaguá", "Deslizamentos em Paranaguá fecham aeroporto", False, ""),
    ("Floods close airport in Belém", "Enchentes ameaçam fechar aeroporto em Belém", False, ""),
    ("Floods close terminal A in Maceió", "Enchentes em Maceió fecham terminal B", False, ""),
]


def evaluate(project):
    sys.path.insert(0, str(Path(project).resolve()))
    from backend.app import db, news_store
    from backend.app.news_language import classify

    with tempfile.TemporaryDirectory(prefix="newsmaster-cases-") as directory:
        matches = []
        for i, (first, second, _, summary) in enumerate(PAIRS + TRANSFER_PAIRS):
            db.configure(Path(directory) / str(i))
            news_store.init()
            ids = []
            with db.write() as conn:
                for j, title in enumerate((first, second)):
                    source = db.one(conn, "SELECT * FROM sources WHERE id=?", (2 + j,))
                    article = dict(
                        title=title,
                        url=f"https://example.org/{j}",
                        summary=summary,
                        published_at="2026-01-01T12:00:00+00:00",
                        updated_at=None,
                        author="",
                        content="",
                    )
                    ids.append(news_store.ingest(conn, source, article)[1])
            matches.append(ids[0] == ids[1])
        db.engine.dispose()
    return {
        "cluster": matches[: len(PAIRS)],
        "transfer": matches[len(PAIRS) :],
        "topic": [classify(title, "", "全球科技") for title, _, _ in TOPICS],
    }


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--evaluate":
        print(json.dumps(evaluate(sys.argv[2])))
    else:
        baseline, current, output = sys.argv[1:]
        runs = [
            json.loads(subprocess.check_output([sys.executable, __file__, "--evaluate", p]))
            for p in (baseline, current)
        ]
        expected = {
            "cluster": [p[2] for p in PAIRS],
            "transfer": [p[2] for p in TRANSFER_PAIRS],
            "topic": [list(t[1:]) for t in TOPICS],
        }
        report = {
            "scope": "人工设计的固定验收样本；部分样本针对已发现的缺陷。不能估计全站准确率。",
            "common_summary": FOOTER,
            "event_pairs": PAIRS,
            "additional_city_pairs": TRANSFER_PAIRS,
            "topic_cases": TOPICS,
        }
        for period, run in zip(("before", "after"), runs):
            report[period] = {
                "observed": run,
                "correct": {
                    k: sum(a == b for a, b in zip(run[k], answers)) for k, answers in expected.items()
                },
            }
        Path(output).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
