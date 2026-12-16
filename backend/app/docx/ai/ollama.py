"""Local models through Ollama (http://localhost:11434, or OLLAMA_HOST).

Nothing leaves the machine: the page image and text go to the local Ollama
server only. Standard library HTTP, so no new dependency.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field


def base_url() -> str:
    host = os.environ.get("OLLAMA_HOST", "").strip() or "http://localhost:11434"
    if not host.startswith("http"):
        host = "http://" + host
    if host.count(":") == 1:  # bare host name
        host += ":11434"
    return host.rstrip("/")


class OllamaError(RuntimeError):
    pass


class Cancelled(RuntimeError):
    pass


def _req(path: str, body: dict | None = None, timeout: float = 10):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base_url() + path, data=data, headers={"Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=timeout)


def _json(path: str, body: dict | None = None, timeout: float = 10) -> dict:
    with _req(path, body, timeout) as r:
        return json.load(r)


@dataclass
class ModelInfo:
    name: str
    size_bytes: int
    parameters: str
    family: str
    vision: bool
    thinking: bool  # the model writes thinking tokens first (slow on CPU)
    loaded: bool = False


@dataclass
class Status:
    reachable: bool
    url: str
    version: str | None = None
    models: list[ModelInfo] = field(default_factory=list)
    error: str | None = None


def status() -> Status:
    url = base_url()
    try:
        version = _json("/api/version", timeout=3).get("version")
        tags = _json("/api/tags", timeout=5).get("models", [])
        try:
            loaded = {m["name"] for m in _json("/api/ps", timeout=3).get("models", [])}
        except Exception:
            loaded = set()
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        return Status(False, url, error=f"Ollama is not running at {url} ({getattr(exc, 'reason', exc)}).")
    models = []
    for m in tags:
        caps: list[str] = []
        try:
            caps = _json("/api/show", {"model": m["name"]}, timeout=10).get("capabilities") or []
        except Exception:
            pass
        d = m.get("details") or {}
        models.append(
            ModelInfo(
                name=m["name"],
                size_bytes=int(m.get("size") or 0),
                parameters=d.get("parameter_size") or "",
                family=d.get("family") or "",
                vision="vision" in caps,
                thinking="thinking" in caps,
                loaded=m["name"] in loaded,
            )
        )
    return Status(True, url, version, models)


@dataclass
class ChatResult:
    content: str
    prompt_tokens: int
    output_tokens: int
    prompt_seconds: float
    output_seconds: float
    load_seconds: float
    total_seconds: float
    done_reason: str


def chat(
    model: str,
    system: str,
    user: str,
    images: list[bytes] | None = None,
    schema: dict | None = None,
    num_ctx: int = 16384,
    num_predict: int = 4096,
    on_progress=None,
    cancel: threading.Event | None = None,
    timeout: float = 1800,
) -> ChatResult:
    """One chat turn, streamed so progress can be shown and the run cancelled.
    on_progress(phase, output_tokens): phase 'reading' until the first token
    (loading the model and reading the prompt), then 'writing'."""
    import base64

    body = {
        "model": model,
        "stream": True,
        "think": False,
        "keep_alive": "15m",
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user, **({"images": [base64.b64encode(i).decode() for i in images]} if images else {})},
        ],
        "options": {"temperature": 0, "seed": 7, "num_ctx": num_ctx, "num_predict": num_predict},
    }
    if schema is not None:
        body["format"] = schema
    t0 = time.perf_counter()
    if on_progress:
        on_progress("reading", 0)
    parts: list[str] = []
    n = 0
    final: dict = {}
    try:
        resp = _req("/api/chat", body, timeout=timeout)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        raise OllamaError(f"Ollama refused the request ({exc.code}): {detail}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise OllamaError(f"Ollama is not reachable at {base_url()}: {getattr(exc, 'reason', exc)}") from exc
    with resp:
        for line in resp:
            if cancel is not None and cancel.is_set():
                raise Cancelled("cancelled")
            if not line.strip():
                continue
            msg = json.loads(line)
            if msg.get("error"):
                raise OllamaError(str(msg["error"]))
            piece = (msg.get("message") or {}).get("content") or ""
            if piece:
                parts.append(piece)
                n += 1
                if on_progress:
                    on_progress("writing", n)
            if msg.get("done"):
                final = msg
                break
    ns = 1e9
    return ChatResult(
        content="".join(parts),
        prompt_tokens=int(final.get("prompt_eval_count") or 0),
        output_tokens=int(final.get("eval_count") or n),
        prompt_seconds=(final.get("prompt_eval_duration") or 0) / ns,
        output_seconds=(final.get("eval_duration") or 0) / ns,
        load_seconds=(final.get("load_duration") or 0) / ns,
        total_seconds=time.perf_counter() - t0,
        done_reason=str(final.get("done_reason") or ""),
    )
