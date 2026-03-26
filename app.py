from flask import Flask, g, request
from flask_cors import CORS
from dotenv import load_dotenv
import os
import logging
import time
import uuid
from apps.routes.auth import auth_bp
from apps.routes.analytics import analytics_bp
from apps.routes.audio import audio_bp
from apps.routes.upload import upload_bp
from apps.routes.user import user_bp
from apps.routes.export import export_bp
from apps.routes.classifications import classifications_bp
from apps.routes.platform import platform_bp
from apps.routes.websocket import init_socketio
from apps.services.config import require_env
from logger.logging_config import setup_logging

# Load environment variables first
load_dotenv()

# Create Flask App
app = Flask(__name__)
app.config['SECRET_KEY'] = require_env('JWT_SECRET')

# Enable CORS for frontend
cors_origins = os.getenv('CORS_ORIGINS', 'http://localhost:5173,http://localhost:5176,http://192.168.68.131:5176')
cors_origins_list = [origin.strip() for origin in cors_origins.split(',') if origin.strip()]
app.config['CORS_ORIGINS_LIST'] = cors_origins_list
CORS(app, origins=cors_origins_list)

# Initialize SocketIO for real-time notifications
socketio = init_socketio(app)

# Configure logging
setup_logging()
logger = logging.getLogger(__name__)

# Log database URL (masked) for debugging
db_url = os.getenv('DATABASE_URL', 'not set')
if db_url != 'not set':
    masked_url = db_url.split('@')[1] if '@' in db_url else '***'
    logger.info(f"Database URL configured: postgresql://***@{masked_url}")
else:
    logger.warning("DATABASE_URL not set in environment variables")

# Register Blueprints
app.register_blueprint(auth_bp, url_prefix="/api/auth")
app.register_blueprint(analytics_bp, url_prefix="/api/analytics")
app.register_blueprint(audio_bp, url_prefix="/api/audio")
app.register_blueprint(upload_bp, url_prefix="/api/upload")
app.register_blueprint(user_bp, url_prefix="/api/user")
app.register_blueprint(export_bp, url_prefix="/api/export")
app.register_blueprint(classifications_bp, url_prefix="/api/classifications")
app.register_blueprint(platform_bp, url_prefix="/api/platform")

@app.before_request
def start_request_timer():
    g.request_started_at = time.perf_counter()
    g.request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())

@app.after_request
def log_request(response):
    started_at = getattr(g, "request_started_at", None)
    duration_ms = round((time.perf_counter() - started_at) * 1000, 2) if started_at else None
    current_user = getattr(request, "current_user", None)
    tenant = current_user.get("tenant") if isinstance(current_user, dict) else None

    response.headers["X-Request-ID"] = getattr(g, "request_id", "")

    logger.info(
        "request.completed",
        extra={
            "request_id": getattr(g, "request_id", None),
            "method": request.method,
            "path": request.path,
            "status_code": response.status_code,
            "duration_ms": duration_ms,
            "remote_addr": request.headers.get("X-Forwarded-For", request.remote_addr),
            "user_id": current_user.get("user_id") if isinstance(current_user, dict) else None,
            "tenant_slug": tenant.get("slug") if isinstance(tenant, dict) else None,
        },
    )

    return response

@app.route('/api/health', methods=['GET'])
def health_check():
    return {"status": "healthy", "service": "WeAudit-APIService"}

if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    logger.info(f"Starting WeAudit API Service on port {port}")
    logger.info(f"CORS origins: {cors_origins}")
    logger.info("WebSocket support enabled for real-time notifications")
    
        # Initialize control-plane and legacy database tables on startup
    try:
        from init_control_database import init_control_database
        logger.info("Initializing control-plane database tables...")
        if init_control_database():
            logger.info("[OK] Control-plane database tables initialized successfully")
        else:
            logger.warning("[WARNING] Control-plane initialization had issues, but continuing...")
    except Exception as e:
        logger.error(f"Control-plane initialization error: {str(e)}")

    try:
        from init_database import init_database
        logger.info("Initializing business database tables...")
        if init_database():
            logger.info("[OK] Business database tables initialized successfully")
        else:
            logger.warning("[WARNING] Business database initialization had issues, but continuing...")
    except Exception as e:
        logger.error(f"Database initialization error: {str(e)}")
        logger.error("Please check your DATABASE_URL in .env file")

    
    # Test database connection on startup
    try:
        from apps.db.base import engine
        from sqlalchemy import text
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        logger.info("Database connection test successful")
    except Exception as e:
        logger.error(f"Database connection test failed: {str(e)}")
        logger.error("Please check your DATABASE_URL in .env file")
    
    # Run with SocketIO for WebSocket support
    socketio.run(app, debug=False, host="0.0.0.0", port=port)

