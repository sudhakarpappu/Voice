import os
import asyncpg
from dotenv import load_dotenv

load_dotenv()

_pool = None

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
                hours_taught INTEGER,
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
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO calls (stream_sid, status) VALUES ($1, 'in_progress') ON CONFLICT (stream_sid) DO NOTHING",
            stream_sid,
        )

async def add_call_turn(stream_sid, turn_index, field, question_text, raw_transcript):
    """Records one asked-question/answered-transcript pair for the internal log"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO call_turns (stream_sid, turn_index, field, question_text, raw_transcript) "
            "VALUES ($1, $2, $3, $4, $5)",
            stream_sid, turn_index, field, question_text, raw_transcript,
        )

async def finish_call(stream_sid, status):
    """Marks a call's final outcome when the connection ends"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE calls SET status = $1, ended_at = CURRENT_TIMESTAMP WHERE stream_sid = $2",
            status, stream_sid,
        )

async def save_teacher_data(stream_sid, data_dict):
    """Saves or updates teacher phone logs cleanly"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        # Insert placeholder if stream_sid is new, else ignore
        await conn.execute(
            "INSERT INTO feedback (stream_sid) VALUES ($1) ON CONFLICT (stream_sid) DO NOTHING",
            stream_sid,
        )

        if not data_dict:
            return

        # Dynamically build update string based on what fields were captured
        fields = list(data_dict.keys())
        values = list(data_dict.values())
        set_clause = ", ".join(f"{field} = ${i + 1}" for i, field in enumerate(fields))
        query = f"UPDATE feedback SET {set_clause} WHERE stream_sid = ${len(fields) + 1}"

        await conn.execute(query, *values, stream_sid)
        print(f"[DATABASE] Saved transaction data for session {stream_sid}")
