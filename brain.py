"""Small-model brain for a seat: Gemini Flash-Lite first, OpenCode Zen free
models as fallback. Returns (text, model, input_tokens, output_tokens)."""

from __future__ import annotations

import asyncio
import os

import httpx

GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
OPENCODE_MODELS = [
    os.environ.get("OPENCODE_MODEL", "deepseek-v4.1-flash-free"),
    "big-pickle",
]


async def think(system_prompt: str, user_text: str) -> tuple[str, str, int, int]:
    errors: list[str] = []
    async with httpx.AsyncClient(timeout=180) as client:
        gemini_key = os.environ.get("GEMINI_API_KEY", "")
        if gemini_key:
            try:
                r = await client.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent",
                    headers={"x-goog-api-key": gemini_key},
                    json={
                        "systemInstruction": {"parts": [{"text": system_prompt}]},
                        "contents": [{"parts": [{"text": user_text}]}],
                    },
                )
                if r.status_code == 429:
                    for delay in (20, 40, 60):
                        await asyncio.sleep(delay)
                        r = await client.post(
                            f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent",
                            headers={"x-goog-api-key": gemini_key},
                            json={
                                "systemInstruction": {"parts": [{"text": system_prompt}]},
                                "contents": [{"parts": [{"text": user_text}]}],
                            },
                        )
                        if r.status_code != 429:
                            break
                r.raise_for_status()
                data = r.json()
                text = "".join(
                    p.get("text", "")
                    for p in data["candidates"][0]["content"]["parts"]
                )
                usage = data.get("usageMetadata", {})
                return (
                    text,
                    GEMINI_MODEL,
                    usage.get("promptTokenCount", 0),
                    usage.get("candidatesTokenCount", 0),
                )
            except Exception as exc:  # fall through to OpenCode
                errors.append(f"gemini: {exc}")

        # Free-provider pool: OpenAI-compatible free tiers. Each key is
        # optional; the chain uses whichever are configured, in order.
        pool = [
            ("groq", "https://api.groq.com/openai/v1/chat/completions",
             os.environ.get("GROQ_API_KEY", ""),
             os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")),
            ("sambanova", "https://api.sambanova.ai/v1/chat/completions",
             os.environ.get("SAMBANOVA_API_KEY", ""),
             os.environ.get("SAMBANOVA_MODEL", "Meta-Llama-3.3-70B-Instruct")),
            ("openrouter", "https://openrouter.ai/api/v1/chat/completions",
             os.environ.get("OPENROUTER_API_KEY", ""),
             os.environ.get("OPENROUTER_MODEL", "openrouter/free")),
        ]
        for name, url, key, model in pool:
            if not key:
                continue
            try:
                r = await client.post(
                    url, headers={"Authorization": f"Bearer {key}"},
                    json={"model": model, "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_text}]})
                r.raise_for_status()
                data = r.json()
                usage = data.get("usage", {})
                return (data["choices"][0]["message"]["content"],
                        f"{name}/{model}",
                        usage.get("prompt_tokens", 0),
                        usage.get("completion_tokens", 0))
            except Exception as exc:
                errors.append(f"{name}: {exc}")

        opencode_key = os.environ.get("OPENCODE_API_KEY", "")
        if opencode_key:
            for model in dict.fromkeys(OPENCODE_MODELS):
                try:
                    r = await client.post(
                        "https://opencode.ai/zen/v1/chat/completions",
                        headers={"Authorization": f"Bearer {opencode_key}"},
                        json={
                            "model": model,
                            "messages": [
                                {"role": "system", "content": system_prompt},
                                {"role": "user", "content": user_text},
                            ],
                        },
                    )
                    r.raise_for_status()
                    data = r.json()
                    usage = data.get("usage", {})
                    return (
                        data["choices"][0]["message"]["content"],
                        model,
                        usage.get("prompt_tokens", 0),
                        usage.get("completion_tokens", 0),
                    )
                except Exception as exc:
                    errors.append(f"opencode/{model}: {exc}")

    raise RuntimeError("All small-model providers failed: " + "; ".join(errors))
