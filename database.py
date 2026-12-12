import sqlite3
from pathlib import Path
from config import STATE_FILE

def connect():
    db = sqlite3.connect(STATE_FILE)
    db.execute("""CREATE TABLE IF NOT EXISTS jobs (
        quiz_id TEXT PRIMARY KEY, provider TEXT, title TEXT,
        status TEXT, output_path TEXT, extracted INTEGER DEFAULT 0,
        missing INTEGER DEFAULT 0, updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS questions (
        quiz_id TEXT, question_no INTEGER, body TEXT, options TEXT,
        answer TEXT, explanation TEXT,
        PRIMARY KEY (quiz_id, question_no)
    )""")
    db.commit()
    return db

def begin_job(quiz_id, provider):
    with connect() as db:
        db.execute("""INSERT INTO jobs(quiz_id,provider,status)
          VALUES(?,?,?) ON CONFLICT(quiz_id) DO UPDATE SET
          provider=excluded.provider,status='running',
          updated_at=CURRENT_TIMESTAMP""", (quiz_id, provider, "running"))

def save_question(quiz_id, number, body, options, answer, explanation):
    with connect() as db:
        db.execute("""INSERT OR REPLACE INTO questions
          (quiz_id,question_no,body,options,answer,explanation)
          VALUES(?,?,?,?,?,?)""",
          (quiz_id, number, body, "\n".join(options), answer or "", explanation or ""))

def get_questions(quiz_id):
    with connect() as db:
        return db.execute("""SELECT question_no,body,options,answer,explanation
          FROM questions WHERE quiz_id=? ORDER BY question_no""", (quiz_id,)).fetchall()

def finish_job(quiz_id, status, path=None, missing=0):
    with connect() as db:
        count = db.execute("SELECT COUNT(*) FROM questions WHERE quiz_id=?", (quiz_id,)).fetchone()[0]
        db.execute("""UPDATE jobs SET status=?,output_path=?,extracted=?,missing=?,
          updated_at=CURRENT_TIMESTAMP WHERE quiz_id=?""",
          (status, path, count, missing, quiz_id))

def job_status(quiz_id):
    with connect() as db:
        return db.execute("SELECT status,extracted FROM jobs WHERE quiz_id=?", (quiz_id,)).fetchone()
