"""The Isaac Sim panel. Imported only when the menu item is clicked.

Built from Isaac's own widgets (see ui_kit) so it sits in the application rather
than on top of it.

Arranged around one camera at a time. The table says which exist and which is
selected, and everything below belongs to that one. Framing sets what it looks at,
the preview shows what it sees, and the controls below produce a feed or a still.
"""

import re

import carb
import omni.ui as ui

from . import camera_table, render_profiles, ui_kit
from .params import Shot, StreamConfig

_ROW_HEIGHT = 22
# A name becomes a topic and a prim path, neither of which can hold a space.
# Rejected at the field so the rule is visible before it is broken.
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class TopViewWindow:
    def __init__(self, ext):
        self._ext = ext
        self._rebuild_sub = None
        self._fields = {}
        self._provider = None
        self._preview = None
        self._preview_sub = None
        self._preview_tick = 0
        self._preview_last = None
        self._preview_note = None
        self._on_visible_changed = None
        self._selected = None
        self._target = None

        self._window = ui.Window("Top View Camera", width=520, height=740, visible=False)
        self._window.set_visibility_changed_fn(self._on_visibility)
        with self._window.frame, ui.ScrollingFrame():
            with ui.VStack(spacing=8, height=0):
                # No chevron. Collapsing this would hide the selection that
                # everything below it follows.
                ui.Label("Cameras", style={"font_size": 16})
                self._cameras_container = ui.VStack(spacing=4, height=0)
                self._build_camera_table()

                self._framing_frame = ui_kit.frame("Framing")
                with self._framing_frame:
                    self._framing_container = ui.VStack(spacing=6, height=0)
                self._build_framing()

                self._preview_frame = ui_kit.frame("Preview")
                with self._preview_frame:
                    self._preview_container = ui.VStack(height=300)
                # A collapsed preview is not watching, and an unwatched
                # camera should not hold a render target.
                self._preview_frame.set_collapsed_changed_fn(self._on_collapsed)

                self._feed_frame = ui_kit.frame("Feed")
                with self._feed_frame:
                    self._feed_container = ui.VStack(spacing=6, height=0)
                self._build_feed()

                self._capture_frame = ui_kit.frame("Capture")
                with self._capture_frame:
                    self._capture_container = ui.VStack(spacing=6, height=0)
                self._build_capture()

                self._render_frame = ui_kit.frame("Render")
                with self._render_frame:
                    self._render_container = ui.VStack(spacing=6, height=0)
                self._build_render()

    # -- cameras ---------------------------------------------------------------

    def _build_camera_table(self):
        """A TreeView over the extension's cameras.

        Built once. Adding or removing a camera changes the model and the table
        follows. Rebuilding it from inside its own button made rows fail to appear.
        """
        self._model = camera_table.CameraModel(self._ext)
        self._delegate = camera_table.CameraDelegate(self._remove)

        with self._cameras_container:
            self._table = ui.TreeView(
                self._model,
                delegate=self._delegate,
                root_visible=False,
                header_visible=True,
                columns_resizable=True,
                column_widths=[ui.Fraction(1), ui.Fraction(2), ui.Pixel(110)],
                # Grows with its contents rather than reserving empty rows.
                height=self._table_height(),
            )
            self._table.set_selection_changed_fn(self._on_selection)

            with ui.HStack(height=_ROW_HEIGHT + 6, spacing=6):
                self._new_name = ui.StringField(width=150)
                self._new_name.model.set_value("")
                ui.Label(
                    "its prim and topic follow the name",
                    style={"color": 0xFF96827C},
                )
                # Pushes Add to the right edge of the row.
                ui.Spacer()
                self._add_button = ui.Button(
                    "Add", width=70, clicked_fn=self._add, enabled=False
                )
                # No usable name means no topic and no prim.
                self._new_name.model.add_value_changed_fn(self._on_name_typed)

            # Under the row it is about, not squeezed into it.
            self._name_hint = ui.Label("", height=0, style={"color": 0xFFFF7043})

        # The state column is live, so poll it.
        import omni.kit.app

        self._table_sub = (
            omni.kit.app.get_app()
            .get_update_event_stream()
            .create_subscription_to_pop(self._refresh_table, name="topview table")
        )

    def _on_name_typed(self, model):
        name = model.get_value_as_string().strip()
        ok = bool(_NAME.match(name)) and name not in self._ext.cameras()
        self._add_button.enabled = ok
        if not name:
            self._name_hint.text = ""
        elif not _NAME.match(name):
            self._name_hint.text = "letters, digits and underscores only"
        elif name in self._ext.cameras():
            self._name_hint.text = "already exists"
        else:
            self._name_hint.text = ""

    def _table_height(self):
        # Header plus one row each. An empty table is a header, not a blank row
        # waiting to be filled.
        rows = len(self._ext.cameras())
        return ui.Pixel(_ROW_HEIGHT * (rows + 1) + 6)

    def _refresh_table(self, _event):
        self._table_tick = (getattr(self, "_table_tick", 0) + 1) % 30
        if self._table_tick:
            return
        self._model.refresh()
        # Adding a camera makes the table one row taller, nothing else does.
        wanted = self._table_height()
        if self._table.height != wanted:
            self._table.height = wanted
        # The feed state is live too. Built once, it would still read "waiting
        # for a subscriber" while the preview above it is the subscriber.
        self._build_feed()

    def _on_selection(self, items):
        if items:
            self._show(items[0].name)

    def _show(self, name):
        """Point the whole panel below the table at one camera."""
        if name == self._selected:
            return
        self._drop_preview()
        self._selected = name
        self._load_framing()
        self._build_feed()
        self._build_preview()

    def _select(self, name):
        """Select through the table's model, so highlight and panel agree.

        Assigning selection does not fire the changed handler, which is for
        clicks, so the panel is pointed at the camera here too. Without it a new
        camera highlighted a row while the preview read "no camera selected".
        """
        item = self._model.item(name)
        if item is not None:
            self._table.selection = [item]
        self._show(name)

    def _add(self):
        name = self._new_name.model.get_value_as_string().strip()
        if not _NAME.match(name):
            carb.log_warn(
                f"topview: '{name}' cannot be a camera name. It becomes a topic "
                "and a prim path, so letters, digits and underscores only."
            )
            return
        if name in self._ext.cameras():
            carb.log_warn(f"topview: {name} already exists")
            return
        try:
            camera = self._ext.add_camera(name, **self._framing_overrides())
        except Exception as e:
            # An exception escaping a click handler leaves the panel looking as
            # if it ignored you.
            carb.log_error(f"topview: could not add {name}: {e}")
            return

        self._new_name.model.set_value("")
        self._name_hint.text = ""
        self._add_button.enabled = False
        self._model.refresh()
        self._table.height = self._table_height()
        self._select(name)
        carb.log_info(f"topview: added {name} on {camera.config.resolved_topic}")

    def _remove(self, name):
        if name == self._selected:
            self._drop_preview()
            self._selected = None
        self._ext.remove_camera(name)
        self._model.refresh()
        carb.log_info(f"topview: removed {name}")
        self._build_feed()
        self._build_preview()

    # -- framing ---------------------------------------------------------------

    def _build_framing(self):
        shot = Shot.from_settings()
        self._framing_container.clear()
        with self._framing_container:
            self._target = self._prim_picker(shot.target)
            self._fields["cut_z"] = ui_kit.number(
                "Camera height",
                shot.cut_z,
                tooltip="World z the camera looks down from. Below the roof "
                "trusses and above the racking.",
                minimum=0.0,
                maximum=60.0,
                step=0.1,
            )
            self._fields["cut_z"].add_value_changed_fn(lambda _m: self._reframe())
            self._fields["pixels_per_metre"] = ui_kit.number(
                "Pixels per metre",
                shot.pixels_per_metre,
                tooltip="Resolution of the still. 25 gives about 4 cm per pixel "
                "over this floor.",
                minimum=1.0,
                maximum=100.0,
                step=0.5,
            )
            self._fields["film_iso"] = ui_kit.number(
                "Film ISO",
                shot.film_iso,
                tooltip="Exposure. Raise it if the image comes out dark.",
                minimum=25.0,
                maximum=6400.0,
                step=25.0,
            )
            self._fields["warmup_frames"] = ui_kit.whole(
                "Warmup frames",
                shot.warmup_frames,
                tooltip="Frames rendered before a still is taken, so the image "
                "has converged.",
                minimum=0,
                maximum=500,
            )

    def _load_framing(self):
        """Show the selected camera's framing, not the last one's."""
        camera = self._ext.camera(self._selected) if self._selected else None
        if camera is None:
            return
        if camera.config.cut_z is not None:
            self._fields["cut_z"].set_value(float(camera.config.cut_z))
        if self._target is not None and camera.config.target:
            try:
                self._target.set_value(camera.config.target)
            except Exception:
                # Isaac's picker has no setter in every version, the field just
                # keeps what is in it.
                pass

    def _prim_picker(self, default):
        """Isaac's stage picker, so a target is chosen rather than typed."""
        try:
            from isaacsim.gui.components.widgets import SelectPrimWidget

            return SelectPrimWidget(
                label="Target prim",
                default=default,
                tooltip="The prim whose world bounds the camera is framed to.",
            )
        except ImportError as e:
            # Without it this is a hand-typed prim path, and a mistyped one
            # fails as "nothing to frame" much later.
            carb.log_warn(f"topview: no stage picker available ({e})")
            model = ui_kit.text("Target prim", default)
            return _PlainPath(model)

    def _framing_overrides(self):
        return {
            "target": self._target.get_value(),
            "cut_z": self._fields["cut_z"].get_value_as_float(),
        }

    def _shot_overrides(self):
        return {
            "target": self._target.get_value(),
            "output": self._output_path(),
            "cut_z": self._fields["cut_z"].get_value_as_float(),
            "pixels_per_metre": self._fields["pixels_per_metre"].get_value_as_float(),
            "warmup_frames": self._fields["warmup_frames"].get_value_as_int(),
            "film_iso": self._fields["film_iso"].get_value_as_float(),
        }

    # -- feed ------------------------------------------------------------------

    def _build_feed(self):
        """One control that says what it will do, rather than a toggle."""
        self._feed_container.clear()
        camera = self._ext.camera(self._selected) if self._selected else None
        with self._feed_container:
            if camera is None:
                ui.Label("no camera selected", style={"color": 0xFF7C8296})
                return

            with ui_kit.row("State"):
                if camera.running:
                    count = camera.subscriber_count()
                    ui.Label(
                        f"rendering, {count} subscriber{'' if count == 1 else 's'}, "
                        f"{camera.frames_published} published",
                        style={"color": 0xFF2BE06B},
                    )
                elif camera.armed:
                    ui.Label(
                        "armed, waiting for a subscriber",
                        style={"color": 0xFFFFB020},
                    )
                else:
                    ui.Label("idle", style={"color": 0xFF7C8296})

            with ui_kit.row("Topic"):
                ui.Label(camera.config.resolved_topic, style={"color": 0xFF7C8296})

            ui_kit.action(
                "Disarm" if camera.armed else "Arm",
                self._toggle_feed,
                tooltip="Advertises or withdraws the topic. Rendering follows the "
                "subscribers either way.",
            )

    def _toggle_feed(self):
        if not self._selected:
            return
        self._ext.toggle_stream(self._selected)
        self._model.refresh()
        self._build_feed()

    # -- capture ---------------------------------------------------------------

    def _build_capture(self):
        """The still and where it goes. The only thing here that writes a file."""
        self._capture_container.clear()
        shot = Shot.from_settings()
        with self._capture_container:
            # One row. A separate labelled row for the button would repeat what
            # the section is called.
            with ui.HStack(height=_ROW_HEIGHT + 6, spacing=8):
                kit = ui_kit.isaac()
                if kit is not None:
                    # Isaac's picker, so the destination is chosen not typed.
                    self._fields["output"] = ui_kit.model_of(
                        kit.str_builder(
                            label="Save to",
                            default_val=str(shot.output),
                            tooltip="Where the still is written. A sidecar with "
                            "its world extent is written beside it.",
                            use_folder_picker=True,
                            folder_dialog_title="Where to save the still",
                            folder_button_title="Select folder",
                        )
                    )
                else:
                    self._fields["output"] = ui_kit.text("Save to", shot.output)

                self._capture_button = ui.Button(
                    "Capture",
                    width=110,
                    clicked_fn=self._capture,
                    tooltip="Full resolution, georeferenced by a sidecar so it can "
                    "be traced over. Takes the camera for the duration.",
                )

    # -- render ----------------------------------------------------------------

    def _build_render(self):
        """The RTX preset. It belongs to the renderer, not to a camera.

        A capture forces its own and restores this one, so what is set here is
        what interactive work looks like.
        """
        self._render_container.clear()
        with self._render_container:
            if not self._ext.render_profiles_available:
                # Off by setting, so say so rather than show a control that
                # silently refuses.
                ui.Label(
                    "render profiles are off for this application",
                    style={"color": 0xFF7C8296},
                )
                return

            self._fields["profile"] = ui_kit.choice(
                "Profile",
                list(render_profiles.PROFILES),
                tooltip="full and balanced path trace at four and three bounces, "
                "fast at two, and fastest drops to flat shading for physics work.",
                on_changed=self._set_profile,
            )
            active = self._ext.render_profile()
            if active in render_profiles.PROFILES:
                self._fields["profile"].get_item_value_model().set_value(
                    render_profiles.PROFILES.index(active)
                )

    def _set_profile(self, profile):
        ok, message = self._ext.set_render_profile(profile)
        if not ok:
            carb.log_warn(f"topview: {message}")

    def _output_path(self):
        # A folder picker gives a folder and a still needs a file, so complete a
        # directory with the camera's name.
        import os

        value = self._fields["output"].get_value_as_string().strip()
        if not value:
            value = "/tmp/topview"
        if os.path.isdir(value) or not os.path.splitext(value)[1]:
            return os.path.join(value, f"{self._selected or 'topview'}.png")
        return value

    def _capture(self):
        if not self._selected:
            carb.log_warn("topview: add a camera before capturing")
            return

        # The button says what is happening, rather than prose elsewhere.
        self._capture_button.text = "Capturing..."
        self._capture_button.enabled = False

        def done(ok, message, _info):
            self._capture_button.text = "Capture"
            self._capture_button.enabled = True
            if ok:
                carb.log_info(f"topview: {message}")
            else:
                carb.log_error(f"topview: capture failed: {message}")

        # Scheduled, not run here. This is the UI thread and the capture needs
        # frames drawn while it works.
        self._ext.capture_still_soon(on_done=done, **self._shot_overrides())

    # -- preview ---------------------------------------------------------------

    def _on_collapsed(self, collapsed):
        if collapsed:
            self._drop_preview()
        else:
            self._build_preview()

    def _build_preview(self):
        """What the selected camera sees, at panel width.

        Not a second viewport. Opening the panel asks the camera to run the same
        way a subscriber does, so the preview costs no extra render target.
        """
        if self._preview_frame.collapsed:
            return
        if self._preview is not None or not self._selected:
            if not self._selected:
                self._preview_container.clear()
                with self._preview_container:
                    ui.Label("no camera selected", style={"color": 0xFF7C8296})
            return
        try:
            import omni.kit.app

            camera = self._ext.camera(self._selected)
            if camera is None:
                return
            # Looking is not publishing. This asks for the render target the way
            # a subscriber does and leaves the topic alone.
            camera.add_viewer()

            self._preview_container.clear()
            with self._preview_container:
                self._provider = ui.ByteImageProvider()
                self._preview = ui.ImageWithProvider(
                    self._provider,
                    width=ui.Fraction(1),
                    height=ui.Fraction(1),
                    fill_policy=ui.IwpFillPolicy.IWP_PRESERVE_ASPECT_FIT,
                )
                # A blank rectangle cannot say whether it is starting or broken.
                self._preview_note = ui.Label(
                    "waiting for the first frame",
                    height=18,
                    alignment=ui.Alignment.CENTER,
                    style={"color": 0xFF7C8296},
                )
            self._preview_tick = 0
            self._preview_last = None
            # Pulled on the update stream, not pushed from the render thread.
            # The provider is UI and has to be touched from here.
            self._preview_sub = (
                omni.kit.app.get_app()
                .get_update_event_stream()
                .create_subscription_to_pop(self._pull_frame, name="topview preview")
            )
        except Exception as e:  # a preview must never take the panel with it
            self._preview = None
            self._preview_container.clear()
            with self._preview_container:
                ui.Label(f"no preview: {e}", word_wrap=True)

    def _pull_frame(self, _event):
        camera = self._ext.camera(self._selected) if self._selected else None
        if camera is None or self._provider is None:
            return
        # A few times a second is enough to judge framing, and each update
        # copies the frame through a Python list.
        self._preview_tick = (self._preview_tick + 1) % 6
        if self._preview_tick:
            return
        frame = camera.latest_frame()
        # Identity, not equality. Comparing two arrays gives an array of
        # booleans rather than an answer.
        if frame is None or frame is self._preview_last:
            return
        self._preview_last = frame
        if self._preview_note is not None:
            self._preview_note.visible = False
            self._preview_note = None
        data, width, height = frame
        # set_data_array, not set_bytes_data. The latter wants a Python sequence
        # and rejects both bytes and arrays, which left the preview blank while
        # the camera behind it rendered fine.
        self._provider.set_data_array(data, [width, height])

    def _drop_preview(self):
        if self._preview is None:
            return
        camera = self._ext.camera(self._selected) if self._selected else None
        if camera is not None:
            camera.remove_viewer()
        self._preview_sub = None
        self._provider = None
        self._preview = None
        self._preview_note = None
        self._preview_container.clear()

    def _reframe(self):
        # The camera prim comes from the target and the height, so a change to
        # either rebuilds it and the preview follows.
        if not self._selected:
            return
        try:
            from . import framing

            config = StreamConfig.from_settings(name=self._selected)
            framing.ensure_camera(
                framing.frame(Shot.from_settings(**self._shot_overrides())),
                config.camera_path,
            )
        except Exception:
            pass

    # -- window ----------------------------------------------------------------

    def set_visibility_changed_fn(self, callback):
        """So the menu tick follows the window's close button too."""
        self._on_visible_changed = callback

    def _on_visibility(self, value):
        """Every route in and out of the panel ends here.

        Setting `visible` is one, the window's X is the other and it skips the
        property. Hanging teardown off the property alone left a camera rendering
        behind a closed panel.
        """
        if value:
            self._model.refresh()
            # Open on a camera rather than on "no camera selected".
            if self._selected is None:
                names = list(self._ext.cameras())
                if names:
                    self._select(names[0])
            self._build_feed()
            self._build_preview()
        else:
            self._drop_preview()
        if self._on_visible_changed is not None:
            self._on_visible_changed(value)

    @property
    def visible(self):
        return self._window.visible

    @visible.setter
    def visible(self, value):
        # _on_visibility does the work, the window calls it either way.
        self._window.visible = value

    def destroy(self):
        self._drop_preview()
        # An update subscription outlives the window that made it, so a panel
        # torn down by a reload would keep polling a dead extension once per
        # frame, forever, filling the log. This is the only place to drop them.
        self._table_sub = None
        self._preview_sub = None
        if self._target is not None:
            self._target.destroy()
        self._window.destroy()
        self._window = None


class _PlainPath:
    """Same get_value/destroy shape as SelectPrimWidget, over a bare model."""

    def __init__(self, model):
        self._model = model

    def get_value(self):
        return self._model.get_value_as_string()

    def set_value(self, value):
        self._model.set_value(str(value))

    def destroy(self):
        self._model = None
