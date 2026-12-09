"""
llm_client.py
-------------
Single reusable place for all OpenRouter communication.

Both Model 1 (test generation) and Model 2 (repair) use this module.
The two models are selected by passing different model_name values.

"""

import os

from dotenv import load_dotenv
from openai import OpenAI

# Load .env once when this module is imported.
load_dotenv()

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"


def get_api_key() -> str:
    """Return the OpenRouter API key from the environment (may be empty)."""
    return os.getenv("OPENROUTER_API_KEY", "") or ""


def get_base_url() -> str:
    """Return the OpenRouter base URL, falling back to the default."""
    return os.getenv("OPENROUTER_BASE_URL", DEFAULT_BASE_URL) or DEFAULT_BASE_URL


def get_test_model() -> str:
    """Model 1 - test generation model name."""
    return os.getenv("TEST_MODEL", "deepseek/deepseek-v4.1-flash")


def get_repair_model() -> str:
    """Model 2 - repair model name."""
    return os.getenv("REPAIR_MODEL", "deepseek/deepseek-v4.1-flash")


def create_client() -> OpenAI:
    """
    Create an OpenAI SDK client configured for OpenRouter.

    Raises:
        ValueError: if OPENROUTER_API_KEY is missing or still a placeholder.
    """
    api_key = get_api_key()
    if not api_key or api_key == "":
        raise ValueError(
            "OPENROUTER_API_KEY is missing. "
        )
    base_url = get_base_url()
    client = OpenAI(api_key=api_key, base_url=base_url)
    return client


def call_llm(prompt: str, model_name: str, reasoning_max_tokens: int = 2048) -> str:
    """
    Send one prompt to a model via OpenRouter and return the text reply.

    Steps:
        1. Validate the API key.
        2. Send a Chat Completions request.
        3. Return the generated text.
        4. Handle API errors, missing credentials and empty responses.
    """
    if not prompt or not prompt.strip():
        raise ValueError("Prompt is empty. Nothing to send to the model.")
    if not model_name or not model_name.strip():
        raise ValueError("Model name is empty. Check TEST_MODEL / REPAIR_MODEL in .env.")

    # create_client raises a clear error when the key is missing.
    client = create_client()

    # Models occasionally return an empty final answer (for example when
    # a reasoning model spends its whole budget thinking). That is a
    # transient failure, so we retry instead of giving up immediately.
    import time

    last_error = None
    last_finish_reason = None
    for attempt in range(1, 4):  # up to 3 attempts
        try:
            response = client.chat.completions.create(
                model=model_name,
                messages=[
                    {
                        "role": "system",
                        "content": "You are a helpful Python software engineering assistant.",
                    },
                    {"role": "user", "content": prompt},
                ],
                temperature=0.2,
                # Room for reasoning + final answer. Callers keep each
                # request small (chunked workflow), so this is a ceiling,
                # not a target: billing is by tokens actually produced.
                max_tokens=32768,
                # Cap hidden reasoning at 2048 tokens: our prompts are
                # explicit, so long "thinking" only adds cost/latency
                # and can exhaust the budget before any final answer
                # exists (finish_reason=length with empty content).
                # Verified on the hardest chunk prompt: completion
                # dropped from ~22.5k to ~7.9k tokens. Providers that
                # do not support reasoning controls ignore this.
                extra_body={"reasoning": {"max_tokens": reasoning_max_tokens}},
            )
        except Exception as error:
            last_error = error
            if attempt < 3:
                time.sleep(2)
                continue
            raise RuntimeError(f"OpenRouter API request failed: {error}") from error

        # Extract text safely.
        try:
            choice = response.choices[0]
            last_finish_reason = getattr(choice, "finish_reason", None)
            text = choice.message.content
        except Exception as error:
            raise RuntimeError(f"Unexpected API response format: {error}") from error

        if text is not None and str(text).strip():
            # Token-usage logging (never logs prompt or reply content).
            try:
                usage = getattr(response, "usage", None)
                if usage is not None:
                    print(f"  [LLM] model={model_name} "
                          f"prompt_tokens={usage.prompt_tokens} "
                          f"completion_tokens={usage.completion_tokens} "
                          f"total_tokens={usage.total_tokens}")
            except Exception:
                pass
            return str(text)

        # Empty final answer.
        last_error = RuntimeError(
            f"Model returned an empty response (finish_reason={last_finish_reason})."
        )
        if last_finish_reason == "length":
            # The model exhausted its output budget. Retrying the SAME
            # prompt would hit the same ceiling, so fail fast and let
            # the caller shrink/split the request instead.
            raise RuntimeError(
                "Model returned an empty response after 1 attempt "
                "(finish_reason=length). The request was too large for "
                "one reply: split it into smaller chunks or choose a "
                "different model in .env (TEST_MODEL / REPAIR_MODEL)."
            ) from last_error
        if attempt < 3:
            time.sleep(2)

    raise RuntimeError(
        "Model returned an empty response after 3 attempts "
        f"(finish_reason={last_finish_reason}). "
        "Try again, or choose a different model in .env "
        "(TEST_MODEL / REPAIR_MODEL)."
    ) from last_error
