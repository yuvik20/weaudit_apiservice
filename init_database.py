#!/usr/bin/env python3
"""
Database initialization script.
Supports initialization of both:
- legacy/shared DB (default app engine)
- tenant DBs (pass a tenant engine)
"""

from dotenv import load_dotenv
from apps.db.base import engine as default_engine
from sqlalchemy.orm import Session
from sqlalchemy import text, inspect, create_engine
import logging

load_dotenv()
logger = logging.getLogger(__name__)


def _ensure_schema_and_tables(target_engine, include_users: bool = True):
    with Session(target_engine) as session:
        session.execute(text("CREATE SCHEMA IF NOT EXISTS winaudit"))
        session.commit()

        inspector = inspect(target_engine)
        tables_in_schema = inspector.get_table_names(schema='winaudit')

        if include_users and 'users' not in tables_in_schema:
            session.execute(text("""
                CREATE TABLE IF NOT EXISTS winaudit.users (
                    id SERIAL PRIMARY KEY,
                    name VARCHAR(100) NOT NULL,
                    email VARCHAR(100) UNIQUE NOT NULL,
                    password_hash VARCHAR(255) NOT NULL,
                    role VARCHAR(50) DEFAULT 'user',
                    is_active BOOLEAN DEFAULT TRUE,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS idx_users_email ON winaudit.users(email);
            """))
            session.commit()

        if 'transcription' not in tables_in_schema:
            session.execute(text("""
                CREATE TABLE IF NOT EXISTS winaudit.transcription (
                    transcription_id SERIAL PRIMARY KEY,
                    analysis_type VARCHAR(20) NOT NULL DEFAULT 'call',
                    audio TEXT NOT NULL,
                    diarization TEXT,
                    audio_file_name VARCHAR(200) NOT NULL,
                    agent_name VARCHAR(100),
                    call_duration_sec INTEGER,
                    call_start_time TIMESTAMP,
                    source_ip VARCHAR(64),
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    created_by VARCHAR(100)
                );
                CREATE INDEX IF NOT EXISTS idx_transcription_created_at ON winaudit.transcription(created_at);
                CREATE INDEX IF NOT EXISTS idx_transcription_agent_name ON winaudit.transcription(agent_name);
            """))
            session.commit()

        transcription_columns = {column["name"] for column in inspector.get_columns('transcription', schema='winaudit')}
        if 'analysis_type' not in transcription_columns:
            session.execute(text("""
                ALTER TABLE winaudit.transcription
                ADD COLUMN analysis_type VARCHAR(20) NOT NULL DEFAULT 'call'
            """))
            session.commit()
            session.execute(text("""
                CREATE INDEX IF NOT EXISTS idx_transcription_analysis_type
                ON winaudit.transcription(analysis_type)
            """))
            session.commit()

        if 'source_ip' not in transcription_columns:
            session.execute(text("""
                ALTER TABLE winaudit.transcription
                ADD COLUMN source_ip VARCHAR(64)
            """))
            session.commit()
        else:
            session.execute(text("""
                CREATE INDEX IF NOT EXISTS idx_transcription_analysis_type
                ON winaudit.transcription(analysis_type)
            """))
            session.commit()

        if 'call_metrics' not in tables_in_schema:
            session.execute(text("""
                CREATE TABLE IF NOT EXISTS winaudit.call_metrics (
                    transcription_id INTEGER PRIMARY KEY,
                    total_silence_time INTEGER,
                    silence_count INTEGER DEFAULT 0,
                    talk_over_count INTEGER DEFAULT 0,
                    talk_over_percentage INTEGER DEFAULT 0,
                    speaker_talk_times TEXT,
                    sentiment_score INTEGER,
                    sentiment_label VARCHAR(20),
                    emotion_scores TEXT,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (transcription_id) REFERENCES winaudit.transcription(transcription_id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_call_metrics_transcription_id ON winaudit.call_metrics(transcription_id);
                CREATE INDEX IF NOT EXISTS idx_call_metrics_sentiment_label ON winaudit.call_metrics(sentiment_label);
            """))
            session.commit()

        if 'transcription_events' not in tables_in_schema:
            session.execute(text("""
                CREATE TABLE IF NOT EXISTS winaudit.transcription_events (
                    transcription_id INTEGER PRIMARY KEY,
                    classification_status INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY (transcription_id) REFERENCES winaudit.transcription(transcription_id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_transcription_events_status ON winaudit.transcription_events(classification_status);
            """))
            session.commit()

        if 'classification' not in tables_in_schema:
            session.execute(text("""
                CREATE TABLE IF NOT EXISTS winaudit.classification (
                    classification_id INTEGER PRIMARY KEY,
                    classification_description VARCHAR(200) NOT NULL,
                    classification_score INTEGER NOT NULL DEFAULT 0
                );
            """))
            default_classifications = [
                (1, 'Greetings Present', 0),
                (2, 'Disclaimer Present', 0),
                (3, 'Closing Present', 0),
                (4, 'Script Adherence', 0),
                (5, 'Permission Hold Transfer', 0),
                (6, 'Agent Empathy', 0),
                (7, 'Agent Clarity', 0),
                (8, 'Agent Professionalism', 0),
                (9, 'Personal Info Present', 0),
            ]
            for class_id, description, score in default_classifications:
                result = session.execute(
                    text("SELECT COUNT(*) FROM winaudit.classification WHERE classification_id = :id"),
                    {"id": class_id}
                ).scalar()
                if result == 0:
                    session.execute(
                        text("""
                            INSERT INTO winaudit.classification (classification_id, classification_description, classification_score)
                            VALUES (:id, :desc, :score)
                        """),
                        {"id": class_id, "desc": description, "score": score}
                    )
            extended_classifications_new = [
                (10, 'Politeness', 0), (11, 'Abuse Detected', 0), (12, 'De-escalation Attempted', 0),
                (13, 'Forbidden Phrase Used', 0), (14, 'Regulatory Script Present', 0), (15, 'Contractual Obligation Met', 0),
                (16, 'Identity Verification', 0), (17, 'Escalation Protocol Followed', 0), (18, 'Documentation Noted', 0),
                (19, 'Mis-selling Detected', 0), (20, 'Over-promising', 0), (21, 'Offer Deviation', 0), (22, 'Pricing Consistency', 0),
            ]
            for class_id, description, score in extended_classifications_new:
                result = session.execute(
                    text("SELECT COUNT(*) FROM winaudit.classification WHERE classification_id = :id"),
                    {"id": class_id}
                ).scalar()
                if result == 0:
                    session.execute(
                        text("""
                            INSERT INTO winaudit.classification (classification_id, classification_description, classification_score)
                            VALUES (:id, :desc, :score)
                        """),
                        {"id": class_id, "desc": description, "score": score}
                    )
            session.commit()

        # Ensure extended evaluation-domain classifications exist (IDs 10–22) for new and existing tenant DBs
        if 'classification' in tables_in_schema:
            extended_classifications = [
                (10, 'Politeness', 0),
                (11, 'Abuse Detected', 0),
                (12, 'De-escalation Attempted', 0),
                (13, 'Forbidden Phrase Used', 0),
                (14, 'Regulatory Script Present', 0),
                (15, 'Contractual Obligation Met', 0),
                (16, 'Identity Verification', 0),
                (17, 'Escalation Protocol Followed', 0),
                (18, 'Documentation Noted', 0),
                (19, 'Mis-selling Detected', 0),
                (20, 'Over-promising', 0),
                (21, 'Offer Deviation', 0),
                (22, 'Pricing Consistency', 0),
            ]
            for class_id, description, score in extended_classifications:
                result = session.execute(
                    text("SELECT COUNT(*) FROM winaudit.classification WHERE classification_id = :id"),
                    {"id": class_id}
                ).scalar()
                if result == 0:
                    session.execute(
                        text("""
                            INSERT INTO winaudit.classification (classification_id, classification_description, classification_score)
                            VALUES (:id, :desc, :score)
                        """),
                        {"id": class_id, "desc": description, "score": score}
                    )
            session.commit()

        if 'classification_flags' not in tables_in_schema:
            session.execute(text("""
                CREATE TABLE IF NOT EXISTS winaudit.classification_flags (
                    transcription_id INTEGER NOT NULL,
                    classification_id INTEGER NOT NULL,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    created_by VARCHAR(200) NOT NULL,
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (transcription_id, classification_id),
                    FOREIGN KEY (transcription_id) REFERENCES winaudit.transcription(transcription_id) ON DELETE CASCADE,
                    FOREIGN KEY (classification_id) REFERENCES winaudit.classification(classification_id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_classification_flags_transcription_id ON winaudit.classification_flags(transcription_id);
                CREATE INDEX IF NOT EXISTS idx_classification_flags_classification_id ON winaudit.classification_flags(classification_id);
            """))
            session.commit()

        if 'call_audit' not in tables_in_schema:
            session.execute(text("""

                CREATE TABLE IF NOT EXISTS winaudit.call_audit (
                    id SERIAL PRIMARY KEY,
                    transcription_id INTEGER NULL REFERENCES winaudit.transcription(transcription_id) ON DELETE SET NULL,
                    audit_date TIMESTAMP NULL,
                    call_date TIMESTAMP NULL,
                    call_id VARCHAR(100) NULL,
                    mobile_number VARCHAR(20) NULL,
                    agent_id VARCHAR(50) NULL,
                    agent_name VARCHAR(100) NULL,
                    xlite_no VARCHAR(50) NULL,
                    process_name VARCHAR(100) NULL,
                    auditor_name VARCHAR(100) NULL,
                    auditor_comments TEXT NULL,
                    appropriate_greeting BOOLEAN NULL,
                    is_voice_quality_fine BOOLEAN NULL,
                    provide_customer_relevant_info BOOLEAN NULL,
                    polite_on_call BOOLEAN NULL,
                    active_listening BOOLEAN NULL,
                    explained_hold_time_dead_air BOOLEAN NULL,
                    asked_caller_satisfaction BOOLEAN NULL,
                    proper_call_closure BOOLEAN NULL,
                    aht_seconds INTEGER NULL,
                    aht_score INTEGER NULL,
                    score_without_fatal INTEGER NULL,
                    final_score_with_fatal INTEGER NULL,
                    result VARCHAR(50) NULL,
                    feedback TEXT NULL,
                    request_ip VARCHAR(64) NULL,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    created_by VARCHAR(100) NULL
                );
            """))
            session.commit()

        call_audit_columns = {column["name"] for column in inspector.get_columns('call_audit', schema='winaudit')}
        if 'request_ip' not in call_audit_columns:
            session.execute(text("""
                ALTER TABLE winaudit.call_audit
                ADD COLUMN request_ip VARCHAR(64)
            """))
            session.commit()

        tables_in_schema = inspector.get_table_names(schema='winaudit')

        if 'log_events' not in tables_in_schema:
            session.execute(text("""
                CREATE TABLE IF NOT EXISTS winaudit.log_events (
                    event_id SERIAL PRIMARY KEY,
                    event_type VARCHAR(50) NOT NULL,
                    event_source VARCHAR(100) NOT NULL,
                    event_description TEXT NOT NULL,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    created_by VARCHAR(100),
                    request_ip VARCHAR(64)
                );
                CREATE INDEX IF NOT EXISTS idx_log_events_type ON winaudit.log_events(event_type);
                CREATE INDEX IF NOT EXISTS idx_log_events_created_at ON winaudit.log_events(created_at);
            """))
            session.commit()

        log_event_columns = {column["name"] for column in inspector.get_columns('log_events', schema='winaudit')}
        if 'request_ip' not in log_event_columns:
            session.execute(text("""
                ALTER TABLE winaudit.log_events
                ADD COLUMN request_ip VARCHAR(64)
            """))
            session.commit()

        # Keyword detection rules (used by ClassificationService KeywordEngine)
        tables_in_schema = inspector.get_table_names(schema='winaudit')
        if 'keyword_rules' not in tables_in_schema:
            session.execute(text("""
                CREATE TABLE IF NOT EXISTS winaudit.keyword_rules (
                    rule_id SERIAL PRIMARY KEY,
                    category VARCHAR(50) NOT NULL,
                    keyword VARCHAR(200) NOT NULL,
                    severity INTEGER NOT NULL DEFAULT 1,
                    action VARCHAR(50),
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    created_by VARCHAR(100)
                );
                CREATE INDEX IF NOT EXISTS idx_keyword_rules_active ON winaudit.keyword_rules(is_active);
                CREATE INDEX IF NOT EXISTS idx_keyword_rules_category ON winaudit.keyword_rules(category);
            """))
            session.commit()

        # Anomaly logs (used by ClassificationService KeywordEngine)
        tables_in_schema = inspector.get_table_names(schema='winaudit')
        if 'anomaly_log' not in tables_in_schema:
            session.execute(text("""
                CREATE TABLE IF NOT EXISTS winaudit.anomaly_log (
                    anomaly_id SERIAL PRIMARY KEY,
                    transcription_id INTEGER NOT NULL REFERENCES winaudit.transcription(transcription_id) ON DELETE CASCADE,
                    anomaly_type VARCHAR(50) NOT NULL,
                    anomaly_details TEXT,
                    severity_score INTEGER NOT NULL DEFAULT 0,
                    resolved INTEGER NOT NULL DEFAULT 0,
                    resolved_by VARCHAR(100),
                    resolved_at TIMESTAMP NULL,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS idx_anomaly_log_transcription_id ON winaudit.anomaly_log(transcription_id);
                CREATE INDEX IF NOT EXISTS idx_anomaly_log_resolved ON winaudit.anomaly_log(resolved);
            """))
            session.commit()

        # Call notes (coaching / supervisor review)
        tables_in_schema = inspector.get_table_names(schema='winaudit')
        if 'call_notes' not in tables_in_schema:
            session.execute(text("""
                CREATE TABLE IF NOT EXISTS winaudit.call_notes (
                    note_id SERIAL PRIMARY KEY,
                    transcription_id INTEGER NOT NULL REFERENCES winaudit.transcription(transcription_id) ON DELETE CASCADE,
                    user_id INTEGER NULL,
                    note_text TEXT NOT NULL,
                    timestamp_sec INTEGER NULL,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS idx_call_notes_transcription_id ON winaudit.call_notes(transcription_id);
                CREATE INDEX IF NOT EXISTS idx_call_notes_created_at ON winaudit.call_notes(created_at);
            """))
            session.commit()

        # Call tags (bulk tagging, filtering, exports)
        tables_in_schema = inspector.get_table_names(schema='winaudit')
        if 'call_tags' not in tables_in_schema:
            session.execute(text("""
                CREATE TABLE IF NOT EXISTS winaudit.call_tags (
                    transcription_id INTEGER NOT NULL REFERENCES winaudit.transcription(transcription_id) ON DELETE CASCADE,
                    tag VARCHAR(50) NOT NULL,
                    created_by VARCHAR(100),
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (transcription_id, tag)
                );
                CREATE INDEX IF NOT EXISTS idx_call_tags_tag ON winaudit.call_tags(tag);
                CREATE INDEX IF NOT EXISTS idx_call_tags_transcription_id ON winaudit.call_tags(transcription_id);
            """))
            session.commit()



def init_database(target_engine=None, include_users: bool = True):
    """Initialize schema and tables for the provided engine."""
    try:
        _ensure_schema_and_tables(target_engine or default_engine, include_users=include_users)
        logger.info("[OK] Database initialization complete")
        return True
    except Exception as e:
        logger.error(f"[ERROR] Database initialization failed: {str(e)}", exc_info=True)
        return False


def init_tenant_database(tenant_db_url: str):
    """Initialize schema and business tables in a tenant database."""
    tenant_engine = create_engine(tenant_db_url, echo=False, future=True)
    return init_database(target_engine=tenant_engine, include_users=False)


if __name__ == "__main__":
    print("Initializing database...")
    if init_database():
        print("[OK] Database initialization successful!")
    else:
        print("[ERROR] Database initialization failed!")
        exit(1)





















































































































































































































































































































































































































































































































