"""Better Number Format — customizable number formatting & K-abbreviations for BL2.

Reformats numbers on weapon and item cards with configurable thousand &
decimal separators and smart K abbreviations. The bottom-left health and
shield counters use the same thousand separator and are never abbreviated.

Features:
  - Separate Thousand Separator and Decimal Separator spinners.
  - User-configurable K abbreviation threshold (digits 4 to 9).
  - Separate K and M decimal places, with trailing zero suppression.
  - K and M suffixes can be toggled. Optional gap and color on the letter.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import threading
import time
from pathlib import Path
from collections import deque
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, TextIO
from urllib.request import Request, urlopen

from unrealsdk import find_class, logging
from unrealsdk.hooks import Block, Type, prevent_hooking_direct_calls
from unrealsdk.unreal import BoundFunction, UObject, WrappedStruct

from mods_base import (
    BoolOption,
    ButtonOption,
    MODS_DIR,
    SliderOption,
    SpinnerOption,
    build_mod,
    command,
    hook,
)

assert __import__("mods_base").__version_info__ >= (1, 12), "Please update the SDK"
assert __import__("unrealsdk").__version_info__ >= (3, 2, 0), "Please update the SDK"

_LOG = "[Better Number Format]"
_MOD_VERSION = "1.3.2"
logging.info(f"{_LOG} Loading module (v{_MOD_VERSION}, Willow2 / mods_base)")

# ═══════════════════════════════════════════════════════════════════════════
#  Separator Options & Mappings
# ═══════════════════════════════════════════════════════════════════════════

THOUSAND_CHOICES: list[str] = [
    "Comma (,)",
    "Dot (.)",
    "Space ( )",
    "Apostrophe (')",
    "None",
]

THOUSAND_MAP: dict[str, str] = {
    "Comma (,)": ",",
    "Dot (.)": ".",
    "Space ( )": " ",
    "Apostrophe (')": "'",
    "None": "",
}

DECIMAL_CHOICES: list[str] = [
    "Dot (.)",
    "Comma (,)",
    "Space ( )",
    "Apostrophe (')",
]

DECIMAL_MAP: dict[str, str] = {
    "Dot (.)": ".",
    "Comma (,)": ",",
    "Space ( )": " ",
    "Apostrophe (')": "'",
}


# ═══════════════════════════════════════════════════════════════════════════
#  Mod Options Menu Controls
# ═══════════════════════════════════════════════════════════════════════════

thousand_separator = SpinnerOption(
    "Thousand Separator",
    "Comma (,)",
    THOUSAND_CHOICES,
    wrap_enabled=True,
    description=(
        "Symbol used to group thousands on item cards and on the health "
        "and shield counters (e.g. 12,500 vs 12.500 vs 12 500). "
        "Health and shield get this separator only. They are never abbreviated with K or M."
    ),
)

decimal_separator = SpinnerOption(
    "Decimal Separator",
    "Dot (.)",
    DECIMAL_CHOICES,
    wrap_enabled=True,
    description="Symbol used for decimal points (e.g. 125.4K vs 125,4K).",
)

k_threshold_digits = SliderOption(
    "K Threshold (digits)",
    5,     # value (default 5 = 10,000+)
    4,     # min_value
    9,     # max_value
    1,     # step
    True,  # is_integer
    description=(
        "Minimum number of integer digits before abbreviating with K.\n"
        "  4 = 1,000+  |  5 = 10,000+  |  6 = 100,000+  |  7 = 1,000,000+\n"
        "Example at 5: 9,999 stays as-is, 10,000 -> 10K."
    ),
)

k_decimal_places = SliderOption(
    "K Decimal Places",
    1,     # value (default 1)
    0,     # min_value
    3,     # max_value
    1,     # step
    True,  # is_integer
    description=(
        "Decimal places for the K suffix.\n"
        "Trailing zeros are omitted (100.0K -> 100K).\n"
        "Decimals only display if at least one digit is non-zero."
    ),
)

m_decimal_places = SliderOption(
    "M Decimal Places",
    1,     # value (default 1, independent of K)
    0,     # min_value
    3,     # max_value
    1,     # step
    True,  # is_integer
    description=(
        "Decimal places for the M suffix.\n"
        "Trailing zeros are omitted (10.0M -> 10M).\n"
        "Decimals only display if at least one digit is non-zero."
    ),
)

k_suffix = BoolOption(
    "K Suffix (K)",
    True,
    description=(
        "Abbreviate item-card numbers that reach the K threshold with 'K' (e.g. 100,000 -> 100K).\n"
        "Off leaves those numbers fully written.\n"
        "Health and shield counters are never abbreviated."
    ),
)

millions_suffix = BoolOption(
    "Millions Suffix (M)",
    True,
    description=(
        "Abbreviate item-card numbers >= 1,000,000 with 'M' instead of 'K' (e.g. 1.2M vs 1,234.6K).\n"
        "Health and shield counters are never abbreviated."
    ),
)

suffix_gap = BoolOption(
    "Suffix Gap",
    True,
    description="Insert a space between the number and the K or M letter (100 K, 1.2 M).",
)

show_total = BoolOption(
    "Show total damage",
    True,
    description=(
        "Show combined damage after multi-projectile damage on weapon cards. "
        "The total follows the selected K/M settings (e.g. 8,979x6=53.9 K). "
        "Does not affect the equipped-weapon quick-look card."
    ),
)

debug_logging = SpinnerOption(
    "Debug Logging",
    "Off",
    ["Off", "On"],
    wrap_enabled=False,
    description=(
        "Trace card formatting, quick-look updates, and HUD separator events "
        "to the console and sdk_mods/BetterNumberFormat_debug.log. "
        "HUD lines cover health, shield, the equipped card, inventory, "
        "the pause menu, weapon-switch redraws, and throttled pickup updates. "
        "Use nv_debug_dump to print the recent in-memory trace."
    ),
)

SUFFIX_COLOR_CHOICES: list[str] = [
    "White",
    "Red",
    "Yellow",
    "Blue",
    "Cyan",
    "Green",
    "Black",
]

SUFFIX_COLOR_MAP: dict[str, str] = {
    "White": "#FFFFFF",
    "Red": "#FF2020",
    "Yellow": "#FFE400",
    "Blue": "#4DA6FF",
    "Cyan": "#86D8DC",
    "Green": "#3DFF4A",
    "Black": "#000000",
}

k_suffix_color = SpinnerOption(
    "K Suffix Color",
    "Cyan",
    SUFFIX_COLOR_CHOICES,
    wrap_enabled=True,
    description="Color of the K letter.",
)

m_suffix_color = SpinnerOption(
    "M Suffix Color",
    "Cyan",
    SUFFIX_COLOR_CHOICES,
    wrap_enabled=True,
    description="Color of the M letter.",
)


# ═══════════════════════════════════════════════════════════════════════════
#  Core Formatting Function
# ═══════════════════════════════════════════════════════════════════════════

def format_custom_number(
    value: float | int | Decimal,
    *,
    styled_suffix: bool = True,
) -> str:
    """Format *value* according to the current mod settings.

    Returns the formatted string.  Never raises.

    Rules:
      - Uses selected thousand and decimal separators.
      - Numbers with integer digits >= k_threshold_digits are abbreviated
        when the matching suffix option is on.
      - K uses K Decimal Places; M uses M Decimal Places.
      - Trailing decimal zeros are omitted: if all decimal digits are zero,
        no decimal point is shown (e.g. 100.0K -> 100K, 10.0M -> 10M).
      - If any decimal digit is non-zero, the decimals are displayed.
    """
    try:
        t_sep = THOUSAND_MAP.get(thousand_separator.value, ",")
        d_sep = DECIMAL_MAP.get(decimal_separator.value, ".")
        threshold: int = int(k_threshold_digits.value)

        negative = value < 0
        abs_val = abs(value)

        # Count integer digits (for K/M threshold check)
        int_digits = len(str(int(abs_val))) if abs_val >= 1 else 1
        use_m = millions_suffix.value and int_digits >= 7
        use_k = k_suffix.value and not use_m

        if int_digits >= threshold and (use_m or use_k):
            if use_m:
                divisor = (
                    Decimal(1_000_000)
                    if isinstance(abs_val, Decimal)
                    else 1000000.0
                )
                suffix = "M"
                decimals = int(m_decimal_places.value)
            else:
                divisor = (
                    Decimal(1_000)
                    if isinstance(abs_val, Decimal)
                    else 1000.0
                )
                suffix = "K"
                decimals = int(k_decimal_places.value)

            abbr_val = abs_val / divisor
            if styled_suffix:
                styled = _style_suffix(suffix)
            else:
                gap = " " if suffix_gap.value else ""
                styled = f"{gap}{suffix}"
            if decimals == 0:
                int_str = str(int(round(abbr_val)))
                formatted = _add_thousands_separator(int_str, t_sep) + styled
            else:
                formatted_str = f"{abbr_val:.{decimals}f}"
                int_part, dec_part = formatted_str.split(".", 1)
                int_str = _add_thousands_separator(int_part, t_sep)
                # Smart decimal rule: omit if all digits are zero
                if any(c != "0" for c in dec_part):
                    formatted = f"{int_str}{d_sep}{dec_part}{styled}"
                else:
                    formatted = f"{int_str}{styled}"
        else:
            has_fraction = (
                isinstance(value, float) and not value.is_integer()
            ) or (
                isinstance(value, Decimal)
                and value != value.to_integral_value()
            )
            if has_fraction:
                val_str = (
                    format(abs_val.normalize(), "f")
                    if isinstance(value, Decimal)
                    else str(abs_val)
                )
                if "." in val_str:
                    int_part, dec_part = val_str.split(".", 1)
                    dec_part = dec_part.rstrip("0")
                    if any(c != "0" for c in dec_part):
                        int_str = _add_thousands_separator(int_part, t_sep)
                        formatted = f"{int_str}{d_sep}{dec_part}"
                    else:
                        formatted = _add_thousands_separator(int_part, t_sep)
                else:
                    formatted = _add_thousands_separator(val_str, t_sep)
            else:
                int_str = str(int(round(abs_val)))
                formatted = _add_thousands_separator(int_str, t_sep)

        if negative:
            formatted = "-" + formatted

        return formatted

    except Exception:  # noqa: BLE001
        return str(value)


def _style_suffix(letter: str) -> str:
    """Gap and color markup for a K or M letter. The number itself is unchanged."""
    gap = " " if suffix_gap.value else ""
    choice = k_suffix_color.value if letter == "K" else m_suffix_color.value
    color = SUFFIX_COLOR_MAP.get(choice, "#FFFFFF")
    return f'{gap}<font color="{color}">{letter}</font>'


_HUD_POOL_FIELDS = {
    "health": "p1.health.health_disp",
    "shield": "p1.shield.shield_disp",
}
_HUD_SEPARATOR_CHARS = frozenset(",.' ")
_hud_applied: dict[str, tuple[int, str]] = {}
_hud_error_logged = False
_settle_frames = 0
_hud_force_until = 0.0
_hud_check_at = 0.0
_health_log_raw = ""
_health_log_at = 0.0
_driving = False
_health_needs_resync = False
_equipped_card_needs_resync = False
_equipped_card_refresh_frames = 0
_health_stuck_count = 0
_debug_hud_block: str | None = None
_pickup_trace_at = 0.0
_pickup_trace_state: str | None = None
_pickup_trace_calls = 0
_HUD_CHECK_GAP = 0.25
_HUD_REDRAW_HOLD = 0.6
_PICKUP_TRACE_MIN_GAP = 0.25
_PICKUP_TRACE_SUMMARY_GAP = 1.0


def _format_hud_pool_text(text: str) -> str | None:
    """Group a plain health or shield integer. Never apply K or M."""
    if not isinstance(text, str) or not text:
        return None
    digits: list[str] = []
    for ch in text:
        if ch.isdigit():
            digits.append(ch)
        elif ch not in _HUD_SEPARATOR_CHARS:
            return None
    if not digits:
        return None
    sep = THOUSAND_MAP.get(thousand_separator.value, ",")
    formatted = _add_thousands_separator("".join(digits), sep)
    if formatted == text:
        return None
    return formatted


def _hud_movie() -> UObject | None:
    from mods_base import get_pc

    pc = get_pc()
    if pc is None:
        return None
    return pc.GetHUDMovie()


def _hud_field(movie: UObject, kind: str) -> Any | None:
    """Look up one text field. Do not keep the object; the movie replaces it."""
    gfx_cls = find_class("GFxUI.GFxObject")
    return movie.GetVariableObject(_HUD_POOL_FIELDS[kind], gfx_cls)


def _read_player_pools() -> dict[str, int] | None:
    from mods_base import get_pc

    pc = get_pc()
    if pc is None:
        return None
    pawn = getattr(pc, "Pawn", None)
    if pawn is None:
        return None
    return {
        "health": int(pawn.GetHealth()),
        "shield": int(pawn.GetShieldStrength()),
    }


def _game_is_paused(viewport: UObject | None) -> bool:
    try:
        if viewport is not None and getattr(viewport, "bShowPauseMenu", False):
            return True
        from mods_base import get_pc

        pc = get_pc()
        world = getattr(pc, "WorldInfo", None) if pc is not None else None
        return getattr(world, "Pauser", None) is not None
    except Exception:  # noqa: BLE001
        return False


def _remember_hud_pool(kind: str, text: str) -> None:
    digits = "".join(ch for ch in text if ch.isdigit())
    if not digits:
        return
    sep = THOUSAND_MAP.get(thousand_separator.value, ",")
    _hud_applied[kind] = (int(digits), sep)


def _write_hud_pool(movie: UObject, kind: str, formatted: str) -> None:
    field = _hud_field(movie, kind)
    if field is None:
        return
    field.SetText(formatted)
    _remember_hud_pool(kind, formatted)
    _debug_hud(f"{kind} set to {formatted!r}")


def _refresh_idle_hud_pools() -> None:
    """Group the shield once per value. Health follows the text on screen."""
    pools = _read_player_pools()
    if pools is None:
        return
    sep = THOUSAND_MAP.get(thousand_separator.value, ",")
    pending = [
        (kind, value)
        for kind, value in pools.items()
        if kind != "health" and _hud_applied.get(kind) != (value, sep)
    ]
    if not pending:
        return
    movie = _hud_movie()
    if movie is None:
        return
    for kind, value in pending:
        _write_hud_pool(movie, kind, _add_thousands_separator(str(value), sep))


def _debug_health_regroup(raw: str, formatted: str, source: str = "read") -> None:
    """Log a repeated health rewrite at most once a second."""
    global _health_log_raw, _health_log_at
    now = time.perf_counter()
    key = f"{source}:{raw}"
    if key == _health_log_raw and now - _health_log_at < 1.0:
        return
    _health_log_raw = key
    _health_log_at = now
    _debug_hud(f"health {source} {raw!r} -> {formatted!r}")


def _player_is_driving() -> bool:
    from mods_base import get_pc

    pc = get_pc()
    if pc is None:
        return False
    for pawn in (getattr(pc, "Pawn", None), getattr(pc, "MyWillowPawn", None)):
        if pawn is None:
            continue
        if getattr(pawn, "DrivenVehicle", None) is not None:
            return True
        cls = getattr(getattr(pawn, "Class", None), "Name", "")
        if "Vehicle" in str(cls):
            return True
    return False


def _watch_vehicle_exit() -> None:
    """Leaving a vehicle leaves the health bar's float32 interp target slightly off,
    causing UpdateHealth to rewrite the plain number every frame until cached values reset.
    """
    global _driving, _health_needs_resync
    driving = _player_is_driving()
    if _driving and not driving:
        _health_needs_resync = True
        _debug_hud("left vehicle")
    _driving = driving


def _restore_health_if_raw(movie: UObject, source: str = "read") -> bool:
    """Group the health readout after the game has written it."""
    global _health_stuck_count, _equipped_card_needs_resync
    field = _hud_field(movie, "health")
    if field is None:
        return False
    text = field.GetText()
    if not isinstance(text, str):
        return False
    formatted = _format_hud_pool_text(text)
    if formatted is None:
        _health_stuck_count = 0
        _remember_hud_pool("health", text)
        return False
    sep = THOUSAND_MAP.get(thousand_separator.value, ",")
    digits = "".join(ch for ch in text if ch.isdigit())
    if digits and _hud_applied.get("health") == (int(digits), sep):
        _health_stuck_count += 1
        if _health_stuck_count >= 2 and hasattr(movie, "InitCachedValues"):
            _health_stuck_count = 0
            movie.InitCachedValues()
            _equipped_card_needs_resync = True
            _schedule_settled_restore(2)
            _debug_hud("reset HUD cached values after repeated raw health")
            return False
    else:
        _health_stuck_count = 0
    field.SetText(formatted)
    _remember_hud_pool("health", formatted)
    _debug_health_regroup(text, formatted, source)
    return True


def _restore_visible_hud_pools(movie: UObject) -> None:
    """Put separators back after a redraw replaced them with raw integers."""
    _restore_health_if_raw(movie)
    field = _hud_field(movie, "shield")
    if field is None:
        return
    text = field.GetText()
    if not isinstance(text, str):
        return
    formatted = _format_hud_pool_text(text)
    if formatted is None:
        _remember_hud_pool("shield", text)
        return
    field.SetText(formatted)
    _remember_hud_pool("shield", formatted)
    _debug_hud(f"shield {text!r} -> {formatted!r}")


def _hud_is_blocked(viewport: UObject | None) -> bool:
    """Pause and inventory both rebuild the HUD. Leave it alone until they close."""
    if _game_is_paused(viewport):
        return True
    try:
        from mods_base import get_pc

        pc = get_pc()
        return bool(pc is not None and getattr(pc, "bStatusMenuOpen", False))
    except Exception:  # noqa: BLE001
        return False


def _schedule_settled_restore(frames: int = 6) -> None:
    """Write separators again only after this HUD rebuild has finished."""
    global _settle_frames, _hud_force_until
    _hud_force_until = 0.0
    _settle_frames = max(_settle_frames, frames)


def _maintain_hud_numbers() -> None:
    """Re-read the visible health and shield a few times a second and group plain ones."""
    global _hud_check_at
    now = time.perf_counter()
    if now < _hud_check_at:
        return
    _hud_check_at = now + _HUD_CHECK_GAP
    movie = _hud_movie()
    if movie is None:
        return
    _restore_visible_hud_pools(movie)


def _note_hud_redraw() -> None:
    """Health and shield were redrawn. Group those counters again for a short while."""
    global _hud_force_until
    if _settle_frames:
        return
    fresh = time.perf_counter() >= _hud_force_until
    _hud_applied.clear()
    _hud_force_until = time.perf_counter() + _HUD_REDRAW_HOLD
    if fresh:
        _debug_hud("world drop redraw")


def _restore_hud_pool_text() -> None:
    """Put the raw integers back when the mod is turned off."""
    _hud_applied.clear()
    try:
        movie = _hud_movie()
        if movie is None:
            return
        for kind in _HUD_POOL_FIELDS:
            field = _hud_field(movie, kind)
            if field is None:
                continue
            plain = field.GetText()
            if not isinstance(plain, str) or not plain:
                continue
            if any(ch not in _HUD_SEPARATOR_CHARS and not ch.isdigit() for ch in plain):
                continue
            digits = "".join(ch for ch in plain if ch.isdigit())
            if digits and digits != plain:
                field.SetText(digits)
    except Exception:  # noqa: BLE001
        pass


def _add_thousands_separator(int_str: str, sep: str) -> str:
    """Insert the specified separator into the integer string every 3 digits."""
    if not sep or len(int_str) <= 3:
        return int_str

    chars: list[str] = []
    for i, ch in enumerate(reversed(int_str)):
        if i > 0 and i % 3 == 0:
            chars.append(sep)
        chars.append(ch)
    return "".join(reversed(chars))


# ═══════════════════════════════════════════════════════════════════════════
#  Regex Helper: Find numbers inside a larger string and reformat them
# ═══════════════════════════════════════════════════════════════════════════

_NUM_RE = re.compile(
    r"""
    (?<![#A-Za-z,\dxX.\'])  # not inside a word or a #RRGGBB color
    (?P<number>-?\d+\.?\d*) # the number: optional sign, digits, optional decimal
    (?:
        \s*(?P<bare_suffix>[KkMm])                  # bare suffix, with or without a gap
        | \s*<font\b[^>]*>(?P<styled_suffix>[KkMm])</font>
    )?
    (?:
        (?P<multiplier_prefix>\s*[xX])(?P<multiplier>\d+)
        | \[projectilecount\](?P<marked_multiplier>[xX]\d+)\[-projectilecount\]
        | (?P<font_multiplier_markup><font\b[^>]*>(?P<font_multiplier>[xX]\d+)</font>)
    )?
    (?:
        \s*=\s*(?P<total>
            -?\d(?:[\d,.' ]*\d)?
            (?:\s*(?:[KkMm]|<font\b[^>]*>[KkMm]</font>))?
        )
    )?  # total already added by this mod
    (?!                   # NOT followed by…
        [%\d,.\'<]        #   percent, digit, separator, or a tag
        | [a-jl-ln-wy-zA-JL-LN-WY-Z]  # any letter except K/k/M/m and x
        | [xX](?!\d)      #   x is only allowed when followed by a multiplier
    )
    """,
    re.VERBOSE | re.IGNORECASE,
)
_FONT_MULTIPLIER_RE = re.compile(
    r"<font\b[^>]*>([xX]\d+)</font>",
    re.IGNORECASE,
)
_HTML_TAG_RE = re.compile(r"(<[^>]*>)")
_PELLET_TOTAL_HTML_RE = re.compile(
    r"(?P<multiplier><font\b[^>]*>[xX]\d+</font>|[xX]\d+)"
    r"\s*=\s*-?\d(?:[\d,.' ]*\d)?"
    r"(?:\s*(?:[KkMm]|<font\b[^>]*>[KkMm]</font>))?",
    re.IGNORECASE,
)


_DEBUG_CACHE_LIMIT = 256
_DEBUG_CACHE: deque[str] = deque(maxlen=_DEBUG_CACHE_LIMIT)
DEBUG_FILE = MODS_DIR / "BetterNumberFormat_debug.log"
_DEBUG_FILE_FLUSH_INTERVAL = 64
_DEBUG_FILE_HANDLE: TextIO | None = None
_DEBUG_FILE_PENDING = 0


def _append_debug_file(message: str) -> None:
    global _DEBUG_FILE_HANDLE, _DEBUG_FILE_PENDING
    try:
        if _DEBUG_FILE_HANDLE is None:
            _DEBUG_FILE_HANDLE = DEBUG_FILE.open("a", encoding="utf-8")
        _DEBUG_FILE_HANDLE.write(
            f"{datetime.now().isoformat(timespec='seconds')} {message}\n"
        )
        _DEBUG_FILE_PENDING += 1
        if _DEBUG_FILE_PENDING >= _DEBUG_FILE_FLUSH_INTERVAL:
            _flush_debug_file()
    except Exception as exc:
        logging.warning(f"{_LOG} Could not write debug file: {exc!r}")
        _close_debug_file()


def _flush_debug_file() -> None:
    global _DEBUG_FILE_PENDING
    if _DEBUG_FILE_HANDLE is None:
        return
    try:
        _DEBUG_FILE_HANDLE.flush()
        _DEBUG_FILE_PENDING = 0
    except Exception as exc:
        logging.warning(f"{_LOG} Could not flush debug file: {exc!r}")


def _close_debug_file() -> None:
    global _DEBUG_FILE_HANDLE, _DEBUG_FILE_PENDING
    if _DEBUG_FILE_HANDLE is None:
        return
    handle = _DEBUG_FILE_HANDLE
    _DEBUG_FILE_HANDLE = None
    _DEBUG_FILE_PENDING = 0
    try:
        handle.close()
    except Exception as exc:
        logging.warning(f"{_LOG} Could not close debug file: {exc!r}")


def _debug_log(message: str) -> None:
    if debug_logging.value != "On":
        _close_debug_file()
        return
    _DEBUG_CACHE.append(message)
    logging.info(f"{_LOG} DEBUG {message}")
    _append_debug_file(message)


def _debug_reformat(context: str, original: str, formatted: str) -> None:
    if debug_logging.value == "On" and original != formatted:
        _debug_log(f"{context}: {original!r} -> {formatted!r}")


def _debug_hud(message: str) -> None:
    """HUD separator events. Off leaves the log untouched."""
    if debug_logging.value != "On":
        return
    _debug_log(f"HUD {message}")
    _flush_debug_file()


def _trace_pickup_update(ret: Any) -> None:
    """Trace pickup-card refreshes on state changes, with periodic call summaries."""
    global _pickup_trace_at, _pickup_trace_state, _pickup_trace_calls
    if debug_logging.value != "On":
        _pickup_trace_at = 0.0
        _pickup_trace_state = None
        _pickup_trace_calls = 0
        return

    now = time.perf_counter()
    _pickup_trace_calls += 1
    if ret is None or isinstance(ret, (bool, int, float, str)):
        state = f"{type(ret).__name__}:{ret!r}"
    else:
        state = type(ret).__name__

    elapsed = now - _pickup_trace_at
    state_changed = state != _pickup_trace_state
    if _pickup_trace_at and elapsed < _PICKUP_TRACE_SUMMARY_GAP and (
        not state_changed or elapsed < _PICKUP_TRACE_MIN_GAP
    ):
        return

    hold_remaining = max(0.0, _hud_force_until - now)
    _debug_hud(
        f"SetCanPickupItem POST ret={state}; calls={_pickup_trace_calls}; "
        f"settle_frames={_settle_frames}; redraw_hold={hold_remaining:.2f}s"
    )
    _pickup_trace_at = now
    _pickup_trace_state = state
    _pickup_trace_calls = 0


def _schedule_equipped_card_refresh(reason: str, frames: int = 4) -> None:
    global _equipped_card_refresh_frames
    was_pending = _equipped_card_refresh_frames > 0
    _equipped_card_refresh_frames = max(_equipped_card_refresh_frames, frames)
    if not was_pending:
        _debug_hud(f"queued equipped-card refresh after {reason}")


def _rewrite_stat_text(
    entry: object,
    field: str,
    *,
    styled_suffix: bool = False,
    show_pellet_total: bool | None = None,
    preserve_multiplier_markup: bool = False,
    context: str,
) -> bool:
    """Reformat one string field on a stat row. Returns whether it changed."""
    text = getattr(entry, field, None)
    if not isinstance(text, str):
        return False
    new_text = _reformat_number_in_string(
        text,
        styled_suffix=styled_suffix,
        show_pellet_total=show_pellet_total,
        preserve_multiplier_markup=preserve_multiplier_markup,
        context=context,
    )
    if new_text == text:
        return False
    setattr(entry, field, new_text)
    return True


def _rewrite_stat_entries(
    stats: Any,
    *,
    styled_suffix: bool = False,
    show_pellet_total: bool | None = None,
    preserve_multiplier_markup: bool = False,
    context: str,
) -> bool:
    """Reformat the number fields on each row of a card stat array."""
    _debug_log(f"{context}: scanning {type(stats).__name__}")
    modified = False
    for idx, entry in enumerate(stats):
        if isinstance(entry, str):
            new_text = _reformat_number_in_string(
                entry,
                styled_suffix=styled_suffix,
                show_pellet_total=show_pellet_total,
                preserve_multiplier_markup=preserve_multiplier_markup,
                context=f"{context}[{idx}]",
            )
            if new_text != entry:
                stats[idx] = new_text
                modified = True
            continue
        for field in ("ValueText", "AuxText", "NewValueText", "NewAuxText"):
            modified = _rewrite_stat_text(
                entry,
                field,
                styled_suffix=styled_suffix,
                show_pellet_total=show_pellet_total,
                preserve_multiplier_markup=preserve_multiplier_markup,
                context=f"{context}[{idx}].{field}",
            ) or modified
    return modified


_STAT_TEXT_ARGS = ("ValueText", "NewValueText", "AuxText", "NewAuxText")


def _call_with_updated_args(
    func: BoundFunction,
    args: WrappedStruct,
    updates: dict[str, Any],
) -> type[Block]:
    """Re-invoke *func* with a copy of *args* updated by *updates*."""
    new_args = copy.copy(args)
    for field, value in updates.items():
        setattr(new_args, field, value)
    with prevent_hooking_direct_calls():
        func(new_args)
    return Block


def _rewrite_text_args(
    args: WrappedStruct,
    *,
    context: str,
) -> dict[str, str]:
    """Return stat-text arguments that need reformatting."""
    changed: dict[str, str] = {}
    for field in _STAT_TEXT_ARGS:
        text = getattr(args, field, None)
        if isinstance(text, str):
            new_text = _reformat_number_in_string(
                text,
                styled_suffix=True,
                context=f"{context}.{field}",
                preserve_multiplier_markup=True,
            )
            if new_text != text:
                changed[field] = new_text
    return changed


def _reformat_number_in_string(
    text: str,
    *,
    styled_suffix: bool = False,
    show_pellet_total: bool | None = None,
    defer_pellet_formatting: bool = False,
    preserve_multiplier_markup: bool = False,
    context: str = "text",
) -> str:
    """Find bare numbers in *text* and reformat them.

    Preserves surrounding text, HTML tags, and percentage signs. Pellet
    multipliers get a combined total formatted by the current settings. Card
    fields default to plain suffixes; rich-text call sites opt in to preserving
    multiplier markup.
    """
    def _replace(m: re.Match[str]) -> str:
        raw = m.group("number")
        suffix = (m.group("bare_suffix") or m.group("styled_suffix") or "").upper()
        multiplier = m.group("multiplier")
        multiplier_suffix = None
        if multiplier is not None:
            multiplier_suffix = f"{m.group('multiplier_prefix')}{multiplier}"
        else:
            marked_multiplier = m.group("marked_multiplier")
            font_multiplier = m.group("font_multiplier")
            if marked_multiplier is not None:
                multiplier = marked_multiplier[1:]
                multiplier_suffix = f"[projectilecount]{marked_multiplier}[-projectilecount]"
            elif font_multiplier is not None:
                multiplier = font_multiplier[1:]
                multiplier_suffix = (
                    m.group("font_multiplier_markup")
                    if preserve_multiplier_markup
                    else font_multiplier
                )
        try:
            if multiplier is not None and defer_pellet_formatting:
                return m.group(0)

            val = float(raw)
            exact_val = Decimal(raw)
            if suffix == "K":
                val *= 1000.0  # un-abbreviate K
                exact_val *= 1000
            elif suffix == "M":
                val *= 1000000.0  # un-abbreviate M
                exact_val *= 1000000
            formatted = format_custom_number(val, styled_suffix=styled_suffix)
            if multiplier is None:
                return formatted

            existing_total = m.group("total")
            if show_pellet_total is False:
                return f"{formatted}{multiplier_suffix}"
            if existing_total is not None:
                total = existing_total
            elif show_pellet_total is True:
                total = format_custom_number(
                    exact_val * int(multiplier),
                    styled_suffix=styled_suffix,
                )
            else:
                return f"{formatted}{multiplier_suffix}"
            return f"{formatted}{multiplier_suffix}={total}"
        except (ValueError, OverflowError, InvalidOperation):
            return m.group(0)

    normalized_text = (
        text
        if preserve_multiplier_markup
        else _FONT_MULTIPLIER_RE.sub(r"\1", text)
    )
    formatted = _NUM_RE.sub(_replace, normalized_text)
    _debug_reformat(context, text, formatted)
    return formatted


def _reformat_html_text(html: str, *, context: str) -> str:
    """Reformat rendered text nodes without changing their original markup."""
    html = _PELLET_TOTAL_HTML_RE.sub(r"\g<multiplier>", html)
    parts = _HTML_TAG_RE.split(html)
    for index in range(0, len(parts), 2):
        text = parts[index]
        if not text:
            continue
        parts[index] = _reformat_number_in_string(
            text,
            styled_suffix=True,
            show_pellet_total=False,
            preserve_multiplier_markup=True,
            context=f"{context}.html",
        )
    return "".join(parts)


# ═══════════════════════════════════════════════════════════════════════════
#  Hook 1 — Weapon / Item Card Stats
# ═══════════════════════════════════════════════════════════════════════════

@hook("WillowGame.ItemCardGFxObject:SetCardUIStats", Type.PRE)
def _on_set_card_ui_stats(
    obj: UObject,
    args: WrappedStruct,
    ret: Any,
    func: BoundFunction,
) -> None | type[Block]:
    """Reformat numbers in every stat row of a weapon/item card."""
    try:
        if obj is not None:
            _schedule_equipped_card_refresh("item-card stats redraw")
        field = "TopStats"
        stats = getattr(args, field, None)
        if stats is None:
            field = "Stats"
            stats = getattr(args, field, None)
        if stats is None:
            _debug_log("ItemCardGFxObject.SetCardUIStats: no TopStats or Stats")
            return None
        if not _rewrite_stat_entries(
            stats,
            styled_suffix=True,
            show_pellet_total=show_total.value,
            preserve_multiplier_markup=True,
            context="ItemCardGFxObject.SetCardUIStats",
        ):
            return None

        return _call_with_updated_args(func, args, {field: stats})

    except Exception as exc:  # noqa: BLE001
        logging.dev_warning(f"{_LOG} SetCardUIStats hook error: {exc!r}")
    return None


# ═══════════════════════════════════════════════════════════════════════════
#  Hook 2 — Stat value formatting (covers ALL item/weapon cards, including
#            the bottom-right equipped weapon comparison card in the HUD)
# ═══════════════════════════════════════════════════════════════════════════

def _reformat_equipped_card(movie: UObject | None) -> None:
    """Reformat stat numbers directly on HUD.swf's equipped weapon card."""
    if movie is None:
        return
    try:
        gfx_cls = find_class("GFxUI.GFxObject")
        for player_prefix in ("p1", "p2"):
            card_path = f"{player_prefix}.outerequip.equipcard"
            if movie.GetVariableObject(card_path, gfx_cls) is None:
                continue
            for idx in range(1, 8):
                for field_name in ("mainField", "auxField"):
                    tf = movie.GetVariableObject(
                        f"{card_path}.stat{idx}.{field_name}", gfx_cls
                    )
                    if tf is None:
                        continue
                    html = tf.GetString("htmlText")
                    context = f"HUD.{player_prefix}.stat{idx}.{field_name}"
                    if (
                        isinstance(html, str)
                        and "<" in html
                        and ">" in html
                    ):
                        new_html = _reformat_html_text(html, context=context)
                        if new_html != html:
                            tf.SetString("htmlText", new_html)
                        continue
                    plain = tf.GetText()
                    if not isinstance(plain, str) or not plain:
                        continue
                    new_text = _reformat_number_in_string(
                        plain,
                        show_pellet_total=False,
                        context=context,
                    )
                    if new_text == plain:
                        continue
                    tf.SetText(new_text)
    except Exception as exc:  # noqa: BLE001
        logging.dev_warning(f"{_LOG} _reformat_equipped_card error: {exc!r}")


@hook("WillowGame.WillowHUDGFxMovie:extEquippedCardOpened", Type.POST)
def _on_ext_equipped_card_opened(
    obj: UObject,
    args: WrappedStruct,
    ret: Any,
    func: BoundFunction,
) -> None:
    """Reformat the bottom-right weapon popup when it opens (weapon switch / compare)."""
    _debug_hud("weapon switch redraw")
    _reformat_equipped_card(obj)


@hook("WillowGame.WillowHUD:SetCanPickupItem", Type.POST)
def _on_set_can_pickup_item(
    obj: UObject,
    args: WrappedStruct,
    ret: Any,
    func: BoundFunction,
) -> None:
    """Reformat the bottom-right weapon popup when looking at ground loot."""
    hud_movie = getattr(obj, "HUDMovie", None)
    _reformat_equipped_card(hud_movie)
    _note_hud_redraw()
    _trace_pickup_update(ret)
    _schedule_equipped_card_refresh("pickup eligibility update")


@hook("WillowGame.WillowHUDGFxMovie:SetEquippedCardUIStats", Type.PRE)
def _on_set_equipped_card_ui_stats(
    obj: UObject,
    args: WrappedStruct,
    ret: Any,
    func: BoundFunction,
) -> None | type[Block]:
    """Reformat numbers on the bottom-right equipped weapon HUD/comparison card."""
    try:
        stats = getattr(args, "UIStats", None)
        if stats is None:
            _debug_log("WillowHUDGFxMovie.SetEquippedCardUIStats: no UIStats")
            return None
        if not _rewrite_stat_entries(
            stats,
            show_pellet_total=False,
            preserve_multiplier_markup=True,
            context="WillowHUDGFxMovie.SetEquippedCardUIStats",
        ):
            return None
        return _call_with_updated_args(func, args, {"UIStats": stats})
    except Exception as exc:  # noqa: BLE001
        logging.dev_warning(f"{_LOG} SetEquippedCardUIStats hook error: {exc!r}")
    return None


@hook("WillowGame.AttributePresentationDefinition:ValueToString", Type.PRE)
def _on_value_to_string(
    obj: UObject,
    args: WrappedStruct,
    ret: Any,
    func: BoundFunction,
) -> None | tuple[type[Block], str]:
    """Reformat every stat number produced by any AttributePresentationDefinition.

    ValueToString is the engine entry-point that converts a raw numeric
    attribute value into the display string shown on weapon / item / gear
    stat cards.  By hooking it unconditionally we catch:
      - The main pickup / shop / inventory item card
      - The bottom-right HUD comparison card for the currently equipped weapon
      - Any other card the engine renders through the standard presentation
        pipeline
    """
    try:
        with prevent_hooking_direct_calls():
            result = func()
        if not isinstance(result, str):
            _debug_log(
                f"AttributePresentationDefinition.ValueToString: "
                f"returned {type(result).__name__}, not str"
            )
            return None
        new_text = _reformat_number_in_string(
            result,
            defer_pellet_formatting=True,
            preserve_multiplier_markup=True,
            context="AttributePresentationDefinition.ValueToString",
        )
        if new_text == result:
            return None
        return Block, new_text
    except Exception as exc:  # noqa: BLE001
        logging.dev_warning(f"{_LOG} ValueToString hook error: {exc!r}")
        return None


@hook("WillowGame.InventoryCardGFx:SetCardUIStats", Type.PRE)
def _on_inventory_card_ui_stats(
    obj: UObject,
    args: WrappedStruct,
    ret: Any,
    func: BoundFunction,
) -> None | type[Block]:
    """Reformat the inventory-style card used for world pickups and comparisons."""
    try:
        field = "TopStats"
        stats = getattr(args, field, None)
        if stats is None:
            field = "Stats"
            stats = getattr(args, field, None)
        if stats is None:
            _debug_log("InventoryCardGFx.SetCardUIStats: no TopStats or Stats")
            return None
        if not _rewrite_stat_entries(
            stats,
            styled_suffix=True,
            show_pellet_total=show_total.value,
            preserve_multiplier_markup=True,
            context="InventoryCardGFx.SetCardUIStats",
        ):
            return None
        return _call_with_updated_args(func, args, {field: stats})
    except Exception as exc:  # noqa: BLE001
        logging.dev_warning(f"{_LOG} InventoryCard SetCardUIStats hook error: {exc!r}")
    return None


def _handle_set_top_stat(
    args: WrappedStruct,
    func: BoundFunction,
    label: str,
) -> None | type[Block]:
    """Reformat a single stat row while preserving all other call arguments."""
    try:
        changed = _rewrite_text_args(args, context=label)
        if not changed:
            return None
        return _call_with_updated_args(func, args, changed)
    except Exception as exc:  # noqa: BLE001
        logging.dev_warning(f"{_LOG} {label} hook error: {exc!r}")
    return None


@hook("WillowGame.ItemCardGFxObject:SetTopStat", Type.PRE)
def _on_set_top_stat(
    obj: UObject,
    args: WrappedStruct,
    ret: Any,
    func: BoundFunction,
) -> None | type[Block]:
    """Reformat a single stat row, including rows on the comparison card."""
    return _handle_set_top_stat(args, func, "SetTopStat")


@hook("WillowGame.ItemCardGFxObject:__SetTopStat", Type.PRE)
def _on_set_top_stat_native(
    obj: UObject,
    args: WrappedStruct,
    ret: Any,
    func: BoundFunction,
) -> None | type[Block]:
    return _handle_set_top_stat(args, func, "__SetTopStat")


# ═══════════════════════════════════════════════════════════════════════════
#  Hook 3 — Item Card "Fun Stats" / description text
# ═══════════════════════════════════════════════════════════════════════════

@hook("WillowGame.ItemCardGFxObject:SetFunStats", Type.PRE)
def _on_set_fun_stats(
    obj: UObject,
    args: WrappedStruct,
    ret: Any,
    func: BoundFunction,
) -> None | type[Block]:
    """Reformat numbers in the item card's description / red text."""
    try:
        field = "FunStatsText"
        text = getattr(args, field, None)
        if text is None:
            field = "Text"
            text = getattr(args, field, None)
        if text is not None and isinstance(text, str):
            new_text = _reformat_number_in_string(
                text,
                context="ItemCardGFxObject.SetFunStats",
            )
            if new_text != text:
                return _call_with_updated_args(func, args, {field: new_text})
    except Exception as exc:  # noqa: BLE001
        logging.dev_warning(f"{_LOG} SetFunStats hook error: {exc!r}")
    return None


# ═══════════════════════════════════════════════════════════════════════════
#  Console command for testing
# ═══════════════════════════════════════════════════════════════════════════

@command("nv_debug_dump")
def _dump_debug_cache(args: argparse.Namespace) -> None:
    """Print the recent formatting trace collected while Debug Logging was On."""
    _flush_debug_file()
    logging.info(
        f"{_LOG} Debug cache v{_MOD_VERSION}: {len(_DEBUG_CACHE)}/{_DEBUG_CACHE_LIMIT} entries; "
        f"source={__file__}; file={DEBUG_FILE}"
    )
    if not _DEBUG_CACHE:
        logging.info(f"{_LOG} Debug cache is empty.")
        return
    for index, entry in enumerate(tuple(_DEBUG_CACHE), start=1):
        logging.info(f"{_LOG} DEBUG CACHE {index}: {entry}")


@command("nv_debug_clear")
def _clear_debug_cache(args: argparse.Namespace) -> None:
    """Clear the in-memory formatting trace."""
    _DEBUG_CACHE.clear()
    logging.info(f"{_LOG} Debug cache cleared.")


@command("nv_test")
def _test_format(args: argparse.Namespace) -> None:
    """Console command ``nv_test [number]`` — preview how numbers look
    with current settings. If no number is given, prints a full preview table."""
    num_str = " ".join(getattr(args, "number", []) or []).strip()
    t_sep = thousand_separator.value
    d_sep = decimal_separator.value
    th = int(k_threshold_digits.value)
    k_dec = int(k_decimal_places.value)
    m_dec = int(m_decimal_places.value)
    use_k = k_suffix.value
    use_m = millions_suffix.value

    if not num_str:
        logging.info(
            f"{_LOG} Settings: Thousands={t_sep}, Decimals={d_sep}, "
            f"Threshold={th} digits, K decimals={k_dec}, M decimals={m_dec}, "
            f"K={use_k}, Millions(M)={use_m}, Gap={suffix_gap.value}, "
            f"Show total damage={show_total.value}, "
            f"Debug Logging={debug_logging.value}, "
            f"K color={k_suffix_color.value}, M color={m_suffix_color.value}"
        )
        for raw_val in (12_500, 100_000, 125_400, 1_234_567):
            formatted = format_custom_number(raw_val)
            logging.info(f"  {raw_val:>10,d} -> {formatted}")
        return

    try:
        test_val = float(num_str)
    except ValueError:
        logging.info(f"{_LOG} Usage: nv_test [number]  (e.g. nv_test 1234567)")
        return

    result = format_custom_number(test_val)
    logging.info(
        f"{_LOG} format_custom_number({test_val}) = \"{result}\"  "
        f"[{t_sep}, {d_sep}, threshold={th}, K decimals={k_dec}, "
        f"M decimals={m_dec}, K={use_k}, Millions(M)={use_m}, "
        f"Gap={suffix_gap.value}, Show total damage={show_total.value}, "
        f"Debug Logging={debug_logging.value}, K color={k_suffix_color.value}, "
        f"M color={m_suffix_color.value}]"
    )


_test_format.add_argument(
    "number",
    nargs="*",
    help="The number to format (optional; omit for full sample table).",
)


# ═══════════════════════════════════════════════════════════════════════════
#  GitHub update check
# ═══════════════════════════════════════════════════════════════════════════

_GITHUB_REPO = "AV1D1/BetterNumberFormat"
_GITHUB_API = f"https://api.github.com/repos/{_GITHUB_REPO}/releases/latest"
_GITHUB_PAGE = f"https://github.com/{_GITHUB_REPO}"
_SDKMOD_NAME = "BetterNumberFormat.sdkmod"
_UPDATE_TIMEOUT = 15
_DOWNLOAD_TIMEOUT = 120
_MAX_SDKMOD_BYTES = 8 * 1024 * 1024
_update_queue: list[Callable[[], None]] = []
_update_busy = False
_update_cancelled = False
_update_progress: Any = None


def _parse_version(text: str) -> tuple[int, ...] | None:
    parts: list[int] = []
    for piece in text.strip().lstrip("vV").split("."):
        if not piece.isdigit():
            return None
        parts.append(int(piece))
    return tuple(parts) if parts else None


def _version_is_newer(remote: tuple[int, ...], local: tuple[int, ...]) -> bool:
    width = max(len(remote), len(local))
    padded_remote = remote + (0,) * (width - len(remote))
    padded_local = local + (0,) * (width - len(local))
    return padded_remote > padded_local


def _sdkmod_for(package: Path) -> Path | None:
    """The .sdkmod that contains this package, or None for a folder install."""
    for parent in (package, *package.parents):
        if parent.is_dir():
            return None
        if parent.is_file():
            return parent
    return None


def _release_sdkmod(payload: dict[str, Any]) -> tuple[str, str]:
    """Version tag and download URL for BetterNumberFormat.sdkmod."""
    tag = str(payload.get("tag_name", "")).strip()
    if _parse_version(tag) is None:
        raise RuntimeError(f"latest release {tag!r} is not a version tag")
    assets = payload.get("assets") or []
    asset = next((item for item in assets if item.get("name") == _SDKMOD_NAME), None)
    if asset is None:
        raise RuntimeError(f"latest release {tag} has no {_SDKMOD_NAME}")
    return tag.lstrip("vV"), str(asset["browser_download_url"])


def _fetch_github_release() -> tuple[str, str, str]:
    request = Request(
        _GITHUB_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"BetterNumberFormat/{_MOD_VERSION}",
        },
    )
    with urlopen(request, timeout=_UPDATE_TIMEOUT) as response:
        payload = json.loads(response.read().decode())
    version, download = _release_sdkmod(payload)
    page = str(payload.get("html_url") or _GITHUB_PAGE)
    return version, download, page


def _verify_sdkmod(path: Path, version: str) -> None:
    import tomllib
    import zipfile

    expected = _parse_version(version)
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        if f"BetterNumberFormat/__init__.py" not in names:
            raise RuntimeError("download is not a Better Number Format sdkmod")
        if any(name.split("/", 1)[0] != "BetterNumberFormat" for name in names):
            raise RuntimeError("download contains files outside the mod")
        if (bad := archive.testzip()) is not None:
            raise RuntimeError(f"download is damaged: {bad}")
        found = _parse_version(
            tomllib.loads(archive.read("BetterNumberFormat/pyproject.toml").decode())["project"]["version"]
        )
    if found != expected:
        raise RuntimeError(f"download says {found}, the release says {expected}")


def _download_bytes(url: str) -> bytes:
    request = Request(
        url,
        headers={
            "Accept": "application/octet-stream",
            "User-Agent": f"BetterNumberFormat/{_MOD_VERSION}",
        },
    )
    with urlopen(request, timeout=_DOWNLOAD_TIMEOUT) as response:
        data = response.read(_MAX_SDKMOD_BYTES + 1)
    if len(data) > _MAX_SDKMOD_BYTES:
        raise RuntimeError("download is too large")
    return data


def _install_sdkmod(download: str, version: str, sdkmod: Path) -> None:
    staging = sdkmod.parent / ".BetterNumberFormat"
    staging.mkdir(parents=True, exist_ok=True)
    part = staging / f"{_SDKMOD_NAME}.download"
    try:
        part.write_bytes(_download_bytes(download))
        if _update_cancelled:
            return
        _verify_sdkmod(part, version)
        if _update_cancelled:
            return
        os.replace(part, sdkmod)
    finally:
        part.unlink(missing_ok=True)


def _reload_installed_mod() -> None:
    """Load the sdkmod that was just swapped in. Called from the menu button."""
    import importlib
    import sys

    name = Path(__file__).resolve().parent.name
    old = sys.modules.get(name)
    previous = getattr(old, "mod", None)
    was_enabled = previous is not None and previous.is_enabled
    if previous is not None:
        previous.save_settings()
        previous.disable(dont_update_setting=True)
    for loaded in [item for item in sys.modules if item == name or item.startswith(name + ".")]:
        del sys.modules[loaded]
    importlib.invalidate_caches()
    loaded_mod = importlib.import_module(name)
    if was_enabled:
        loaded_mod.mod.enable()
    if previous is not None:
        _follow_open_menu(previous, loaded_mod.mod)


def _follow_open_menu(old: object, new: object) -> None:
    """Point the menu that is already open at the reloaded mod."""
    try:
        from willow2_mod_menu import options_menu
    except ImportError:
        return
    try:
        fresh: dict[tuple[type, str], object] = {}

        def walk(options: object) -> None:
            for option in options:  # type: ignore[attr-defined]
                fresh[(type(option), option.identifier)] = option
                walk(getattr(option, "children", ()))

        walk(new.iter_display_options())  # type: ignore[attr-defined]
        same = lambda option: fresh.get((type(option), getattr(option, "identifier", None)), option)  # noqa: E731
        for provider in options_menu.data_provider_stack:
            if getattr(provider, "mod", None) is not old:
                continue
            provider.mod = new
            provider.options = tuple(same(option) for option in provider.options)
            provider.drawn_options[:] = [same(option) for option in provider.drawn_options]
    except Exception as exc:  # noqa: BLE001
        logging.dev_warning(f"{_LOG} Open menu was not switched to the reloaded mod: {exc!r}")


def _open_github_page(page: str) -> None:
    os.startfile(page)  # type: ignore[attr-defined]  # noqa: S606


def _queue_update_ui(action: Callable[[], None]) -> None:
    _update_queue.append(action)


def _drain_update_ui() -> None:
    while _update_queue:
        action = _update_queue.pop(0)
        try:
            action()
        except Exception as exc:  # noqa: BLE001
            logging.dev_warning(f"{_LOG} Update dialog error: {exc!r}")


def _close_update_progress() -> None:
    global _update_progress
    box, _update_progress = _update_progress, None
    if box is not None and box.is_showing():
        box.hide()


def _show_update_progress(message: str) -> None:
    """Shown from the menu button, which is already on the game thread."""
    global _update_progress
    if _update_cancelled:
        return
    _close_update_progress()
    from ui_utils import OptionBox, OptionBoxButton

    def cancel(*_args: Any) -> None:
        global _update_cancelled, _update_progress
        _update_cancelled = True
        _update_progress = None

    box = OptionBox(
        title="Better Number Format",
        message=message,
        buttons=[OptionBoxButton("Cancel")],
        on_select=cancel,
        on_cancel=cancel,
    )
    box.show()
    _update_progress = box


def _show_update_dialog(
    message: str,
    buttons: list[str],
    on_pick: Callable[[str | None], None] | None = None,
) -> None:
    def show() -> None:
        if _update_cancelled:
            return
        _close_update_progress()
        from ui_utils import OptionBox, OptionBoxButton

        choices = [OptionBoxButton(name) for name in buttons]

        def picked(_box: Any, button: Any) -> None:
            if on_pick is not None:
                on_pick(button.name)

        OptionBox(
            title="Better Number Format",
            message=message,
            buttons=choices,
            on_select=picked,
            on_cancel=lambda _box: on_pick(None) if on_pick else None,
        ).show()

    _queue_update_ui(show)


def _short_error(exc: Exception) -> str:
    detail = str(exc).replace("\n", " ")
    if len(detail) > 180:
        return detail[:177] + "..."
    return detail


def _offer_reload(version: str) -> None:
    def pick(choice: str | None) -> None:
        if choice == "Reload Now":
            _reload_installed_mod()

    _show_update_dialog(
        f"v{version} is installed. Reload to run it now.",
        ["Reload Now", "Later"],
        pick,
    )


def _install_worker(download: str, version: str, sdkmod: Path) -> None:
    global _update_busy
    try:
        _install_sdkmod(download, version, sdkmod)
        if _update_cancelled:
            return

        def installed() -> None:
            if _update_cancelled:
                return
            _offer_reload(version)

        _queue_update_ui(installed)
    except Exception as exc:  # noqa: BLE001
        detail = _short_error(exc)

        def failed() -> None:
            if _update_cancelled:
                return
            _show_update_dialog(f"Could not install v{version}.\n{detail}", ["OK"])

        _queue_update_ui(failed)
    finally:
        _update_busy = False


def _start_install(download: str, version: str) -> None:
    global _update_busy, _update_cancelled
    sdkmod = _sdkmod_for(Path(__file__).resolve().parent)
    if sdkmod is None:
        _open_github_page(_GITHUB_PAGE)
        return
    _update_cancelled = False
    _update_busy = True
    _show_update_progress(f"Downloading v{version}...")
    threading.Thread(
        target=_install_worker,
        args=(download, version, sdkmod),
        name="BetterNumberFormat install",
        daemon=True,
    ).start()


def _check_updates_worker() -> None:
    global _update_busy
    try:
        remote_text, download, page = _fetch_github_release()
        remote = _parse_version(remote_text)
        local = _parse_version(_MOD_VERSION)
        if remote is None or local is None:
            raise RuntimeError(f"Could not compare v{_MOD_VERSION} with {remote_text}")
        sdkmod = _sdkmod_for(Path(__file__).resolve().parent)

        def finish() -> None:
            if _update_cancelled:
                return
            if _version_is_newer(remote, local):
                if sdkmod is None:
                    _show_update_dialog(
                        f"v{remote_text} is available. You have v{_MOD_VERSION}. "
                        "This folder install is left as it is.",
                        ["Open Page", "Not Now"],
                        lambda choice: _open_github_page(page) if choice == "Open Page" else None,
                    )
                    return
                _show_update_dialog(
                    f"v{remote_text} is available. You have v{_MOD_VERSION}.",
                    ["Download and Install", "Not Now"],
                    lambda choice: _start_install(download, remote_text) if choice == "Download and Install" else None,
                )
                return
            if _version_is_newer(local, remote):
                message = f"You have v{_MOD_VERSION}. GitHub lists v{remote_text}."
            else:
                message = f"v{_MOD_VERSION} is the latest GitHub release."
            _show_update_dialog(message, ["OK"])

        _queue_update_ui(finish)
    except Exception as exc:  # noqa: BLE001
        detail = _short_error(exc)

        def failed() -> None:
            if _update_cancelled:
                return
            _show_update_dialog(
                f"Could not check GitHub for updates.\n{detail}",
                ["Open Page", "OK"],
                lambda choice: _open_github_page(_GITHUB_PAGE) if choice == "Open Page" else None,
            )

        _queue_update_ui(failed)
    finally:
        _update_busy = False


def _on_check_updates(_option: Any) -> None:
    global _update_busy, _update_cancelled
    _update_cancelled = False
    _show_update_progress("Checking for updates...")
    if _update_busy:
        return
    _update_busy = True
    threading.Thread(
        target=_check_updates_worker,
        name="BetterNumberFormat update",
        daemon=True,
    ).start()


check_for_updates = ButtonOption(
    "Check for Updates",
    on_press=_on_check_updates,
    description=(
        "Compare this install with the latest GitHub release. "
        "A newer .sdkmod can be downloaded and installed. "
        "A folder install only opens the release page."
    ),
)


# ═══════════════════════════════════════════════════════════════════════════
#  Mod registration
# ═══════════════════════════════════════════════════════════════════════════

@hook("WillowGame.WillowGameViewportClient:PostRender", Type.POST)
def _on_post_render_hud_numbers(
    obj: UObject,
    args: WrappedStruct,
    ret: Any,
    func: BoundFunction,
) -> None:
    """Group health and shield outside menu rebuilds. The weapon card has its own hooks."""
    global _hud_error_logged, _settle_frames, _debug_hud_block
    global _health_needs_resync, _equipped_card_needs_resync, _hud_check_at
    global _equipped_card_refresh_frames
    _drain_update_ui()
    try:
        _watch_vehicle_exit()
        blocked = _hud_is_blocked(obj)
        reason = "pause" if blocked and _game_is_paused(obj) else ("inventory" if blocked else None)
        if reason != _debug_hud_block:
            if reason is None:
                _debug_hud(f"{_debug_hud_block} menu closed")
            else:
                _debug_hud(f"{reason} menu opened")
            _debug_hud_block = reason
        if blocked:
            _schedule_settled_restore()
            return
        if _health_needs_resync:
            movie = _hud_movie()
            if movie is not None:
                _health_needs_resync = False
                if hasattr(movie, "InitCachedValues"):
                    movie.InitCachedValues()
                    _equipped_card_needs_resync = True
                _schedule_settled_restore(2)
                _debug_hud("reset HUD cached values after vehicle exit")
                return
        if _equipped_card_refresh_frames:
            movie = _hud_movie()
            if movie is not None:
                _reformat_equipped_card(movie)
                _equipped_card_refresh_frames -= 1
        if _settle_frames:
            _settle_frames -= 1
            if _settle_frames == 0:
                _hud_applied.clear()
                _hud_check_at = 0.0
                _debug_hud("HUD settled; grouping health and shield again")
                if _equipped_card_needs_resync:
                    movie = _hud_movie()
                    if movie is not None:
                        _reformat_equipped_card(movie)
                        _equipped_card_needs_resync = False
            return
        _maintain_hud_numbers()
        if time.perf_counter() >= _hud_force_until:
            _refresh_idle_hud_pools()
    except Exception as exc:  # noqa: BLE001
        if not _hud_error_logged:
            _hud_error_logged = True
            logging.dev_warning(f"{_LOG} HUD number format error: {exc!r}")


def _on_enable() -> None:
    logging.info(
        f"{_LOG} Enabled  "
        f"(Thousands={thousand_separator.value}, "
        f"Decimals={decimal_separator.value}, "
        f"threshold={int(k_threshold_digits.value)}, "
        f"K decimals={int(k_decimal_places.value)}, "
        f"M decimals={int(m_decimal_places.value)}, "
        f"K={k_suffix.value}, Millions(M)={millions_suffix.value}, "
        f"Gap={suffix_gap.value}, Show total damage={show_total.value}, "
        f"Debug Logging={debug_logging.value}, K color={k_suffix_color.value}, "
        f"M color={m_suffix_color.value})"
    )


def _on_disable() -> None:
    _restore_hud_pool_text()
    _close_debug_file()
    logging.info(f"{_LOG} Disabled")


mod = build_mod(
    options=[
        thousand_separator,
        decimal_separator,
        k_threshold_digits,
        k_decimal_places,
        m_decimal_places,
        k_suffix,
        millions_suffix,
        suffix_gap,
        show_total,
        k_suffix_color,
        m_suffix_color,
        debug_logging,
        check_for_updates,
    ],
    hooks=[
        _on_set_card_ui_stats,
        _on_ext_equipped_card_opened,
        _on_set_can_pickup_item,
        _on_set_equipped_card_ui_stats,
        _on_value_to_string,
        _on_inventory_card_ui_stats,
        _on_set_top_stat,
        _on_set_top_stat_native,
        _on_set_fun_stats,
        _on_post_render_hud_numbers,
    ],
    commands=[_test_format, _dump_debug_cache, _clear_debug_cache],
    on_enable=_on_enable,
    on_disable=_on_disable,
)

logging.info(f"{_LOG} Registered as '{mod.name}'")
