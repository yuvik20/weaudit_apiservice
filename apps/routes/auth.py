from flask import Blueprint, request, jsonify
from sqlalchemy.orm import Session
from apps.db.control_base import control_engine
from apps.db.control_models import (
    Tenant,
    GlobalUser,
    TenantMembership,
    RefreshToken,
    ApiKey,
    TenantInvitation,
    PasswordResetToken,
    TenantFeature,
    TenantRoleFeature,
)
from apps.services.tenant_provisioning import slugify_company_name, create_tenant_database
from apps.services.audit_logger import write_audit_event
from apps.services.config import require_env
from apps.services.email_service import send_email
from apps.services.request_context import get_client_ip
from apps.services.url_builder import build_frontend_url
from init_database import init_tenant_database
import jwt
import datetime
import os
import hashlib
import secrets
import logging
import re
from functools import wraps

auth_bp = Blueprint('auth', __name__)
logger = logging.getLogger(__name__)

JWT_SECRET = require_env('JWT_SECRET')
JWT_ALGORITHM = 'HS256'
ACCESS_TOKEN_MINUTES = int(os.getenv('ACCESS_TOKEN_MINUTES', '60'))
REFRESH_TOKEN_DAYS = int(os.getenv('REFRESH_TOKEN_DAYS', '7'))
TENANT_ADMIN_DATABASE_URL = os.getenv('TENANT_ADMIN_DATABASE_URL') or os.getenv('DATABASE_URL')
API_KEY_SECRET = require_env('API_KEY_SECRET')

DEFAULT_API_KEYS = {
    'weaudit-demo-key-2026': {'name': 'Demo Key', 'role': 'admin', 'active': True},
    'weaudit-readonly-key': {'name': 'Read Only Key', 'role': 'viewer', 'active': True},
}

GSTIN_PATTERN = re.compile(r'^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$')


def normalize_slug(value: str) -> str:
    return (value or '').strip().lower()


def normalize_gstin(value: str) -> str:
    return (value or '').strip().upper()


def is_valid_gstin(value: str) -> bool:
    gstin = normalize_gstin(value)
    return bool(GSTIN_PATTERN.match(gstin))


def get_api_keys():
    env_keys = os.getenv('API_KEYS', '')
    api_keys = DEFAULT_API_KEYS.copy()
    if env_keys:
        for key_def in env_keys.split(','):
            parts = key_def.strip().split(':')
            if len(parts) >= 3:
                api_keys[parts[0]] = {'name': parts[1], 'role': parts[2], 'active': True}
    return api_keys


def _hash_api_key(raw_key: str) -> str:
    # Salted hash so DB doesn't store raw keys
    return hashlib.sha256(f"{API_KEY_SECRET}:{raw_key}".encode('utf-8')).hexdigest()


def _build_access_payload(user: GlobalUser, tenant: Tenant | None, role: str, scope: str = 'tenant'):
    now = datetime.datetime.utcnow()
    payload = {
        'user': {'id': user.id, 'roles': [role], 'name': user.name},
        'email': user.email,
        'exp': now + datetime.timedelta(minutes=ACCESS_TOKEN_MINUTES),
        'iat': now,
        'scope': scope
    }
    if tenant:
        payload['tenant'] = {'id': tenant.id, 'slug': tenant.slug, 'company_name': tenant.company_name}
    return payload


def generate_access_token(user: GlobalUser, tenant: Tenant, role: str):
    return jwt.encode(_build_access_payload(user, tenant, role, scope='tenant'), JWT_SECRET, algorithm=JWT_ALGORITHM)


def generate_platform_access_token(user: GlobalUser):
    return jwt.encode(
        _build_access_payload(user, None, 'super_admin', scope='platform'),
        JWT_SECRET,
        algorithm=JWT_ALGORITHM
    )


def _hash_refresh_token(token: str):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def generate_and_store_refresh_token(session, user_id: int, tenant_id: int, request_ip: str | None = None):
    raw_token = secrets.token_urlsafe(64)
    token_hash = _hash_refresh_token(raw_token)
    expires_at = datetime.datetime.utcnow() + datetime.timedelta(days=REFRESH_TOKEN_DAYS)

    refresh_row = RefreshToken(
        user_id=user_id,
        tenant_id=tenant_id,
        token_hash=token_hash,
        expires_at=expires_at,
        is_revoked=False,
        created_ip=request_ip,
    )
    session.add(refresh_row)
    session.flush()
    return raw_token, expires_at


def _ensure_password_reset_table():
    PasswordResetToken.__table__.create(bind=control_engine, checkfirst=True)


def verify_token(token):
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        return payload
    except jwt.ExpiredSignatureError:
        return None
    except jwt.InvalidTokenError:
        return None


def verify_api_key(api_key):
    if not api_key:
        return None

    # Prefer tenant-scoped keys from control DB
    try:
        key_hash = _hash_api_key(api_key)
        with Session(control_engine) as session:
            row = session.query(ApiKey, Tenant).join(
                Tenant, ApiKey.tenant_id == Tenant.id
            ).filter(
                ApiKey.key_hash == key_hash,
                ApiKey.is_active == True,
                Tenant.is_active == True,
                Tenant.db_access_suspended == False,
                Tenant.billing_status == 'active',
            ).first()

            if row:
                api_key_row, tenant = row
                api_key_row.last_used_at = datetime.datetime.utcnow()
                api_key_row.last_used_ip = get_client_ip()
                session.commit()
                return {
                    'user': {'id': 0, 'roles': [api_key_row.role], 'name': api_key_row.name},
                    'email': f"api-{api_key_row.name}@weaudit.system",
                    'tenant': {'id': tenant.id, 'slug': tenant.slug, 'company_name': tenant.company_name},
                    'api_key': True,
                    'key_name': api_key_row.name,
                    'api_key_id': api_key_row.id
                }
    except Exception as e:
        logger.warning(f"API key DB verification failed, falling back to env keys: {e}")

    # Backward-compatible env keys (no tenant context; limited usefulness)
    api_keys = get_api_keys()
    key_info = api_keys.get(api_key)
    if key_info and key_info.get('active', False):
        return {
            'user': {'id': 0, 'roles': [key_info.get('role', 'viewer')], 'name': key_info.get('name', 'api')},
            'email': f"api-{key_info.get('name', 'unknown')}@weaudit.system",
            'api_key': True,
            'key_name': key_info.get('name', 'Unknown')
        }

    return None


def get_request_tenant_id():
    current_user = getattr(request, 'current_user', None) or {}
    return current_user.get('tenant', {}).get('id')


def _is_active_tenant_id(tenant_id: int | None) -> bool:
    if not tenant_id:
        return False
    with Session(control_engine) as session:
        tenant = session.query(Tenant).filter_by(
            id=tenant_id,
            is_active=True,
            db_access_suspended=False,
            billing_status='active',
        ).first()
        return tenant is not None


# Known control-plane feature keys. Defaults to "enabled" when a row is missing.
DEFAULT_FEATURE_KEYS: set[str] = {
    'calls_enabled',
    'chat_enabled',
    'email_enabled',
    'api_access_enabled',
    'classification_customization_enabled',
    'audit_log_enabled',
}

ALLOWED_TENANT_ROLES: set[str] = {'tenant_admin', 'admin', 'user', 'viewer', 'auditor', 'owner'}


def _current_tenant_role() -> str | None:
    """
    Extract the tenant-scoped role from the JWT payload.
    The token currently stores a single role in request.current_user.user.roles.
    """
    current_user = getattr(request, 'current_user', {}) or {}
    roles = current_user.get('user', {}).get('roles', []) or []
    if not isinstance(roles, list):
        return None
    for r in roles:
        if r:
            return str(r).strip().lower()
    return None


def _is_feature_enabled_for_current_actor(tenant_id: int, role: str, feature_key: str) -> bool:
    feature_key_norm = (feature_key or '').strip().lower()
    role_norm = (role or '').strip().lower()

    # Unknown feature keys are treated as enabled (forward compatibility).
    if feature_key_norm not in DEFAULT_FEATURE_KEYS:
        return True

    # Super/admin legacy roles get everything unless explicitly disabled.
    # (If you later add matrix rows for them, DB overrides will win.)
    with Session(control_engine) as session:
        override = session.query(TenantRoleFeature).filter_by(
            tenant_id=tenant_id,
            role=role_norm,
            feature_key=feature_key_norm
        ).first()
        if override is not None:
            return bool(override.is_enabled)

        global_row = session.query(TenantFeature).filter_by(
            tenant_id=tenant_id,
            feature_key=feature_key_norm
        ).first()
        if global_row is not None:
            return bool(global_row.is_enabled)

        # If nothing exists, default-enable known features.
        return True


def tenant_feature_required(feature_key: str):
    """
    Decorator to enforce the control-plane feature matrix for tenant-scoped routes.
    """
    feature_key_norm = (feature_key or '').strip().lower()

    def decorator(f):
        @wraps(f)
        def wrapped(*args, **kwargs):
            # Super/Admin tokens should use platform-specific routes; allow passthrough if scope mismatch.
            current_user = getattr(request, 'current_user', {}) or {}
            scope = current_user.get('scope')
            roles = current_user.get('user', {}).get('roles', []) or []
            if scope == 'platform' or 'super_admin' in roles:
                return f(*args, **kwargs)

            tenant_id = get_request_tenant_id()
            if not tenant_id:
                return jsonify({'success': False, 'message': 'Tenant context missing from token'}), 401

            role = _current_tenant_role()
            if not role or role not in ALLOWED_TENANT_ROLES:
                return jsonify({'success': False, 'message': 'Tenant role invalid'}), 403

            if not _is_feature_enabled_for_current_actor(tenant_id, role, feature_key_norm):
                return jsonify({'success': False, 'message': f'Feature disabled: {feature_key_norm}'}), 403

            return f(*args, **kwargs)

        return wrapped

    return decorator


def is_super_admin_payload(payload: dict | None) -> bool:
    if not isinstance(payload, dict):
        return False
    roles = payload.get('user', {}).get('roles', []) or []
    return payload.get('scope') == 'platform' or 'super_admin' in roles


def token_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        token = request.headers.get('x-auth-token')
        if not token:
            auth_header = request.headers.get('Authorization', '')
            if auth_header.startswith('Bearer '):
                token = auth_header[7:]

        api_key = request.headers.get('x-api-key')

        if token:
            payload = verify_token(token)
            if payload and is_super_admin_payload(payload):
                request.current_user = payload
                return f(*args, **kwargs)
            if payload and payload.get('tenant', {}).get('id'):
                tenant_id = payload.get('tenant', {}).get('id')
                if not _is_active_tenant_id(tenant_id):
                    return jsonify({
                        'success': False,
                        'message': 'Tenant access is blocked (inactive, billing issue, or suspended). Please contact your administrator.'
                    }), 401
                request.current_user = payload
                return f(*args, **kwargs)

        if api_key:
            payload = verify_api_key(api_key)
            if payload:
                request.current_user = payload
                logger.info(f"API key access: {payload.get('key_name', 'Unknown')}")
                return f(*args, **kwargs)

        if not token and not api_key:
            return jsonify({'success': False, 'message': 'Authentication required'}), 401

        return jsonify({'success': False, 'message': 'Invalid or expired authentication credentials'}), 401

    return decorated


def super_admin_required(f):
    @wraps(f)
    @token_required
    def decorated(*args, **kwargs):
        if not is_super_admin_payload(getattr(request, 'current_user', None)):
            return jsonify({'success': False, 'message': 'Super admin access required'}), 403
        return f(*args, **kwargs)
    return decorated


def api_key_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        api_key = request.headers.get('x-api-key')
        if not api_key:
            return jsonify({'success': False, 'message': 'API key required. Provide x-api-key header.'}), 401

        payload = verify_api_key(api_key)
        if not payload:
            return jsonify({'success': False, 'message': 'Invalid API key'}), 401

        request.current_user = payload
        return f(*args, **kwargs)

    return decorated


def optional_auth(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        request.current_user = None

        token = request.headers.get('x-auth-token')
        if not token:
            auth_header = request.headers.get('Authorization', '')
            if auth_header.startswith('Bearer '):
                token = auth_header[7:]

        if token:
            payload = verify_token(token)
            if payload:
                request.current_user = payload

        if not request.current_user:
            api_key = request.headers.get('x-api-key')
            if api_key:
                payload = verify_api_key(api_key)
                if payload:
                    request.current_user = payload

        return f(*args, **kwargs)

    return decorated


def _issue_auth_response(session, user, tenant, role, status_code=200, message='Success'):
    is_platform = role == 'super_admin' and tenant is None
    access_token = generate_platform_access_token(user) if is_platform else generate_access_token(user, tenant, role)
    refresh_token = None
    refresh_expires = None
    if not is_platform:
        request_ip = get_client_ip()
        refresh_token, refresh_expires = generate_and_store_refresh_token(session, user.id, tenant.id, request_ip)

    return jsonify({
        'success': True,
        'message': message,
        'data': {
            'token': access_token,
            'refreshToken': refresh_token,
            'refreshTokenExpiresAt': refresh_expires.isoformat() if refresh_expires else None,
            'id': user.id,
            'name': user.name,
            'email': user.email,
            'role': [role],
            'tenant': None if is_platform else {
                'id': tenant.id,
                'slug': tenant.slug,
                'companyName': tenant.company_name
            },
            'scope': 'platform' if is_platform else 'tenant'
        }
    }), status_code


@auth_bp.route('/signup', methods=['POST'])
def signup():
    return jsonify({
        'success': False,
        'message': 'Self-signup is disabled. Tenant creation is managed by Super Admin.'
    }), 403


@auth_bp.route('/platform-login', methods=['POST'])
def platform_login():
    try:
        data = request.json or {}
        request_ip = get_client_ip()
        email = (data.get('email') or '').strip().lower()
        password = data.get('password')
        if not email or not password:
            return jsonify({'success': False, 'message': 'Email and password are required'}), 400

        with Session(control_engine) as session:
            user = session.query(GlobalUser).filter_by(email=email, is_active=True, is_super_admin=True).first()
            if not user or not user.check_password(password):
                return jsonify({'success': False, 'message': 'Invalid platform credentials'}), 401

            user.last_login_ip = request_ip
            response, status = _issue_auth_response(session, user, None, 'super_admin', status_code=200, message='Platform login successful')
            session.commit()
            return response, status
    except Exception as e:
        logger.error(f"Platform login error: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Platform login failed: {str(e)}'}), 500


@auth_bp.route('/login', methods=['POST'])
def login():
    try:
        data = request.json or {}
        request_ip = get_client_ip()
        email = data.get('email')
        password = data.get('password')
        company_slug = normalize_slug(data.get('companySlug'))

        if not email or not password:
            return jsonify({'success': False, 'message': 'Email and password are required'}), 400

        with Session(control_engine) as session:
            user = session.query(GlobalUser).filter_by(email=email, is_active=True).first()
            if not user or not user.check_password(password):
                return jsonify({'success': False, 'message': 'Invalid email or password'}), 401
            if user.is_super_admin:
                return jsonify({'success': False, 'message': 'Use /platform-login for Super Admin access'}), 403

            membership_query = session.query(TenantMembership, Tenant).join(
                Tenant, TenantMembership.tenant_id == Tenant.id
            ).filter(
                TenantMembership.user_id == user.id,
                TenantMembership.is_active == True,
                Tenant.is_active == True,
                Tenant.db_access_suspended == False,
                Tenant.billing_status == 'active',
            )

            if company_slug:
                membership_query = membership_query.filter(Tenant.slug == company_slug)

            membership_row = membership_query.first()
            if not membership_row:
                msg = 'No active tenant membership found for this user'
                if company_slug:
                    msg = 'You do not have access to this company yet. Please accept an invite for this company (slug) before logging in.'
                return jsonify({'success': False, 'message': msg}), 403

            membership, tenant = membership_row
            user.last_login_ip = request_ip
            response, status = _issue_auth_response(session, user, tenant, membership.role, status_code=200, message='Login successful')
            session.commit()
            write_audit_event(
                tenant_id=tenant.id,
                event_type='login',
                event_source='auth.login',
                event_description=f"User {user.email} logged in to tenant {tenant.slug}",
                created_by=user.email,
                request_ip=request_ip,
            )
            return response, status

    except Exception as e:
        logger.error(f"Login error: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Login failed: {str(e)}'}), 500


@auth_bp.route('/forgot-password', methods=['POST'])
def forgot_password():
    try:
        _ensure_password_reset_table()
        data = request.json or {}
        request_ip = get_client_ip()
        email = (data.get('email') or '').strip().lower()

        if not email:
            return jsonify({'success': False, 'message': 'Email is required'}), 400

        with Session(control_engine) as session:
            user = session.query(GlobalUser).filter_by(email=email, is_active=True).first()
            if user:
                session.query(PasswordResetToken).filter_by(user_id=user.id, is_used=False).update({'is_used': True})

                raw_token = secrets.token_urlsafe(32)
                token_hash = hashlib.sha256(raw_token.encode('utf-8')).hexdigest()
                expires_at = datetime.datetime.utcnow() + datetime.timedelta(hours=1)

                reset_row = PasswordResetToken(
                    user_id=user.id,
                    token_hash=token_hash,
                    expires_at=expires_at,
                    is_used=False,
                    requested_ip=request_ip,
                )
                session.add(reset_row)
                session.flush()

                membership = session.query(TenantMembership, Tenant).join(
                    Tenant, TenantMembership.tenant_id == Tenant.id
                ).filter(
                    TenantMembership.user_id == user.id,
                    TenantMembership.is_active == True,
                    Tenant.is_active == True
                ).first()

                reset_link = build_frontend_url('/forgot-password', token=raw_token)
                tenant_name = membership[1].company_name if membership else 'your workspace'

                email_sent = send_email(
                    to_email=user.email,
                    subject='Reset your WeAudit password',
                    text_body=(
                        f"Hello {user.name},\n\n"
                        f"We received a request to reset your WeAudit password for {tenant_name}.\n\n"
                        f"Use the link below to choose a new password:\n{reset_link}\n\n"
                        f"This link expires on {expires_at.isoformat()} UTC.\n"
                        "If you did not request this change, you can ignore this email."
                    ),
                    html_body=(
                        f"<p>Hello {user.name},</p>"
                        f"<p>We received a request to reset your WeAudit password for <strong>{tenant_name}</strong>.</p>"
                        f"<p><a href=\"{reset_link}\">Reset your password</a></p>"
                        f"<p>This link expires on {expires_at.isoformat()} UTC.</p>"
                        "<p>If you did not request this change, you can ignore this email.</p>"
                    ),
                )

                if not email_sent:
                    session.rollback()
                    return jsonify({
                        'success': False,
                        'message': 'Password reset email could not be delivered. Please verify SMTP configuration and try again.'
                    }), 502

                if membership:
                    write_audit_event(
                        tenant_id=membership[1].id,
                        event_type='user_change',
                        event_source='auth.forgot-password',
                        event_description=f"Password reset requested for {user.email}",
                        created_by=user.email,
                        request_ip=request_ip,
                    )

            session.commit()

        return jsonify({
            'success': True,
            'message': 'If an account exists for that email, a password reset link has been sent.'
        }), 200
    except Exception as e:
        logger.error(f"Forgot password error: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Forgot password failed: {str(e)}'}), 500


@auth_bp.route('/reset-password', methods=['POST'])
def reset_password():
    try:
        _ensure_password_reset_table()
        data = request.json or {}
        request_ip = get_client_ip()
        token = (data.get('token') or '').strip()
        password = data.get('password')

        if not token or not password:
            return jsonify({'success': False, 'message': 'token and password are required'}), 400

        token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
        now = datetime.datetime.utcnow()

        with Session(control_engine) as session:
            reset_row = session.query(PasswordResetToken).filter_by(token_hash=token_hash).first()
            if not reset_row or reset_row.is_used:
                return jsonify({'success': False, 'message': 'Invalid or already used reset link'}), 404

            if reset_row.expires_at < now:
                reset_row.is_used = True
                reset_row.used_at = now
                reset_row.used_ip = request_ip
                session.commit()
                return jsonify({'success': False, 'message': 'Reset link has expired'}), 410

            user = session.query(GlobalUser).filter_by(id=reset_row.user_id, is_active=True).first()
            if not user:
                return jsonify({'success': False, 'message': 'User not found'}), 404

            user.set_password(password)
            reset_row.is_used = True
            reset_row.used_at = now
            reset_row.used_ip = request_ip
            session.flush()

            memberships = session.query(TenantMembership, Tenant).join(
                Tenant, TenantMembership.tenant_id == Tenant.id
            ).filter(
                TenantMembership.user_id == user.id,
                TenantMembership.is_active == True,
                Tenant.is_active == True
            ).all()
            session.commit()

            for membership, tenant in memberships:
                write_audit_event(
                    tenant_id=tenant.id,
                    event_type='user_change',
                    event_source='auth.reset-password',
                    event_description=f"Password reset completed for {user.email}",
                    created_by=user.email,
                    request_ip=request_ip,
                )

        return jsonify({'success': True, 'message': 'Password reset successful. You can now sign in.'}), 200
    except Exception as e:
        logger.error(f"Reset password error: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Reset password failed: {str(e)}'}), 500


@auth_bp.route('/accept-invite', methods=['POST'])
def accept_invite():
    """Public endpoint: accept an invitation token and set password, then issue auth tokens."""
    try:
        data = request.json or {}
        request_ip = get_client_ip()
        token = (data.get('token') or '').strip()
        password = data.get('password')
        name = (data.get('name') or '').strip() or None

        if not token or not password:
            return jsonify({'success': False, 'message': 'token and password are required'}), 400

        token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
        now = datetime.datetime.utcnow()

        with Session(control_engine) as session:
            invite = session.query(TenantInvitation).filter_by(token_hash=token_hash).first()
            if not invite or invite.status != 'pending':
                return jsonify({'success': False, 'message': 'Invalid or inactive invite'}), 404

            if invite.expires_at < now:
                invite.status = 'expired'
                session.commit()
                return jsonify({'success': False, 'message': 'Invite expired'}), 410

            tenant = session.query(Tenant).filter_by(
                id=invite.tenant_id,
                is_active=True,
                db_access_suspended=False,
                billing_status='active',
            ).first()
            if not tenant:
                return jsonify({'success': False, 'message': 'Tenant not found'}), 404

            user = session.query(GlobalUser).filter_by(email=invite.email).first()
            if not user:
                user = GlobalUser(name=name or invite.name or 'User', email=invite.email, is_active=True, created_ip=request_ip)
                user.set_password(password)
                session.add(user)
                session.flush()
            else:
                user.set_password(password)
                if name:
                    user.name = name
                user.is_active = True
                session.flush()
            user.last_login_ip = request_ip

            membership = session.query(TenantMembership).filter_by(tenant_id=tenant.id, user_id=user.id).first()
            if not membership:
                membership = TenantMembership(
                    tenant_id=tenant.id,
                    user_id=user.id,
                    role=invite.role or 'viewer',
                    is_active=True
                )
                session.add(membership)
                session.flush()
            else:
                membership.is_active = True
                if not membership.role:
                    membership.role = invite.role or 'viewer'

            invite.status = 'accepted'
            invite.accepted_at = now
            invite.accepted_user_id = user.id
            invite.accepted_ip = request_ip

            response, status = _issue_auth_response(
                session,
                user,
                tenant,
                membership.role,
                status_code=200,
                message='Invite accepted successfully'
            )
            session.commit()
            write_audit_event(
                tenant_id=tenant.id,
                event_type='user_change',
                event_source='auth.accept-invite',
                event_description=f"Invitation accepted for {user.email} with role {membership.role}",
                created_by=user.email,
                request_ip=request_ip,
            )
            return response, status

    except Exception as e:
        logger.error(f"Accept invite error: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Accept invite failed: {str(e)}'}), 500


@auth_bp.route('/refresh', methods=['POST'])
def refresh_token():
    try:
        data = request.json or {}
        request_ip = get_client_ip()
        raw_refresh_token = data.get('refreshToken')
        if not raw_refresh_token:
            return jsonify({'success': False, 'message': 'refreshToken is required'}), 400

        with Session(control_engine) as session:
            token_hash = _hash_refresh_token(raw_refresh_token)
            token_row = session.query(RefreshToken).filter_by(token_hash=token_hash, is_revoked=False).first()
            if not token_row:
                return jsonify({'success': False, 'message': 'Invalid refresh token'}), 401

            if token_row.expires_at < datetime.datetime.utcnow():
                token_row.is_revoked = True
                token_row.revoked_at = datetime.datetime.utcnow()
                token_row.revoked_ip = request_ip
                session.commit()
                return jsonify({'success': False, 'message': 'Refresh token expired'}), 401

            membership = session.query(TenantMembership).filter_by(
                tenant_id=token_row.tenant_id,
                user_id=token_row.user_id,
                is_active=True
            ).first()
            user = session.query(GlobalUser).filter_by(id=token_row.user_id, is_active=True).first()
            tenant = session.query(Tenant).filter_by(
                id=token_row.tenant_id,
                is_active=True,
                db_access_suspended=False,
                billing_status='active',
            ).first()

            if not membership or not user or not tenant:
                return jsonify({'success': False, 'message': 'User or tenant no longer active'}), 403

            token_row.is_revoked = True
            token_row.revoked_at = datetime.datetime.utcnow()
            token_row.revoked_ip = request_ip
            user.last_login_ip = request_ip

            response, status = _issue_auth_response(session, user, tenant, membership.role, status_code=200, message='Token refreshed')
            session.commit()
            write_audit_event(
                tenant_id=tenant.id,
                event_type='login',
                event_source='auth.refresh',
                event_description=f"Session refreshed for {user.email}",
                created_by=user.email,
                request_ip=request_ip,
            )
            return response, status

    except Exception as e:
        logger.error(f"Refresh token error: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Refresh failed: {str(e)}'}), 500


@auth_bp.route('/logout', methods=['POST'])
@token_required
def logout():
    try:
        data = request.json or {}
        request_ip = get_client_ip()
        raw_refresh_token = data.get('refreshToken')
        if not raw_refresh_token:
            return jsonify({'success': False, 'message': 'refreshToken is required for logout'}), 400

        with Session(control_engine) as session:
            token_hash = _hash_refresh_token(raw_refresh_token)
            token_row = session.query(RefreshToken).filter_by(token_hash=token_hash, is_revoked=False).first()
            if token_row:
                token_row.is_revoked = True
                token_row.revoked_at = datetime.datetime.utcnow()
                token_row.revoked_ip = request_ip
                session.commit()

            write_audit_event(
                tenant_id=get_request_tenant_id(),
                event_type='login',
                event_source='auth.logout',
                event_description=f"User {request.current_user.get('email', 'unknown')} logged out",
                created_by=request.current_user.get('email'),
                request_ip=request_ip,
            )

            return jsonify({'success': True, 'message': 'Logout successful'}), 200

    except Exception as e:
        logger.error(f"Logout error: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Logout failed: {str(e)}'}), 500


@auth_bp.route('/checkUserExists', methods=['GET'])
def check_user_exists():
    try:
        email = request.args.get('email')
        if not email:
            return jsonify({'success': False, 'message': 'Email parameter is required'}), 400

        with Session(control_engine) as session:
            # If there's a pending invite, treat as PENDING (user should accept invite and set password)
            invite = session.query(TenantInvitation).filter_by(email=email, status='pending').order_by(TenantInvitation.created_at.desc()).first()
            if invite:
                return jsonify({'success': True, 'data': 'PENDING'}), 200

            user = session.query(GlobalUser).filter_by(email=email).first()
            if user:
                status = 'ENABLE' if user.is_active else 'PENDING'
                return jsonify({'success': True, 'data': status}), 200
            return jsonify({'success': True, 'data': 'PENDING'}), 200

    except Exception as e:
        logger.error(f"Check user error: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Check failed: {str(e)}'}), 500


@auth_bp.route('/verify', methods=['GET'])
@token_required
def verify():
    return jsonify({'success': True, 'message': 'Token is valid', 'data': request.current_user}), 200


@auth_bp.route('/api-keys', methods=['GET'])
@token_required
@tenant_feature_required('api_access_enabled')
def list_api_keys():
    current_user = request.current_user
    roles = current_user.get('user', {}).get('roles', [])

    if 'admin' not in roles and 'owner' not in roles:
        return jsonify({'success': False, 'message': 'Admin access required'}), 403

    tenant_id = get_request_tenant_id()
    if not tenant_id:
        return jsonify({'success': False, 'message': 'Tenant context missing from token'}), 401

    with Session(control_engine) as session:
        rows = session.query(ApiKey).filter_by(tenant_id=tenant_id).order_by(ApiKey.created_at.desc()).all()

    masked = []
    for k in rows:
        masked.append({
            'id': k.id,
            'name': k.name,
            'role': k.role,
            'active': bool(k.is_active),
            'createdAt': k.created_at.isoformat() if k.created_at else None,
            'createdIp': k.created_ip,
            'revokedAt': k.revoked_at.isoformat() if k.revoked_at else None,
            'lastUsedAt': k.last_used_at.isoformat() if k.last_used_at else None,
            'lastUsedIp': k.last_used_ip,
            'key_preview': 'wk_********'  # raw key is never returned here
        })

    return jsonify({'success': True, 'data': masked}), 200


@auth_bp.route('/generate-api-key', methods=['POST'])
@token_required
@tenant_feature_required('api_access_enabled')
def generate_api_key():
    current_user = request.current_user
    roles = current_user.get('user', {}).get('roles', [])

    if 'admin' not in roles and 'owner' not in roles:
        return jsonify({'success': False, 'message': 'Admin access required'}), 403

    tenant_id = get_request_tenant_id()
    tenant_slug = (current_user.get('tenant', {}) or {}).get('slug')
    if not tenant_id or not tenant_slug:
        return jsonify({'success': False, 'message': 'Tenant context missing from token'}), 401

    payload = request.json or {}
    request_ip = get_client_ip()
    name = (payload.get('name') or 'Integration Key').strip()
    role = (payload.get('role') or 'viewer').strip()
    if role not in ('viewer', 'admin', 'owner'):
        role = 'viewer'

    raw_key = f"wk_{tenant_slug}_{secrets.token_urlsafe(32)}"
    key_hash = _hash_api_key(raw_key)

    with Session(control_engine) as session:
        row = ApiKey(tenant_id=tenant_id, name=name, role=role, key_hash=key_hash, is_active=True, created_ip=request_ip)
        session.add(row)
        session.commit()
        session.refresh(row)

    write_audit_event(
        tenant_id=tenant_id,
        event_type='user_change',
        event_source='auth.generate-api-key',
        event_description=f"Generated API key '{name}' with role {role}",
        created_by=request.current_user.get('email'),
        request_ip=request_ip,
    )

    return jsonify({
        'success': True,
        'message': 'API key generated. Store it securely; it cannot be retrieved again.',
        'data': {
            'id': row.id,
            'name': row.name,
            'role': row.role,
            'key': raw_key,
            'note': 'Store this key securely. It cannot be retrieved again.'
        }
    }), 201


@auth_bp.route('/revoke-api-key/<int:api_key_id>', methods=['POST'])
@token_required
@tenant_feature_required('api_access_enabled')
def revoke_api_key(api_key_id: int):
    current_user = request.current_user
    roles = current_user.get('user', {}).get('roles', [])

    if 'admin' not in roles and 'owner' not in roles:
        return jsonify({'success': False, 'message': 'Admin access required'}), 403

    tenant_id = get_request_tenant_id()
    request_ip = get_client_ip()
    if not tenant_id:
        return jsonify({'success': False, 'message': 'Tenant context missing from token'}), 401

    with Session(control_engine) as session:
        row = session.query(ApiKey).filter_by(id=api_key_id, tenant_id=tenant_id).first()
        if not row:
            return jsonify({'success': False, 'message': 'API key not found'}), 404

        row.is_active = False
        row.revoked_at = datetime.datetime.utcnow()
        session.commit()

    write_audit_event(
        tenant_id=tenant_id,
        event_type='user_change',
        event_source='auth.revoke-api-key',
        event_description=f"Revoked API key '{row.name}'",
        created_by=request.current_user.get('email'),
        request_ip=request_ip,
    )

    return jsonify({'success': True, 'message': 'API key revoked'}), 200

