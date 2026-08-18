"""Kit wrapper.

Everything real is in capture.py and stream.py, which import no UI and work with
no Kit window at all.
"""

import carb
import omni.ext

from .params import Shot, StreamConfig

MENU_ROOT = "Tools"
ACTION_CAPTURE = "capture_topview"
ACTION_STREAM = "toggle_topview_stream"
ACTION_DESCRIBE = "describe_topview_bounds"
ACTION_PROFILE = "set_render_profile"

_instance = None


def instance():
    """The live extension, for code outside Kit that wants to drive it."""
    return _instance


class TopViewExtension(omni.ext.IExt):
    def __init__(self):
        # Not only in on_startup, because callers construct this directly for the
        # headless surface and must not get a half-built instance. Per instance
        # rather than on the class, or two of them would share one camera dict.
        super().__init__()
        self._ext_id = ""
        self._cameras = {}
        self._node = None
        self._window = None
        self._menu = None

    def on_startup(self, ext_id):
        global _instance
        _instance = self
        self._ext_id = ext_id
        self._window = None
        self._menu = None
        # No cameras until someone asks. One appearing by itself is a render
        # target nobody chose to spend.
        self._cameras = {}
        self._node = None
        self._register_actions()
        self._register_services()
        self._build_menu()
        profiles = "on" if self.render_profiles_available else "off"
        print(f"[topview] extension up, render profiles {profiles}", flush=True)

    def on_shutdown(self):
        global _instance
        self._deregister_services()
        self.stop_stream()
        if self._menu:
            from omni.kit.menu.utils import remove_menu_items

            remove_menu_items(self._menu, MENU_ROOT)
            self._menu = None
        if self._window is not None:
            self._window.destroy()
            self._window = None
        try:
            import omni.kit.actions.core as actions

            actions.get_action_registry().deregister_all_actions_for_extension(
                self._ext_id
            )
        except Exception as e:
            carb.log_warn(f"topview: action deregistration failed: {e}")
        _instance = None

    # -- the HTTP surface -------------------------------------------------------

    def _register_services(self):
        """Hang our routes off Kit's server. No-op without the services exts."""
        try:
            from . import services

            # Kept, it is a live subscription until those extensions load.
            self._services_sub = services.register_when_available(self)
        except Exception as e:
            carb.log_warn(f"topview: no http surface ({e})")

    def _deregister_services(self):
        try:
            from . import services

            self._services_sub = None
            services.deregister()
        except Exception as e:
            carb.log_warn(f"topview: http teardown failed: {e}")

    # -- the headless surface ---------------------------------------------------

    async def capture_still_async(self, **overrides):
        """One capture, with the camera to itself.

        Still and feed are one camera at two resolutions, and two targets this
        size do not fit beside a livestream. The feed gives its up for the
        duration and takes it back on the next tick.
        """
        from . import capture

        # Every camera gives its target up, not only the one being captured.
        # They all draw the same stage and the still wants the memory.
        suspended = []
        for name, camera in self._cameras.items():
            if await camera.suspend():
                suspended.append(name)
        try:
            return await capture.capture_async(Shot.from_settings(**overrides))
        finally:
            for camera in self._cameras.values():
                camera.resume()
            if suspended:
                print(
                    f"[topview] handing the camera back to {', '.join(suspended)}",
                    flush=True,
                )

    def capture_still_soon(self, on_done=None, **overrides):
        """Start a capture and return at once. Use this from the UI thread.

        The blocking variant pumps the app from inside the caller's callback,
        which re-enters the update loop and freezes everything until it lands.
        """
        import omni.kit.async_engine

        async def run():
            result = await self.capture_still_async(**overrides)
            if on_done is not None:
                on_done(*result)
            return result

        return omni.kit.async_engine.run_coroutine(run())

    def capture_still(self, **overrides):
        """Blocking, for a caller that owns the main loop.

        A headless script stepping the world itself. Never from the UI.
        """
        from . import frames

        return frames.blocking(self.capture_still_async(**overrides))

    def describe_bounds(self, target=None):
        from . import framing

        text = framing.describe(target or Shot.from_settings().target)
        print(text, flush=True)
        return text

    def set_render_profile(self, profile):
        """Main loop only, the presets touch the renderer and the stage."""
        from . import render_profiles

        return render_profiles.apply(profile)

    def render_profile(self):
        from . import render_profiles

        return render_profiles.active()

    @property
    def render_profiles_available(self):
        from . import render_profiles

        return render_profiles.available()

    def set_node(self, node):
        """The ROS node cameras publish on. Held for cameras added later."""
        self._node = node
        return self

    def start_stream(self, node=None, name="topview", **overrides):
        """Advertise a camera's feed. Nothing renders until something subscribes.

        Idempotent per name. A second call returns the existing camera.
        """
        from . import stream

        if name not in self._cameras:
            config = StreamConfig.from_settings(name=name, **overrides)
            self._cameras[name] = stream.TopViewStream(config)
        self._cameras[name].arm(node=node or self._node)
        return self._cameras[name]

    def add_camera(self, name, node=None, **overrides):
        """Another camera. Prim, texture and topic all follow the name."""
        if not name or name in self._cameras:
            return self._cameras.get(name)
        return self.start_stream(node=node, name=name, **overrides)

    def remove_camera(self, name):
        camera = self._cameras.pop(name, None)
        if camera is not None:
            camera.stop()
        return camera is not None

    def cameras(self):
        """Every camera by name, in insertion order."""
        return dict(self._cameras)

    def camera(self, name="topview"):
        return self._cameras.get(name)

    def stop_stream(self, name=None):
        """One camera, or all of them when no name is given."""
        for key, camera in list(self._cameras.items()):
            if name is None or key == name:
                camera.stop()

    def toggle_stream(self, name="topview"):
        # Arms or disarms. Whether it renders is not a toggle, that follows the
        # subscriber count.
        camera = self._cameras.get(name)
        if camera is not None and camera.armed:
            self.stop_stream(name)
        else:
            self.start_stream(name=name)

    @property
    def stream(self):
        """The first camera, for callers that only ever knew about one."""
        return next(iter(self._cameras.values()), None)

    def _register_actions(self):
        try:
            import omni.kit.actions.core as actions
        except ImportError as e:
            carb.log_warn(f"topview: no action registry ({e})")
            return
        registry = actions.get_action_registry()
        registry.register_action(
            self._ext_id,
            ACTION_CAPTURE,
            self.capture_still_soon,
            display_name="Top View: capture still",
            description="Write a top-down capture of the floor.",
            tag="Top View",
        )
        registry.register_action(
            self._ext_id,
            ACTION_STREAM,
            lambda: self.toggle_stream(),
            display_name="Top View: toggle live stream",
            description="Start or stop the topview stream.",
            tag="Top View",
        )
        registry.register_action(
            self._ext_id,
            ACTION_DESCRIBE,
            self.describe_bounds,
            display_name="Top View: describe bounds",
            description="Log world bounds of a prim and its children.",
            tag="Top View",
        )
        if self.render_profiles_available:
            registry.register_action(
                self._ext_id,
                ACTION_PROFILE,
                self.set_render_profile,
                display_name="Top View: set render profile",
                description="Switch the RTX preset: full, balanced, fast or fastest.",
                tag="Top View",
            )

    # -- the UI surface, built lazily so a headless run pays nothing -----------

    def _build_menu(self):
        try:
            from omni.kit.menu.utils import MenuItemDescription, add_menu_items
        except ImportError as e:
            carb.log_info(f"topview: no menu ({e})")
            return
        # Isaac's make_menu_item_description takes no ticked_fn, so its entry
        # can never show whether the panel is open. Every other window ticks.
        self._menu = [
            MenuItemDescription(
                name="Top View Camera",
                onclick_fn=self._toggle_window,
                ticked=True,
                ticked_fn=self._window_visible,
            )
        ]
        add_menu_items(self._menu, MENU_ROOT)

    def _window_visible(self):
        return self._window is not None and self._window.visible

    def _refresh_menu(self):
        try:
            from omni.kit.menu.utils import refresh_menu_items

            refresh_menu_items(MENU_ROOT)
        except Exception as e:
            carb.log_verbose(f"topview: menu refresh skipped: {e}")

    def _toggle_window(self):
        # The tick makes this a toggle. An entry showing a state you cannot
        # clear is worse than no state at all.
        if self._window_visible():
            self._window.visible = False
        else:
            self._open_window()
        self._refresh_menu()

    def _open_window(self):
        from .window import TopViewWindow

        if self._window is None:
            self._window = TopViewWindow(self)
            # Closing from the window's X has to move the tick too.
            self._window.set_visibility_changed_fn(lambda _v: self._refresh_menu())
        self._window.visible = True
        self._refresh_menu()
