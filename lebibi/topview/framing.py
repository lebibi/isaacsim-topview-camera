"""World bounds to orthographic camera parameters.

Main loop only: reads the stage and authors a camera prim.
"""

import carb
import omni.usd
from pxr import Gf, Sdf, Usd, UsdGeom

from .params import CAMERA_PATH

_bounds_cache = {}


def _stage():
    return omni.usd.get_context().get_stage()


def world_bounds(prim_path):
    """World bounds as ((xmin,ymin,zmin),(xmax,ymax,zmax)).

    Cached. The building does not move, and this must not run on a service thread.
    """
    if prim_path in _bounds_cache:
        return _bounds_cache[prim_path]

    lo = hi = None
    # Default purpose only. The usd context's own bbox call includes guide and
    # proxy geometry, which reaches past the building and loosens the frame.
    try:
        prim = _stage().GetPrimAtPath(prim_path)
        if not prim or not prim.IsValid():
            raise ValueError(f"no prim at {prim_path}")
        # useExtentsHint turns a full mesh walk of a 24 GB stage into ~0.1s.
        cache = UsdGeom.BBoxCache(
            Usd.TimeCode.Default(), [UsdGeom.Tokens.default_], useExtentsHint=True
        )
        rng = cache.ComputeWorldBound(prim).ComputeAlignedRange()
        if not rng.IsEmpty():
            lo = tuple(float(v) for v in rng.GetMin())
            hi = tuple(float(v) for v in rng.GetMax())
    except Exception as e:
        carb.log_warn(f"topview: bbox cache failed on {prim_path}: {e}")

    if lo is None or not _sane(lo, hi):
        # carb Double3, not Gf.Vec3d, so index it rather than call Gf methods.
        raw_lo, raw_hi = omni.usd.get_context().compute_path_world_bounding_box(prim_path)
        lo = tuple(float(v) for v in raw_lo)
        hi = tuple(float(v) for v in raw_hi)

    if not _sane(lo, hi):
        raise ValueError(f"degenerate bounds for {prim_path}: {lo} {hi}")

    _bounds_cache[prim_path] = (lo, hi)
    return lo, hi


def _sane(lo, hi):
    if lo is None or hi is None:
        return False
    return all(high - low > 1e-3 for low, high in zip(lo, hi, strict=True)) and all(
        abs(v) < 1e7 for v in tuple(lo) + tuple(hi)
    )


def describe(prim_path="/World"):
    """Bounds of a prim and its direct children.

    Use it to find the gap between the racks and the roof on an unmeasured stage.
    """
    lo, hi = world_bounds(prim_path)
    lines = [_fmt(prim_path, lo, hi)]
    for child in _stage().GetPrimAtPath(prim_path).GetChildren():
        try:
            clo, chi = world_bounds(child.GetPath().pathString)
        except Exception:
            continue
        lines.append("  " + _fmt(child.GetName(), clo, chi))
    return "\n".join(lines)


def _fmt(name, lo, hi):
    return (
        f"{name:40s} x {lo[0]:8.2f}..{hi[0]:8.2f}  "
        f"y {lo[1]:8.2f}..{hi[1]:8.2f}  z {lo[2]:8.2f}..{hi[2]:8.2f}"
    )


class Frame:
    """Everything the camera and the render product need, all derived."""

    def __init__(self, extent, cam_z, z_min, resolution):
        self.xmin, self.ymin, self.xmax, self.ymax = extent
        self.width, self.height = resolution
        self.cam_z = cam_z
        self.centre = ((self.xmin + self.xmax) / 2.0, (self.ymin + self.ymax) / 2.0)
        self.span_x = self.xmax - self.xmin
        self.span_y = self.ymax - self.ymin
        # For an ortho camera the aperture is the view extent, in tenths of a
        # scene unit. Fit both axes at the render aspect.
        self.aperture_x = max(self.span_x, self.span_y * self.width / self.height)
        self.aperture_y = self.aperture_x * self.height / self.width
        self.clip = (0.05, max(1.0, cam_z - z_min) + 5.0)

    @property
    def metres_per_pixel(self):
        return self.aperture_x / self.width

    @property
    def extent(self):
        # What the image covers, which is the aperture and not the requested
        # bounds once the aspect fit has widened an axis.
        cx, cy = self.centre
        return (
            cx - self.aperture_x / 2.0,
            cy - self.aperture_y / 2.0,
            cx + self.aperture_x / 2.0,
            cy + self.aperture_y / 2.0,
        )

    def __str__(self):
        cx, cy = self.centre
        return (
            f"centre ({cx:.2f}, {cy:.2f}) cam_z {self.cam_z:.2f} "
            f"clip ({self.clip[0]:.2f}, {self.clip[1]:.2f}) "
            f"res {self.width}x{self.height} "
            f"aperture h {self.aperture_x * 10.0:.1f} v {self.aperture_y * 10.0:.1f} "
            f"mpp {self.metres_per_pixel:.4f}"
        )


def frame(shot):
    """Resolve a Shot into a Frame."""
    if shot.bounds:
        xmin, ymin, xmax, ymax = (float(v) for v in shot.bounds)
        z_min = -1.0
        print(
            f"[topview] bounds given x {xmin:.2f}..{xmax:.2f} y {ymin:.2f}..{ymax:.2f}",
            flush=True,
        )
    else:
        lo, hi = world_bounds(shot.target)
        xmin, ymin, xmax, ymax = lo[0], lo[1], hi[0], hi[1]
        z_min = lo[2]
        # Logged raw so a loose frame traces to the bounds, not the maths.
        print(
            f"[topview] bounds of {shot.target} "
            f"x {xmin:.2f}..{xmax:.2f} y {ymin:.2f}..{ymax:.2f} "
            f"z {lo[2]:.2f}..{hi[2]:.2f}",
            flush=True,
        )

    pad = shot.margin * max(xmax - xmin, ymax - ymin)
    xmin, ymin, xmax, ymax = xmin - pad, ymin - pad, xmax + pad, ymax + pad

    cam_z = shot.cut_z
    if cam_z is None:
        lo, hi = world_bounds(shot.target)
        # Nothing measured this stage. Land under a typical ceiling, over racks.
        cam_z = lo[2] + 0.75 * (hi[2] - lo[2])
        carb.log_warn(f"topview: cut_z derived as {cam_z:.2f}, not measured")

    if shot.resolution and shot.resolution[1]:
        w, h = (int(v) for v in shot.resolution)
    elif shot.resolution:
        # Match the frame to the footprint so a fixed-width stream spends no
        # pixels on letterbox bars.
        w = int(shot.resolution[0])
        h = max(16, round(w * (ymax - ymin) / (xmax - xmin)))
        h += h % 2
    else:
        w = max(16, round((xmax - xmin) * shot.pixels_per_metre))
        h = max(16, round((ymax - ymin) * shot.pixels_per_metre))
        longest = max(w, h)
        if longest > shot.max_pixels:
            scale = shot.max_pixels / longest
            w, h = max(16, int(w * scale)), max(16, int(h * scale))

    return Frame((xmin, ymin, xmax, ymax), cam_z, z_min, (w, h))


def ensure_camera(frame_, path=CAMERA_PATH):
    """Author the ortho camera. Re-authoring is the whole update path."""
    stage = _stage()
    # Session layer so it cannot be saved, and outside /World so it never lands
    # in a bounds computation or a traversal.
    with Usd.EditContext(stage, stage.GetSessionLayer()):
        parent = Sdf.Path(path).GetParentPath()
        if not stage.GetPrimAtPath(parent):
            UsdGeom.Scope.Define(stage, parent)
        cam = UsdGeom.Camera.Define(stage, path)
        cam.CreateProjectionAttr().Set(UsdGeom.Tokens.orthographic)
        cam.CreateHorizontalApertureAttr().Set(frame_.aperture_x * 10.0)
        cam.CreateVerticalApertureAttr().Set(frame_.aperture_y * 10.0)
        cam.CreateHorizontalApertureOffsetAttr().Set(0.0)
        cam.CreateVerticalApertureOffsetAttr().Set(0.0)
        cam.CreateClippingRangeAttr().Set(Gf.Vec2f(*frame_.clip))
        xf = UsdGeom.Xformable(cam.GetPrim())
        xf.ClearXformOpOrder()
        # Identity looks down -Z: on a Z-up stage that is straight down with
        # world +Y up. Standard map orientation.
        xf.AddTranslateOp().Set(
            Gf.Vec3d(frame_.centre[0], frame_.centre[1], frame_.cam_z)
        )
    return path
