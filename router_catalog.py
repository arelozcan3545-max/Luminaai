"""OpenRouter hesap kataloğu, yetenek denetimi ve maliyet sınırı."""
import math
import os
import threading
import time
from collections import defaultdict

import requests

BASE = "https://openrouter.ai/api/v1"
_lock = threading.Lock()
_cache = {}
_until = 0
_cooldowns = {}
_stats = defaultdict(lambda: dict(requests=0, errors=0, latency_ms=0, cost_usd=0.0, prompt_tokens=0, completion_tokens=0))


class RouterModelUnavailable(ValueError):
    """Seçilen model hesap kataloğundan kaldırıldı."""


class RouterContentRejected(ValueError):
    """Sağlayıcının güvenlik reddi başka modele yönlendirilemez."""


def check_rejection(data):
    error = data.get("error") or {}
    if error.get("code") in (403, "403") or any(
        choice.get("finish_reason") == "content_filter" for choice in data.get("choices", [])
    ):
        raise RouterContentRejected("İstek sağlayıcının güvenlik filtresi tarafından reddedildi.")


def headers():
    return {"Authorization": "Bearer " + os.environ.get("OPENROUTER_API_KEY", "").strip()}


def catalog():
    global _cache, _until
    if not os.getenv("OPENROUTER_API_KEY", "").strip():
        return {}
    with _lock:
        if time.monotonic() >= _until:
            try:
                res = requests.get(BASE + "/models/user", headers=headers(), timeout=(3, 8))
                res.raise_for_status()
                rows = {}
                for m in res.json()["data"]:
                    arch = m.get("architecture") or {}
                    rows[m["id"]] = dict(id=m["id"], name=m.get("name") or m["id"],
                        provider="openrouter", inputs=arch.get("input_modalities", []),
                        outputs=arch.get("output_modalities", []), context_length=m.get("context_length"),
                        pricing=m.get("pricing") or {}, streaming=m.get("streaming"), supported_parameters=m.get("supported_parameters") or [])
                _cache, _until = rows, time.monotonic() + 900
            except (requests.RequestException, KeyError, TypeError, ValueError):
                _cache, _until = {}, time.monotonic() + 30
        return dict(_cache)


def budget(model, messages, tokens, output="text"):
    """Return routing price caps only for requests within the operator's budget."""
    if not model or output not in model["outputs"] or "text" not in model["inputs"]:
        raise ValueError("Bu model istenen giriş veya çıkış biçimini desteklemiyor.")
    units = 128
    has_image = False
    for msg in messages:
        parts = msg["content"]
        if isinstance(parts, str):
            units += len(parts.encode()) + 32
        else:
            for part in parts:
                if part["type"] == "image_url":
                    has_image = True
                    units += 8192
                else:
                    units += len(part.get("text","").encode()) + 32
    if has_image and "image" not in model["inputs"]:
        raise ValueError("Model görsel girdisi kabul etmiyor.")
    try:
        prices = {k:float(v) for k,v in model["pricing"].items()}
        cap = float(os.getenv("OPENROUTER_MAX_REQUEST_USD", "0"))
        input_rate, output_rate = prices["prompt"], prices["completion"]
        estimate = units * input_rate + tokens * output_rate + prices.get("request", 0)
        unknown = any(v for k,v in prices.items() if k not in ("prompt","completion","request","input_cache_read"))
        valid = all(math.isfinite(p) and p >= 0 for p in (*prices.values(),cap))
        valid = valid and not unknown and estimate <= cap and prices.get("input_cache_read",0) <= input_rate
        valid = valid and (not model["context_length"] or units+tokens <= model["context_length"])
        if (has_image or output == "image") and any(prices.values()):
            valid = False  # Variable media/token charges lack a reliable per-request upper bound.
    except (ValueError, KeyError, TypeError, OverflowError):
        valid = False
    if not valid:
        raise ValueError("Modelin maliyeti veya bağlamı sunucu sınırını aşıyor.")
    return {"max_price":{"prompt":input_rate*1e6,"completion":output_rate*1e6,"request":prices.get("request",0),"image":0}}


def completion(model_id, messages, tokens, *, stream=False, output="text", ratio=None, temperature=None, effort=None):
    info = catalog().get(model_id)
    if not info:
        raise RouterModelUnavailable("Seçilen OpenRouter modeli bu hesapta kullanılamıyor.")
    caps = budget(info, messages, tokens, output)
    payload = dict(model=model_id, messages=messages, max_tokens=tokens, provider=caps, stream=stream)
    supported = info.get("supported_parameters", [])
    if temperature is not None and "temperature" in supported:
        payload["temperature"] = temperature
    if effort in ("low","medium","high") and "reasoning" in supported:
        payload["reasoning"] = {"effort":effort}
    if output == "image":
        payload.update(modalities=[x for x in ("text","image") if x in info["outputs"]], image_config={"aspect_ratio":ratio})
    return payload


def record(model, started, success, cost=0, usage=None):
    with _lock:
        row = _stats[model]
        for key in ("prompt_tokens","completion_tokens"):
            value=(usage or {}).get(key)
            if type(value) is int and value >= 0:
                row[key]+=value
        row["requests"] += 1
        row["errors"] += int(not success)
        row["latency_ms"] += round((time.monotonic()-started)*1000)
        if isinstance(cost,(int,float)) and math.isfinite(cost):
            row["cost_usd"] += max(cost,0)


def metrics():
    with _lock:
        return {k:dict(v) for k,v in _stats.items()}


def run(payload):
    started = time.monotonic()
    model = payload["model"]
    with _lock:
        if _cooldowns.get(model,0) > started:
            raise ValueError("Model istek sınırında. Daha sonra tekrar deneyin.")
    usage = {}
    ok, cost = False, 0
    try:
        with requests.post(BASE + "/chat/completions", headers=headers(), json=payload,
                           stream=payload["stream"], timeout=(8,90)) as res:
            if res.status_code == 429:
                try:
                    delay=int(res.headers.get("Retry-After",60))
                except (TypeError,ValueError):
                    delay=60
                with _lock:
                    _cooldowns[model]=time.monotonic()+max(1,min(3600,delay))
                raise ValueError("OpenRouter istek sınırına ulaşıldı.")
            if res.status_code == 403:
                raise RouterContentRejected("Sağlayıcı bu isteğe izin vermedi.")
            res.raise_for_status()
            if payload["stream"]:
                import json
                res.encoding = "utf-8"
                finished = False
                for line in res.iter_lines(chunk_size=1, decode_unicode=True):
                    if not line.startswith("data:"): continue
                    raw = line[5:].strip()
                    if raw == "[DONE]":
                        finished = True
                        break
                    data = json.loads(raw)
                    check_rejection(data)
                    if data.get("error"): raise ValueError("Akış sağlayıcı tarafından durduruldu.")
                    usage.update(data.get("usage") or {})
                    cost = usage.get("cost",cost)
                    for choice in data.get("choices", []):
                        if choice.get("delta",{}).get("content"):
                            yield choice["delta"]["content"]
                if not finished:
                    raise ValueError("Akış tamamlanmadan bağlantı kapandı.")
            else:
                data = res.json()
                check_rejection(data)
                usage.update(data.get("usage") or {})
                cost = usage.get("cost",0)
                msg = data["choices"][0]["message"]
                if "image" in payload.get("modalities",[]):
                    yield msg["images"][0]["image_url"]["url"]
                elif msg.get("content"):
                    yield msg["content"]
                else:
                    raise ValueError("Boş model yanıtı.")
            ok = True
    except RouterContentRejected:
        raise
    except (requests.RequestException, ValueError, KeyError, IndexError, TypeError) as exc:
        raise ValueError("OpenRouter isteği tamamlanamadı.") from exc
    finally:
        record(payload["model"],started,ok,cost,usage)

