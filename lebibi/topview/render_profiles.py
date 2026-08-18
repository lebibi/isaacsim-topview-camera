"""RTX render presets.

full, balanced and fast are RealTimePathTracing at 4, 3 and 2 bounces. fastest
drops to MinimalRendering, which shades flat and ignores the lighting toggles, so
it hides distant lights and leans on an ambient fill. The path traced presets hand
back everything fastest changes, so switching is lossless.

A capture forces a preset and restores the old one, which is why this lives here
rather than in the host. Set render_profiles.enabled false and nothing here
touches the renderer.
"""

import carb

from .params import profiles_enabled

PROFILES = ("full", "balanced", "fast", "fastest")
DEFAULT = "balanced"

# Globals that `fastest` overwrites and the path traced presets restore.
# Snapshotted once, before anything touches them.
_SHARED = (
    "/rtx/sceneDb/ambientLightColor",
    "/rtx/sceneDb/ambientLightIntensity",
    "/rtx/matteObject/enabled",
    "/rtx/post/lensFlares/enabled",
)
_pristine = {}
_active = DEFAULT


def available():
    """Whether presets may touch the renderer at all."""
    return profiles_enabled()


def active():
    return _active


def _remember(settings):
    if _pristine:
        return
    for path in _SHARED:
        _pristine[path] = settings.get(path)


def _set_distant_lights_rendered(rendered):
    # Found by type so it works on any stage. Touches render visibility only,
    # never the light itself.
    try:
        import omni.usd
        from pxr import UsdGeom, UsdLux

        stage = omni.usd.get_context().get_stage()
        if stage is None:
            return
        for prim in stage.Traverse():
            if prim.IsA(UsdLux.DistantLight):
                imageable = UsdGeom.Imageable(prim)
                imageable.MakeVisible() if rendered else imageable.MakeInvisible()
    except Exception as e:
        carb.log_error(f"topview: could not toggle distant lights: {e}")


def _path_traced(bounces, spec_bounces, volume_bounces, caches, dlss_exec):
    settings = carb.settings.get_settings()
    _remember(settings)

    settings.set_string("/rtx/rendermode", "RealTimePathTracing")
    settings.set_int("/rtx/rtpt/maxBounces", bounces)
    settings.set_int("/rtx/rtpt/maxSpecularAndTransmissionBounces", spec_bounces)
    settings.set_int("/rtx/rtpt/maxVolumeBounces", volume_bounces)
    settings.set_bool("/rtx/rtpt/lightcache/cached/enabled", caches)
    settings.set_bool("/rtx/rtpt/translucency/virtualMotion/enabled", caches)

    settings.set_int("/rtx/post/aa/op", 3)  # dlss
    settings.set_int("/rtx/post/dlss/execMode", dlss_exec)  # 0 perf, 2 quality
    settings.set_bool("/rtx/post/histogram/enabled", False)  # auto exposure off
    settings.set_bool("/rtx/raytracing/fractionalCutoutOpacity", True)

    for path in _SHARED:
        value = _pristine.get(path)
        if value is not None:
            settings.set(path, value)
    _set_distant_lights_rendered(True)


def _fastest():
    # Flat shading. Window cutouts render solid and distant lights are hidden,
    # so the sun does not speckle the floor through the glass.
    settings = carb.settings.get_settings()
    _remember(settings)

    settings.set_string("/rtx/rendermode", "MinimalRendering")
    settings.set_int("/rtx/minimal/mode", 3)  # constant diffuse, flat and even
    settings.set("/rtx/sceneDb/ambientLightColor", [1.0, 1.0, 1.0])
    settings.set_float("/rtx/sceneDb/ambientLightIntensity", 0.3)
    settings.set_bool("/rtx/post/histogram/enabled", False)
    settings.set_bool("/rtx/raytracing/fractionalCutoutOpacity", False)
    settings.set_bool("/rtx/matteObject/enabled", False)
    settings.set_bool("/rtx/post/lensFlares/enabled", False)
    _set_distant_lights_rendered(False)


_APPLY = {
    "full": lambda: _path_traced(4, 6, 15, True, 2),
    "balanced": lambda: _path_traced(3, 3, 8, False, 0),
    "fast": lambda: _path_traced(2, 0, 2, False, 0),
    "fastest": _fastest,
}


def apply(profile):
    """Main loop only, these touch the renderer and the stage."""
    global _active
    if not profiles_enabled():
        return False, "render profiles are disabled (render_profiles.enabled)"
    if profile not in _APPLY:
        return False, f"unknown profile '{profile}', want one of {list(PROFILES)}"
    _APPLY[profile]()
    _active = profile
    print(f"[topview] render profile {profile}", flush=True)
    return True, f"render profile {profile}"
