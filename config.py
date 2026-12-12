import os

def required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing GitHub Secret: {name}")
    return value

BOT_TOKEN = required("BOT_TOKEN")
API_ID = int(required("API_ID"))
API_HASH = required("API_HASH")
SESSION_STRING = required("SESSION_STRING")
ADMIN_ID = int(required("ADMIN_ID"))

# Provider usernames can be overridden in GitHub workflow env if needed.
QUIZBOT_USERNAME = os.getenv("QUIZBOT_USERNAME", "QuizBot").lstrip("@")
ADVANCE_USERNAME = os.getenv("ADVANCE_USERNAME", "advance_quiz_bot").lstrip("@")

MIN_ACTION_DELAY = max(2.0, float(os.getenv("MIN_ACTION_DELAY", "2")))
POLL_CHECK_INTERVAL = max(1.0, float(os.getenv("POLL_CHECK_INTERVAL", "2")))
QUESTION_TIMEOUT = int(os.getenv("QUESTION_TIMEOUT", "90"))
WORKFLOW_MAX_MINUTES = int(os.getenv("WORKFLOW_MAX_MINUTES", "345"))
WARNING_MINUTES = int(os.getenv("WARNING_MINUTES", "30"))
STATE_FILE = os.getenv("STATE_FILE", "himquiz_state.sqlite3")
OUTPUT_DIR = os.getenv("OUTPUT_DIR", "output")
