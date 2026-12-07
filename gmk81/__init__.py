"""Native USB HID screen controller for Zuoya GMK81 / GMK87 keyboards."""

from .protocol import (
    DISPLAY_HEIGHT,
    DISPLAY_WIDTH,
    FRAME_STRIDE,
    PRODUCT_IDS,
    VENDOR_ID,
    GMK81Config,
    GMK81Device,
    GMK81Error,
    encode_frame_rgb565,
    list_devices,
)

__all__ = [
    "DISPLAY_HEIGHT",
    "DISPLAY_WIDTH",
    "FRAME_STRIDE",
    "GMK81Config",
    "GMK81Device",
    "GMK81Error",
    "PRODUCT_IDS",
    "VENDOR_ID",
    "encode_frame_rgb565",
    "list_devices",
]
