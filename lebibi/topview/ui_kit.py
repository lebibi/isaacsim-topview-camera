"""Isaac's own widgets, and the fallback for when they are absent.

Built from `isaacsim.gui.components.ui_utils` so the panels match every other
Isaac extension. Degrades to plain omni.ui when those helpers are missing, so this
still loads in a Kit with no Isaac layer.
"""

import contextlib

import omni.ui as ui


def isaac():
    try:
        from isaacsim.gui.components import ui_utils

        return ui_utils
    except ImportError:
        return None


def label_width():
    # Isaac's builders take this from the property window's template. A row built
    # by hand with its own width sits a few pixels off from the one above it.
    try:
        from omni.kit.window.property.templates import LABEL_WIDTH

        return LABEL_WIDTH
    except ImportError:
        return 160


@contextlib.contextmanager
def row(label, tooltip=""):
    """An Isaac-shaped form row for content that is not one of its widgets.

    Used as `with row("State"): ui.Label(...)`.
    """
    with ui.HStack(height=22, spacing=6):
        ui.Label(
            label,
            width=label_width(),
            alignment=ui.Alignment.LEFT_CENTER,
            tooltip=tooltip,
        )
        yield


def style():
    try:
        from isaacsim.gui.components.style import get_style

        return get_style()
    except ImportError:
        return None


def model_of(built):
    # Isaac's builders return a model, plain widgets own one. Callers store
    # models, so accept both.
    return getattr(built, "model", built)


def frame(title, collapsed=False):
    """A collapsible section in Isaac's own style."""
    kwargs = {"title": title, "collapsed": collapsed, "height": 0}
    theme = style()
    if theme is not None:
        kwargs["style"] = theme
        kwargs["horizontal_clipping"] = True
    return ui.CollapsableFrame(**kwargs)


def text(label, value, tooltip="", on_changed=None):
    kit = isaac()
    if kit is not None:
        return model_of(
            kit.str_builder(label=label, default_val=str(value), tooltip=tooltip)
        )
    with ui.HStack(height=22, spacing=6):
        ui.Label(label, width=label_width())
        field = ui.StringField()
        field.model.set_value(str(value))
    return field.model


def number(label, value, tooltip="", minimum=-1e6, maximum=1e6, step=0.1):
    kit = isaac()
    if kit is not None:
        return model_of(
            kit.float_builder(
                label=label,
                default_val=float(value),
                tooltip=tooltip,
                min=minimum,
                max=maximum,
                step=step,
            )
        )
    with ui.HStack(height=22, spacing=6):
        ui.Label(label, width=label_width())
        field = ui.FloatDrag(min=minimum, max=maximum, step=step)
        field.model.set_value(float(value))
    return field.model


def whole(label, value, tooltip="", minimum=0, maximum=100000):
    kit = isaac()
    if kit is not None:
        return model_of(
            kit.int_builder(
                label=label,
                default_val=int(value),
                tooltip=tooltip,
                min=minimum,
                max=maximum,
            )
        )
    with ui.HStack(height=22, spacing=6):
        ui.Label(label, width=label_width())
        field = ui.IntField()
        field.model.set_value(int(value))
    return field.model


def choice(label, options, tooltip="", on_changed=None):
    kit = isaac()
    if kit is not None:
        return kit.dropdown_builder(
            label=label, items=list(options), tooltip=tooltip, on_clicked_fn=on_changed
        )
    with ui.HStack(height=22, spacing=6):
        ui.Label(label, width=label_width())
        combo = ui.ComboBox(0, *options)
    return combo.model


def button(label, text_, on_clicked, tooltip=""):
    kit = isaac()
    if kit is not None:
        return kit.btn_builder(
            label=label, text=text_, on_clicked_fn=on_clicked, tooltip=tooltip
        )
    with ui.HStack(height=24, spacing=6):
        ui.Label(label, width=label_width())
        return ui.Button(text_, clicked_fn=on_clicked)


def action(text_, on_clicked, tooltip="", enabled=True):
    # Not a form row. A button is not a field, and a label column would leave it
    # floating with empty space to its left.
    return ui.Button(
        text_, height=26, clicked_fn=on_clicked, tooltip=tooltip, enabled=enabled
    )
