from datetime import datetime
from apps.db.control_base import ControlBase
from sqlalchemy import Column, Integer, String, DateTime, Boolean, ForeignKey, UniqueConstraint, Text
from werkzeug.security import generate_password_hash, check_password_hash


class Tenant(ControlBase):
    __tablename__ = "tenants"
    __table_args__ = {"schema": "platform"}

    id = Column(Integer, primary_key=True)
    company_name = Column(String(200), nullable=False)
    slug = Column(String(120), nullable=False, unique=True)
    gst_number = Column(String(15), nullable=True, unique=True)
    db_url = Column(Text, nullable=False)
    is_active = Column(Boolean, nullable=False, default=True)
    db_access_suspended = Column(Boolean, nullable=False, default=False)
    plan = Column(String(100), nullable=False, default='starter')
    billing_status = Column(String(50), nullable=False, default='active')
    max_users = Column(Integer, nullable=False, default=5)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class GlobalUser(ControlBase):
    __tablename__ = "users"
    __table_args__ = {"schema": "platform"}

    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False)
    email = Column(String(100), unique=True, nullable=False)
    password_hash = Column(String(255), nullable=False)
    is_active = Column(Boolean, nullable=False, default=True)
    is_super_admin = Column(Boolean, nullable=False, default=False)
    created_ip = Column(String(64), nullable=True)
    last_login_ip = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class TenantMembership(ControlBase):
    __tablename__ = "tenant_memberships"
    __table_args__ = (
        UniqueConstraint('tenant_id', 'user_id', name='uq_tenant_user_membership'),
        {"schema": "platform"}
    )

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey('platform.tenants.id', ondelete='CASCADE'), nullable=False)
    user_id = Column(Integer, ForeignKey('platform.users.id', ondelete='CASCADE'), nullable=False)
    role = Column(String(50), nullable=False, default='viewer')
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class RefreshToken(ControlBase):
    __tablename__ = "refresh_tokens"
    __table_args__ = {"schema": "platform"}

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey('platform.users.id', ondelete='CASCADE'), nullable=False)
    tenant_id = Column(Integer, ForeignKey('platform.tenants.id', ondelete='CASCADE'), nullable=False)
    token_hash = Column(String(255), nullable=False)
    expires_at = Column(DateTime, nullable=False)
    is_revoked = Column(Boolean, nullable=False, default=False)
    created_ip = Column(String(64), nullable=True)
    revoked_ip = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    revoked_at = Column(DateTime, nullable=True)


class ApiKey(ControlBase):
    __tablename__ = "api_keys"
    __table_args__ = (
        UniqueConstraint('tenant_id', 'name', name='uq_api_keys_tenant_name'),
        {"schema": "platform"}
    )

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey('platform.tenants.id', ondelete='CASCADE'), nullable=False)
    name = Column(String(120), nullable=False)
    role = Column(String(50), nullable=False, default='viewer')
    key_hash = Column(String(255), nullable=False, unique=True)
    is_active = Column(Boolean, nullable=False, default=True)
    created_ip = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    revoked_at = Column(DateTime, nullable=True)
    last_used_at = Column(DateTime, nullable=True)
    last_used_ip = Column(String(64), nullable=True)


class TenantInvitation(ControlBase):
    __tablename__ = "tenant_invitations"
    __table_args__ = (
        UniqueConstraint('tenant_id', 'email', 'status', name='uq_invitation_tenant_email_status'),
        {"schema": "platform"}
    )

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey('platform.tenants.id', ondelete='CASCADE'), nullable=False)
    email = Column(String(100), nullable=False)
    name = Column(String(100), nullable=True)
    role = Column(String(50), nullable=False, default='viewer')

    # Store only a hash; raw token is returned once at creation time
    token_hash = Column(String(255), nullable=False, unique=True)
    expires_at = Column(DateTime, nullable=False)
    status = Column(String(20), nullable=False, default='pending')  # pending | accepted | revoked | expired

    invited_by_user_id = Column(Integer, ForeignKey('platform.users.id', ondelete='SET NULL'), nullable=True)
    invited_ip = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    accepted_at = Column(DateTime, nullable=True)
    accepted_user_id = Column(Integer, ForeignKey('platform.users.id', ondelete='SET NULL'), nullable=True)
    accepted_ip = Column(String(64), nullable=True)


class PasswordResetToken(ControlBase):
    __tablename__ = "password_reset_tokens"
    __table_args__ = {"schema": "platform"}

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey('platform.users.id', ondelete='CASCADE'), nullable=False)
    token_hash = Column(String(255), nullable=False, unique=True)
    expires_at = Column(DateTime, nullable=False)
    is_used = Column(Boolean, nullable=False, default=False)
    requested_ip = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    used_at = Column(DateTime, nullable=True)
    used_ip = Column(String(64), nullable=True)


class TenantFeature(ControlBase):
    __tablename__ = "tenant_features"
    __table_args__ = (
        UniqueConstraint('tenant_id', 'feature_key', name='uq_tenant_feature_key'),
        {"schema": "platform"}
    )

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey('platform.tenants.id', ondelete='CASCADE'), nullable=False)
    feature_key = Column(String(100), nullable=False)
    is_enabled = Column(Boolean, nullable=False, default=False)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class TenantRoleFeature(ControlBase):
    """
    Permission-matrix overrides for a tenant:
    which feature_keys are enabled for a given tenant role.
    """

    __tablename__ = "tenant_role_features"
    __table_args__ = (
        UniqueConstraint('tenant_id', 'role', 'feature_key', name='uq_tenant_role_feature_key'),
        {"schema": "platform"}
    )

    id = Column(Integer, primary_key=True)
    tenant_id = Column(Integer, ForeignKey('platform.tenants.id', ondelete='CASCADE'), nullable=False)
    role = Column(String(50), nullable=False)  # tenant_admin | admin | user | viewer | auditor
    feature_key = Column(String(100), nullable=False)
    is_enabled = Column(Boolean, nullable=False, default=False)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
