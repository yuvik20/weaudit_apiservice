from flask import Blueprint, request, jsonify
from sqlalchemy.orm import Session
from apps.db.control_base import control_engine
from apps.db.control_models import GlobalUser, Tenant, TenantMembership, TenantInvitation, TenantFeature, TenantRoleFeature
from apps.routes.auth import super_admin_required, normalize_slug, normalize_gstin, is_valid_gstin
from apps.services.tenant_provisioning import slugify_company_name, create_tenant_database
from init_database import init_tenant_database
from apps.services.request_context import get_client_ip
from apps.services.email_service import send_email, build_invitation_email
from apps.services.url_builder import build_frontend_url
import hashlib
import secrets
import datetime
import os
import logging

platform_bp = Blueprint('platform', __name__)
logger = logging.getLogger(__name__)
TENANT_ADMIN_DATABASE_URL = os.getenv('TENANT_ADMIN_DATABASE_URL') or os.getenv('DATABASE_URL')
ALLOWED_TENANT_ROLES = {'tenant_admin', 'admin', 'user', 'viewer', 'auditor'}
DEFAULT_FEATURES = (
    'calls_enabled',
    'chat_enabled',
    'email_enabled',
    'api_access_enabled',
    'classification_customization_enabled',
    'audit_log_enabled',
)

DEFAULT_TENANT_ROLES = ('tenant_admin', 'admin', 'user', 'viewer', 'auditor')


def _tenant_active_users(session, tenant_id: int) -> int:
    return session.query(TenantMembership).join(
        GlobalUser, TenantMembership.user_id == GlobalUser.id
    ).filter(
        TenantMembership.tenant_id == tenant_id,
        TenantMembership.is_active == True,
        GlobalUser.is_active == True
    ).count()


def _tenant_users(session, tenant_id: int):
    rows = session.query(GlobalUser, TenantMembership).join(
        TenantMembership, TenantMembership.user_id == GlobalUser.id
    ).filter(
        TenantMembership.tenant_id == tenant_id
    ).order_by(GlobalUser.created_at.desc()).all()
    return [
        {
            'id': u.id,
            'name': u.name,
            'email': u.email,
            'isActive': bool(u.is_active and m.is_active),
            'role': m.role,
            'createdAt': u.created_at.isoformat() if u.created_at else None,
        }
        for u, m in rows
    ]


def _tenant_features(session, tenant_id: int):
    rows = session.query(TenantFeature).filter_by(tenant_id=tenant_id).all()
    feature_map = {r.feature_key: bool(r.is_enabled) for r in rows}
    for key in DEFAULT_FEATURES:
        feature_map.setdefault(key, True)
    return feature_map


def _tenant_role_feature_matrix(session, tenant_id: int):
    """
    Matrix resolution rule:
    - If a tenant-role override exists for (role, feature_key), it wins.
    - Otherwise we fall back to the tenant-global feature setting.
    """
    global_features = _tenant_features(session, tenant_id)
    overrides = session.query(TenantRoleFeature).filter_by(tenant_id=tenant_id).all()
    override_map: dict[tuple[str, str], bool] = {
        (r.role, r.feature_key): bool(r.is_enabled) for r in overrides
    }

    matrix: dict[str, dict[str, bool]] = {}
    for role in DEFAULT_TENANT_ROLES:
        matrix[role] = {}
        for key in DEFAULT_FEATURES:
            matrix[role][key] = override_map.get((role, key), bool(global_features.get(key, True)))
    return matrix


def _serialize_invitation(invite: TenantInvitation):
    return {
        'id': invite.id,
        'tenantId': invite.tenant_id,
        'email': invite.email,
        'name': invite.name,
        'role': invite.role,
        'status': invite.status,
        'expiresAt': invite.expires_at.isoformat() if invite.expires_at else None,
        'invitedAt': invite.created_at.isoformat() if invite.created_at else None,
        'acceptedAt': invite.accepted_at.isoformat() if invite.accepted_at else None,
    }


def _create_fresh_invitation(session, tenant: Tenant, email: str, name: str, role: str, invited_by_user_id: int | None = None):
    session.query(TenantInvitation).filter_by(
        tenant_id=tenant.id,
        email=email,
        status='pending'
    ).delete(synchronize_session=False)

    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode('utf-8')).hexdigest()
    expires_at = datetime.datetime.utcnow() + datetime.timedelta(hours=48)

    invitation = TenantInvitation(
        tenant_id=tenant.id,
        email=email,
        name=name,
        role=role,
        token_hash=token_hash,
        expires_at=expires_at,
        status='pending',
        invited_by_user_id=invited_by_user_id,
        invited_ip=get_client_ip(),
    )
    session.add(invitation)
    session.flush()
    return invitation, raw_token, expires_at


def _build_invite_link(raw_token: str):
    return build_frontend_url('/accept-invite', token=raw_token)


def _send_invitation_email(tenant: Tenant, email: str, name: str, role: str, invite_link: str, expires_at):
    subject, text_body, html_body = build_invitation_email(
        tenant_name=tenant.company_name,
        recipient_name=name,
        role=role,
        invite_link=invite_link,
        expires_at_iso=expires_at.isoformat(),
    )
    return send_email(to_email=email, subject=subject, text_body=text_body, html_body=html_body)


@platform_bp.route('/bootstrap-super-admin', methods=['POST'])
def bootstrap_super_admin():
    try:
        data = request.json or {}
        email = (data.get('email') or '').strip().lower()
        password = data.get('password')
        name = (data.get('name') or 'Super Admin').strip()
        if not email or not password:
            return jsonify({'success': False, 'message': 'email and password are required'}), 400

        with Session(control_engine) as session:
            existing_sa = session.query(GlobalUser).filter_by(is_super_admin=True).first()
            if existing_sa:
                return jsonify({'success': False, 'message': 'Super Admin already exists'}), 409
            if session.query(GlobalUser).filter_by(email=email).first():
                return jsonify({'success': False, 'message': 'Email already exists'}), 409

            user = GlobalUser(name=name, email=email, is_active=True, is_super_admin=True, created_ip=get_client_ip())
            user.set_password(password)
            session.add(user)
            session.commit()
            return jsonify({'success': True, 'message': 'Super Admin created successfully'}), 201
    except Exception as e:
        logger.error(f"bootstrap super admin failed: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Bootstrap failed: {str(e)}'}), 500


@platform_bp.route('/tenants', methods=['POST'])
@super_admin_required
def create_tenant():
    try:
        data = request.json or {}
        company_name = (data.get('companyName') or '').strip()
        gst_number = normalize_gstin(data.get('gstNumber'))
        company_slug = normalize_slug(data.get('companySlug') or slugify_company_name(company_name))
        plan = (data.get('plan') or 'starter').strip()
        billing_status = (data.get('billingStatus') or 'active').strip()
        max_users = int(data.get('maxUsers') or 5)

        if not company_name or not company_slug:
            return jsonify({'success': False, 'message': 'companyName and companySlug are required'}), 400
        if gst_number and not is_valid_gstin(gst_number):
            return jsonify({'success': False, 'message': 'Invalid gstNumber'}), 400
        if max_users < 1:
            return jsonify({'success': False, 'message': 'maxUsers must be at least 1'}), 400
        if not TENANT_ADMIN_DATABASE_URL:
            return jsonify({'success': False, 'message': 'TENANT_ADMIN_DATABASE_URL or DATABASE_URL must be set'}), 500

        with Session(control_engine) as session:
            if session.query(Tenant).filter_by(slug=company_slug).first():
                return jsonify({'success': False, 'message': 'companySlug already exists'}), 409
            if gst_number and session.query(Tenant).filter_by(gst_number=gst_number).first():
                return jsonify({'success': False, 'message': 'gstNumber already exists'}), 409

            tenant_db_url = create_tenant_database(TENANT_ADMIN_DATABASE_URL, company_slug)
            if not init_tenant_database(tenant_db_url):
                return jsonify({'success': False, 'message': 'Tenant database initialization failed'}), 500

            tenant = Tenant(
                company_name=company_name,
                slug=company_slug,
                gst_number=gst_number,
                db_url=tenant_db_url,
                is_active=True,
                plan=plan,
                billing_status=billing_status,
                max_users=max_users,
            )
            session.add(tenant)
            session.commit()
            session.refresh(tenant)
            return jsonify({
                'success': True,
                'message': 'Tenant created successfully',
                'data': {
                    'id': tenant.id,
                    'companyName': tenant.company_name,
                    'slug': tenant.slug,
                    'isActive': tenant.is_active,
                    'plan': tenant.plan,
                    'billingStatus': tenant.billing_status,
                    'maxUsers': tenant.max_users,
                    'activeUsers': 0
                }
            }), 201
    except Exception as e:
        logger.error(f"create tenant failed: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Create tenant failed: {str(e)}'}), 500


@platform_bp.route('/tenants', methods=['GET'])
@super_admin_required
def list_tenants():
    try:
        with Session(control_engine) as session:
            rows = session.query(Tenant).order_by(Tenant.created_at.desc()).all()
            data = []
            for t in rows:
                active_users = _tenant_active_users(session, t.id)
                data.append({
                    'id': t.id,
                    'companyName': t.company_name,
                    'slug': t.slug,
                    'isActive': t.is_active,
                    'dbAccessSuspended': bool(getattr(t, 'db_access_suspended', False)),
                    'plan': t.plan,
                    'billingStatus': t.billing_status,
                    'maxUsers': t.max_users,
                    'activeUsers': active_users
                })
            return jsonify({'success': True, 'data': data}), 200
    except Exception as e:
        logger.error(f"list tenants failed: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'List tenants failed: {str(e)}'}), 500


@platform_bp.route('/tenants/<int:tenant_id>', methods=['PUT'])
@super_admin_required
def update_tenant(tenant_id: int):
    try:
        data = request.json or {}
        with Session(control_engine) as session:
            tenant = session.query(Tenant).filter_by(id=tenant_id).first()
            if not tenant:
                return jsonify({'success': False, 'message': 'Tenant not found'}), 404
            # Allow toggling activation on an inactive tenant.
            if not tenant.is_active and 'isActive' not in data:
                return jsonify({'success': False, 'message': 'Tenant is inactive'}), 409

            if 'companyName' in data:
                tenant.company_name = (data.get('companyName') or tenant.company_name).strip() or tenant.company_name
            if 'isActive' in data:
                tenant.is_active = bool(data.get('isActive'))
            if 'plan' in data:
                tenant.plan = (data.get('plan') or tenant.plan).strip() or tenant.plan
            if 'billingStatus' in data:
                tenant.billing_status = (data.get('billingStatus') or tenant.billing_status).strip() or tenant.billing_status
            if 'maxUsers' in data:
                max_users = int(data.get('maxUsers') or tenant.max_users)
                if max_users < 1:
                    return jsonify({'success': False, 'message': 'maxUsers must be at least 1'}), 400
                active_users = _tenant_active_users(session, tenant.id)
                if max_users < active_users:
                    return jsonify({'success': False, 'message': 'maxUsers cannot be lower than active users'}), 409
                tenant.max_users = max_users

            session.commit()
            active_users = _tenant_active_users(session, tenant.id)
            return jsonify({
                'success': True,
                'message': 'Tenant updated',
                'data': {
                    'id': tenant.id,
                    'companyName': tenant.company_name,
                    'slug': tenant.slug,
                    'isActive': tenant.is_active,
                    'plan': tenant.plan,
                    'billingStatus': tenant.billing_status,
                    'maxUsers': tenant.max_users,
                    'activeUsers': active_users
                }
            }), 200
    except Exception as e:
        logger.error(f"update tenant failed: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Update tenant failed: {str(e)}'}), 500


@platform_bp.route('/tenants/<int:tenant_id>/invite-admin', methods=['POST'])
@super_admin_required
def invite_tenant_admin(tenant_id: int):
    try:
        data = request.json or {}
        email = (data.get('email') or '').strip().lower()
        name = (data.get('name') or 'Tenant Admin').strip()
        role = (data.get('role') or 'tenant_admin').strip().lower()
        if not email:
            return jsonify({'success': False, 'message': 'email is required'}), 400
        if role not in ALLOWED_TENANT_ROLES:
            return jsonify({'success': False, 'message': 'Invalid role'}), 400

        with Session(control_engine) as session:
            tenant = session.query(Tenant).filter_by(id=tenant_id).first()
            if not tenant:
                return jsonify({'success': False, 'message': 'Tenant not found'}), 404

            active_users = _tenant_active_users(session, tenant.id)
            if active_users >= int(tenant.max_users or 0):
                return jsonify({'success': False, 'message': 'License limit reached. Cannot invite tenant admin.'}), 409

            invitation, raw_token, expires_at = _create_fresh_invitation(session, tenant, email, name, role)
            session.commit()

            invite_link = _build_invite_link(raw_token)
            email_sent = _send_invitation_email(tenant, email, name, role, invite_link, expires_at)
            return jsonify({
                'success': True,
                'message': 'Tenant admin invited' if email_sent else 'Invite created, but email delivery failed. Share invite link manually.',
                'data': {
                    'tenantId': tenant.id,
                    'invitationId': invitation.id,
                    'email': email,
                    'name': name,
                    'role': role,
                    'expiresAt': expires_at.isoformat(),
                    'inviteToken': raw_token,
                    'inviteLink': invite_link,
                    'emailSent': email_sent,
                }
            }), 201
    except Exception as e:
        logger.error(f"invite tenant admin failed: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Invite failed: {str(e)}'}), 500


@platform_bp.route('/tenants/<int:tenant_id>/users/invite', methods=['POST'])
@super_admin_required
def invite_tenant_user(tenant_id: int):
    """
    Super Admin -> invite a tenant user (creates a pending TenantInvitation).
    """
    try:
        data = request.json or {}
        email = (data.get('email') or '').strip().lower()
        name = (data.get('name') or 'User').strip()
        role = (data.get('role') or 'viewer').strip().lower()

        if not email:
            return jsonify({'success': False, 'message': 'email is required'}), 400
        if role not in ALLOWED_TENANT_ROLES:
            return jsonify({'success': False, 'message': 'Invalid role'}), 400

        with Session(control_engine) as session:
            tenant = session.query(Tenant).filter_by(id=tenant_id).first()
            if not tenant:
                return jsonify({'success': False, 'message': 'Tenant not found'}), 404

            active_users = _tenant_active_users(session, tenant.id)
            if active_users >= int(tenant.max_users or 0):
                return jsonify({'success': False, 'message': 'License limit reached. Cannot invite user.'}), 409

            # If user is already a tenant member, don't create another invite.
            existing_member = session.query(TenantMembership).join(
                GlobalUser, TenantMembership.user_id == GlobalUser.id
            ).filter(
                TenantMembership.tenant_id == tenant.id,
                GlobalUser.email == email
            ).first()
            if existing_member:
                return jsonify({'success': False, 'message': 'User is already a tenant member'}), 409

            inviter_user_id = (request.current_user or {}).get('user', {}).get('id')
            invitation, raw_token, expires_at = _create_fresh_invitation(session, tenant, email, name, role, inviter_user_id=inviter_user_id)
            session.commit()

            invite_link = _build_invite_link(raw_token)
            email_sent = _send_invitation_email(tenant, email, name, role, invite_link, expires_at)

            return jsonify({
                'success': True,
                'message': 'Tenant user invited' if email_sent else 'Invite created, but email delivery failed. Share invite link manually.',
                'data': {
                    'tenantId': tenant.id,
                    'invitationId': invitation.id,
                    'email': email,
                    'name': name,
                    'role': role,
                    'expiresAt': expires_at.isoformat(),
                    'inviteToken': raw_token,
                    'inviteLink': invite_link,
                    'emailSent': email_sent,
                }
            }), 201
    except Exception as e:
        logger.error(f"invite tenant user failed: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Invite failed: {str(e)}'}), 500


@platform_bp.route('/tenants/<int:tenant_id>/invitations', methods=['GET'])
@super_admin_required
def list_tenant_invitations(tenant_id: int):
    try:
        status = (request.args.get('status') or 'pending').strip().lower()

        with Session(control_engine) as session:
            tenant = session.query(Tenant).filter_by(id=tenant_id).first()
            if not tenant:
                return jsonify({'success': False, 'message': 'Tenant not found'}), 404

            query = session.query(TenantInvitation).filter_by(tenant_id=tenant_id)
            if status:
                query = query.filter(TenantInvitation.status == status)

            rows = query.order_by(TenantInvitation.created_at.desc()).all()
            return jsonify({'success': True, 'data': [_serialize_invitation(row) for row in rows]}), 200
    except Exception as e:
        logger.error(f"list tenant invitations failed: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed: {str(e)}'}), 500


@platform_bp.route('/tenants/<int:tenant_id>/invitations/<int:invite_id>/revoke', methods=['POST'])
@super_admin_required
def revoke_tenant_invitation(tenant_id: int, invite_id: int):
    try:
        with Session(control_engine) as session:
            tenant = session.query(Tenant).filter_by(id=tenant_id).first()
            if not tenant:
                return jsonify({'success': False, 'message': 'Tenant not found'}), 404

            invitation = session.query(TenantInvitation).filter_by(id=invite_id, tenant_id=tenant_id).first()
            if not invitation:
                return jsonify({'success': False, 'message': 'Invitation not found'}), 404
            if invitation.status != 'pending':
                return jsonify({'success': False, 'message': f'Only pending invitations can be revoked (current: {invitation.status})'}), 409

            invitation.status = 'revoked'
            session.commit()
            return jsonify({
                'success': True,
                'message': 'Invitation revoked',
                'data': _serialize_invitation(invitation),
            }), 200
    except Exception as e:
        logger.error(f"revoke tenant invitation failed: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed: {str(e)}'}), 500


@platform_bp.route('/tenants/<int:tenant_id>/invitations/resend', methods=['POST'])
@super_admin_required
def resend_tenant_invitation(tenant_id: int):
    try:
        payload = request.json or {}
        invitation_id = payload.get('invitationId')
        email = (payload.get('email') or '').strip().lower()
        role = (payload.get('role') or '').strip().lower()
        name = (payload.get('name') or '').strip()

        with Session(control_engine) as session:
            tenant = session.query(Tenant).filter_by(id=tenant_id).first()
            if not tenant:
                return jsonify({'success': False, 'message': 'Tenant not found'}), 404

            source_invite = None
            if invitation_id is not None:
                source_invite = session.query(TenantInvitation).filter_by(id=invitation_id, tenant_id=tenant_id).first()
                if not source_invite:
                    return jsonify({'success': False, 'message': 'Invitation not found'}), 404
                email = email or source_invite.email
                role = role or source_invite.role
                name = name or source_invite.name or 'User'

            if not email:
                return jsonify({'success': False, 'message': 'email is required'}), 400
            if role not in ALLOWED_TENANT_ROLES:
                return jsonify({'success': False, 'message': 'Invalid role'}), 400
            if not name:
                name = 'User'

            existing_member = session.query(TenantMembership).join(
                GlobalUser, TenantMembership.user_id == GlobalUser.id
            ).filter(
                TenantMembership.tenant_id == tenant.id,
                GlobalUser.email == email
            ).first()
            if existing_member:
                return jsonify({'success': False, 'message': 'User is already a tenant member'}), 409

            invitation, raw_token, expires_at = _create_fresh_invitation(
                session,
                tenant,
                email,
                name,
                role,
                invited_by_user_id=(request.current_user or {}).get('user', {}).get('id')
            )
            session.commit()

            invite_link = _build_invite_link(raw_token)
            email_sent = _send_invitation_email(tenant, email, name, role, invite_link, expires_at)

            return jsonify({
                'success': True,
                'message': 'Invitation resent' if email_sent else 'Invite recreated, but email delivery failed. Share invite link manually.',
                'data': {
                    **_serialize_invitation(invitation),
                    'inviteToken': raw_token,
                    'inviteLink': invite_link,
                    'emailSent': email_sent,
                }
            }), 201
    except Exception as e:
        logger.error(f"resend tenant invitation failed: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed: {str(e)}'}), 500


@platform_bp.route('/overview', methods=['GET'])
@super_admin_required
def platform_overview():
    try:
        with Session(control_engine) as session:
            tenants = session.query(Tenant).all()
            total_tenants = len(tenants)
            active_tenants = len([t for t in tenants if t.is_active])
            total_licensed = sum(int(t.max_users or 0) for t in tenants)
            total_active_users = sum(_tenant_active_users(session, t.id) for t in tenants)
            overdue = len([t for t in tenants if (t.billing_status or '').lower() != 'active'])
            return jsonify({
                'success': True,
                'data': {
                    'totalTenants': total_tenants,
                    'activeTenants': active_tenants,
                    'totalLicensedSeats': total_licensed,
                    'totalActiveUsers': total_active_users,
                    'billingIssues': overdue
                }
            }), 200
    except Exception as e:
        logger.error(f"platform overview failed: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Overview failed: {str(e)}'}), 500


@platform_bp.route('/tenants/<int:tenant_id>/workspace', methods=['GET'])
@super_admin_required
def get_tenant_workspace(tenant_id: int):
    try:
        with Session(control_engine) as session:
            tenant = session.query(Tenant).filter_by(id=tenant_id).first()
            if not tenant:
                return jsonify({'success': False, 'message': 'Tenant not found'}), 404
            active_users = _tenant_active_users(session, tenant_id)
            users = _tenant_users(session, tenant_id)
            features = _tenant_features(session, tenant_id)
            permissions_matrix = _tenant_role_feature_matrix(session, tenant_id)
            return jsonify({
                'success': True,
                'data': {
                    'tenant': {
                        'id': tenant.id,
                        'companyName': tenant.company_name,
                        'slug': tenant.slug,
                        'gstNumber': tenant.gst_number,
                        'isActive': tenant.is_active,
                        'dbAccessSuspended': bool(getattr(tenant, 'db_access_suspended', False)),
                        'plan': tenant.plan,
                        'billingStatus': tenant.billing_status,
                        'maxUsers': tenant.max_users,
                        'activeUsers': active_users,
                        'dbUrlMasked': 'configured' if tenant.db_url else 'missing',
                    },
                    'users': users,
                    'features': features,
                    'permissionsMatrix': permissions_matrix,
                    'licenses': {
                        'maxUsers': tenant.max_users,
                        'activeUsers': active_users,
                        'availableSeats': max(int(tenant.max_users or 0) - int(active_users or 0), 0),
                    },
                    'billing': {
                        'status': tenant.billing_status,
                        'plan': tenant.plan,
                    }
                }
            }), 200
    except Exception as e:
        logger.error(f"get tenant workspace failed: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Workspace failed: {str(e)}'}), 500


@platform_bp.route('/tenants/<int:tenant_id>/data-controls', methods=['GET'])
@super_admin_required
def get_tenant_data_controls(tenant_id: int):
    try:
        with Session(control_engine) as session:
            tenant = session.query(Tenant).filter_by(id=tenant_id).first()
            if not tenant:
                return jsonify({'success': False, 'message': 'Tenant not found'}), 404

            return jsonify({
                'success': True,
                'data': {
                    'dbAccessSuspended': bool(getattr(tenant, 'db_access_suspended', False)),
                    'dbStatus': 'suspended' if getattr(tenant, 'db_access_suspended', False) else 'ready',
                }
            }), 200
    except Exception as e:
        logger.error(f"get tenant data controls failed: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed: {str(e)}'}), 500


@platform_bp.route('/tenants/<int:tenant_id>/data-controls/suspend', methods=['POST'])
@super_admin_required
def suspend_tenant_db_access(tenant_id: int):
    try:
        payload = request.json or {}
        reason = (payload.get('reason') or '').strip()

        with Session(control_engine) as session:
            tenant = session.query(Tenant).filter_by(id=tenant_id).first()
            if not tenant:
                return jsonify({'success': False, 'message': 'Tenant not found'}), 404

            tenant.db_access_suspended = True
            session.commit()

            return jsonify({
                'success': True,
                'message': 'Tenant DB access suspended',
                'data': {'dbAccessSuspended': True, 'reason': reason or None}
            }), 200
    except Exception as e:
        logger.error(f"suspend tenant db access failed: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed: {str(e)}'}), 500


@platform_bp.route('/tenants/<int:tenant_id>/data-controls/resume', methods=['POST'])
@super_admin_required
def resume_tenant_db_access(tenant_id: int):
    try:
        payload = request.json or {}
        reason = (payload.get('reason') or '').strip()

        with Session(control_engine) as session:
            tenant = session.query(Tenant).filter_by(id=tenant_id).first()
            if not tenant:
                return jsonify({'success': False, 'message': 'Tenant not found'}), 404

            tenant.db_access_suspended = False
            session.commit()

            return jsonify({
                'success': True,
                'message': 'Tenant DB access resumed',
                'data': {'dbAccessSuspended': False, 'reason': reason or None}
            }), 200
    except Exception as e:
        logger.error(f"resume tenant db access failed: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed: {str(e)}'}), 500


@platform_bp.route('/tenants/<int:tenant_id>/users', methods=['GET'])
@super_admin_required
def get_tenant_users(tenant_id: int):
    try:
        with Session(control_engine) as session:
            tenant = session.query(Tenant).filter_by(id=tenant_id).first()
            if not tenant:
                return jsonify({'success': False, 'message': 'Tenant not found'}), 404
            return jsonify({'success': True, 'data': _tenant_users(session, tenant_id)}), 200
    except Exception as e:
        logger.error(f"get tenant users failed: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed: {str(e)}'}), 500


@platform_bp.route('/tenants/<int:tenant_id>/users/<int:user_id>', methods=['PUT', 'PATCH'])
@super_admin_required
def update_tenant_user(tenant_id: int, user_id: int):
    try:
        payload = request.json or {}
        role = payload.get('role')
        is_active = payload.get('isActive')
        if role is None and is_active is None:
            return jsonify({'success': False, 'message': 'role or isActive is required'}), 400

        with Session(control_engine) as session:
            tenant = session.query(Tenant).filter_by(id=tenant_id).first()
            if not tenant:
                return jsonify({'success': False, 'message': 'Tenant not found'}), 404
            membership = session.query(TenantMembership).filter_by(tenant_id=tenant_id, user_id=user_id).first()
            user = session.query(GlobalUser).filter_by(id=user_id).first()
            if not membership or not user:
                return jsonify({'success': False, 'message': 'User membership not found'}), 404

            if role is not None:
                normalized = str(role).strip().lower()
                if normalized not in ALLOWED_TENANT_ROLES:
                    return jsonify({'success': False, 'message': 'Invalid role'}), 400
                membership.role = normalized

            if is_active is not None:
                to_active = bool(is_active)
                if to_active and not membership.is_active:
                    active_users = _tenant_active_users(session, tenant_id)
                    if active_users >= int(tenant.max_users or 0):
                        return jsonify({'success': False, 'message': 'License limit reached. Cannot activate user.'}), 409
                membership.is_active = to_active

            session.commit()
            return jsonify({'success': True, 'message': 'Tenant user updated'}), 200
    except Exception as e:
        logger.error(f"update tenant user failed: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed: {str(e)}'}), 500


@platform_bp.route('/tenants/<int:tenant_id>/licenses', methods=['PUT', 'PATCH'])
@super_admin_required
def update_tenant_licenses(tenant_id: int):
    try:
        payload = request.json or {}
        max_users = payload.get('maxUsers')
        if max_users is None:
            return jsonify({'success': False, 'message': 'maxUsers is required'}), 400
        max_users = int(max_users)
        if max_users < 1:
            return jsonify({'success': False, 'message': 'maxUsers must be at least 1'}), 400

        with Session(control_engine) as session:
            tenant = session.query(Tenant).filter_by(id=tenant_id).first()
            if not tenant:
                return jsonify({'success': False, 'message': 'Tenant not found'}), 404
            active_users = _tenant_active_users(session, tenant_id)
            if max_users < active_users:
                return jsonify({'success': False, 'message': 'maxUsers cannot be lower than active users'}), 409
            tenant.max_users = max_users
            session.commit()
            return jsonify({'success': True, 'message': 'License updated', 'data': {'maxUsers': tenant.max_users, 'activeUsers': active_users}}), 200
    except Exception as e:
        logger.error(f"update tenant license failed: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed: {str(e)}'}), 500


@platform_bp.route('/tenants/<int:tenant_id>/billing', methods=['PUT', 'PATCH'])
@super_admin_required
def update_tenant_billing(tenant_id: int):
    try:
        payload = request.json or {}
        with Session(control_engine) as session:
            tenant = session.query(Tenant).filter_by(id=tenant_id).first()
            if not tenant:
                return jsonify({'success': False, 'message': 'Tenant not found'}), 404
            if 'plan' in payload:
                tenant.plan = (payload.get('plan') or tenant.plan).strip() or tenant.plan
            if 'billingStatus' in payload:
                tenant.billing_status = (payload.get('billingStatus') or tenant.billing_status).strip() or tenant.billing_status
            session.commit()
            return jsonify({'success': True, 'message': 'Billing updated', 'data': {'plan': tenant.plan, 'billingStatus': tenant.billing_status}}), 200
    except Exception as e:
        logger.error(f"update tenant billing failed: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed: {str(e)}'}), 500


@platform_bp.route('/tenants/<int:tenant_id>/features', methods=['GET'])
@super_admin_required
def get_tenant_features(tenant_id: int):
    try:
        with Session(control_engine) as session:
            tenant = session.query(Tenant).filter_by(id=tenant_id).first()
            if not tenant:
                return jsonify({'success': False, 'message': 'Tenant not found'}), 404
            return jsonify({'success': True, 'data': _tenant_features(session, tenant_id)}), 200
    except Exception as e:
        logger.error(f"get tenant features failed: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed: {str(e)}'}), 500


@platform_bp.route('/tenants/<int:tenant_id>/features', methods=['PUT'])
@super_admin_required
def update_tenant_features(tenant_id: int):
    try:
        payload = request.json or {}
        if not isinstance(payload, dict):
            return jsonify({'success': False, 'message': 'Invalid payload'}), 400

        with Session(control_engine) as session:
            tenant = session.query(Tenant).filter_by(id=tenant_id).first()
            if not tenant:
                return jsonify({'success': False, 'message': 'Tenant not found'}), 404

            for key, value in payload.items():
                feature_key = str(key).strip().lower()
                row = session.query(TenantFeature).filter_by(tenant_id=tenant_id, feature_key=feature_key).first()
                if not row:
                    row = TenantFeature(tenant_id=tenant_id, feature_key=feature_key, is_enabled=bool(value))
                    session.add(row)
                else:
                    row.is_enabled = bool(value)
            session.commit()
            return jsonify({'success': True, 'message': 'Features updated', 'data': _tenant_features(session, tenant_id)}), 200
    except Exception as e:
        logger.error(f"update tenant features failed: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed: {str(e)}'}), 500


@platform_bp.route('/tenants/<int:tenant_id>/permissions/matrix', methods=['GET'])
@super_admin_required
def get_tenant_permissions_matrix(tenant_id: int):
    try:
        with Session(control_engine) as session:
            tenant = session.query(Tenant).filter_by(id=tenant_id).first()
            if not tenant:
                return jsonify({'success': False, 'message': 'Tenant not found'}), 404

            return jsonify({
                'success': True,
                'data': {
                    'features': _tenant_features(session, tenant_id),
                    'permissionsMatrix': _tenant_role_feature_matrix(session, tenant_id),
                }
            }), 200
    except Exception as e:
        logger.error(f"get tenant permissions matrix failed: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed: {str(e)}'}), 500


@platform_bp.route('/tenants/<int:tenant_id>/permissions/matrix', methods=['PUT', 'PATCH'])
@super_admin_required
def update_tenant_permissions_matrix(tenant_id: int):
    """
    Expected payload shape (flexible):
    - { "roles": { "<role>": { "<feature_key>": boolean } } }
    - OR { "<role>": { "<feature_key>": boolean } }
    """
    try:
        payload = request.json or {}
        if not isinstance(payload, dict):
            return jsonify({'success': False, 'message': 'Invalid payload'}), 400

        roles_payload = payload.get('roles', payload)
        if not isinstance(roles_payload, dict):
            return jsonify({'success': False, 'message': 'roles payload must be an object'}), 400

        with Session(control_engine) as session:
            tenant = session.query(Tenant).filter_by(id=tenant_id).first()
            if not tenant:
                return jsonify({'success': False, 'message': 'Tenant not found'}), 404

            # Replace all overrides for this tenant.
            session.query(TenantRoleFeature).filter_by(tenant_id=tenant_id).delete(synchronize_session=False)

            for role, features in roles_payload.items():
                role_norm = str(role).strip().lower()
                if role_norm not in ALLOWED_TENANT_ROLES:
                    return jsonify({'success': False, 'message': f'Invalid role in payload: {role_norm}'}), 400
                if not isinstance(features, dict):
                    return jsonify({'success': False, 'message': f'Features for role {role_norm} must be an object'}), 400

                for feature_key, is_enabled in features.items():
                    feature_key_norm = str(feature_key).strip().lower()
                    if feature_key_norm not in DEFAULT_FEATURES:
                        continue

                    session.add(TenantRoleFeature(
                        tenant_id=tenant_id,
                        role=role_norm,
                        feature_key=feature_key_norm,
                        is_enabled=bool(is_enabled),
                    ))

            session.commit()

            return jsonify({
                'success': True,
                'message': 'Permissions matrix updated',
                'data': {
                    'permissionsMatrix': _tenant_role_feature_matrix(session, tenant_id),
                }
            }), 200
    except Exception as e:
        logger.error(f"update tenant permissions matrix failed: {e}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed: {str(e)}'}), 500
