"""Build & verify a minimal 44-byte RV32IMC patch for Zuoya GMK81 (V0104).

Adds wireless 2.4GHz (and wired) TFT screen slot switching over VIA 0xFF60:
  Send 32-byte VIA report: [0x03, 0x55, <slot>]
    - 0x03 = unused VIA cmd id_set_keyboard_value (jump table slot 3 @ 0x2001CCD4)
    - 0x55 = magic guard byte (any other value falls through to stock 0x20011824)
    - <slot> = 0 (Clock), 1 (Slot 1 / Nyan Cat), 2 (Slot 2 / Agent Done)

Handler writes <slot> to config[0x21] (showImage), calls stock tft_refresh_display()
at 0x2001a4c0, echoes [0x03, 0x55, <slot>, 0xAA], and jumps to VIA reply epilogue 0x200115f0.

NOTE: This script ONLY produces and verifies the patched binary on disk. It does NOT flash.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

BASE = 0x20000000
VIA_JUMPTABLE_CMD03_OFF = 0x1CCD4
ORIG_CMD03_TARGET = 0x20011824
TFT_REFRESH_ADDR = 0x2001A4C0
VIA_REPLY_EPILOGUE = 0x200115F0

# Exact 4-byte Andes gp-relative instruction from 0x20011978 (loads &config[0] into a5)
ANDES_LOAD_CONFIG_A5 = 0xC01F978B


def rv32_i(opcode: int, rd: int, funct3: int, rs1: int, imm12: int) -> int:
    return ((imm12 & 0xFFF) << 20) | (rs1 << 15) | (funct3 << 12) | (rd << 7) | opcode


def rv32_s(opcode: int, funct3: int, rs1: int, rs2: int, imm12: int) -> int:
    imm = imm12 & 0xFFF
    return ((imm >> 5) << 25) | (rs2 << 20) | (rs1 << 15) | (funct3 << 12) | ((imm & 0x1F) << 7) | opcode


def rv32_b(funct3: int, rs1: int, rs2: int, offset: int) -> int:
    assert offset % 2 == 0 and -4096 <= offset <= 4094
    imm = offset & 0x1FFF
    b12 = (imm >> 12) & 1
    b10_5 = (imm >> 5) & 0x3F
    b4_1 = (imm >> 1) & 0xF
    b11 = (imm >> 11) & 1
    return (b12 << 31) | (b10_5 << 25) | (rs2 << 20) | (rs1 << 15) | (funct3 << 12) | (b4_1 << 8) | (b11 << 7) | 0x63


def rv32_j(rd: int, offset: int) -> int:
    assert offset % 2 == 0 and -(1 << 20) <= offset < (1 << 20)
    imm = offset & 0x1FFFFF
    b20 = (imm >> 20) & 1
    b10_1 = (imm >> 1) & 0x3FF
    b11 = (imm >> 11) & 1
    b19_12 = (imm >> 12) & 0xFF
    return (b20 << 31) | (b10_1 << 21) | (b11 << 20) | (b19_12 << 12) | (rd << 7) | 0x6F


def telink_crc32(data: bytes) -> int:
    return (zlib.crc32(data) ^ 0xFFFFFFFF) & 0xFFFFFFFF


def build_handler(handler_addr: int) -> bytes:
    # Register numbers: zero=0, ra=1, s1=9, a3=13, a4=14, a5=15
    R_ZERO, R_RA, R_S1, R_A3, R_A4, R_A5 = 0, 1, 9, 13, 14, 15

    # Layout (12 x 4-byte instructions = 48 bytes; bail is at +44 = 0x2c)
    bail_off = 44
    words = [
        # +0x00: lbu a4, 1(s1)          (magic byte)
        rv32_i(0x03, R_A4, 4, R_S1, 1),
        # +0x04: addi a3, zero, 0x55
        rv32_i(0x13, R_A3, 0, R_ZERO, 0x55),
        # +0x08: bne a4, a3, bail       (+0x24 -> +0x2c)
        rv32_b(1, R_A4, R_A3, bail_off - 0x08),
        # +0x0c: lbu a4, 2(s1)          (slot: 0=clock, 1=Slot1, 2=Slot2)
        rv32_i(0x03, R_A4, 4, R_S1, 2),
        # +0x10: addi a3, zero, 2
        rv32_i(0x13, R_A3, 0, R_ZERO, 2),
        # +0x14: bltu a3, a4, bail      (if 2 < slot -> bail, +0x18 -> +0x2c)
        rv32_b(6, R_A3, R_A4, bail_off - 0x14),
        # +0x18: Andes gp-rel load &config[0] into a5 (verbatim from 0x20011978)
        ANDES_LOAD_CONFIG_A5,
        # +0x1c: sb a4, 0x21(a5)        (config[33] = showImage = slot)
        rv32_s(0x23, 0, R_A5, R_A4, 0x21),
        # +0x20: jal ra, tft_refresh_display (0x2001a4c0)
        rv32_j(R_RA, TFT_REFRESH_ADDR - (handler_addr + 0x20)),
        # +0x24: addi a4, zero, 0xAA    (confirmation marker in reply[3])
        rv32_i(0x13, R_A4, 0, R_ZERO, 0xAA),
        # +0x28: sb a4, 3(s1); wait — need j epilogue! Let's replace +0x24/+0x28 cleanly:
    ]
    # Clean 12-word layout (48 bytes total, bail at +0x2c = 44):
    # +0x24: sb a3, 3(s1)  (a3 already holds 2? Let's write 0xAA via 13 words = 52 bytes -> pad to 64 bytes!)
    bail_off = 48  # +0x30
    words = [
        rv32_i(0x03, R_A4, 4, R_S1, 1),                          # +0x00: lbu  a4, 1(s1)
        rv32_i(0x13, R_A3, 0, R_ZERO, 0x55),                     # +0x04: addi a3, zero, 0x55
        rv32_b(1, R_A4, R_A3, bail_off - 0x08),                  # +0x08: bne  a4, a3, bail
        rv32_i(0x03, R_A4, 4, R_S1, 2),                          # +0x0c: lbu  a4, 2(s1)
        rv32_i(0x13, R_A3, 0, R_ZERO, 2),                        # +0x10: addi a3, zero, 2
        rv32_b(6, R_A3, R_A4, bail_off - 0x14),                  # +0x14: bltu a3, a4, bail
        ANDES_LOAD_CONFIG_A5,                                    # +0x18: nds.addi.gp a5, &config[0]
        rv32_s(0x23, 0, R_A5, R_A4, 0x21),                       # +0x1c: sb   a4, 0x21(a5)
        rv32_j(R_RA, TFT_REFRESH_ADDR - (handler_addr + 0x20)),  # +0x20: jal  ra, 0x2001a4c0
        rv32_i(0x13, R_A4, 0, R_ZERO, 0xAA),                     # +0x24: addi a4, zero, 0xAA
        rv32_s(0x23, 0, R_S1, R_A4, 3),                          # +0x28: sb   a4, 3(s1)
        rv32_j(R_ZERO, VIA_REPLY_EPILOGUE - (handler_addr + 0x2c)),  # +0x2c: j 0x200115f0
        rv32_j(R_ZERO, ORIG_CMD03_TARGET - (handler_addr + 0x30)),   # +0x30: j 0x20011824 (bail)
    ]
    return b"".join(struct.pack("<I", w) for w in words)


def main() -> None:
    here = Path(__file__).resolve().parent
    clean_path = here / "gmk81_fw_clean.bin"
    out_path = here / "gmk81_fw_wireless_tft.bin"

    fw = bytearray(clean_path.read_bytes())
    orig_size = struct.unpack_from("<I", fw, 0x18)[0]
    assert orig_size == len(fw) == 0x1F8B4
    assert struct.unpack_from("<I", fw, VIA_JUMPTABLE_CMD03_OFF)[0] == ORIG_CMD03_TARGET
    assert struct.unpack_from("<I", fw, 0x11978)[0] == ANDES_LOAD_CONFIG_A5
    assert struct.unpack_from("<I", fw, orig_size - 4)[0] == telink_crc32(bytes(fw[:-4]))

    # Strip old 4-byte CRC, place handler at 0x1f8b0 (4-byte aligned), pad to 0x1f8f0 (+64 bytes)
    handler_off = orig_size - 4  # 0x1f8b0
    handler_addr = BASE + handler_off
    handler_bytes = build_handler(handler_addr)
    assert len(handler_bytes) == 52

    patched = bytearray(fw[:-4])
    patched.extend(handler_bytes)
    patched.extend(b"\xff" * (64 - len(handler_bytes)))  # pad cleanly to 0x1f8f0
    new_size = len(patched) + 4  # 0x1f8f4 (same %16 == 4 alignment as stock 0x1f8b4!)

    # Update fw_size header @ 0x18 and VIA jump-table cmd 0x03 @ 0x1ccd4
    struct.pack_into("<I", patched, 0x18, new_size)
    struct.pack_into("<I", patched, VIA_JUMPTABLE_CMD03_OFF, handler_addr)

    new_crc = telink_crc32(bytes(patched))
    patched.extend(struct.pack("<I", new_crc))
    assert len(patched) == new_size
    out_path.write_bytes(patched)

    print(f"Built patched firmware: {out_path}")
    print(f"  Stock size/CRC:   {orig_size:#x} / 0x69eb2ac5")
    print(f"  Patched size/CRC: {new_size:#x} / {new_crc:#010x}")
    print(f"  Jump table @ {BASE+VIA_JUMPTABLE_CMD03_OFF:#010x}: {ORIG_CMD03_TARGET:#010x} -> {handler_addr:#010x}")
    print(f"  Handler bytes ({len(handler_bytes)}B) @ {handler_addr:#010x}:")

    import capstone
    md = capstone.Cs(capstone.CS_ARCH_RISCV, capstone.CS_MODE_RISCV32 | capstone.CS_MODE_RISCVC)
    md.skipdata = True
    for insn in md.disasm(handler_bytes, handler_addr):
        note = ""
        if insn.address == handler_addr + 0x18:
            note = "  ; [Andes gp-rel load a5 = &config[0], verbatim from 0x20011978]"
        elif insn.address == handler_addr + 0x20:
            note = f"  ; -> {TFT_REFRESH_ADDR:#010x} (stock tft_refresh_display)"
        elif insn.address == handler_addr + 0x2C:
            note = f"  ; -> {VIA_REPLY_EPILOGUE:#010x} (stock VIA reply epilogue)"
        elif insn.address == handler_addr + 0x30:
            note = f"  ; -> {ORIG_CMD03_TARGET:#010x} (stock cmd 0x03 no-op)"
        print(f"    {insn.address:08x}: {insn.bytes.hex():8s} {insn.mnemonic:8s} {insn.op_str}{note}")


if __name__ == "__main__":
    main()
