from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, scoped_session, sessionmaker
import os

load_dotenv()

CONTROL_DATABASE_URL = os.getenv("CONTROL_DATABASE_URL") or os.getenv("DATABASE_URL", "postgresql://postgres:123456@localhost:5432/postgres")

control_engine = create_engine(CONTROL_DATABASE_URL, echo=False, future=True)
ControlSessionLocal = scoped_session(sessionmaker(bind=control_engine, autoflush=False, autocommit=False))
ControlBase = declarative_base()
