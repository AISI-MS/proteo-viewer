"""0o600 runtime model settings persistence for Agent Cases (UI overrides env without restart)."""

from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.agent_import.errors import AgentImportError
from app.core.config import settings

_SETTINGS_FILENAME = ".viewer-agent-model.json"
_LOCK = threading.Lock()
_DEFAULT_UI_MAX_OUTPUT_TOKENS = 32768
_MIN_OUTPUT_TOKENS = 1024
_MAX_OUTPUT_TOKENS = 65536
_ALLOWED_EFFORTS = frozenset({"low", "medium", "high"})


@dataclass(frozen=True)
class EffectiveModelSettings:
    base_url: str
    api_key: str
    model: str
    reasoning_effort: str
    max_output_tokens_override: int | None
    source: str  # "ui" | "env" | "unconfigured"

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key and self.model)


def _settings_file() -> Path:
    return settings.resolved_data_root / _SETTINGS_FILENAME


def _mask_key(key: str) -> str | None:
    cleaned = key.strip()
    if not cleaned:
        return None
    if len(cleaned) <= 8:
        return "*" * len(cleaned)
    return f"{cleaned[:3]}...{cleaned[-4:]}"


def _read_persisted_raw() -> dict[str, Any]:
    path = _settings_file()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_persisted_atomic(payload: dict[str, Any]) -> None:
    path = _settings_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".viewer-model-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(encoded)
        try:
            os.chmod(tmp_name, 0o600)
        except OSError:
            pass
        os.replace(tmp_name, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _validate_base_url(raw: str) -> str:
    cleaned = raw.strip().rstrip("/")
    parsed = urlsplit(cleaned)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise AgentImportError(
            "INVALID_MODEL_BASE_URL",
            "Base URL must be a valid http(s) endpoint without credentials or query parameters.",
            status_code=422,
        )
    return cleaned


def resolve_effective_model_settings() -> EffectiveModelSettings:
    """Return active model settings; UI-persisted config overrides env vars without restart."""
    with _LOCK:
        saved = _read_persisted_raw()
    saved_key = str(saved.get("api_key") or "").strip()
    saved_base = str(saved.get("base_url") or "").strip().rstrip("/")
    saved_model = str(saved.get("model") or "").strip()

    if saved_key or saved_base or saved_model:
        eff_key = saved_key or (settings.openai_api_key or "").strip()
        eff_base = saved_base or settings.openai_base_url.strip().rstrip("/")
        eff_model = saved_model or settings.openai_model.strip()
        effort = str(saved.get("reasoning_effort") or "low").strip().lower()
        if effort not in _ALLOWED_EFFORTS:
            effort = "low"
        raw_tokens = saved.get("max_output_tokens")
        tokens = (
            int(raw_tokens)
            if isinstance(raw_tokens, int) and _MIN_OUTPUT_TOKENS <= raw_tokens <= _MAX_OUTPUT_TOKENS
            else _DEFAULT_UI_MAX_OUTPUT_TOKENS
        )
        return EffectiveModelSettings(
            base_url=eff_base,
            api_key=eff_key,
            model=eff_model,
            reasoning_effort=effort,
            max_output_tokens_override=tokens,
            source="ui",
        )

    env_key = (settings.openai_api_key or "").strip()
    env_base = settings.openai_base_url.strip().rstrip("/")
    env_model = settings.openai_model.strip()
    source = "env" if (env_key and env_base and env_model) else "unconfigured"
    return EffectiveModelSettings(
        base_url=env_base,
        api_key=env_key,
        model=env_model,
        reasoning_effort=settings.agent_research_reasoning_effort,
        max_output_tokens_override=None,
        source=source,
    )


def is_model_configured() -> bool:
    return resolve_effective_model_settings().configured


def get_public_model_settings() -> dict[str, Any]:
    """Return UI-safe model configuration (never returns raw API key)."""
    eff = resolve_effective_model_settings()
    return {
        "base_url": eff.base_url,
        "model": eff.model,
        "has_api_key": bool(eff.api_key),
        "api_key_masked": _mask_key(eff.api_key),
        "reasoning_effort": eff.reasoning_effort,
        "max_output_tokens": eff.max_output_tokens_override or max(
            settings.agent_read_max_output_tokens,
            _DEFAULT_UI_MAX_OUTPUT_TOKENS,
        ),
        "configured": bool(eff.base_url and eff.api_key and eff.model),
        "editable": bool(settings.agent_model_config_ui_enabled),
        "mcp_agent_import_enabled": bool(settings.mcp_agent_import_enabled and settings.agent_import_enabled),
        "source": eff.source,
    }


def save_model_settings(
    *,
    base_url: str,
    model: str,
    api_key: str | None = None,
    clear_api_key: bool = False,
    reasoning_effort: str | None = None,
    max_output_tokens: int | None = None,
) -> dict[str, Any]:
    """Validate and atomically persist Agent Case model settings with 0o600 permissions."""
    if not settings.agent_model_config_ui_enabled:
        raise AgentImportError(
            "MODEL_CONFIG_UI_DISABLED",
            "Editing model API settings from the UI is disabled on this server.",
            status_code=403,
        )
    cleaned_base = _validate_base_url(base_url)
    cleaned_model = model.strip()
    if not cleaned_model or len(cleaned_model) > 160:
        raise AgentImportError("INVALID_MODEL_ID", "Model ID must be a non-empty string.", status_code=422)

    effort = (reasoning_effort or "low").strip().lower()
    if effort not in _ALLOWED_EFFORTS:
        raise AgentImportError("INVALID_REASONING_EFFORT", "reasoning_effort must be low, medium, or high.", status_code=422)

    tokens = _DEFAULT_UI_MAX_OUTPUT_TOKENS if max_output_tokens is None else int(max_output_tokens)
    if not (_MIN_OUTPUT_TOKENS <= tokens <= _MAX_OUTPUT_TOKENS):
        raise AgentImportError(
            "INVALID_MAX_OUTPUT_TOKENS",
            f"max_output_tokens must be between {_MIN_OUTPUT_TOKENS} and {_MAX_OUTPUT_TOKENS}.",
            status_code=422,
        )

    with _LOCK:
        prev = _read_persisted_raw()
        if clear_api_key:
            next_key = ""
        elif api_key is not None and api_key.strip():
            next_key = api_key.strip()
        else:
            next_key = str(prev.get("api_key") or settings.openai_api_key or "").strip()

        if not next_key and not clear_api_key:
            raise AgentImportError("API_KEY_REQUIRED", "API key is required.", status_code=422)

        _write_persisted_atomic({
            "schema_version": 1,
            "base_url": cleaned_base,
            "model": cleaned_model,
            "api_key": next_key,
            "reasoning_effort": effort,
            "max_output_tokens": tokens,
        })
    return get_public_model_settings()


def test_model_connection(
    *,
    base_url: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
) -> dict[str, Any]:
    """Run a tiny real chat completion probe against the configured or candidate endpoint."""
    eff = resolve_effective_model_settings()
    target_base = _validate_base_url(base_url) if (base_url and base_url.strip()) else eff.base_url
    target_model = (model or "").strip() or eff.model
    target_key = (api_key or "").strip() or eff.api_key
    if not (target_base and target_model and target_key):
        raise AgentImportError(
            "MODEL_PROFILE_INVALID",
            "Base URL, Model ID, and API Key are required to test connectivity.",
            status_code=422,
        )

    from app.agent_import.model_http_worker import open_proxied_connection

    endpoint = f"{target_base.rstrip('/')}/chat/completions"
    parsed = urlsplit(endpoint)
    body = json.dumps({
        "model": target_model,
        "messages": [{"role": "user", "content": "Reply with OK"}],
        "max_completion_tokens": 16,
    }).encode("utf-8")

    started = time.monotonic()
    conn, path = open_proxied_connection(parsed, timeout=20)
    try:
        conn.request(
            "POST",
            path,
            body=body,
            headers={
                "Authorization": f"Bearer {target_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        resp = conn.getresponse()
        raw = resp.read(65536).decode("utf-8", errors="replace")
        latency_ms = int((time.monotonic() - started) * 1000)
        if 200 <= resp.status < 300:
            return {"ok": True, "status": resp.status, "latency_ms": latency_ms, "model": target_model}
        return {
            "ok": False,
            "status": resp.status,
            "latency_ms": latency_ms,
            "error": f"HTTP {resp.status}: {raw[:240]}",
        }
    except Exception as exc:  # noqa: BLE001 - isolation boundary for external network probe
        return {
            "ok": False,
            "status": None,
            "latency_ms": int((time.monotonic() - started) * 1000),
            "error": f"{type(exc).__name__}: {exc}",
        }
    finally:
        conn.close()
