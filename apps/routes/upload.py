from flask import Blueprint, request, jsonify
from apps.routes.auth import token_required, get_request_tenant_id, tenant_feature_required
from apps.services.audit_logger import write_audit_event
from apps.services.request_context import get_client_ip
import os
import logging
from werkzeug.utils import secure_filename
from pathlib import Path
import json
import re
from email import policy
from email.parser import BytesParser

upload_bp = Blueprint('upload', __name__)
logger = logging.getLogger(__name__)

ALLOWED_EXTENSIONS = {'wav', 'mp3', 'flac', 'm4a', 'm4p', 'ogg', 'wma'}
ALLOWED_CHAT_EXTENSIONS = {'txt', 'json', 'csv'}
ALLOWED_EMAIL_EXTENSIONS = {'txt', 'json', 'csv', 'eml'}
SHARED_FOLDER = os.path.abspath(os.getenv('SHARED_FOLDER') or os.getenv('AUDIO_STORAGE_PATH') or './audio_storage')
MAX_FILE_SIZE = 500 * 1024 * 1024


def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


def allowed_chat_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_CHAT_EXTENSIONS


def allowed_email_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EMAIL_EXTENSIONS


def ensure_shared_folder(tenant_slug: str = None):
    target = SHARED_FOLDER if not tenant_slug else os.path.join(SHARED_FOLDER, tenant_slug)
    Path(target).mkdir(parents=True, exist_ok=True)
    return target


def parse_date(date_str):
    if not date_str:
        return None
    from datetime import datetime
    for fmt in ['%Y-%m-%d', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%dT%H:%M:%S.%fZ', '%d/%m/%Y', '%d-%m-%Y']:
        try:
            return datetime.strptime(date_str, fmt)
        except ValueError:
            continue
    return None


def parse_bool(value):
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.lower() in ('true', '1', 'yes', 'on')
    return bool(value)


def parse_int(value):
    if value is None or value == '':
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def calculate_aht_score(aht_seconds):
    if aht_seconds is None:
        return None
    if aht_seconds < 120:
        return 8
    if aht_seconds <= 150:
        return 4
    return 0


def _build_chat_diarization_from_messages(messages):
    if not isinstance(messages, list):
        return None, None

    lines = []
    transcript_parts = []
    for index, message in enumerate(messages, start=1):
        if not isinstance(message, dict):
            continue
        speaker = str(message.get('speaker') or f'Participant {index}').strip() or f'Participant {index}'
        text_value = str(message.get('text') or message.get('message') or '').strip()
        timestamp = str(message.get('timestamp') or '').strip()
        if not text_value:
            continue
        transcript_parts.append(text_value)
        if timestamp:
            lines.append(f"[{timestamp}] {speaker}: {text_value}")
        else:
            lines.append(f"{speaker}: {text_value}")

    diarization = '\n'.join(lines).strip() or None
    transcript = '\n'.join(transcript_parts).strip() or None
    return transcript, diarization


def _extract_chat_payload():
    transcript = None
    diarization = None
    title = None
    agent_name = None
    created_at = None

    if request.is_json:
        payload = request.get_json(silent=True) or {}
        transcript = (payload.get('transcript') or payload.get('chat_text') or payload.get('text') or '').strip() or None
        diarization = (payload.get('diarization') or '').strip() or None
        title = (payload.get('title') or payload.get('subject') or payload.get('fileName') or '').strip() or None
        agent_name = (payload.get('agent_name') or payload.get('agentName') or '').strip() or None
        created_at = payload.get('created_at') or payload.get('createdAt')
        if not transcript and payload.get('messages'):
            transcript, generated_diarization = _build_chat_diarization_from_messages(payload.get('messages'))
            diarization = diarization or generated_diarization
    else:
        form_data = request.form.to_dict() if request.form else {}
        transcript = (form_data.get('transcript') or form_data.get('chat_text') or form_data.get('text') or '').strip() or None
        diarization = (form_data.get('diarization') or '').strip() or None
        title = (form_data.get('title') or form_data.get('subject') or '').strip() or None
        agent_name = (form_data.get('agent_name') or form_data.get('agentName') or '').strip() or None
        created_at = form_data.get('created_at') or form_data.get('createdAt')

        if 'file' in request.files and request.files['file'].filename:
            file = request.files['file']
            if not allowed_chat_file(file.filename):
                return None, None, None, None, None, f'Invalid chat file type. Allowed types: {", ".join(sorted(ALLOWED_CHAT_EXTENSIONS))}'

            raw_content = file.read()
            try:
                decoded_content = raw_content.decode('utf-8')
            except UnicodeDecodeError:
                decoded_content = raw_content.decode('utf-8', errors='ignore')

            title = title or secure_filename(file.filename)
            if file.filename.lower().endswith('.json'):
                try:
                    parsed = json.loads(decoded_content)
                    if isinstance(parsed, dict):
                        transcript = transcript or str(parsed.get('transcript') or parsed.get('chat_text') or parsed.get('text') or '').strip() or None
                        diarization = diarization or str(parsed.get('diarization') or '').strip() or None
                        agent_name = agent_name or str(parsed.get('agent_name') or parsed.get('agentName') or '').strip() or None
                        if not transcript and parsed.get('messages'):
                            transcript, generated_diarization = _build_chat_diarization_from_messages(parsed.get('messages'))
                            diarization = diarization or generated_diarization
                    elif isinstance(parsed, list):
                        transcript, generated_diarization = _build_chat_diarization_from_messages(parsed)
                        diarization = diarization or generated_diarization
                except json.JSONDecodeError:
                    transcript = transcript or decoded_content.strip() or None
            else:
                transcript = transcript or decoded_content.strip() or None

    if not transcript:
        return None, None, None, None, None, 'Chat transcript is required'

    return transcript, diarization, title, agent_name, created_at, None


def _strip_html(value):
    if not value:
        return ''
    text = re.sub(r'<[^>]+>', ' ', value)
    return re.sub(r'\s+', ' ', text).strip()


def _parse_eml_content(raw_content):
    message = BytesParser(policy=policy.default).parsebytes(raw_content)
    subject = str(message.get('subject') or '').strip() or None
    sender = str(message.get('from') or '').strip() or None
    created_at = str(message.get('date') or '').strip() or None

    body = None
    if message.is_multipart():
        preferred_body = message.get_body(preferencelist=('plain', 'html'))
        if preferred_body is not None:
            content = preferred_body.get_content()
            body = _strip_html(content) if preferred_body.get_content_type() == 'text/html' else str(content).strip()
    else:
        content = message.get_content()
        body = _strip_html(content) if message.get_content_type() == 'text/html' else str(content).strip()

    structured_lines = []
    if sender:
        structured_lines.append(f'From: {sender}')
    if subject:
        structured_lines.append(f'Subject: {subject}')
    if created_at:
        structured_lines.append(f'Date: {created_at}')

    structured = '\n'.join(structured_lines).strip() or None
    return body or None, structured, subject, sender, created_at


def _extract_email_payload():
    transcript = None
    diarization = None
    title = None
    agent_name = None
    created_at = None

    if request.is_json:
        payload = request.get_json(silent=True) or {}
        transcript = (payload.get('body') or payload.get('email_body') or payload.get('transcript') or payload.get('text') or '').strip() or None
        diarization = (payload.get('diarization') or payload.get('headers') or '').strip() or None
        title = (payload.get('subject') or payload.get('title') or payload.get('fileName') or '').strip() or None
        agent_name = (payload.get('sender') or payload.get('from') or payload.get('agent_name') or payload.get('agentName') or '').strip() or None
        created_at = payload.get('created_at') or payload.get('createdAt') or payload.get('sent_at') or payload.get('sentAt')
    else:
        form_data = request.form.to_dict() if request.form else {}
        transcript = (form_data.get('body') or form_data.get('email_body') or form_data.get('transcript') or form_data.get('text') or '').strip() or None
        diarization = (form_data.get('diarization') or form_data.get('headers') or '').strip() or None
        title = (form_data.get('subject') or form_data.get('title') or '').strip() or None
        agent_name = (form_data.get('sender') or form_data.get('from') or form_data.get('agent_name') or form_data.get('agentName') or '').strip() or None
        created_at = form_data.get('created_at') or form_data.get('createdAt') or form_data.get('sent_at') or form_data.get('sentAt')

        if 'file' in request.files and request.files['file'].filename:
            file = request.files['file']
            if not allowed_email_file(file.filename):
                return None, None, None, None, None, f'Invalid email file type. Allowed types: {", ".join(sorted(ALLOWED_EMAIL_EXTENSIONS))}'

            raw_content = file.read()
            try:
                decoded_content = raw_content.decode('utf-8')
            except UnicodeDecodeError:
                decoded_content = raw_content.decode('utf-8', errors='ignore')

            title = title or secure_filename(file.filename)
            lower_name = file.filename.lower()
            if lower_name.endswith('.json'):
                try:
                    parsed = json.loads(decoded_content)
                    if isinstance(parsed, dict):
                        transcript = transcript or str(parsed.get('body') or parsed.get('email_body') or parsed.get('transcript') or parsed.get('text') or '').strip() or None
                        diarization = diarization or str(parsed.get('diarization') or parsed.get('headers') or '').strip() or None
                        title = title or str(parsed.get('subject') or parsed.get('title') or '').strip() or None
                        agent_name = agent_name or str(parsed.get('sender') or parsed.get('from') or parsed.get('agent_name') or parsed.get('agentName') or '').strip() or None
                    else:
                        transcript = transcript or decoded_content.strip() or None
                except json.JSONDecodeError:
                    transcript = transcript or decoded_content.strip() or None
            elif lower_name.endswith('.eml'):
                parsed_body, parsed_structured, parsed_subject, parsed_sender, parsed_date = _parse_eml_content(raw_content)
                transcript = transcript or parsed_body
                diarization = diarization or parsed_structured
                title = title or parsed_subject
                agent_name = agent_name or parsed_sender
                created_at = created_at or parsed_date
            else:
                transcript = transcript or decoded_content.strip() or None

    structured_lines = []
    if agent_name:
        structured_lines.append(f'From: {agent_name}')
    if title:
        structured_lines.append(f'Subject: {title}')
    if created_at:
        structured_lines.append(f'Date: {created_at}')
    structured_email = '\n'.join(structured_lines).strip() or None
    diarization = diarization or structured_email

    if not transcript:
        return None, None, None, None, None, 'Email body is required'

    return transcript, diarization, title, agent_name, created_at, None


@upload_bp.route('/audio', methods=['POST'])
@token_required
@tenant_feature_required('calls_enabled')
def upload_audio():
    try:
        from apps.db.models import CallAudit
        from apps.db.tenant_manager import tenant_session_scope
        from datetime import datetime as dt

        tenant_slug = request.current_user.get('tenant', {}).get('slug')
        tenant_id = get_request_tenant_id()
        uploader = request.current_user.get('email', 'authenticated-user')
        request_ip = get_client_ip()

        if 'file' not in request.files:
            return jsonify({'success': False, 'message': 'No file provided in request'}), 400

        file = request.files['file']
        if file.filename == '':
            return jsonify({'success': False, 'message': 'No file selected'}), 400

        if not allowed_file(file.filename):
            return jsonify({'success': False, 'message': f'Invalid file type. Allowed types: {", ".join(ALLOWED_EXTENSIONS)}'}), 400

        file.seek(0, os.SEEK_END)
        file_size = file.tell()
        file.seek(0)
        if file_size > MAX_FILE_SIZE:
            return jsonify({'success': False, 'message': f'File too large. Maximum size: {MAX_FILE_SIZE / (1024*1024):.0f}MB'}), 400

        shared_folder = ensure_shared_folder(tenant_slug)
        filename = secure_filename(file.filename)
        file_path = os.path.join(shared_folder, filename)

        if os.path.exists(file_path):
            name, ext = os.path.splitext(filename)
            timestamp = dt.now().strftime('%Y%m%d_%H%M%S')
            filename = f"{name}_{timestamp}{ext}"
            file_path = os.path.join(shared_folder, filename)

        file.save(file_path)
        logger.info(f"Audio file uploaded: {filename} ({file_size / (1024*1024):.2f}MB) by {uploader}")

        form_data = request.form.to_dict() if request.form else {}
        # Allow server integrations to send a single "metadata" JSON field
        # (metadata is optional; if absent we still accept the file)
        if form_data.get('metadata'):
            try:
                meta_obj = json.loads(form_data.get('metadata') or '{}')
                if isinstance(meta_obj, dict):
                    # merge metadata fields; explicit form fields win if duplicated
                    merged = {**meta_obj, **{k: v for k, v in form_data.items() if k != 'metadata'}}
                    form_data = merged
            except Exception:
                logger.warning("Invalid metadata JSON field; ignoring.")
        aht_seconds = parse_int(form_data.get('aht_seconds'))
        aht_score = calculate_aht_score(aht_seconds)

        audit_id = None
        if form_data:
            try:
                with tenant_session_scope(tenant_id) as session:
                    call_audit = CallAudit(
                        audit_date=parse_date(form_data.get('audit_date')),
                        call_date=parse_date(form_data.get('call_date')),
                        call_id=form_data.get('call_id') or None,
                        mobile_number=form_data.get('mobile_number') or None,
                        agent_id=form_data.get('agent_id') or None,
                        agent_name=form_data.get('agent_name') or None,
                        xlite_no=form_data.get('xlite_no') or None,
                        process_name=form_data.get('process_name') or None,
                        auditor_name=form_data.get('auditor_name') or None,
                        auditor_comments=form_data.get('auditor_comments') or None,
                        appropriate_greeting=parse_bool(form_data.get('appropriate_greeting')),
                        is_voice_quality_fine=parse_bool(form_data.get('is_voice_quality_fine')),
                        provide_customer_relevant_info=parse_bool(form_data.get('provide_customer_relevant_info')),
                        polite_on_call=parse_bool(form_data.get('polite_on_call')),
                        active_listening=parse_bool(form_data.get('active_listening')),
                        explained_hold_time_dead_air=parse_bool(form_data.get('explained_hold_time_dead_air')),
                        asked_caller_satisfaction=parse_bool(form_data.get('asked_caller_satisfaction')),
                        proper_call_closure=parse_bool(form_data.get('proper_call_closure')),
                        aht_seconds=aht_seconds,
                        aht_score=aht_score,
                        score_without_fatal=parse_int(form_data.get('score_without_fatal')),
                        final_score_with_fatal=parse_int(form_data.get('final_score_with_fatal')),
                        result=form_data.get('result') or None,
                        feedback=form_data.get('feedback') or None,
                        request_ip=request_ip,
                        created_by=uploader
                    )
                    session.add(call_audit)
                    session.commit()
                    audit_id = call_audit.id
            except Exception as audit_error:
                logger.warning(f"Failed to save audit data: {audit_error}")

        write_audit_event(
            tenant_id=tenant_id,
            event_type='upload',
            event_source='upload.audio',
            event_description=f"Audio file uploaded: {filename}",
            created_by=uploader,
        )

        return jsonify({
            'success': True,
            'message': 'File uploaded successfully. Transcription will begin shortly.',
            'data': {
                'filename': filename,
                'size': file_size,
                'size_mb': round(file_size / (1024*1024), 2),
                'path': file_path,
                'audio_url': f"/api/audio/stream/{filename}",
                'audit_id': audit_id
            }
        }), 200

    except Exception as e:
        logger.error(f"Error uploading file: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Upload failed: {str(e)}'}), 500


@upload_bp.route('/audio/status', methods=['GET'])
@token_required
@tenant_feature_required('calls_enabled')
def get_upload_status():
    try:
        from apps.db.models import Transcription, TranscriptionEvents
        from apps.db.tenant_manager import tenant_session_scope

        tenant_slug = request.current_user.get('tenant', {}).get('slug')
        tenant_id = get_request_tenant_id()
        shared_folder = ensure_shared_folder(tenant_slug)

        uploaded_files = []
        if os.path.exists(shared_folder):
            for filename in os.listdir(shared_folder):
                file_path = os.path.join(shared_folder, filename)
                if os.path.isfile(file_path) and allowed_file(filename):
                    file_stat = os.stat(file_path)
                    uploaded_files.append({
                        'filename': filename,
                        'size': file_stat.st_size,
                        'size_mb': round(file_stat.st_size / (1024*1024), 2),
                        'uploaded_at': int(file_stat.st_mtime)
                    })
            # Newest first (by file mtime)
            uploaded_files.sort(key=lambda x: x['uploaded_at'], reverse=True)

        with tenant_session_scope(tenant_id) as session:
            transcriptions = session.query(
                Transcription.audio_file_name,
                Transcription.created_at,
                TranscriptionEvents.classification_status
            ).join(
                TranscriptionEvents,
                Transcription.transcription_id == TranscriptionEvents.transcription_id,
                isouter=True
            ).filter(
                Transcription.analysis_type == 'call'
            ).order_by(Transcription.created_at.desc()).limit(50).all()

            transcription_status = {
                audio_file_name: {
                    'transcribed_at': created_at.isoformat() if created_at else None,
                    'uploaded_at': int(created_at.timestamp()) if created_at else None,
                    'classification_status': status if status is not None else -1
                }
                for audio_file_name, created_at, status in transcriptions
            }

        return jsonify({'success': True, 'data': {'uploaded_files': uploaded_files, 'transcription_status': transcription_status}}), 200

    except Exception as e:
        logger.error(f"Error getting upload status: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed to get status: {str(e)}'}), 500


@upload_bp.route('/chat', methods=['POST'])
@token_required
@tenant_feature_required('chat_enabled')
def upload_chat():
    try:
        from apps.db.models import Transcription, TranscriptionEvents
        from apps.db.tenant_manager import tenant_session_scope

        tenant_id = get_request_tenant_id()
        uploader = request.current_user.get('email', 'authenticated-user')
        request_ip = get_client_ip()

        transcript, diarization, title, agent_name, created_at, error_message = _extract_chat_payload()
        if error_message:
            return jsonify({'success': False, 'message': error_message}), 400

        created_at_value = parse_date(created_at)
        if not title and created_at_value:
            title = f'chat_{created_at_value.strftime("%Y%m%d")}'
        title = title or secure_filename(f'chat_{request.current_user.get("tenant", {}).get("slug", "entry")}_{len(transcript)}')

        with tenant_session_scope(tenant_id) as session:
            transcription = Transcription(
                analysis_type='chat',
                audio=transcript,
                diarization=diarization,
                audio_file_name=title[:200],
                agent_name=agent_name or 'Chat Agent',
                call_start_time=created_at_value,
                source_ip=request_ip,
                created_by=uploader
            )
            session.add(transcription)
            session.flush()

            event = TranscriptionEvents(
                transcription_id=transcription.transcription_id,
                classification_status=0
            )
            session.add(event)
            write_audit_event(
                tenant_id=tenant_id,
                event_type='upload',
                event_source='upload.chat',
                event_description=f"Chat submitted: {transcription.audio_file_name}",
                created_by=uploader,
                session=session,
            )
            session.commit()

            return jsonify({
                'success': True,
                'message': 'Chat submitted successfully. Classification will begin shortly.',
                'data': {
                    'transcription_id': transcription.transcription_id,
                    'analysis_type': 'chat',
                    'title': transcription.audio_file_name,
                    'agent_name': transcription.agent_name,
                    'created_at': transcription.created_at.isoformat() if transcription.created_at else None
                }
            }), 201

    except Exception as e:
        logger.error(f"Error uploading chat: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Chat submission failed: {str(e)}'}), 500


@upload_bp.route('/chat/status', methods=['GET'])
@token_required
@tenant_feature_required('chat_enabled')
def get_chat_status():
    try:
        from apps.db.models import Transcription, TranscriptionEvents
        from apps.db.tenant_manager import tenant_session_scope

        tenant_id = get_request_tenant_id()

        with tenant_session_scope(tenant_id) as session:
            rows = session.query(
                Transcription.transcription_id,
                Transcription.audio_file_name,
                Transcription.agent_name,
                Transcription.created_at,
                TranscriptionEvents.classification_status
            ).join(
                TranscriptionEvents,
                Transcription.transcription_id == TranscriptionEvents.transcription_id,
                isouter=True
            ).filter(
                Transcription.analysis_type == 'chat'
            ).order_by(
                Transcription.created_at.desc()
            ).limit(50).all()

        data = [
            {
                'transcription_id': transcription_id,
                'title': title,
                'agent_name': agent_name,
                'created_at': created_at.isoformat() if created_at else None,
                'uploaded_at': int(created_at.timestamp()) if created_at else None,
                'classification_status': status if status is not None else -1
            }
            for transcription_id, title, agent_name, created_at, status in rows
        ]

        return jsonify({'success': True, 'data': {'chat_status': data}}), 200

    except Exception as e:
        logger.error(f"Error getting chat status: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed to get chat status: {str(e)}'}), 500


@upload_bp.route('/email', methods=['POST'])
@token_required
@tenant_feature_required('email_enabled')
def upload_email():
    try:
        from apps.db.models import Transcription, TranscriptionEvents
        from apps.db.tenant_manager import tenant_session_scope

        tenant_id = get_request_tenant_id()
        uploader = request.current_user.get('email', 'authenticated-user')
        request_ip = get_client_ip()

        transcript, diarization, title, agent_name, created_at, error_message = _extract_email_payload()
        if error_message:
            return jsonify({'success': False, 'message': error_message}), 400

        created_at_value = parse_date(created_at)
        if not title and created_at_value:
            title = f'email_{created_at_value.strftime("%Y%m%d")}'
        title = title or secure_filename(f'email_{request.current_user.get("tenant", {}).get("slug", "entry")}_{len(transcript)}')

        with tenant_session_scope(tenant_id) as session:
            transcription = Transcription(
                analysis_type='email',
                audio=transcript,
                diarization=diarization,
                audio_file_name=title[:200],
                agent_name=(agent_name or 'Email Sender')[:100],
                call_start_time=created_at_value,
                source_ip=request_ip,
                created_by=uploader
            )
            session.add(transcription)
            session.flush()

            event = TranscriptionEvents(
                transcription_id=transcription.transcription_id,
                classification_status=0
            )
            session.add(event)
            write_audit_event(
                tenant_id=tenant_id,
                event_type='upload',
                event_source='upload.email',
                event_description=f"Email submitted: {transcription.audio_file_name}",
                created_by=uploader,
                session=session,
            )
            session.commit()

            return jsonify({
                'success': True,
                'message': 'Email submitted successfully. Classification will begin shortly.',
                'data': {
                    'transcription_id': transcription.transcription_id,
                    'analysis_type': 'email',
                    'title': transcription.audio_file_name,
                    'agent_name': transcription.agent_name,
                    'created_at': transcription.created_at.isoformat() if transcription.created_at else None
                }
            }), 201

    except Exception as e:
        logger.error(f"Error uploading email: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Email submission failed: {str(e)}'}), 500


@upload_bp.route('/email/status', methods=['GET'])
@token_required
@tenant_feature_required('email_enabled')
def get_email_status():
    try:
        from apps.db.models import Transcription, TranscriptionEvents
        from apps.db.tenant_manager import tenant_session_scope

        tenant_id = get_request_tenant_id()

        with tenant_session_scope(tenant_id) as session:
            rows = session.query(
                Transcription.transcription_id,
                Transcription.audio_file_name,
                Transcription.agent_name,
                Transcription.created_at,
                TranscriptionEvents.classification_status
            ).join(
                TranscriptionEvents,
                Transcription.transcription_id == TranscriptionEvents.transcription_id,
                isouter=True
            ).filter(
                Transcription.analysis_type == 'email'
            ).order_by(
                Transcription.created_at.desc()
            ).limit(50).all()

        data = [
            {
                'transcription_id': transcription_id,
                'title': title,
                'agent_name': agent_name,
                'created_at': created_at.isoformat() if created_at else None,
                'uploaded_at': int(created_at.timestamp()) if created_at else None,
                'classification_status': status if status is not None else -1
            }
            for transcription_id, title, agent_name, created_at, status in rows
        ]

        return jsonify({'success': True, 'data': {'email_status': data}}), 200

    except Exception as e:
        logger.error(f"Error getting email status: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed to get email status: {str(e)}'}), 500


