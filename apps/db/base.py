from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, scoped_session, sessionmaker
import os

load_dotenv()

# Use env variable or config loader here
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:123456@localhost:5432/postgres")

# Create engine
engine = create_engine(DATABASE_URL, echo=False, future=True)

# Thread-local sessions (safe for multithreading)
SessionLocal = scoped_session(sessionmaker(bind=engine, autoflush=False, autocommit=False))

# Declarative base for models
Base = declarative_base()

