# Changelog

## [0.1.0]

First release.

- Orthographic top-down camera framed from a prim's world bounds, default purpose
  only so guide and proxy geometry cannot loosen the frame
- Still capture as PNG with a world-extent and metres-per-pixel sidecar
- Live stream as `sensor_msgs/CompressedImage`, rendered only while subscribed
- Several named cameras, each with its own framing, prim and topic
- Panel under Tools with a live preview that shares the camera's render target
  rather than allocating a second one
- Kit actions, so everything works with no window
- Optional HTTP surface on Kit's microservice server
- Four RTX render profiles, and a setting that stops the extension touching the
  renderer at all
