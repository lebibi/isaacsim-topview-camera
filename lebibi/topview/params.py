"""Tunables.

Defaults live in extension.toml, read back through carb. A host overrides them by
writing the same keys, a caller overrides those per request.
"""

import os
from dataclasses import dataclass, replace

SETTING_ROOT = "/exts/lebibi.topview"
CAMERA_PATH = "/Capture/topview"


def _setting(path, default):
    try:
        import carb

        value = carb.settings.get_settings().get(f"{SETTING_ROOT}/{path}")
    except Exception:
        value = None
    return default if value is None else value


def _height(value):
    # 0 means derive. It is never a real camera height or aspect.
    return None if not value else float(value)


def profiles_enabled():
    # Off means we never write a /rtx/ setting outside tonemapping, for a host
    # that owns its own render settings.
    return bool(_setting("render_profiles/enabled", True))


def safe_name(value, fallback="topview"):
    # One path component. Names arrive over HTTP and become filenames, so
    # "../../etc/cron.d/x" would otherwise pick where the process writes.
    cleaned = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in str(value))
    cleaned = cleaned.strip("._")
    return cleaned or fallback


@dataclass(frozen=True)
class Shot:
    """One top-down capture."""

    target: str = "/World"
    # xmin, ymin, xmax, ymax in stage units. Wins over target when set.
    bounds: tuple = None
    # None derives a height inside the target's bounds. Set it to put the camera
    # under a roof. Distance changes nothing for an ortho camera, so whatever
    # sits above it cannot render.
    cut_z: float = None
    margin: float = 0.02
    resolution: tuple = None
    pixels_per_metre: float = 25.0
    max_pixels: int = 4096
    # Thrown-away frames that let the denoiser converge. Each is a full ray
    # trace, so this is most of what a capture costs. Past 50 the image stops
    # visibly improving.
    warmup_frames: int = 50
    rt_subframes: int = 64
    # Forced for the shot, restored afterwards. "" leaves the renderer alone.
    profile: str = "full"
    film_iso: float = 400.0
    output: str = "/tmp/topview/topview.png"
    mode: int = 0o644
    sidecar: bool = True

    @classmethod
    def from_settings(cls, **overrides):
        base = cls(
            target=_setting("still/target", cls.target),
            cut_z=_height(_setting("still/cut_z", 0.0)),
            margin=_setting("still/margin", cls.margin),
            pixels_per_metre=_setting("still/pixels_per_metre", cls.pixels_per_metre),
            warmup_frames=_setting("still/warmup_frames", cls.warmup_frames),
            profile=_setting("still/profile", cls.profile),
            film_iso=_setting("still/film_iso", cls.film_iso),
            output=os.path.join(_setting("still/dir", "/tmp/topview"), "topview.png"),
        )
        return replace(base, **overrides) if overrides else base


@dataclass(frozen=True)
class StreamConfig:
    """One top-down camera and its live feed.

    Prim path and topic both follow the name, so two cannot collide.
    """

    name: str = "topview"
    topic: str = ""
    frame_id: str = "map"
    width: int = 1280
    # 0 derives the height from the target's aspect, so nothing is letterboxed.
    height: int = 0
    jpeg_quality: int = 80
    target: str = "/World"
    cut_z: float = None
    margin: float = 0.02
    # Rendered after a subscriber arrives but before publishing, so the first
    # frame anyone sees has converged.
    warmup_frames: int = 20

    @property
    def camera_path(self):
        return CAMERA_PATH if self.name == "topview" else f"{CAMERA_PATH}_{self.name}"

    @property
    def resolved_topic(self):
        # An explicit topic wins, otherwise it follows the name.
        return self.topic or f"/{self.name}/image/compressed"

    @classmethod
    def from_settings(cls, **overrides):
        # The configured topic belongs to the default camera only. A named one
        # inheriting it would look broken rather than collided.
        named = overrides.get("name", cls.name) != cls.name
        base = cls(
            topic="" if named else _setting("stream/topic", cls.topic),
            width=_setting("stream/width", cls.width),
            height=_setting("stream/height", cls.height),
            jpeg_quality=_setting("stream/jpeg_quality", cls.jpeg_quality),
            target=_setting("still/target", cls.target),
            cut_z=_height(_setting("still/cut_z", 0.0)),
        )
        return replace(base, **overrides) if overrides else base
