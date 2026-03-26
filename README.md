# WeAudit API Service

Main API service that connects the frontend with transcription and classification services.

## Features

- User authentication (JWT-based)
- Analytics endpoints for dashboard
- Audio streaming
- RESTful API

## Setup

1. Install dependencies:
```bash
pip install -r requirements.txt
```

2. Create `.env` file:
```env
DATABASE_URL=postgresql://postgres:password@localhost:5432/postgres
JWT_SECRET=your-secret-key-here
PORT=5000
CORS_ORIGINS=http://localhost:5173,http://localhost:3000
AUDIO_STORAGE_PATH=./audio_storage
PROCESSED_FOLDER=./Processed
LOG_LEVEL=INFO
LOG_FILE=api_service.log
```

3. Run the service:
```bash
python app.py
```

## API Endpoints

### Authentication
- `POST /api/auth/login` - User login
- `POST /api/auth/signup` - User registration
- `GET /api/auth/verify` - Verify token

### Analytics
- `GET /api/analytics/analytics-graph` - Get analytics graph data
- `GET /api/analytics/call-details` - Get paginated call details
- `GET /api/analytics/days-quality` - Get quality trends

### Audio
- `GET /api/audio/stream/<filename>` - Stream audio files

## Database Schema

The service expects a `users` table in the `winaudit` schema. Run migrations to create it.

