from datetime import datetime
from apps.db.base import Base
from sqlalchemy import Column, ForeignKey, Integer, String, DateTime, Text, Boolean
from werkzeug.security import generate_password_hash, check_password_hash

class User(Base):
    __tablename__ = "users"
    __table_args__ = {"schema": "winaudit"}
    
    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False)
    email = Column(String(100), unique=True, nullable=False)
    password_hash = Column(String(255), nullable=False)
    role = Column(String(50), default="user")
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    def set_password(self, password):
        self.password_hash = generate_password_hash(password)
    
    def check_password(self, password):
        return check_password_hash(self.password_hash, password)
    
    def __repr__(self):
        return f'<User {self.email}>'

# Import models from other services (read-only)
class Transcription(Base):
    __tablename__ = "transcription"
    __table_args__ = {"schema": "winaudit"}
    
    transcription_id = Column(Integer, primary_key=True)
    analysis_type = Column(String(20), nullable=False, default='call')
    audio = Column(Text, nullable=False)
    diarization = Column(Text, nullable=True)
    audio_file_name = Column(String(200), nullable=False)
    agent_name = Column(String(100), nullable=True)
    call_duration_sec = Column(Integer, nullable=True)
    call_start_time = Column(DateTime, nullable=True)
    source_ip = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    created_by = Column(String(100), nullable=True)

class TranscriptionEvents(Base):
    __tablename__ = "transcription_events"
    __table_args__ = {"schema": "winaudit"}
    
    transcription_id = Column(Integer, ForeignKey('winaudit.transcription.transcription_id'), nullable=False, primary_key=True)
    classification_status = Column(Integer, nullable=False, default=0)

class Classification(Base):
    __tablename__ = "classification"
    __table_args__ = {"schema": "winaudit"}
    
    classification_id = Column(Integer, primary_key=True)
    classification_description = Column(String(200), nullable=False)
    classification_score = Column(Integer, nullable=False, default=0)

class ClassificationFlags(Base):
    __tablename__ = "classification_flags"
    __table_args__ = {"schema": "winaudit"}
    
    transcription_id = Column(Integer, ForeignKey('winaudit.transcription.transcription_id'), primary_key=True)
    classification_id = Column(Integer, ForeignKey('winaudit.classification.classification_id'), primary_key=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    created_by = Column(String(200), nullable=False)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class CallMetrics(Base):
    __tablename__ = "call_metrics"
    __table_args__ = {"schema": "winaudit"}
    
    transcription_id = Column(Integer, ForeignKey('winaudit.transcription.transcription_id'), primary_key=True)
    total_silence_time = Column(Integer, nullable=True, default=0)
    silence_count = Column(Integer, nullable=True, default=0)
    talk_over_count = Column(Integer, nullable=True, default=0)
    talk_over_percentage = Column(Integer, nullable=True, default=0)
    speaker_talk_times = Column(Text, nullable=True)
    sentiment_score = Column(Integer, nullable=True)
    sentiment_label = Column(String(20), nullable=True)
    emotion_scores = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class CallAudit(Base):
    """Call Audit form data - stores all audit fields when uploading audio"""
    __tablename__ = "call_audit"
    __table_args__ = {"schema": "winaudit"}
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    transcription_id = Column(Integer, ForeignKey('winaudit.transcription.transcription_id'), nullable=True)
    
    # Call Information
    audit_date = Column(DateTime, nullable=True)
    call_date = Column(DateTime, nullable=True)
    call_id = Column(String(100), nullable=True)  # Call ID / Master ID
    mobile_number = Column(String(20), nullable=True)
    agent_id = Column(String(50), nullable=True)
    agent_name = Column(String(100), nullable=True)
    xlite_no = Column(String(50), nullable=True)  # X-Lite Number
    process_name = Column(String(100), nullable=True)
    auditor_name = Column(String(100), nullable=True)
    auditor_comments = Column(Text, nullable=True)
    
    # Quality Parameters (Boolean checkboxes)
    appropriate_greeting = Column(Boolean, nullable=True, default=None)
    is_voice_quality_fine = Column(Boolean, nullable=True, default=None)
    provide_customer_relevant_info = Column(Boolean, nullable=True, default=None)
    polite_on_call = Column(Boolean, nullable=True, default=None)  # Polite on Call / Unfriendly Nature
    active_listening = Column(Boolean, nullable=True, default=None)
    explained_hold_time_dead_air = Column(Boolean, nullable=True, default=None)
    asked_caller_satisfaction = Column(Boolean, nullable=True, default=None)
    proper_call_closure = Column(Boolean, nullable=True, default=None)  # Waited for Caller End-up and Appropriately Closed
    
    # AHT (Average Handling Time)
    aht_seconds = Column(Integer, nullable=True)  # AHT in seconds
    aht_score = Column(Integer, nullable=True)  # < 120 sec = 8, 120-150 sec = 4, > 150 sec = 0
    
    # Scoring
    score_without_fatal = Column(Integer, nullable=True)
    final_score_with_fatal = Column(Integer, nullable=True)
    result = Column(String(50), nullable=True)  # Pass/Fail/etc.
    feedback = Column(Text, nullable=True)
    request_ip = Column(String(64), nullable=True)
    
    # Timestamps
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    created_by = Column(String(100), nullable=True)