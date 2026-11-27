"""Ollama's chat API with tools, streamed (one JSON object per line)."""

import json

import requests


class OllamaError(RuntimeError):
    """Ollama is unreachable or refused the request; the message is shown."""


class OllamaChat:
    def __init__(self, base_url, timeout=240, keep_alive=""):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.keep_alive = keep_alive

    def chat(self, model, messages, tools=None, options=None, stream=True):
        """Yield the streamed chunks (dicts with a ``message``)."""

        payload = {"model": model, "messages": messages, "stream": stream,
                   "options": options or {}}
        if tools:
            payload["tools"] = tools
        if self.keep_alive:
            payload["keep_alive"] = self.keep_alive
        try:
            response = requests.post(f"{self.base_url}/api/chat", json=payload,
                                     stream=stream, timeout=(5, self.timeout))
        except requests.RequestException as exc:
            raise OllamaError(f"Ollama is not reachable at {self.base_url} "
                              f"({type(exc).__name__}).") from None
        with response:
            if response.status_code != 200:
                try:
                    detail = response.json().get("error", "")
                except ValueError:
                    detail = response.text[:300]
                raise OllamaError(f"Ollama refused the request (HTTP "
                                  f"{response.status_code}): {detail}")
            for line in response.iter_lines():
                if not line:
                    continue
                chunk = json.loads(line)
                if chunk.get("error"):
                    raise OllamaError(f"Ollama: {chunk['error']}")
                yield chunk


def capabilities(base_url, model, timeout=5):
    """The model's capabilities (``["completion", "tools", ...]``), or None
    when Ollama does not answer or does not know the model."""

    try:
        response = requests.post(f"{base_url.rstrip('/')}/api/show",
                                 json={"model": model}, timeout=timeout)
        if response.status_code != 200:
            return None
        return response.json().get("capabilities") or []
    except (requests.RequestException, ValueError):
        return None
