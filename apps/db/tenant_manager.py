from contextlib import contextmanager
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from apps.db.control_base import ControlSessionLocal
from apps.db.control_models import Tenant

_engine_cache = {}
_session_factory_cache = {}


def _get_tenant_db_url(tenant_id: int) -> str:
    if not tenant_id:
        raise ValueError("Tenant id is missing")
    with ControlSessionLocal() as session:
        tenant = session.query(Tenant).filter_by(
            id=tenant_id,
            is_active=True,
            db_access_suspended=False,
            billing_status='active',
        ).first()
        if not tenant:
            raise ValueError(f"Tenant not available (inactive, billing, or suspended) (tenant_id={tenant_id})")
        return tenant.db_url


def get_tenant_engine(tenant_id: int):
    if tenant_id in _engine_cache:
        return _engine_cache[tenant_id]

    db_url = _get_tenant_db_url(tenant_id)
    engine = create_engine(db_url, echo=False, future=True)
    _engine_cache[tenant_id] = engine
    _session_factory_cache[tenant_id] = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    return engine


def get_tenant_session(tenant_id: int):
    if tenant_id not in _session_factory_cache:
        get_tenant_engine(tenant_id)
    return _session_factory_cache[tenant_id]()


@contextmanager
def tenant_session_scope(tenant_id: int):
    if not tenant_id:
        raise ValueError("Tenant id is required for tenant session")
    session = get_tenant_session(tenant_id)
    try:
        yield session
    finally:
        session.close()
