"""Local-Only OpenAI-Compatible LLM & Embedding Client for RegMap (Phase 3).

Strictly enforces local-first privacy:
- Only localhost / 127.0.0.1 / private RFC1918 LAN IPs / explicitly configured
  private internal hostnames are permitted.
- Public cloud LLM APIs (OpenAI, Anthropic, Google Gemini, etc.) are blocked
  by default with LocalEndpointViolationError.
- Targets local Ollama OpenAI-compatible endpoints (e.g. http://localhost:11434/v1)
  with low temperature (0.1), strict JSON parsing, validation, and automatic retries.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

import requests

DEFAULT_LOCAL_LLM_BASE_URL = "http://localhost:11434/v1"
DEFAULT_CHAT_MODEL = "qwen2.5:7b"
DEFAULT_EMBEDDING_MODEL = "bge-m3"

RECOMMENDED_CHAT_MODELS: tuple[str, ...] = (
    "qwen2.5:7b",
    "typhoon2",
    "llama3.1:8b",
    "qwen2.5:14b",
)

RECOMMENDED_EMBEDDING_MODELS: tuple[str, ...] = (
    "bge-m3",
    "nomic-embed-text",
    "mxbai-embed-large",
)

_BUILTIN_LOCAL_HOSTS: frozenset[str] = frozenset(
    {
        "localhost",
        "127.0.0.1",
        "::1",
        "host.docker.internal",
        "ollama",
        "ollama.local",
    }
)

_PUBLIC_CLOUD_HOST_SUFFIXES: tuple[str, ...] = (
    "openai.com",
    "anthropic.com",
    "googleapis.com",
    "azure.com",
    "bedrock.amazonaws.com",
    "cohere.ai",
    "mistral.ai",
    "groq.com",
    "together.xyz",
    "openrouter.ai",
    "deepseek.com",
    "perplexity.ai",
    "huggingface.co",
)


class LocalEndpointViolationError(ValueError):
    """Raised when a configured LLM/VLM endpoint violates RegMap's local-only guard."""


class LocalLLMConnectionError(RuntimeError):
    """Raised when the local LLM or embedding server cannot be reached or errors."""


class LocalLLMJSONError(ValueError):
    """Raised when the local LLM fails to return valid structured JSON after retries."""


def _parse_extra_allowed_hosts(
    extra_allowed_hosts: Iterable[str] | None = None,
) -> set[str]:
    """Combine explicitly passed private hostnames with REGMAP_ALLOWED_INTERNAL_HOSTS."""
    allowed: set[str] = set()
    env_raw = os.environ.get("REGMAP_ALLOWED_INTERNAL_HOSTS", "")
    for item in env_raw.split(","):
        cleaned = item.strip().lower()
        if cleaned:
            allowed.add(cleaned)
    if extra_allowed_hosts:
        for item in extra_allowed_hosts:
            cleaned = str(item).strip().lower()
            if cleaned:
                allowed.add(cleaned)
    return allowed


def _is_blocked_public_cloud_host(host: str) -> bool:
    """Return True if host matches a known public cloud LLM provider domain."""
    return any(
        host == suffix or host.endswith(f".{suffix}")
        for suffix in _PUBLIC_CLOUD_HOST_SUFFIXES
    )


def validate_local_endpoint_url(
    base_url: str,
    extra_allowed_hosts: Iterable[str] | None = None,
) -> str:
    """Enforce RegMap's Local-Only URL Guard for LLM, VLM, and embedding endpoints.

    Allowed targets:
    - Loopback hosts: localhost, 127.0.0.1, ::1, host.docker.internal, ollama
    - Private RFC1918 / link-local / loopback IP addresses
    - Explicitly configured private internal hostnames (via `extra_allowed_hosts`
      or `REGMAP_ALLOWED_INTERNAL_HOSTS`), excluding known public cloud LLM domains

    Raises:
        LocalEndpointViolationError: If the scheme is invalid or the host is external/public.
    """
    raw = (base_url or "").strip()
    if not raw:
        raise LocalEndpointViolationError("Local endpoint URL cannot be empty.")

    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        raise LocalEndpointViolationError(
            f"Local endpoint '{raw}' must use http:// or https://."
        )

    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise LocalEndpointViolationError(f"Invalid local endpoint URL: '{raw}'.")

    if _is_blocked_public_cloud_host(host):
        raise LocalEndpointViolationError(
            f"Blocked public cloud LLM endpoint '{raw}'. RegMap enforces local-first privacy: "
            "external cloud APIs are strictly prohibited."
        )

    if host in _BUILTIN_LOCAL_HOSTS:
        return raw.rstrip("/")

    allowed_internal = _parse_extra_allowed_hosts(extra_allowed_hosts)
    if host in allowed_internal:
        return raw.rstrip("/")

    try:
        ip = ipaddress.ip_address(host)
        if (ip.is_loopback or ip.is_private) and not ip.is_unspecified:
            return raw.rstrip("/")
    except ValueError:
        pass

    raise LocalEndpointViolationError(
        f"Blocked external endpoint '{raw}'. RegMap enforces local-first privacy: "
        "only localhost, 127.0.0.1, private LAN IPs, or explicitly configured private "
        "internal endpoints (e.g., http://localhost:11434/v1) are permitted."
    )


def derive_ollama_root_url(base_url: str) -> str:
    """Derive the root Ollama server URL from an OpenAI-compatible `/v1` base URL."""
    clean = base_url.strip().rstrip("/")
    for suffix in (
        "/v1/chat/completions",
        "/chat/completions",
        "/v1/embeddings",
        "/v1",
    ):
        if clean.lower().endswith(suffix):
            return clean[: -len(suffix)].rstrip("/")
    return clean


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Extract and parse a JSON object from an LLM completion string.

    Handles raw JSON, markdown fenced JSON blocks, and stray prose around the payload.
    """
    if not raw_text or not raw_text.strip():
        raise LocalLLMJSONError("LLM returned an empty response when JSON was expected.")

    cleaned = raw_text.strip()

    # 1. Direct parse
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
        raise LocalLLMJSONError(f"Expected JSON object, got {type(parsed).__name__}.")
    except json.JSONDecodeError:
        pass

    # 2. Markdown code fence ```json { ... } ```
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, re.S | re.I)
    if fence_match:
        candidate = fence_match.group(1).strip()
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            cleaned = candidate

    # 3. Outermost { ... } slice
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        candidate = cleaned[start : end + 1]
        # Strip common trailing commas before } or ]
        candidate_fixed = re.sub(r",\s*([}\]])", r"\1", candidate)
        for attempt in (candidate, candidate_fixed):
            try:
                parsed = json.loads(attempt)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                continue

    raise LocalLLMJSONError(
        f"Failed to parse valid JSON object from LLM response: {raw_text[:240]!r}"
    )


def _model_matches(requested: str, available_models: list[str]) -> bool:
    """Match Ollama model tags leniently (e.g., 'bge-m3' matches 'bge-m3:latest')."""
    req = requested.strip().lower()
    if not req:
        return False
    req_base = req.split(":", 1)[0]
    for m in available_models:
        cand = m.strip().lower()
        if cand == req or cand == f"{req}:latest":
            return True
        if ":" not in req and cand.split(":", 1)[0] == req_base:
            return True
    return False


@dataclass
class HealthCheckResult:
    """Result from checking local Ollama / OpenAI-compatible server reachability."""

    reachable: bool
    base_url: str
    server_url: str
    chat_model: str
    chat_model_available: bool
    embedding_model: str
    embedding_model_available: bool
    available_models: list[str] = field(default_factory=list)
    latency_ms: float = 0.0
    status_message: str = ""
    error: str | None = None


class LocalLLMClient:
    """Clean local-only OpenAI-compatible LLM & Ollama embedding client."""

    def __init__(
        self,
        base_url: str = DEFAULT_LOCAL_LLM_BASE_URL,
        chat_model: str = DEFAULT_CHAT_MODEL,
        embedding_model: str = DEFAULT_EMBEDDING_MODEL,
        temperature: float = 0.1,
        timeout_seconds: float = 60.0,
        max_retries: int = 2,
        extra_allowed_hosts: Iterable[str] | None = None,
        api_key: str = "ollama",
    ) -> None:
        self.extra_allowed_hosts = tuple(extra_allowed_hosts) if extra_allowed_hosts else ()
        self.base_url = validate_local_endpoint_url(
            base_url, extra_allowed_hosts=self.extra_allowed_hosts
        )
        self.server_url = derive_ollama_root_url(self.base_url)
        self.chat_model = chat_model.strip() or DEFAULT_CHAT_MODEL
        self.embedding_model = embedding_model.strip() or DEFAULT_EMBEDDING_MODEL
        self.temperature = float(temperature)
        self.timeout_seconds = float(timeout_seconds)
        self.max_retries = max(0, int(max_retries))
        self.api_key = api_key

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def check_health(self, timeout_seconds: float = 4.0) -> HealthCheckResult:
        """Check whether the local Ollama server and configured models are reachable."""
        start = time.perf_counter()
        models: list[str] = []
        last_error: str | None = None

        # 1. Try native Ollama /api/tags first
        tags_url = f"{self.server_url}/api/tags"
        try:
            resp = requests.get(tags_url, timeout=timeout_seconds)
            if resp.ok:
                data = resp.json()
                models = [
                    str(m.get("name") or m.get("model") or "").strip()
                    for m in (data.get("models") or [])
                    if isinstance(m, dict)
                ]
                models = [m for m in models if m]
                latency = (time.perf_counter() - start) * 1000.0
                chat_ok = _model_matches(self.chat_model, models)
                emb_ok = _model_matches(self.embedding_model, models)
                msg = (
                    f"Connected to local server ({len(models)} model(s) installed)."
                    if chat_ok
                    else f"Server reachable, but chat model '{self.chat_model}' was not found locally."
                )
                return HealthCheckResult(
                    reachable=True,
                    base_url=self.base_url,
                    server_url=self.server_url,
                    chat_model=self.chat_model,
                    chat_model_available=chat_ok,
                    embedding_model=self.embedding_model,
                    embedding_model_available=emb_ok,
                    available_models=models,
                    latency_ms=round(latency, 1),
                    status_message=msg,
                    error=None,
                )
            last_error = f"HTTP {resp.status_code} from {tags_url}"
        except requests.RequestException as exc:
            last_error = str(exc)

        # 2. Fallback to OpenAI-compatible /v1/models
        models_url = (
            f"{self.base_url}/models"
            if not self.base_url.endswith("/models")
            else self.base_url
        )
        try:
            resp = requests.get(
                models_url, headers=self._headers(), timeout=timeout_seconds
            )
            if resp.ok:
                data = resp.json()
                models = [
                    str(m.get("id") or "").strip()
                    for m in (data.get("data") or [])
                    if isinstance(m, dict)
                ]
                models = [m for m in models if m]
                latency = (time.perf_counter() - start) * 1000.0
                chat_ok = _model_matches(self.chat_model, models)
                emb_ok = _model_matches(self.embedding_model, models)
                msg = (
                    f"Connected to local OpenAI-compatible server ({len(models)} model(s))."
                    if chat_ok
                    else f"Server reachable, but chat model '{self.chat_model}' was not listed."
                )
                return HealthCheckResult(
                    reachable=True,
                    base_url=self.base_url,
                    server_url=self.server_url,
                    chat_model=self.chat_model,
                    chat_model_available=chat_ok,
                    embedding_model=self.embedding_model,
                    embedding_model_available=emb_ok,
                    available_models=models,
                    latency_ms=round(latency, 1),
                    status_message=msg,
                    error=None,
                )
            last_error = f"HTTP {resp.status_code} from {models_url}"
        except requests.RequestException as exc:
            last_error = str(exc)

        latency = (time.perf_counter() - start) * 1000.0
        return HealthCheckResult(
            reachable=False,
            base_url=self.base_url,
            server_url=self.server_url,
            chat_model=self.chat_model,
            chat_model_available=False,
            embedding_model=self.embedding_model,
            embedding_model_available=False,
            available_models=[],
            latency_ms=round(latency, 1),
            status_message=(
                f"Local LLM server unreachable at {self.base_url}. "
                "Offline deterministic fallback remains available."
            ),
            error=last_error,
        )

    def chat_json(
        self,
        system_prompt: str,
        user_prompt: str,
        required_keys: Iterable[str] | None = None,
        validator: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_retries: int | None = None,
    ) -> dict[str, Any]:
        """Request strict JSON output from the local LLM with retry & validation.

        Args:
            system_prompt: System role instructions (JSON output format rules).
            user_prompt: Task prompt containing regulatory/policy context.
            required_keys: Optional keys that must be present in the returned JSON object.
            validator: Optional callable validating/normalizing the parsed dict;
                raising ValueError triggers a corrective retry.
            temperature: Override default temperature (defaults to 0.1).
            max_retries: Override client max_retries.

        Returns:
            Validated Python dictionary parsed from the LLM JSON response.
        """
        safe_base = validate_local_endpoint_url(
            self.base_url, extra_allowed_hosts=self.extra_allowed_hosts
        )
        endpoint = (
            safe_base
            if safe_base.endswith("/chat/completions")
            else f"{safe_base}/chat/completions"
        )

        retries = self.max_retries if max_retries is None else max(0, int(max_retries))
        req_keys = list(required_keys) if required_keys else []
        temp = self.temperature if temperature is None else float(temperature)

        messages: list[dict[str, str]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        last_err: Exception | None = None
        use_response_format = True

        for attempt in range(retries + 1):
            payload: dict[str, Any] = {
                "model": self.chat_model,
                "temperature": temp,
                "messages": messages,
            }
            if use_response_format:
                payload["response_format"] = {"type": "json_object"}

            try:
                resp = requests.post(
                    endpoint,
                    headers=self._headers(),
                    json=payload,
                    timeout=self.timeout_seconds,
                )
                # Some older local OpenAI-compatible servers reject response_format
                if resp.status_code == 400 and use_response_format:
                    use_response_format = False
                    payload.pop("response_format", None)
                    resp = requests.post(
                        endpoint,
                        headers=self._headers(),
                        json=payload,
                        timeout=self.timeout_seconds,
                    )
                resp.raise_for_status()
                body = resp.json()
            except requests.RequestException as exc:
                raise LocalLLMConnectionError(
                    f"Local LLM request failed at {endpoint}: {exc}"
                ) from exc
            except ValueError as exc:
                raise LocalLLMConnectionError(
                    f"Local LLM returned non-JSON HTTP body from {endpoint}: {exc}"
                ) from exc

            try:
                raw_content = body["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError) as exc:
                raise LocalLLMConnectionError(
                    f"Unexpected OpenAI-compatible response shape from {endpoint}: {body!r}"
                ) from exc

            try:
                parsed = extract_json_object(str(raw_content))
                missing = [k for k in req_keys if k not in parsed]
                if missing:
                    raise LocalLLMJSONError(
                        f"JSON response missing required key(s): {', '.join(missing)}"
                    )
                if validator is not None:
                    parsed = validator(parsed)
                return parsed
            except (LocalLLMJSONError, ValueError, TypeError) as exc:
                last_err = exc
                if attempt >= retries:
                    break
                messages.append({"role": "assistant", "content": str(raw_content)})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"Your previous response was invalid ({exc}). "
                            "Return ONLY a single valid JSON object matching the exact schema, "
                            "with no markdown fences or extra commentary."
                        ),
                    }
                )

        raise LocalLLMJSONError(
            f"Local LLM failed JSON validation after {retries + 1} attempt(s): {last_err}"
        )

    def embed_texts(
        self,
        texts: list[str],
        model: str | None = None,
        timeout_seconds: float | None = None,
    ) -> list[list[float]]:
        """Generate dense vector embeddings via local Ollama `/api/embeddings`.

        Args:
            texts: List of text strings to embed locally.
            model: Optional embedding model override (defaults to `self.embedding_model`).
            timeout_seconds: Optional per-request timeout.

        Returns:
            List of float embedding vectors in the same order as `texts`.
        """
        if not texts:
            return []

        validate_local_endpoint_url(
            self.base_url, extra_allowed_hosts=self.extra_allowed_hosts
        )
        emb_model = (model or self.embedding_model).strip() or DEFAULT_EMBEDDING_MODEL
        timeout = (
            float(timeout_seconds)
            if timeout_seconds is not None
            else min(self.timeout_seconds, 15.0)
        )

        embeddings_url = f"{self.server_url}/api/embeddings"
        vectors: list[list[float]] = []

        for text in texts:
            try:
                resp = requests.post(
                    embeddings_url,
                    json={"model": emb_model, "prompt": text},
                    timeout=timeout,
                )
                resp.raise_for_status()
                data = resp.json()
            except requests.RequestException as exc:
                raise LocalLLMConnectionError(
                    f"Local embedding request failed at {embeddings_url}: {exc}"
                ) from exc
            except ValueError as exc:
                raise LocalLLMConnectionError(
                    f"Invalid JSON from local embedding endpoint {embeddings_url}: {exc}"
                ) from exc

            vec = data.get("embedding")
            if not isinstance(vec, list) or not vec:
                # Fallback check for Ollama /api/embed style {"embeddings": [[...]]}
                vecs = data.get("embeddings")
                if isinstance(vecs, list) and vecs and isinstance(vecs[0], list):
                    vec = vecs[0]
                else:
                    raise LocalLLMConnectionError(
                        f"Local embedding endpoint {embeddings_url} returned empty vector for model '{emb_model}'."
                    )
            vectors.append([float(v) for v in vec])

        return vectors
