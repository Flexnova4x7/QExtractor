def progress_bar(done, total, width=16):
    if not total or total < 1:
        return "░" * width
    filled = min(width, int(width * done / total))
    return "█" * filled + "░" * (width - filled)

def progress_text(done, total):
    pct = int(done * 100 / total) if total else 0
    return f"📥 Extracting questions\\n{progress_bar(done, total)}  {pct}%\\nQuestion {done}" + (f" / {total}" if total else "")
