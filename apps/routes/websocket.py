"""
WebSocket handler for real-time notifications.
Provides live updates for:
- New transcription processing started
- Classification completed
- Error notifications
"""
from flask_socketio import SocketIO, emit, join_room, leave_room, disconnect
from flask import request
import logging

logger = logging.getLogger(__name__)

# SocketIO instance - will be initialized in app.py
socketio = None
ALLOWED_CHANNELS = {'general', 'transcription', 'classification', 'anomaly'}
client_context_by_sid = {}


def _resolve_room(channel: str, current_user: dict | None) -> str | None:
    if not current_user:
        return None

    scope = current_user.get('scope')
    if scope == 'platform':
        return f"platform:{channel}"

    tenant_slug = (current_user.get('tenant') or {}).get('slug')
    if not tenant_slug:
        return None
    return f"tenant:{tenant_slug}:{channel}"


def _authenticate_socket(auth_payload: dict | None):
    token = None
    api_key = None

    if isinstance(auth_payload, dict):
        token = auth_payload.get('token')
        api_key = auth_payload.get('apiKey')

    if not token:
        auth_header = request.headers.get('Authorization', '')
        if auth_header.startswith('Bearer '):
            token = auth_header[7:]

    if not token:
        token = request.headers.get('x-auth-token')

    if not api_key:
        api_key = request.headers.get('x-api-key')

    from apps.routes.auth import verify_token, verify_api_key, is_super_admin_payload, _is_active_tenant_id

    if token:
        payload = verify_token(token)
        if payload and is_super_admin_payload(payload):
            return payload

        tenant_id = payload.get('tenant', {}).get('id') if payload else None
        if payload and tenant_id and _is_active_tenant_id(tenant_id):
            return payload

    if api_key:
        payload = verify_api_key(api_key)
        if payload:
            return payload

    return None

def init_socketio(app):
    """Initialize SocketIO with the Flask app."""
    global socketio
    socketio = SocketIO(
        app, 
        cors_allowed_origins=(app.config.get('CORS_ORIGINS_LIST') or []),
        async_mode='eventlet',
        logger=True,
        engineio_logger=True
    )
    
    # Register event handlers
    register_handlers()
    
    return socketio


def register_handlers():
    """Register WebSocket event handlers."""
    
    @socketio.on('connect')
    def handle_connect(auth=None):
        """Handle client connection."""
        client_id = request.sid
        current_user = _authenticate_socket(auth)
        if not current_user:
            logger.warning(f"[WebSocket] Rejected unauthenticated client: {client_id}")
            disconnect()
            return False

        client_context_by_sid[client_id] = current_user
        logger.info(f"[WebSocket] Client connected: {client_id}")
        emit('connected', {
            'status': 'connected',
            'message': 'Connected to WeAudit notification service',
            'client_id': client_id
        })
    
    @socketio.on('disconnect')
    def handle_disconnect():
        """Handle client disconnection."""
        client_id = request.sid
        client_context_by_sid.pop(client_id, None)
        logger.info(f"[WebSocket] Client disconnected: {client_id}")
    
    @socketio.on('subscribe')
    def handle_subscribe(data):
        """Subscribe to notification channels."""
        data = data or {}
        channel = data.get('channel', 'general')
        client_id = request.sid
        current_user = client_context_by_sid.get(client_id)
        if channel not in ALLOWED_CHANNELS:
            emit('subscription_error', {
                'channel': channel,
                'message': 'Invalid notification channel'
            })
            return

        room = _resolve_room(channel, current_user)
        if not room:
            emit('subscription_error', {
                'channel': channel,
                'message': 'Unable to resolve subscription scope'
            })
            return

        join_room(room)
        logger.info(f"[WebSocket] Client {client_id} subscribed to: {room}")
        
        emit('subscribed', {
            'channel': channel,
            'message': f'Subscribed to {channel} notifications'
        })
    
    @socketio.on('unsubscribe')
    def handle_unsubscribe(data):
        """Unsubscribe from notification channels."""
        data = data or {}
        channel = data.get('channel', 'general')
        client_id = request.sid
        current_user = client_context_by_sid.get(client_id)
        if channel not in ALLOWED_CHANNELS:
            return

        room = _resolve_room(channel, current_user)
        if not room:
            return

        leave_room(room)
        logger.info(f"[WebSocket] Client {client_id} unsubscribed from: {room}")
        
        emit('unsubscribed', {
            'channel': channel,
            'message': f'Unsubscribed from {channel}'
        })
    
    @socketio.on('ping')
    def handle_ping():
        """Handle ping for connection keep-alive."""
        emit('pong')


# Notification emission functions - can be called from anywhere in the app

def emit_processing_started(transcription_id: int, filename: str, agent_name: str = None, current_user: dict | None = None):
    """Emit notification when audio processing starts."""
    room = _resolve_room('transcription', current_user)
    if socketio and room:
        socketio.emit('processing_started', {
            'type': 'processing_started',
            'transcription_id': transcription_id,
            'filename': filename,
            'agent_name': agent_name,
            'message': f'Started processing: {filename}'
        }, room=room)
        logger.info(f"[WebSocket] Emitted processing_started for {filename}")


def emit_transcription_complete(transcription_id: int, filename: str, agent_name: str = None, current_user: dict | None = None):
    """Emit notification when transcription is complete."""
    room = _resolve_room('transcription', current_user)
    if socketio and room:
        socketio.emit('transcription_complete', {
            'type': 'transcription_complete',
            'transcription_id': transcription_id,
            'filename': filename,
            'agent_name': agent_name,
            'message': f'Transcription complete: {filename}'
        }, room=room)
        logger.info(f"[WebSocket] Emitted transcription_complete for {filename}")


def emit_classification_complete(
    transcription_id: int,
    quality: str,
    flags_count: int,
    is_anomaly: bool = False,
    current_user: dict | None = None
):
    """Emit notification when classification is complete."""
    room = _resolve_room('classification', current_user)
    if socketio and room:
        socketio.emit('classification_complete', {
            'type': 'classification_complete',
            'transcription_id': transcription_id,
            'quality': quality,
            'flags_count': flags_count,
            'is_anomaly': is_anomaly,
            'message': f'Classification complete: Quality={quality}, Flags={flags_count}'
        }, room=room)
        logger.info(f"[WebSocket] Emitted classification_complete for {transcription_id}")


def emit_anomaly_detected(transcription_id: int, filename: str, anomaly_reasons: list, current_user: dict | None = None):
    """Emit notification when anomaly is detected."""
    room = _resolve_room('anomaly', current_user)
    if socketio and room:
        socketio.emit('anomaly_detected', {
            'type': 'anomaly_detected',
            'transcription_id': transcription_id,
            'filename': filename,
            'reasons': anomaly_reasons,
            'message': f'Anomaly detected in: {filename}',
            'severity': 'warning'
        }, room=room)
        logger.info(f"[WebSocket] Emitted anomaly_detected for {filename}")


def emit_error(transcription_id: int, filename: str, error_message: str, current_user: dict | None = None):
    """Emit notification when an error occurs."""
    room = _resolve_room('general', current_user)
    if socketio and room:
        socketio.emit('processing_error', {
            'type': 'error',
            'transcription_id': transcription_id,
            'filename': filename,
            'error': error_message,
            'message': f'Error processing: {filename}',
            'severity': 'error'
        }, room=room)
        logger.info(f"[WebSocket] Emitted error for {filename}")


def emit_upload_complete(filename: str, file_size: int, current_user: dict | None = None):
    """Emit notification when file upload is complete."""
    room = _resolve_room('general', current_user)
    if socketio and room:
        socketio.emit('upload_complete', {
            'type': 'upload_complete',
            'filename': filename,
            'file_size': file_size,
            'message': f'File uploaded: {filename}'
        }, room=room)
        logger.info(f"[WebSocket] Emitted upload_complete for {filename}")


def emit_stats_update(stats: dict, current_user: dict | None = None):
    """Emit updated statistics."""
    room = _resolve_room('general', current_user)
    if socketio and room:
        socketio.emit('stats_update', {
            'type': 'stats_update',
            'stats': stats
        }, room=room)


def broadcast_notification(notification_type: str, data: dict, room: str = 'general', current_user: dict | None = None):
    """Generic broadcast function for custom notifications."""
    scoped_room = _resolve_room(room, current_user)
    if socketio and scoped_room:
        socketio.emit(notification_type, {
            'type': notification_type,
            **data
        }, room=scoped_room)
        logger.info(f"[WebSocket] Broadcast {notification_type} to {scoped_room}")

