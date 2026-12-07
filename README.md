# gmk81-screen

Native macOS/Linux USB HID screen controller, AI-agent notifier, and **52-byte RISC-V wireless 2.4GHz TFT firmware patch** for the **Zuoya GMK81** (and compatible GMK87 boards, 240×135 RGB565 ST7789 TFT).

No Windows software required.

![Nyan Cat Preview](assets/nyan_preview.png) ![Agent Done Preview](assets/agent_done_preview.png)

## Features

- **Native macOS/Linux TFT uploader (`0xFF1C`)**: Upload static PNG/JPGs or animated GIFs to Slot 1 & Slot 2 (240×135 big-endian RGB565, 32 KB aligned frames, up to 90 frames), sync the keyboard clock, and preserve all RGB/underglow settings via read-modify-write.
- **Built-in pixel-art & status-card renderer**: Generates a crisp 6-frame animated pixel-art Nyan Cat GIF (`gmk81 nyan`) and high-contrast 240×135 status cards / pulsing alert GIFs (`gmk81 card`).
- **Wireless 2.4GHz TFT switching (~33 ms) via 52-byte RV32IMC firmware patch**: Stock GMK81 firmware blocks `0xFF1C` screen commands over the 2.4GHz dongle (`0x320F:0x5088`), but forwards 32-byte VIA (`0xFF60`) packets cleanly. `firmware_re/build_patch.py` patches 52 bytes onto stock `V0104` (`CRC32 0x69EB2AC5`) so sending `[0x03, 0x55, <slot>]` over VIA flips the TFT screen wirelessly in ~33 ms with zero flash wear and zero macOS Input Monitoring permissions.
- **Zero-permission wireless 2.4GHz RGB fallback (`0xFF60`)**: Even on completely stock firmware, `gmk81 ping` pulses your keyboard's RGB over VIA `0xFF60` (wired or 2.4GHz) and restores your exact previous lighting state.
- **Native macOS dual-bank USB-OTA flasher (`firmware_re/flash_ota.py`)**: Implements the Telink B91 USB-OTA protocol over `0xFFEF` with strict preflight gates (`bcdDevice == 0x0104`, live `CRC32 == 0x69EB2AC5`, exact 64-byte stop-and-wait ACKs, and onboard nibble-table CRC32 validation).

## Quick Start

Requires Python 3.11+ and [`uv`](https://docs.astral.sh/uv/).

```bash
# Inspect connected GMK81 HID interfaces & read live 48-byte config (wired USB-C)
uv run gmk81 probe

# Flash 6-frame animated Nyan Cat to Slot 1 + pulsing "AGENT DONE" alert to Slot 2
uv run gmk81 nyan --ms 90

# Switch display (0 = Clock, 1 = Slot 1, 2 = Slot 2)
# Uses ~18–33ms VIA [0x03, 0x55, mode] on patched firmware (wired OR 2.4GHz!),
# falling back to 0xFF1C over wired USB on stock firmware.
uv run gmk81 show 1
uv run gmk81 show 2
uv run gmk81 show 0

# Sync system clock to GMK81 (wired)
uv run gmk81 time

# Upload any custom PNG/JPG/GIF to Slot 1 or Slot 2 (wired)
uv run gmk81 upload --slot1 path/to/animation.gif --ms 80 --show 1

# Render & display a custom 240x135 status card
uv run gmk81 card "Deploy Done" --subtitle "prod-api v2.4 live" --badge "DEPLOY" --status done

# Agent-done ping (flips TFT to Slot 2 + optional RGB blink, auto-reverts to Slot 1)
uv run gmk81 ping --flash-rgb --revert 8 --revert-to 1

# Wireless/wired VIA RGB pulse only (works on stock firmware over 2.4GHz too)
uv run gmk81 ping --rgb-only --status done --revert 2.5

# Live dynamic text card ping (renders custom message & uploads to Slot 2 over wired USB)
uv run gmk81 ping "Refactor Complete" --subtitle "42/42 tests green" --live --revert 15
```

> **macOS wired USB-C note:** Many Zuoya GMK81 daughterboards lack USB-C CC pulldown resistors, so USB-C-to-C cables into a Mac may only charge. Use a **USB-A to USB-C cable** with the rear mode switch set to **USB** (middle).

## Hooking into AI Agents (e.g. Claude Code)

Add a `Stop` hook in `~/.claude/settings.json` so your GMK81 flips to **"AGENT DONE"** (and optionally blinks emerald green) the instant a task completes:

```json
{
  "hooks": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "cd /path/to/gmk81-screen && uv run gmk81 ping --flash-rgb --revert 8 --revert-to 1"
          }
        ]
      }
    ]
  }
}
```

## Optional: Wireless 2.4GHz TFT Firmware Patch (`V0104` / `CRC32 0x69EB2AC5` only)

> **Warning:** Flashing modified firmware carries brick risk if flashed onto an incompatible PCB/firmware revision. Only proceed if your wired GMK81 reports `bcdDevice = 0x0104` and live `0xFFEF` `CRC32 = 0x69EB2AC5`. Proprietary Zuoya binaries are intentionally excluded from this repo.

### How the patch works
The GMK81 runs an unencrypted **Telink B91 (Andes D25F `RV32IMFC`)** firmware image with dual-bank `0x40000` (256 KB) USB-OTA and a Telink CRC32 (`zlib.crc32(body) ^ 0xFFFFFFFF`).
- `firmware_re/build_patch.py` redirects unused VIA jump-table slot `cmd 0x03` (`0x2001CCD4`) to a 52-byte RV32IMC handler appended at `0x2001F8B0`.
- When VIA receives `[0x03, 0x55, <0|1|2>]` (over wired USB **or** the 2.4GHz dongle), the handler writes `<slot>` to `config[0x21]` (`showImage`), calls stock `tft_refresh_display()` (`0x2001A4C0`), writes `0xAA` to reply byte 3, and returns via the normal VIA epilogue (`0x200115F0`).
- Any other `cmd 0x03` packet falls through untouched to stock `0x20011824`.

### Patching & Flashing
1. Extract the stock `V0104` firmware (`129,204` bytes, `KNLT` at `+0x20`, `CRC32 0x69EB2AC5`) as `firmware_re/gmk81_fw_clean.bin`.
2. Build & verify the patched binary:
   ```bash
   uv run --with capstone python firmware_re/build_patch.py
   ```
3. Dry-run preflight checks against your wired GMK81 (`bcdDevice == 0x0104` & `CRC32 == 0x69EB2AC5`):
   ```bash
   uv run python firmware_re/flash_ota.py firmware_re/gmk81_fw_wireless_tft.bin --dry-run
   ```
4. Flash via dual-bank USB-OTA, then re-upload your custom slots (`uv run gmk81 nyan --ms 90`):
   ```bash
   uv run python firmware_re/flash_ota.py firmware_re/gmk81_fw_wireless_tft.bin
   ```

## Tests

```bash
uv run python -m unittest -v tests/test_protocol.py
```

## License

MIT
