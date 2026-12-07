"""Unit tests for the GMK81 USB HID protocol, RGB565 encoder, and renderers."""

from __future__ import annotations

import datetime as dt
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from gmk81.protocol import (
    CMD_COMMIT,
    CMD_FRAME_DATA,
    CMD_INIT,
    CMD_PREP_READ,
    CMD_READ_CFG,
    CMD_UPLOAD_READY,
    CMD_WRITE_CFG,
    DISPLAY_HEIGHT,
    DISPLAY_WIDTH,
    FRAME_RAW_BYTES,
    FRAME_STRIDE,
    MAX_PAYLOAD,
    PACKET_SIZE,
    REPORT_ID,
    GMK81Config,
    GMK81Device,
    bcd_to_int,
    build_packet,
    compute_checksum,
    encode_frame_rgb565,
    int_to_bcd,
    load_image_frames,
)
from gmk81.renderer import build_agent_done_gif, build_nyan_cat_gif, render_status_card
from gmk81.via import (
    EFFECT_SOLID,
    LIGHT_BRIGHTNESS,
    LIGHT_COLOR,
    LIGHT_EFFECT,
    LIGHT_EFFECT_SPEED,
    VIA_GET_PROTOCOL_VERSION,
    VIA_LIGHTING_GET_VALUE,
    VIA_LIGHTING_SET_VALUE,
    GMK81VIA,
    VIALightingState,
)


class MockHIDTransport:
    """In-memory mock of GMK81 firmware for end-to-end protocol verification."""

    def __init__(self, initial_cfg: GMK81Config | None = None):
        self.cfg = bytearray((initial_cfg or GMK81Config.default()).raw)
        self.sent_packets: list[bytes] = []
        self.flash_memory = bytearray()
        self._pending_responses: list[bytes] = []
        self.closed = False

    def write(self, data: bytes | list[int]) -> int:
        pkt = bytes(data)
        assert len(pkt) == PACKET_SIZE
        assert pkt[0] == REPORT_ID
        expected_chk = compute_checksum(pkt)
        actual_chk = pkt[1] | (pkt[2] << 8)
        assert actual_chk == expected_chk, f"Checksum mismatch: {actual_chk:#06x} != {expected_chk:#06x}"

        self.sent_packets.append(pkt)
        cmd = pkt[3]
        length = pkt[4]
        pos = pkt[5] | (pkt[6] << 8) | (pkt[7] << 16)
        payload = pkt[8 : 8 + length]

        resp = bytearray(PACKET_SIZE)
        resp[0] = REPORT_ID
        resp[3] = cmd

        if cmd == CMD_READ_CFG:
            resp[4:8] = self.cfg[pos : pos + 4]
        elif cmd == CMD_WRITE_CFG:
            assert length == 48
            self.cfg[:] = payload
        elif cmd == CMD_UPLOAD_READY:
            self.flash_memory.clear()
        elif cmd == CMD_FRAME_DATA:
            end = pos + length
            if end > len(self.flash_memory):
                self.flash_memory.extend(b"\x00" * (end - len(self.flash_memory)))
            self.flash_memory[pos:end] = payload

        self._pending_responses.append(bytes(resp))
        return len(pkt)

    def read(self, max_length: int, timeout_ms: int = 0) -> bytes:
        if not self._pending_responses:
            return b""
        return self._pending_responses.pop(0)[:max_length]

    def close(self) -> None:
        self.closed = True


class ProtocolTests(unittest.TestCase):
    def test_bcd_roundtrip(self) -> None:
        for val in (0, 5, 19, 42, 59, 99):
            self.assertEqual(bcd_to_int(int_to_bcd(val)), val)
        self.assertEqual(int_to_bcd(42), 0x42)

    def test_packet_framing_and_checksum(self) -> None:
        pkt = build_packet(CMD_FRAME_DATA, data=b"\xAA\xBB\xCC", pos=0x010203)
        self.assertEqual(len(pkt), PACKET_SIZE)
        self.assertEqual(pkt[0], REPORT_ID)
        self.assertEqual(pkt[3], CMD_FRAME_DATA)
        self.assertEqual(pkt[4], 3)
        self.assertEqual(pkt[5:8], bytes([0x03, 0x02, 0x01]))
        self.assertEqual(pkt[8:11], b"\xAA\xBB\xCC")
        chk = pkt[1] | (pkt[2] << 8)
        self.assertEqual(chk, sum(pkt[3:]) & 0xFFFF)

    def test_rgb565_encoding_exact_colors(self) -> None:
        img = Image.new("RGB", (DISPLAY_WIDTH, DISPLAY_HEIGHT), (0, 0, 0))
        img.putpixel((0, 0), (255, 0, 0))     # Pure red -> 0xF800
        img.putpixel((1, 0), (0, 255, 0))     # Pure green -> 0x07E0
        img.putpixel((2, 0), (0, 0, 255))     # Pure blue -> 0x001F
        img.putpixel((3, 0), (255, 255, 255)) # White -> 0xFFFF

        encoded = encode_frame_rgb565(img)
        self.assertEqual(len(encoded), FRAME_STRIDE)
        self.assertEqual(encoded[0:2], b"\xF8\x00")
        self.assertEqual(encoded[2:4], b"\x07\xE0")
        self.assertEqual(encoded[4:6], b"\x00\x1F")
        self.assertEqual(encoded[6:8], b"\xFF\xFF")
        # Padding bytes after pixel data must be zero
        self.assertEqual(encoded[FRAME_RAW_BYTES:], bytes(FRAME_STRIDE - FRAME_RAW_BYTES))

    def test_config_read_modify_write_preserves_lighting(self) -> None:
        orig = GMK81Config.default()
        orig.underglow_effect = 7
        orig.underglow_brightness = 6
        orig.underglow_rgb = (12, 34, 56)
        orig.show_image = 0

        transport = MockHIDTransport(orig)
        kb = GMK81Device(transport, commit_delay_s=0)

        now = dt.datetime(2026, 12, 7, 16, 55, 30)
        kb.sync_time(now)

        updated = GMK81Config.from_bytes(transport.cfg)
        self.assertEqual(updated.underglow_effect, 7)
        self.assertEqual(updated.underglow_brightness, 6)
        self.assertEqual(updated.underglow_rgb, (12, 34, 56))
        self.assertEqual(updated.read_datetime_str(), "2026-12-07 16:55:30")

    def test_upload_slots_end_to_end_sequence(self) -> None:
        transport = MockHIDTransport()
        kb = GMK81Device(transport, commit_delay_s=0)

        f1 = encode_frame_rgb565(Image.new("RGB", (DISPLAY_WIDTH, DISPLAY_HEIGHT), (255, 0, 0)))
        f2 = encode_frame_rgb565(Image.new("RGB", (DISPLAY_WIDTH, DISPLAY_HEIGHT), (0, 255, 0)))

        kb.upload_slots([f1], [f2], show=1, frame_delay_ms=90)

        # Verify flash received exact concatenated frames
        self.assertEqual(bytes(transport.flash_memory), f1 + f2)

        # Verify config updated cleanly
        cfg = GMK81Config.from_bytes(transport.cfg)
        self.assertEqual(cfg.show_image, 1)
        self.assertEqual(cfg.slot1_frames, 1)
        self.assertEqual(cfg.slot2_frames, 1)
        self.assertEqual(cfg.frame_delay_ms, 90)

        # Verify command sequence has no spurious commands (e.g. no 0x00 NOP)
        cmds = [p[3] for p in transport.sent_packets]
        self.assertNotIn(0x00, cmds)
        # Check trailing sequence: WRITE_CFG -> COMMIT -> UPLOAD_READY -> DATA... -> COMMIT
        ready_idx = cmds.index(CMD_UPLOAD_READY)
        self.assertEqual(cmds[ready_idx - 2 : ready_idx + 1], [CMD_WRITE_CFG, CMD_COMMIT, CMD_UPLOAD_READY])
        self.assertEqual(cmds[-1], CMD_COMMIT)
        data_cmds = cmds[ready_idx + 1 : -1]
        expected_chunks = (len(f1) + len(f2) + MAX_PAYLOAD - 1) // MAX_PAYLOAD
        self.assertEqual(len(data_cmds), expected_chunks)
        self.assertTrue(all(c == CMD_FRAME_DATA for c in data_cmds))

    def test_renderers_produce_valid_gif_frames(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            nyan_gif = build_nyan_cat_gif(Path(td) / "nyan.gif", frame_ms=90)
            frames, delay = load_image_frames(nyan_gif)
            self.assertEqual(len(frames), 6)
            self.assertEqual(delay, 90)
            self.assertTrue(all(len(f) == FRAME_STRIDE for f in frames))

            done_gif = build_agent_done_gif(Path(td) / "done.gif")
            dframes, _ = load_image_frames(done_gif)
            self.assertEqual(len(dframes), 6)

            card = render_status_card("Build Passed", subtitle="All 42 tests green", status="done")
            self.assertEqual(card.size, (DISPLAY_WIDTH, DISPLAY_HEIGHT))

    def test_via_flash_alert_restores_exact_state(self) -> None:
        class MockVIATransport:
            def __init__(self) -> None:
                self.values = {
                    LIGHT_BRIGHTNESS: bytes([200]),
                    LIGHT_EFFECT: bytes([18]),
                    LIGHT_EFFECT_SPEED: bytes([2]),
                    LIGHT_COLOR: bytes([170, 239]),
                }
                self.writes: list[tuple[int, int, bytes]] = []
                self._resp: list[bytes] = []

            def write(self, data: bytes | list[int]) -> int:
                pkt = bytes(data)
                cmd, sub = pkt[1], pkt[2]
                resp = bytearray(32)
                resp[0] = cmd
                resp[1] = sub
                if cmd == VIA_GET_PROTOCOL_VERSION:
                    resp[1:3] = b"\x00\x09"
                elif cmd == 0x03 and sub == 0x55:
                    resp[0:4] = bytes([0x03, 0x55, pkt[3], 0xAA])
                elif cmd == VIA_LIGHTING_GET_VALUE:
                    val = self.values[sub]
                    resp[2 : 2 + len(val)] = val
                elif cmd == VIA_LIGHTING_SET_VALUE:
                    n = 2 if sub == LIGHT_COLOR else 1
                    self.values[sub] = pkt[3 : 3 + n]
                    self.writes.append((cmd, sub, pkt[3 : 3 + n]))
                self._resp.append(bytes(resp))
                return len(pkt)

            def read(self, max_length: int, timeout_ms: int = 0) -> bytes:
                return self._resp.pop(0)[:max_length]

            def close(self) -> None:
                pass

        tr = MockVIATransport()
        via = GMK81VIA(tr, mode="2.4GHz")
        self.assertEqual(via.protocol_version(), 9)
        self.assertTrue(via.set_screen_slot(2))
        self.assertTrue(via.set_screen_slot(1))
        orig = via.flash_alert(status="done", duration_s=0.0, pulses=1)
        self.assertEqual(orig, VIALightingState(brightness=200, effect=18, speed=2, hue=170, sat=239))
        # Verify solid effect was triggered during alert and original state was restored afterward
        self.assertTrue(any(sub == LIGHT_EFFECT and val == bytes([EFFECT_SOLID]) for _, sub, val in tr.writes))
        self.assertEqual(via.get_lighting(), orig)


if __name__ == "__main__":
    unittest.main()
