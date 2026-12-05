import asyncio
import os
import asyncpg
from dotenv import load_dotenv

load_dotenv()

_pool = None
_schema_ready = False
_schema_lock = asyncio.Lock()

async def get_pool():
    global _pool
    if _pool is None:
        _pool = await asyncpg.create_pool(os.getenv("DATABASE_URL"))
    return _pool

async def init_db():
    """Creates the feedback, calls, and call_turns tables if they don't exist yet"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute('''
            CREATE TABLE IF NOT EXISTS feedback (
                id SERIAL PRIMARY KEY,
                stream_sid TEXT UNIQUE,
                name_tamil TEXT,
                name_english TEXT,
                hours_taught DOUBLE PRECISION,
                students_count INTEGER,
                impact_story TEXT,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        await conn.execute('''
            ALTER TABLE feedback ADD COLUMN IF NOT EXISTS published_slug TEXT UNIQUE
        ''')
        await conn.execute('''
            ALTER TABLE feedback ADD COLUMN IF NOT EXISTS published_at TIMESTAMP
        ''')
        await conn.execute('''
            CREATE TABLE IF NOT EXISTS calls (
                id SERIAL PRIMARY KEY,
                stream_sid TEXT UNIQUE NOT NULL,
                status TEXT NOT NULL DEFAULT 'in_progress',
                started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                ended_at TIMESTAMP
            )
        ''')
        await conn.execute('''
            ALTER TABLE calls
                ADD COLUMN IF NOT EXISTS staff_note TEXT,
                ADD COLUMN IF NOT EXISTS urgent BOOLEAN NOT NULL DEFAULT FALSE,
                ADD COLUMN IF NOT EXISTS needs_review BOOLEAN NOT NULL DEFAULT FALSE
        ''')
        await conn.execute('''
            ALTER TABLE feedback
                ADD COLUMN IF NOT EXISTS classes INTEGER,
                ADD COLUMN IF NOT EXISTS minutes_per_class INTEGER,
                ADD COLUMN IF NOT EXISTS taught TEXT
        ''')
        await conn.execute('''
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT 1 FROM pg_attribute
                    WHERE attrelid = 'feedback'::regclass
                      AND attname = 'hours_taught'
                      AND atttypid = 'integer'::regtype
                ) THEN
                    ALTER TABLE feedback ALTER COLUMN hours_taught TYPE DOUBLE PRECISION;
                END IF;
            END $$;
        ''')
        await conn.execute('''
            CREATE TABLE IF NOT EXISTS call_turns (
                id SERIAL PRIMARY KEY,
                stream_sid TEXT NOT NULL REFERENCES calls(stream_sid),
                turn_index INTEGER NOT NULL,
                field TEXT NOT NULL,
                question_text TEXT NOT NULL,
                raw_transcript TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
    print("[DATABASE] Postgres tables initialized successfully.")

async def create_call(stream_sid):
    """Registers a call the moment it starts, so abandoned calls are still logged"""
    global _schema_ready
    if not _schema_ready:
        async with _schema_lock:
            if not _schema_ready:
                await init_db()
                _schema_ready = True
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO calls (stream_sid, status) VALUES ($1, 'in_progress') ON CONFLICT (stream_sid) DO NOTHING",
            stream_sid,
        )

async def add_staff_note(stream_sid, note, *, urgent, needs_review=False):
    """Append a name-free staff summary and retain any earlier urgent or review flag."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE calls SET staff_note = concat_ws(E'\\n', staff_note, $2::text), "
            "urgent = urgent OR $3, needs_review = needs_review OR $4 WHERE stream_sid = $1",
            stream_sid, note, urgent, needs_review,
        )


async def finish_call(stream_sid, status):
    """Marks a call's final outcome when the connection ends"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE calls SET status = $1, ended_at = CURRENT_TIMESTAMP WHERE stream_sid = $2",
            status, stream_sid,
        )

async def save_call_turns(stream_sid, turns):
    """Store a call's transcript as question and answer turns."""
    if not turns:
        return
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.executemany(
            "INSERT INTO call_turns (stream_sid, turn_index, field, question_text, raw_transcript) "
            "VALUES ($1, $2, $3, $4, $5)",
            [(stream_sid, t["turn_index"], t["field"], t["question_text"], t["raw_transcript"]) for t in turns],
        )

async def save_teacher_data(stream_sid, data_dict):
    """Upsert the extracted weekly survey values in one statement."""
    if not data_dict:
        return
    fields = list(data_dict)
    parameters = ", ".join(f"${i + 2}" for i in range(len(fields)))
    updates = ", ".join(f"{field} = EXCLUDED.{field}" for field in fields)
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            f"INSERT INTO feedback (stream_sid, {', '.join(fields)}) VALUES ($1, {parameters}) "
            f"ON CONFLICT (stream_sid) DO UPDATE SET {updates}",
            stream_sid, *data_dict.values(),
        )
