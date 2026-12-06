import contextlib
import importlib.util
import re
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path


def _load_mod():
    unrealsdk = types.ModuleType("unrealsdk")
    unrealsdk.__version_info__ = (3, 2, 0)
    unrealsdk.find_class = lambda *_args: None
    log_messages = []
    unrealsdk.logging = types.SimpleNamespace(
        info=lambda *args: log_messages.append(" ".join(map(str, args))),
        warning=lambda *args: log_messages.append(" ".join(map(str, args))),
        dev_warning=lambda *_args: None,
        messages=log_messages,
    )
    unrealsdk.hooks = types.ModuleType("unrealsdk.hooks")
    unrealsdk.hooks.Block = type("Block", (), {})
    unrealsdk.hooks.Type = types.SimpleNamespace(PRE=object(), POST=object())
    unrealsdk.hooks.prevent_hooking_direct_calls = contextlib.nullcontext
    unrealsdk.unreal = types.ModuleType("unrealsdk.unreal")
    unrealsdk.unreal.BoundFunction = type("BoundFunction", (), {})
    unrealsdk.unreal.UObject = type("UObject", (), {})
    unrealsdk.unreal.WrappedStruct = type("WrappedStruct", (), {})
    sys.modules.update({
        "unrealsdk": unrealsdk,
        "unrealsdk.hooks": unrealsdk.hooks,
        "unrealsdk.unreal": unrealsdk.unreal,
    })

    mods_base = types.ModuleType("mods_base")
    mods_base.__version_info__ = (1, 12)
    mods_base.MODS_DIR = Path(__file__).parent

    class Option:
        def __init__(self, _name, value=None, *_args, **_kwargs):
            self.value = value

    def decorator(*_args, **_kwargs):
        def apply(func):
            if func.__name__ == "_test_format":
                func.add_argument = lambda *_args, **_kwargs: None
            return func
        return apply

    mods_base.BoolOption = Option
    mods_base.ButtonOption = Option
    mods_base.SliderOption = Option
    mods_base.SpinnerOption = Option
    mods_base.build_mod = lambda **kwargs: types.SimpleNamespace(
        name="test",
        options=kwargs.get("options", []),
    )
    mods_base.command = decorator
    mods_base.hook = decorator
    sys.modules["mods_base"] = mods_base

    path = Path(__file__).parents[1] / "__init__.py"
    spec = importlib.util.spec_from_file_location("better_number_format_tested", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mod = _load_mod()


class NumberFormattingTests(unittest.TestCase):
    def test_formats_projectile_damage_without_changing_multiplier(self):
        self.assertEqual(
            mod._reformat_number_in_string("898704x2", show_pellet_total=True),
            "898.7 Kx2=1.8 M",
        )
        self.assertEqual(
            mod._reformat_number_in_string("12.5x3", show_pellet_total=True),
            "12.5x3=37.5",
        )

    def test_game_projectile_markers_get_a_total_on_weapon_cards(self):
        marked = "8979[projectilecount]x6[-projectilecount]"
        formatted = mod._reformat_number_in_string(
            marked,
            show_pellet_total=True,
        )
        self.assertEqual(
            formatted,
            "8,979[projectilecount]x6[-projectilecount]=53.9 K",
        )
        self.assertEqual(
            mod._reformat_number_in_string(formatted),
            formatted,
        )

    def test_font_wrapped_projectile_count_is_plain_and_keeps_existing_total(self):
        quick_look = "8979<font size='12' color='#FFCC00'>x6</font>"
        self.assertEqual(
            mod._reformat_number_in_string(quick_look, show_pellet_total=False),
            "8,979x6",
        )
        card_refresh = (
            "8,979<font size='12' color='#FFCC00'>x6</font>=53,874"
        )
        self.assertEqual(
            mod._reformat_number_in_string(card_refresh),
            "8,979x6=53,874",
        )

    def test_font_wrapped_projectile_count_can_preserve_original_style(self):
        quick_look = "8979<font size='12' color='#FFCC00'>x6</font>"
        self.assertEqual(
            mod._reformat_number_in_string(
                quick_look,
                show_pellet_total=False,
                preserve_multiplier_markup=True,
            ),
            "8,979<font size='12' color='#FFCC00'>x6</font>",
        )
        self.assertEqual(
            mod._reformat_number_in_string(
                quick_look,
                show_pellet_total=True,
                preserve_multiplier_markup=True,
            ),
            "8,979<font size='12' color='#FFCC00'>x6</font>=53.9 K",
        )

    def test_total_is_added_by_weapon_card_hooks_and_can_be_disabled(self):
        previous = mod.show_total.value
        try:
            for enabled, expected in (
                (
                    True,
                    '898.7 <font color="#86D8DC">K</font>x2='
                    '1.8 <font color="#86D8DC">M</font>',
                ),
                (False, '898.7 <font color="#86D8DC">K</font>x2'),
            ):
                mod.show_total.value = enabled
                args = types.SimpleNamespace(TopStats=["898704x2"])
                mod._on_set_card_ui_stats(
                    None,
                    args,
                    None,
                    lambda _updated_args: None,
                )
                self.assertEqual(args.TopStats[0], expected)

                inventory_args = types.SimpleNamespace(TopStats=["898704x2"])
                mod._on_inventory_card_ui_stats(
                    None,
                    inventory_args,
                    None,
                    lambda _updated_args: None,
                )
                self.assertEqual(inventory_args.TopStats[0], expected)
        finally:
            mod.show_total.value = previous

    def test_weapon_card_suffix_colors_and_total_follow_mod_options(self):
        options = (
            mod.show_total,
            mod.k_threshold_digits,
            mod.k_suffix_color,
            mod.m_suffix_color,
            mod.k_decimal_places,
            mod.m_decimal_places,
            mod.suffix_gap,
        )
        previous = tuple(option.value for option in options)
        try:
            mod.show_total.value = True
            mod.k_threshold_digits.value = 4
            mod.k_suffix_color.value = "Red"
            mod.m_suffix_color.value = "Green"
            mod.k_decimal_places.value = 1
            mod.m_decimal_places.value = 1
            mod.suffix_gap.value = True
            args = types.SimpleNamespace(
                TopStats=[
                    "8979[projectilecount]x6[-projectilecount]",
                    "898704x2",
                ]
            )
            mod._on_inventory_card_ui_stats(
                None,
                args,
                None,
                lambda _updated_args: None,
            )
            self.assertEqual(
                args.TopStats,
                [
                    "9 <font color=\"#FF2020\">K</font>"
                    "[projectilecount]x6[-projectilecount]="
                    "53.9 <font color=\"#FF2020\">K</font>",
                    "898.7 <font color=\"#FF2020\">K</font>x2="
                    "1.8 <font color=\"#3DFF4A\">M</font>",
                ],
            )
            for value in args.TopStats:
                top_stat_args = types.SimpleNamespace(ValueText=value)
                self.assertIsNone(
                    mod._on_set_top_stat(
                        None,
                        top_stat_args,
                        None,
                        lambda _updated_args: None,
                    )
                )
        finally:
            for option, value in zip(options, previous):
                option.value = value

    def test_inventory_card_hook_accepts_stats_argument_fallback(self):
        args = types.SimpleNamespace(Stats=["898704x2"])
        mod._on_inventory_card_ui_stats(
            None,
            args,
            None,
            lambda _updated_args: None,
        )
        self.assertEqual(
            args.Stats[0],
            '898.7 <font color="#86D8DC">K</font>x2='
            '1.8 <font color="#86D8DC">M</font>',
        )

    def test_item_card_redraw_refreshes_equipped_card_after_render(self):
        class FakeMovie:
            pass

        movie = FakeMovie()
        reformatted_movies = []
        args = types.SimpleNamespace(TopStats=["45168"])
        previous = {
            "refresh_frames": mod._equipped_card_refresh_frames,
            "settle_frames": mod._settle_frames,
            "driving": mod._driving,
            "health_needs_resync": mod._health_needs_resync,
            "card_needs_resync": mod._equipped_card_needs_resync,
            "debug_hud_block": mod._debug_hud_block,
            "player_is_driving": mod._player_is_driving,
            "hud_is_blocked": mod._hud_is_blocked,
            "hud_movie": mod._hud_movie,
            "reformat_equipped_card": mod._reformat_equipped_card,
            "maintain_hud_numbers": mod._maintain_hud_numbers,
            "refresh_idle_hud_pools": mod._refresh_idle_hud_pools,
        }
        try:
            mod._equipped_card_refresh_frames = 0
            mod._settle_frames = 0
            mod._driving = False
            mod._health_needs_resync = False
            mod._equipped_card_needs_resync = False
            mod._debug_hud_block = None
            mod._player_is_driving = lambda: False
            mod._hud_is_blocked = lambda _viewport: False
            mod._hud_movie = lambda: movie
            mod._reformat_equipped_card = reformatted_movies.append
            mod._maintain_hud_numbers = lambda: None
            mod._refresh_idle_hud_pools = lambda: None

            mod._on_set_card_ui_stats(movie, args, None, lambda _args: None)
            self.assertGreater(mod._equipped_card_refresh_frames, 0)
            self.assertEqual(reformatted_movies, [])

            mod._on_post_render_hud_numbers(None, None, None, None)
            self.assertEqual(reformatted_movies, [movie])
            self.assertLess(mod._equipped_card_refresh_frames, 4)
        finally:
            mod._equipped_card_refresh_frames = previous["refresh_frames"]
            mod._settle_frames = previous["settle_frames"]
            mod._driving = previous["driving"]
            mod._health_needs_resync = previous["health_needs_resync"]
            mod._equipped_card_needs_resync = previous["card_needs_resync"]
            mod._debug_hud_block = previous["debug_hud_block"]
            mod._player_is_driving = previous["player_is_driving"]
            mod._hud_is_blocked = previous["hud_is_blocked"]
            mod._hud_movie = previous["hud_movie"]
            mod._reformat_equipped_card = previous["reformat_equipped_card"]
            mod._maintain_hud_numbers = previous["maintain_hud_numbers"]
            mod._refresh_idle_hud_pools = previous["refresh_idle_hud_pools"]

    def test_quick_look_card_formats_without_total_or_markup(self):
        args = types.SimpleNamespace(
            UIStats=["898704x2=1,797,408", "1234567"]
        )
        mod._on_set_equipped_card_ui_stats(
            None,
            args,
            None,
            lambda _updated_args: None,
        )
        self.assertEqual(args.UIStats, ["898.7 Kx2", "1.2 M"])

    def test_global_value_formatter_defers_pellet_values_until_card_context(self):
        self.assertIsNone(
            mod._on_value_to_string(
                None,
                None,
                None,
                lambda: "898704x2",
            )
        )

    def test_global_value_formatter_does_not_remove_pellet_style(self):
        rich_value = "8979<font size='12' color='#FFCC00'>x6</font>"
        self.assertIsNone(
            mod._on_value_to_string(
                None,
                None,
                None,
                lambda: rich_value,
            )
        )

    def test_debug_logging_cache_dump_and_clear(self):
        previous = mod.debug_logging.value
        previous_file = mod.DEBUG_FILE
        previous_pickup_trace = (
            mod._pickup_trace_at,
            mod._pickup_trace_state,
            mod._pickup_trace_calls,
        )
        previous_reformat_equipped_card = mod._reformat_equipped_card
        previous_note_hud_redraw = mod._note_hud_redraw
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                mod.DEBUG_FILE = Path(temp_dir) / "BetterNumberFormat_debug.log"
                mod._DEBUG_CACHE.clear()
                mod.logging.messages.clear()
                mod._pickup_trace_at = 0.0
                mod._pickup_trace_state = None
                mod._pickup_trace_calls = 0
                mod.debug_logging.value = "Off"
                mod._reformat_number_in_string("1.2<font color='#86D8DC'>M</font>")
                self.assertEqual(len(mod._DEBUG_CACHE), 0)
                self.assertFalse(mod.DEBUG_FILE.exists())

                mod.debug_logging.value = "On"
                mod._debug_hud("pause menu opened")
                self.assertTrue(any("HUD pause menu opened" in item for item in mod._DEBUG_CACHE))
                mod._DEBUG_CACHE.clear()
                mod._debug_reformat("test.no-op", "same", "same")
                self.assertEqual(len(mod._DEBUG_CACHE), 0)
                mod._reformat_equipped_card = lambda _movie: None
                mod._note_hud_redraw = lambda: None
                mod._on_set_can_pickup_item(
                    types.SimpleNamespace(HUDMovie=None), None, True, None
                )
                self.assertTrue(
                    any("SetCanPickupItem POST ret=bool:True" in item for item in mod._DEBUG_CACHE)
                )
                pickup_trace_size = len(mod._DEBUG_CACHE)
                mod._on_set_can_pickup_item(
                    types.SimpleNamespace(HUDMovie=None), None, True, None
                )
                self.assertEqual(len(mod._DEBUG_CACHE), pickup_trace_size)
                mod._DEBUG_CACHE.clear()
                mod._reformat_number_in_string(
                    '1.2<font color="#86D8DC">M</font>',
                    context="test.quick-look",
                )
                self.assertTrue(
                    any("test.quick-look" in item for item in mod._DEBUG_CACHE)
                )
                self.assertEqual(mod._DEBUG_FILE_PENDING, 1)
                mod._flush_debug_file()
                file_contents = mod.DEBUG_FILE.read_text(encoding="utf-8")
                self.assertRegex(
                    file_contents,
                    r"(?m)^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d .*test\.quick-look",
                )
                mod._dump_debug_cache(None)
                self.assertTrue(
                    any("DEBUG CACHE" in item for item in mod.logging.messages)
                )

                for index in range(mod._DEBUG_CACHE_LIMIT + 10):
                    mod._debug_log(f"entry-{index}")
                self.assertEqual(len(mod._DEBUG_CACHE), mod._DEBUG_CACHE_LIMIT)
                mod._clear_debug_cache(None)
                self.assertEqual(len(mod._DEBUG_CACHE), 0)
                mod._close_debug_file()
        finally:
            mod._close_debug_file()
            mod.DEBUG_FILE = previous_file
            mod.debug_logging.value = previous
            (
                mod._pickup_trace_at,
                mod._pickup_trace_state,
                mod._pickup_trace_calls,
            ) = previous_pickup_trace
            mod._reformat_equipped_card = previous_reformat_equipped_card
            mod._note_hud_redraw = previous_note_hud_redraw

    def test_debug_logging_is_last_mod_menu_option(self):
        self.assertIs(mod.mod.options[-2], mod.debug_logging)
        self.assertIs(mod.mod.options[-1], mod.check_for_updates)

    def test_equipped_card_refresh_preserves_rich_text_style_and_is_stable(self):
        class TextField:
            def __init__(self):
                self.text = "8979x6=53.9K"
                self.html = (
                    "<TEXTFORMAT><P><FONT>8979</FONT>"
                    "<FONT size='12' color='#FFCC00'>x6</FONT>=53.9 "
                    "<FONT color='#86D8DC'>K</FONT>"
                    "</P></TEXTFORMAT>"
                )

            def GetText(self):
                return self.text

            def GetString(self, _field):
                return self.html

            def SetString(self, _field, value):
                self.html = value
                self.text = re.sub(r"<[^>]*>", "", value)

            def SetText(self, value):
                self.text = value

        text_field = TextField()

        class Movie:
            def GetVariableObject(self, path, _class):
                if path == "p1.outerequip.equipcard":
                    return self
                if path == "p1.outerequip.equipcard.stat1.mainField":
                    return text_field
                return None

        movie = Movie()
        mod._reformat_equipped_card(movie)
        first = text_field.text
        first_html = text_field.html
        mod._reformat_equipped_card(movie)
        self.assertEqual(first, "8,979x6")
        self.assertEqual(text_field.text, first)
        self.assertEqual(text_field.html, first_html)
        self.assertIn("size='12' color='#FFCC00'", first_html)
        self.assertNotIn("53.9", first_html)
        self.assertNotIn(">K</FONT>", first_html)
        self.assertNotIn("<font", text_field.text)

    def test_weapon_card_hook_preserves_pellet_style_when_adding_total(self):
        previous = mod.show_total.value
        try:
            mod.show_total.value = True
            args = types.SimpleNamespace(
                TopStats=[
                    "8979<font size='12' color='#FFCC00'>x6</font>"
                ]
            )
            mod._on_set_card_ui_stats(
                None,
                args,
                None,
                lambda _updated_args: None,
            )
            self.assertEqual(
                args.TopStats[0],
                "8,979<font size='12' color='#FFCC00'>x6</font>=53.9 "
                '<font color="#86D8DC">K</font>',
            )
        finally:
            mod.show_total.value = previous

    def test_equipped_rich_text_uses_selected_suffix_color(self):
        options = (
            mod.k_threshold_digits,
            mod.k_suffix_color,
            mod.suffix_gap,
        )
        previous = tuple(option.value for option in options)
        try:
            mod.k_threshold_digits.value = 4
            mod.k_suffix_color.value = "Red"
            mod.suffix_gap.value = False
            html = (
                "<TEXTFORMAT><P><FONT>8979</FONT>"
                "<FONT size='12' color='#FFCC00'>x6</FONT>"
                "</P></TEXTFORMAT>"
            )
            self.assertEqual(
                mod._reformat_html_text(html, context="test.quick-look"),
                "<TEXTFORMAT><P><FONT>9"
                '<font color="#FF2020">K</font></FONT>'
                "<FONT size='12' color='#FFCC00'>x6</FONT>"
                "</P></TEXTFORMAT>",
            )
        finally:
            for option, value in zip(options, previous):
                option.value = value

    def test_set_top_stat_keeps_font_markup_after_formatting(self):
        args = types.SimpleNamespace(
            ValueText="8979<font size='12' color='#FFCC00'>x6</font>"
        )
        updated_values = []
        result = mod._on_set_top_stat(
            None,
            args,
            None,
            lambda updated_args: updated_values.append(updated_args.ValueText),
        )
        self.assertIs(result, mod.Block)
        self.assertEqual(
            updated_values,
            ["8,979<font size='12' color='#FFCC00'>x6</font>"],
        )

    def test_card_text_uses_plain_suffix_and_strips_existing_font_markup(self):
        source = 'Damage 1.2<font color="#86D8DC">M</font>'
        formatted = mod._reformat_number_in_string(source)
        self.assertEqual(formatted, "Damage 1.2 M")
        self.assertNotIn("<font", formatted)
        self.assertEqual(mod._reformat_number_in_string(formatted), formatted)

    def test_percentage_and_elemental_multiplier_text_are_preserved(self):
        source = "6.0% elemental damage, 898704x2"
        self.assertEqual(
            mod._reformat_number_in_string(source, show_pellet_total=True),
            "6.0% elemental damage, 898.7 Kx2=1.8 M",
        )

    def test_repeated_card_refresh_is_stable(self):
        for source in ("9999", "1234567", "898704x2", "6.0%"):
            with self.subTest(source=source):
                once = mod._reformat_number_in_string(
                    source,
                    show_pellet_total=True,
                )
                self.assertEqual(mod._reformat_number_in_string(once), once)

    def test_direct_number_format_keeps_configured_suffix_color(self):
        self.assertIn("<font color=", mod.format_custom_number(1234567))
        self.assertIn(
            "<font color=",
            mod._reformat_number_in_string("1234567", styled_suffix=True),
        )

    def test_existing_separator_and_threshold_settings_are_preserved(self):
        options = (
            mod.thousand_separator,
            mod.decimal_separator,
            mod.k_threshold_digits,
        )
        previous = tuple(option.value for option in options)
        try:
            mod.thousand_separator.value = "Space ( )"
            mod.decimal_separator.value = "Comma (,)"
            mod.k_threshold_digits.value = 6
            self.assertEqual(mod._reformat_number_in_string("12345"), "12 345")
            self.assertEqual(mod._reformat_number_in_string("1234567"), "1,2 M")
            self.assertEqual(
                mod._reformat_number_in_string(
                    "1234567x2",
                    show_pellet_total=True,
                ),
                "1,2 Mx2=2,5 M",
            )
        finally:
            for option, value in zip(options, previous):
                option.value = value


class UpdateCheckTests(unittest.TestCase):
    def test_release_uses_the_sdkmod_asset(self):
        version, download = mod._release_sdkmod({
            "tag_name": "v1.3.3",
            "assets": [
                {"name": "notes.txt", "browser_download_url": "https://example.test/notes"},
                {
                    "name": "BetterNumberFormat.sdkmod",
                    "browser_download_url": "https://example.test/mod",
                },
            ],
        })
        self.assertEqual(version, "1.3.3")
        self.assertEqual(download, "https://example.test/mod")

    def test_newer_release_is_an_update(self):
        remote = mod._parse_version("1.4.0")
        local = mod._parse_version(mod._MOD_VERSION)
        self.assertTrue(mod._version_is_newer(remote, local))
        self.assertFalse(mod._version_is_newer(local, remote))

    def test_same_version_is_not_newer(self):
        version = mod._parse_version(mod._MOD_VERSION)
        self.assertFalse(mod._version_is_newer(version, version))

    def test_folder_install_is_not_replaced(self):
        self.assertIsNone(mod._sdkmod_for(Path(mod.__file__).resolve().parent))

    def test_sdkmod_file_is_the_install_target(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "BetterNumberFormat.sdkmod"
            archive.write_bytes(b"placeholder")
            self.assertEqual(mod._sdkmod_for(archive / "BetterNumberFormat"), archive)

    def test_downloaded_sdkmod_must_match_the_release(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "BetterNumberFormat.sdkmod"
            with zipfile.ZipFile(archive, "w") as packed:
                packed.writestr(
                    "BetterNumberFormat/pyproject.toml",
                    '[project]\nversion = "1.3.3"\n',
                )
                packed.writestr("BetterNumberFormat/__init__.py", "")
            mod._verify_sdkmod(archive, "1.3.3")
            with self.assertRaises(RuntimeError):
                mod._verify_sdkmod(archive, "9.9.9")


class HudPoolSeparatorTests(unittest.TestCase):
    def setUp(self):
        self._previous = mod.thousand_separator.value
        mod.thousand_separator.value = "Comma (,)"

    def tearDown(self):
        mod.thousand_separator.value = self._previous

    def test_groups_health_and_shield_integers(self):
        self.assertEqual(mod._format_hud_pool_text("92855"), "92,855")
        self.assertEqual(mod._format_hud_pool_text("48101"), "48,101")

    def test_leaves_short_values_and_non_numbers_alone(self):
        self.assertIsNone(mod._format_hud_pool_text("855"))
        self.assertIsNone(mod._format_hud_pool_text(""))
        self.assertIsNone(mod._format_hud_pool_text("10 / 10"))

    def test_already_grouped_text_is_not_rewritten(self):
        self.assertIsNone(mod._format_hud_pool_text("92,855"))

    def test_separator_change_regroups_existing_text(self):
        mod.thousand_separator.value = "Space ( )"
        self.assertEqual(mod._format_hud_pool_text("92,855"), "92 855")
        mod.thousand_separator.value = "None"
        self.assertEqual(mod._format_hud_pool_text("92 855"), "92855")

    def test_health_text_formatter_still_groups_plain_integers(self):
        self.assertEqual(mod._format_hud_pool_text("88829"), "88,829")
        self.assertIsNone(mod._format_hud_pool_text("88,829"))

    def test_k_and_m_options_do_not_abbreviate_health_or_shield(self):
        options = (
            mod.k_suffix,
            mod.millions_suffix,
            mod.k_threshold_digits,
            mod.suffix_gap,
        )
        previous = [option.value for option in options]
        try:
            mod.k_suffix.value = True
            mod.millions_suffix.value = True
            mod.k_threshold_digits.value = 4
            mod.suffix_gap.value = True
            self.assertEqual(mod._format_hud_pool_text("120679"), "120,679")
            self.assertEqual(mod._format_hud_pool_text("1234567"), "1,234,567")
            self.assertNotIn("K", mod._format_hud_pool_text("103152") or "")
            self.assertNotIn("M", mod._format_hud_pool_text("2500000") or "")
        finally:
            for option, value in zip(options, previous):
                option.value = value

    def test_vehicle_exit_resets_hud_cached_values_when_unblocked(self):
        class FakeMovie:
            def __init__(self):
                self.init_calls = 0

            def InitCachedValues(self):
                self.init_calls += 1

        movie = FakeMovie()
        orig_driving = mod._driving
        orig_resync = mod._health_needs_resync
        orig_card_resync = mod._equipped_card_needs_resync
        orig_settle = mod._settle_frames
        orig_player_is_driving = mod._player_is_driving
        orig_hud_is_blocked = mod._hud_is_blocked
        orig_hud_movie = mod._hud_movie
        orig_maintain = mod._maintain_hud_numbers
        orig_refresh = mod._refresh_idle_hud_pools
        orig_reformat_equipped_card = mod._reformat_equipped_card
        reformatted_movies = []
        try:
            mod._driving = True
            mod._health_needs_resync = False
            mod._equipped_card_needs_resync = False
            mod._settle_frames = 0
            mod._player_is_driving = lambda: False
            mod._hud_movie = lambda: movie
            mod._maintain_hud_numbers = lambda: None
            mod._refresh_idle_hud_pools = lambda: None
            mod._reformat_equipped_card = reformatted_movies.append

            # While paused, InitCachedValues must not be called
            mod._hud_is_blocked = lambda _vp: True
            mod._on_post_render_hud_numbers(None, None, None, None)
            self.assertTrue(mod._health_needs_resync)
            self.assertEqual(movie.init_calls, 0)

            # Once unblocked, InitCachedValues is called once and settle frames are scheduled
            mod._hud_is_blocked = lambda _vp: False
            mod._on_post_render_hud_numbers(None, None, None, None)
            self.assertFalse(mod._health_needs_resync)
            self.assertEqual(movie.init_calls, 1)
            self.assertGreaterEqual(mod._settle_frames, 2)
            self.assertTrue(mod._equipped_card_needs_resync)

            for _ in range(mod._settle_frames):
                mod._on_post_render_hud_numbers(None, None, None, None)
            self.assertEqual(reformatted_movies, [movie])
            self.assertFalse(mod._equipped_card_needs_resync)
        finally:
            mod._driving = orig_driving
            mod._health_needs_resync = orig_resync
            mod._equipped_card_needs_resync = orig_card_resync
            mod._settle_frames = orig_settle
            mod._player_is_driving = orig_player_is_driving
            mod._hud_is_blocked = orig_hud_is_blocked
            mod._hud_movie = orig_hud_movie
            mod._maintain_hud_numbers = orig_maintain
            mod._refresh_idle_hud_pools = orig_refresh
            mod._reformat_equipped_card = orig_reformat_equipped_card

    def test_repeated_raw_health_for_same_integer_triggers_cached_reset(self):
        class FakeField:
            def __init__(self, text):
                self.text = text

            def GetText(self):
                return self.text

            def SetText(self, value):
                self.text = value

        class FakeMovie:
            def __init__(self, field):
                self.field = field
                self.init_calls = 0

            def InitCachedValues(self):
                self.init_calls += 1

        field = FakeField("88829")
        movie = FakeMovie(field)
        orig_hud_field = mod._hud_field
        orig_applied = dict(mod._hud_applied)
        orig_stuck = mod._health_stuck_count
        orig_settle = mod._settle_frames
        try:
            mod._hud_applied.clear()
            mod._health_stuck_count = 0
            mod._settle_frames = 0
            mod._hud_field = lambda _m, _k: field

            self.assertTrue(mod._restore_health_if_raw(movie))
            self.assertEqual(field.text, "88,829")
            self.assertEqual(movie.init_calls, 0)

            # Game overwrites back to same raw integer twice
            field.text = "88829"
            self.assertTrue(mod._restore_health_if_raw(movie))
            self.assertEqual(movie.init_calls, 0)

            field.text = "88829"
            self.assertFalse(mod._restore_health_if_raw(movie))
            self.assertEqual(movie.init_calls, 1)
            self.assertGreaterEqual(mod._settle_frames, 2)
        finally:
            mod._hud_field = orig_hud_field
            mod._hud_applied.clear()
            mod._hud_applied.update(orig_applied)
            mod._health_stuck_count = orig_stuck
            mod._settle_frames = orig_settle


if __name__ == "__main__":
    unittest.main()
