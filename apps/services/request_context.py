from __future__ import annotations

from flask import has_request_context, request


def get_client_ip(req=None) -> str | None:
    current_request = req or (request if has_request_context() else None)
    if current_request is None:
        return None

    header_candidates = [
        current_request.headers.get('CF-Connecting-IP'),
        current_request.headers.get('True-Client-IP'),
        current_request.headers.get('X-Real-IP'),
        current_request.headers.get('X-Forwarded-For'),
    ]

    for candidate in header_candidates:
        if not candidate:
            continue
        # X-Forwarded-For can contain a chain, where the first value is the original client.
        value = candidate.split(',')[0].strip()
        if value:
            return value[:64]

    remote_addr = (current_request.remote_addr or '').strip()
    return remote_addr[:64] or None
