"""优先使用 uvloop，避免受限环境的 asyncio socketpair 唤醒挂起。"""

import asyncio

try:
    import uvloop
except ImportError:
    pass
else:
    asyncio.set_event_loop_policy(uvloop.EventLoopPolicy())
