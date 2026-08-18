"""Waiting for frames.

Long operations are written as coroutines that await a frame. `blocking()` adapts
them for callers that cannot await, and is the only place `app.update()` is called.
"""

import omni.kit.app


async def pump(count):
    app = omni.kit.app.get_app()
    for _ in range(max(0, int(count))):
        await app.next_update_async()


def blocking(coroutine):
    """Run a coroutine to completion by pumping frames.

    Only legal from a top-level synchronous context. From inside an update
    callback this re-enters the update and the renderer does not survive it.
    """
    import omni.kit.async_engine

    task = omni.kit.async_engine.run_coroutine(coroutine)
    app = omni.kit.app.get_app()
    while not task.done():
        app.update()
    return task.result()
