"""LangChain adapters for local OpenAI-compatible models and Ollama."""
import os
import threading
import time
from functools import lru_cache

import httpx
from langchain_openai import ChatOpenAI
from langchain_core.messages import convert_to_messages
from openai import OpenAIError

_slots = threading.BoundedSemaphore(int(os.getenv("TL_MODEL_SLOTS", "2")))


@lru_cache(maxsize=12)
def _model(url: str, alias: str, timeout: int):
    return ChatOpenAI(
        model=alias, api_key="local", base_url=url.rstrip("/") + "/v1",
        temperature=0, timeout=timeout, max_retries=0, use_responses_api=False,
        http_client=httpx.Client(trust_env=False, timeout=timeout),
    )


def complete(url, body, timeout=50):
    """Bound model concurrency and pass llama.cpp's schema unchanged."""
    opts = {"max_tokens": body["max_tokens"]}
    if body.get("response_format"):
        opts["response_format"] = body["response_format"]
    if not _slots.acquire(timeout=12):
        raise OSError("本机模型繁忙")
    try:
        model = _model(url, body["model"], timeout)
        started = time.monotonic()
        answer = model.bind(**opts).invoke(convert_to_messages(body["messages"]))
        usage = answer.usage_metadata or {}
        text = answer.text.strip()
        if not text:
            raise ValueError("empty model output")
        return text, {"input": usage.get("input_tokens", 0),
                      "output": usage.get("output_tokens", 0),
                      "ms": round((time.monotonic() - started) * 1000)}
    except (OpenAIError, httpx.HTTPError) as exc:
        raise OSError("本机推理服务不可用") from exc
    finally:
        _slots.release()
