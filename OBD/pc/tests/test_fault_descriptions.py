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
from mercedes_dashboard import FaultMenu
from rich.console import Console


class FaultDescriptionTests(unittest.TestCase):
    def test_android_catalogue_matches_pc(self):
        source = (Path(__file__).resolve().parents[2] / 'android/app/src/main/java/com/drasite/mercedesobd/Me21FaultDescriptions.kt').read_text(encoding='utf-8')
        rows = re.findall(r'"(P[0-9A-F]{4})" to \(("[^"]*") to ("[^"]*")\)', source)
        self.assertEqual(DESCRIPTIONS, {c: (json.loads(es), json.loads(en)) for c, es, en in rows})

    def test_unknown_and_other_ecu_are_not_mislabelled(self):
        with patch.object(dashboard_i18n, 'LANGUAGE', 'en'):
            self.assertIn('Supercharger', fault_description('P0806'))
            self.assertIn('not documented', fault_description('P1999'))
            self.assertIsNone(fault_description('P0806', 'confirmed_obd'))

    def test_menu_keeps_code_status_description_and_scroll(self):
        for language, label in [('es', 'Embrague'), ('en', 'Supercharger')]:
            menu = FaultMenu(demo=True)
            menu.result_status = 'read'
            menu.faults = [dict(code='P0806', status=64)] * 20
            output = io.StringIO()
            console = Console(file=output, width=74, color_system=None)
            with patch.object(dashboard_i18n, 'LANGUAGE', language):
                console.print(menu.render(console, height=menu.preferred_height()))
            self.assertIn(label, output.getvalue())
            self.assertIn('P0806', output.getvalue())
            self.assertIn('40', output.getvalue())
            self.assertGreater(menu.scroll_limit, 0)
