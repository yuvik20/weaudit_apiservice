from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy import text

from apps.db.tenant_manager import tenant_session_scope
from apps.services.request_context import get_client_ip

logger = logging.getLogger(__name__)


def write_audit_event(
    *,
    tenant_id: Optional[int],
    event_type: str,
    event_source: str,
    event_description: str,
    created_by: Optional[str] = None,
    request_ip: Optional[str] = None,
    session=None,
) -> bool:
    if not tenant_id:
        return False

    event_type = (event_type or '').strip()[:50]
    event_source = (event_source or '').strip()[:100]
    event_description = (event_description or '').strip()
    created_by = (created_by or '').strip()[:100] or None
    request_ip = (request_ip or get_client_ip() or '').strip()[:64] or None

    if not event_type or not event_source or not event_description:
        return False

    stmt = text("""
        INSERT INTO winaudit.log_events (event_type, event_source, event_description, created_by, request_ip)
        VALUES (:event_type, :event_source, :event_description, :created_by, :request_ip)
    """)
    params = {
        'event_type': event_type,
        'event_source': event_source,
        'event_description': event_description,
        'created_by': created_by,
        'request_ip': request_ip,
    }

    try:
        if session is not None:
            session.execute(stmt, params)
        else:
            with tenant_session_scope(tenant_id) as audit_session:
                audit_session.execute(stmt, params)
                audit_session.commit()
        return True
    except Exception as exc:
        logger.warning(
            "Failed to write audit event",
            extra={
                'tenant_id': tenant_id,
                'event_type': event_type,
                'event_source': event_source,
            },
            exc_info=exc,
        )
        return False
