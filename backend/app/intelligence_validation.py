"""模型输出结构、字段与来源引文的校验。"""

import json
import re

from . import intelligence_transport as transport

KINDS = ["confirmed", "reported", "viewpoint", "inference", "rumor", "question"]


def obj_schema(fields):
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def array(item):
    return {"type": "array", "items": item}


STR = {"type": "string"}
SCHEMA = obj_schema(
    {
        "title_zh": STR,
        "summary_zh": STR,
        "channel": STR,
        "importance": {"type": "integer"},
        "entities": array(STR),
        "claims": array(
            obj_schema(
                {
                    "kind": {"type": "string", "enum": KINDS},
                    "text": STR,
                    "source_ids": array({"type": "integer"}),
                    "evidence": array(STR),
                }
            )
        ),
    }
)


class OutputIssue(ValueError):
    """简短类别供账本使用，字段位置和有限的证据快照供详情页使用。"""

    def __init__(self, category, path, reason, **context):
        super().__init__(category)
        self.path = path
        self.reason = reason
        self.context = context

    def record(self, private):
        detail = {"path": self.path, "reason": self.reason}
        for key, value in self.context.items():
            if isinstance(value, str):
                if transport.secrets_in(value, private) or re.search(
                    r"(?i)\bbearer\s+\S+|(?:api[_-]?key|password|access_token)\s*[:=]\s*\S+", value
                ):
                    value = "〔含敏感内容，已隐藏〕"
                else:
                    value = re.sub(r"(?i)(?:https?://|www\.)\S+", "〔链接已省略〕", value)
                    value = re.sub(
                        r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff\u202a-\u202e\u2066-\u2069]", " ", value
                    )
                    limit = {"source_excerpt": 1600, "source_title": 500, "quote": 300}.get(key, 60)
                    if len(value) > limit:
                        value = value[:limit] + "…"
            detail[key] = value
        return detail


def clean_text(value, limit, chinese=False, *, path="result"):
    if not isinstance(value, str) or not value.strip():
        raise OutputIssue("输出文字格式无效", path, "需要非空文本。")
    if len(value) > limit:
        raise OutputIssue("输出文字格式无效", path, f"文本长 {len(value)} 个字符，上限为 {limit}。")
    if re.search(r"https?://|www\.|sk-[A-Za-z0-9_-]{16,}", value, re.I):
        raise OutputIssue("输出文字格式无效", path, "该文本字段含链接或密钥格式的内容。")
    if chinese and not re.search(r"[\u3400-\u9fff]", value):
        raise OutputIssue("缺少中文输出", path, "需要中文文本，返回内容中没有汉字。")
    return value.strip()


def check_fields(value, fields, path, category):
    if not isinstance(value, dict):
        raise OutputIssue(category, path or "result", "需要包含指定字段的对象。")
    for field in fields:
        if field not in value:
            location = f"{path}.{field}" if path else field
            raise OutputIssue(category, location, "缺少必填字段。")
    for field in value:
        if field not in fields:
            raise OutputIssue(category, path or "result", "返回了结构定义之外的字段。", extra_field=field)


def read_result(response):
    if response.get("status") != "completed":
        if response.get("incomplete_details") == {"reason": "max_output_tokens"}:
            raise OutputIssue(
                "模型达到单次输出长度上限，未完成译文",
                "response.incomplete_details.reason",
                "输出达到单次 Token 上限，模型未返回完整结果。",
            )
        raise OutputIssue("响应未完成", "response.status", "模型未返回已完成的响应。")
    output = response.get("output")
    if not isinstance(output, list):
        raise OutputIssue("响应格式无效", "response.output", "缺少模型输出数组或类型错误。")
    parts = []
    for i, item in enumerate(output):
        path = f"response.output[{i}]"
        if not isinstance(item, dict):
            raise OutputIssue("响应格式无效", path, "输出项应为对象。")
        if item.get("type") != "message":
            continue
        if not isinstance(item.get("content"), list):
            raise OutputIssue("响应格式无效", path + ".content", "消息内容应为数组。")
        for j, block in enumerate(item["content"]):
            block_path = f"{path}.content[{j}]"
            if not isinstance(block, dict):
                raise OutputIssue("响应格式无效", block_path, "消息内容项应为对象。")
            if block.get("type") == "refusal":
                raise OutputIssue("模型拒绝生成分析", block_path, "模型返回了拒绝生成的标记。")
            if block.get("type") == "output_text":
                if not isinstance(block.get("text"), str):
                    raise OutputIssue("响应格式无效", block_path + ".text", "模型输出应为文本。")
                parts.append(block["text"])
    if not parts:
        raise OutputIssue("响应格式无效", "response.output", "响应中找不到分析文本。")
    try:
        return json.loads("".join(parts))
    except json.JSONDecodeError as exc:
        raise OutputIssue(
            "模型返回的分析不是完整的 JSON",
            "result",
            f"分析文本无法解析为 JSON，出错位置为第 {exc.lineno} 行、第 {exc.colno} 列。",
        ) from None
    except (ValueError, RecursionError):
        raise OutputIssue(
            "模型返回的分析不是完整的 JSON", "result", "分析文本超出 JSON 解析器支持的范围。"
        ) from None


def check_citations(claim, path, allowed):
    ids, snippets = claim["source_ids"], claim["evidence"]
    category = "未知或无效来源"
    if not isinstance(ids, list) or not ids:
        raise OutputIssue(category, path + ".source_ids", "需要至少一个来源编号。", allowed_ids=list(allowed))
    if not isinstance(snippets, list):
        raise OutputIssue(category, path + ".evidence", "引文应为数组，与来源编号逐项对应。")
    seen = set()
    for j, ident in enumerate(ids):
        location = f"{path}.source_ids[{j}]"
        if type(ident) is not int:
            raise OutputIssue(category, location, "来源编号必须是整数。", allowed_ids=list(allowed))
        if ident not in allowed:
            context = {"reported_id": ident} if abs(ident) <= 2**53 - 1 else {}
            raise OutputIssue(
                category, location, "该编号不在本次送给模型的来源中。", allowed_ids=list(allowed), **context
            )
        if ident in seen:
            raise OutputIssue(category, location, "同一条说法重复引用了这个来源编号。", source_id=ident)
        seen.add(ident)
    if len(ids) != len(snippets):
        raise OutputIssue(
            category,
            path + ".evidence",
            f"有 {len(ids)} 个来源编号，却有 {len(snippets)} 条引文，两者应按顺序一一对应。",
        )
    for j, (ident, snippet) in enumerate(zip(ids, snippets)):
        location = f"{path}.evidence[{j}]"
        source = allowed[ident]
        if not isinstance(snippet, str) or not 4 <= len(snippet.strip()) <= 300:
            raise OutputIssue(
                "引文无法在来源中定位", location, "引文应为 4 至 300 个字符的文本。", source_id=ident
            )
        if snippet not in source["title"] + "\n" + source["summary"]:
            raise OutputIssue(
                "引文无法在来源中定位",
                location,
                "本次提供的来源标题和摘录中找不到这段连续原文。",
                source_id=ident,
                quote=snippet,
                source_title=source["title"],
                source_excerpt=source["summary"],
            )


def check_private(value, path, private):
    if isinstance(value, dict):
        for key, item in value.items():
            check_private(item, f"{path}.{key}" if path else key, private)
    elif isinstance(value, list):
        for i, item in enumerate(value):
            check_private(item, f"{path}[{i}]", private)
    elif isinstance(value, str):
        if transport.secrets_in(value, private):
            raise OutputIssue("模型输出含敏感内容", path, "该字段包含敏感内容，文本已隐藏。")
        if re.search(r"[\ud800-\udfff]", value):
            raise OutputIssue("输出文字格式无效", path, "该字段含无效的 Unicode 字符。")


def validate_output(response, sources, *, private=()):
    result = read_result(response)
    check_fields(result, SCHEMA["properties"], "", "分析字段不完整")
    for key, limit in (("title_zh", 220), ("summary_zh", 2600)):
        result[key] = clean_text(result[key], limit, True, path=key)
    clean_text(result["channel"], 40, path="channel")
    if type(result["importance"]) is not int or not 0 <= result["importance"] <= 100:
        raise OutputIssue("评分或实体无效", "importance", "重要性评分必须是 0 至 100 的整数。")
    entities = result["entities"]
    if not isinstance(entities, list) or len(entities) > 30:
        raise OutputIssue("评分或实体无效", "entities", "实体应为数组，最多 30 项。")
    for i, name in enumerate(entities):
        clean_text(name, 100, path=f"entities[{i}]")
    claims = result["claims"]
    if not isinstance(claims, list) or not 1 <= len(claims) <= 30:
        raise OutputIssue("缺少可回溯的说法", "claims", "需要 1 至 30 条有来源的说法。")
    allowed = {r["id"]: r for r in sources}
    for i, claim in enumerate(claims):
        path = f"claims[{i}]"
        check_fields(claim, ("kind", "text", "source_ids", "evidence"), path, "事实类型无效")
        if claim["kind"] not in KINDS:
            raise OutputIssue("事实类型无效", path + ".kind", "该说法的类型不在允许范围内。")
        clean_text(claim["text"], 1000, True, path=path + ".text")
        check_citations(claim, path, allowed)
        kinds = {allowed[ident]["kind"] for ident in claim["source_ids"]}
        if kinds <= {"community", "aggregator"} and claim["kind"] in ("confirmed", "reported"):
            claim["kind"] = "rumor"
        elif claim["kind"] == "confirmed" and "official" not in kinds:
            claim["kind"] = "reported"
    if all(s["kind"] in ("community", "aggregator") for s in sources):
        result["title_zh"] = "社区消息 · " + result["title_zh"]
        result["summary_zh"] = "未经独立证实。" + result["summary_zh"]
    check_private(result, "", private)
    return result
