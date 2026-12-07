"""Low-level USB HID protocol driver for Zuoya GMK81 / GMK87 TFT screens.

Protocol summary (reverse-engineered from official GMK81/GMK87 Image Custom Tool):
- VID: 0x320F (Telink / Evision)
- PID: 0x5055 (Wired USB, dedicated interface 3, Usage Page 0xFF1C)
       0x5088 (2.4GHz dongle, composite interface 2, Usage Page 0xFF1C)
- Report format: 64-byte HID report, Report ID 0x04
  byte[0]     = 0x04 (Report ID)
  byte[1..2]  = 16-bit LE checksum = sum(byte[3..63]) & 0xFFFF
  byte[3]     = command_id
  byte[4]     = payload length (0..56)
  byte[5..7]  = 24-bit LE offset/position
  byte[8..63] = payload (up to 56 bytes)
- Screen: 240x135 RGB565 big-endian; each frame padded to 32KB boundary (65,536 bytes).
- Memory: 2 slots laid out contiguously: [slot1_frames..., slot2_frames...].
- Display modes (config byte 33): 0 = default clock/status, 1 = Slot 1, 2 = Slot 2.
"""

from __future__ import annotations

import ctypes
import dataclasses
import datetime as dt
import struct
import sys
import time
from pathlib import Path
from typing import Callable, Iterable, Protocol

from PIL import Image

VENDOR_ID = 0x320F
PID_WIRED = 0x5055
PID_WIRELESS = 0x5088
PRODUCT_IDS = (PID_WIRED, PID_WIRELESS)

USAGE_PAGE_CONFIG = 0xFF1C
USAGE_CONFIG = 0x0092
REPORT_ID = 0x04
PACKET_SIZE = 64
MAX_PAYLOAD = 56

DISPLAY_WIDTH = 240
DISPLAY_HEIGHT = 135
FRAME_RAW_BYTES = DISPLAY_WIDTH * DISPLAY_HEIGHT * 2  # 64,800 bytes
FRAME_STRIDE = (FRAME_RAW_BYTES + 0x7FFF) & ~0x7FFF  # 65,536 bytes (32KB aligned)
MAX_TOTAL_FRAMES = 90

# Config buffer (48 bytes) offsets
OFF_UNDERGLOW_EFFECT = 1
OFF_UNDERGLOW_BRIGHTNESS = 2
OFF_UNDERGLOW_SPEED = 3
OFF_UNDERGLOW_ORIENTATION = 4
OFF_UNDERGLOW_RAINBOW = 5
OFF_UNDERGLOW_R = 6
OFF_UNDERGLOW_G = 7
OFF_UNDERGLOW_B = 8
OFF_WINLOCK = 21
OFF_LED_MODE = 28
OFF_LED_SATURATION = 29
OFF_LED_RAINBOW = 31
OFF_LED_COLOR = 32
OFF_SHOW_IMAGE = 33
OFF_SLOT1_FRAMES = 34
OFF_DATE_START = 35  # sec, min, hr, dow, day, mon, yr (7 bytes)
OFF_FRAME_DELAY = 43  # uint16 LE (ms, min 60)
OFF_SLOT2_FRAMES = 46

# Command IDs
CMD_INIT = 0x01
CMD_COMMIT = 0x02
CMD_PREP_READ = 0x03
CMD_READ_CFG = 0x05
CMD_WRITE_CFG = 0x06
CMD_FRAME_DATA = 0x21
CMD_UPLOAD_READY = 0x23

# Default config baseline (from reference.py) if device config read is unavailable
DEFAULT_CONFIG_HEX = (
    "000809020001ffffff0000000000000000000000ff000000000000ff000902ff"
    "00000155431502141025002c01000400"
)

CACHE_DIR = Path.home() / ".cache" / "gmk81"


class GMK81Error(RuntimeError):
    """Raised when communicating with or locating the GMK81 fails."""


class HIDTransport(Protocol):
    """Minimal HID device interface (satisfied by hidapi.device and test mocks)."""

    def write(self, data: bytes | list[int]) -> int: ...
    def read(self, max_length: int, timeout_ms: int = 0) -> list[int] | bytes: ...
    def close(self) -> None: ...


def int_to_bcd(value: int) -> int:
    if not 0 <= value <= 99:
        raise ValueError(f"BCD value out of range 0..99: {value}")
    return ((value // 10) << 4) | (value % 10)


def bcd_to_int(value: int) -> int:
    return ((value >> 4) & 0x0F) * 10 + (value & 0x0F)


def compute_checksum(packet: bytes | bytearray) -> int:
    if len(packet) != PACKET_SIZE:
        raise ValueError(f"Packet must be {PACKET_SIZE} bytes, got {len(packet)}")
    return sum(packet[3:]) & 0xFFFF


def build_packet(command_id: int, data: bytes = b"", pos: int = 0) -> bytes:
    if not 1 <= command_id <= 0xFF:
        raise ValueError(f"command_id must be 1..255, got {command_id}")
    if len(data) > MAX_PAYLOAD:
        raise ValueError(f"data payload {len(data)} exceeds {MAX_PAYLOAD} bytes")
    buf = bytearray(PACKET_SIZE)
    buf[0] = REPORT_ID
    buf[3] = command_id
    buf[4] = len(data)
    buf[5] = pos & 0xFF
    buf[6] = (pos >> 8) & 0xFF
    buf[7] = (pos >> 16) & 0xFF
    buf[8 : 8 + len(data)] = data
    chk = compute_checksum(buf)
    buf[1] = chk & 0xFF
    buf[2] = (chk >> 8) & 0xFF
    return bytes(buf)


def fit_image_to_display(img: Image.Image, fit: str = "cover", bg: tuple[int, int, int] = (0, 0, 0)) -> Image.Image:
    """Resize/crop or letterbox a PIL Image to exact 240x135 RGB."""
    rgb = img.convert("RGB")
    if rgb.size == (DISPLAY_WIDTH, DISPLAY_HEIGHT):
        return rgb

    w, h = rgb.size
    if fit == "stretch":
        return rgb.resize((DISPLAY_WIDTH, DISPLAY_HEIGHT), Image.Resampling.LANCZOS)

    if fit == "contain":
        scale = min(DISPLAY_WIDTH / w, DISPLAY_HEIGHT / h)
        nw = max(1, round(w * scale))
        nh = max(1, round(h * scale))
        resized = rgb.resize((nw, nh), Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", (DISPLAY_WIDTH, DISPLAY_HEIGHT), bg)
        canvas.paste(resized, ((DISPLAY_WIDTH - nw) // 2, (DISPLAY_HEIGHT - nh) // 2))
        return canvas

    # Default: cover (center-crop preserving aspect ratio)
    scale = max(DISPLAY_WIDTH / w, DISPLAY_HEIGHT / h)
    nw = max(DISPLAY_WIDTH, round(w * scale))
    nh = max(DISPLAY_HEIGHT, round(h * scale))
    resized = rgb.resize((nw, nh), Image.Resampling.LANCZOS)
    left = (nw - DISPLAY_WIDTH) // 2
    top = (nh - DISPLAY_HEIGHT) // 2
    return resized.crop((left, top, left + DISPLAY_WIDTH, top + DISPLAY_HEIGHT))


def encode_frame_rgb565(img: Image.Image, fit: str = "cover") -> bytes:
    """Encode a PIL Image into a 65,536-byte big-endian RGB565 frame buffer."""
    fitted = fit_image_to_display(img, fit=fit)
    raw_rgb = fitted.tobytes()
    out = bytearray(FRAME_STRIDE)
    pack_into = struct.pack_into
    # Tight loop over 32,400 pixels (~10ms in pure Python)
    mv = memoryview(raw_rgb)
    dst = 0
    for i in range(0, len(raw_rgb), 3):
        val = ((mv[i] & 0xF8) << 8) | ((mv[i + 1] & 0xFC) << 3) | (mv[i + 2] >> 3)
        out[dst] = (val >> 8) & 0xFF
        out[dst + 1] = val & 0xFF
        dst += 2
    return bytes(out)


def load_image_frames(path: Path | str, fit: str = "cover", max_frames: int | None = None) -> tuple[list[bytes], int | None]:
    """Load a static image or animated GIF into encoded 65,536-byte RGB565 frames.

    Returns (frames, suggested_delay_ms).
    """
    frames: list[bytes] = []
    delays: list[int] = []
    with Image.open(path) as img:
        n_frames = getattr(img, "n_frames", 1)
        count = min(n_frames, max_frames) if max_frames else n_frames
        for idx in range(count):
            img.seek(idx)
            frame = img.convert("RGBA")
            # Composite onto black so transparent GIFs don't artifact
            bg = Image.new("RGBA", frame.size, (0, 0, 0, 255))
            composited = Image.alpha_composite(bg, frame).convert("RGB")
            frames.append(encode_frame_rgb565(composited, fit=fit))
            dur = img.info.get("duration")
            if isinstance(dur, (int, float)) and dur > 0:
                delays.append(int(dur))

    if not frames:
        raise ValueError(f"No valid frames decoded from {path}")

    avg_delay = max(60, round(sum(delays) / len(delays))) if delays else None
    return frames, avg_delay


@dataclasses.dataclass
class GMK81Config:
    """Mutable wrapper around the keyboard's 48-byte configuration block."""

    raw: bytearray

    @classmethod
    def from_bytes(cls, data: bytes | bytearray) -> "GMK81Config":
        if len(data) != 48:
            raise ValueError(f"Config must be 48 bytes, got {len(data)}")
        return cls(bytearray(data))

    @classmethod
    def default(cls) -> "GMK81Config":
        return cls(bytearray.fromhex(DEFAULT_CONFIG_HEX))

    @property
    def show_image(self) -> int:
        return self.raw[OFF_SHOW_IMAGE]

    @show_image.setter
    def show_image(self, mode: int) -> None:
        if mode not in (0, 1, 2):
            raise ValueError(f"show_image must be 0 (clock), 1 (slot 1), or 2 (slot 2); got {mode}")
        self.raw[OFF_SHOW_IMAGE] = mode

    @property
    def slot1_frames(self) -> int:
        return self.raw[OFF_SLOT1_FRAMES]

    @slot1_frames.setter
    def slot1_frames(self, count: int) -> None:
        self.raw[OFF_SLOT1_FRAMES] = max(0, min(255, count))

    @property
    def slot2_frames(self) -> int:
        return self.raw[OFF_SLOT2_FRAMES]

    @slot2_frames.setter
    def slot2_frames(self, count: int) -> None:
        self.raw[OFF_SLOT2_FRAMES] = max(0, min(255, count))

    @property
    def frame_delay_ms(self) -> int:
        return self.raw[OFF_FRAME_DELAY] | (self.raw[OFF_FRAME_DELAY + 1] << 8)

    @frame_delay_ms.setter
    def frame_delay_ms(self, ms: int) -> None:
        clamped = max(60, min(0xFFFF, int(ms)))
        self.raw[OFF_FRAME_DELAY] = clamped & 0xFF
        self.raw[OFF_FRAME_DELAY + 1] = (clamped >> 8) & 0xFF

    @property
    def underglow_effect(self) -> int:
        return self.raw[OFF_UNDERGLOW_EFFECT]

    @underglow_effect.setter
    def underglow_effect(self, value: int) -> None:
        self.raw[OFF_UNDERGLOW_EFFECT] = value & 0xFF

    @property
    def underglow_brightness(self) -> int:
        return self.raw[OFF_UNDERGLOW_BRIGHTNESS]

    @underglow_brightness.setter
    def underglow_brightness(self, value: int) -> None:
        self.raw[OFF_UNDERGLOW_BRIGHTNESS] = max(0, min(9, value))

    @property
    def underglow_rainbow(self) -> int:
        return self.raw[OFF_UNDERGLOW_RAINBOW]

    @underglow_rainbow.setter
    def underglow_rainbow(self, value: int) -> None:
        self.raw[OFF_UNDERGLOW_RAINBOW] = 1 if value else 0

    @property
    def underglow_rgb(self) -> tuple[int, int, int]:
        return (self.raw[OFF_UNDERGLOW_R], self.raw[OFF_UNDERGLOW_G], self.raw[OFF_UNDERGLOW_B])

    @underglow_rgb.setter
    def underglow_rgb(self, rgb: tuple[int, int, int]) -> None:
        r, g, b = rgb
        self.raw[OFF_UNDERGLOW_R] = r & 0xFF
        self.raw[OFF_UNDERGLOW_G] = g & 0xFF
        self.raw[OFF_UNDERGLOW_B] = b & 0xFF

    def set_datetime(self, now: dt.datetime | None = None) -> None:
        now = now or dt.datetime.now()
        self.raw[OFF_DATE_START + 0] = int_to_bcd(now.second)
        self.raw[OFF_DATE_START + 1] = int_to_bcd(now.minute)
        self.raw[OFF_DATE_START + 2] = int_to_bcd(now.hour)
        # Match Zuoya protocol: 0=Sun..6=Sat or ISO weekday (1..7)
        self.raw[OFF_DATE_START + 3] = now.isoweekday() % 7
        self.raw[OFF_DATE_START + 4] = int_to_bcd(now.day)
        self.raw[OFF_DATE_START + 5] = int_to_bcd(now.month)
        self.raw[OFF_DATE_START + 6] = int_to_bcd(now.year % 100)

    def read_datetime_str(self) -> str:
        s = bcd_to_int(self.raw[OFF_DATE_START + 0])
        m = bcd_to_int(self.raw[OFF_DATE_START + 1])
        h = bcd_to_int(self.raw[OFF_DATE_START + 2])
        d = bcd_to_int(self.raw[OFF_DATE_START + 4])
        mo = bcd_to_int(self.raw[OFF_DATE_START + 5])
        y = 2000 + bcd_to_int(self.raw[OFF_DATE_START + 6])
        return f"{y:04d}-{mo:02d}-{d:02d} {h:02d}:{m:02d}:{s:02d}"

    def copy(self) -> "GMK81Config":
        return GMK81Config(bytearray(self.raw))


@dataclasses.dataclass(frozen=True)
class DiscoveredDevice:
    vendor_id: int
    product_id: int
    interface_number: int
    usage_page: int
    usage: int
    product_string: str
    manufacturer_string: str
    path: bytes

    @property
    def mode(self) -> str:
        if self.product_id == PID_WIRED:
            return "wired"
        if self.product_id == PID_WIRELESS:
            return "2.4GHz"
        return f"pid-{self.product_id:#06x}"


def list_devices(include_all_interfaces: bool = False) -> list[DiscoveredDevice]:
    """Enumerate connected GMK81/GMK87 HID interfaces."""
    import hid

    found: list[DiscoveredDevice] = []
    for pid in PRODUCT_IDS:
        for d in hid.enumerate(VENDOR_ID, pid):
            if not include_all_interfaces and d["usage_page"] != USAGE_PAGE_CONFIG:
                continue
            found.append(
                DiscoveredDevice(
                    vendor_id=d["vendor_id"],
                    product_id=d["product_id"],
                    interface_number=d["interface_number"],
                    usage_page=d["usage_page"],
                    usage=d["usage"],
                    product_string=d.get("product_string") or "",
                    manufacturer_string=d.get("manufacturer_string") or "",
                    path=d["path"],
                )
            )
    # Prefer wired (0x5055) over 2.4GHz (0x5088), and interface 3 first
    found.sort(key=lambda x: (0 if x.product_id == PID_WIRED else 1, 0 if x.interface_number == 3 else 1))
    return found


def _set_darwin_non_exclusive(hid_module: object) -> None:
    """Allow opening composite HID interfaces on macOS without seizing keyboard input."""
    if sys.platform != "darwin":
        return
    try:
        so_path = getattr(hid_module, "__file__", None)
        if not so_path:
            return
        lib = ctypes.CDLL(so_path)
        fn = getattr(lib, "hid_darwin_set_open_exclusive", None)
        if fn is not None:
            fn.argtypes = [ctypes.c_int]
            fn.restype = None
            fn(0)
    except OSError:
        pass


class GMK81Device:
    """High-level USB HID controller for Zuoya GMK81 / GMK87."""

    def __init__(self, transport: HIDTransport, info: DiscoveredDevice | None = None, commit_delay_s: float = 0.1):
        self.transport = transport
        self.info = info
        self.commit_delay_s = commit_delay_s

    @classmethod
    def open(cls, prefer_wired: bool = True) -> "GMK81Device":
        import hid

        _set_darwin_non_exclusive(hid)
        candidates = list_devices(include_all_interfaces=False)
        if not candidates:
            raise GMK81Error(
                "No GMK81/GMK87 screen interface (VID 0x320F, Usage Page 0xFF1C) found.\n"
                "Make sure the keyboard is switched to Wired/USB mode and plugged in via USB-C."
            )

        if not prefer_wired:
            candidates.sort(key=lambda x: (0 if x.product_id == PID_WIRELESS else 1))

        last_err: Exception | None = None
        for dev_info in candidates:
            dev = hid.device()
            try:
                dev.open_path(dev_info.path)
                return cls(dev, dev_info)
            except OSError as exc:
                last_err = exc
                if dev_info.product_id == PID_WIRELESS:
                    continue

        wired_present = any(c.product_id == PID_WIRED for c in candidates)
        if not wired_present:
            raise GMK81Error(
                "Found GMK81 2.4GHz dongle (0x320F:0x5088), but macOS blocked opening its composite HID interface.\n"
                "Fix: flip the keyboard's switch to Wired/USB and plug in a USB-C cable (PID 0x5055),\n"
                "which exposes a dedicated screen interface with no permissions required.\n"
                "(Or grant Terminal Input Monitoring permission to test 2.4GHz config switching.)"
            ) from last_err
        raise GMK81Error(f"Failed to open GMK81 HID device: {last_err}") from last_err

    def close(self) -> None:
        self.transport.close()

    def __enter__(self) -> "GMK81Device":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def send_command(
        self,
        command_id: int,
        data: bytes = b"",
        pos: int = 0,
        timeout_s: float = 5.0,
    ) -> bytes:
        """Send a 64-byte command packet and wait for matching command ACK."""
        if command_id == CMD_COMMIT and self.commit_delay_s > 0:
            time.sleep(self.commit_delay_s)

        pkt = build_packet(command_id, data=data, pos=pos)
        self.transport.write(pkt)

        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            resp = self.transport.read(PACKET_SIZE, timeout_ms=500)
            if not resp:
                continue
            resp_bytes = bytes(resp)
            # On macOS, report ID / checksum bytes in ACK may differ; command byte [3] matches.
            if len(resp_bytes) >= 4 and resp_bytes[3] == command_id:
                return resp_bytes[4:]
        raise GMK81Error(f"Timed out waiting for ACK to command 0x{command_id:02X} (pos={pos})")

    def read_config(self) -> GMK81Config:
        """Read the current 48-byte configuration from the keyboard."""
        self.send_command(CMD_INIT)
        for i in range(9):
            self.send_command(CMD_PREP_READ, b"\x00" * 4, pos=i * 4)
        self.send_command(CMD_PREP_READ, b"\x00", pos=36)
        self.send_command(CMD_COMMIT)

        buf = bytearray()
        for i in range(12):
            chunk = self.send_command(CMD_READ_CFG, b"\x00" * 4, pos=i * 4)
            buf.extend(chunk[:4])
        return GMK81Config.from_bytes(buf)

    def write_config(self, cfg: GMK81Config) -> None:
        """Write a 48-byte configuration block to the keyboard."""
        self.send_command(CMD_INIT)
        self.send_command(CMD_WRITE_CFG, bytes(cfg.raw), pos=0)
        self.send_command(CMD_COMMIT)

    def sync_time(self, now: dt.datetime | None = None) -> GMK81Config:
        """Read-modify-write system clock onto the keyboard."""
        cfg = self.read_config()
        cfg.set_datetime(now)
        self.write_config(cfg)
        return cfg

    def show_slot(self, mode: int, sync_clock: bool = True) -> GMK81Config:
        """Switch active screen instantly: 0=clock, 1=Slot 1, 2=Slot 2."""
        cfg = self.read_config()
        cfg.show_image = mode
        if sync_clock:
            cfg.set_datetime()
        self.write_config(cfg)
        return cfg

    def upload_slots(
        self,
        slot1_frames: list[bytes],
        slot2_frames: list[bytes],
        show: int = 1,
        frame_delay_ms: int | None = None,
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> GMK81Config:
        """Upload both image slots using the clean sniffed sequence.

        Because device image flash is rewritten contiguously across both slots,
        both slot1_frames and slot2_frames are written in one session.
        """
        if not slot1_frames:
            slot1_frames = [bytes(FRAME_STRIDE)]
        if not slot2_frames:
            slot2_frames = [bytes(FRAME_STRIDE)]

        total_frames = len(slot1_frames) + len(slot2_frames)
        if total_frames > MAX_TOTAL_FRAMES:
            raise ValueError(f"Total frames {total_frames} exceeds hardware limit ({MAX_TOTAL_FRAMES})")

        for idx, frame in enumerate(slot1_frames + slot2_frames):
            if len(frame) != FRAME_STRIDE:
                raise ValueError(f"Frame {idx} must be {FRAME_STRIDE} bytes, got {len(frame)}")

        cfg = self.read_config()
        cfg.show_image = show
        cfg.slot1_frames = len(slot1_frames)
        cfg.slot2_frames = len(slot2_frames)
        cfg.set_datetime()
        if frame_delay_ms is not None:
            cfg.frame_delay_ms = frame_delay_ms

        # Persist slot caches locally so future single-slot uploads preserve the other slot
        _save_slot_cache(1, slot1_frames)
        _save_slot_cache(2, slot2_frames)

        # Write config (INIT -> INIT -> CONFIG -> COMMIT, matching official USB capture)
        self.send_command(CMD_INIT)
        self.write_config(cfg)

        # Start image flash stream (READY -> DATA*N -> COMMIT, no extra INIT after READY!)
        self.send_command(CMD_UPLOAD_READY, timeout_s=20.0)
        if self.commit_delay_s > 0:
            time.sleep(self.commit_delay_s)

        payload = b"".join(slot1_frames) + b"".join(slot2_frames)
        total = len(payload)
        pos = 0
        while pos < total:
            size = min(MAX_PAYLOAD, total - pos)
            self.send_command(CMD_FRAME_DATA, payload[pos : pos + size], pos=pos, timeout_s=15.0)
            pos += size
            if progress_cb:
                progress_cb(pos, total)

        self.send_command(CMD_COMMIT, timeout_s=15.0)
        return cfg


def _slot_cache_path(slot: int) -> Path:
    return CACHE_DIR / f"slot{slot}.bin"


def _save_slot_cache(slot: int, frames: Iterable[bytes]) -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        _slot_cache_path(slot).write_bytes(b"".join(frames))
    except OSError:
        pass


def load_slot_cache(slot: int) -> list[bytes]:
    """Load previously uploaded frames for a slot so single-slot updates preserve it."""
    path = _slot_cache_path(slot)
    if not path.exists():
        return [bytes(FRAME_STRIDE)]
    raw = path.read_bytes()
    if not raw or len(raw) % FRAME_STRIDE != 0:
        return [bytes(FRAME_STRIDE)]
    return [raw[i : i + FRAME_STRIDE] for i in range(0, len(raw), FRAME_STRIDE)]
