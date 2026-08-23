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
    """Creates the feedback table if it doesn't exist yet"""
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
    print("[DATABASE] Postgres table initialized successfully.")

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
