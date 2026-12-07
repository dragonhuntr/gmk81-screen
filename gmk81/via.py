"""Zero-permission VIA Raw HID (Usage Page 0xFF60) controller for GMK81 / GMK87.

Works over BOTH Wired USB (0x5055) and 2.4GHz Wireless Dongle (0x5088) on macOS
with no Input Monitoring permission or sudo required (dedicated Interface 1).
Provides instant (<10ms) wireless RGB notification pulses + exact state restoration.
"""

from __future__ import annotations

import dataclasses
import time

from .protocol import GMK81Error, PID_WIRED, PID_WIRELESS, PRODUCT_IDS, VENDOR_ID

USAGE_PAGE_VIA = 0xFF60
USAGE_VIA = 0x0061

VIA_GET_PROTOCOL_VERSION = 0x01
VIA_CUSTOM_SCREEN_CMD = 0x03  # Patched firmware cmd: [0x03, 0x55, <0|1|2>] -> [0x03, 0x55, <slot>, 0xAA]
VIA_CUSTOM_SCREEN_MAGIC = 0x55
VIA_CUSTOM_SCREEN_ACK = 0xAA
VIA_LIGHTING_SET_VALUE = 0x07
VIA_LIGHTING_GET_VALUE = 0x08

LIGHT_BRIGHTNESS = 0x80
LIGHT_EFFECT = 0x81
LIGHT_EFFECT_SPEED = 0x82
LIGHT_COLOR = 0x83  # 2 bytes: hue (0..255), sat (0..255)

# Effect 6 = LIGHT_MODE (solid static color) in ZUOYA GMK VIA JSON
EFFECT_SOLID = 6

# Status -> (QMK Hue 0..255, Sat 0..255)
STATUS_HSV = {
    "done": (85, 255),     # Emerald green
    "info": (140, 255),    # Electric cyan
    "warn": (32, 255),     # Amber
    "error": (0, 255),     # Signal red
    "purple": (195, 255),  # Ultraviolet
}


@dataclasses.dataclass
class VIALightingState:
    brightness: int
    effect: int
    speed: int
    hue: int
    sat: int


class GMK81VIA:
    """VIA Raw HID interface for instant wired & 2.4GHz wireless RGB control."""

    def __init__(self, transport, mode: str = "unknown"):
        self.transport = transport
        self.mode = mode

    @classmethod
    def open(cls, prefer_wired: bool = True) -> "GMK81VIA":
        import hid

        candidates = []
        for pid in PRODUCT_IDS:
            for d in hid.enumerate(VENDOR_ID, pid):
                if d["usage_page"] == USAGE_PAGE_VIA:
                    candidates.append(d)

        if not candidates:
            raise GMK81Error("No GMK81/GMK87 VIA interface (0xFF60) found.")

        candidates.sort(
            key=lambda d: (
                0 if d["product_id"] == (PID_WIRED if prefer_wired else PID_WIRELESS) else 1
            )
        )
        d_info = candidates[0]
        dev = hid.device()
        dev.open_path(d_info["path"])
        mode = "wired" if d_info["product_id"] == PID_WIRED else "2.4GHz"
        return cls(dev, mode=mode)

    def close(self) -> None:
        self.transport.close()

    def __enter__(self) -> "GMK81VIA":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _xfer(self, cmd: int, sub: int = 0, payload: tuple[int, ...] = ()) -> bytes:
        buf = bytes([0x00, cmd, sub, *payload] + [0] * (30 - len(payload)))
        self.transport.write(buf)
        resp = self.transport.read(32, timeout_ms=500)
        if not resp:
            raise GMK81Error(f"VIA command 0x{cmd:02X}/0x{sub:02X} timed out (keyboard asleep?)")
        return bytes(resp)

    def protocol_version(self) -> int:
        r = self._xfer(VIA_GET_PROTOCOL_VERSION)
        return (r[1] << 8) | r[2]

    def set_screen_slot(self, slot: int) -> bool:
        """Flip TFT screen via patched VIA cmd [0x03, 0x55, slot] (~18ms, wired & 2.4GHz).

        Returns True if the patched firmware ACK'd with 0xAA, False if stock firmware.
        """
        if slot not in (0, 1, 2):
            raise ValueError(f"slot must be 0, 1, or 2; got {slot}")
        r = self._xfer(VIA_CUSTOM_SCREEN_CMD, VIA_CUSTOM_SCREEN_MAGIC, (slot,))
        return len(r) >= 4 and r[0] == VIA_CUSTOM_SCREEN_CMD and r[1] == VIA_CUSTOM_SCREEN_MAGIC and r[2] == slot and r[3] == VIA_CUSTOM_SCREEN_ACK

    def get_lighting(self) -> VIALightingState:
        b = self._xfer(VIA_LIGHTING_GET_VALUE, LIGHT_BRIGHTNESS)[2]
        e = self._xfer(VIA_LIGHTING_GET_VALUE, LIGHT_EFFECT)[2]
        s = self._xfer(VIA_LIGHTING_GET_VALUE, LIGHT_EFFECT_SPEED)[2]
        c = self._xfer(VIA_LIGHTING_GET_VALUE, LIGHT_COLOR)
        return VIALightingState(brightness=b, effect=e, speed=s, hue=c[2], sat=c[3])

    def set_lighting(self, state: VIALightingState) -> None:
        self._xfer(VIA_LIGHTING_SET_VALUE, LIGHT_EFFECT, (state.effect,))
        self._xfer(VIA_LIGHTING_SET_VALUE, LIGHT_BRIGHTNESS, (state.brightness,))
        self._xfer(VIA_LIGHTING_SET_VALUE, LIGHT_EFFECT_SPEED, (state.speed,))
        self._xfer(VIA_LIGHTING_SET_VALUE, LIGHT_COLOR, (state.hue, state.sat))

    def flash_alert(self, status: str = "done", duration_s: float = 2.4, pulses: int = 3) -> VIALightingState:
        """Flash keyboard RGB boldly in the status color and restore exact previous state."""
        orig = self.get_lighting()
        hue, sat = STATUS_HSV.get(status, STATUS_HSV["done"])
        try:
            # Switch once to solid mode + alert color, then blink brightness 255 <-> 0
            self.set_lighting(VIALightingState(brightness=255, effect=EFFECT_SOLID, speed=orig.speed, hue=hue, sat=sat))
            on_s = max(0.25, (duration_s / max(1, pulses)) * 0.65)
            off_s = max(0.15, (duration_s / max(1, pulses)) * 0.35)
            for idx in range(max(1, pulses)):
                if idx > 0:
                    self._xfer(VIA_LIGHTING_SET_VALUE, LIGHT_BRIGHTNESS, (255,))
                time.sleep(on_s)
                self._xfer(VIA_LIGHTING_SET_VALUE, LIGHT_BRIGHTNESS, (0,))
                time.sleep(off_s)
        finally:
            self.set_lighting(orig)
        return orig
