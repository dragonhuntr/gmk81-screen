"""CLI for Zuoya GMK81 / GMK87 screen customization and agent-done pings."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from .protocol import (
    DISPLAY_HEIGHT,
    DISPLAY_WIDTH,
    GMK81Device,
    GMK81Error,
    PID_WIRED,
    encode_frame_rgb565,
    list_devices,
    load_image_frames,
    load_slot_cache,
)
from .renderer import ACCENTS, build_agent_done_gif, build_nyan_cat_gif, render_status_card
from .via import GMK81VIA

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"


def _progress(pos: int, total: int) -> None:
    pct = int((pos / total) * 100)
    bar_len = 24
    filled = int(bar_len * pct / 100)
    bar = "█" * filled + "░" * (bar_len - filled)
    print(f"\r  Uploading [{bar}] {pct:3d}% ({pos // 1024}/{total // 1024} KB)", end="", flush=True)
    if pos >= total:
        print()


def _wait_for_wired_device(timeout_s: float) -> None:
    deadline = time.monotonic() + timeout_s if timeout_s > 0 else float("inf")
    announced = False
    while time.monotonic() < deadline:
        devs = list_devices(include_all_interfaces=False)
        if any(d.product_id == PID_WIRED for d in devs):
            if announced:
                print("Detected wired GMK81 (0x320F:0x5055)!")
                time.sleep(0.5)
            return
        if not announced:
            print("Waiting for GMK81 in Wired/USB mode (0x320F:0x5055)... Plug in USB-C & flip mode switch to USB.")
            announced = True
        time.sleep(0.5)
    raise GMK81Error(f"Timed out after {timeout_s}s waiting for wired GMK81.")


def cmd_probe(args: argparse.Namespace) -> int:
    devs = list_devices(include_all_interfaces=True)
    if not devs:
        print("No Zuoya/Telink (0x320F) GMK81/GMK87 interfaces detected.")
        return 1

    print(f"Detected {len(devs)} GMK81/GMK87 HID interface(s):")
    for d in devs:
        marker = " <-- screen/config" if d.usage_page == 0xFF1C else ""
        print(
            f"  [{d.mode:6s}] {d.vendor_id:#06x}:{d.product_id:#06x} "
            f"if={d.interface_number} page={d.usage_page:#06x} usage={d.usage:#06x} "
            f"product={d.product_string!r}{marker}"
        )

    print("\nAttempting to read live 48-byte config...")
    with GMK81Device.open(prefer_wired=not args.wireless) as kb:
        cfg = kb.read_config()
        print(f"  Connected:    {kb.info.mode if kb.info else 'unknown'}")
        print(f"  Clock:        {cfg.read_datetime_str()}")
        print(f"  Active view:  {cfg.show_image} (0=clock, 1=Slot 1, 2=Slot 2)")
        print(f"  Slot 1 frames:{cfg.slot1_frames}")
        print(f"  Slot 2 frames:{cfg.slot2_frames}")
        print(f"  Frame delay:  {cfg.frame_delay_ms} ms")
        print(f"  Underglow:    effect={cfg.underglow_effect}, brightness={cfg.underglow_brightness}, rgb={cfg.underglow_rgb}")
        print(f"  Raw hex:      {cfg.raw.hex()}")
    return 0


def cmd_time(_: argparse.Namespace) -> int:
    with GMK81Device.open() as kb:
        cfg = kb.sync_time()
        print(f"Synced GMK81 clock to {cfg.read_datetime_str()}")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    labels = {0: "Clock / Default", 1: "Custom Slot 1", 2: "Custom Slot 2"}
    # Fast path: ~18ms patched VIA [0x03, 0x55, mode] (works Wired + 2.4GHz wireless, zero permissions!)
    try:
        with GMK81VIA.open(prefer_wired=not args.wireless) as via:
            if via.set_screen_slot(args.mode):
                print(f"Switched display to {args.mode} ({labels[args.mode]}) via {via.mode} VIA (~18ms)")
                return 0
    except GMK81Error:
        pass

    with GMK81Device.open(prefer_wired=not args.wireless) as kb:
        kb.show_slot(args.mode)
        print(f"Switched display to {args.mode} ({labels[args.mode]})")
    return 0


def cmd_upload(args: argparse.Namespace) -> int:
    if args.wait:
        _wait_for_wired_device(args.wait_timeout)

    slot1_frames = load_slot_cache(1)
    slot2_frames = load_slot_cache(2)
    suggested_delay: int | None = None

    if args.slot1:
        slot1_frames, d1 = load_image_frames(args.slot1, fit=args.fit, max_frames=args.max_frames)
        suggested_delay = d1 or suggested_delay
        print(f"Slot 1: {args.slot1} -> {len(slot1_frames)} frame(s) ({DISPLAY_WIDTH}x{DISPLAY_HEIGHT})")
    if args.slot2:
        slot2_frames, d2 = load_image_frames(args.slot2, fit=args.fit, max_frames=args.max_frames)
        suggested_delay = suggested_delay or d2
        print(f"Slot 2: {args.slot2} -> {len(slot2_frames)} frame(s) ({DISPLAY_WIDTH}x{DISPLAY_HEIGHT})")

    delay_ms = args.ms if args.ms is not None else (suggested_delay or 100)
    show = args.show if args.show is not None else (1 if args.slot1 else 2)

    with GMK81Device.open() as kb:
        cfg = kb.upload_slots(
            slot1_frames=slot1_frames,
            slot2_frames=slot2_frames,
            show=show,
            frame_delay_ms=delay_ms,
            progress_cb=_progress,
        )
        print(
            f"Done! Active view={cfg.show_image}, Slot1={cfg.slot1_frames}f, "
            f"Slot2={cfg.slot2_frames}f, delay={cfg.frame_delay_ms}ms"
        )
    return 0


def cmd_nyan(args: argparse.Namespace) -> int:
    nyan_path = Path(args.out) if args.out else (ASSETS_DIR / "nyan_cat.gif")
    build_nyan_cat_gif(nyan_path, frame_ms=args.ms)
    print(f"Rendered 6-frame 240x135 Nyan Cat GIF -> {nyan_path}")

    done_path = ASSETS_DIR / "agent_done.gif"
    if not done_path.exists():
        build_agent_done_gif(done_path)
        print(f"Rendered 6-frame 240x135 Agent Done GIF -> {done_path}")

    if args.render_only:
        return 0

    if args.wait:
        _wait_for_wired_device(args.wait_timeout)

    slot1_frames, _ = load_image_frames(nyan_path)
    slot2_frames, _ = load_image_frames(done_path) if args.with_agent_slot else (load_slot_cache(2), None)

    with GMK81Device.open() as kb:
        cfg = kb.upload_slots(
            slot1_frames=slot1_frames,
            slot2_frames=slot2_frames,
            show=1,
            frame_delay_ms=args.ms,
            progress_cb=_progress,
        )
        print(
            f"Nyan Cat is LIVE on Slot 1! (Slot1={cfg.slot1_frames}f, Slot2={cfg.slot2_frames}f, "
            f"delay={cfg.frame_delay_ms}ms)"
        )
    return 0


def cmd_card(args: argparse.Namespace) -> int:
    img = render_status_card(
        title=args.title,
        subtitle=args.subtitle,
        badge=args.badge,
        status=args.status,
    )
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        img.save(out)
        print(f"Saved preview -> {out}")
        if not args.upload:
            return 0

    frame = encode_frame_rgb565(img)
    slot1_frames = [frame] if args.slot == 1 else load_slot_cache(1)
    slot2_frames = [frame] if args.slot == 2 else load_slot_cache(2)

    with GMK81Device.open() as kb:
        kb.upload_slots(slot1_frames, slot2_frames, show=args.slot, progress_cb=_progress)
        print(f"Displayed custom card on Slot {args.slot}!")
    return 0


def cmd_ping(args: argparse.Namespace) -> int:
    """Ping the user on the GMK81 when an AI agent finishes."""
    accent = ACCENTS.get(args.status, ACCENTS["done"])

    if args.rgb_only:
        with GMK81VIA.open(prefer_wired=not args.wireless) as via:
            via.flash_alert(status=args.status, duration_s=args.revert or 2.4)
            print(f"Wireless/VIA RGB ping complete ({via.mode}, status={args.status})")
        return 0

    # Fast path (non-live): ~18ms patched VIA [0x03, 0x55, 2] works BOTH Wired AND 2.4GHz wirelessly!
    if not args.live:
        try:
            with GMK81VIA.open(prefer_wired=not args.wireless) as via:
                if via.set_screen_slot(2):
                    print(f"Instant TFT ping triggered via {via.mode} VIA (Slot 2, status={args.status})")
                    if args.flash_rgb:
                        via.flash_alert(status=args.status, duration_s=min(args.revert or 2.4, 2.4))
                    if args.revert > 0:
                        rem = args.revert - (min(args.revert, 2.4) if args.flash_rgb else 0)
                        if rem > 0:
                            time.sleep(rem)
                        target = args.revert_to if args.revert_to is not None else 1
                        via.set_screen_slot(target)
                        if args.flash_rgb:
                            # flash_alert() triggered VIA 0x07/0x83 which persisted Slot 2 to flash;
                            # re-commit the reverted slot so 2.4GHz sleep/wake doesn't snap back to Slot 2.
                            cur = via.get_lighting()
                            via.set_lighting(cur)
                        print(f"Reverted display to mode {target} via {via.mode} VIA")
                    return 0
        except GMK81Error:
            pass

    try:
        # 0xFF1C screen control is wired-only (0x5055); unless --wireless explicitly forces it,
        # skip straight to instant VIA 0xFF60 RGB ping when only the 2.4GHz dongle (0x5088) is connected.
        if not args.wireless and not any(d.product_id == PID_WIRED for d in list_devices(include_all_interfaces=False)):
            raise GMK81Error("Wired GMK81 (0x5055) not connected")
        kb = GMK81Device.open(prefer_wired=not args.wireless)
    except GMK81Error as screen_err:
        if args.live:
            raise
        # Seamless zero-permission fallback over 2.4GHz VIA RGB channel
        try:
            with GMK81VIA.open(prefer_wired=not args.wireless) as via:
                via.flash_alert(status=args.status, duration_s=args.revert or 2.4)
                print(
                    f"Wireless {via.mode} VIA RGB ping sent (status={args.status}; "
                    f"plug in USB-C for TFT screen flip)"
                )
            return 0
        except GMK81Error:
            raise screen_err

    with kb:
        orig_cfg = kb.read_config()

        if args.live:
            img = render_status_card(
                title=args.title,
                subtitle=args.subtitle,
                badge=args.badge,
                status=args.status,
            )
            frame = encode_frame_rgb565(img)
            slot1 = load_slot_cache(1)
            kb.upload_slots(slot1, [frame], show=2, progress_cb=_progress)
        else:
            # Instant zero-flash ping: flip to preloaded Slot 2 alert + optional RGB pulse
            alert_cfg = orig_cfg.copy()
            alert_cfg.show_image = 2
            alert_cfg.set_datetime()
            if args.flash_rgb:
                alert_cfg.underglow_rainbow = 0
                alert_cfg.underglow_rgb = accent
                alert_cfg.underglow_brightness = 9
            kb.write_config(alert_cfg)
            print(f"Instant ping triggered (Slot 2, status={args.status})")

        if args.revert > 0:
            time.sleep(args.revert)
            restore_cfg = orig_cfg.copy()
            if args.revert_to is not None:
                restore_cfg.show_image = args.revert_to
            restore_cfg.set_datetime()
            kb.write_config(restore_cfg)
            print(f"Reverted display to mode {restore_cfg.show_image}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="gmk81",
        description="Native macOS/Linux screen controller & agent notifier for Zuoya GMK81 / GMK87",
    )
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("probe", help="Inspect connected GMK81 HID interfaces & read live config")
    sp.add_argument("--wireless", action="store_true", help="Prefer 2.4GHz dongle (0x5088) over wired USB")
    sp.set_defaults(func=cmd_probe)

    st = sub.add_parser("time", help="Sync system clock to GMK81")
    st.set_defaults(func=cmd_time)

    ss = sub.add_parser("show", help="Instantly switch display (0=clock, 1=Slot 1, 2=Slot 2)")
    ss.add_argument("mode", type=int, choices=(0, 1, 2))
    ss.add_argument("--wireless", action="store_true", help="Prefer 2.4GHz dongle (0x5088) over wired USB")
    ss.set_defaults(func=cmd_show)

    su = sub.add_parser("upload", help="Upload static PNG/JPG or animated GIF to Slot 1 and/or Slot 2")
    su.add_argument("--slot1", type=Path, help="Image or GIF for Slot 1")
    su.add_argument("--slot2", type=Path, help="Image or GIF for Slot 2")
    su.add_argument("--ms", type=int, default=None, help="Frame delay in ms (>=60)")
    su.add_argument("--show", type=int, choices=(0, 1, 2), default=None, help="Display mode after upload")
    su.add_argument("--fit", choices=("cover", "contain", "stretch"), default="cover")
    su.add_argument("--max-frames", type=int, default=None, help="Cap frames decoded per GIF")
    su.add_argument("--wait", action="store_true", help="Wait for wired USB-C GMK81 to be plugged in")
    su.add_argument("--wait-timeout", type=float, default=0, help="Wait timeout in seconds (0=forever)")
    su.set_defaults(func=cmd_upload)

    sn = sub.add_parser("nyan", help="Render & upload 6-frame pixel-art Nyan Cat to Slot 1")
    sn.add_argument("--ms", type=int, default=90, help="Animation frame delay in ms (default: 90)")
    sn.add_argument("--out", type=Path, default=None, help="Output GIF path")
    sn.add_argument("--render-only", action="store_true", help="Only generate the GIF without uploading")
    sn.add_argument("--with-agent-slot", action="store_true", default=True, help="Also preload Agent Done GIF in Slot 2")
    sn.add_argument("--no-agent-slot", action="store_false", dest="with_agent_slot")
    sn.add_argument("--wait", action="store_true", help="Wait for wired USB-C GMK81 to be plugged in")
    sn.add_argument("--wait-timeout", type=float, default=0, help="Wait timeout in seconds (0=forever)")
    sn.set_defaults(func=cmd_nyan)

    sc = sub.add_parser("card", help="Render and/or upload a custom 240x135 status card")
    sc.add_argument("title", help="Main headline")
    sc.add_argument("--subtitle", default="", help="Secondary detail text")
    sc.add_argument("--badge", default="GMK81", help="Top status pill text")
    sc.add_argument("--status", choices=tuple(ACCENTS.keys()), default="done")
    sc.add_argument("--slot", type=int, choices=(1, 2), default=2)
    sc.add_argument("--out", type=Path, default=None, help="Save PNG preview to path")
    sc.add_argument("--upload", action="store_true", help="Also upload when --out is given")
    sc.set_defaults(func=cmd_card)

    sping = sub.add_parser("ping", help="Trigger an agent-done notification on the GMK81")
    sping.add_argument("title", nargs="?", default="Task Complete", help="Headline (used in --live mode)")
    sping.add_argument("--subtitle", default="Agent finished — check terminal")
    sping.add_argument("--badge", default="AGENT DONE")
    sping.add_argument("--status", choices=tuple(ACCENTS.keys()), default="done")
    sping.add_argument("--live", action="store_true", help="Render & upload live text card to Slot 2 (~2s)")
    sping.add_argument("--flash-rgb", action="store_true", help="Also set underglow RGB to status color during alert")
    sping.add_argument("--rgb-only", action="store_true", help="Pulse keyboard RGB via VIA 0xFF60 (works wirelessly over 2.4GHz with zero permissions)")
    sping.add_argument("--revert", type=float, default=0, help="Auto-revert after N seconds (0=stay)")
    sping.add_argument("--revert-to", type=int, choices=(0, 1, 2), default=None, help="Mode to revert to (default: previous)")
    sping.add_argument("--wireless", action="store_true", help="Prefer 2.4GHz dongle (0x5088) over wired USB")
    sping.set_defaults(func=cmd_ping)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except GMK81Error as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
