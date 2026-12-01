import io
import json
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard_i18n
from fault_descriptions import DESCRIPTIONS, fault_description
from sim4le_fault_descriptions import SIM4LE_DESCRIPTIONS
from mercedes_dashboard import FaultMenu
from dashboard_dialog import DashboardDialog
from rich.console import Console
from rich.text import Text


class FaultDescriptionTests(unittest.TestCase):
    def test_android_catalogue_matches_pc(self):
        source = (Path(__file__).resolve().parents[2] / 'android/app/src/main/java/com/drasite/mercedesobd/Me21FaultDescriptions.kt').read_text(encoding='utf-8')
        rows = re.findall(r'"(P[0-9A-F]{4})" to \(("[^"]*") to ("[^"]*")\)', source)
        self.assertEqual(DESCRIPTIONS, {c: (json.loads(es), json.loads(en)) for c, es, en in rows})

    def test_unknown_and_other_ecu_are_not_mislabelled(self):
        with patch.object(dashboard_i18n, 'LANGUAGE', 'en'):
            self.assertIn('Supercharger', fault_description('P0806'))
            self.assertIn('not documented', fault_description('P1999'))
            self.assertIn('SIM4LE description not documented', fault_description('P0806', 'confirmed_obd'))

    def test_menu_keeps_code_status_description_and_scroll(self):
        for language, label in [('es', 'Embrague'), ('en', 'Supercharger')]:
            menu = FaultMenu(demo=True)
            menu.result_status = 'read'
            menu.faults = [dict(code='P0806', status=64)] * 20
            output = io.StringIO()
            console = Console(file=output, width=74, color_system=None)
            with patch.object(dashboard_i18n, 'LANGUAGE', language):
                console.print(menu.render(console, height=25))
            self.assertIn(label, output.getvalue())
            self.assertIn('P0806', output.getvalue())
            self.assertIn('40', output.getvalue())
            self.assertGreater(menu.scroll_limit, 0)

    def test_pages_fill_available_height_without_clipping_wrapped_faults(self):
        for language in ('es', 'en'):
            for scope in (None, 'confirmed_obd'):
                for width, height in ((58, 25), (74, 25), (74, 40)):
                    with self.subTest(language=language, scope=scope, width=width, height=height):
                        menu = FaultMenu()
                        menu.open = True
                        menu.result_status = 'read'
                        menu.fault_scope = scope
                        menu.faults = [dict(code=f'P{i:04}', status=64, scope=scope) for i in range(40)]
                        console = Console(file=io.StringIO(), width=width, height=height, color_system=None)
                        def description(code, scope):
                            return ('Long description with several wrapped lines ' if int(code[1:]) % 3 == 0
                                    else 'Short description ') + 'END' + code
                        seen = set()
                        with patch.object(dashboard_i18n, 'LANGUAGE', language), \
                                patch('mercedes_dashboard.fault_description', side_effect=description):
                            while True:
                                panel = menu.render(console, width=width, height=height)
                                body = panel.renderable['body'].renderable
                                options = console.options.update(width=width - 6, height=None)
                                self.assertLessEqual(len(console.render_lines(body, options)), height - 10)
                                shown = menu.faults[menu.offset:menu.offset + menu.page_size]
                                output = ''.join(segment.text for line in console.render_lines(panel) for segment in line)
                                for fault in shown:
                                    self.assertIn('END' + fault['code'], output)
                                    seen.add(fault['code'])
                                if menu.offset + menu.page_size < len(menu.faults):
                                    extra = menu.faults[menu.offset:menu.offset + menu.page_size + 1]
                                    table = menu.fault_table(extra, '#0e1b2b')
                                    self.assertGreater(len(console.render_lines(table, options)), height - 12)
                                if menu.offset == menu.scroll_limit:
                                    break
                                menu.key('pagedown')
                        self.assertEqual(seen, {fault['code'] for fault in menu.faults})

    def test_dialog_grows_with_terminal_and_shows_more_than_three_codes(self):
        menu = FaultMenu()
        menu.result_status = 'read'
        menu.faults = [dict(code='P0806', status=64)] * 40
        sizes = []
        for height in (30, 50):
            console = Console(file=io.StringIO(), width=90, height=height, color_system=None)
            console.print(DashboardDialog(Text('Dashboard'), menu))
            sizes.append(menu.page_size)
        self.assertGreater(sizes[0], 3)
        self.assertGreater(sizes[1], sizes[0])


class Sim4leFaultDescriptionTests(unittest.TestCase):
    def test_android_catalogue_and_decompiled_codes(self):
        root = Path(__file__).resolve().parents[3]
        source = (root / 'OBD/android/app/src/main/java/com/drasite/mercedesobd/Sim4leFaultDescriptions.kt').read_text(encoding='utf-8')
        rows = re.findall(r'"(P[0-9A-F]{4})" to \((".*?") to (".*?")\)', source)
        self.assertEqual(SIM4LE_DESCRIPTIONS, {c: (json.loads(es), json.loads(en)) for c, es, en in rows})
        # SAE inventory extracted from the 5126/5122 descriptor tables.
        # Keep tests runnable without the ignored Analysis directory.
        codes = set("""
            P0010 P0101 P0102 P0103 P0106 P0107 P0108 P0112 P0113 P0116
            P0117 P0118 P0119 P0120 P0121 P0122 P0123 P0125 P0128 P0130
            P0131 P0132 P0133 P0134 P0135 P0136 P0137 P0138 P0140 P0141
            P0171 P0172 P0201 P0202 P0203 P0204 P0221 P0222 P0223 P0226
            P0243 P0244 P0245 P0246 P0261 P0262 P0264 P0265 P0267 P0268
            P0270 P0271 P0301 P0302 P0303 P0304 P0325 P0335 P0336 P0340
            P0341 P0351 P0352 P0353 P0354 P0410 P0413 P0414 P0420 P0442
            P0443 P0444 P0445 P0446 P0447 P0448 P0451 P0452 P0453 P0455
            P0456 P0457 P0500 P0562 P0563 P0600 P0605 P0606 P0638 P0700
            P0702 P0705 P0715 P0720 P0730 P0740 P0743 P0748 P0753 P0758
            P0763
        """.split())
        self.assertFalse(codes - SIM4LE_DESCRIPTIONS.keys())

    def test_sim4le_specific_meanings_and_unknowns(self):
        with patch.object(dashboard_i18n, 'LANGUAGE', 'en'):
            self.assertIn('Pedal', fault_description('P0123', 'confirmed_obd'))
            self.assertIn('Boost', fault_description('P0243', 'confirmed_obd'))
            self.assertIn('not documented', fault_description('P2038', 'confirmed_obd'))
            self.assertNotEqual(fault_description('P0243'), fault_description('P0243', 'confirmed_obd'))

    def test_sim4le_menu_shows_description_and_confirmed_status(self):
        menu = FaultMenu(demo=True)
        menu.result_status = 'read'
        menu.fault_scope = 'confirmed_obd'
        menu.faults = [dict(code='P0243', status=None, scope='confirmed_obd')] * 15
        output = io.StringIO()
        console = Console(file=output, width=74, color_system=None)
        with patch.object(dashboard_i18n, 'LANGUAGE', 'es'):
            console.print(menu.render(console, height=25))
        self.assertIn('sobrealimentación', output.getvalue())
        self.assertIn('Confirmado', output.getvalue())
        self.assertGreater(menu.scroll_limit, 0)
