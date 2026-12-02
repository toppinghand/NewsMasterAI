"""Offline bilingual headline/lead overlap. Ambiguous matches remain separate events."""

import gzip
import re
from functools import lru_cache
from pathlib import Path

STOP = set(
    """the and are for with from about have this that them his her its our was were been their what when
which how who has will had not into onto also can more some news report reports says said say after before over
under new first one two than during other people world make made use according year years month day today
many work time very take several through around out may country such being most according local officials
press latest international national government meeting""".split()
)
GROUPS = {
    "die": "die dies died dead death deceased",
    "mourn": "mourn mourns mourned commemorate tribute condolence condolences grieve mournful",
    "halt": "halt halts halted stop stops suspend suspends suspended pause pauses paused",
    "approve": "adopt adopts adopted approve approves approved approval pass passes passed",
    "reject": "reject rejected rejects deny denies denied veto vetoes",
    "release": "release released releases launch launches launched unveil unveils introduce introduces",
    "arrest": "arrest arrests arrested detain detained detention",
    "agree": "accord deal agreement pact",
    "resign": "resign resigns resigns resignation resigned",
    "elect": "elect elects elected election reelect reelected",
    "strike": "strike strikes struck airstrike airstrikes",
    "warn": "warn warns warning warned",
    "kill": "kill killed killing kills slain",
    "cut": "cut cuts cutting reduce reduced slash slashed",
    "raise": "raise raises raised increase increases increased",
}
CANON = {word: key for key, words in GROUPS.items() for word in words.split()}


@lru_cache(maxsize=1)
def lexicon():
    path = Path(__file__).with_name("lexicons") / "news-zh-en.tsv.gz"
    with gzip.open(path, "rt", encoding="utf8") as data:
        return dict(line.rstrip("\n").split("\t", 1) for line in data)


def _stem(word):
    if word in CANON:
        return CANON[word]
    if len(word) > 5 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _tokens(text):
    tokens = re.findall(r"[a-z]{3,}|\d+(?:\.\d+)?", text.lower())
    for run in re.findall(r"[\u3400-\u9fff]{2,}", text):
        dictionary = lexicon()
        i = 0
        while i < len(run):
            for n in range(min(8, len(run) - i), 1, -1):
                entry = dictionary.get(run[i : i + n])
                if entry:
                    tokens.extend(entry.split())
                    i += n
                    break
            else:
                i += 1
    return sorted({_stem(t) for t in tokens if t not in STOP and (len(t) >= 3 or t.isdigit())})


def signature(title, summary):
    return {
        "head": _tokens(title),
        "lead": _tokens(summary[:260]),
        "zh": bool(re.search(r"[\u3400-\u9fff]", title)),
    }


def agreement(a, b):
    if not a or not b:
        return 0
    left, right = set(a["head"]), set(b["head"])
    shared = left & right
    if len(shared) < 3:
        return 0
    left_actions, right_actions = left & GROUPS.keys(), right & GROUPS.keys()
    if (left_actions and right_actions and left_actions.isdisjoint(right_actions)) or (
        ("mourn" in left) != ("mourn" in right)
    ):
        return 0
    support = len(set(a["lead"]) & set(b["lead"]))
    covered = len(shared) / max(1, min(len(left), len(right)))
    concrete = {t for t in shared if len(t) >= 5 and t not in GROUPS}
    same_action = bool(left_actions & right_actions)
    number = any(t.isdigit() and len(t) >= 2 for t in shared)
    if len(concrete) < 2:
        return 0
    if covered >= 0.58 and len(shared) >= 4 and (same_action or support >= 4):
        return covered + min(0.2, support * 0.02)
    if covered >= 0.40 and support >= 4 and (same_action or number) and len(shared) >= 4:
        return covered + 0.15
    return 0
