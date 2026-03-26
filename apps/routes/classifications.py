"""
Classifications API: tenant-scoped CRUD for classification flags.
Owner or admin can list, create (custom only), update, and delete (custom only).
System classifications are IDs 1-22; custom use IDs >= 1000.
"""
from flask import Blueprint, request, jsonify
from sqlalchemy import func, text
from apps.db.models import Classification
from apps.db.tenant_manager import tenant_session_scope
from apps.routes.auth import token_required, get_request_tenant_id, tenant_feature_required
from apps.services.audit_logger import write_audit_event
import logging

classifications_bp = Blueprint('classifications', __name__)
logger = logging.getLogger(__name__)

CUSTOM_ID_MIN = 1000
SYSTEM_ID_MAX = 22


def _ensure_admin_access():
    current_user = getattr(request, 'current_user', {}) or {}
    roles = current_user.get('user', {}).get('roles', [])
    if 'owner' in roles or 'admin' in roles:
        return True
    return False


def _current_actor():
    current_user = getattr(request, 'current_user', {}) or {}
    return current_user.get('email') or current_user.get('user', {}).get('name')


@classifications_bp.route('', methods=['GET'])
@token_required
def list_classifications():
    try:
        if not _ensure_admin_access():
            return jsonify({'success': False, 'message': 'Admin access required'}), 403

        tenant_id = get_request_tenant_id()
        if not tenant_id:
            return jsonify({'success': False, 'message': 'Tenant context missing'}), 401

        with tenant_session_scope(tenant_id) as session:
            rows = session.query(Classification).order_by(Classification.classification_id).all()
            data = [
                {
                    'classification_id': r.classification_id,
                    'classification_description': r.classification_description,
                    'classification_score': r.classification_score,
                    'is_system': r.classification_id <= SYSTEM_ID_MAX,
                }
                for r in rows
            ]
            return jsonify({'success': True, 'data': data}), 200
    except Exception as e:
        logger.error(f"List classifications error: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': str(e)}), 500


@classifications_bp.route('', methods=['POST'])
@token_required
@tenant_feature_required('classification_customization_enabled')
def create_classification():
    try:
        if not _ensure_admin_access():
            return jsonify({'success': False, 'message': 'Admin access required'}), 403

        tenant_id = get_request_tenant_id()
        if not tenant_id:
            return jsonify({'success': False, 'message': 'Tenant context missing'}), 401

        body = request.json or {}
        description = (body.get('classification_description') or '').strip()
        if not description:
            return jsonify({'success': False, 'message': 'classification_description is required'}), 400
        score = body.get('classification_score')
        if score is None:
            score = 0
        try:
            score = int(score)
        except (TypeError, ValueError):
            score = 0

        with tenant_session_scope(tenant_id) as session:
            next_id_row = session.query(func.coalesce(func.max(Classification.classification_id), 0) + 1).scalar()
            next_id = max(int(next_id_row or 0), CUSTOM_ID_MIN)
            row = Classification(
                classification_id=next_id,
                classification_description=description[:200],
                classification_score=score,
            )
            session.add(row)
            write_audit_event(
                tenant_id=tenant_id,
                event_type='classification',
                event_source='classifications.create',
                event_description=f"Created classification '{row.classification_description}' (ID {row.classification_id})",
                created_by=_current_actor(),
                session=session,
            )
            session.commit()
            session.refresh(row)
            return jsonify({
                'success': True,
                'message': 'Classification created',
                'data': {
                    'classification_id': row.classification_id,
                    'classification_description': row.classification_description,
                    'classification_score': row.classification_score,
                    'is_system': False,
                },
            }), 201
    except Exception as e:
        logger.error(f"Create classification error: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': str(e)}), 500


@classifications_bp.route('/<int:classification_id>', methods=['PUT'])
@token_required
@tenant_feature_required('classification_customization_enabled')
def update_classification(classification_id):
    try:
        if not _ensure_admin_access():
            return jsonify({'success': False, 'message': 'Admin access required'}), 403

        tenant_id = get_request_tenant_id()
        if not tenant_id:
            return jsonify({'success': False, 'message': 'Tenant context missing'}), 401

        body = request.json or {}
        description = body.get('classification_description')
        score = body.get('classification_score')
        if description is None and score is None:
            return jsonify({'success': False, 'message': 'Provide classification_description and/or classification_score'}), 400

        with tenant_session_scope(tenant_id) as session:
            row = session.query(Classification).filter_by(classification_id=classification_id).first()
            if not row:
                return jsonify({'success': False, 'message': 'Classification not found'}), 404
            if description is not None:
                row.classification_description = str(description).strip()[:200]
            if score is not None:
                try:
                    row.classification_score = int(score)
                except (TypeError, ValueError):
                    pass
            write_audit_event(
                tenant_id=tenant_id,
                event_type='classification',
                event_source='classifications.update',
                event_description=f"Updated classification '{row.classification_description}' (ID {row.classification_id})",
                created_by=_current_actor(),
                session=session,
            )
            session.commit()
            session.refresh(row)
            return jsonify({
                'success': True,
                'message': 'Classification updated',
                'data': {
                    'classification_id': row.classification_id,
                    'classification_description': row.classification_description,
                    'classification_score': row.classification_score,
                    'is_system': row.classification_id <= SYSTEM_ID_MAX,
                },
            }), 200
    except Exception as e:
        logger.error(f"Update classification error: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': str(e)}), 500


@classifications_bp.route('/<int:classification_id>', methods=['DELETE'])
@token_required
@tenant_feature_required('classification_customization_enabled')
def delete_classification(classification_id):
    try:
        if not _ensure_admin_access():
            return jsonify({'success': False, 'message': 'Admin access required'}), 403

        if classification_id <= SYSTEM_ID_MAX:
            return jsonify({'success': False, 'message': 'System classifications cannot be deleted'}), 400

        tenant_id = get_request_tenant_id()
        if not tenant_id:
            return jsonify({'success': False, 'message': 'Tenant context missing'}), 401

        with tenant_session_scope(tenant_id) as session:
            row = session.query(Classification).filter_by(classification_id=classification_id).first()
            if not row:
                return jsonify({'success': False, 'message': 'Classification not found'}), 404
            description = row.classification_description
            session.delete(row)
            write_audit_event(
                tenant_id=tenant_id,
                event_type='classification',
                event_source='classifications.delete',
                event_description=f"Deleted classification '{description}' (ID {classification_id})",
                created_by=_current_actor(),
                session=session,
            )
            session.commit()
            return jsonify({'success': True, 'message': 'Classification deleted'}), 200
    except Exception as e:
        logger.error(f"Delete classification error: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': str(e)}), 500


@classifications_bp.route('/keywords', methods=['GET'])
@token_required
def list_keyword_rules():
    try:
        if not _ensure_admin_access():
            return jsonify({'success': False, 'message': 'Admin access required'}), 403

        tenant_id = get_request_tenant_id()
        if not tenant_id:
            return jsonify({'success': False, 'message': 'Tenant context missing'}), 401

        with tenant_session_scope(tenant_id) as session:
            rows = session.execute(text("""
                SELECT
                    rule_id,
                    category,
                    keyword,
                    severity,
                    action,
                    is_active,
                    created_at,
                    updated_at,
                    created_by
                FROM winaudit.keyword_rules
                ORDER BY is_active DESC, category ASC, rule_id DESC
            """)).mappings().all()

            data = [
                {
                    'rule_id': int(r['rule_id']),
                    'category': r['category'],
                    'keyword': r['keyword'],
                    'severity': int(r['severity']) if r['severity'] is not None else 1,
                    'action': r['action'],
                    'is_active': int(r['is_active']) if r['is_active'] is not None else 1,
                    'created_at': r['created_at'].isoformat() if r['created_at'] else None,
                    'updated_at': r['updated_at'].isoformat() if r['updated_at'] else None,
                    'created_by': r['created_by'],
                }
                for r in rows
            ]
            return jsonify({'success': True, 'data': data}), 200
    except Exception as e:
        logger.error(f"List keyword rules error: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': str(e)}), 500


@classifications_bp.route('/keywords', methods=['POST'])
@token_required
@tenant_feature_required('classification_customization_enabled')
def create_keyword_rule():
    try:
        if not _ensure_admin_access():
            return jsonify({'success': False, 'message': 'Admin access required'}), 403

        tenant_id = get_request_tenant_id()
        if not tenant_id:
            return jsonify({'success': False, 'message': 'Tenant context missing'}), 401

        body = request.json or {}
        category = (body.get('category') or '').strip()
        keyword = (body.get('keyword') or '').strip()
        if not category or not keyword:
            return jsonify({'success': False, 'message': 'category and keyword are required'}), 400

        severity = body.get('severity', 1)
        try:
            severity = int(severity)
        except (TypeError, ValueError):
            severity = 1
        action = (body.get('action') or '').strip() or None
        is_active = body.get('is_active', 1)
        try:
            is_active = int(is_active)
        except (TypeError, ValueError):
            is_active = 1

        current_user = getattr(request, 'current_user', {}) or {}
        created_by = current_user.get('email') or current_user.get('user', {}).get('name')

        with tenant_session_scope(tenant_id) as session:
            row = session.execute(
                text("""
                    INSERT INTO winaudit.keyword_rules (category, keyword, severity, action, is_active, created_by)
                    VALUES (:category, :keyword, :severity, :action, :is_active, :created_by)
                    RETURNING rule_id, category, keyword, severity, action, is_active, created_at, updated_at, created_by
                """),
                {
                    'category': category[:50],
                    'keyword': keyword[:200],
                    'severity': severity,
                    'action': action[:50] if action else None,
                    'is_active': is_active,
                    'created_by': (created_by or '')[:100] or None,
                }
            ).mappings().first()
            write_audit_event(
                tenant_id=tenant_id,
                event_type='classification',
                event_source='keywords.create',
                event_description=f"Created keyword rule '{row['keyword']}' in category '{row['category']}'",
                created_by=_current_actor(),
                session=session,
            )
            session.commit()

            return jsonify({
                'success': True,
                'message': 'Keyword rule created',
                'data': {
                    'rule_id': int(row['rule_id']),
                    'category': row['category'],
                    'keyword': row['keyword'],
                    'severity': int(row['severity']) if row['severity'] is not None else 1,
                    'action': row['action'],
                    'is_active': int(row['is_active']) if row['is_active'] is not None else 1,
                    'created_at': row['created_at'].isoformat() if row['created_at'] else None,
                    'updated_at': row['updated_at'].isoformat() if row['updated_at'] else None,
                    'created_by': row['created_by'],
                }
            }), 201
    except Exception as e:
        logger.error(f"Create keyword rule error: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': str(e)}), 500


@classifications_bp.route('/keywords/<int:rule_id>', methods=['PUT'])
@token_required
@tenant_feature_required('classification_customization_enabled')
def update_keyword_rule(rule_id: int):
    try:
        if not _ensure_admin_access():
            return jsonify({'success': False, 'message': 'Admin access required'}), 403

        tenant_id = get_request_tenant_id()
        if not tenant_id:
            return jsonify({'success': False, 'message': 'Tenant context missing'}), 401

        body = request.json or {}
        fields = {}
        for k in ['category', 'keyword', 'severity', 'action', 'is_active']:
            if k in body:
                fields[k] = body.get(k)
        if not fields:
            return jsonify({'success': False, 'message': 'No fields to update'}), 400

        category = (fields.get('category') or '').strip() if 'category' in fields else None
        keyword = (fields.get('keyword') or '').strip() if 'keyword' in fields else None
        action = (fields.get('action') or '').strip() if 'action' in fields else None
        if action == '':
            action = None

        severity = None
        if 'severity' in fields:
            try:
                severity = int(fields.get('severity'))
            except (TypeError, ValueError):
                severity = None

        is_active = None
        if 'is_active' in fields:
            try:
                is_active = int(fields.get('is_active'))
            except (TypeError, ValueError):
                is_active = None

        with tenant_session_scope(tenant_id) as session:
            updated = session.execute(
                text("""
                    UPDATE winaudit.keyword_rules
                    SET
                        category = COALESCE(:category, category),
                        keyword = COALESCE(:keyword, keyword),
                        severity = COALESCE(:severity, severity),
                        action = :action,
                        is_active = COALESCE(:is_active, is_active),
                        updated_at = CURRENT_TIMESTAMP
                    WHERE rule_id = :rule_id
                    RETURNING rule_id, category, keyword, severity, action, is_active, created_at, updated_at, created_by
                """),
                {
                    'rule_id': rule_id,
                    'category': category[:50] if category is not None else None,
                    'keyword': keyword[:200] if keyword is not None else None,
                    'severity': severity,
                    'action': action[:50] if action is not None else None,
                    'is_active': is_active,
                }
            ).mappings().first()

            if not updated:
                return jsonify({'success': False, 'message': 'Keyword rule not found'}), 404

            write_audit_event(
                tenant_id=tenant_id,
                event_type='classification',
                event_source='keywords.update',
                event_description=f"Updated keyword rule '{updated['keyword']}' (ID {updated['rule_id']})",
                created_by=_current_actor(),
                session=session,
            )
            session.commit()
            return jsonify({
                'success': True,
                'message': 'Keyword rule updated',
                'data': {
                    'rule_id': int(updated['rule_id']),
                    'category': updated['category'],
                    'keyword': updated['keyword'],
                    'severity': int(updated['severity']) if updated['severity'] is not None else 1,
                    'action': updated['action'],
                    'is_active': int(updated['is_active']) if updated['is_active'] is not None else 1,
                    'created_at': updated['created_at'].isoformat() if updated['created_at'] else None,
                    'updated_at': updated['updated_at'].isoformat() if updated['updated_at'] else None,
                    'created_by': updated['created_by'],
                }
            }), 200
    except Exception as e:
        logger.error(f"Update keyword rule error: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': str(e)}), 500


@classifications_bp.route('/keywords/<int:rule_id>', methods=['DELETE'])
@token_required
@tenant_feature_required('classification_customization_enabled')
def delete_keyword_rule(rule_id: int):
    try:
        if not _ensure_admin_access():
            return jsonify({'success': False, 'message': 'Admin access required'}), 403

        tenant_id = get_request_tenant_id()
        if not tenant_id:
            return jsonify({'success': False, 'message': 'Tenant context missing'}), 401

        with tenant_session_scope(tenant_id) as session:
            deleted = session.execute(
                text("""
                    DELETE FROM winaudit.keyword_rules
                    WHERE rule_id = :rule_id
                    RETURNING rule_id
                """),
                {'rule_id': rule_id}
            ).first()
            if not deleted:
                return jsonify({'success': False, 'message': 'Keyword rule not found'}), 404
            write_audit_event(
                tenant_id=tenant_id,
                event_type='classification',
                event_source='keywords.delete',
                event_description=f"Deleted keyword rule ID {rule_id}",
                created_by=_current_actor(),
                session=session,
            )
            session.commit()
            return jsonify({'success': True, 'message': 'Keyword rule deleted'}), 200
    except Exception as e:
        logger.error(f"Delete keyword rule error: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': str(e)}), 500
