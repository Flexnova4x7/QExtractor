import asyncio, time
from config import MIN_ACTION_DELAY

class SafePacer:
    """Never performs provider actions faster than the configured minimum."""
    def __init__(self):
        self.last_action = 0.0
        self.actions = 0

    async def wait(self, extra=0.0):
        elapsed = time.monotonic() - self.last_action
        delay = max(0.0, MIN_ACTION_DELAY - elapsed) + max(0.0, extra)
        if delay:
            await asyncio.sleep(delay)

    async def mark(self):
        self.last_action = time.monotonic()
        self.actions += 1
        # Small adaptive slowdown after each 20 provider actions.
        if self.actions % 20 == 0:
            await asyncio.sleep(3)

async def floodwait_sleep(seconds):
    # Telethon's FloodWaitError.seconds is the server-specified wait.
    await asyncio.sleep(max(1, int(seconds)))
