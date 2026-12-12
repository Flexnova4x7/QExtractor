from datetime import timedelta
import asyncio
from config import WORKFLOW_MAX_MINUTES, WARNING_MINUTES

async def shutdown_warning_loop(bot, admin_id, started_at):
    # Planned warning only. GitHub can terminate a runner unexpectedly.
    warn_after = max(0, WORKFLOW_MAX_MINUTES - WARNING_MINUTES) * 60
    await asyncio.sleep(warn_after)
    try:
        msg = await bot.send_message(
            chat_id=admin_id,
            text="⚠️ WORKFLOW SHUTDOWN WARNING\nThe scheduled GitHub Actions session is approaching its planned end. Finish the current quiz and save its TXT file."
        )
        await asyncio.sleep(max(0, WARNING_MINUTES * 60 - 10))
        try:
            await msg.delete()
        except Exception:
            pass
    except Exception:
        pass
