"""Replay labelled public article pairs in separate local archives under two versions."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def score(project, dataset, cohort=False):
    sys.path.insert(0, str(project.resolve()))
    from backend.app import db, news_store

    samples = json.loads(dataset.read_text(encoding="utf-8"))
    result = {key: 0 for key in ("tp", "fp", "tn", "fn")}
    decisions = []
    with TemporaryDirectory(prefix="newsmaster-labelled-") as tmp:

        def ingest(article):
            with db.write() as conn:
                source = db.one(conn, "SELECT * FROM sources WHERE id=?", (article["source_id"],))
                return news_store.ingest(conn, source, {**article, "content": ""})[1]

        assignments = {}
        if cohort:
            db.configure(Path(tmp))
            news_store.init()
            for a in sorted(samples["articles"].values(), key=lambda a: (a["published_at"], a["id"])):
                assignments[a["id"]] = ingest(a)
        for n, pair in enumerate(samples["pairs"]):
            if cohort:
                ids = [assignments[pair[k]] for k in ("first", "second")]
            else:
                db.configure(Path(tmp) / str(n))
                news_store.init()
                articles = [samples["articles"][str(pair[k])] for k in ("first", "second")]
                ids = [ingest(a) for a in sorted(articles, key=lambda a: (a["published_at"], a["id"]))]
            predicted = ids[0] == ids[1]
            key = ("tp" if predicted else "fn") if pair["same"] else ("fp" if predicted else "tn")
            result[key] += 1
            decisions.append(
                {"first": pair["first"], "second": pair["second"], "predicted": predicted, "outcome": key}
            )
        db.engine.dispose()
    tp, fp, fn = result["tp"], result["fp"], result["fn"]
    return {
        **result,
        **({"articles": len(assignments), "events": len(set(assignments.values()))} if cohort else {}),
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "f1": 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
        "decisions": decisions,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("project", type=Path)
    p.add_argument("other", type=Path)
    p.add_argument("--child", action="store_true")
    p.add_argument(
        "--cohort",
        action="store_true",
        help="将每个时间组的所有公开标注报道按时间顺序写入同一空库，再评价已标注报道对",
    )
    args = p.parse_args()
    if args.child:
        print(json.dumps(score(args.project, args.other, args.cohort)))
    else:
        evidence = Path(__file__).resolve().parents[1] / "docs" / "production-evidence"
        out = {}
        for split in ("development", "validation", "external"):
            out[split] = {}
            for name, project in (("before", args.project), ("after", args.other)):
                out[split][name] = json.loads(
                    subprocess.check_output(
                        [
                            sys.executable,
                            __file__,
                            str(project),
                            str(evidence / f"news-{split}.json"),
                            "--child",
                            *(["--cohort"] if args.cohort else []),
                        ]
                    )
                )
        filename = "news-cohort-metrics.json" if args.cohort else "news-metrics.json"
        (evidence / filename).write_text(
            json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        for split in out:
            print(
                split,
                {name: {k: v for k, v in r.items() if k != "decisions"} for name, r in out[split].items()},
            )
