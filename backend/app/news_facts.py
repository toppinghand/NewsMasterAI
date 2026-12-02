"""Conservative bilingual fact anchors for short public-news headlines and leads."""

import re

# Groups identify a subject, an institution/place or a reported action. Common country
# names alone cannot corroborate an event. Different news on the same beat must stay apart.
TERMS = {
    "subject": {
        "hiv": r"\baids\b|\bhiv\b|艾滋病",
        "nuclear": r"nuclear weapons?|核武器",
        "arms_treaty": r"ban treaty|treaty banning|禁止核武器条约",
        "trafficking": r"human trafficking|human traffickers|人口贩运|贩卖人口",
        "property": r"homes?|property|住宅|房产|房屋",
        "occupation": r"occupied|occupation|被占领|占领区",
        "clinic": r"clinic|诊所",
        "health_workers": r"medical staff|medical workers|医务人员|医护人员",
        "court": r"court|tribunal|法院|法庭",
        "war_crimes": r"crimes against humanity|war crimes|危害人类罪|战争罪",
        "oil": r"crude oil|oil drilling|石油|原油",
        "sanctions": r"sanctions|制裁",
        "refugees": r"refugees?|难民",
        "inflation": r"inflation|通货膨胀|通胀",
        "interest_rate": r"interest rate|利率",
        "election": r"elections?|选举",
        "trade": r"tariffs?|关税",
        "aid": r"humanitarian aid|人道主义援助|人道援助",
        "border": r"border crossing|边境口岸",
        "spaceflight": r"spacecraft|orbital mission|航天器|航天任务",
        "championship": r"world cup|世界杯",
        "ceasefire": r"ceasefire|停火",
        "technology": r"artificial intelligence|人工智能",
    },
    "actor": {
        "un": r"\bun\b|united nations|联合国",
        "msf": r"\bmsf\b|médecins sans frontières|无国界医生",
        "unodc": r"\bunodc\b|office on drugs and crime|毒品和犯罪问题办公室",
        "icc": r"\bicc\b|international criminal court|国际刑事法院",
        "who": r"world health organization|世界卫生组织|世卫组织",
        "gaza": r"\bgaza\b|加沙",
        "ukraine": r"ukrain|乌克兰",
        "eu": r"european union|欧盟",
        "fed": r"federal reserve|美联储",
        "imf": r"international monetary fund|\bimf\b|国际货币基金",
        "guterres": r"guterres|古特雷斯",
    },
    "action": {
        "appeal": r"call to action|urges?|appeals? for|发出行动呼吁|敦促|呼吁",
        "report": r"\breport\b|发布.{0,10}报告|报告.{0,3}(?:显示|指出)",
        "review": r"first review|首次审议",
        "confiscation": r"confiscat|没收",
        "death": r"kill(?:ing|ed)|deaths?|死亡|遇难|身亡",
        "trial": r"\btrial\b|goes on trial|开庭|审理",
        "convict": r"convict(?:ed|ion)|判决|定罪",
        "verdict": r"verdict|宣判",
        "launch": r"launches|launched|发射|正式启动",
        "arrest": r"arrested|被捕|逮捕",
        "cut": r"\bcuts?\b|下调|降低",
        "raise": r"\braises?\b|上调|加征",
        "signed": r"signed|签署",
    },
}
PATTERNS = {group: {k: re.compile(v, re.I) for k, v in values.items()} for group, values in TERMS.items()}


def bilingual_facts(title, summary):
    sample = title + " " + summary[:300]
    hits = {
        group: sorted(k for k, p in patterns.items() if p.search(sample))
        for group, patterns in PATTERNS.items()
    }
    if not hits["subject"] or not hits["actor"] or not hits["action"]:
        return None
    hits["numbers"] = sorted(set(re.findall(r"(?<![a-z0-9])\d+(?:\.\d+)?", sample.lower())))
    hits["chinese"] = bool(re.search(r"[\u3400-\u9fff]", title))
    return hits


def compatible(a, b):
    if not a or not b or a["chinese"] == b["chinese"]:
        return False
    subjects = set(a["subject"]) & set(b["subject"])
    actors = set(a["actor"]) & set(b["actor"])
    actions = set(a["action"]) & set(b["action"])
    numbers = {n for n in set(a["numbers"]) & set(b["numbers"]) if n not in ("1", "2")}
    if not (subjects and actors and actions):
        return False
    return len(subjects) + len(actors) + len(actions) >= 4 or len(numbers) >= 2
