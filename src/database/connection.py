import os
from contextlib import contextmanager
from sqlalchemy import create_engine, text, inspect, event
from sqlalchemy.orm import sessionmaker, scoped_session
from src.config import DATABASE_URL, SQLITE_FALLBACK_URL, DB_BACKEND
from src.database.models import Base


def _attach_sqlite_concurrency_pragmas(target_engine):
    """Configures WAL journal mode and 30s busy timeout on every SQLite connection."""
    @event.listens_for(target_engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, connection_record):
        try:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA busy_timeout=30000;")
            cursor.close()
        except Exception:
            pass


def _create_sqlite_engine(sqlite_url: str):
    sqlite_engine = create_engine(
        sqlite_url,
        connect_args={"check_same_thread": False, "timeout": 30},
        echo=False,
    )
    _attach_sqlite_concurrency_pragmas(sqlite_engine)
    return sqlite_engine


def create_configured_engine(url: str):
    """Creates an engine with appropriate pooling settings for Postgres or SQLite."""
    backend_override = (os.getenv("DB_BACKEND", DB_BACKEND) or "").strip().lower()
    if backend_override == "sqlite":
        target_sqlite = url if url.startswith("sqlite") else SQLITE_FALLBACK_URL
        print(f"[DB INFO] DB_BACKEND=sqlite; using SQLite directly: {target_sqlite}")
        return _create_sqlite_engine(target_sqlite)

    if url.startswith("postgresql"):
        try:
            pg_engine = create_engine(
                url,
                pool_size=10,
                max_overflow=20,
                pool_pre_ping=True,
                echo=False
            )
            # Test connection
            with pg_engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            print(f"[DB] Connected successfully to PostgreSQL: {url.split('@')[-1] if '@' in url else 'localhost'}")
            return pg_engine
        except Exception as e:
            print(f"[DB WARNING] PostgreSQL connection to '{url}' failed: {e}")
            print(f"[DB INFO] Falling back to SQLite for local development/testing: {SQLITE_FALLBACK_URL}")
            return _create_sqlite_engine(SQLITE_FALLBACK_URL)
    else:
        if "sqlite" in url:
            return _create_sqlite_engine(url)
        return create_engine(url, echo=False)

engine = create_configured_engine(DATABASE_URL)
SessionLocal = scoped_session(sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine))

def _ensure_schema_columns(target_engine):
    """Safely adds newly introduced columns to existing tables if missing."""
    migrations = {
        "workspaces": {
            "custom_positive_words": "TEXT",
            "custom_negative_words": "TEXT"
        },
        "monitored_objects": {
            "stream_type": "VARCHAR(30) DEFAULT 'account'",
            "content_value": "VARCHAR(300)",
            "include_keywords": "TEXT",
            "exclude_keywords": "TEXT",
            "note": "TEXT"
        },
        "posts": {
            "author_username": "VARCHAR(150)",
            "source_stream_type": "VARCHAR(30) DEFAULT 'account'",
            "post_type": "VARCHAR(30) DEFAULT 'post'",
            "post_url": "VARCHAR(500)",
            "thumbnail_url": "VARCHAR(600)",
            "audio_info": "VARCHAR(250)",
            "duration_sec": "INTEGER",
            "hashtags": "TEXT",
            "mentions": "TEXT",
            "views_count": "INTEGER DEFAULT 0",
            "shares_count": "INTEGER DEFAULT 0",
            "saves_count": "INTEGER DEFAULT 0",
            "sold_count": "INTEGER",
            "rating_score": "FLOAT",
            "last_scraped_at": "DATETIME"
        },
        "comments": {
            "comment_url": "VARCHAR(500)",
            "is_brand_reply": "BOOLEAN DEFAULT 0"
        },
        "comment_analyses": {
            "sentiment": "VARCHAR(20) DEFAULT 'neutral'",
            "predicted_sentiment": "VARCHAR(20)",
            "topic": "VARCHAR(60)",
            "is_manual_sentiment": "BOOLEAN DEFAULT 0"
        }
    }
    inspector = inspect(target_engine)
    existing_tables = set(inspector.get_table_names())
    with target_engine.begin() as conn:
        for table_name, cols in migrations.items():
            if table_name not in existing_tables:
                continue
            existing_cols = {c["name"] for c in inspector.get_columns(table_name)}
            for col_name, col_def in cols.items():
                if col_name not in existing_cols:
                    conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def}"))


def init_db(custom_engine=None, drop_all=False):
    """Initializes all database tables defined in models. If drop_all=True, resets existing tables."""
    target_engine = custom_engine or engine
    if drop_all:
        Base.metadata.drop_all(bind=target_engine)
    Base.metadata.create_all(bind=target_engine)
    _ensure_schema_columns(target_engine)
    print("[DB] Multi-workspace tables initialized successfully.")

@contextmanager
def get_db():
    """Provides a transactional scope around a series of operations."""
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
