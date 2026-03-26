from flask import Blueprint, Response, request, jsonify
from apps.db.models import Transcription
from apps.db.tenant_manager import tenant_session_scope
from apps.routes.auth import token_required, get_request_tenant_id
import os
import logging
import re
import mimetypes

audio_bp = Blueprint('audio', __name__)
logger = logging.getLogger(__name__)

# Secure filename pattern - alphanumeric, dots, hyphens, underscores only
SECURE_FILENAME_PATTERN = re.compile(r'^[\w\-\.]+$')

# Audio storage path (should match TranscriptionService)
AUDIO_STORAGE_PATH = os.getenv('AUDIO_STORAGE_PATH', './audio_storage')
PROCESSED_FOLDER = os.getenv('PROCESSED_FOLDER', './Processed')
SHARED_FOLDER = os.path.abspath(os.getenv('SHARED_FOLDER') or os.getenv('AUDIO_STORAGE_PATH') or './audio_storage')

@audio_bp.route('/stream/<filename>', methods=['GET'])
@token_required
def stream_audio(filename):
    try:
        if '..' in filename or '/' in filename or '\\' in filename:
            return jsonify({'success': False, 'message': 'Invalid filename'}), 400

        if not SECURE_FILENAME_PATTERN.match(filename):
            return jsonify({'success': False, 'message': 'Invalid filename'}), 400

        tenant_slug = request.current_user.get('tenant', {}).get('slug')
        tenant_id = get_request_tenant_id()
        if not tenant_slug or not tenant_id:
            return jsonify({'success': False, 'message': 'Tenant context missing from token'}), 401

        file_path = None
        possible_paths = [
            os.path.join(SHARED_FOLDER, tenant_slug, filename),
            os.path.join(PROCESSED_FOLDER, tenant_slug, filename),
            os.path.join(AUDIO_STORAGE_PATH, tenant_slug, filename),
            os.path.join(AUDIO_STORAGE_PATH, tenant_slug, 'processed', filename),
        ]

        for path in possible_paths:
            if os.path.exists(path) and os.path.isfile(path):
                file_path = path
                break

        if not file_path:
            with tenant_session_scope(tenant_id) as session:
                transcription = session.query(Transcription).filter_by(audio_file_name=filename).first()
                if not transcription:
                    return jsonify({'success': False, 'message': 'Audio file not found'}), 404

        if not file_path or not os.path.exists(file_path):
            return jsonify({'success': False, 'message': 'Audio file not found on server'}), 404

        file_size = os.path.getsize(file_path)
        guessed_mime, _ = mimetypes.guess_type(file_path)
        content_type = guessed_mime or 'application/octet-stream'

        # Support range requests for smooth playback/seeking
        range_header = request.headers.get('Range', '')
        if range_header:
            # Example: "bytes=0-"
            match = re.match(r'^bytes=(\d*)-(\d*)$', range_header)
            if not match:
                return jsonify({'success': False, 'message': 'Invalid Range header'}), 416

            start_str, end_str = match.groups()
            start = int(start_str) if start_str else 0
            end = int(end_str) if end_str else file_size - 1

            if start >= file_size:
                return jsonify({'success': False, 'message': 'Range start out of bounds'}), 416

            end = min(end, file_size - 1)
            length = end - start + 1

            def generate():
                with open(file_path, 'rb') as f:
                    f.seek(start)
                    remaining = length
                    chunk_size = 1024 * 256
                    while remaining > 0:
                        chunk = f.read(min(chunk_size, remaining))
                        if not chunk:
                            break
                        remaining -= len(chunk)
                        yield chunk

            rv = Response(generate(), status=206, mimetype=content_type, direct_passthrough=True)
            rv.headers.add('Content-Range', f'bytes {start}-{end}/{file_size}')
            rv.headers.add('Accept-Ranges', 'bytes')
            rv.headers.add('Content-Length', str(length))
            rv.headers.add('Cache-Control', 'private, max-age=0, no-cache')
            return rv

        def full_generate():
            with open(file_path, 'rb') as f:
                while True:
                    chunk = f.read(1024 * 256)
                    if not chunk:
                        break
                    yield chunk

        rv = Response(full_generate(), mimetype=content_type, direct_passthrough=True)
        rv.headers.add('Accept-Ranges', 'bytes')
        rv.headers.add('Content-Length', str(file_size))
        rv.headers.add('Cache-Control', 'private, max-age=0, no-cache')
        return rv

    except Exception as e:
        logger.error(f"Error streaming audio {filename}: {str(e)}", exc_info=True)
        return jsonify({'success': False, 'message': f'Failed to stream audio: {str(e)}'}), 500


