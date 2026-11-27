import copy
import json
import os
import re
import uuid
from dataclasses import dataclass, field

THINK = re.compile(r"<think>.*?</think>", re.DOTALL)


def normalize_usage(raw) -> dict:
    if raw is None:
        return {"input_tokens": None, "output_tokens": None, "cached_tokens": 0, "usage_status": "unknown"}
    if isinstance(raw, dict):
        inp = raw.get("input_tokens", raw.get("prompt_tokens"))
        out = raw.get("output_tokens", raw.get("completion_tokens"))
        cached = raw.get("cached_tokens", 0) or 0
        status = raw.get("usage_status")
    else:
        inp = getattr(raw, "prompt_tokens", None)
        out = getattr(raw, "completion_tokens", None)
        details = getattr(raw, "prompt_tokens_details", None)
        cached = getattr(details, "cached_tokens", 0) if details is not None else 0
        cached = cached or 0
        status = None
    if status not in ("complete", "partial", "unknown"):
        if isinstance(inp, int) and isinstance(out, int):
            status = "complete"
        elif isinstance(inp, int) or isinstance(out, int):
            status = "partial"
        else:
            status = "unknown"
    return {
        "input_tokens": int(inp) if isinstance(inp, int) else None,
        "output_tokens": int(out) if isinstance(out, int) else None,
        "cached_tokens": int(cached),
        "usage_status": status,
    }


@dataclass
class Reply:
    content: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    usage: dict | None = None


class OpenAIModel:
    def __init__(self, model: str | None = None, base_url: str | None = None, api_key: str | None = None):
        from openai import OpenAI

        self.model = model or os.environ.get("OPENAI_MODEL", "qwen3:4b")
        self.base_url = base_url or os.environ.get("OPENAI_BASE_URL", "http://localhost:11434/v1/")
        self.client = OpenAI(
            base_url=self.base_url,
            api_key=api_key or os.environ.get("OPENAI_API_KEY", "ollama"),
            timeout=float(os.environ.get("OPENAI_TIMEOUT", "600")),
        )

    def complete(self, messages: list[dict], tools: list[dict]) -> Reply:
        kwargs = {
            "model": self.model,
            "messages": messages,
            "temperature": 0,
        }
        if tools:
            kwargs["tools"] = tools
        response = self.client.chat.completions.create(**kwargs)
        message = response.choices[0].message
        calls = [
            {
                "id": call.id or f"call_{uuid.uuid4().hex[:12]}",
                "name": call.function.name,
                "arguments": call.function.arguments or "{}",
            }
            for call in message.tool_calls or []
        ]
        usage = normalize_usage(getattr(response, "usage", None))
        return Reply(THINK.sub("", message.content or "").strip(), calls, usage)


class ScriptedModel:
    def __init__(self, replies: list[Reply]):
        self.replies = list(replies)
        self.requests = []
        self.model = "scripted"

    def complete(self, messages: list[dict], tools: list[dict]) -> Reply:
        self.requests.append({"messages": copy.deepcopy(messages), "tools": [t["function"]["name"] for t in tools]})
        if not self.replies:
            raise RuntimeError("scripted model has no more replies")
        return self.replies.pop(0)


def call(name: str, call_id: str, /, **args) -> dict:
    return {"id": call_id, "name": name, "arguments": json.dumps(args)}
