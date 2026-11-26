"""Regression for the complete 171-byte frame received from software 5114."""
import json
from pathlib import Path
import unittest
from unittest.mock import Mock
import test_sim4le_reader as reader_tests
import test_measurement_logs as log_tests
from test_sim4le_kwp import frame
from sim4le_reader import Sim4leReader
from sim4le_measurements import decode_snapshot
from sim4le_kwp import positive_reply
from ecu_reader import DiagnosticError

class ShortSnapshotTests(unittest.TestCase):
    def test_real_frame_connects_and_preserves_missing_values_in_logs(self):
        setup = reader_tests.ReaderTests()
        setup.setUp()
        fixture = json.loads((Path(__file__).resolve().parents[2] / 'fixtures/sim4le_5114_fixed.json').read_text())
        setup.elm.command.side_effect = lambda cmd, **kw: (
            frame(b'\x5a\x94' + fixture['software'].encode()) if cmd.startswith('1A94') else
            fixture['reply'] if cmd.startswith('2101') else 'OK')
        reader = Sim4leReader(setup.elm, setup.args, setup.journal)
        reader.identify(Mock())
        publish = Mock()
        reader.start(Mock(), Mock(), publish)
        sample = publish.call_args.args[0]
        self.assertEqual(len(sample.ecu_raw), 171)
        self.assertEqual(reader.ecu_identification_status, 'provisional_171_prefix_offsets')
        self.assertIn('experimental', reader.mode)
        records, rows = log_tests.MeasurementLogTests().capture(sample)
        self.assertEqual(records[0]['sim4le_2101_raw'], sample.ecu_raw.hex().upper())
        for key in ('bypass_pot1_raw', 'bypass_pot2_raw'):
            self.assertIsNone(records[0][key])
            self.assertEqual(rows[0][key], '')
        for i in range(171, 178):
            self.assertNotIn(f'sim4le_2101_byte_{i:03d}', records[0])
            self.assertEqual(rows[0][f'sim4le_2101_byte_{i:03d}'], '')
        payload = positive_reply(fixture['reply'], b'\x21\x01', b'\x61\x01', 173)
        self.assertEqual(len(decode_snapshot(payload).ecu_raw), 171)
        for bad in (payload[:-1], payload + b'\0', b'\x61\x02' + payload[2:]):
            with self.assertRaises(DiagnosticError):
                decode_snapshot(bad)
        corrupt = fixture['reply'][:-2] + '00'
        with self.assertRaises(DiagnosticError):
            positive_reply(corrupt, b'\x21\x01', b'\x61\x01', 173)

    def test_unknown_software_selects_layout_from_each_complete_response(self):
        setup = reader_tests.ReaderTests()
        setup.setUp()
        setup.elm.command.side_effect = lambda cmd, **kw: (
            frame(b'\x5a\x94' + b'6577815999--') if cmd.startswith('1A94') else
            setup.reply if cmd.startswith('2101') else 'OK')
        reader = Sim4leReader(setup.elm, setup.args, setup.journal)
        reader.identify(Mock())
        self.assertEqual(reader.ecu_identification_status, 'identified_layout_pending')
        for size in (171, 178, 171):
            setup.reply = frame(b'\x61\x01' + bytes(size))
            sample = reader.read()
            self.assertEqual(len(sample.ecu_raw), size)
            self.assertEqual('experimental' in reader.mode, size == 171)
        for size in (0, 170, 172, 177, 179):
            setup.reply = frame(b'\x61\x01' + bytes(size))
            with self.assertRaises(DiagnosticError):
                reader.read()
