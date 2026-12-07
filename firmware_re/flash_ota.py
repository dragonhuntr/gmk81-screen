"""Safe macOS Telink USB-OTA flasher for Zuoya GMK81 (VID 0x320F, PID 0x5055, UsagePage 0xFFEF).

Implements the exact protocol decompiled from ZUOYA-GMK81-CS4CF0-V0104.exe and verified
against the onboard RV32IMFC OTA receiver (0x2001a090..0x2001a3e0):
  - Strictly targets UsagePage == 0xFFEF, exact 64-byte Report ID 0x05 packets (padded 0xFF)
  - Mandatory preflight gate: verifies bcdDevice == 0x0104 and live CRC32 matches expected
  - Validates target image header ("KNLT" @ +0x20, fw_size % 16 == 4, <= 0x40000, onboard CRC32)
  - Strict 1-in-flight stop-and-wait ACK after every packet (safe across 4KB flash erases)
"""

from __future__ import annotations

import argparse
import ctypes
import struct
import sys
import time
import zlib
from pathlib import Path

VENDOR_ID = 0x320F
PID_WIRED = 0x5055
USAGE_PAGE_OTA = 0xFFEF
REPORT_ID_OTA = 0x05
MAX_BANK_SIZE = 0x40000  # 256 KB dual-bank partition
STOCK_V0104_CRC32 = 0x69EB2AC5
PATCHED_TFT_CRC32 = 0x14618ADD

# Exact nibble CRC32 table from 0x2001cd60 inside GMK81 V0104 firmware
ONBOARD_CRC32_TABLE = (
    0x00000000, 0x1DB71064, 0x3B6E20C8, 0x26D930AC,
    0x76DC4190, 0x6B6B51F4, 0x4DB26158, 0x5005713C,
    0xEDB88320, 0xF00F9344, 0xD6D6A3E8, 0xCB61B38C,
    0x9B64C2B0, 0x86D3D2D4, 0xA00AE278, 0xBDBDF21C,
)


def crc16_modbus(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        for _ in range(8):
            crc = (crc >> 1) ^ (0xA001 if (crc ^ b) & 1 else 0)
            b >>= 1
    return crc & 0xFFFF


def onboard_crc32(img: bytes) -> int:
    """Exact replica of onboard 0x2000ba08 + 0x2000a9e8 CRC32 verification."""
    fw_size = struct.unpack_from("<I", img, 0x18)[0]
    body = bytearray(img[: fw_size - 4])
    body[0x20] = 0x4B  # onboard check forces boot flag 'K'
    crc = 0xFFFFFFFF
    for b in body:
        crc = (crc >> 4) ^ ONBOARD_CRC32_TABLE[(crc ^ (b & 0xF)) & 0xF]
        crc = (crc >> 4) ^ ONBOARD_CRC32_TABLE[(crc ^ (b >> 4)) & 0xF]
    return crc & 0xFFFFFFFF


def validate_firmware_image(fw: bytes) -> tuple[int, int]:
    if len(fw) < 0x100:
        raise ValueError(f"Firmware too small: {len(fw)} bytes")
    if fw[0x20:0x24] != b"KNLT":
        raise ValueError(f"Missing Telink 'KNLT' magic at +0x20 (got {fw[0x20:0x24]!r})")
    fw_size = struct.unpack_from("<I", fw, 0x18)[0]
    if fw_size != len(fw):
        raise ValueError(f"Header fw_size ({fw_size:#x}) != file length ({len(fw):#x})")
    if fw_size > MAX_BANK_SIZE:
        raise ValueError(f"fw_size ({fw_size:#x}) exceeds dual-bank limit ({MAX_BANK_SIZE:#x})")
    if fw_size % 16 != 4:
        raise ValueError(f"fw_size ({fw_size:#x}) must satisfy fw_size % 16 == 4")
    stored_crc = struct.unpack_from("<I", fw, fw_size - 4)[0]
    calc_crc = onboard_crc32(fw)
    zlib_crc = (zlib.crc32(fw[:-4]) ^ 0xFFFFFFFF) & 0xFFFFFFFF
    if stored_crc != calc_crc or stored_crc != zlib_crc:
        raise ValueError(f"CRC32 mismatch: stored={stored_crc:#010x}, onboard={calc_crc:#010x}, zlib={zlib_crc:#010x}")
    return fw_size, stored_crc


def build_ota_packets(fw: bytes) -> list[bytes]:
    """Build exact sequence of 64-byte HID Report 0x05 packets: [Start, Data..., End]."""
    fw_size, _ = validate_firmware_image(fw)
    # Pad image with 16x 0xFF matching updater's load_param/openBin_button_Click
    padded = fw + b"\xff" * 16
    last_idx = (fw_size - 4) >> 4
    total_chunks = last_idx + 1  # indices 0 .. last_idx inclusive

    packets: list[bytes] = []

    # 1. Start packet: [0x05, 0x02, 0x02, 0x00, 0x01, 0xFF, 0xFF...]
    start = bytearray([0xFF] * 64)
    start[0] = REPORT_ID_OTA
    start[1] = 0x02
    start[2] = 0x02
    start[3] = 0x00
    start[4] = 0x01
    start[5] = 0xFF
    packets.append(bytes(start))

    # 2. Data packets: up to 3 x 20-byte chunks per 64-byte report
    idx = 0
    while idx < total_chunks:
        batch = min(3, total_chunks - idx)
        pkt = bytearray([0xFF] * 64)
        pkt[0] = REPORT_ID_OTA
        pkt[1] = 0x02
        pkt[2] = batch * 20
        pkt[3] = 0x00
        for slot in range(batch):
            chunk_idx = idx + slot
            data16 = padded[chunk_idx * 16 : (chunk_idx + 1) * 16]
            header2 = struct.pack("<H", chunk_idx)
            c16 = crc16_modbus(header2 + data16)
            off = 4 + slot * 20
            pkt[off : off + 20] = header2 + data16 + struct.pack("<H", c16)
        packets.append(bytes(pkt))
        idx += batch

    # 3. End packet: [0x05, 0x02, 0x06, 0x00, 0x02, 0xFF, last_lo, last_hi, inv_lo, inv_hi, 0xFF...]
    inv_idx = (0xFFFF - last_idx + 1) & 0xFFFF
    end = bytearray([0xFF] * 64)
    end[0] = REPORT_ID_OTA
    end[1] = 0x02
    end[2] = 0x06
    end[3] = 0x00
    end[4] = 0x02
    end[5] = 0xFF
    end[6:8] = struct.pack("<H", last_idx)
    end[8:10] = struct.pack("<H", inv_idx)
    packets.append(bytes(end))

    return packets


def _set_darwin_non_exclusive(hid_mod: object) -> None:
    if sys.platform != "darwin":
        return
    so = getattr(hid_mod, "__file__", None)
    if so:
        lib = ctypes.CDLL(so)
        fn = getattr(lib, "hid_darwin_set_open_exclusive", None)
        if fn:
            fn.argtypes = [ctypes.c_int]
            fn.restype = None
            fn(0)


def open_ota_device():
    import hid

    _set_darwin_non_exclusive(hid)
    devs = [d for d in hid.enumerate(VENDOR_ID, PID_WIRED) if d["usage_page"] == USAGE_PAGE_OTA]
    if not devs:
        raise RuntimeError("No wired GMK81 (0x320F:0x5055, UsagePage 0xFFEF) found.")
    info = devs[0]
    dev = hid.device()
    dev.open_path(info["path"])
    return dev, info


def query_live_version(dev) -> tuple[int, int]:
    """Read-only getFwVersion over 0xFFEF. Returns (fw_ver_u32, fw_crc32)."""
    while dev.read(64, timeout_ms=20):
        pass
    pkt = bytes([REPORT_ID_OTA, 0x01, 0x00, 0x00] + [0xFF] * 60)
    dev.write(pkt)
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        r = dev.read(64, timeout_ms=500)
        if r and len(r) >= 12 and r[0] == REPORT_ID_OTA and r[1] == 0x01 and r[2] == 0x08 and r[3] == 0x00:
            rb = bytes(r)
            ver = struct.unpack_from("<I", rb, 4)[0]
            crc = struct.unpack_from("<I", rb, 8)[0]
            return ver, crc
    raise RuntimeError("Timed out waiting for 0xFFEF getFwVersion response")


def wait_ota_ack(dev, timeout_s: float = 8.0) -> bytes:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        r = dev.read(64, timeout_ms=500)
        if r and len(r) >= 7 and r[0] == REPORT_ID_OTA:
            rb = bytes(r)
            # Check for explicit OTA completion / failure notification: 05 02 03 00 06 FF <status>
            if rb[1] == 0x02 and rb[2] == 0x03 and rb[3] == 0x00 and rb[4] == 0x06 and rb[5] == 0xFF:
                status = rb[6]
                if status != 0:
                    raise RuntimeError(f"Keyboard reported OTA Fail={status} (raw={rb[:12].hex()})")
            return rb
    raise RuntimeError(f"Timed out ({timeout_s}s) waiting for OTA ACK")


def main() -> int:
    ap = argparse.ArgumentParser(description="Safe Telink USB-OTA flasher for Zuoya GMK81")
    ap.add_argument("firmware", type=Path, help="Path to validated .bin (e.g. gmk81_fw_wireless_tft.bin)")
    ap.add_argument("--dry-run", action="store_true", help="Run all preflight checks and packet validation without flashing")
    ap.add_argument(
        "--allow-live-crc",
        action="append",
        default=[],
        help="Additional allowed live CRC32 hex (default allows stock 0x69EB2AC5 and patched 0x14618ADD)",
    )
    args = ap.parse_args()

    fw = args.firmware.read_bytes()
    fw_size, target_crc = validate_firmware_image(fw)
    packets = build_ota_packets(fw)
    print(f"[1/4] Validated image {args.firmware.name}: size={fw_size:#x} ({fw_size} B), CRC32={target_crc:#010x}")
    print(f"      Built {len(packets)} exact 64-byte OTA packets (1 Start + {len(packets)-2} Data + 1 End)")
    assert all(len(p) == 64 and p[0] == REPORT_ID_OTA for p in packets)

    allowed_crcs = {STOCK_V0104_CRC32, PATCHED_TFT_CRC32}
    for hx in args.allow_live_crc:
        allowed_crcs.add(int(hx, 16))

    dev, info = open_ota_device()
    try:
        bcd = info.get("release_number", 0)
        print(f"[2/4] Connected wired GMK81: product={info['product_string']!r}, bcdDevice={bcd:#06x}")
        if bcd != 0x0104:
            raise RuntimeError(f"ABORT: Expected bcdDevice 0x0104, got {bcd:#06x}")

        live_ver, live_crc = query_live_version(dev)
        print(f"[3/4] Live keyboard getFwVersion: ver={live_ver:#010x}, CRC32={live_crc:#010x}")
        if live_crc not in allowed_crcs:
            raise RuntimeError(
                f"ABORT: Live keyboard CRC32 {live_crc:#010x} not in allowed set "
                f"{[hex(c) for c in sorted(allowed_crcs)]}"
            )

        if args.dry_run:
            print("[4/4] DRY-RUN PASSED — all preflight gates green, zero bytes written.")
            return 0

        print("[4/4] Flashing via dual-bank USB-OTA (do NOT unplug USB-C)...")
        t0 = time.monotonic()
        total = len(packets)
        for i, pkt in enumerate(packets):
            n = dev.write(pkt)
            if n != 64:
                raise RuntimeError(f"HID write returned {n} != 64 at packet {i}/{total}")
            ack = wait_ota_ack(dev, timeout_s=10.0)
            if i == 0:
                print(f"      Start ACK: {ack[:12].hex()}")
            elif i == total - 1:
                print(f"\n      End ACK:   {ack[:12].hex()}")
                # Verify explicit OTA Success (05 02 03 00 06 FF 00)
                if not (ack[1] == 0x02 and ack[2] == 0x03 and ack[3] == 0x00 and ack[4] == 0x06 and ack[5] == 0xFF and ack[6] == 0x00):
                    # Wait once more in case final data ACK arrived first and final status follows
                    ack2 = wait_ota_ack(dev, timeout_s=10.0)
                    print(f"      Status:    {ack2[:12].hex()}")
            elif i % 50 == 0 or i == total - 2:
                pct = int((i / (total - 1)) * 100)
                print(f"\r      Progress: {pct:3d}% ({i}/{total - 1} packets, {time.monotonic()-t0:.1f}s)", end="", flush=True)

        print(f"OTA COMPLETE in {time.monotonic()-t0:.1f}s! Keyboard is rebooting into new bank...")
        return 0
    finally:
        dev.close()


if __name__ == "__main__":
    raise SystemExit(main())
