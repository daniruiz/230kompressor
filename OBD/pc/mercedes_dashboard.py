#!/usr/bin/env python3
"""MercedesOBD dashboard. Python 3.10+, rich; pyserial for a real ECU.
Demo: python3 mercedes_dashboard.py --demo
Car:  python3 mercedes_dashboard.py /dev/ttyUSB0

The alert counter tracks observed rises in candidate knock corrections, NOT a
validated ECU knock counter. F746 is the common requested injection duration,
not a measured electrical pulse. Milliseconds use a provisional timer scale.
ECU supply voltage is not polled. The adapter's ATRV voltage is logged every
five seconds, independently of the fixed ECU group. Voltage-dependent injection
breakdown fields remain unavailable; total injection and duty use F746 and RPM.
The ECU knock correction loop rotates four internal channels (8398..839B).
The fast group reads four correction bytes, STFT, temperatures, RPM, injection,
load, bypass command, ignition advance, throttle and narrowband oxygen.
LTFT occupies the remaining slot: twelve fixed IDs, one group read per cycle.
STN/OBDLink: validate P4=0 replies, then measure 60/25 ms P3 with rollback.
ELM clones: automatically benchmark shorter host-side waits on grouped reads.
Use --no-adapter-tuning to disable automatic timing optimisation.
Stored LTFT endpoints and learned additive adaptation are read only on demand
in the Corrections menu (C), via three service 23 requests.
At connection, read the software reference directly from the six known ROM
locations and select its LTFT addresses. Ten analysed profiles are supported.
Unknown/unverified software disables only the on-demand correction readings.
Identification runs once, before grouping/timing optimisation; no extra fast IDs.
This on-demand policy does not change the ECU's adaptation timing.
Oxygen sensor voltage follows the stock PID 14 conversion, NOT wideband lambda/AFR.
MAF uses ID1107's processed ECU airflow byte (F74C), converted
at 1.1108 g/s per unit. This quantized value can be model-substituted and
saturates at 255; the same ID supplies the internal load byte (F74D).
ID118A supplies the final bypass command and an auxiliary limit. Boost displays
the normalized command as a percentage, not measured position or boost pressure.
ME2.1 ignition uses 66 - raw*0.75: positive before TDC, unlike its native sign.
Memory service framing is derived from ECU code, pending on-car validation.
"""
from __future__ import annotations
import argparse
import csv
from collections import deque
import datetime as dt
import json
import math
import os
from pathlib import Path
import queue
import sys
import threading
import time
from contextlib import contextmanager

if __package__:
    from .build_version import APP_VERSION, BUILD_DATE
    from .ecu_reader import EcuReader, DiagnosticError, LinkTimeout
    from .auto_reader import AutoReader
    from .ecu_preferences import EcuPreferences
    from .elm_adapter import ADAPTER_VOLTAGE_INTERVAL_S, ECU_PROFILES, ELM, IDS, connect_adapter
    from .sim4le_log import EXTRA_FIELDS, snapshot_fields
    from .me21_measurements import (InjectorCalibration, VOLTAGE_V_PER_RAW_EST,
                                    ecu_voltage_est, injection_metrics)
    from .demo_samples import demo_sample, demo_corrections
    from .measurements import Measurements
    from .fault_descriptions import fault_description
    from .temperature_alerts import TemperatureAlerts
    from .dashboard_i18n import tr, rpm_text, mode_text, profile_text, localized_arguments
else:
    from build_version import APP_VERSION, BUILD_DATE
    from ecu_reader import EcuReader, DiagnosticError, LinkTimeout
    from auto_reader import AutoReader
    from ecu_preferences import EcuPreferences
    from elm_adapter import ADAPTER_VOLTAGE_INTERVAL_S, ECU_PROFILES, ELM, IDS, connect_adapter
    from sim4le_log import EXTRA_FIELDS, snapshot_fields
    from me21_measurements import (InjectorCalibration, VOLTAGE_V_PER_RAW_EST,
                                   ecu_voltage_est, injection_metrics)
    from demo_samples import demo_sample, demo_corrections
    from measurements import Measurements
    from fault_descriptions import fault_description
    from temperature_alerts import TemperatureAlerts
    from dashboard_i18n import tr, rpm_text, mode_text, profile_text, localized_arguments

try:
    from rich import box
    from rich.align import Align
    from rich.console import Console, Group
    from rich.color import Color
    from rich.layout import Layout
    from rich.live import Live
    from rich.panel import Panel
    from rich.rule import Rule
    from rich.table import Table
    from rich.text import Text
except ImportError:
    raise SystemExit(tr('Instala la interfaz: python3 -m pip install rich', 'Install the interface: python3 -m pip install rich'))

if __package__:
    from .dashboard_dialog import DashboardDialog
else:
    from dashboard_dialog import DashboardDialog

MIN_WIDTH = 78
MIN_HEIGHT = 29

BG = '#000000'
MUTED = '#9aaec8'
CYAN = '#57d8ed'
RED = '#ff2222'
GREEN = '#45edcb'
AMBER = '#ffd27a'
ORANGE = '#ff9f43'
MAGENTA = '#8738fc'

PEAK_COLORS = {
    CYAN: '#3487ff',
    AMBER: '#ff7b24',
    MAGENTA: RED,
    GREEN: '#02d7fa',
    RED: '#ff7540',
}


class KnockSound:
    """Play finite knock bursts or continuous temperature beeps off the ECU thread."""
    def __init__(self):
        self.condition = threading.Condition()
        self.temperature_warning = False
        self.remaining_beeps = 0
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._run, name='knock-sound', daemon=True)
        self.thread.start()

    def update(self, *, retard=False, temperature=False):
        with self.condition:
            if self.stopped.is_set():
                return
            # Temperature takes priority; never queue knock bursts behind it.
            if temperature or self.temperature_warning:
                self.remaining_beeps = 0
            if retard and not temperature and not self.remaining_beeps:
                self.remaining_beeps = 6
            self.temperature_warning = temperature
            self.condition.notify()

    def _tone(self):
        if sys.platform == 'win32':
            import winsound
            winsound.Beep(1800, 70)
        else:
            # Audible if the user's terminal has its bell enabled.
            sys.stdout.write('\a')
            sys.stdout.flush()
            self.stopped.wait(0.07)

    def _run(self):
        while not self.stopped.is_set():
            with self.condition:
                self.condition.wait_for(lambda: self.stopped.is_set() or
                                        self.temperature_warning or self.remaining_beeps)
                if self.stopped.is_set():
                    return
                if not self.temperature_warning:
                    self.remaining_beeps -= 1
            try:
                self._tone()
            except (OSError, RuntimeError):
                pass  # Audio support must never interrupt ECU acquisition.
            if self.stopped.wait(0.04):
                return

    def cancel(self):
        with self.condition:
            self.temperature_warning = False
            self.remaining_beeps = 0

    def close(self):
        with self.condition:
            self.stopped.set()
            self.condition.notify()
        self.thread.join(timeout=0.5)


def fault_status_text(fault):
    if fault.get('scope') == 'confirmed_obd':
        return tr('Confirmado OBD', 'Confirmed OBD')
    return f'0x{fault["status"]:02X}'


class FaultMenu:
    """The acquisition thread alone owns the adapter; the UI queues requests."""
    def __init__(self, demo=False):
        self.requests = queue.Queue(maxsize=1)
        self.ready = False
        self.busy = False
        self.open = False
        self.confirm = False
        self.demo = demo
        self.offset = 0
        self.scroll_limit = 0
        self.page_size = 1
        self.focus = 0
        self.confirm_focus = 0
        self.faults = None
        self.fault_scope = None
        self.result_status = 'idle'
        self.updated_at = None
        self.message = tr('Pulsa 1 para leer los errores.', 'Press 1 to read faults.')
        self.demo_faults = [dict(code='P0300', status=0, raw='DEMO')]

    def key(self, key):
        if not key:
            return
        key = key.lower()
        if key == 'e':
            self.open = not self.open
            self.confirm = False
            self.focus = 0
        elif self.open and key in ('\x1b', '0'):
            if not self.confirm or key == '0':
                self.open = False
            self.confirm = False
        elif self.open:
            if self.confirm:
                if key in ('\t', 'left', 'right'):
                    self.confirm_focus = 1 - self.confirm_focus
                elif key in ('n', 's', 'y', '\r', '\n'):
                    clear = key in ('s', 'y') or (key in ('\r', '\n') and self.confirm_focus == 1)
                    self.confirm = False
                    if clear:
                        self.request(True)
                return
            if key in ('\t', 'left', 'right'):
                self.focus = (self.focus + (-1 if key == 'left' else 1)) % 3
            elif key in ('\r', '\n'):
                self.key(('1', '2', '0')[self.focus])
            elif not self.busy:
                if key == '1':
                    self.request(False)
                elif key == '2':
                    if self.ready:
                        self.confirm = True
                        self.confirm_focus = 0  # Enter alone always cancels a new confirmation.
                    else:
                        self.result_status = 'waiting'
                        self.message = tr('Espera a recibir datos de la ECU.', 'Wait for live ECU data.')
                elif key in ('j', 'down', 'pagedown'):
                    self.offset = min(self.offset + (self.page_size if key == 'pagedown' else 1), self.scroll_limit)
                elif key in ('k', 'up', 'pageup'):
                    self.offset = max(0, self.offset - (self.page_size if key == 'pageup' else 1))

    def request(self, clear):
        if not self.ready:
            self.result_status = 'waiting'
            self.message = tr('Espera a recibir datos de la ECU.', 'Wait for live ECU data.')
            return
        self.busy = True
        self.offset = 0
        self.result_status = 'clearing' if clear else 'reading'
        self.message = tr('Borrando errores…', 'Clearing faults…') if clear else tr('Leyendo memoria de averías…', 'Reading fault memory…')
        self.requests.put_nowait(clear)

    def service(self, elm: EcuReader | None, journal, demo_ecu='ME2.1'):
        try:
            clear = self.requests.get_nowait()
        except queue.Empty:
            return
        try:
            if elm is None:
                self.fault_scope = 'confirmed_obd' if demo_ecu == 'SIM4LE' else None
                if clear:
                    self.demo_faults.clear()
                faults = ([dict(fault, status=None, scope='confirmed_obd') for fault in self.demo_faults]
                          if self.fault_scope else self.demo_faults)
                journal.write('dtc_demo', clear=clear)
            else:
                self.fault_scope = getattr(elm, 'fault_scope', None)
                if clear:
                    elm.clear_faults()
                    faults = []
                else:
                    faults = elm.read_faults()
            if clear:
                self.faults = None
                self.message = tr('La ECU ha aceptado el borrado. Pulsa 1 para comprobar si quedan errores.',
                                  'The ECU accepted the clear request. Press 1 to check for remaining faults.')
                self.result_status = 'cleared'
            else:
                self.faults = list(faults)
                self.message = '\n'.join(f'{f["code"]} · {fault_status_text(f)}' for f in faults) or tr('No hay errores almacenados', 'No stored faults')
                self.result_status = 'read'
            self.updated_at = dt.datetime.now().strftime('%H:%M:%S')
        except Exception as exc:
            self.message = str(exc)
            self.result_status = 'error'
            if isinstance(exc, (LinkTimeout, InterruptedError)):
                raise
        finally:
            self.busy = False

    def preferred_height(self, console=None, width=74):
        if self.confirm:
            return 17
        if self.result_status == 'error':
            return 21
        if self.result_status == 'read' and self.faults and console is not None:
            options = console.options.update(width=max(1, width - 6), height=None)
            rows = console.render_lines(self.fault_table(self.faults, '#0e1b2b'), options, pad=False)
            return max(19, 12 + len(rows))
        return max(19, 16 + 3 * len(self.faults or [])) if self.result_status == 'read' else 17

    def fault_table(self, faults, background):
        table = Table(box=box.SIMPLE_HEAD, expand=True, padding=(0, 1), show_edge=False,
                      header_style=MUTED, row_styles=[f'on {background}', 'on #15263a'])
        table.add_column(tr('Código', 'Code'), style=f'bold {AMBER}', width=6)
        table.add_column(tr('Descripción', 'Description'), style='white', ratio=3)
        table.add_column(tr('Estado', 'Status') if self.fault_scope == 'confirmed_obd' else tr('Estado ECU (hex)', 'ECU status (hex)'), justify='right', style='white', ratio=1)
        for fault in faults:
            table.add_row(fault['code'], fault_description(fault['code'], self.fault_scope), fault_status_text(fault))
        return table

    def fitting_fault_count(self, console, options, height, start, background, from_end=False):
        # Measure complete rows, including wrapped descriptions and table headings.
        low, high = 0, min(len(self.faults) - start, max(1, height))
        while low < high:
            count = (low + high + 1) // 2
            faults = self.faults[-count:] if from_end else self.faults[start:start + count]
            lines = console.render_lines(self.fault_table(faults, background), options, pad=False)
            if len(lines) <= height:
                low = count
            else:
                high = count - 1
        return max(1, low)

    def render(self, console, width=74, height=21):
        background = '#0e1b2b'
        color = RED if self.confirm else CYAN
        content = Layout()
        content.split_column(Layout(name='header', size=3), Layout(name='body', ratio=1), Layout(name='actions', size=3))
        header = Table.grid(expand=True)
        header.add_column(ratio=1)
        header.add_column(justify='right')
        connection = tr('DEMO · datos simulados', 'DEMO · simulated data') if self.demo else tr('ECU conectada', 'ECU connected') if self.ready else tr('Sin conexión', 'Not connected')
        header.add_row(Text('● ' + connection, style=AMBER if self.demo or not self.ready else GREEN),
                       Text(self.updated_at or '', style=MUTED))
        content['header'].update(Group(header, Rule(style='#29405b')))
        body_height = max(1, height - 10)  # Borders, padding, header and actions.
        if self.confirm:
            body = Group(
                Text(tr('¿Borrar todos los errores?', 'Clear all stored faults?'), style=f'bold {RED}'),
                '',
                Text(tr('Se eliminarán también sus datos de diagnóstico.', 'Their diagnostic data will also be erased.'), style='white'),
                '',
                Text(tr('Motor parado y contacto puesto.', 'Engine stopped, ignition on.'), style=f'bold {AMBER}'),
            )
            buttons = [(tr('[N] Cancelar', '[N] Cancel'), CYAN, True),
                       (tr('[S] Borrar', '[Y] Clear'), RED, True)]
            focus = self.confirm_focus
            help_text = tr('Tab / ← → Elegir · Enter Aceptar · Esc Cancelar', 'Tab / ← → Select · Enter Accept · Esc Cancel')
        else:
            if self.result_status == 'read' and self.faults:
                table_options = console.options.update(width=max(1, width - 6), height=None)
                table_height = max(1, body_height - 2)  # Count and page indicator.
                last_page_size = self.fitting_fault_count(console, table_options, table_height,
                                                         0, background, from_end=True)
                self.scroll_limit = max(0, len(self.faults) - last_page_size)
                self.offset = min(self.offset, self.scroll_limit)
                self.page_size = self.fitting_fault_count(console, table_options, table_height,
                                                         self.offset, background)
                shown = self.faults[self.offset:self.offset + self.page_size]
                table = self.fault_table(shown, background)
                count_label = tr('1 error almacenado', '1 stored fault') if len(self.faults) == 1 else tr(f'{len(self.faults)} errores almacenados', f'{len(self.faults)} stored faults')
                if self.fault_scope == 'confirmed_obd':
                    count_label = tr(f'Fallos confirmados OBD: {len(self.faults)}', f'Confirmed OBD faults: {len(self.faults)}')
                body = Group(Text(count_label, style='bold white'), table,
                             Text(tr(f'{self.offset + 1}–{self.offset + len(shown)} de {len(self.faults)}',
                                     f'{self.offset + 1}–{self.offset + len(shown)} of {len(self.faults)}'), style=MUTED, justify='right'))
            else:
                labels = {
                    'idle': (tr('Memoria de averías', 'Fault memory'), CYAN),
                    'waiting': (tr('Esperando conexión', 'Waiting for connection'), AMBER),
                    'reading': (tr('Lectura en curso', 'Reading faults'), CYAN),
                    'clearing': (tr('Borrado en curso', 'Clearing faults'), AMBER),
                    'read': (tr('Sin errores almacenados', 'No stored faults'), GREEN),
                    'cleared': (tr('Borrado aceptado', 'Clear request accepted'), GREEN),
                    'error': (tr('No se pudo completar la operación', 'Could not complete the operation'), RED),
                }
                title, tone = labels[self.result_status]
                message = self.message if self.result_status != 'read' else tr('La ECU no ha devuelto códigos de error.', 'The ECU returned no fault codes.')
                if self.result_status == 'read' and self.fault_scope == 'confirmed_obd':
                    title = tr('Sin fallos confirmados OBD', 'No confirmed OBD faults')
                    message = tr('La ECU no ha devuelto fallos confirmados mediante OBD.', 'The ECU returned no confirmed faults through OBD.')
                lines = Text(message).wrap(console, max(1, width - 6))
                self.page_size = max(1, body_height - 2)
                self.scroll_limit = max(0, len(lines) - self.page_size)
                self.offset = min(self.offset, self.scroll_limit)
                body = Group(Text(title, style=f'bold {tone}'), '', *lines[self.offset:self.offset + self.page_size])
            buttons = [(tr('[1] Leer', '[1] Read'), CYAN, self.ready and not self.busy),
                       (tr('[2] Borrar', '[2] Clear'), RED, self.ready and not self.busy),
                       (tr('[Esc] Cerrar', '[Esc] Close'), MUTED, True)]
            focus = self.focus
            help_text = tr('Tab / ← → Elegir · Enter Aceptar · ↑ ↓ / J K Desplazar',
                           'Tab / ← → Select · Enter Accept · ↑ ↓ / J K Scroll')
        content['body'].update(body)
        actions = Table.grid(expand=True)
        for _ in buttons:
            actions.add_column(ratio=1, justify='center')
        actions.add_row(*[Text(' ' + label + ' ', style=(f'bold {tone} on #24414a' if i == focus and enabled
                            else f'{tone if enabled else "dim #53657c"} on #1a2b40')) for i, (label, tone, enabled) in enumerate(buttons)])
        content['actions'].update(Group(Rule(style='#29405b'), actions, Text(help_text, justify='center', no_wrap=True, overflow='ellipsis')))
        return Panel(content, title=Text(tr(' ERRORES DE LA ECU ', ' ECU FAULT CODES '), style=f'bold {color}'),
                     box=box.ROUNDED, border_style=color, style=f'white on {background}', padding=(1, 2), width=width, height=height)


class CorrectionsMenu:
    """Queue one snapshot per open/refresh; never poll while the menu is idle."""
    def __init__(self, demo=False, tick_us=8/3):
        self.demo, self.tick_us = demo, tick_us
        self.requests = queue.Queue(maxsize=1)
        self.lock = threading.RLock()
        self.ready = self.busy = self.open = False
        self.generation = 0
        self.result = None
        self.updated_at = None
        self.focus = 0
        self.message = ''
        self.error = False

    def show(self):
        with self.lock:
            self.open = True
            self.focus = 0
            self.request()

    def close(self):
        with self.lock:
            self.open = self.busy = False
            self.generation += 1
            try:
                self.requests.get_nowait()
            except queue.Empty:
                pass

    def key(self, key):
        if key.lower() in ('c', '\x1b', '0'):
            self.close()
        elif key in ('\t', 'left', 'right'):
            self.focus = 1 - self.focus
        elif key in ('\r', '\n'):
            self.close() if self.focus else self.request()
        elif key.lower() in ('r', '1'):
            self.request()

    def request(self):
        with self.lock:
            if self.busy or not self.open:
                return
            self.result = self.updated_at = None
            self.error = False
            if not self.ready:
                self.message = tr('Espera a recibir datos y pulsa Actualizar.', 'Wait for live data, then select Refresh.')
                return
            self.busy = True
            self.message = tr('Leyendo correcciones y selección de mapas…', 'Reading corrections and map selection…')
            self.requests.put_nowait(self.generation)

    def service(self, elm: EcuReader | None, journal, demo_ecu='ME2.1'):
        try:
            generation = self.requests.get_nowait()
        except queue.Empty:
            return
        with self.lock:
            if not self.open or generation != self.generation:
                return
        try:
            result = elm.read_fuel_corrections() if elm is not None else demo_corrections(demo_ecu)
            profile = elm.ecu_profile if elm is not None else None
            journal.write('fuel_corrections', demo=elm is None,
                          software=profile.software if profile else None,
                          ltft_low_address=f'0x{profile.ltft_low_address:04X}' if profile else None,
                          ltft_high_address=f'0x{profile.ltft_high_address:04X}' if profile else None,
                          additive_address=f'0x{profile.additive_address:04X}' if profile else None,
                          **result.log_values(self.tick_us))
            with self.lock:
                if self.open and generation == self.generation:
                    self.result = result
                    self.updated_at = dt.datetime.now().strftime('%H:%M:%S')
                    self.message = tr('Lectura puntual · Actualiza para volver a consultar.', 'Snapshot · Refresh to read again.')
        except Exception as exc:
            journal.write('fuel_corrections_error', error=str(exc))
            with self.lock:
                if self.open and generation == self.generation:
                    self.error = True
                    self.message = str(exc)
            if isinstance(exc, (LinkTimeout, InterruptedError)):
                raise
        finally:
            with self.lock:
                if generation == self.generation:
                    self.busy = False

    def finish(self):
        with self.lock:
            self.ready = self.busy = False
            self.generation += 1
            self.message = tr('Sesión finalizada', 'Session ended')

    def preferred_height(self, console=None, width=74):
        return 22 if self.result is not None and self.result.maps is not None else 19

    def render(self, console, width=74, height=22):
        with self.lock:
            content = Layout()
            content.split_column(Layout(name='header', size=2), Layout(name='body', ratio=1), Layout(name='actions', size=3))
            label = tr('DEMO · datos simulados', 'DEMO · simulated data') if self.demo else tr('Adaptaciones aprendidas', 'Learned adaptations')
            if self.updated_at:
                label += ' · ' + self.updated_at
            content['header'].update(Group(Text(label, style=AMBER if self.demo else CYAN), Rule(style='#29405b')))
            body = []
            if self.result is not None:
                table = Table.grid(expand=True, padding=(0, 1))
                table.add_column(style=MUTED, ratio=1)
                table.add_column(justify='right', style=f'bold {GREEN}')
                values = self.result.values(self.tick_us)
                table.add_row('LTFT low', f'{values.low_percent:+.2f} %' if values.low_percent is not None else '—')
                table.add_row('LTFT high', f'{values.high_percent:+.2f} %' if values.high_percent is not None else '—')
                if values.additive_ms is not None:
                    table.add_row(tr('Corrección aditiva', 'Additive correction'), f'~{values.additive_ms:+.3f} ms')
                    table.add_row(tr('Aditiva · unidades ECU', 'Additive · ECU units'),
                                  f'{values.additive_raw:+d}' if values.additive_raw is not None else '—')
                else:
                    additive = (f'{values.additive_raw:+d} ' + tr('unidades ECU', 'ECU units')) if values.additive_raw is not None else '—'
                    table.add_row(tr('Corrección aditiva', 'Additive correction'), additive)
                if self.result.maps is not None:
                    maps = self.result.maps
                    table.add_row(tr('Banco de mapas', 'Map bank'), str(maps.bank) if maps.bank else '—')
                    table.add_row(tr('Avance', 'Ignition'), str(maps.ignition))
                    table.add_row(tr('Gasolina', 'Fuel'), str(maps.fuel))
                body.extend([table, ''])
            body.extend(['', Text(self.message, style=RED if self.error else CYAN if self.busy else MUTED)])
            content['body'].update(Group(*body))
            actions = Table.grid(expand=True)
            actions.add_column(ratio=1, justify='center')
            actions.add_column(ratio=1, justify='center')
            actions.add_row(*[Text(label, style=f'bold {CYAN if i == 0 else MUTED} on {"#24414a" if i == self.focus else "#1a2b40"}')
                             for i, label in enumerate((tr('[R] Actualizar', '[R] Refresh'), tr('[Esc] Cerrar', '[Esc] Close')))])
            content['actions'].update(Group(Rule(style='#29405b'), actions,
                                           Text(tr('Tab / ← → Elegir · Enter Aceptar', 'Tab / ← → Select · Enter Accept'), style=MUTED, justify='center')))
            return Panel(content, title=tr(' LECTURA DE CORRECCIONES ', ' CORRECTION READINGS '),
                         width=width, height=height, box=box.ROUNDED, border_style=CYAN,
                         style='white on #0e1b2b', padding=(1, 2))


@contextmanager
def keyboard_reader():
    """Nonblocking keys, with POSIX terminal state restored on every exit."""
    if not sys.stdin.isatty():
        yield lambda: ''
    elif sys.platform == 'win32':
        import msvcrt
        def read():
            if not msvcrt.kbhit():
                return ''
            key = msvcrt.getwch()
            if key == '\x03':
                raise KeyboardInterrupt
            if key in ('\x00', '\xe0'):
                return {'H': 'up', 'P': 'down', 'K': 'left', 'M': 'right', 'I': 'pageup', 'Q': 'pagedown'}.get(msvcrt.getwch(), '')
            return key
        yield read
    else:
        import select
        import termios
        import tty
        fd = sys.stdin.fileno()
        settings = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            def read():
                if not select.select([sys.stdin], [], [], 0)[0]:
                    return ''
                key = os.read(fd, 1).decode('ascii', errors='ignore')
                if key != '\x1b':
                    return key
                sequence = ''
                while len(sequence) < 5 and select.select([sys.stdin], [], [], 0.02)[0]:
                    sequence += os.read(fd, 1).decode('ascii', errors='ignore')
                    if sequence[-1:] in 'ABCD~':
                        break
                return {'[A': 'up', '[B': 'down', '[C': 'right', '[D': 'left', '[5~': 'pageup', '[6~': 'pagedown'}.get(sequence, '\x1b')
            yield read
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, settings)


class Journal:
    def __init__(self, root: Path, enabled: bool):
        self.csv_stream = None
        self.stream = None
        self.path = None
        self.csv_path = None
        self.ecu_family = None
        self.last_flush = 0.0
        self.csv_started_at = None
        if enabled:
            root.mkdir(parents=True, exist_ok=True)
            self.path = root / dt.datetime.now().strftime('obd_%Y%m%d_%H%M%S_%f.jsonl')
            self.stream = self.path.open('x', encoding='utf-8')
            self.csv_path = self.path.with_suffix('.csv')
            try:
                self.csv_stream = self.csv_path.open('x', encoding='utf-8', newline='')
            except OSError:
                self.stream.close()
                raise
            # Common engine readings first; SIM4LE adds the complete block.
            # Load stays in ECU units because its physical scale is not verified.
            self.csv_fields = ['Time','utc','rpm','load_raw','throttle_pct','maf_g_s',
                'injection_ms','injector_duty_pct','advance_deg']
            self.csv_fields += [f'knock_channel_{i}_deg' for i in range(1,5)]
            self.csv_fields += ['stft_pct','ltft_pct',
                                'coolant_C','iat_C','oxygen_voltage_V','adapter_voltage_V']
            self.csv_fields += EXTRA_FIELDS + ('bypass_pct', 'app_version')
            self.csv_writer = csv.DictWriter(self.csv_stream, fieldnames=self.csv_fields)
            self.csv_writer.writeheader()

    def sample(self, sample, args, model, event):
        if self.stream is None:
            return
        readings = sample.values(args.tick_us)
        values = dict(demo=args.demo, rpm=readings.rpm, load_raw=sample.load,
            **injection_metrics(sample, args),
            cycle_ms=sample.interval_ms, acquisition_ms=sample.duration_ms, observed_count=model.count, observed_event=event,
            coolant_C=readings.temperatures_c[0], iat_C=readings.temperatures_c[1],
            coolant_raw=sample.temperatures[0], iat_raw=sample.temperatures[1], pairs_raw=sample.pairs_raw,
            diagnostic_ids=[f'11{i:02X}' for i in sample.diagnostic_ids])
        for i,n in enumerate(sample.corrections,1):
            values[f'knock_channel_{i}_raw']=n
        for i,n in enumerate(readings.retard_degrees,1):
            values[f'knock_channel_{i}_deg']=n
        for name,n,value in zip(('stft','ltft'),sample.trims,readings.trims_percent):
            values[name+'_raw']=n
            values[name+'_pct']=value
        values.update(ecu_voltage_raw=sample.voltage_raw,
                      ecu_voltage_V=ecu_voltage_est(sample.voltage_raw, args.voltage_scale),
                      ecu_voltage_scale_V_per_raw=args.voltage_scale if sample.voltage_raw is not None else None,
                      adapter_voltage_V=sample.adapter_voltage_v,
                      adapter_voltage_age_ms=sample.adapter_voltage_age_ms,
                      adapter_voltage_status=sample.adapter_voltage_status,
                      adapter_voltage_source='ATRV',
                      throttle_raw=sample.throttle_raw,
                      throttle_pct=readings.throttle_percent,
                      bypass_command_raw=sample.bypass_raw,
                      bypass_limit_raw=sample.bypass_limit_raw,
                      bypass_pct=readings.bypass_percent,
                      oxygen_raw=sample.oxygen_raw,
                      oxygen_voltage_V=readings.oxygen_v,
                      oxygen_state=(('rico' if readings.oxygen_rich else 'pobre')
                                    if readings.oxygen_rich is not None else
                                    ('' if readings.oxygen_v is not None else 'sin datos')),
                      maf_g_s=readings.maf_g_s,
                      maf_saturated=readings.maf_at_limit,
                      maf_ecu_raw=sample.maf_ecu_raw,
                      maf_ecu_source='grouped_1107_processed',
                      maf_ecu_at_limit=sample.maf_ecu_raw == 255 if sample.maf_ecu_raw is not None else None,
                      advance_raw=sample.advance_raw,
                      advance_deg=readings.advance_degrees)
        with model.lock:
            profile = model.ecu_profile
            values.update(ecu_software=model.ecu_software,
                          ecu_identification_status=model.ecu_identification_status,
                          ltft_low_address=f'0x{profile.ltft_low_address:04X}' if profile else None,
                          ltft_high_address=f'0x{profile.ltft_high_address:04X}' if profile else None)
        if sample.measurements is not None:
            # Other ECU families must not inherit ME2.1 addresses or metadata.
            legacy = {'diagnostic_ids', 'maf_ecu_source', 'maf_ecu_at_limit',
                      'ltft_low_address', 'ltft_high_address',
                      'ecu_voltage_V', 'ecu_voltage_scale_V_per_raw'}
            values = {key: value for key, value in values.items()
                      if not key.endswith('_raw') and key not in legacy}
            values.update(load_value=readings.load, load_unit=readings.load_unit)
        values['ecu_family'] = sample.ecu_family
        if sample.ecu_family == 'SIM4LE':
            values.update(snapshot_fields(sample))
        self.write('csv_sample', csv_sample_at=sample.at, **values)

    def write(self, kind, *, csv_sample_at=None, **values):
        if self.stream:
            row = {'utc': dt.datetime.now(dt.timezone.utc).isoformat(), 'type': kind, **values}
            if kind in ('session', 'csv_sample'):
                row['app_version'] = APP_VERSION
            self.stream.write(json.dumps(row, ensure_ascii=False) + '\n')
            if kind == 'csv_sample':
                if self.ecu_family is None and row.get('ecu_family') in ('ME2.1', 'SIM4LE'):
                    self.ecu_family = row['ecu_family']
                # Use acquisition time, independent of wall-clock changes or disk delays.
                at = time.monotonic() if csv_sample_at is None else csv_sample_at
                if self.csv_started_at is None:
                    self.csv_started_at = at
                csv_row = {name: row.get(name, '') for name in self.csv_fields}
                csv_row['Time'] = f'{at-self.csv_started_at:.3f}'
                self.csv_writer.writerow(csv_row)
            now = time.monotonic()
            if now - self.last_flush >= 1:
                self.stream.flush()
                self.csv_stream.flush()
                self.last_flush = now

    def close(self):
        try:
            if self.csv_stream:
                self.csv_stream.close()
        finally:
            if self.stream:
                self.stream.close()
        prefix = {'ME2.1': 'me21', 'SIM4LE': 'sim4le'}.get(self.ecu_family)
        if not prefix or self.path is None or not self.path.name.startswith('obd_'):
            return
        # Rename only after both streams close (Windows); never interrupt acquisition.
        path = self.path.with_name(prefix + self.path.name[3:])
        csv_path = path.with_suffix('.csv')
        for target in (path, csv_path):
            if target.exists():
                raise FileExistsError(f'Log already exists: {target}')
        previous_path = self.path
        self.path = self.path.rename(path)
        try:
            self.csv_path = self.csv_path.rename(csv_path)
        except OSError:
            self.path = self.path.rename(previous_path)
            raise


class Model:
    def __init__(self, sound=None):
        self.sound = sound
        self.temperature_alerts = TemperatureAlerts()
        self.lock = threading.RLock()
        self.sample = None
        self.ecu_profile = None
        self.ecu_software = None
        self.ecu_identification_status = 'pending'
        self.previous = None
        self.count = 0
        self.alert_until = 0.0
        self.mode = 'iniciando'
        self.adapter_profile = ''
        self.status = tr('Preparando conexión', 'Preparing connection')
        self.fatal = False
        self.errors = 0
        self.failed = False
        self.samples = 0
        self.times = deque(maxlen=40)
        self.history = {k: deque(maxlen=90) for k in ('rpm', 'load', 'inj', 'duty', 'retard')}
        self.history['retard'] = []  # Start at first positive correction, then retain every sample.
        self.events = deque(maxlen=5)

    def set_ecu(self, elm):
        with self.lock:
            self.ecu_profile = elm.ecu_profile
            self.ecu_software = elm.ecu_software
            self.ecu_identification_status = elm.ecu_identification_status

    def notice(self, message):
        with self.lock:
            self.status = message

    def reject(self, message):
        with self.lock:
            self.errors += 1
            self.failed = True
            self.previous = None
            self.status = message

    def accept(self, sample, tick_us=8/3):
        with self.lock:
            values = sample.values(tick_us)
            if self.sample is not None:
                sample.interval_ms = (sample.at-self.sample.at)*1000
            old = self.previous
            # Initial/gapped samples establish a baseline; they are not events.
            continuous = old is not None and 0 < sample.at-old.at <= 2.0
            raised = []
            old_values = old.values(tick_us) if old is not None else None
            if continuous and (values.rpm or 0) >= 400 and (old_values.rpm or 0) >= 400:
                # The ECU ignition routine indexes four active channel bytes.
                raised = [i for i,(a,b) in enumerate(zip(old_values.retard_degrees[:4], values.retard_degrees[:4])) if b > a]
            if raised:
                self.count += 1  # one observed update, NOT number of combustion knocks
                self.alert_until = sample.at + 3.0
                slots = ','.join(str(i+1) for i in raised)
                self.events.appendleft((sample.at, tr(f'Aumento en canal(es): {slots}', f'Increase in channel(s): {slots}')))
            temperature_hot = self.temperature_alerts.accept(values)
            if self.sound is not None:
                self.sound.update(retard=bool(raised) and values.high_retard,
                                  temperature=temperature_hot)
            self.previous = self.sample = sample
            self.failed = False
            self.samples += 1
            self.times.append(sample.at)
            for key, value in (('rpm', values.rpm), ('load', values.load),
                               ('inj', values.injection_ms), ('duty', values.duty_percent)):
                if value is None:
                    self.history[key].clear()
                else:
                    self.history[key].append(value)
            retard = values.retard
            if retard is not None and (self.history['retard'] or retard > 0):
                self.history['retard'].append(retard)
            self.status = tr('Recibiendo datos', 'Receiving data') if not raised else tr('Aumento de corrección observado', 'Correction increase observed')
            return bool(raised)


def create_reader(args, journal, stop, notice) -> EcuReader:
    transport = connect_adapter(args, journal, stop, notice)
    preferences = EcuPreferences()
    return AutoReader(transport, args, journal, preferred_family=preferences.get(),
                      record_family=preferences.remember,
                      reconnect=lambda: ELM(transport.port, transport.baud, journal, stop,
                                            fast=not args.conservative, repeat=False))


def worker(args, model, stop, journal, faults=None, corrections=None,
           reader_factory=create_reader):
    elm = None
    try:
        if args.demo:
            if faults:
                faults.ready = True
            if corrections:
                corrections.ready = True
            model.mode = 'DEMO ' + args.demo_ecu
            model.ecu_identification_status = 'demo'
            model.notice(tr('Simulación · eventos programados cada 8 segundos', 'Simulation · events scheduled every 8 seconds'))
            started = time.monotonic()
            prev_at = started
            while not stop.is_set():
                if faults:
                    faults.service(None, journal, args.demo_ecu)
                if corrections:
                    corrections.service(None, journal, args.demo_ecu)
                now = time.monotonic()
                t = now-started
                sample = demo_sample(t, args.demo_ecu, at=now, duration_ms=(now-prev_at)*1000)
                if sample.ecu_family == 'ME2.1':
                    sample.diagnostic_ids = IDS
                prev_at = now
                event = model.accept(sample, args.tick_us)
                journal.sample(sample, args, model, event)
                journal.write('sample', demo=True, ecu_family=sample.ecu_family,
                              rpm=sample.rpm, **injection_metrics(sample, args),
                              observed_event=event,
                              observed_count=model.count, cycle_ms=sample.interval_ms, acquisition_ms=sample.duration_ms)
                if stop.wait(0.125):
                    break
            return
        elm = reader_factory(args, journal, stop, model.notice)
        elm.identify(model.notice)
        model.set_ecu(elm)
        def publish_probe(sample):
            event = model.accept(sample, args.tick_us)
            journal.sample(sample, args, model, event)
        elm.start(model.notice, model.reject, publish_probe)
        model.mode = elm.mode
        model.adapter_profile = elm.adapter_profile
        consecutive = 0
        if faults:
            faults.ready = True
        if corrections:
            corrections.ready = True
        while not stop.is_set():
            if faults:
                faults.service(elm, journal)
            if corrections:
                corrections.service(elm, journal)
            try:
                sample = elm.read()
                model.adapter_profile = elm.adapter_profile
                event = model.accept(sample, args.tick_us)
                journal.sample(sample, args, model, event)
                consecutive = 0
                readings = sample.values(args.tick_us)
                journal.write('sample', demo=False, mode=elm.mode, rpm=readings.rpm,
                              **injection_metrics(sample, args), load_raw=sample.load if sample.measurements is None else None,
                              correction_raw=sample.corrections if sample.measurements is None else None,
                              cycle_ms=sample.interval_ms, acquisition_ms=sample.duration_ms,
                              observed_event=event, observed_count=model.count,
                              correction_deg_nominal=list(readings.retard_degrees))
            except LinkTimeout:
                raise
            except DiagnosticError as exc:
                consecutive += 1
                model.reject(str(exc))
                consecutive = elm.recover(exc, consecutive, model.notice)
                model.adapter_profile = elm.adapter_profile
                model.mode = elm.mode
    except InterruptedError:
        pass
    except Exception as exc:
        with model.lock:
            model.fatal = True
            model.failed = True
            model.previous = None
            model.status = f'{type(exc).__name__}: {exc}'
        journal.write('fatal', error=str(exc))
    finally:
        if model.sound is not None:
            model.sound.cancel()
        if faults:
            faults.ready = False
        if corrections:
            corrections.finish()
        if elm:
            elm.close()
        try:
            journal.close()
        except OSError as exc:
            model.reject(tr('Error cerrando registros: ', 'Error closing logs: ') + str(exc))


def gradient_color(color, level):
    """Exact original color at zero; accent hue at full scale."""
    start = Color.parse(color).get_truecolor()
    end = Color.parse(PEAK_COLORS.get(color, color)).get_truecolor()
    amount = max(0.0, min(1.0, level)) ** 1.5
    return '#'+''.join(f'{round(a+(b-a)*amount):02x}' for a,b in zip(start,end))


def bar(value, ceiling, width=24, color=None):
    width = max(1, width)
    fill = round(width*max(0, min(1, value/ceiling))) if ceiling > 0 else 0
    if color is None:
        return '━'*fill + '─'*(width-fill)
    result = Text()
    for x in range(width):
        # Color follows the full scale, not the current filled length:
        # low readings stay near the original color, high readings reach accent.
        result.append('━' if x < fill else '─',
                      style=f'bold {gradient_color(color, x/max(1,width-1))}'
                      if x < fill else MUTED)
    return result


def spark(values, ceiling, width=48, height=7, color=None, full=False):
    """Braille graph: two horizontal and four vertical pixels per terminal cell."""
    tail = list(values) if full else list(values)[-90:]
    width = max(1, width)
    pixels_w, pixels_h = width*2, max(1,height)*4
    if full and len(tail) > max(1, pixels_w-2):
        # Reserve the latest real reading and two held points without losing peaks.
        earlier, latest = tail[:-1], tail[-1]
        buckets = max(1, pixels_w-3)
        tail = [max(earlier[i*len(earlier)//buckets:(i+1)*len(earlier)//buckets])
                for i in range(buckets)] + [latest]
    if tail:
        # Display-only extension: acquisition, history and logs remain untouched.
        tail.extend([tail[-1]]*2)
    # Each pixel column is filled from its curve point down; pixels_h leaves it empty.
    curve_tops = [pixels_h]*pixels_w
    if tail and ceiling > 0:
        for x in range(pixels_w):
            position = x*(len(tail)-1)/(pixels_w-1) if pixels_w > 1 else len(tail)-1
            left = int(position)
            right = min(left+1,len(tail)-1)
            fraction = position-left
            value = tail[left]*(1-fraction)+tail[right]*fraction
            y_from_bottom = min(pixels_h-1,max(0,round(value/ceiling*(pixels_h-1))))
            curve_tops[x] = pixels_h-1-y_from_bottom
    # Braille dot bit positions, indexed [row][column].
    bit = ((0,3),(1,4),(2,5),(6,7))
    lines = []
    for cell_y in range(height):
        line = []
        for cell_x in range(width):
            mask = 0
            for dy in range(4):
                for dx in range(2):
                    if cell_y*4+dy >= curve_tops[cell_x*2+dx]:
                        mask |= 1 << bit[dy][dx]
            line.append(chr(0x2800+mask))
        lines.append(''.join(line))
    if not color:
        return '\n'.join(lines)
    styled = Text()
    for cell_y, line in enumerate(lines):
        # Outline and fill share the same row color and bold styling.
        level = 1-cell_y/(height-1) if height > 1 else 0
        styled.append(line, style=f'bold {gradient_color(color, level)}')
        if cell_y < height-1:
            styled.append('\n')
    return styled


def metric(title, value, unit, detail, color, fraction, trace, bg, *, bar_label=None,
           bar_value=None, bar_width=24):
    text = Text(justify='center')
    text.append(value, style=f'bold {color}')
    text.append(' '+unit, style=MUTED)
    label = Align.center(bar_label if isinstance(bar_label, Text) else Text(bar_label, style=MUTED)) if bar_label is not None else ''
    progress = bar(fraction,1,width=bar_width,color=color)
    if bar_value is not None:
        progress.append(' ')
        progress.append(bar_value)
    content = Group('', text, label, Align.center(progress),
                    Align.center(detail if isinstance(detail, Text) else Text(detail, style=MUTED)),
                    Align.center(trace if isinstance(trace, Text) else Text(trace, style=color)))
    return Panel(content, title=Text(title, style=f'bold {color}'),
                 border_style=color, box=box.ROUNDED, style=f'on {bg}', padding=(0,0))


def rpm_panel(model, values, shown, trace_width, bg):
    rpm = values.rpm or 0
    return metric(tr('RÉGIMEN', 'ENGINE SPEED'), rpm_text(rpm) if shown and values.rpm is not None else '—', 'rpm',
                  tr('0–6.500 rpm', '0–6,500 rpm'), CYAN, rpm/6500,
                  spark(model.history['rpm'],6500,trace_width,color=CYAN), bg)


def load_panel(model, values, shown, trace_width, bg):
    load = values.load or 0
    throttle = Text(tr('Mariposa ', 'Throttle '), style=MUTED)
    throttle.append(f'{values.throttle_percent:.0f} %' if shown and values.throttle_percent is not None else '—', style=f'bold {AMBER}')
    boost = Text('Boost ', style=MUTED)
    boost.append(f'{values.bypass_percent:.0f} %' if shown and values.bypass_percent is not None else '—', style=f'bold {AMBER}')
    load_text = Text(str(load) if shown and values.load is not None else '—', style=f'bold {AMBER}')
    return metric(tr('CARGA INTERNA', 'INTERNAL LOAD'), '', '',
                  boost, AMBER, load/values.load_maximum,
                  spark(model.history['load'],values.load_maximum,trace_width,color=AMBER), bg,
                  bar_label=throttle, bar_value=load_text,
                  bar_width=max(1, min(20, trace_width-len(load_text.plain)-1)))


def injection_panel(model, values, shown, sim4le, trace_width, bg):
    duty = values.duty_percent or 0
    duty_color = RED if shown and duty > 100 else AMBER if shown and duty >= 90 else GREEN
    detail = (
        (f'~{values.injection_ms:.2f} ms' + ('' if sim4le else
            f' · {values.injection_raw} raw' if values.injection_raw is not None else ''))
        if shown and values.injection_ms is not None else tr('Sin lectura de inyección', 'No injection reading')
    )
    return metric(tr('INYECCIÓN', 'INJECTION'),
                  f'~{duty:.1f}' if shown and values.duty_percent is not None else '—', '%',
                  detail, duty_color, duty/100,
                  spark(model.history['duty'], max(100, max(model.history['duty'], default=100)),
                        trace_width, color=duty_color), bg)


def mixture_panel(values, shown, sim4le, width, bg):
    mixture = Table.grid(expand=True, padding=(0,1))
    mixture.add_column(style=MUTED, no_wrap=True)
    mixture.add_column(justify='right', no_wrap=True)
    for label,value in zip(('STFT','LTFT'),values.trims_percent):
        mixture.add_row(label, Text(f'{value:+.2f} %' if shown and value is not None else '—',
                                    style=f'bold {GREEN}'))
    if sim4le:
        map_text = f'{values.map_kpa:.0f}' if shown and values.map_kpa is not None else '—'
        precision = 0 if width < 100 else 1
        maf_text = f'{values.maf_g_s:.{precision}f}' if shown and values.maf_g_s is not None else '—'
        flow = f'{map_text}kPa/{maf_text}g/s' if width < 100 else f'{map_text} kPa · {maf_text} g/s'
        mixture.add_row('MAP/MAF', Text(flow, style=f'bold {CYAN}'))
    else:
        maf = (('≥' if values.maf_at_limit else '~') + f'{values.maf_g_s:.1f} g/s'
               if shown and values.maf_g_s is not None else '—')
        mixture.add_row('MAF' if width < 100 else tr('Caudalímetro', 'Airflow'), Text(maf, style=f'bold {CYAN}'))
    oxygen_label = tr('rico', 'rich') if values.oxygen_rich else tr('pobre', 'lean')
    oxygen = f'{values.oxygen_v:.3f} V' if shown and values.oxygen_v is not None else '—'
    if shown and values.oxygen_v is not None and values.oxygen_rich is not None:
        oxygen = f'{oxygen_label} {values.oxygen_v:.3f}V' if width < 100 else f'{oxygen_label} · {oxygen}'
    mixture.add_row('λ' if width < 100 else tr('Sonda λ', 'O₂ sensor'), Text(oxygen, style=f'bold {AMBER}'))
    return Panel(mixture, title=tr('MEZCLA', 'MIXTURE'), border_style=GREEN,
                 box=box.ROUNDED, style=f'on {bg}')


def temperatures_panel(values, shown, now, bg, no_flash=False):
    temperatures = Table.grid(expand=True, padding=(0,1))
    temperatures.add_column(style=MUTED)
    temperatures.add_column(justify='right')
    hot_temperatures = tuple(shown and TemperatureAlerts.is_hot(value, limit)
                             for value, limit in zip(values.temperatures_c,
                             (TemperatureAlerts.MOTOR_LIMIT, TemperatureAlerts.INTAKE_LIMIT)))
    temperature_color = RED if any(hot_temperatures) else AMBER
    temperature_bg = '#811c31' if any(hot_temperatures) and not no_flash and int(now*4)%2 == 0 else bg
    for label,value,hot in zip((tr('ADMISIÓN', 'INTAKE'),tr('REFRIGERANTE', 'COOLANT')),
                               reversed(values.temperatures_c),reversed(hot_temperatures)):
        temperatures.add_row(label, Text(f'{value:g} °C' if shown and value is not None else '—',
                                        style=f'bold {RED if hot else AMBER}'))
    return Panel(temperatures, title=tr('TEMPERATURAS', 'TEMPERATURES'), border_style=temperature_color,
                 box=box.ROUNDED, style=f'on {temperature_bg}')


def advance_panel(values, shown, height, bg):
    adv = values.advance_degrees if shown else None
    advance_text = Text(f'{adv:+5.1f}°' if adv is not None else '—',
                        style=f'bold {CYAN}', justify='center')
    advance_bar = bar(abs(adv), 40, 24 if height > 36 else 15, color=CYAN) if adv is not None else Text('─'*24, style=MUTED)
    if adv is None:
        direction = tr('Sin lectura actual', 'No current reading')
    elif adv > 0:
        direction = tr('antes del PMS', 'before TDC')
    elif adv < 0:
        direction = tr('después del PMS', 'after TDC')
    else:
        direction = tr('en el PMS', 'at TDC')
    content = (Group(Align.center(advance_text), Align.center(advance_bar),
                     Align.center(Text(direction, style=MUTED)))
               if height > 36 else advance_text + ' ' + advance_bar)
    return Panel(Align.center(content, vertical='middle'),
                 title=Text(tr('AVANCE DE ENCENDIDO', 'IGNITION ADVANCE'), style=f'bold {CYAN}'), border_style=CYAN,
                 box=box.ROUNDED, style=f'on {bg}', padding=(0,1))


def knock_panel(model, values, shown, flashing, now, width, height, bg):
    alert_color = RED if values.high_retard else ORANGE
    table = Table.grid(expand=True, padding=(0,2))
    table.add_column(ratio=1)
    indices = Table.grid(expand=True, padding=(0,2))
    for _ in range(4):
        indices.add_column(ratio=1)
    row=[]
    for i in range(4):
        n=values.retard_degrees[i] if i < len(values.retard_degrees) else None
        channel = ''
        if n is not None:
            separator = '\n' if width < 100 else ': '
            channel = f'\nC{i+1}{separator}{n:.2f}°'
        row.append(Text(channel if shown and n is not None else tr(f'CANAL {i+1}   —', f'CHANNEL {i+1}   —'),
                        style=f'italic bold {MAGENTA}' if n and shown else MUTED))
    indices.add_row(*row)
    if model.count > 0:
        table.add_column(width=max(12,len(str(model.count))+4), justify='right')
        counter = Text(f'{model.count:04d}', style=f'bold {alert_color}', justify='center')
        counter_box = Panel(counter, border_style=f'bold {alert_color}',
                            box=box.HEAVY, padding=(0,1))
        table.add_row(indices, counter_box)
    else:
        table.add_row(indices)
    correction = values.retard
    retard_line = Text(('' if model.count > 0 else '\n') + tr('Retardo de encendido: ', 'Ignition retard: '), style=MUTED)
    retard_line.append(f'{correction:.2f}°' if shown and correction is not None else '—',
                       style=f'bold {MAGENTA}')
    body = [table,
            Align.center(retard_line),
            '',
            spark(model.history['retard'],max(3,max(model.history['retard'],default=0)),
                  max(20,width*2//3-6),height=max(6,height-33),color=MAGENTA,full=True)]
    if model.events:
        at,message=model.events[0]
        body.append(Text(tr(f'\nÚltimo aviso hace {max(0,now-at):.1f} s · {message}', f'\nLast alert {max(0,now-at):.1f} s ago · {message}'),style=MUTED))
    return Panel(Group(*body), title=Text(tr(' CONTROL DE PICADO ', ' KNOCK CONTROL '), style=f'bold {MAGENTA}'),
                 box=box.HEAVY if flashing else box.ROUNDED, border_style=alert_color if flashing else MAGENTA,
                 style=f'on {bg}', padding=(0,2))


def footer_panel(model, args, sample, values, shown, stale, sim4le, bg):
    # Full sample-to-sample cycle includes adapter waits and auxiliary reads.
    # The first sample only has its own acquisition duration available.
    cycle_ms = (sample.interval_ms if sample.interval_ms is not None else sample.duration_ms) if sample else None
    perf = tr(f'{cycle_ms:.0f} ms/ciclo', f'{cycle_ms:.0f} ms/cycle') if cycle_ms is not None else tr('— ms/ciclo', '— ms/cycle')
    footer = Text(perf + '  ·  ', style=MUTED, no_wrap=True, overflow='ellipsis')
    footer.append('E', style=f'bold {GREEN}')
    footer.append(tr(': averías  ·  ', ': faults  ·  '))
    footer.append('C', style=f'bold {GREEN}')
    footer.append(tr(': correcciones  ·  ', ': corrections  ·  '))
    footer.append('Ctrl+C', style=f'bold {GREEN}')
    footer.append(tr(' salir', ' exit'))
    mode_label = (tr('DEMO · SIN COCHE', 'DEMO · NO CAR') + ' · ' + args.demo_ecu) if args.demo else mode_text(model.mode) + (' · '+profile_text(model.adapter_profile) if model.adapter_profile else '')
    footer.append('\n')
    if not args.demo and not shown:
        version = tr('Versión ', 'Build ') + BUILD_DATE if BUILD_DATE else tr('Versión de desarrollo', 'Development build')
        footer.append(version+' · ', style=f'bold {CYAN}')
        footer.append(model.status, style=AMBER)
    else:
        voltage = (values.ecu_voltage_v if sim4le else sample.adapter_voltage_v if sample.adapter_voltage_status == 'ok' else None) if shown else None
        voltage_text = f'{voltage:.1f} V' if voltage is not None else '— V'
        footer.append(('ECU ' if sim4le else 'OBD ')+voltage_text+' · ', style=f'bold {CYAN}')
        if not args.demo:
            software_label = model.ecu_software or tr('no identificada', 'unidentified')
            footer.append('SW '+software_label+' · ', style=f'bold {CYAN}')
        footer.append(mode_label+' · '+model.status, style=AMBER if stale or args.demo else GREEN)
    return Panel(footer, border_style='#334d6d', box=box.ROUNDED, style=f'on {bg}')


def render(model, args, width=110, height=44, now=None):
    now = time.monotonic() if now is None else now
    with model.lock:
        s = model.sample
        age = now-s.at if s else math.inf
        stale = model.failed or age > 2
        flashing = now < model.alert_until
        flash = flashing and not args.no_flash and int(now*2)%2 == 0
        values = s.values(args.tick_us) if s else Measurements()
        sim4le = s is not None and s.ecu_family == 'SIM4LE'
        bg = ('#811c31' if values.high_retard else '#7d4315') if flash else BG
        layout = Layout()
        # Keep the menu shortcuts visible at the supported minimum height.
        layout.split_column(Layout(name='metrics', size=13),
                            Layout(name='lower', ratio=1, minimum_size=13),
                            Layout(name='foot', size=4))
        layout['lower'].split_row(Layout(name='knock', ratio=2), Layout(name='extras', ratio=1))
        if width < MIN_WIDTH or height < MIN_HEIGHT:
            return Panel(Text(tr(f'Amplía la terminal a {MIN_WIDTH} columnas × {MIN_HEIGHT} filas como mínimo.\n', f'Resize the terminal to at least {MIN_WIDTH} columns × {MIN_HEIGHT} rows.\n')+model.status, style=CYAN), style=f'on {bg}')
        shown = s is not None and not stale
        trace_width = width//3-2
        layout['metrics'].split_row(Layout(name='rpm'),Layout(name='load'),Layout(name='inj'))
        layout['rpm'].update(rpm_panel(model, values, shown, trace_width, bg))
        layout['load'].update(load_panel(model, values, shown, trace_width, bg))
        layout['inj'].update(injection_panel(model, values, shown, sim4le, trace_width, bg))
        layout['knock'].update(knock_panel(model, values, shown, flashing, now, width, height, bg))
        layout['extras'].split_column(Layout(name='mixture',size=6), Layout(name='temps',size=4), Layout(name='advance',minimum_size=3))
        layout['mixture'].update(mixture_panel(values, shown, sim4le, width, bg))
        layout['temps'].update(temperatures_panel(values, shown, now, bg, no_flash=args.no_flash))
        layout['advance'].update(advance_panel(values, shown, height, bg))
        layout['foot'].update(footer_panel(model, args, s, values, shown, stale, sim4le, bg))
        return layout


@localized_arguments
def parse_args(argv=None):
    p=argparse.ArgumentParser(description=tr(
        'Panel MercedesOBD. Idioma automático: español o inglés.\n'
        'Demo: mercedes_dashboard.py --demo [me21|sim4le]\n'
        'Coche: mercedes_dashboard.py COM3 (o autodetección sin indicar puerto).\n\n'
        'El contador muestra aumentos de corrección observados, no detonaciones validadas.\n'
        'El tiempo y duty de inyección son estimados. La sonda estrecha\n'
        'indica voltaje, no AFR. Los registros conservan unidades y campos estables.',
        'MercedesOBD dashboard. Automatic language: Spanish or English.\n'
        'Demo: mercedes_dashboard.py --demo [me21|sim4le]\n'
        'Car: mercedes_dashboard.py COM3 (or omit the port for auto-detection).\n\n'
        'The counter shows observed correction increases, not validated knock events.\n'
        'Injection duration/duty are estimates. The narrowband sensor\n'
        'shows voltage, not AFR. Logs keep stable units and field names.'),
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('port', nargs='?', help=tr('Opcional: autodetección USB/Bluetooth; o /dev/ttyUSB0, /dev/rfcomm0, COM5, socket://IP:PUERTO', 'Optional: USB/Bluetooth auto-detection; or /dev/ttyUSB0, /dev/rfcomm0, COM5, socket://IP:PORT'))
    p.add_argument('--demo', nargs='?', const='me21', choices=('me21', 'sim4le'),
                   help=tr('Simular ME2.1 (por defecto) o SIM4LE, sin conexión',
                           'Simulate ME2.1 (default) or SIM4LE, without a connection'))
    p.add_argument('--baud', type=int, default=115200, help=tr('Velocidad del puerto serie', 'Serial port baud rate'))
    p.add_argument('--seconds', type=float, default=0, help=tr('Duración; 0 hasta Ctrl+C', 'Duration; 0 until Ctrl+C'))
    p.add_argument('--adaptive', choices=['0','1','2'], default='0',
                   help=tr('Ajuste ELM: 0 fijo (por defecto, más estable); 1/2 adaptativo', 'ELM timing: 0 fixed (default, more stable); 1/2 adaptive'))
    p.add_argument('--individual', action='store_true', help=tr('Usar 22 en vez de intentar la agrupación', 'Use service 22 instead of attempting grouped reads'))
    p.add_argument('--no-adapter-tuning', action='store_true',
                   help=tr('Desactivar la optimización automática de tiempos para ELM y OBDLink/STN', 'Disable automatic timing optimization for ELM and OBDLink/STN'))
    # Keep the former opt-in flag as a compatible alias; tuning is now automatic.
    p.add_argument('--elm-timing-probe', action='store_true', default=True,
                   help=argparse.SUPPRESS)
    p.add_argument('--conservative', action='store_true', help=tr('Sin sufijo de una respuesta ni repetición por CR', 'Disable single-response suffix and repeat-by-CR'))
    p.add_argument('--tick-us', type=float, default=8/3, help=tr('Escala no verificada de F746; provisional 2.6666667 us/raw', 'Unverified F746 scale; provisional 2.6666667 us/raw'))
    # Accept legacy launch arguments; supply voltage is no longer acquired.
    p.add_argument('--voltage-scale', type=float, default=VOLTAGE_V_PER_RAW_EST,
                   help=argparse.SUPPRESS)
    p.add_argument('--no-flash', action='store_true', help=tr('Mantener aviso sin parpadeo de fondo', 'Keep alerts without flashing the background'))
    p.add_argument('--log-dir', type=Path, default=Path('logs'), help=tr('Carpeta de registros', 'Log directory'))
    p.add_argument('--no-log', action='store_true', help=tr('Desactivar registros', 'Disable logging'))
    a=p.parse_args(argv)
    a.demo_ecu = 'SIM4LE' if a.demo == 'sim4le' else 'ME2.1'
    a.demo = a.demo is not None
    if a.baud <= 0 or not math.isfinite(a.seconds) or a.seconds < 0 or not math.isfinite(a.tick_us) or a.tick_us <= 0:
        p.error(tr('baud y tick-us positivos; seconds >= 0', 'baud and tick-us must be positive; seconds >= 0'))
    if not math.isfinite(a.voltage_scale) or a.voltage_scale <= 0:
        p.error(tr('voltage-scale debe ser finito y positivo', 'voltage-scale must be finite and positive'))
    a.injector_calibration = InjectorCalibration()
    return a


def main(argv=None):
    args=parse_args(argv)
    console=Console()
    stop=threading.Event()
    sound = KnockSound()
    model=Model(sound=sound)
    try:
        journal=Journal(args.log_dir, not args.no_log and not args.demo)
    except OSError as exc:
        sound.close()
        console.print(Text(tr('No se puede crear el registro: ', 'Cannot create log: ')+str(exc),style='red'))
        return 1
    journal.write('session', demo=args.demo, port=args.port, baud=args.baud,
                  diagnostic_ids=[f'11{i:02X}' for i in IDS],
                  decoder_revision='12_ids_bypass_118a_ecu_maf_load_1107_fixed_ltft_v7',
                  group_read_policy='fixed 12 identifiers; one grouped request per acquisition',
                  ecu_voltage_acquired=False,
                  adapter_voltage_source='ATRV',
                  adapter_voltage_interval_ms=int(ADAPTER_VOLTAGE_INTERVAL_S*1000),
                  bypass_source='grouped_118A_command',
                  bypass_conversion_basis='normalized command raw*100/255; not measured position or pressure',
                  maf_ecu_source='grouped_1107_processed', maf_ecu_scale_g_s_per_raw=1.1108,
                  maf_ecu_conversion_basis='quantized processed airflow after load selection/filtering/limiting; capped at raw 255',
                  ecu_identification_policy='ROM software reference; once at connection',
                  supported_ecu_software=[p.software for p in ECU_PROFILES],
                  voltage_scale_V_per_raw_assumed=None, voltage_conversion_verified=False,
                  tick_us_assumed=args.tick_us, correction_deg_per_raw_nominal=0.75,
                  injection_tick_conversion_verified=False,
                  injection_duty_basis='F746 common request; one pulse per 720 degrees assumed; not measured output duty',
                  injector_deadtime_source=args.injector_calibration.source,
                  injector_calibration_sha256=args.injector_calibration.sha256,
                  injector_deadtime_curve=list(args.injector_calibration.nodes),
                  injector_deadtime_is_direct_ram_read=False,
                  injector_minimum_ticks=args.injector_calibration.minimum_ticks,
                  adaptive=args.adaptive, response_timeout_ms=512, request_gap_ms=60,
                  transport_revision='stn_p4_validation_p3_and_elm_host_gap_v6',
                  adapter_tuning=not args.no_adapter_tuning and not args.conservative,
                  elm_timing_probe=args.elm_timing_probe and not args.no_adapter_tuning and not args.conservative,
                  exchange_timing_basis='host_receive_batches_not_kline',
                  detector='observed_correction_increase_NOT_ECU_knock_counter')
    faults = FaultMenu(args.demo)
    corrections = CorrectionsMenu(args.demo, args.tick_us)
    thread=threading.Thread(target=worker,args=(args,model,stop,journal,faults,corrections),daemon=True)
    thread.start()
    started=time.monotonic()
    if console.width < MIN_WIDTH or console.height < MIN_HEIGHT:
        sys.__stdout__.write(f"\033[8;{MIN_HEIGHT};{MIN_WIDTH}t")
        sys.__stdout__.flush()
    try:
        with keyboard_reader() as read_key, Live(console=console,screen=True,auto_refresh=False,vertical_overflow='crop') as live:
            while not args.seconds or time.monotonic()-started < args.seconds:
                key = read_key()
                if corrections.open:
                    corrections.key(key)
                elif not faults.open and key.lower() == 'c':
                    corrections.show()
                else:
                    faults.key(key)
                dashboard = render(model,args,console.width,console.height)
                menu = corrections if corrections.open else faults if faults.open else None
                live.update(DashboardDialog(dashboard, menu) if menu else dashboard, refresh=True)
                if model.fatal:
                    stop.wait(1)
                    break
                stop.wait(0.05)  # UI only; acquisition runs independently without sleeps
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        sound.close()
        thread.join(timeout=3)
    console.print(Text(tr('Sesión finalizada · ', 'Session ended · ')+model.status,style='red' if model.fatal else 'cyan'))
    if journal.path:
        console.print(Text(tr('Registro: ', 'Log: ')+str(journal.path.resolve())))
        console.print(Text('CSV: '+str(journal.csv_path.resolve())))
    return 1 if model.fatal else 0


if __name__=='__main__':
    raise SystemExit(main())
