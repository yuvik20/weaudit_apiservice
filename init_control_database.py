from dotenv import load_dotenv
from sqlalchemy import text, inspect
from sqlalchemy.orm import Session
import logging

from apps.db.control_base import control_engine

load_dotenv()
logger = logging.getLogger(__name__)


def init_control_database():
    try:
        with Session(control_engine) as session:
            session.execute(text("CREATE SCHEMA IF NOT EXISTS platform"))
            session.commit()

            inspector = inspect(control_engine)
            existing = inspector.get_table_names(schema='platform')

            if 'tenants' not in existing:
                session.execute(text("""
                    CREATE TABLE IF NOT EXISTS platform.tenants (
                        id SERIAL PRIMARY KEY,
                        company_name VARCHAR(200) NOT NULL,
                        slug VARCHAR(120) UNIQUE NOT NULL,
                        gst_number VARCHAR(15) UNIQUE NULL,
                        db_url TEXT NOT NULL,
                        is_active BOOLEAN NOT NULL DEFAULT TRUE,
                        db_access_suspended BOOLEAN NOT NULL DEFAULT FALSE,
                        plan VARCHAR(100) NOT NULL DEFAULT 'starter',
                        billing_status VARCHAR(50) NOT NULL DEFAULT 'active',
                        max_users INTEGER NOT NULL DEFAULT 5,
                        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );
                """))
            else:
                # Evolve schema safely (idempotent)
                columns = {c.get('name') for c in inspector.get_columns('tenants', schema='platform')}
                if 'gst_number' not in columns:
                    session.execute(text("ALTER TABLE platform.tenants ADD COLUMN gst_number VARCHAR(15)"))
                if 'plan' not in columns:
                    session.execute(text("ALTER TABLE platform.tenants ADD COLUMN plan VARCHAR(100) NOT NULL DEFAULT 'starter'"))
                if 'billing_status' not in columns:
                    session.execute(text("ALTER TABLE platform.tenants ADD COLUMN billing_status VARCHAR(50) NOT NULL DEFAULT 'active'"))
                if 'max_users' not in columns:
                    session.execute(text("ALTER TABLE platform.tenants ADD COLUMN max_users INTEGER NOT NULL DEFAULT 5"))
                if 'db_access_suspended' not in columns:
                    session.execute(text("ALTER TABLE platform.tenants ADD COLUMN db_access_suspended BOOLEAN NOT NULL DEFAULT FALSE"))

                # Enforce case-insensitive uniqueness for slug (prevents wewin vs WEWIN)
                session.execute(text("""
                    CREATE UNIQUE INDEX IF NOT EXISTS uq_tenants_slug_lower
                    ON platform.tenants (lower(slug));
                """))
                # Enforce uniqueness for GSTIN when present
                session.execute(text("""
                    CREATE UNIQUE INDEX IF NOT EXISTS uq_tenants_gst_number
                    ON platform.tenants (gst_number)
                    WHERE gst_number IS NOT NULL;
                """))

            if 'users' not in existing:
                session.execute(text("""
                    CREATE TABLE IF NOT EXISTS platform.users (
                        id SERIAL PRIMARY KEY,
                        name VARCHAR(100) NOT NULL,
                        email VARCHAR(100) UNIQUE NOT NULL,
                        password_hash VARCHAR(255) NOT NULL,
                        is_active BOOLEAN NOT NULL DEFAULT TRUE,
                        is_super_admin BOOLEAN NOT NULL DEFAULT FALSE,
                        created_ip VARCHAR(64) NULL,
                        last_login_ip VARCHAR(64) NULL,
                        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );
                """))
            else:
                columns = {c.get('name') for c in inspector.get_columns('users', schema='platform')}
                if 'created_ip' not in columns:
                    session.execute(text("ALTER TABLE platform.users ADD COLUMN created_ip VARCHAR(64)"))
                if 'last_login_ip' not in columns:
                    session.execute(text("ALTER TABLE platform.users ADD COLUMN last_login_ip VARCHAR(64)"))
                if 'is_super_admin' not in columns:
                    session.execute(text("ALTER TABLE platform.users ADD COLUMN is_super_admin BOOLEAN NOT NULL DEFAULT FALSE"))

            if 'tenant_memberships' not in existing:
                session.execute(text("""
                    CREATE TABLE IF NOT EXISTS platform.tenant_memberships (
                        id SERIAL PRIMARY KEY,
                        tenant_id INTEGER NOT NULL REFERENCES platform.tenants(id) ON DELETE CASCADE,
                        user_id INTEGER NOT NULL REFERENCES platform.users(id) ON DELETE CASCADE,
                        role VARCHAR(50) NOT NULL DEFAULT 'viewer',
                        is_active BOOLEAN NOT NULL DEFAULT TRUE,
                        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        CONSTRAINT uq_tenant_user_membership UNIQUE (tenant_id, user_id)
                    );
                """))

            if 'refresh_tokens' not in existing:
                session.execute(text("""
                    CREATE TABLE IF NOT EXISTS platform.refresh_tokens (
                        id SERIAL PRIMARY KEY,
                        user_id INTEGER NOT NULL REFERENCES platform.users(id) ON DELETE CASCADE,
                        tenant_id INTEGER NOT NULL REFERENCES platform.tenants(id) ON DELETE CASCADE,
                        token_hash VARCHAR(255) NOT NULL,
                        expires_at TIMESTAMP NOT NULL,
                        is_revoked BOOLEAN NOT NULL DEFAULT FALSE,
                        created_ip VARCHAR(64) NULL,
                        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        revoked_at TIMESTAMP NULL,
                        revoked_ip VARCHAR(64) NULL
                    );
                """))
            else:
                columns = {c.get('name') for c in inspector.get_columns('refresh_tokens', schema='platform')}
                if 'created_ip' not in columns:
                    session.execute(text("ALTER TABLE platform.refresh_tokens ADD COLUMN created_ip VARCHAR(64)"))
                if 'revoked_ip' not in columns:
                    session.execute(text("ALTER TABLE platform.refresh_tokens ADD COLUMN revoked_ip VARCHAR(64)"))

            if 'api_keys' not in existing:
                session.execute(text("""
                    CREATE TABLE IF NOT EXISTS platform.api_keys (
                        id SERIAL PRIMARY KEY,
                        tenant_id INTEGER NOT NULL REFERENCES platform.tenants(id) ON DELETE CASCADE,
                        name VARCHAR(120) NOT NULL,
                        role VARCHAR(50) NOT NULL DEFAULT 'viewer',
                        key_hash VARCHAR(255) NOT NULL UNIQUE,
                        is_active BOOLEAN NOT NULL DEFAULT TRUE,
                        created_ip VARCHAR(64) NULL,
                        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        revoked_at TIMESTAMP NULL,
                        last_used_at TIMESTAMP NULL,
                        last_used_ip VARCHAR(64) NULL,
                        CONSTRAINT uq_api_keys_tenant_name UNIQUE (tenant_id, name)
                    );
                    CREATE INDEX IF NOT EXISTS idx_api_keys_tenant_id ON platform.api_keys(tenant_id);
                    CREATE INDEX IF NOT EXISTS idx_api_keys_active ON platform.api_keys(is_active);
                """))
            else:
                columns = {c.get('name') for c in inspector.get_columns('api_keys', schema='platform')}
                if 'created_ip' not in columns:
                    session.execute(text("ALTER TABLE platform.api_keys ADD COLUMN created_ip VARCHAR(64)"))
                if 'last_used_ip' not in columns:
                    session.execute(text("ALTER TABLE platform.api_keys ADD COLUMN last_used_ip VARCHAR(64)"))

            if 'tenant_invitations' not in existing:
                session.execute(text("""
                    CREATE TABLE IF NOT EXISTS platform.tenant_invitations (
                        id SERIAL PRIMARY KEY,
                        tenant_id INTEGER NOT NULL REFERENCES platform.tenants(id) ON DELETE CASCADE,
                        email VARCHAR(100) NOT NULL,
                        name VARCHAR(100) NULL,
                        role VARCHAR(50) NOT NULL DEFAULT 'viewer',
                        token_hash VARCHAR(255) NOT NULL UNIQUE,
                        expires_at TIMESTAMP NOT NULL,
                        status VARCHAR(20) NOT NULL DEFAULT 'pending',
                        invited_by_user_id INTEGER NULL REFERENCES platform.users(id) ON DELETE SET NULL,
                        invited_ip VARCHAR(64) NULL,
                        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        accepted_at TIMESTAMP NULL,
                        accepted_user_id INTEGER NULL REFERENCES platform.users(id) ON DELETE SET NULL,
                        accepted_ip VARCHAR(64) NULL,
                        CONSTRAINT uq_invitation_tenant_email_status UNIQUE (tenant_id, email, status)
                    );
                    CREATE INDEX IF NOT EXISTS idx_tenant_invitations_tenant_id ON platform.tenant_invitations(tenant_id);
                    CREATE INDEX IF NOT EXISTS idx_tenant_invitations_email ON platform.tenant_invitations(email);
                    CREATE INDEX IF NOT EXISTS idx_tenant_invitations_status ON platform.tenant_invitations(status);
                """))
            else:
                columns = {c.get('name') for c in inspector.get_columns('tenant_invitations', schema='platform')}
                if 'invited_ip' not in columns:
                    session.execute(text("ALTER TABLE platform.tenant_invitations ADD COLUMN invited_ip VARCHAR(64)"))
                if 'accepted_ip' not in columns:
                    session.execute(text("ALTER TABLE platform.tenant_invitations ADD COLUMN accepted_ip VARCHAR(64)"))

            if 'password_reset_tokens' not in existing:
                session.execute(text("""
                    CREATE TABLE IF NOT EXISTS platform.password_reset_tokens (
                        id SERIAL PRIMARY KEY,
                        user_id INTEGER NOT NULL REFERENCES platform.users(id) ON DELETE CASCADE,
                        token_hash VARCHAR(255) NOT NULL UNIQUE,
                        expires_at TIMESTAMP NOT NULL,
                        is_used BOOLEAN NOT NULL DEFAULT FALSE,
                        requested_ip VARCHAR(64) NULL,
                        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        used_at TIMESTAMP NULL,
                        used_ip VARCHAR(64) NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_password_reset_tokens_user_id ON platform.password_reset_tokens(user_id);
                    CREATE INDEX IF NOT EXISTS idx_password_reset_tokens_expires_at ON platform.password_reset_tokens(expires_at);
                """))
            else:
                columns = {c.get('name') for c in inspector.get_columns('password_reset_tokens', schema='platform')}
                if 'requested_ip' not in columns:
                    session.execute(text("ALTER TABLE platform.password_reset_tokens ADD COLUMN requested_ip VARCHAR(64)"))
                if 'used_ip' not in columns:
                    session.execute(text("ALTER TABLE platform.password_reset_tokens ADD COLUMN used_ip VARCHAR(64)"))

            if 'tenant_features' not in existing:
                session.execute(text("""
                    CREATE TABLE IF NOT EXISTS platform.tenant_features (
                        id SERIAL PRIMARY KEY,
                        tenant_id INTEGER NOT NULL REFERENCES platform.tenants(id) ON DELETE CASCADE,
                        feature_key VARCHAR(100) NOT NULL,
                        is_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        CONSTRAINT uq_tenant_feature_key UNIQUE (tenant_id, feature_key)
                    );
                    CREATE INDEX IF NOT EXISTS idx_tenant_features_tenant_id ON platform.tenant_features(tenant_id);
                """))
            if 'tenant_role_features' not in existing:
                session.execute(text("""
                    CREATE TABLE IF NOT EXISTS platform.tenant_role_features (
                        id SERIAL PRIMARY KEY,
                        tenant_id INTEGER NOT NULL REFERENCES platform.tenants(id) ON DELETE CASCADE,
                        role VARCHAR(50) NOT NULL,
                        feature_key VARCHAR(100) NOT NULL,
                        is_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        CONSTRAINT uq_tenant_role_feature_key UNIQUE (tenant_id, role, feature_key)
                    );
                    CREATE INDEX IF NOT EXISTS idx_tenant_role_features_tenant_id ON platform.tenant_role_features(tenant_id);
                    CREATE INDEX IF NOT EXISTS idx_tenant_role_features_role ON platform.tenant_role_features(role);
                """))
            else:
                columns = {c.get('name') for c in inspector.get_columns('tenant_role_features', schema='platform')}
                if 'role' not in columns:
                    session.execute(text("ALTER TABLE platform.tenant_role_features ADD COLUMN role VARCHAR(50) NOT NULL DEFAULT 'viewer'"))
                if 'feature_key' not in columns:
                    session.execute(text("ALTER TABLE platform.tenant_role_features ADD COLUMN feature_key VARCHAR(100) NOT NULL DEFAULT ''"))
                if 'is_enabled' not in columns:
                    session.execute(text("ALTER TABLE platform.tenant_role_features ADD COLUMN is_enabled BOOLEAN NOT NULL DEFAULT FALSE"))
                if 'updated_at' not in columns:
                    session.execute(text("ALTER TABLE platform.tenant_role_features ADD COLUMN updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"))

            session.commit()
            logger.info("[OK] Control-plane database initialized")
            return True

    except Exception as e:
        logger.error(f"[ERROR] Control-plane database init failed: {e}", exc_info=True)
        return False
