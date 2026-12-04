"""Model registry + per-call provider routing.

This module is the single source of truth for: what we ship to the
Council UI (``allowed_models``), how a Claude model name maps to its
OpenRouter slug (``openrouter_slug_for_claude``), and which Anthropic-only
features each model tolerates. ``get_provider(model)`` picks the backend
per call so the user can flip an agent's model in the Council UI and have
requests for that agent — and only that agent — route differently.

The non-Anthropic OpenRouter set is no longer a hand-maintained constant:
``openrouter_models()`` serves the live catalog cached by
``providers.openrouter_catalog`` (fetched at API startup) and falls back to
the hardcoded ``OPENROUTER_MODELS`` snapshot when nothing has been loaded.
"""
from __future__ import annotations

import logging
import re
from dataclasses import replace
from typing import Any, Literal, TypedDict

from fastapi import HTTPException

from openexecutive.config import get_settings
from openexecutive.observability import wrap_provider
from openexecutive.providers import azure, cloud, openrouter_catalog, vendors
from openexecutive.providers.anthropic_provider import AnthropicProvider
from openexecutive.providers.feature_gate import (
    NON_CLAUDE_MAX_OUTPUT_TOKENS,
    THINKS_UNLESS_TOLD_RE,
    FeatureSpec,
    ReadingLimits,
    context_tokens,
    reading_limits,
)
from openexecutive.providers.openai_compatible import OpenAICompatibleProvider
from openexecutive.providers.openrouter_provider import OpenRouterProvider
from openexecutive.providers.provider import LLMProvider

logger = logging.getLogger(__name__)

# Anthropic-direct slugs — used as canonical model names everywhere in
# the codebase (config defaults, agent class defaults, override DB).
ANTHROPIC_DIRECT_MODELS: list[str] = [
    "claude-fable-5-1",
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-sonnet-5-5",
    "claude-sonnet-5",
    "claude-haiku-5-5",
    "claude-haiku-4-5",
]

# Hardcoded FALLBACK for the non-Anthropic OpenRouter set. The live list
# comes from ``providers.openrouter_catalog`` (fetched from OpenRouter's
# public /models endpoint at API startup); this snapshot is served only
# when that fetch has not succeeded (disabled, offline, CLI paths that skip
# the lifespan). These strings ARE OpenRouter slugs — we don't translate
# them on the way through. Curated PAID models only: the rate-limited
# ``:free`` tier was removed because its 429s surfaced as user-visible
# errors. Refresh this snapshot occasionally from a successful catalog
# load; it is not the primary source anymore.
OPENROUTER_MODELS: list[str] = [
    "openai/gpt-6-astra",
    "openai/gpt-6-astra-pro",
    "openai/gpt-5.6-terra",
    "openai/gpt-5.6-luna",
    "google/gemini-3.8-flash",
    "google/gemini-3.5-flash-lite",
    "meta-llama/llama-4-maverick",
    "meta-llama/llama-4-scout",
    "deepseek/deepseek-v4-pro",
    "deepseek/deepseek-v4-flash",
    "x-ai/grok-4.6",
    "x-ai/grok-4.5",
]


# Anthropic model ids look like ``claude-<family>-<major>[-<minor>][-<yyyymmdd>]``
# (``claude-opus-5``, ``claude-haiku-4-5``, or a dated pin such as
# ``claude-haiku-4-5-20251001`` / ``claude-opus-5-20260315``).
# OpenRouter's slug for the same model is ``anthropic/claude-<family>-<major>[.<minor>]``
# with the date snapshot dropped. Deriving the slug mechanically means any
# Claude id — including older ones still stored in agent overrides, and
# newer ones set via env before this file is touched — routes correctly.
# ``minor`` is capped at 3 digits so an 8-digit date snapshot following a
# major-only id (``claude-opus-5-20260315``) can't be swallowed as the minor
# version — that would derive ``anthropic/claude-opus-5.20260315``.
_CLAUDE_ID_RE = re.compile(
    r"^claude-(?P<family>[a-z]+)-(?P<major>\d{1,3})(?:-(?P<minor>\d{1,3}))?(?:-\d{8})?$"
)
# Slugs on the OpenRouter side that are Claude models (either derived from an
# Anthropic id above, or listed verbatim by the live catalog).
_OPENROUTER_CLAUDE_PREFIX = "anthropic/claude-"
_HAIKU_FAMILY = "haiku"


def model_supports_deep_reasoning(model: str) -> bool:
    """Whether the "Deep reasoning" toggle may add thinking fields for ``model``.

    Haiku is the one Claude family that rejects adaptive thinking and the
    ``output_config.effort`` field outright (HTTP 400 from Anthropic), so it
    is excluded whether addressed by its Anthropic id or its OpenRouter slug,
    in current or legacy naming. The check is scoped to Claude names, so an
    unrelated slug that merely contains "haiku" keeps deep reasoning. Everything else is allowed
    here; the provider feature gate then drops the fields for models that
    can't actually reason, so a wrong guess costs nothing. Mirrors the
    Council UI guard.
    """
    lowered = model.lower()
    is_claude_name = lowered.startswith("claude-") or lowered.startswith(
        _OPENROUTER_CLAUDE_PREFIX
    )
    # Scoped substring: only a Claude id / slug can be Haiku, but within that
    # namespace the family may sit first (``claude-haiku-4-5``,
    # ``anthropic/claude-haiku-4.5``) or last (legacy
    # ``claude-3-5-haiku-20241022``, ``anthropic/claude-3.5-haiku``).
    return not (is_claude_name and _HAIKU_FAMILY in lowered)


# Added to a smaller max_tokens when thinking is turned on, so the answer
# still fits after the thinking.
UNATTENDED_THINKING_ROOM = 16_000
# The most a non-streaming request may ask for: above about 21,333 the SDK
# refuses a messages.create with no client timeout set (it wants streaming).
UNATTENDED_MAX_TOKENS = 21_000


def thinking_for_unattended(model: str, kwargs: dict[str, Any]) -> dict[str, Any]:
    """``kwargs`` with adaptive thinking at ``UNATTENDED_EFFORT`` for a run
    nobody is watching (a scheduled Executive turn, a background pass).

    Unchanged when the setting is off (the default), when the request already
    says how to think, or when ``model`` can't take adaptive thinking. Returns
    a copy when it adds the fields; the caller's dict is never mutated. The
    loops that send it keep each round's thinking blocks for the next, as a
    tool loop with thinking must.
    """
    effort = str(getattr(get_settings(), "unattended_effort", "") or "")
    if not effort or "thinking" in kwargs:
        return kwargs
    # The Haiku that thinks unless told not to (feature_gate's own pattern)
    # takes adaptive thinking, though deep reasoning keeps the Haiku family out.
    if not (model_supports_deep_reasoning(model) or THINKS_UNLESS_TOLD_RE.match(model.lower())):
        return kwargs
    output_config = kwargs.get("output_config")
    max_tokens = kwargs.get("max_tokens")
    return {
        **kwargs,
        "thinking": {"type": "adaptive"},
        "output_config": {**(output_config if isinstance(output_config, dict) else {}), "effort": effort},
        # Thinking counts toward max_tokens: a pass sized for its answer alone
        # (a few thousand tokens) gets room to think first.
        **(
            {"max_tokens": max(max_tokens, min(max_tokens + UNATTENDED_THINKING_ROOM, UNATTENDED_MAX_TOKENS))}
            if isinstance(max_tokens, int) and max_tokens < UNATTENDED_THINKING_ROOM
            else {}
        ),
    }


def without_thinking(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``blocks`` minus thinking, for an assistant turn with no tool calls.

    A round cut off at ``max_tokens`` may stop mid-thought, leaving a thinking
    block that is unfinished or unsigned. Only a turn with tool calls must send
    its thinking back, so a cut turn without them drops it rather than risk
    the next request being refused over it.
    """
    return [b for b in blocks if b.get("type") not in ("thinking", "redacted_thinking")]


def thinking_dropped_from(messages: list[dict[str, Any]], start: int) -> None:
    """Take the thinking out of every assistant turn in ``messages`` from
    index ``start`` on, after the loop changed the message at ``start``.

    A thinking block is signed over everything before it, so once an
    earlier message changes (an older screenshot or page look left out) the
    API refuses it as "bound to a different conversation". Leaving out the
    block and every later one is the API's own remedy (Anthropic's
    preserved-thinking docs, "Remove the invalid thinking by hand"), the
    newest turn's included: a tool-use turn whose thinking was left out this
    way is accepted (checked live on claude-opus-5-5, 2026-12-02), unlike
    one whose thinking was never written. The turns' text and calls stay. Where two messages in a row
    share a role (the API joins them) every turn's thinking goes, as that
    remedy says. Each changed turn is a new dict, so a message the caller
    still holds is never edited in place.
    """
    if any(a.get("role") == b.get("role") for a, b in zip(messages, messages[1:], strict=False)):
        start = 0
    for index in range(max(0, start), len(messages)):
        message = messages[index]
        content = message.get("content")
        if message.get("role") != "assistant" or not isinstance(content, list):
            continue
        kept = without_thinking(content)
        if len(kept) != len(content):
            messages[index] = {**message, "content": kept}


def cut_thought(blocks: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    """A cut-off round's ``blocks`` minus the thinking after its last text or
    call, and whether there was any.

    Adaptive thinking can think between calls, so a round cut at
    ``max_tokens`` may end mid-thought after a call it had closed. That
    thought may be unfinished or unsigned and is not sent back; the call
    before it was finished and runs.
    """
    end = len(blocks)
    while end and blocks[end - 1].get("type") in ("thinking", "redacted_thinking"):
        end -= 1
    return blocks[:end], end < len(blocks)


def openrouter_slug_for_claude(model: str) -> str | None:
    """``claude-sonnet-4-6`` → ``anthropic/claude-sonnet-4.6``; None if not a Claude id."""
    m = _CLAUDE_ID_RE.match(model)
    if m is None:
        return None
    version = m.group("major")
    if m.group("minor") is not None:
        version = f"{version}.{m.group('minor')}"
    return f"anthropic/claude-{m.group('family')}-{version}"


# Retained as a derived view for readers of the old constant. The registry
# itself no longer consults it — ``openrouter_slug_for_claude`` is the rule.
_CLAUDE_OPENROUTER_SLUGS: dict[str, str] = {
    m: slug
    for m in ANTHROPIC_DIRECT_MODELS
    if (slug := openrouter_slug_for_claude(m)) is not None
}


_CLAUDE_FEATURE_SPEC = FeatureSpec(
    supports_cache_control=True,
    supports_thinking=True,
    supports_web_search=True,
    supports_tool_use=True,
)


# Per-non-Claude OpenRouter model spec. ``supports_tool_use`` is universal
# across the curated set; cache_control and thinking are off (no
# OpenAI-format equivalent). ``supports_web_search`` is ON: the Anthropic
# web_search tool never reaches the upstream model — the translator replaces
# it with OpenRouter's own ``openrouter:web_search`` server tool, which works
# for any model OpenRouter serves and carries the same contract (the model
# decides when to search, ``max_uses`` caps searches, domain lists apply,
# the search count is reported).
_DEFAULT_NON_CLAUDE_SPEC = FeatureSpec(
    supports_cache_control=False,
    supports_thinking=False,
    supports_web_search=True,
    supports_tool_use=True,
    max_output_tokens=NON_CLAUDE_MAX_OUTPUT_TOKENS,
)

# Non-Claude model whose live catalog entry advertises ``reasoning``
# support: keep the Anthropic ``thinking`` / ``output_config`` fields so the
# translator can turn them into OpenRouter's ``reasoning`` parameter. Cache
# stays off — that really is Anthropic-only.
_NON_CLAUDE_REASONING_SPEC = FeatureSpec(
    supports_cache_control=False,
    supports_thinking=True,
    supports_web_search=True,
    supports_tool_use=True,
    max_output_tokens=NON_CLAUDE_MAX_OUTPUT_TOKENS,
)

# Self-hosted OpenAI-compatible backend: tools only. There is no search
# tool on that path, so the web_search tool is stripped (it would be
# rejected or silently ignored by the server).
_LOCAL_FEATURE_SPEC = FeatureSpec(
    supports_cache_control=False,
    supports_thinking=False,
    supports_web_search=False,
    supports_tool_use=True,
)


def _local_models(settings: Any) -> list[str]:
    """Configured local model slugs, or ``[]`` when local routing is off.

    Read defensively: lightweight test settings stubs may omit the field.
    """
    if not getattr(settings, "local_models_enabled", False):
        return []
    return list(getattr(settings, "local_models", []) or [])


def openrouter_models() -> list[str]:
    """Non-Anthropic-direct slugs offered when ``OPENROUTER_ENABLED`` is on.

    Live catalog when one has been loaded, else the hardcoded fallback.
    Catalog entries that duplicate an Anthropic-direct model (the same
    Claude model under its OpenRouter slug) are dropped so the dropdown
    doesn't list ``claude-opus-5`` twice; Claude models that exist ONLY on
    OpenRouter (e.g. an older or newer generation) stay in.
    """
    loaded = openrouter_catalog.loaded_models()
    if loaded is None:
        return list(OPENROUTER_MODELS)
    direct_slugs = set(_CLAUDE_OPENROUTER_SLUGS.values())
    return [m for m in loaded if m not in direct_slugs]


def allowed_models() -> list[str]:
    """Flat allowlist the Council UI's dropdown reads.

    The dropdown can't offer a model the runtime won't actually serve, so
    each family is folded in only when it's reachable:

    * Anthropic-direct trio — when an ``ANTHROPIC_API_KEY`` is set, OR when
      ``OPENROUTER_ENABLED`` is on (Claude is then reachable via OpenRouter).
    * OpenRouter set (live catalog or fallback) — when ``OPENROUTER_ENABLED``
      is on.
    * Local models — when ``LOCAL_MODELS_ENABLED`` is on.
    * Models mapped to an Azure deployment (``AZURE_AI_DEPLOYMENTS``).
    * ``GEMINI_MODELS`` / ``XAI_MODELS`` when that vendor's key is set.
    """
    settings = get_settings()
    models: list[str] = []
    if getattr(settings, "anthropic_api_key", None) or settings.openrouter_enabled:
        models.extend(ANTHROPIC_DIRECT_MODELS)
    if settings.openrouter_enabled:
        models.extend(openrouter_models())
    models.extend(_local_models(settings))
    models.extend(m for m in azure.azure_models(settings) if m not in models)
    models.extend(m for m in vendors.vendor_models(settings) if m not in models)
    models.extend(m for m in cloud.cloud_models(settings) if m not in models)
    return models


def allowed_models_for(agent_id: str | None) -> list[str]:
    """Per-agent allowlist for the Council UI dropdown and PATCH validator.

    Every agent — specialists, the Executive, Quality Judge, and the
    ``utility_fast`` virtual agent — gets the same ``allowed_models()``
    list. (The ``utility_fast``-only free/cheap OpenRouter matrix was
    removed; ``agent_id`` is retained for call-site stability and any
    future per-agent rules.)
    """
    return allowed_models()


# Display names for the provider keys ``model_options_for`` emits. A vendor
# missing here (a new OPENROUTER_CATALOG_PROVIDERS entry) shows its raw
# OpenRouter prefix, which is still a usable group name.
_PROVIDER_LABELS: dict[str, str] = {
    "anthropic": "Anthropic",
    "openai": "OpenAI",
    "google": "Google",
    "meta-llama": "Meta",
    "deepseek": "DeepSeek",
    "x-ai": "xAI",
    "mistralai": "Mistral",
    "qwen": "Qwen",
    "moonshotai": "Moonshot (Kimi)",
    "z-ai": "Z.ai (GLM)",
    "minimax": "MiniMax",
    "local": "Local",
}
# ``anthropic/claude-opus-4.8`` → family ``opus``, version ``4.8``.
_OPENROUTER_CLAUDE_SLUG_RE = re.compile(
    r"^anthropic/claude-(?P<family>[a-z]+)-(?P<version>\d{1,3}(?:\.\d{1,3})?)$"
)


ModelRoute = Literal["direct", "openrouter", "local"]


class ModelOption(TypedDict):
    id: str
    provider: str
    provider_label: str
    route: ModelRoute
    label: str


def _claude_label(model: str) -> str | None:
    """``claude-opus-5-5`` / ``anthropic/claude-opus-5.5`` → ``Claude Opus 5.5``."""
    slug = openrouter_slug_for_claude(model) or model
    m = _OPENROUTER_CLAUDE_SLUG_RE.match(slug)
    if m is None:
        return None
    return f"Claude {m.group('family').capitalize()} {m.group('version')}"


def _model_option(
    model: str, *, local: bool, openrouter_enabled: bool, on_azure: bool = False, on_vendor: bool = False
) -> ModelOption:
    """Provider grouping + display name for one allowlisted model.

    ``route`` mirrors ``get_provider``: local slugs stay local, a model on
    an Azure deployment is direct, Claude ids go direct unless OpenRouter is
    on, everything else is OpenRouter.
    """
    route: ModelRoute
    if local:
        provider, route, label = "local", "local", model
    elif _is_claude(model):
        provider = "anthropic"
        route = "openrouter" if openrouter_enabled and not on_azure else "direct"
        label = _claude_label(model) or model
    else:
        vendor, sep, name = model.partition("/")
        provider = vendor if sep else "other"
        route = "direct" if on_azure or on_vendor else "openrouter"
        label = (_claude_label(model) if provider == "anthropic" else None) or name or model
    return {
        "id": model,
        "provider": provider,
        "provider_label": _PROVIDER_LABELS.get(provider, provider),
        "route": route,
        "label": label,
    }


def model_options_for(agent_id: str | None) -> list[ModelOption]:
    """``allowed_models_for(agent_id)`` annotated for the Council's
    Provider → Model picker. Same ids, same order — the flat list stays the
    PATCH validator's source of truth; this only adds grouping and labels.
    """
    settings = get_settings()
    local = set(_local_models(settings))
    on_azure = set(azure.azure_models(settings)) | set(cloud.cloud_models(settings))
    return [
        _model_option(
            m,
            local=m in local,
            openrouter_enabled=bool(settings.openrouter_enabled),
            on_azure=m in on_azure,
            on_vendor=vendors.vendor_for(m, settings) is not None,
        )
        for m in allowed_models_for(agent_id)
    ]


def _is_claude(model: str) -> bool:
    """Any Anthropic-direct Claude id, not just the current trio.

    Agent overrides persisted in SQLite may still name a previous
    generation (``claude-opus-4-7``); those must keep routing to the
    Anthropic SDK rather than falling through to the non-Claude path.
    """
    return _CLAUDE_ID_RE.match(model) is not None


def _openrouter_model_resolver(model: str) -> tuple[str, FeatureSpec] | None:
    """Slug + feature spec for a model on the OpenRouter path.

    * Anthropic id (``claude-sonnet-5``) → derived OpenRouter slug, Claude spec.
    * Verbatim Claude slug from the catalog (``anthropic/claude-opus-4.8``) →
      unchanged, Claude spec — OpenRouter forwards cache_control / thinking
      to Anthropic for these, so stripping them would only cost money.
    * Non-Claude slug the catalog marks reasoning-capable → unchanged,
      thinking kept (translated to OpenRouter ``reasoning``), web search
      kept (translated to OpenRouter's server tool), cache stripped.
    * Anything else → unchanged, the non-Claude default (tools + web
      search; cache and thinking stripped).
    """
    slug = openrouter_slug_for_claude(model)
    if slug is not None:
        return slug, _CLAUDE_FEATURE_SPEC
    if model.startswith(_OPENROUTER_CLAUDE_PREFIX):
        return model, _CLAUDE_FEATURE_SPEC
    # Non-Claude: the live catalog knows whether OpenRouter will honour a
    # ``reasoning`` request for this slug. Unknown (fallback list, or a slug
    # outside the catalog) keeps the conservative thinking-off default.
    if openrouter_catalog.supports_reasoning(model):
        return model, _NON_CLAUDE_REASONING_SPEC
    return model, _DEFAULT_NON_CLAUDE_SPEC


# Module-level singletons — providers pool their own HTTP connections and
# are async-safe. Recreating them per call burns ~10 ms each.
_anthropic_provider: AnthropicProvider | None = None
_openrouter_provider: OpenRouterProvider | None = None
_local_provider: OpenAICompatibleProvider | None = None
_azure_claude_provider: azure.AzureClaudeProvider | None = None
_azure_openai_provider: azure.AzureOpenAIProvider | None = None
_azure_tokens: dict[str, azure.EntraToken] = {}
_vendor_providers: dict[str, OpenAICompatibleProvider] = {}
_bedrock_provider: cloud.BedrockClaudeProvider | None = None
_vertex_provider: cloud.VertexClaudeProvider | None = None


def _anthropic() -> AnthropicProvider:
    global _anthropic_provider
    if _anthropic_provider is None:
        settings = get_settings()
        api_key = settings.anthropic_api_key
        if not api_key:
            # Reachable only when a Claude model is requested with no key and
            # OpenRouter off — e.g. an Anthropic-free deployment that left a
            # model setting pointed at Claude. Fail with actionable guidance.
            raise HTTPException(
                status_code=400,
                detail=(
                    "A Claude model was requested but ANTHROPIC_API_KEY is not "
                    "set. Set it, enable OpenRouter, or point the model setting "
                    "at a configured local model."
                ),
            )
        _anthropic_provider = AnthropicProvider(
            api_key=api_key,
            workspace_id=getattr(settings, "anthropic_workspace_id", None),
        )
    return _anthropic_provider


def _local() -> OpenAICompatibleProvider:
    global _local_provider
    if _local_provider is None:
        settings = get_settings()
        base_url = getattr(settings, "local_base_url", None)
        if not base_url:
            # The Settings model_validator already prevents LOCAL_MODELS_ENABLED
            # without a base URL, but defense in depth — a misconfigured env
            # could otherwise produce a request against an empty host.
            raise HTTPException(
                status_code=400,
                detail="Local model routing requires LOCAL_BASE_URL",
            )
        # Local models get the tools-only spec: no cache_control, thinking,
        # or web_search — a self-hosted OpenAI-compatible server has no
        # search tool and would 400 (or silently ignore) the rest.
        # PDFs only when the operator says the server takes them
        # (LOCAL_PDF_INPUT, e.g. OpenAI's own API); otherwise the gate
        # replaces a PDF with a note and pdf_reader OCRs it locally instead.
        local_spec = replace(
            _LOCAL_FEATURE_SPEC,
            supports_pdf_input=bool(getattr(settings, "local_pdf_input", False)),
            max_output_tokens=getattr(settings, "local_max_output_tokens", None) or None,
        )
        spec_lookup: dict[str, FeatureSpec] = {
            m: local_spec for m in _local_models(settings)
        }
        _local_provider = OpenAICompatibleProvider(
            base_url=base_url,
            api_key=getattr(settings, "local_api_key", None),
            timeout_s=getattr(settings, "local_timeout_s", 300.0),
            spec_lookup=spec_lookup,
            include_usage_accounting=getattr(
                settings, "local_include_usage_accounting", False
            ),
            stream_usage=bool(getattr(settings, "local_stream_usage", True)),
            reasoning_effort=getattr(settings, "local_reasoning_effort", None),
        )
    return _local_provider


def _openrouter() -> OpenRouterProvider:
    global _openrouter_provider
    if _openrouter_provider is None:
        settings = get_settings()
        if not settings.openrouter_api_key:
            # The Settings model_validator already prevents OPENROUTER_ENABLED
            # without a key, but defense in depth — a misconfigured env could
            # otherwise produce a None-token request.
            raise HTTPException(
                status_code=400,
                detail="OpenRouter routing requires OPENROUTER_API_KEY",
            )
        # Claude ids and catalog Claude slugs resolve through the derivation
        # rule; every other slug (curated fallback or live catalog) gets the
        # registry's non-Claude default spec from the resolver, so a catalog
        # refresh after construction needs no rebuild.
        _openrouter_provider = OpenRouterProvider(
            api_key=settings.openrouter_api_key,
            base_url=settings.openrouter_base_url,
            app_title=settings.openrouter_app_title,
            referer=settings.openrouter_referer,
            timeout_s=settings.openrouter_timeout_s,
            model_resolver=_openrouter_model_resolver,
        )
    return _openrouter_provider


def _azure_sign_in(settings: Any, default_scope: str) -> tuple[str | None, azure.EntraToken | None]:
    """The Azure resource key, or the Entra app's token for the endpoint's
    scope (one per scope, so both endpoints share it when the scope is set)."""
    key = getattr(settings, "azure_ai_api_key", None) or None
    if key is not None:
        return key, None
    scope = azure.token_scope(settings, default_scope)
    if scope not in _azure_tokens:
        token = azure.entra_token(settings, scope)
        assert token is not None
        _azure_tokens[scope] = token
    return None, _azure_tokens[scope]


def _azure_claude() -> azure.AzureClaudeProvider:
    global _azure_claude_provider
    if _azure_claude_provider is None:
        settings = get_settings()
        key, token = _azure_sign_in(settings, azure.CLAUDE_TOKEN_SCOPE)
        _azure_claude_provider = azure.AzureClaudeProvider(
            endpoint=str(settings.azure_ai_endpoint),
            deployments=dict(settings.azure_ai_deployments),
            api_key=key,
            token=token,
            timeout=settings.azure_ai_timeout_s,
        )
    return _azure_claude_provider


def _azure_openai() -> azure.AzureOpenAIProvider:
    global _azure_openai_provider
    if _azure_openai_provider is None:
        settings = get_settings()
        key, token = _azure_sign_in(settings, azure.OPENAI_TOKEN_SCOPE)
        _azure_openai_provider = azure.AzureOpenAIProvider(
            endpoint=str(settings.azure_ai_endpoint),
            deployments=dict(settings.azure_ai_deployments),
            api_key=key,
            token=token,
            timeout_s=settings.azure_ai_timeout_s,
        )
    return _azure_openai_provider


def _vendor(vendor: vendors.Vendor) -> OpenAICompatibleProvider:
    provider = _vendor_providers.get(vendor.name)
    if provider is None:
        settings = get_settings()
        key = str(getattr(settings, vendor.key_setting))
        timeout = float(getattr(settings, "vendor_timeout_s", 180.0))
        if vendor is vendors.GOOGLE:
            provider = vendors.GoogleProvider(base_url=vendors.GOOGLE_BASE_URL, api_key=key, timeout_s=timeout)
        else:
            provider = vendors.XAIProvider(base_url=vendors.XAI_BASE_URL, api_key=key, timeout_s=timeout)
        _vendor_providers[vendor.name] = provider
    return provider


def _bedrock() -> cloud.BedrockClaudeProvider:
    global _bedrock_provider
    if _bedrock_provider is None:
        s = get_settings()
        _bedrock_provider = cloud.BedrockClaudeProvider(
            region=str(s.bedrock_region),
            models=dict(s.bedrock_models),
            api_key=s.bedrock_api_key,
            access_key_id=s.bedrock_access_key_id,
            secret_access_key=s.bedrock_secret_access_key,
            timeout=s.cloud_timeout_s,
        )
    return _bedrock_provider


def _vertex() -> cloud.VertexClaudeProvider:
    global _vertex_provider
    if _vertex_provider is None:
        s = get_settings()
        _vertex_provider = cloud.VertexClaudeProvider(
            project_id=str(s.vertex_project_id),
            region=str(s.vertex_region),
            models=dict(s.vertex_models),
            credentials=cloud.vertex_credentials(s.vertex_credentials_json),
            timeout=s.cloud_timeout_s,
        )
    return _vertex_provider


def sees_images(model: str) -> bool:
    """Whether ``model`` can be shown a picture (a browser screenshot,
    ``browser.tools``). Claude and OpenAI's own models can; another model
    only when the OpenRouter catalog lists image input for it, and a local
    one never. Unknown is no."""
    from openexecutive.providers import openrouter_catalog

    if model in _local_models(get_settings()):
        return False
    known = openrouter_catalog.accepts_images(model)
    if known is not None:
        return known
    return _is_claude(model) or model.startswith(("anthropic/", "openai/"))


def get_provider(model: str) -> LLMProvider:
    """Return the provider that should serve calls for ``model``.

    Routing rules (in precedence order):

    * Local models (slugs listed in ``LOCAL_MODELS`` with
      ``LOCAL_MODELS_ENABLED`` on) — the self-hosted OpenAI-compatible
      backend at ``LOCAL_BASE_URL``. Always wins for its configured slugs.
    * Models mapped to an Azure deployment (``AZURE_AI_DEPLOYMENTS``) —
      the company's own Azure resource: Claude on Foundry's Anthropic
      endpoint, every other model on its OpenAI-compatible endpoint.
    * Claude models mapped in ``BEDROCK_MODELS`` / ``VERTEX_MODELS`` — the
      company's own Amazon Bedrock or Google Vertex AI.
    * ``google/…`` with ``GEMINI_API_KEY``, ``x-ai/…`` with ``XAI_API_KEY``
      — that vendor's own OpenAI-compatible API.
    * Claude family (any ``claude-<family>-<version>`` id) — Anthropic
      direct by default; OpenRouter when ``OPENROUTER_ENABLED`` is on.
    * Other non-Claude (anything from ``openrouter_models()``, or any
      unknown slug) — OpenRouter only. Raises HTTP 400 when ``OPENROUTER_ENABLED``
      is off, since we have no other backend that speaks those models.
    """
    settings = get_settings()
    # Explicit operator config wins: a slug listed in LOCAL_MODELS never
    # leaves the local backend, even if it happens to look like a Claude id
    # (``claude-proxy-1`` on an on-prem gateway). Checked BEFORE the Claude
    # regex so widening ``_is_claude`` can't silently re-route local traffic
    # to a hosted vendor.
    if model in _local_models(settings):
        return wrap_provider(_local(), "local")
    if azure.deployment_for(model, settings) is not None:
        if _is_claude(model):
            return wrap_provider(_azure_claude(), "azure")
        return wrap_provider(_azure_openai(), "azure")
    if cloud.bedrock_id_for(model, settings) is not None:
        return wrap_provider(_bedrock(), "bedrock")
    if cloud.vertex_id_for(model, settings) is not None:
        return wrap_provider(_vertex(), "vertex")
    if (vendor := vendors.vendor_for(model, settings)) is not None:
        return wrap_provider(_vendor(vendor), vendor.name)
    if _is_claude(model):
        if settings.openrouter_enabled:
            return wrap_provider(_openrouter(), "openrouter")
        return wrap_provider(_anthropic(), "anthropic")
    # Other non-Claude slugs require OpenRouter to be enabled.
    if not settings.openrouter_enabled:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Model {model!r} requires OPENROUTER_ENABLED=true (set "
                f"OPENROUTER_API_KEY and toggle the flag), or list it in "
                f"LOCAL_MODELS with LOCAL_MODELS_ENABLED=true to serve it "
                f"from a local OpenAI-compatible backend."
            ),
        )
    return wrap_provider(_openrouter(), "openrouter")


def pdf_input_supported(model: str) -> bool:
    """Whether a PDF ``document`` block sent to ``model`` reaches a reader.

    Mirrors ``get_provider``'s routing without building anything: a local
    slug reads PDFs only with LOCAL_PDF_INPUT; a Claude id reads them
    natively on Anthropic (when a key is set) or through OpenRouter; any
    other slug goes to OpenRouter, whose file-parser handles every model.
    False when the model has no reachable provider at all.
    """
    settings = get_settings()
    if model in _local_models(settings):
        return bool(getattr(settings, "local_pdf_input", False))
    if azure.deployment_for(model, settings) is not None:
        return _is_claude(model)  # Foundry's Anthropic endpoint reads them
    if cloud.bedrock_id_for(model, settings) or cloud.vertex_id_for(model, settings):
        return True  # Claude reads them on both clouds
    if vendors.vendor_for(model, settings) is not None:
        return False
    if settings.openrouter_enabled:
        return True
    return _is_claude(model) and bool(settings.anthropic_api_key)


def _reset_for_tests() -> None:
    """Drop cached provider singletons. Test-only — pytest fixtures call this."""
    global _anthropic_provider, _openrouter_provider, _local_provider
    global _azure_claude_provider, _azure_openai_provider, _bedrock_provider, _vertex_provider
    _anthropic_provider = None
    _openrouter_provider = None
    _local_provider = None
    _azure_claude_provider = None
    _azure_openai_provider = None
    _azure_tokens.clear()
    _vendor_providers.clear()
    _bedrock_provider = None
    _vertex_provider = None


def reading_limits_for(model: str = "") -> ReadingLimits:
    """How much a turn on ``model`` may read (feature_gate.reading_limits).

    The one source of read sizes: every reader takes them from here rather
    than from a number of its own. "" is the default model.
    """
    settings = get_settings()
    model = model or settings.default_model
    local_models = _local_models(settings)
    if model in local_models:
        _warn_local_context_unset(settings)
    return reading_limits(
        context_tokens(
            model,
            local_models=local_models,
            local_context_tokens=int(getattr(settings, "local_context_tokens", 0) or 0),
        )
    )


_LOCAL_CONTEXT_WARNED = False


def _warn_local_context_unset(settings: Any) -> None:
    """Say once that a local model is read at the default window: a server
    started with more holds more than the Executive will give it."""
    global _LOCAL_CONTEXT_WARNED
    fields_set = getattr(settings, "model_fields_set", None)
    if _LOCAL_CONTEXT_WARNED or fields_set is None or "local_context_tokens" in fields_set:
        return
    _LOCAL_CONTEXT_WARNED = True
    logger.warning(
        "LOCAL_CONTEXT_TOKENS is not set: local models are read as holding %d tokens. "
        "Set it to the context the local server is started with.",
        int(getattr(settings, "local_context_tokens", 0) or 0),
    )
