import os
from urllib.parse import urlencode


DEFAULT_FRONTEND_BASE_URL = "http://localhost:5176"


def get_frontend_base_url() -> str:
    configured_frontend = (os.getenv("FRONTEND_BASE_URL") or "").strip().rstrip("/")
    if configured_frontend:
        return configured_frontend

    cors_origins = [
        origin.strip().rstrip("/")
        for origin in (os.getenv("CORS_ORIGINS") or "").split(",")
        if origin.strip()
    ]
    http_origins = [origin for origin in cors_origins if origin.startswith(("http://", "https://"))]
    if http_origins:
        return http_origins[0]

    return DEFAULT_FRONTEND_BASE_URL


def build_frontend_url(path: str, **query_params) -> str:
    normalized_path = path if path.startswith("/") else f"/{path}"
    base_url = get_frontend_base_url()
    if not query_params:
        return f"{base_url}{normalized_path}"

    query_string = urlencode({key: value for key, value in query_params.items() if value is not None})
    return f"{base_url}{normalized_path}?{query_string}" if query_string else f"{base_url}{normalized_path}"
