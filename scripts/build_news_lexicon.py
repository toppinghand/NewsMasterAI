"""Build the offline news token dictionary from a locally downloaded CC-CEDICT .gz release."""

import argparse
import gzip
from pathlib import Path
import re
from collections import defaultdict


def build(source, destination):
    words = defaultdict(set)
    with gzip.open(source, "rt", encoding="utf-8") as lines:
        for line in lines:
            match = re.match(r"^(\S+) (\S+) \[[^\n]*?\] /(.+)/$", line.strip())
            if not match:
                continue
            glosses = []
            # CEDICT groups synonymous short glosses with semicolons within a sense.
            for gloss in re.split(r"[/;]", match[3])[:3]:
                clean = re.sub(r"\([^()]*\)", "", gloss).strip()
                if not clean or re.search(
                    r"\b(?:variant of|abbr\. for|see also|surname|classifier|lit\.)\b", clean, re.I
                ):
                    continue
                # A dictionary definition is not a translation. Retain short glosses only.
                if re.fullmatch(r"[A-Za-z][A-Za-z .'-]{1,55}", clean) and len(clean.split()) <= 4:
                    glosses.extend(re.findall(r"[A-Za-z]{3,}", clean.lower()))
            if glosses:
                for term in (match[1], match[2]):
                    if re.fullmatch(r"[\u3400-\u9fff]{2,8}", term):
                        words[term].update(glosses)
    lines = [k + "\t" + " ".join(sorted(v)) for k, v in sorted(words.items()) if len(v) <= 9]
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(
        gzip.compress(("\n".join(lines) + "\n").encode("utf-8"), compresslevel=9, mtime=0)
    )
    print(len(lines), destination.stat().st_size)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("destination", type=Path)
    args = p.parse_args()
    build(args.source, args.destination)
