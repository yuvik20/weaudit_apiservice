#!/usr/bin/env python3
"""
Script to create call_metrics table after transcription table exists
Run this after TranscriptionService has created the transcription table
"""

from dotenv import load_dotenv
import os
from apps.db.base import engine
from sqlalchemy.orm import Session
from sqlalchemy import text, inspect
import logging

load_dotenv()
logger = logging.getLogger(__name__)

def create_call_metrics_table():
    """Create call_metrics table if transcription table exists"""
    try:
        with Session(engine) as session:
            # Check if transcription table exists
            inspector = inspect(engine)
            tables_in_schema = inspector.get_table_names(schema='winaudit')
            
            if 'transcription' not in tables_in_schema:
                print("[ERROR] Transcription table does not exist!")
                print("Please start TranscriptionService first to create the transcription table.")
                return False
            
            if 'call_metrics' in tables_in_schema:
                print("[OK] Call_metrics table already exists")
                return True
            
            print("Creating call_metrics table...")
            create_call_metrics_table = text("""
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
            """)
            session.execute(create_call_metrics_table)
            session.commit()
            print("[OK] Call_metrics table created successfully!")
            return True
            
    except Exception as e:
        print(f"[ERROR] Failed to create call_metrics table: {str(e)}")
        return False

if __name__ == "__main__":
    print("=" * 60)
    print("Creating call_metrics table...")
    print("=" * 60)
    if create_call_metrics_table():
        print("\n[OK] Setup complete!")
    else:
        print("\n[ERROR] Setup failed!")
        exit(1)

