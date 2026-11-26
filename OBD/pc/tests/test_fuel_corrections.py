"""Correction snapshots preserve units and remain strictly on demand."""
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fuel_corrections import CorrectionMeasurements, FuelCorrections, MapSelection
from mercedes_dashboard import CorrectionsMenu
from demo_samples import demo_corrections
import dashboard_i18n
from rich.console import Console


class FuelCorrectionTests(unittest.TestCase):
    def test_map_selection_menu_and_log(self):
        menu = CorrectionsMenu()
        menu.result = FuelCorrections(32768, 32768, 0, maps=MapSelection(12, 2, 128, 1))
        output = io.StringIO()
        console = Console(file=output, width=78, color_system=None)
        with patch.object(dashboard_i18n, 'LANGUAGE', 'es'):
            console.print(menu.render(console, height=menu.preferred_height()))
        for label in ('Banco de mapas', 'Avance', 'Gasolina'):
            self.assertIn(label, output.getvalue())
        fields = menu.result.log_values(8 / 3)
        self.assertEqual((fields['map_bank'], fields['ignition_table'], fields['fuel_table']), (2, 1, 2))

    def test_map_selection_priority_and_cold_override(self):
        for b in (0, 2):
            for c in (0, 128):
                for d in (0, 1):
                    result = MapSelection(1, b, c, d)
                    self.assertEqual(result.bank, 1)
                    self.assertEqual(result.ignition, 1 if d else 2)
                    self.assertEqual(result.fuel, (2 if c else 1) if b else 3)
        self.assertEqual(MapSelection(12, 0, 128, 0, True).fuel, 1)
        self.assertEqual(MapSelection(12, 2, 128, 0, True).fuel, 2)
        self.assertEqual(MapSelection(12, 0, 0, 0).bank, 2)
        self.assertIsNone(MapSelection(13, 0, 0, 0).bank)

    def test_selector_reads_are_profile_specific(self):
        from mercedes_dashboard import ELM, ECU_PROFILES
        for profile in ECU_PROFILES:
            reader = object.__new__(ELM)
            words = {profile.map_bank_address: 1, 0x9C0A: 0, 0x9C0C: 0x0180,
                     0xF734: 200 << 8}
            if profile.fuel_cold_threshold_address is not None:
                words[profile.fuel_cold_threshold_address] = 200
            reader._read_memory_word = Mock(side_effect=words.__getitem__)
            result = reader._read_map_selection(profile)
            self.assertEqual(result.ignition, 1)
            self.assertEqual(result.fuel, 1 if profile.fuel_cold_threshold_address else 3)
            self.assertEqual(reader._read_memory_word.call_count,
                             5 if profile.fuel_cold_threshold_address else 3)


    def test_sim4le_menu_only_shows_learned_values_in_both_languages(self):
        for language in ('en', 'es'):
            menu = CorrectionsMenu(demo=True)
            menu.result = demo_corrections('SIM4LE')
            output = io.StringIO()
            console = Console(file=output, width=78, height=29, color_system=None)
            with patch.object(dashboard_i18n, 'LANGUAGE', language):
                console.print(menu.render(console, width=74, height=19))
            text = output.getvalue()
            for value in ('LTFT low', 'LTFT high', '-3.00', '+2.00', '-35'):
                self.assertIn(value, text)
            self.assertIn('ECU units' if language == 'en' else 'unidades ECU', text)
            self.assertNotIn('ms', text)
            self.assertNotIn('1/2', text)
            self.assertEqual(menu.preferred_height(), 19)

    def test_me21_signed_additive_and_known_trim_values(self):
        result = FuelCorrections(32768, 49152, 0xFFFF)
        values = result.values()
        self.assertEqual((values.low_percent, values.high_percent), (0, 25))
        self.assertEqual((result.additive_signed, values.additive_raw), (-1, -1))
        self.assertAlmostEqual(values.additive_ms, -8 / 3000)
        logged = result.log_values(2)
        self.assertEqual(logged['additive_raw'], 65535)
        self.assertEqual(logged['additive_ms'], -.002)
        self.assertEqual(logged['additive_tick_us_assumed'], 2)

    def test_external_corrections_do_not_assume_a_timer_scale(self):
        values = CorrectionMeasurements(low_percent=-16.88, additive_raw=167)
        result = FuelCorrections.from_measurements(values)
        self.assertIs(result.values(100), values)
        logged = result.log_values(100)
        self.assertEqual(logged['ltft_low_pct'], -16.88)
        self.assertEqual(logged['additive_signed_raw'], 167)
        for key in ('ltft_low_raw', 'ltft_high_pct', 'additive_ms', 'additive_tick_us_assumed'):
            self.assertIsNone(logged[key], key)

    def test_menu_reads_once_per_request_and_renders_unknown_values(self):
        menu = CorrectionsMenu()
        reader, journal = Mock(ecu_profile=None), Mock()
        result = FuelCorrections.from_measurements(CorrectionMeasurements(low_percent=-16.88))
        reader.read_fuel_corrections.return_value = result
        menu.service(reader, journal)
        reader.read_fuel_corrections.assert_not_called()
        menu.ready = True
        menu.show()
        menu.service(reader, journal)
        menu.service(reader, journal)
        reader.read_fuel_corrections.assert_called_once()
        self.assertIs(menu.result, result)
        output = io.StringIO()
        console = Console(file=output, width=80, height=24, color_system=None)
        console.print(menu.render(console))
        text = output.getvalue()
        self.assertIn('-16.88', text)
        self.assertIn('—', text)
        self.assertNotIn('None', text)
        menu.request()
        menu.close()
        menu.service(reader, journal)
        reader.read_fuel_corrections.assert_called_once()
