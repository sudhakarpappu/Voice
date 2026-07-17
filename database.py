import sqlite3

DB_NAME = "teachers_feedback.db"

def init_db():
    """Creates the feedback table if it doesn't exist yet"""
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            stream_sid TEXT UNIQUE,
            name_tamil TEXT,
            name_english TEXT,
            hours_taught INTEGER,
            students_count INTEGER,
            impact_story TEXT,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.commit()
    conn.close()
    print("[DATABASE] SQLite table initialized successfully.")

def save_teacher_data(stream_sid, data_dict):
    """Saves or updates teacher phone logs cleanly"""
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    
    # Insert placeholder if stream_sid is new, else ignore
    cursor.execute("INSERT OR IGNORE INTO feedback (stream_sid) VALUES (?)", (stream_sid,))
    
    # Dynamically build update string based on what fields were captured
    fields = []
    values = []
    for key, val in data_dict.items():
        fields.append(f"{key} = ?")
        values.append(val)
    
    if fields:
        values.append(stream_sid)
        query = f"UPDATE feedback SET {', '.join(fields)} WHERE stream_sid = ?"
        cursor.execute(query, values)
        conn.commit()
        print(f"[DATABASE] Saved transaction data for session {stream_sid}")
        
    conn.close()