"""The extension's HTTP surface, on Kit's own microservice server.

`omni.services.core` ships a FastAPI app on Kit's event loop. Handlers run on the
main thread between frames, so they can touch the renderer directly, with docs at
/docs. Everything is a coroutine for that reason: a handler that blocked would
stall the loop that renders the frames it waits for.

Optional. Without the services exts, register() raises ImportError and the
extension carries on with its actions and its window.
"""

import os

import carb

from . import params

_ROUTER = None
_PREFIX = "/topview"


def register(extension):
    """Hang the routes off Kit's server. Idempotent."""
    global _ROUTER
    if _ROUTER is not None:
        return

    from omni.services.core import main, routers
    from pydantic import BaseModel, Field

    router = routers.ServiceAPIRouter(tags=["top view"])

    class CaptureRequest(BaseModel):
        # Every field optional. What is left out keeps the configured default
        # rather than being overwritten with a zero.

        # No output path. A caller who can reach this endpoint would otherwise
        # pick where the process writes, so the destination stays a host setting
        # (still/dir) and only the filename is chosen here.
        name: str = Field(default="", description="Filename stem for the PNG.")
        target: str = Field(default="", description="Prim to frame.")
        cut_z: float = Field(default=0.0, description="Camera height, world z.")
        pixels_per_metre: float = 0.0
        width: int = 0
        height: int = 0
        warmup_frames: int = 0
        film_iso: float = 0.0
        profile: str = Field(default="", description="RTX preset for the shot.")

    class CaptureResponse(BaseModel):
        success: bool
        message: str
        path: str = ""
        # Together these place the image in the world.
        extent: list[float] = []
        metres_per_pixel: float = 0.0

    @router.post("/capture", summary="Write a top-down capture of the floor")
    async def capture(request: CaptureRequest) -> CaptureResponse:
        overrides = {k: v for k, v in request.model_dump().items() if v}
        # The filename is the caller's, the directory is the host's.
        stem = params.safe_name(overrides.pop("name", "") or "topview")
        overrides["output"] = os.path.join(
            params._setting("still/dir", "/tmp/topview"), f"{stem}.png"
        )
        ok, message, info = await extension.capture_still_async(**overrides)
        return CaptureResponse(
            success=ok,
            message=message,
            path=info.get("path", ""),
            extent=info.get("extent", []),
            metres_per_pixel=info.get("metres_per_pixel", 0.0),
        )

    class StreamState(BaseModel):
        name: str = "topview"
        armed: bool
        # Armed means the topic exists. Rendering means a subscriber turned up
        # and the camera is allocated, which no caller decides.
        rendering: bool
        topic: str = ""
        width: int = 0
        height: int = 0
        subscribers: int = 0
        published: int = 0
        dropped: int = 0

    def _state_of(stream) -> StreamState:
        if stream is None:
            return StreamState(armed=False, rendering=False)
        return StreamState(
            name=stream.config.name,
            armed=stream.armed,
            rendering=stream.running,
            topic=stream.config.resolved_topic,
            width=stream.width,
            height=stream.height,
            subscribers=stream.subscriber_count(),
            published=stream.frames_published,
            dropped=stream.frames_dropped,
        )

    @router.get("/stream", summary="The first camera, for callers that know of one")
    async def stream_state() -> StreamState:
        return _state_of(extension.stream)

    @router.get("/cameras", summary="Every camera and what it is doing")
    async def cameras() -> list[StreamState]:
        return [_state_of(c) for c in extension.cameras().values()]

    class CameraRequest(BaseModel):
        name: str = Field(description="Its prim and its topic both follow this.")
        target: str = Field(default="", description="Prim to frame.")
        cut_z: float = Field(default=0.0, description="Height to look down from.")
        width: int = 0

    @router.post("/cameras", summary="Add a camera")
    async def add_camera(request: CameraRequest) -> StreamState:
        overrides = {k: v for k, v in request.model_dump().items() if v and k != "name"}
        return _state_of(extension.add_camera(request.name, **overrides))

    @router.delete("/cameras/{name}", summary="Remove a camera")
    async def remove_camera(name: str) -> StreamState:
        extension.remove_camera(name)
        return _state_of(None)

    @router.post("/cameras/{name}/arm", summary="Advertise one camera's feed")
    async def arm(name: str) -> StreamState:
        return _state_of(extension.start_stream(name=name))

    @router.post("/cameras/{name}/disarm", summary="Withdraw one camera's feed")
    async def disarm(name: str) -> StreamState:
        extension.stop_stream(name)
        return _state_of(extension.camera(name))

    class ProfileRequest(BaseModel):
        profile: str = Field(description="full, balanced, fast or fastest.")

    class ProfileResponse(BaseModel):
        success: bool
        message: str
        active: str

    @router.get("/profile", summary="The active RTX preset")
    async def profile() -> ProfileResponse:
        return ProfileResponse(
            success=True, message="", active=extension.render_profile()
        )

    @router.post("/profile", summary="Switch the RTX preset")
    async def set_profile(request: ProfileRequest) -> ProfileResponse:
        ok, message = extension.set_render_profile(request.profile)
        return ProfileResponse(
            success=ok, message=message, active=extension.render_profile()
        )

    class BoundsResponse(BaseModel):
        success: bool
        description: str

    @router.get("/bounds", summary="World bounds of the framed prim")
    async def bounds(target: str = "") -> BoundsResponse:
        return BoundsResponse(
            success=True, description=extension.describe_bounds(target or None)
        )

    main.register_router(router, prefix=_PREFIX)
    _ROUTER = router
    print(f"[topview] http surface on {_PREFIX}", flush=True)


def register_when_available(extension, on_registered=None):
    """Register now, or as soon as Kit's services extensions turn up.

    The livestream pulls them in seconds after this one, so a single attempt at
    startup loses the race and leaves no HTTP surface for the session. Retries on
    the update stream and unsubscribes once it lands.

    Returns the subscription to hold, or None if it registered immediately.
    """
    import omni.kit.app

    try:
        register(extension)
        return None
    except ImportError:
        pass

    state = {"sub": None}

    def _retry(_event):
        try:
            register(extension)
        except ImportError:
            return
        except Exception as e:
            carb.log_warn(f"http surface failed to register: {e}")
        state["sub"] = None
        if on_registered is not None:
            on_registered()

    state["sub"] = (
        omni.kit.app.get_app()
        .get_update_event_stream()
        .create_subscription_to_pop(_retry, name="services registration")
    )
    return state["sub"]


def deregister():
    global _ROUTER
    if _ROUTER is None:
        return
    try:
        from omni.services.core import main

        main.deregister_router(_ROUTER, prefix=_PREFIX)
    except Exception as e:
        carb.log_warn(f"topview: router deregistration failed: {e}")
    _ROUTER = None
