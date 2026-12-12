import re
from pathlib import Path
from config import OUTPUT_DIR

LINK_ONLY = re.compile(r"^\s*(?:https?://)?(?:t\.me|telegram\.me)/\S+\s*$", re.I)
TELEGRAM_LINK = re.compile(r"https?://(?:t\.me|telegram\.me)/\S+", re.I)

def clean_explanation(text):
    text = (text or "").strip()
    if not text or LINK_ONLY.match(text):
        return ""
    return TELEGRAM_LINK.sub("", text).strip()

def safe_filename(title):
    name = re.sub(r"[^\w.-]+", "_", title, flags=re.UNICODE).strip("._")
    return (name[:90] or "Telegram_Quiz") + ".txt"

def write_txt(title, quiz_id, rows):
    Path(OUTPUT_DIR).mkdir(parents=True, exist_ok=True)
    filename = safe_filename(title)
    path = Path(OUTPUT_DIR) / filename
    with path.open("w", encoding="utf-8") as f:
        f.write(f"TITLE: {title}\\n\\n")
        for number, body, options, answer, explanation in rows:
            f.write(f"Q{number}. {body}\\n")
            for opt in options:
                f.write(opt.rstrip() + "\\n")
            f.write(f"ANSWER: {(answer or '').lower()}\\n")
            f.write(f"EXP: {clean_explanation(explanation)}\\n\\n")
    return str(path)
