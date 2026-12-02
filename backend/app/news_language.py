"""Deterministic bilingual features for inexpensive clustering and triage."""

import hashlib
import re
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache

from .news_disasters import incident
from .news_facts import bilingual_facts
from . import news_lexical

UTC = timezone.utc
GROUPS = {
    "OpenAI": ["openai", "open ai", "开放人工智能"],
    "Anthropic": ["anthropic", "安特罗匹克"],
    "Google": ["google", "谷歌", "deepmind"],
    "DeepSeek": ["deepseek", "深度求索"],
    "xAI": ["xai", "grok"],
    "Meta": ["meta ai", "meta", "脸书"],
    "阿里巴巴": ["alibaba", "阿里巴巴", "通义千问", "qwen", "千问"],
    "月之暗面": ["kimi", "moonshot ai", "月之暗面"],
    "智谱": ["zhipu", "智谱", "z.ai"],
    "微软": ["microsoft", "微软"],
    "英伟达": ["nvidia", "英伟达"],
    "苹果": ["apple", "苹果公司"],
    "美国": ["united states", "u.s.", "us government", "美国"],
    "中国": ["china", "chinese", "中国"],
    "欧盟": ["european union", "e.u.", "欧盟"],
    "联合国": ["united nations", "联合国"],
    "日本": ["japan", "日本"],
    "以色列": ["israel", "以色列"],
    "乌克兰": ["ukraine", "乌克兰"],
    "俄罗斯": ["russia", "俄罗斯"],
    "印度": ["india", "印度"],
    "伊朗": ["iran", "伊朗"],
    "法国": ["france", "法国"],
    "英国": ["united kingdom", "britain", "英国"],
    "德国": ["germany", "德国"],
    "美联储": ["federal reserve", "fed", "美联储"],
    "欧洲央行": ["european central bank", "ecb", "欧洲央行"],
    "习近平": ["xi jinping", "习近平"],
    "金正恩": ["kim jong un", "kim jong-un", "金正恩"],
    "朝鲜": ["north korea", "north korean", "朝鲜"],
    "韩国": ["south korea", "韩国"],
    "巴西": ["brazil", "brasil", "巴西"],
    "南非": ["south africa", "南非"],
    "肯尼亚": ["kenya", "肯尼亚"],
    "澳大利亚": ["australia", "澳大利亚"],
    "尼日利亚": ["nigeria", "尼日利亚"],
    "墨西哥": ["mexico", "墨西哥"],
    "阿根廷": ["argentina", "阿根廷"],
    "特朗普": ["donald trump", "trump", "特朗普"],
    "鲍威尔": ["jerome powell", "powell", "鲍威尔"],
    "奥尔特曼": ["sam altman", "奥尔特曼"],
    "黄仁勋": ["jensen huang", "黄仁勋"],
}
ACTIONS = {
    "发布": ["launches", "launch", "releases", "introduces", "unveils", "推出", "发布", "上线"],
    "降价": ["cuts prices", "price cut", "lowers prices", "降价", "下调价格"],
    "涨价": ["raises prices", "price hike", "涨价", "上调价格"],
    "降息": ["cuts rates", "cuts interest", "rate cut", "降息", "下调利率"],
    "加息": ["raises rates", "raises interest", "rate hike", "加息", "上调利率"],
    "额度": ["usage limit", "rate limit", "quota", "额度", "配额"],
    "会谈": ["meets", "meeting with", "talks with", "双边会谈", "会谈", "会见"],
    "访问": ["state visit", "国事访问"],
    "停火": ["ceasefire", "停火"],
    "地震": ["earthquake", "地震"],
    "选举": ["election", "选举"],
    "签署": ["signs", "signed", "签署"],
    "收购": ["acquires", "acquisition", "收购"],
    "批准": ["approves", "approved", "批准"],
    "否决": ["rejects", "veto", "否决", "拒绝"],
}
PRODUCT = re.compile(
    r"(?<![a-z0-9])(?:chatgpt|gpt|claude(?:[\s-]+(?:opus|sonnet|haiku))?|gemini|deepseek|qwen|llama|grok|glm|kimi|veo|sora|iphone|ipad|codex|pytorch)(?:[\s\-_]*(?:[vrk]?\d+(?:\.\d+)*(?:[a-z](?![a-z]))?))?(?:[\s-]+(?:mini|pro|max|ultra|flash|lite|air|opus|sonnet|haiku))?",
    re.I,
)
STOP = set(
    "a the of in this that it and to by for with how on after before said says at from as is its are has had new will into over about out after more their the first latest updates update news report".split()
)
TOPICS = {
    "价格与额度": [
        "pricing",
        "price",
        "prices",
        "cost",
        "costs",
        "subscription",
        "subscriptions",
        "quota",
        "rate limit",
        "rate limits",
        "usage limit",
        "usage limits",
        "额度",
        "价格",
        "订阅",
        "配额",
    ],
    "开发工具": [
        "claude code",
        "codex",
        "qwen code",
        "kimi code",
        "zcode",
        "computer use",
        "multi-agent",
        "multi agent",
        "多智能体",
        "编程",
        "开发工具",
    ],
    "研究评测": ["benchmark", "evaluation", "评测", "基准", "reasoning"],
    "算力芯片": ["chip", "gpu", "compute", "芯片", "算力"],
    "多模态": ["video generation", "image generation", "multimodal", "视频生成", "图像生成", "多模态"],
    "行业合作": ["funding", "investment", "partnership", "融资", "合作", "投资"],
    "模型发布": [
        "model",
        "models",
        "模型",
        "launch",
        "launches",
        "release",
        "releases",
        "unveils",
        "introduces",
        "发布",
        "推出",
        "上线",
    ],
}
RUMOR = re.compile(
    r"\brumou?r(?:ed|s)?\b|\bunconfirmed\b|\bspeculat(?:es|ion)\b|\ballegedly\b|网传|据传|传闻|曝料|爆料|未经证实",
    re.I,
)


def norm(text):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text or "").casefold()).strip()


@lru_cache(maxsize=1024)
def words(title):
    t = norm(title)
    en = {x for x in re.findall(r"[a-z][a-z0-9-]*|\d+(?:[.]\d+)*", t) if x not in STOP}
    for seq in re.findall(r"[\u3400-\u9fff]+", t):
        en.update(seq[i : i + 2] for i in range(max(1, len(seq) - 1)))
    return frozenset(en)


def has(text, token):
    if re.fullmatch(r"[a-z0-9 ._-]+", token):
        return re.search(r"(?<![a-z0-9])" + re.escape(token) + r"(?![a-z0-9])", text) is not None
    return token in text


def feature(title, summary=""):
    t = norm(title)
    context = t + " " + norm(summary[:280])
    ents = sorted(k for k, aliases in GROUPS.items() if any(has(context, a) for a in aliases))
    product = sorted(set(re.sub(r"[-_\s]", "", m.group(0)).lower() for m in PRODUCT.finditer(t)))
    actions = sorted(k for k, aliases in ACTIONS.items() if any(has(t, a) for a in aliases))
    rate_move = re.search(r"(\d+(?:\.\d+)?)\s*(?:bps?\b|basis points?\b|个?基点)", t)
    numbers = sorted(set(re.findall(r"(?<![a-z0-9])\d+(?:\.\d+)?(?:%|％)?", t)))
    tokens = sorted(words(title))
    counter = Counter()
    for word in tokens:
        h = int.from_bytes(hashlib.blake2b(word.encode(), digest_size=8).digest(), "big")
        for i in range(64):
            counter[i] += 1 if h & (1 << i) else -1
    bits = sum(1 << i for i in range(64) if counter[i] > 0)
    result = {
        "entities": ents,
        "products": product,
        "actions": actions,
        "rate_move_bps": rate_move[1] if rate_move else None,
        "numbers": numbers,
        "tokens": tokens,
        "simhash": f"{bits:016x}",
    }
    disruption = incident(title)
    if disruption:
        result["disruption"] = disruption
    facts = bilingual_facts(title, summary)
    if facts:
        result["bilingual_facts"] = facts
    result["lexical"] = news_lexical.signature(title, summary)
    return result


def fingerprint(text):
    cleaned = re.sub(r"[\W_]+", "", norm(text))
    return hashlib.sha256(cleaned.encode()).hexdigest()


def conflicting_details(new, old):
    p1, p2 = set(new["products"]), set(old["products"])
    a1, a2 = set(new["actions"]), set(old["actions"])
    n1, n2 = set(new["numbers"]), set(old["numbers"])
    return bool(
        (p1 and p2 and not (p1 <= p2 or p2 <= p1))
        or (a1 and a2 and a1.isdisjoint(a2))
        or (n1 and n2 and n1.isdisjoint(n2))
    )


def similarity(new, old):
    a, b = set(new["tokens"]), set(old["tokens"])
    if not a or not b or conflicting_details(new, old):
        return 0
    ent = set(new["entities"]) & set(old["entities"])
    p1, p2 = set(new["products"]), set(old["products"])
    a1, a2 = set(new["actions"]), set(old["actions"])
    n1, n2 = set(new["numbers"]), set(old["numbers"])
    overlap = len(a & b)
    jac = overlap / len(a | b)
    distance = (int(new["simhash"], 16) ^ int(old["simhash"], 16)).bit_count()
    if overlap >= 3 and (jac >= 0.67 or (distance <= 9 and jac >= 0.48)):
        return jac + 0.4
    # A product *version* and a consistent action are narrow enough across scripts.
    common_products = p1 & p2
    if ent and common_products and a1 & a2 and any(re.search(r"\d", p) for p in common_products):
        return 0.94
    if (
        ent & {"美联储", "欧洲央行"}
        and a1 & a2 & {"降息", "加息"}
        and new.get("rate_move_bps")
        and new["rate_move_bps"] == old.get("rate_move_bps")
    ):
        return 0.93
    if len(ent & {"习近平", "金正恩", "特朗普", "鲍威尔", "奥尔特曼", "黄仁勋"}) >= 2 and a1 & a2:
        return 0.92
    if len(ent) >= 2 and a1 & a2 and n1 & n2 and overlap >= 1:
        return 0.90
    if ent and a1 & a2 and overlap >= 4 and jac >= 0.40:
        return 0.85
    return 0


def classify(title, summary, channel):
    t = norm(title + " " + summary[:160])
    if channel in ("全球要闻", "全球科技", "开源项目", "中国动态"):
        # Product names such as Gemini (an exchange) or llama are ambiguous on general feeds.
        named_model = re.search(r"(?<![a-z0-9])(?:gemini|llama|grok|glm)[ -]?\d", t)
        ai_context = any(has(t, a) for a in ("model", "models", "llm", "模型", "coding agent", "编程助手"))
        if (
            named_model
            or (ai_context and any(has(t, a) for a in ("gemini", "llama", "grok", "glm", "codex")))
            or any(
                has(t, a)
                for a in (
                    "人工智能",
                    "大模型",
                    "openai",
                    "anthropic",
                    "deepseek",
                    "chatgpt",
                    "gpt",
                    "claude",
                    "deepmind",
                    "qwen",
                    "通义千问",
                    "智谱",
                    "kimi",
                    "xai",
                    "meta ai",
                    "artificial intelligence",
                )
            )
        ):
            channel = "AI人工智能"
        elif any(has(t, a) for a in ("bitcoin", "ethereum", "crypto", "比特币", "以太坊", "加密货币")):
            channel = "数字货币"
        elif any(
            has(t, a) for a in ("video game", "nintendo", "playstation", "steam游戏", "任天堂", "电子游戏")
        ):
            channel = "游戏娱乐"
    if channel != "AI人工智能":
        return channel, ""
    # Headlines express the main change. Summaries often mention other products or plans.
    for text in (norm(title), t):
        for topic, aliases in TOPICS.items():
            if any(has(text, a) for a in aliases):
                return channel, topic
    return channel, "公司动态"


def score_for(f, channel, kind, when, origins, revision, title, weight=1):
    age = 720
    if when:
        try:
            age = max(0, (datetime.now(UTC) - datetime.fromisoformat(when)).total_seconds() / 3600)
        except ValueError:
            pass
    actions = set(f["actions"])
    headline = norm(title)
    leaders = set(f["entities"]) & {"习近平", "金正恩", "特朗普", "鲍威尔"}
    concrete_quake = "地震" in actions and re.search(
        r"(?:magnitude|\d(?:\.\d)?级|killed|death|遇难|伤亡)", headline
    )
    major = bool(
        actions & {"停火", "选举", "加息", "降息"}
        or concrete_quake
        or (len(leaders) >= 2 and actions & {"会谈", "访问", "签署"})
        or re.search(r"state of emergency|summit|evacuat|进入紧急状态|撤离|峰会|制裁", headline)
    )
    plan_change = bool(
        re.search(
            r"pricing|\bprices?\b|subscription|usage limits?|quota|rate limits?|订阅|价格|配额|额度", headline
        )
        and re.search(
            r"cut[s]?|rais(?:e|es)|adjust[s]?|chang(?:e|es)|doubl(?:e|es)|lower[s]?|increas(?:e|es)|reduc(?:e|es)|new pricing|调整|涨价|降价|上调|下调|翻倍|提价",
            headline,
        )
    )
    emergency = bool(
        re.search(r"declares? (?:a |an )?(?:national )?state of emergency|宣布.{0,10}进入紧急状态", headline)
    )
    major = major or emergency
    ai_release = channel == "AI人工智能" and (bool(actions & {"发布", "涨价", "降价"}) or plan_change)
    named_model = any(
        re.match(r"(?:gpt|claude|gemini|deepseek|qwen|llama|grok|glm|kimi).*\d+", p) for p in f["products"]
    )
    confirmed_breaking = kind == "official" and (
        (
            ai_release
            and (named_model or plan_change or re.search(r"flagship|旗舰", headline))
            and not re.search(r"preview|beta|alpha|补丁|测试版|预览", headline)
        )
        or emergency
        or (major and (concrete_quake or actions & {"停火", "加息", "降息"}))
    )
    parts = {
        "基础分": 26,
        "时效": 20 if age < 6 else 16 if age < 24 else 10 if age < 72 else 5 if age < 168 else 0,
        "来源等级": {"official": 18, "wire": 13, "media": 11, "research": 7, "community": 2, "aggregator": 4}[
            kind
        ],
        "影响范围": 18
        if major
        else 15
        if ai_release
        else 8
        if channel in ("全球要闻", "国际政治", "全球财经")
        else 4,
        "兴趣": min(12, max(-8, round((weight - 1) * 8) + (5 if channel == "AI人工智能" else 0))),
        "重大官方消息": 8 if confirmed_breaking else 0,
        "独立来源": min(10, 5 * max(0, origins - 1)),
        "实质进展": min(7, 3 * (revision - 1)),
    }
    return min(100, max(0, sum(parts.values()))), parts


def region(f):
    groups = {
        "中国": {"中国"},
        "北美": {"美国", "美联储"},
        "欧洲": {"欧盟", "欧洲央行", "法国", "德国", "英国", "乌克兰", "俄罗斯"},
        "亚洲": {"印度", "日本", "韩国", "朝鲜"},
        "非洲": {"南非", "肯尼亚", "尼日利亚"},
        "拉丁美洲": {"墨西哥", "巴西", "阿根廷"},
        "大洋洲": {"澳大利亚"},
        "中东": {"以色列", "伊朗"},
    }
    found = [k for k, names in groups.items() if set(f["entities"]) & names]
    return " / ".join(found) or "未标注"
