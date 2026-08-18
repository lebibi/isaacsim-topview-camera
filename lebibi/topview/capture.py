"""Still capture: render product to ndarray to PNG.

Main thread only, and a coroutine because it has to let Kit render between steps.

It allocates a full-resolution render target. That is one too many if the live
stream holds one, so the caller suspends the stream first.
"""

import gc
import json
import os

import carb
import omni.kit.app
import omni.timeline

from . import frames, framing, params, render_profiles

_TONEMAP = {
    "/rtx/post/tonemap/op": 4,
    "/rtx/post/tonemap/filmIso": None,  # filled from the shot
    "/rtx/post/tonemap/whitepoint": 6500.0,
    "/rtx/post/aa/op": 3,
}

# Grid and axes overlays are drawn into the render target, not composited on top.
_VIEWPORT_GUIDES = (
    "/app/viewport/grid/enabled",
    "/app/viewport/outline/enabled",
    "/app/viewport/show/lights",
    "/app/viewport/show/audio",
    "/app/viewport/show/camera",
)


async def capture_async(shot):
    """Write one capture. Returns (ok, message, info), info placing the image."""
    try:
        return await _capture(shot)
    except Exception as e:
        carb.log_error(f"topview capture failed: {e}")
        return False, str(e), {}


def capture(shot):
    """For callers that cannot await, the Kit action and the main loop."""
    return frames.blocking(capture_async(shot))


async def _capture(shot):
    import numpy as np
    import omni.replicator.core as rep

    settings = carb.settings.get_settings()
    timeline = omni.timeline.get_timeline_interface()

    frame = framing.frame(shot)
    print(f"[topview] {frame}", flush=True)

    was_playing = timeline.is_playing()
    saved = {p: settings.get(p) for p in _VIEWPORT_GUIDES}
    saved.update({p: settings.get(p) for p in _TONEMAP})
    prev_profile = _active_profile()

    render_product = annotator = None
    try:
        # Before the warm-up. Switching profile resets path-trace accumulation.
        if shot.profile and render_profiles.available():
            _apply_profile(shot.profile)
        _apply_tonemap(settings, shot.film_iso)
        for path in _VIEWPORT_GUIDES:
            settings.set_bool(path, False)

        if was_playing:
            # Pause, never stop. Stop rewinds the timeline and resets PhysX,
            # teleporting every robot back to its spawn pose.
            timeline.pause()

        camera_path = framing.ensure_camera(frame)
        render_product = rep.create.render_product(
            camera_path,
            (frame.width, frame.height),
            force_new=True,
            name="TopViewCapture",
        )
        annotator = rep.AnnotatorRegistry.get_annotator("rgb")
        annotator.attach([render_product])

        await frames.pump(shot.warmup_frames)
        # pause_timeline defaults to True and ends in timeline.pause(), leaving
        # /clock stopped with nothing to restart it.
        await rep.orchestrator.step_async(
            rt_subframes=shot.rt_subframes, pause_timeline=False, delta_time=0.0
        )

        rgb = np.asarray(annotator.get_data(device="cpu"))
        if rgb.ndim != 3 or rgb.shape[2] < 3:
            return False, f"unexpected annotator shape {rgb.shape} {rgb.dtype}", {}

        message = _write(rgb, shot, frame)
        return (
            True,
            message,
            {
                "path": shot.output,
                "extent": list(frame.extent),
                "metres_per_pixel": frame.metres_per_pixel,
            },
        )
    finally:
        try:
            await _teardown(rep, annotator, render_product)
        finally:
            for path, value in saved.items():
                if value is not None:
                    settings.set(path, value)
            if shot.profile and prev_profile and prev_profile != shot.profile:
                _apply_profile(prev_profile)
            if was_playing and not timeline.is_playing():
                timeline.play()


async def _teardown(rep, annotator, render_product):
    # orchestrator.stop() also puts /rtx/materialDb/syncLoads back to false, so
    # it has to run even on failure or every later material load goes synchronous.
    if annotator is not None and render_product is not None:
        try:
            annotator.detach([render_product])
        except Exception as e:
            carb.log_warn(f"topview: annotator detach failed: {e}")
    try:
        rep.orchestrator.stop()
        for _ in range(60):
            if rep.orchestrator.get_is_stopped():
                break
            await omni.kit.app.get_app().next_update_async()
    except Exception as e:
        carb.log_warn(f"topview: orchestrator stop failed: {e}")
    if render_product is not None:
        try:
            render_product.destroy()
        except Exception as e:
            carb.log_warn(f"topview: render product destroy failed: {e}")
    gc.collect()
    # The async-rendering restore is a coroutine, it needs a few frames.
    await frames.pump(6)


def _active_profile():
    if not render_profiles.available():
        return ""
    return render_profiles.active()


def _apply_profile(name):
    ok, message = render_profiles.apply(name)
    if not ok:
        carb.log_warn(f"topview: {message}")


def _apply_tonemap(settings, film_iso):
    for path, value in _TONEMAP.items():
        settings.set(path, film_iso if value is None else value)


def _write(rgb, shot, frame):
    from PIL import Image

    rgb = rgb[:, :, :3]
    peak, mean, spread = int(rgb.max()), float(rgb.mean()), float(rgb.std())
    if peak < 200 or not 60.0 <= mean <= 180.0:
        carb.log_warn(
            f"topview: exposure looks wrong (max {peak}, mean {mean:.1f}); "
            "black or blown frame, check lighting and warmup_frames"
        )
    if spread < 15.0:
        carb.log_warn(f"topview: frame is nearly uniform (std {spread:.1f})")

    directory = os.path.dirname(shot.output)
    if directory:
        os.makedirs(directory, exist_ok=True)
    Image.fromarray(rgb, "RGB").save(shot.output, optimize=True)
    _relax(shot.output, shot.mode)

    if shot.sidecar:
        side = f"{shot.output}.json"
        with open(side, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "extent": list(frame.extent),
                    "metres_per_pixel": frame.metres_per_pixel,
                    "cut_z": frame.cam_z,
                    "resolution": [frame.width, frame.height],
                    "profile": shot.profile,
                    "film_iso": shot.film_iso,
                    "note": "x_world = extent[0] + px * mpp, "
                    "y_world = extent[3] - py * mpp",
                },
                handle,
                indent=2,
            )
        _relax(side, shot.mode)

    size = os.path.getsize(shot.output)
    message = (
        f"{shot.output} {frame.width}x{frame.height} {size / 1e6:.1f} MB "
        f"max {peak} mean {mean:.1f}"
    )
    print(f"[topview] wrote {message}", flush=True)
    return message


def _relax(path, mode):
    # A host that runs Kit as root on a mounted workspace leaves output nobody
    # else can read. Set output/owner to hand it back.
    try:
        os.chmod(path, mode)
        owner = params._setting("output/owner", "")
        if owner:
            uid, gid = (int(v) for v in owner.split(":"))
            os.chown(path, uid, gid)
    except Exception as e:
        carb.log_warn(f"topview: could not relax permissions on {path}: {e}")
