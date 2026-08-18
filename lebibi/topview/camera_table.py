"""The camera list: a TreeView over an AbstractItemModel.

Model-driven, so adding a camera cannot leave stale rows on screen. Rebuilding a
widget tree inside the click handler of a button that lives in it does.

Columns: name, topic, state.
"""

import omni.ui as ui

_STATE_COLOURS = {
    "rendering": 0xFF6BE02B,
    "armed": 0xFF20B0FF,
    "idle": 0xFF96827C,
}


class CameraItem(ui.AbstractItem):
    def __init__(self, name, camera):
        super().__init__()
        self.name = name
        self.camera = camera
        self.name_model = ui.SimpleStringModel(name)
        self.topic_model = ui.SimpleStringModel(camera.config.resolved_topic)
        self.state_model = ui.SimpleStringModel(self.state)

    @property
    def state(self):
        if self.camera.running:
            return "rendering"
        return "armed" if self.camera.armed else "idle"

    def refresh(self):
        # Only the state changes while a camera exists. Name and topic are what
        # a camera is.
        if self.state_model.as_string != self.state:
            self.state_model.set_value(self.state)


class CameraModel(ui.AbstractItemModel):
    """The extension's cameras, as rows."""

    def __init__(self, ext):
        super().__init__()
        self._ext = ext
        self._items = []
        self.refresh()

    def refresh(self):
        """Rebuild rows, keeping existing ones so selection survives."""
        cameras = self._ext.cameras()
        existing = {item.name: item for item in self._items}
        rebuilt = []
        for name, camera in cameras.items():
            item = existing.get(name)
            if item is None or item.camera is not camera:
                item = CameraItem(name, camera)
            item.refresh()
            rebuilt.append(item)

        changed = [i.name for i in rebuilt] != [i.name for i in self._items]
        self._items = rebuilt
        if changed:
            # Makes the TreeView ask for children again, which is how a new row
            # appears without anyone touching a widget.
            self._item_changed(None)

    def item(self, name):
        for item in self._items:
            if item.name == name:
                return item
        return None

    def get_item_children(self, item):
        return [] if item is not None else self._items

    def get_item_value_model_count(self, item):
        return 3

    def get_item_value_model(self, item, column_id):
        if item is None:
            return None
        return (item.name_model, item.topic_model, item.state_model)[column_id]


class CameraDelegate(ui.AbstractItemDelegate):
    # The state cell is coloured, because which cameras cost a render target is
    # the question this table exists to answer.

    def __init__(self, on_remove):
        super().__init__()
        self._on_remove = on_remove

    def build_header(self, column_id=0):
        ui.Label(("Camera", "Topic", "State")[column_id], style={"color": 0xFFA6869E})

    def build_widget(self, model, item, column_id=0, level=0, expanded=False):
        value = model.get_item_value_model(item, column_id)
        if column_id == 2:
            with ui.HStack(spacing=4):
                ui.Label(
                    value.as_string,
                    style={"color": _STATE_COLOURS.get(value.as_string, 0xFF96827C)},
                )
                ui.Button(
                    "x",
                    width=20,
                    clicked_fn=lambda name=item.name: self._on_remove(name),
                    tooltip=f"Remove {item.name} and free its render target",
                )
            return
        ui.Label(value.as_string)
