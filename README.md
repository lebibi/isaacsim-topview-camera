# Top View Camera

Look at a whole Isaac Sim scene from above without placing the camera yourself.

Point it at a prim. It reads that prim's world bounds and fits an orthographic
camera to them. Then you can take a still, which lands as a PNG with a JSON
sidecar holding the world extent and metres per pixel, so you can put world
coordinates on the image. Or run a live stream, JPEG on a ROS 2 topic, which
renders only while something is subscribed.

Built and tested against Isaac Sim 6.0.1 (Kit 110.1.1).

![The Top View Camera panel: camera list, framing, live preview, feed and capture](docs/assets/panel.png)

_Scene shown: [NVIDIA Physical AI SimReady Warehouse](https://huggingface.co/datasets/nvidia/PhysicalAI-SimReady-Warehouse-01) by NVIDIA Corporation, licensed [CC-BY-4.0](https://creativecommons.org/licenses/by/4.0/)._

## Install

There is no extension registry to install from, since the Omniverse Launcher and
Exchange were retired in October 2025, so clone it and point Kit at the folder.

```bash
git clone https://github.com/lebibi/isaacsim-topview-camera.git
./isaac-sim.sh --ext-folder /path/to/isaacsim-topview-camera/exts --enable lebibi.topview
```

Or in the UI: **Window > Extensions > ☰ > Settings**, add the `exts` folder as a
search path, then enable **Top View Camera** under the Third Party tab.

From a standalone Python script:

```python
from isaacsim import SimulationApp

app = SimulationApp({
    "headless": True,
    "extra_args": [
        "--ext-folder", "/path/to/isaacsim-topview-camera/exts",
        "--enable", "lebibi.topview",
    ],
})
```

Both flags take the argv entry after them. The `--flag=value` form is not parsed,
and a folder passed that way is never searched, silently.

## Use

UI: **Tools > Top View Camera**.

The panel works on one camera at a time. The table at the top says which cameras
exist and which is selected; everything under it belongs to that one. Framing sets
what it looks at, the preview shows what it sees, and the controls at the bottom
give you a feed or a file.

Headless, with no window anywhere:

```python
import omni.kit.actions.core as actions
actions.get_action_registry().get_action("lebibi.topview", "capture_topview").execute()
```

Or directly:

```python
from lebibi.topview import capture
from lebibi.topview.params import Shot

ok, message, info = capture.capture(Shot(
    target="/World/my_building",
    cut_z=8.4,                 # camera height, None derives one
    pixels_per_metre=25.0,
    output="/tmp/topview/capture.png",
))
print(info["extent"], info["metres_per_pixel"])
```

`framing.describe("/World")` prints the bounds of a prim and each of its
children. That is how you pick a `cut_z` on a scene you have no measurements for.

## Why the camera goes _under_ the roof

An orthographic camera's distance from its subject changes neither framing nor
scale. Only the aperture does. So an enclosed building is not a problem: put the
camera below the roof and everything above it is behind the camera and cannot be
rendered. There is nothing to hide and nothing to restore.

Hiding a roof usually does not work anyway. In a typical warehouse asset the roof
mesh is a sibling of the floor mesh inside the same prim, so hiding that subtree
takes the floor and the ceiling lights with it.

Bounds come from a `BBoxCache` restricted to the default purpose. The USD
context's own bbox call includes guide and proxy geometry, which can reach metres
past the building and loosen the frame without saying so.

## Settings

Defaults live in `config/extension.toml` under `[settings]` and are read back
through carb, which is Kit's own configuration channel. Override them the same
way, and a caller's argument beats both:

```
extension.toml  ->  host application writes the same keys  ->  per-call argument
```

```python
import carb
s = carb.settings.get_settings()
s.set_string("/exts/lebibi.topview/still/target", "/World/my_building")
s.set_float("/exts/lebibi.topview/still/cut_z", 8.4)
s.set_string("/exts/lebibi.topview/output/owner", "1000:1000")  # uid:gid to chown
```

`cut_z` and the stream `height` treat 0 as "derive it".

## The stream

Add a camera and it publishes `sensor_msgs/CompressedImage` (JPEG) on
`/<name>/image/compressed`, viewable in Foxglove through a foxglove_bridge. The
extension creates none by itself, so nothing is advertised until you ask for one.

Width is the knob. Height 0 derives from the target's aspect, so none of the frame
is spent on letterbox bars.

Rendering is gated on subscribers. A main-loop tick polls the publisher's
subscription count and turns the hydra texture's updates on and off. An unwatched
stream renders nothing.

The pixel path reads a hydra texture directly rather than going through
Replicator, because Replicator's SyntheticData graph disables DLSS and puts the
readback on the render thread.

ROS 2 is only imported when you pass a node to `start_stream(node=...)`, so the
still capture works in a plain Kit app with no ROS at all.

## Markers only this camera sees

RTX scene partitioning lets you add annotations the top view renders and other
cameras do not. Enable it with `--/renderer/scenePartitioning/enabled=true` (a
launch argument, setting it after startup does nothing), then:

- marker prim: primvar `primvars:omni:scenePartition = "topview"`
- top view camera: attribute `omni:scenePartition = "topview"`

Untagged prims render on every camera, and a camera with no attribute renders only
untagged prims, so other cameras need no changes.

It hides geometry, not light. A partitioned prim comes out of primary rays only.
It still blocks light and joins secondary rays, so another camera cannot see the
marker but can see its shadow. Measured on a warehouse scene: against a sampling
noise floor of mean 0.72 / max 31 out of 255, removing a partitioned cube moved
the other camera's image by mean 2.36 / max 51, all of it inside the cube's
silhouette. It is not a DLSS artifact, it survives a long temporal settle and
`aa/op=0`. Set `primvars:doNotCastShadows = true` on markers, keep them small, and
use unlit or emissive materials.

DomeLights cannot be partitioned, and deforming geometry may clip to its
undeformed bounds, so keep markers static.

## Render profiles

The extension owns four RTX presets, because a capture needs to force a good one
for the shot and put the previous one back afterwards:

| Profile    | Renderer                                     | For                           |
| ---------- | -------------------------------------------- | ----------------------------- |
| `full`     | RealTimePathTracing, 4 bounces, DLSS quality | captures and hero shots       |
| `balanced` | RealTimePathTracing, 3 bounces               | normal interactive work       |
| `fast`     | RealTimePathTracing, 2 bounces               | driving something around      |
| `fastest`  | MinimalRendering, flat constant diffuse      | physics work, geometry checks |

```python
from lebibi.topview import render_profiles

render_profiles.apply("full")   # -> (ok, message)
render_profiles.active()        # -> "full"
render_profiles.available()     # -> True unless disabled
```

or as a Kit action, so it works headless:

```python
import omni.kit.actions.core as actions
registry = actions.get_action_registry()
registry.get_action("lebibi.topview", "set_render_profile").execute("balanced")
```

`fastest` shades flat, renders window cutouts solid and hides distant lights. The
path-traced presets hand all of that back, so switching is lossless. A capture
defaults to `Shot.profile = "full"` and restores whatever was live when it
finishes.

To turn it off, set `exts."lebibi.topview".render_profiles.enabled = false`. Then
the extension never writes an `/rtx/` setting outside tonemapping: `apply()`
refuses, `Shot.profile` is ignored, and the action is not registered. Use it if
your application owns its own render settings. The startup line says which way it
went:

```
[topview] extension up, render profiles on
```

## A note on the HTTP surface

The routes are registered on Kit's own microservice server, which has no
authentication of its own. Whoever can reach that port can drive this extension.
Nothing here takes a destination from the request. The output directory is a host
setting, and a name that becomes a filename is cut down to one path component, so
a caller cannot pick where the process writes. If that port is reachable from
anywhere you do not control, bind Kit's server to localhost or leave
`omni.services.core` disabled.

## Things that will bite

- `rep.orchestrator.step()` defaults to `pause_timeline=True`, and the last thing
  it does is pause the timeline. One unguarded call and the clock never restarts.
  This extension always passes `pause_timeline=False`.
- Replicator sets `/rtx/materialDb/syncLoads` to true and only puts it back inside
  `orchestrator.stop()`. If a capture throws before that, every later material
  load in the process goes synchronous. `stop()` runs in a `finally` for that
  reason.
- A capture blocks the main loop for 10 to 90 seconds, depending on resolution and
  warm-up frames. Capture when nothing is being driven.
- `IHydraTexture` has no destroy or release call. It is refcounted, so dropping
  the last reference frees the render target, and the event subscriptions hold one.
- The camera is authored at `/Capture/topview`, outside `/World` and in the
  session layer, so it never lands in a bounds computation and cannot be saved
  into anything.

## Requirements

Isaac Sim 6.0.x. `numpy` and `PIL` come with Isaac Sim's Python. `cv2` is used for
JPEG encoding when present, with PIL and then a pure-`zlib` PNG as fallbacks.

## Licence

Apache-2.0. See `LICENSE`.
