from app.config import settings


def create_gemini_client(api_key: str):
    """Gemini client that gives up on a silent provider. By default the SDK waits forever and never retries."""
    from google import genai
    from google.genai import types

    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=settings.AI_TIMEOUT_SECONDS * 1000,
            retry_options=types.HttpRetryOptions(attempts=3),
        ),
    )
