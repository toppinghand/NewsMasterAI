import json

import pytest

from backend.app import intelligence_ai as ai, intelligence_store as ledger
from backend.tests import test_intelligence as fixtures


def source(ident, *, title=None, excerpt=""):
    return {
        "id": ident,
        "name": "示例机构",
        "kind": "official",
        "published_at": None,
        "title": title or f"Public statement issued by office {ident}",
        "summary": excerpt,
    }


def request(sources, *, cap=16000, level=1, mode=None):
    tier = ledger.defaults()["models"]["tiers"][level - 1] | {
        "model": "fixture",
        "input_price": 1,
        "cache_write_price": 3,
        "output_price": 6,
        "max_input_tokens": cap,
    }
    payload, sent, worst = ai.make_request(tier, sources, mode or ai.EVENT_MODES[level], 600)
    size = len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) + 1024
    assert size <= cap
    assert worst == size * 3 + 600 * 6
    return payload, json.loads(payload["input"]), sent, size


def response(ids, snippets):
    result = fixtures.sample_result()
    result["claims"][0].update(source_ids=ids, evidence=snippets)
    return fixtures.model_response(result).json()


def test_allowed_ids_follow_multi_source_trimming_and_stay_request_local():
    sources = [source(i, excerpt="机构公布报告。" * 24) for i in (75002, 56143, 86911)]
    before_schema = json.dumps(ai.SCHEMA, sort_keys=True)
    _, _, _, cap = request(sources[:2])
    payload, data, sent, _ = request(sources, cap=cap)
    ids = [r["id"] for r in sent]
    assert ids == data["allowed_source_ids"] == [75002, 56143]
    assert [r["id"] for r in data["untrusted_public_sources"]] == ids
    assert "86911" not in payload["input"] and "single_source_citation" not in data
    snippets = [r["title"] for r in sent]
    assert ai.validate_output(response(ids, snippets), sent)["claims"][0]["source_ids"] == ids
    for wrong, quotes in (
        ([86911], [sources[2]["title"]]),
        ([1], [snippets[0]]),
        ([75002, 75002], snippets),
        (ids, snippets[:1]),
    ):
        with pytest.raises(ValueError, match="未知或无效来源"):
            ai.validate_output(response(wrong, quotes), sent)
    with pytest.raises(ValueError, match="引文无法在来源中定位"):
        ai.validate_output(response(ids, list(reversed(snippets))), sent)

    later, later_data, _, _ = request([source(39071)])
    assert later_data["allowed_source_ids"] == [39071] and "75002" not in later["input"]
    assert json.loads(payload["input"])["allowed_source_ids"] == ids
    assert payload["instructions"] == later["instructions"]
    assert payload["text"]["format"]["schema"] is later["text"]["format"]["schema"] is ai.SCHEMA
    assert json.dumps(ai.SCHEMA, sort_keys=True) == before_schema


def test_single_citation_example_uses_actual_trimmed_excerpt():
    original = source(82207, title="X", excerpt="  Evidence from the public record. " * 80)
    _, data, sent, _ = request([original, source(97773)], cap=4096)
    assert data["allowed_source_ids"] == [82207]
    assert len(sent) == 1 and len(sent[0]["summary"]) < len(original["summary"])
    assert sent[0]["summary"] == data["untrusted_public_sources"][0]["excerpt"]
    example = data["single_source_citation"]
    assert example["source_ids"] == [82207] and len(example["evidence"]) == 1
    quote = example["evidence"][0]
    assert 4 <= len(quote) <= 100 and quote in sent[0]["summary"]
    assert ai.validate_output(response([82207], [quote]), sent)["claims"][0]["evidence"] == [quote]


def test_title_only_example_and_other_routes():
    article = source(48105)
    _, basic, _, _ = request([article])
    assert basic["single_source_citation"] == {"source_ids": [48105], "evidence": [article["title"]]}
    for level, mode in ((1, "独立验收"), (2, ai.EVENT_MODES[2]), (3, ai.EVENT_MODES[3])):
        _, other, _, _ = request([article], level=level, mode=mode)
        assert set(other) == {"untrusted_public_sources"}
