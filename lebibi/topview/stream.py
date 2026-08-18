"""Live top-down feed.

The pixel path is a hydra texture read directly rather than replicator, which
keeps DLSS on and the readback off the render thread.

Nothing is allocated until somebody is listening. Arming creates the publisher and
watches its subscriber count. The render target, the part that costs GPU memory,
is created when that count goes above zero and dropped when it returns to zero.
Disabling updates is not enough, the allocation stays, and on a 20 GB card this
stage plus a livestream leaves no room for it.

One camera, one render target. A capture wants that camera at full resolution and
two targets do not fit, so it suspends the stream and the next tick resumes it.

Thread rules, each with a failure mode behind it:
  - create/destroy/set_updates_enabled: main thread only
  - capture_next_frame_rp_resource_callback: only from inside the drawable-changed
    handler, with that event's own result_handle. From a worker it segfaults.
  - the frame buffer belongs to the renderer, so copy inside the callback or
    publish torn frames
  - encoding happens on its own thread, never in the callback, or the render
    thread stalls and takes the real-time factor with it
"""

import ctypes
import gc
import queue
import threading

import carb
import omni.kit.app

from . import encoders, framing

_AOV = "LdrColor"
# Wide enough to judge framing, cheap enough to hand to the UI every few frames.
_PREVIEW_WIDTH = 360


class TopViewStream:
    def __init__(self, config):
        self.config = config
        self.armed = False
        self.frames_published = 0
        self.frames_dropped = 0
        self.encoder_name = ""
        self._texture = None
        self._drawable_sub = None
        self._update_sub = None
        self._thread = None
        self._queue = queue.Queue(maxsize=1)
        self._publisher = None
        self._node = None
        self._updates_on = False
        self._suspended = False
        # Watchers that are not ROS subscribers, such as the panel preview. They
        # allocate the camera on the same terms, so a preview costs no extra
        # render target.
        self._viewers = 0
        self._latest = None
        self._warmup_left = 0
        self._encode = None
        self.width = config.width
        self.height = config.height

    # -- lifecycle, main thread ------------------------------------------------

    def arm(self, node=None):
        """Advertise the topic. No render target or encoder until someone subscribes."""
        if self.armed:
            return self
        if node is not None:
            self._attach_publisher(node)
        elif self._publisher is None:
            # Armed with nothing to publish through. Said out loud, because the
            # symptom is otherwise a camera that claims to be armed while its
            # topic is missing from the graph.
            carb.log_warn(
                f"topview: {self.config.name} has no ROS node, so "
                f"{self.config.resolved_topic} will not be advertised"
            )

        self._ensure_tick()
        self.armed = True
        print(
            f"[topview] {self.config.name} armed on {self.config.resolved_topic}, "
            "rendering starts with the first subscriber",
            flush=True,
        )
        return self

    @property
    def running(self):
        """Allocated and rendering."""
        return self._texture is not None

    def _acquire(self):
        """Allocate the camera. Called when the first subscriber turns up."""
        from omni.kit.hydra_texture import create_hydra_texture

        shot = _shot_from(self.config)
        frame = framing.frame(shot)
        camera_path = framing.ensure_camera(frame, self.config.camera_path)
        self.width, self.height = frame.width, frame.height

        self._encode, self.encoder_name = encoders.pick_jpeg(self.config.jpeg_quality)
        self._texture = create_hydra_texture(
            # Named per camera. Two textures sharing a name shows up as one
            # camera stealing the other's frames.
            name=f"lebibi_{self.config.name}",
            width=frame.width,
            height=frame.height,
            usd_context_name="",
            usd_camera_path=camera_path,
            hydra_engine_name="rtx",
            is_async=True,
        )

        import omni.hydratexture

        self._drawable_sub = (
            self._texture.get_event_stream().create_subscription_to_push_by_type(
                omni.hydratexture.EVENT_TYPE_DRAWABLE_CHANGED,
                self._on_drawable_changed,
                name="topview drawable",
            )
        )

        self._thread = threading.Thread(target=self._encode_loop, daemon=True)
        self._thread.start()

        # Frames rendered while DLSS builds history are dropped, not published.
        self._warmup_left = self.config.warmup_frames
        self._set_updates(True)
        print(
            f"[topview] {self.config.name} on, {self.width}x{self.height} via "
            f"{self.encoder_name}",
            flush=True,
        )

    def _release(self):
        """Free the camera. Ordering-sensitive throughout.

        Callers that can await want suspend() instead. This frees the texture at
        once, which is only safe with no readback in flight.
        """
        if self._texture is None:
            return
        self._set_updates(False)
        self._drawable_sub = None
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        # IHydraTexture has no destroy call, it is refcounted, so dropping the
        # last reference frees the target. The subscription above holds one too,
        # so it has to go first.
        self._texture = None
        self._latest = None
        gc.collect()
        print(
            f"[topview] {self.config.name} off, {self.frames_published} published, "
            f"{self.frames_dropped} dropped",
            flush=True,
        )

    async def suspend(self):
        """Give the camera up. Returns whether there was anything to give up.

        Async because letting go safely takes a frame. The readback is scheduled
        against this texture's own resource, so dropping it mid-flight frees
        memory the renderer is about to write to. Stopping updates and waiting a
        frame lets anything scheduled land first.
        """
        self._suspended = True
        if self._texture is None:
            return False

        self._set_updates(False)
        self._drawable_sub = None
        from . import frames

        await frames.pump(2)
        self._release()
        return True

    def resume(self):
        """Take the camera back if a subscriber is still waiting for it."""
        self._suspended = False

    def _attach_publisher(self, node):
        from rclpy.qos import (
            QoSDurabilityPolicy,
            QoSHistoryPolicy,
            QoSProfile,
            QoSReliabilityPolicy,
        )
        from sensor_msgs.msg import CompressedImage

        self._node = node
        self._message_type = CompressedImage
        self._publisher = node.create_publisher(
            CompressedImage,
            self.config.resolved_topic,
            QoSProfile(
                # A dropped frame beats a backlog.
                reliability=QoSReliabilityPolicy.BEST_EFFORT,
                durability=QoSDurabilityPolicy.VOLATILE,
                history=QoSHistoryPolicy.KEEP_LAST,
                depth=1,
            ),
        )

    def stop(self):
        """Give up the topic as well as the camera."""
        if not self.armed:
            return
        self.armed = False
        self._release()
        if self._viewers == 0:
            # A preview still watching keeps the tick. Disarming gives up only
            # the topic.
            self._update_sub = None
        if self._publisher is not None and self._node is not None:
            try:
                self._node.destroy_publisher(self._publisher)
            except Exception as e:
                carb.log_warn(f"topview: publisher teardown failed: {e}")
            self._publisher = None
        print(f"[topview] {self.config.name} disarmed", flush=True)

    # -- main thread tick ------------------------------------------------------

    def _ensure_tick(self):
        # Armed is not the only reason to look, the panel preview asks for the
        # camera without the topic existing.
        if self._update_sub is not None:
            return
        self._update_sub = (
            omni.kit.app.get_app()
            .get_update_event_stream()
            .create_subscription_to_pop(self._tick, name="topview tick")
        )

    def _tick(self, _event):
        # Somebody listening is the only reason to hold a render target, either
        # a topic subscriber or the panel preview.
        want = self._has_subscribers() and not self._suspended
        if want and self._texture is None:
            try:
                self._acquire()
            except Exception as e:
                # A camera that will not allocate must not take the sim down,
                # and must not be retried every frame.
                carb.log_warn(f"topview: could not start the camera: {e}")
                self._suspended = True
            return
        if not want and self._texture is not None:
            self._release()
        if not self.armed and self._viewers == 0:
            # Stop ticking rather than run a callback every frame for a camera
            # nobody has asked about.
            self._update_sub = None
            return
        if self._warmup_left > 0:
            self._warmup_left -= 1

    def add_viewer(self):
        """Ask the camera to run for a viewer that is not a ROS subscriber.

        The panel preview is one. Looking at a camera is not publishing it, so
        this starts the tick without arming the topic.
        """
        self._viewers += 1
        self._ensure_tick()

    def remove_viewer(self):
        self._viewers = max(0, self._viewers - 1)

    def latest_frame(self):
        """The newest frame as (bytes, width, height), or None.

        Raw RGB, before JPEG. The panel draws it rather than sending it.
        """
        return self._latest

    def subscriber_count(self):
        if self._publisher is None:
            return 0
        try:
            return self._publisher.get_subscription_count()
        except Exception:
            return 0

    def _has_subscribers(self):
        return self.subscriber_count() > 0 or self._viewers > 0

    def _set_updates(self, enabled):
        if self._texture is None:
            return
        try:
            self._texture.set_updates_enabled(enabled)
            self._updates_on = enabled
            # print, not carb.log_info. Info is filtered out of the sim log and
            # whether this camera is costing a render is worth seeing.
            print(
                f"[topview] {self.config.name} rendering "
                f"{'on' if enabled else 'off'} ({self.frames_published} published)",
                flush=True,
            )
        except Exception as e:
            carb.log_warn(f"topview: set_updates_enabled({enabled}) failed: {e}")

    # -- render thread ---------------------------------------------------------

    def _on_drawable_changed(self, event):
        if not self.running or self._texture is None:
            return
        try:
            from omni.kit.renderer.capture import acquire_renderer_capture_interface

            handle = event.payload["result_handle"]
            aov = self._texture.get_aov_info(handle, aov_name=_AOV, include_texture=True)
            resource = aov[0]["texture"]["rp_resource"]
            acquire_renderer_capture_interface().capture_next_frame_rp_resource_callback(
                self._on_frame, resource
            )
        except Exception as e:
            carb.log_warn(f"topview: could not schedule a frame capture: {e}")

    def _on_frame(self, buffer, buffer_size, width, height, image_format):
        import numpy as np

        try:
            pointer = ctypes.pythonapi.PyCapsule_GetPointer(buffer, None)
            if not pointer:
                return
            view = np.ctypeslib.as_array(
                ctypes.cast(pointer, ctypes.POINTER(ctypes.c_uint8)),
                shape=(height, width, 4),
            )
            rgb = view[:, :, 2::-1] if _is_bgra(image_format) else view[:, :, :3]
            # The renderer owns this buffer, it is ours for this call only.
            frame = np.ascontiguousarray(rgb)
        except Exception as e:
            carb.log_warn(f"topview: frame readback failed: {e}")
            return

        if self._warmup_left > 0:
            # Still converging.
            return

        # The panel reads this, off the same render target as the topic, so a
        # preview and a subscriber never cost two cameras. Downsampled and padded
        # to RGBA here and left as an array, because the UI takes one through
        # set_data_array.
        if self._viewers > 0:
            step = max(1, int(frame.shape[1] // _PREVIEW_WIDTH))
            small = frame[::step, ::step]
            rgba = np.empty((small.shape[0], small.shape[1], 4), dtype=np.uint8)
            rgba[:, :, :3] = small
            rgba[:, :, 3] = 255
            self._latest = (rgba, int(small.shape[1]), int(small.shape[0]))

        if self._publisher is None or self.subscriber_count() == 0:
            # Rendered for the preview, so there is nobody to encode it for.
            return
        try:
            self._queue.put_nowait(frame)
        except queue.Full:
            self.frames_dropped += 1

    # -- encoder thread --------------------------------------------------------

    def _encode_loop(self):
        while True:
            frame = self._queue.get()
            if frame is None:
                return
            try:
                payload, fmt = self._encode(frame)
                self._publish(payload, fmt)
            except Exception as e:
                carb.log_warn(f"topview: encode or publish failed: {e}")

    def _publish(self, payload, fmt):
        if self._publisher is None:
            return
        message = self._message_type()
        message.header.frame_id = self.config.frame_id
        if self._node is not None:
            message.header.stamp = self._node.get_clock().now().to_msg()
        message.format = fmt
        message.data = payload
        self._publisher.publish(message)
        self.frames_published += 1


_logged_format = []


def _is_bgra(image_format):
    # Compare on the format name, not enum identity. The enum is re-exported
    # from more than one module and the objects do not always match.
    name = getattr(image_format, "name", None) or str(image_format)
    if not _logged_format:
        _logged_format.append(name)
        print(f"[topview] texture format {name}", flush=True)
    return "BGRA" in name.upper()


def _shot_from(config):
    from .params import Shot

    # Height 0 derives from the footprint, so the stream is not letterboxed.
    return Shot(
        target=config.target,
        cut_z=config.cut_z,
        margin=config.margin,
        resolution=(config.width, config.height),
    )
