from flask import Blueprint, request, jsonify
from sqlalchemy.orm import Session
from sqlalchemy import text
from apps.db.control_base import control_engine
from apps.db.control_models import GlobalUser, Tenant, TenantMembership, TenantInvitation
from apps.db.tenant_manager import tenant_session_scope
from apps.routes.auth import token_required, get_request_tenant_id, tenant_feature_required
from apps.services.audit_logger import write_audit_event
from apps.services.request_context import get_client_ip
from apps.services.email_service import send_email, build_invitation_email
from apps.services.url_builder import build_frontend_url
import secrets
import logging
import hashlib
import datetime

user_bp = Blueprint('user', __name__)
logger = logging.getLogger(__name__)
ALLOWED_TENANT_ROLES = {'tenant_admin', 'admin', 'user', 'viewer', 'auditor'}


def _ensure_admin_access():
    current_user = getattr(request, 'current_user', {}) or {}
    roles = current_user.get('user', {}).get('roles', [])
    if 'owner' in roles or 'admin' in roles or 'tenant_admin' in roles:
        return True
    return False


def _parse_yyyy_mm_dd(date_str: str | None):
    if not date_str:
        return None
    try:
        return datetime.datetime.strptime(date_str, '%Y-%m-%d')
    except Exception:
        return None


def _current_actor():
    current_user = getattr(request, 'current_user', {}) or {}
    return current_user.get('email') or current_user.get('user', {}).get('name')


def _active_user_count(session, tenant_id: int) -> int:
    return session.query(TenantMembership).join(
        GlobalUser, TenantMembership.user_id == GlobalUser.id
    ).filter(
        TenantMembership.tenant_id == tenant_id,
        TenantMembership.is_active == True,
        GlobalUser.is_active == True
    ).count()


@user_bp.route('', methods=['GET'])
@token_required
def get_users():
    try:
        if not _ensure_admin_access():
            return jsonify({'success': False, 'message': 'Admin access required'}), 403

        tenant_id = get_request_tenant_id()
        query = request.args.get('q', '').strip()

        with Session(control_engine) as session:
            rows = session.query(GlobalUser, TenantMembership).join(
                TenantMembership, TenantMembership.user_id == GlobalUser.id
            ).filter(
                TenantMembership.tenant_id == tenant_id
            )

            if query:
                rows = rows.filter(
                    (GlobalUser.name.ilike(f'%{query}%')) |
                    (GlobalUser.email.ilike(f'%{query}%'))
                )

            rows = rows.order_by(GlobalUser.created_at.desc()).all()

            users_data = []
            for user, membership in rows:
                status = 0 if membership.is_active and user.is_active else 1
                users_data.append({
                    'id': user.id,
                    'name': user.name,
                    'email': user.email,
                    'role': membership.role,
                    'status': status,
                    'createdAt': user.created_at.isoformat() if user.created_at else None,
                    'updatedAt': user.updated_at.isoformat() if user.updated_at else None
                })

            return jsonify({'success': True, 'data': users_data}), 200

    except Exception as e:
        logger.error(f"Error fetching users: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed to fetch users: {str(e)}'}), 500


@user_bp.route('/invite', methods=['POST'])
@token_required
def invite_user():
    try:
        if not _ensure_admin_access():
            return jsonify({'success': False, 'message': 'Admin access required'}), 403

        data = request.json or {}
        name = data.get('name')
        email = data.get('email')
        role = (data.get('role') or 'viewer').strip().lower()

        if not name or not email:
            return jsonify({'success': False, 'message': 'Name and email are required'}), 400
        if role not in ALLOWED_TENANT_ROLES:
            return jsonify({'success': False, 'message': f'Invalid role. Allowed roles: {", ".join(sorted(ALLOWED_TENANT_ROLES))}'}), 400

        tenant_id = get_request_tenant_id()
        inviter_user_id = (request.current_user or {}).get('user', {}).get('id')
        request_ip = get_client_ip()

        with Session(control_engine) as session:
            # Don't auto-create a real user here. Create a pending invitation instead.
            tenant = session.query(Tenant).filter_by(id=tenant_id, is_active=True).first()
            if not tenant:
                return jsonify({'success': False, 'message': 'Tenant not found'}), 404
            active_users = _active_user_count(session, tenant_id)
            if active_users >= int(tenant.max_users or 0):
                return jsonify({'success': False, 'message': 'License limit reached. Cannot invite more users.'}), 409

            existing_user = session.query(GlobalUser).filter_by(email=email).first()
            if existing_user:
                existing_membership = session.query(TenantMembership).filter_by(
                    tenant_id=tenant_id,
                    user_id=existing_user.id
                ).first()
                if existing_membership:
                    return jsonify({'success': False, 'message': 'User already belongs to this tenant'}), 400

            # Remove stale pending invites to avoid unique collisions on (tenant_id, email, status)
            session.query(TenantInvitation).filter_by(
                tenant_id=tenant_id,
                email=email,
                status='pending'
            ).delete(synchronize_session=False)
            now = datetime.datetime.utcnow()

            raw_token = secrets.token_urlsafe(32)
            token_hash = hashlib.sha256(raw_token.encode('utf-8')).hexdigest()
            expires_at = now + datetime.timedelta(hours=48)

            invitation = TenantInvitation(
                tenant_id=tenant_id,
                email=email,
                name=name,
                role=role,
                token_hash=token_hash,
                expires_at=expires_at,
                status='pending',
                invited_by_user_id=inviter_user_id,
                invited_ip=request_ip,
            )
            session.add(invitation)
            session.flush()

            invite_link = build_frontend_url('/accept-invite', token=raw_token)

            session.commit()
            subject, text_body, html_body = build_invitation_email(
                tenant_name=tenant.company_name,
                recipient_name=name,
                role=role,
                invite_link=invite_link,
                expires_at_iso=expires_at.isoformat(),
            )
            email_sent = send_email(to_email=email, subject=subject, text_body=text_body, html_body=html_body)
            if not email_sent:
                return jsonify({
                    'success': False,
                    'message': 'Invitation was created, but the email could not be delivered. Please verify SMTP settings or share the invite link manually.',
                    'data': {
                        'invitationId': invitation.id,
                        'email': email,
                        'name': name,
                        'role': role,
                        'expiresAt': expires_at.isoformat(),
                        'inviteLink': invite_link,
                        'emailSent': False,
                    }
                }), 502
            write_audit_event(
                tenant_id=tenant_id,
                event_type='user_change',
                event_source='user.invite',
                event_description=f"Invited {email} as {role}",
                created_by=_current_actor(),
            )
            return jsonify({
                'success': True,
                'message': 'Invitation created successfully',
                'data': {
                    'invitationId': invitation.id,
                    'email': email,
                    'name': name,
                    'role': role,
                    'expiresAt': expires_at.isoformat(),
                    'inviteLink': invite_link,
                    'emailSent': email_sent,
                }
            }), 201

    except Exception as e:
        logger.error(f"Error inviting user: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed to invite user: {str(e)}'}), 500


@user_bp.route('/audit-log', methods=['GET'])
@token_required
@tenant_feature_required('audit_log_enabled')
def get_audit_log():
    try:
        if not _ensure_admin_access():
            return jsonify({'success': False, 'message': 'Admin access required'}), 403

        tenant_id = get_request_tenant_id()
        if not tenant_id:
            return jsonify({'success': False, 'message': 'Tenant context missing'}), 401

        event_type = (request.args.get('event_type') or '').strip()
        created_by = (request.args.get('user') or '').strip()
        request_ip = (request.args.get('request_ip') or '').strip()
        from_date = _parse_yyyy_mm_dd(request.args.get('from_date'))
        to_date = _parse_yyyy_mm_dd(request.args.get('to_date'))
        to_exclusive = (to_date + datetime.timedelta(days=1)) if to_date else None

        limit = request.args.get('limit', 200)
        try:
            limit = max(1, min(int(limit), 500))
        except Exception:
            limit = 200

        try:
            with tenant_session_scope(tenant_id) as session:
                sql = """
                    SELECT event_id, event_type, event_source, event_description, created_at, created_by, request_ip
                    FROM winaudit.log_events
                    WHERE 1=1
                """
                params: dict = {}
                if event_type:
                    sql += " AND event_type = :event_type"
                    params['event_type'] = event_type
                if created_by:
                    sql += " AND created_by ILIKE :created_by"
                    params['created_by'] = f"%{created_by}%"
                if request_ip:
                    sql += " AND request_ip ILIKE :request_ip"
                    params['request_ip'] = f"%{request_ip}%"
                if from_date:
                    sql += " AND created_at >= :from_date"
                    params['from_date'] = from_date
                if to_exclusive:
                    sql += " AND created_at < :to_exclusive"
                    params['to_exclusive'] = to_exclusive

                sql += " ORDER BY created_at DESC, event_id DESC LIMIT :limit"
                params['limit'] = limit

                rows = session.execute(text(sql), params).mappings().all()
                data = [
                    {
                        'event_id': int(r['event_id']),
                        'event_type': r['event_type'],
                        'event_source': r['event_source'],
                        'event_description': r['event_description'],
                        'created_at': r['created_at'].isoformat() if r['created_at'] else None,
                        'created_by': r['created_by'],
                        'request_ip': r['request_ip'],
                    }
                    for r in rows
                ]

                return jsonify({'success': True, 'data': data}), 200
        except ValueError as ve:
            return jsonify({'success': False, 'message': str(ve)}), 404
    except Exception as e:
        logger.error(f"Error in get_audit_log: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed to fetch audit log: {str(e)}'}), 500


@user_bp.route('/invite/lookup', methods=['GET'])
def lookup_invite():
    """Public endpoint: validate invite token and return context for the accept-invite page."""
    try:
        token = (request.args.get('token') or '').strip()
        if not token:
            return jsonify({'success': False, 'message': 'token is required'}), 400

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

            tenant = session.query(Tenant).filter_by(id=invite.tenant_id).first()
            if not tenant:
                return jsonify({'success': False, 'message': 'Tenant not found'}), 404

            return jsonify({
                'success': True,
                'data': {
                    'email': invite.email,
                    'name': invite.name,
                    'role': invite.role,
                    'tenant': {
                        'id': tenant.id,
                        'slug': tenant.slug,
                        'companyName': tenant.company_name
                    },
                    'expiresAt': invite.expires_at.isoformat()
                }
            }), 200

    except Exception as e:
        logger.error(f"Error looking up invite: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed to lookup invite: {str(e)}'}), 500


@user_bp.route('/<int:user_id>', methods=['PUT'])
@token_required
def update_user_status(user_id):
    try:
        if not _ensure_admin_access():
            return jsonify({'success': False, 'message': 'Admin access required'}), 403

        data = request.json or {}
        status = data.get('status')
        role = data.get('role')

        if status is None and role is None:
            return jsonify({'success': False, 'message': 'status or role is required'}), 400

        tenant_id = get_request_tenant_id()

        with Session(control_engine) as session:
            membership = session.query(TenantMembership).filter_by(
                tenant_id=tenant_id,
                user_id=user_id
            ).first()

            if not membership:
                return jsonify({'success': False, 'message': 'User membership not found'}), 404

            target_user = session.query(GlobalUser).filter_by(id=user_id).first()

            changes: list[str] = []
            if status is not None:
                if int(status) == 0 and not membership.is_active:
                    tenant = session.query(Tenant).filter_by(id=tenant_id, is_active=True).first()
                    if tenant:
                        active_users = _active_user_count(session, tenant_id)
                        if active_users >= int(tenant.max_users or 0):
                            return jsonify({'success': False, 'message': 'License limit reached. Cannot activate user.'}), 409
                membership.is_active = (status == 0)
                changes.append(f"status set to {'active' if status == 0 else 'disabled'}")
            if role:
                role = str(role).strip().lower()
                if role not in ALLOWED_TENANT_ROLES:
                    return jsonify({'success': False, 'message': f'Invalid role. Allowed roles: {", ".join(sorted(ALLOWED_TENANT_ROLES))}'}), 400
                membership.role = role
                changes.append(f"role changed to {role}")

            session.commit()
            write_audit_event(
                tenant_id=tenant_id,
                event_type='user_change',
                event_source='user.update',
                event_description=f"Updated user {(target_user.email if target_user else user_id)}: {', '.join(changes) or 'membership updated'}",
                created_by=_current_actor(),
            )
            return jsonify({'success': True, 'message': 'User membership updated successfully'}), 200

    except Exception as e:
        logger.error(f"Error updating user membership: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed to update user membership: {str(e)}'}), 500


@user_bp.route('/<int:user_id>', methods=['DELETE'])
@token_required
def delete_user(user_id):
    try:
        if not _ensure_admin_access():
            return jsonify({'success': False, 'message': 'Admin access required'}), 403

        tenant_id = get_request_tenant_id()

        with Session(control_engine) as session:
            membership = session.query(TenantMembership).filter_by(
                tenant_id=tenant_id,
                user_id=user_id
            ).first()

            if not membership:
                return jsonify({'success': False, 'message': 'User membership not found'}), 404

            target_user = session.query(GlobalUser).filter_by(id=user_id).first()

            session.delete(membership)
            session.commit()
            write_audit_event(
                tenant_id=tenant_id,
                event_type='user_change',
                event_source='user.delete',
                event_description=f"Removed user {(target_user.email if target_user else user_id)} from tenant",
                created_by=_current_actor(),
            )

            return jsonify({'success': True, 'message': 'User removed from tenant successfully'}), 200

    except Exception as e:
        logger.error(f"Error removing user from tenant: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed to remove user: {str(e)}'}), 500


