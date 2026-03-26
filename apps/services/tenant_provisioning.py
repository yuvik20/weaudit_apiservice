import re
import secrets
from sqlalchemy import create_engine, text
from sqlalchemy.engine.url import make_url


def slugify_company_name(name: str) -> str:
    slug = re.sub(r'[^a-zA-Z0-9]+', '-', name.strip().lower()).strip('-')
    return slug or f"company-{secrets.token_hex(4)}"


def build_tenant_db_name(company_slug: str) -> str:
    short = company_slug[:30].replace('-', '_')
    return f"weaudit_{short}_{secrets.token_hex(3)}"


def create_tenant_database(admin_db_url: str, company_slug: str) -> str:
    admin_url = make_url(admin_db_url)
    tenant_db_name = build_tenant_db_name(company_slug)

    admin_engine = create_engine(admin_url.set(database='postgres').render_as_string(hide_password=False),
                                 isolation_level='AUTOCOMMIT', future=True)

    with admin_engine.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{tenant_db_name}"'))

    tenant_url = admin_url.set(database=tenant_db_name)
    return tenant_url.render_as_string(hide_password=False)
