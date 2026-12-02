"""卡片与 Standard 短上下文价目表交叉核对。仅在当前账户可见时推荐。"""

from datetime import date
import hashlib
import json

VERSION = "2026-12-02"
PRICING = "https://developers.openai.com/api/docs/pricing"
MODEL_DOCS = "https://developers.openai.com/api/docs/models/"
DAYS_VALID = 30
# 输入、缓存读取、输出、30 分钟缓存写入，均为美元/百万 Token。
RATES = {
    "gpt-6-luna": (0.1, 0.01, 0.5, 0.125),
    "gpt-6.1-terra": (1, 0.05, 5, 1.25),
    "gpt-6.2-sol": (2, 0.1, 10, 2.5),
    "gpt-6.2-astra": (8, 0.4, 40, 10),
    "gpt-5.4-mini": (0.75, 0.075, 4.5, 0.75),
}
ORDER = ("gpt-6-luna", "gpt-5.4-mini", "gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.2-astra")
PREFERRED = ("gpt-6-luna", "gpt-6.2-sol", "gpt-6.2-astra")
PROFILES = {
    "economy": ((500, 100, 6000), (850, 8, 9000), (1400, 1, 12000)),
    "balanced": ((800, 450, 9000), (1500, 35, 14000), (2600, 3, 21000)),
    "quality": ((1000, 700, 12000), (2000, 50, 19000), (3600, 5, 27000)),
}


def fresh(stamp, today):
    try:
        return 0 <= (today - date.fromisoformat(stamp)).days <= DAYS_VALID
    except (ValueError, TypeError):
        return False


def signature(cfg):
    return hashlib.sha256(json.dumps([cfg["mode"], cfg["tiers"]], sort_keys=True).encode()).hexdigest()


def capabilities(name):
    efforts = ["low", "medium", "high", "xhigh"]
    if name != "gpt-5.4-mini":
        efforts.append("max")
    if name in {"gpt-6-luna", "gpt-6.1-terra", "gpt-5.4-mini"}:
        efforts.insert(0, "none")
    return {
        "context_window": 400000 if name == "gpt-5.4-mini" else 1050000,
        "max_output_tokens": 128000,
        "reasoning": efforts,
        "structured_outputs": True,
        "responses": True,
        "url": MODEL_DOCS + name,
        "service_tier": "default",
        "reasoning_billing": "计入输出 Token",
        "tool_cost_usd": 0,
    }


def recommend(cfg, mode, today):
    visible = [name for name in ORDER if name in cfg["verified_models"]]
    official = cfg["base_url"] == "https://api.openai.com/v1"
    available = bool(visible) and official and fresh(VERSION, today)
    notes, tiers = [], []
    if not available:
        notes.append("需要官方端点、当前账户可见的受支持模型和有效官方价格；其他型号可手工核实价格。")
    else:
        for index, preferred in enumerate(PREFERRED):
            target = ORDER.index(preferred)
            name = min(visible, key=lambda n: (abs(ORDER.index(n) - target), ORDER.index(n)))
            if name != preferred:
                notes.append(f"第 {index + 1} 级未见 {preferred}，使用目录中可见的 {name}。")
            amount, cached, output, write = RATES[name]
            cap, limit, inputs = PROFILES[mode][index]
            tiers.append(
                {
                    "tier": index + 1,
                    "model": name,
                    "input_price": amount,
                    "cached_price": cached,
                    "output_price": output,
                    "cache_write_price": write,
                    "price_checked_at": VERSION,
                    "max_output_tokens": cap,
                    "max_input_tokens": inputs,
                    "daily_limit": limit,
                    "reasoning": ["low", "medium", "high"][index],
                    "timeout_seconds": (35, 60, 100)[index],
                    "retries": 1,
                    "concurrency": 2 if index == 0 else 1,
                    "allow_fallback": True,
                }
            )
    return {
        "mode": mode,
        "tiers": tiers,
        "notes": notes,
        "available": available,
        "catalog_version": VERSION,
        "price_url": PRICING,
        "capabilities": {n: capabilities(n) for n in visible} if official else {},
    }
