"""ELM327/OBDLink serial adapter: port discovery, transport timing and ME2.1 services.

Only the acquisition thread uses an ELM instance. Me21Reader drives the ME2.1
group, identification and diagnostics through it; Sim4leReader reuses its
command transport and request pacing.
"""
from __future__ import annotations
from dataclasses import dataclass
import math
import os
from pathlib import Path
import re
import statistics
import time

if __package__:
    from .ecu_reader import DiagnosticError, NegativeResponse, LinkTimeout, fault_code
    from .dashboard_sample import Sample
    from .fuel_corrections import FuelCorrections, MapSelection
    from .dashboard_i18n import tr, profile_text
else:
    from ecu_reader import DiagnosticError, NegativeResponse, LinkTimeout, fault_code
    from dashboard_sample import Sample
    from fuel_corrections import FuelCorrections, MapSelection
    from dashboard_i18n import tr, profile_text

# ROM pointer table 0xDE48, service 22 at 0x3ABC0 and group at 0x3AF14.
# 1107 -> F74C/F74D: processed ECU airflow first, internal load second.
# 1123 -> active LTFT; supply voltage (1110) is not polled.
# 118A -> final bypass command and its auxiliary limit; not measured position.
IDS = (0x04, 0x0D, 0x2B, 0x2D, 0x1B, 0x23, 0x01, 0x8A, 0x0B, 0x0A, 0x1F, 0x07)
# The fixed layout is configured once, before the first grouped read.
ADAPTER_VOLTAGE_INTERVAL_S = 5.0
ADAPTER_VOLTAGE_TIMEOUT_S = 1.0


@dataclass(frozen=True)
class ECUProfile:
    software: str
    software_address: int  # Thirteen ASCII characters, in directly mapped ROM.
    ltft_low_address: int = 0x900C
    ltft_high_address: int = 0x9014
    additive_address: int = 0x9020
    map_bank_address: int = 0x9874
    fuel_cold_threshold_address: int | None = None


# Matched to code and ROM in the ten supplied original binaries, not to values
# that merely look like trims. The software reference may survive calibration edits.
# Service 23: 404 at 3AC30; 643 at 3ACE2. No additional identity is required.
ECU_PROFILES = (
    ECUProfile('114.235034.34', 0xE2AC, map_bank_address=0x9870),
    ECUProfile('114.235153.52', 0xE492),
    ECUProfile('114.235035.52', 0xE492),
    ECUProfile('114.235355.56', 0xE492),
    ECUProfile('114.235404.04', 0xE496),
    ECUProfile('114.235516.16', 0xE49E, map_bank_address=0x9870, fuel_cold_threshold_address=0x4744),
    ECUProfile('114.235819.20', 0xE49E, map_bank_address=0x9870, fuel_cold_threshold_address=0x4748),
    ECUProfile('114.236338.39', 0xE4C6, map_bank_address=0x9864, fuel_cold_threshold_address=0x472C),
    ECUProfile('114.236438.40', 0xE4C6, map_bank_address=0x9864, fuel_cold_threshold_address=0x472C),
    ECUProfile('114.236643.43', 0xD4DC, 0x920C, 0x9214, 0x9220, map_bank_address=0x9A64, fuel_cold_threshold_address=0x4732),
)
ECU_PROFILES_BY_SOFTWARE = {p.software: p for p in ECU_PROFILES}


def hex_frames(reply: str) -> list[bytes]:
    frames = []
    for line in reply.replace('>', '').replace('\r', '\n').splitlines():
        compact = re.sub(r'\s+', '', line).upper()
        if compact and len(compact) % 2 == 0 and re.fullmatch('[0-9A-F]+', compact):
            frames.append(bytes.fromhex(compact))
    return frames


def positive(reply: str, service: int, prefix: bytes, length: int) -> bytes:
    frames = hex_frames(reply)
    found = [f for f in frames if f.startswith(prefix)]
    if len(found) == 1 and len(found[0]) == length:
        return found[0]
    if len(found) > 1:
        raise DiagnosticError(tr('Respuestas múltiples; no se elige una arbitrariamente', 'Multiple responses; cannot choose one arbitrarily'))
    negative = [f for f in frames if len(f) == 3 and f[:2] == bytes([0x7f, service])]
    if negative:
        raise NegativeResponse(service, negative[0][2])
    raise DiagnosticError(tr('Respuesta inválida o incompleta: ', 'Invalid or incomplete response: ') + repr(reply[:160]))


def decode_faults(reply):
    """SW404 03B37C..03B448: A1 returns 58-byte E1 records, then E1 FF FF count."""
    faults, complete = [], False
    for line in reply.replace('>', ' ').replace('\r', '\n').splitlines():
        text = re.sub(r'\s+', '', line).upper()
        if not text:
            continue
        if not re.fullmatch(r'(?:[0-9A-F]{2})+', text):
            raise DiagnosticError(tr('Respuesta de averías inválida: ', 'Invalid fault response: ') + text)
        f = bytes.fromhex(text)
        if len(f) == 3 and f[:2] == b'\x7f\xa1':
            raise NegativeResponse(0xa1, f[2])
        if complete or f[0] != 0xe1:
            raise DiagnosticError(tr('Secuencia de averías inválida', 'Invalid fault sequence'))
        if len(f) == 4 and f[1:3] == b'\xff\xff':
            if f[3] != len(faults):
                raise DiagnosticError(tr('Lectura de averías incompleta', 'Incomplete fault read'))
            complete = True
        else:
            if len(f) != 58 or len(faults) >= 255:
                raise DiagnosticError(tr('Registro de avería incompleto', 'Incomplete fault record'))
            faults.append(dict(code=fault_code(f[1], f[2]), status=f[3], raw=text))
    if not complete:
        raise DiagnosticError(tr('Falta el final de la lista de averías', 'Missing end of fault list'))
    return faults


def definition(slot: int, ident: int, clear: bool = False) -> str:
    if not 1 <= slot <= 12 or not 1 <= ident <= 255:
        raise ValueError(tr('Slot o identificador inválido', 'Invalid slot or identifier'))
    # 809E=01, 809F=D2 (define) / D0 (clear), 80A0=slot,
    # 80A1=11, 80A2=nonzero id (also required on the clear path).
    return f'2C01{0xD0 if clear else 0xD2:02X}{slot:02X}11{ident:02X}'


def from_pairs(pairs: list[bytes]) -> Sample:
    if len(pairs) != len(IDS) or any(len(p) != 2 for p in pairs):
        raise DiagnosticError(tr('Número de señales incorrecto', 'Incorrect signal count'))
    signals = dict(zip(IDS, pairs))
    return Sample(int.from_bytes(signals[0x04], 'little'),
                  int.from_bytes(signals[0x0D], 'little'), signals[0x07][1],
                  tuple(signals[0x2B] + signals[0x2D]),
                  trims=tuple(int.from_bytes(signals[i], 'little') for i in (0x1B, 0x23)),
                  temperatures=tuple(signals[0x01]), pairs_raw=b''.join(pairs).hex(),
                  bypass_raw=signals[0x8A][0], bypass_limit_raw=signals[0x8A][1],
                  advance_raw=signals[0x0B][0],
                  throttle_raw=signals[0x0A][0], oxygen_raw=int.from_bytes(signals[0x1F], 'little'),
                  diagnostic_ids=IDS, maf_ecu_raw=signals[0x07][0])


def adapter_voltage_reading(reply: str) -> tuple[float | None, str]:
    """Parse ATRV independently of the ECU's F734 voltage byte."""
    lines = [line.strip() for line in reply.replace('>', '').splitlines() if line.strip()]
    lines = [line for line in lines if re.sub(r'\s+', '', line).upper() != 'ATRV']
    if lines == ['?']:
        return None, 'unsupported'
    if len(lines) == 1:
        match = re.fullmatch(r'([0-9]+(?:\.[0-9]+)?)\s*V', lines[0], re.IGNORECASE)
        if match:
            value = float(match[1])
            if math.isfinite(value) and 0 <= value <= 30:
                return value, 'ok'
    return None, 'invalid_response'


def grouped(reply: str) -> Sample:
    frame = positive(reply, 0x2A, b'\x6a\x01', 2 + 2 * len(IDS))
    return from_pairs([frame[i:i+2] for i in range(2, len(frame), 2)])


def timing_gain_worthwhile(candidate_ms, reference_ms):
    """A shorter timing must save both >=8 ms and >=3% against its 60 ms reference."""
    return reference_ms-candidate_ms >= 8.0 and candidate_ms <= reference_ms*0.97


class ELM:
    def __init__(self, port, baud, journal, stop, fast=True, repeat=False):
        try:
            import serial
        except ImportError as exc:
            raise DiagnosticError(tr('Instala pyserial: python3 -m pip install pyserial', 'Install pyserial: python3 -m pip install pyserial')) from exc
        self.serial = serial.serial_for_url(port, baudrate=baud, timeout=0.02, write_timeout=2)
        self.port, self.baud = port, baud
        self.port_metadata = None
        self.adapter_identity = None
        self.journal, self.stop = journal, stop
        self.fast, self.repeat = fast, repeat
        self.adaptive = '0'
        self.is_stn = False
        self.adapter_profile = 'ELM compatible'
        self.adapter_p3 = False
        self.adapter_p3_ms = None
        self.p4_fast = False
        self.host_gap_tuned = False
        self.host_gap_probing = False
        self.elm_timing_probe_disabled = False
        self.elm_timing_probe_completed = False
        self.timing_fallbacks = 0
        self.response_timeout = '80'  # 128 * 4 ms = 512 ms; suffix 1 returns early.
        self.request_gap = 0.060
        self.last_bus_reply = None
        self.last_command = None
        self.ecu_profile = None
        self.ecu_software = None
        self.ecu_identification_status = 'pending'
        self.adapter_voltage_polling = False
        self.next_adapter_voltage_at = None
        self.adapter_voltage_v = None
        self.adapter_voltage_at = None
        self.adapter_voltage_status = 'pending'
        self.serial.reset_input_buffer()

    def command(self, command: str, timeout=6, allow_repeat=False):
        """Exchange timing observes host receive batches, not physical K-line bytes.

        seconds starts at the write; total_seconds also includes the host gap.
        last_payload_byte_ms marks the batch containing the last non-whitespace
        byte before '>', which may be adapter text rather than ECU data. A zero
        prompt_tail_ms means those bytes arrived in the same read batch.
        """
        if self.stop.is_set():
            raise InterruptedError
        total_start = time.monotonic()
        host_gap_wait = 0.0
        is_bus_request = not command.upper().startswith(('AT', 'ST'))
        if is_bus_request and self.last_bus_reply is not None:
            remaining = self.request_gap - (time.monotonic() - self.last_bus_reply)
            if remaining > 0:
                wait_start = time.monotonic()
                interrupted = self.stop.wait(remaining)
                host_gap_wait = time.monotonic() - wait_start
                if interrupted:
                    raise InterruptedError
        repeated = allow_repeat and self.repeat and command == self.last_command
        wire = '' if repeated else command
        start = time.monotonic()
        self.serial.write((wire + '\r').encode('ascii'))
        data = bytearray()
        first_byte_at = last_payload_byte_at = None

        def timing_fields(ended, prompt=False):
            return dict(host_gap_wait_ms=host_gap_wait*1000,
                        total_seconds=ended-total_start,
                        first_byte_ms=(first_byte_at-start)*1000 if first_byte_at is not None else None,
                        last_payload_byte_ms=(last_payload_byte_at-start)*1000 if last_payload_byte_at is not None else None,
                        prompt_tail_ms=(ended-last_payload_byte_at)*1000 if prompt and last_payload_byte_at is not None else None,
                        timing_basis='host_receive_batches_not_kline')

        while not self.stop.is_set() and time.monotonic() - start < timeout:
            chunk = self.serial.read(max(1, min(self.serial.in_waiting, 4096)))
            received_at = time.monotonic()
            if chunk:
                if first_byte_at is None:
                    first_byte_at = received_at
                if chunk.split(b'>', 1)[0].strip(b'\r\n\t '):
                    last_payload_byte_at = received_at
            data.extend(chunk)
            if b'>' in data:
                raw, trailing = bytes(data).split(b'>', 1)
                reply = raw.decode('ascii', errors='replace')
                self.journal.write('exchange', command=command, wire=wire, repeat=repeated,
                                   reply=reply, raw_hex=raw.hex(), prompt=True,
                                   seconds=received_at-start,
                                   **timing_fields(received_at, prompt=True))
                # Unexpected traffic after prompt must not silently become next response.
                if trailing.strip():
                    raise LinkTimeout(tr('Datos inesperados después del prompt; se detiene la sesión', 'Unexpected data after the prompt; stopping the session'))
                self.last_command = command
                if is_bus_request:
                    self.last_bus_reply = time.monotonic()
                return reply
            if len(data) > 65536:
                break
        ended = time.monotonic()
        self.journal.write('exchange', command=command, wire=wire,
                           raw_hex=bytes(data).hex(), prompt=False,
                           seconds=ended-start, **timing_fields(ended))
        self.last_command = None
        if self.stop.is_set():
            raise InterruptedError
        raise LinkTimeout(tr('ELM sin prompt >: ', 'ELM missing prompt >: ') + command)

    def at(self, command, optional=False):
        reply = self.command(command)
        okay = 'OK' in reply.upper().split()
        if not okay and not optional:
            raise DiagnosticError(command + tr(' rechazado: ', ' rejected: ') + repr(reply))
        return okay

    def enable_adapter_voltage_polling(self):
        # Resume after timing optimisation without repeating an unsupported
        # command or discarding the schedule set by the startup reading.
        self.adapter_voltage_polling = self.adapter_voltage_status != 'unsupported'

    def _poll_adapter_voltage(self):
        if not self.adapter_voltage_polling:
            return
        if self.next_adapter_voltage_at is not None and time.monotonic() < self.next_adapter_voltage_at:
            return
        self._read_adapter_voltage()

    def _read_adapter_voltage(self):
        started = time.monotonic()
        # Schedule from this attempt, never catch up with a burst of requests.
        self.next_adapter_voltage_at = started + ADAPTER_VOLTAGE_INTERVAL_S
        try:
            reply = self.command('ATRV', timeout=ADAPTER_VOLTAGE_TIMEOUT_S, allow_repeat=False)
        except LinkTimeout:
            self.adapter_voltage_status = 'timeout'
            self.journal.write('adapter_voltage', adapter_voltage_V=None, status='timeout',
                               elapsed_ms=(time.monotonic()-started)*1000)
            # Without a prompt the stream is unsynchronised; do not send a group.
            raise
        ended = time.monotonic()
        value, status = adapter_voltage_reading(reply)
        self.adapter_voltage_status = status
        if status == 'ok':
            self.adapter_voltage_v = value
            self.adapter_voltage_at = ended
        elif status == 'unsupported':
            self.adapter_voltage_polling = False
        # A complete but invalid reply preserves the last valid reading and its age.
        self.journal.write('adapter_voltage', adapter_voltage_V=value, status=status,
                           elapsed_ms=(ended-started)*1000)

    def query(self, payload, optimized=True, allow_repeat=True):
        # Pause the group-only P3 optimisation for auxiliary requests. A valid
        # RAM read is not a transport failure and must not discard the profile.
        if self.adapter_p3 and self.adapter_p3_ms < 60 and payload != '2A0101':
            previous_p3 = self.adapter_p3_ms
            fallbacks = self.timing_fallbacks
            self.at('STPTRQ 60')
            self.adapter_p3_ms = 60
            reply = self.query(payload, optimized, allow_repeat)
            if self.adapter_p3 and self.fast and self.timing_fallbacks == fallbacks:
                self.at(f'STPTRQ {previous_p3}')
                self.adapter_p3_ms = previous_p3
            return reply
        command = payload + ' 1' if self.fast and optimized else payload
        reply = self.command(command, allow_repeat=optimized and allow_repeat)
        if reply.strip() == '?' and command != payload:
            # An older clone may not accept the response-count suffix.
            self.fast = False
            if self.adapter_p3 or self.p4_fast or self.host_gap_tuned or self.host_gap_probing:
                self.restore_transport(tr('Sufijo de una respuesta rechazado', 'Single-response suffix rejected'))
            reply = self.command(payload)
        # Retry only read services, never replay group definitions or writes.
        if 'NO DATA' in reply.upper() and payload.startswith(('22', '2A')):
            self.journal.write('recovery', reason='NO DATA', payload=payload,
                               action='fixed timeout, explicit command, single-response retry',
                               fast=self.fast, adaptive=self.adaptive)
            self.restore_transport('NO DATA')
            self.repeat = False
            self.last_command = None
            # Do not return to a timing mode that just failed. Keep the suffix:
            # disabling it caused the 1.4 s successful retries seen in logs.
            if self.adaptive != '0':
                self.at('ATAT0')
                self.adaptive = '0'
            retry_command = payload + ' 1' if self.fast and optimized else payload
            reply = self.command(retry_command, allow_repeat=False)
            self.journal.write('recovery_complete', fast=self.fast,
                               adaptive=self.adaptive, repeat=self.repeat)
        return reply

    def read_faults(self):
        self.restore_transport('DTC')
        # All frames, no response-count suffix and no repeat-by-CR.
        faults = decode_faults(self.command('A1', timeout=30, allow_repeat=False))
        self.journal.write('dtc_read', codes=[f['code'] for f in faults], records=[f['raw'] for f in faults])
        return faults

    def clear_faults(self):
        self.restore_transport('DTC')
        rpm_frame = positive(self.query('221104', optimized=False, allow_repeat=False), 0x22, b'\x62\x11\x04', 5)
        if int.from_bytes(rpm_frame[3:], 'little') != 0:
            raise DiagnosticError(tr('Para borrar averías, apaga el motor y deja el contacto puesto',
                                     'To clear faults, stop the engine and leave the ignition on'))
        # SW404 03AB02: bare 14 -> 54, sent exactly once.
        positive(self.command('14', allow_repeat=False), 0x14, b'\x54', 1)
        self.journal.write('dtc_clear', acknowledged=True)

    def setup(self, notice, adaptive, *, initial_wait=6, retry=True):
        self.adaptive = adaptive if self.fast else '0'
        # Automatic discovery already verified these commands on this open port.
        if self.adapter_identity is None:
            self.at('ATE0')
            self.adapter_identity = self.command('ATI').strip()
        identity = self.adapter_identity
        notice(tr('Adaptador listo · ', 'Adapter ready · ') + identity)
        # Detect actual ST command support, not merely the serial port name.
        firmware = self.command('STI', timeout=2).strip()
        self.is_stn = bool(re.search(r'\bSTN\d+\b|OBDLINK', firmware, re.I))
        hardware = self.command('STDI', timeout=2).strip() if re.search(r'STN|OBDLINK', firmware, re.I) else None
        if self.port_metadata is None:
            self.port_metadata = adapter_port_metadata(self.port)
        self.journal.write('adapter_details', identity=identity, firmware=firmware, hardware=hardware,
                           port=self.port, baud=self.baud, **self.port_metadata,
                           group_ids=[f'11{x:02X}' for x in IDS],
                           decoder_revision='12_ids_bypass_118a_ecu_maf_load_1107_fixed_ltft_v7')
        self.at('ATPC')
        self.last_bus_reply = self.last_command = None
        # Let a previous ECU session expire before starting another slow init.
        # ATRV is local to the adapter: use the last second of this idle window
        # for the first voltage reading without extending the six-second wait.
        idle_deadline = time.monotonic() + initial_wait
        if initial_wait:
            notice(tr(f'Cerrando sesión anterior · {initial_wait:g} s',
                      f'Closing previous session · {initial_wait:g} s'))
            if self.stop.wait(max(0, initial_wait - 1)):
                raise InterruptedError
        self._read_adapter_voltage()
        idle_remaining = idle_deadline - time.monotonic()
        if idle_remaining > 0 and self.stop.wait(idle_remaining):
            raise InterruptedError
        for cmd in ('ATD', 'ATE0', 'ATL0', 'ATS0', 'ATH0', 'ATM0', 'ATSP4',
                    'ATIIA01', 'ATSH8101F1', 'ATKW0', 'ATSW00',
                    'ATAT'+self.adaptive, 'ATST'+self.response_timeout):
            self.at(cmd)
        # Group packets exceed the 7-byte limit of some ELM implementations.
        self.at('ATAL', optional=True)
        # Keep one more idle retry for init/read failures with the prompt intact.
        for attempt in range(2 if retry else 1):
            if attempt:
                self.at('ATPC')
                self.last_bus_reply = None
                self.last_command = None
                notice(tr('Reintentando · cerrando sesión anterior · 6 s',
                          'Retrying · closing previous session · 6 s'))
                if self.stop.wait(6):
                    raise InterruptedError
            notice(tr('Inicializando diagnosis Mercedes · dirección 01', 'Starting Mercedes diagnostics · address 01'))
            try:
                init = self.command('ATSI', timeout=20)
                if any(s in init.upper() for s in ('ERROR', 'UNABLE', 'BUS BUSY')):
                    raise DiagnosticError(tr('Inicialización fallida: ', 'Initialization failed: ') + init.strip())
                kw = self.command('ATKW').strip()
                self._read_single_frame('221104',
                    lambda reply: positive(reply, 0x22, b'\x62\x11\x04', 5))
            except (LinkTimeout, NegativeResponse):
                # A missing prompt loses framing; a negative ECU reply already
                # confirms communication. Neither calls for repeating slow init.
                raise
            except DiagnosticError as exc:
                if attempt or not retry:
                    raise
                self.journal.write('connection_retry', reason=str(exc), wait_ms=6000)
            else:
                self.journal.write('ecu_link_verified', keywords=kw, attempts=attempt+1,
                                   startup_wait_ms=int(initial_wait*1000)+attempt*6000)
                notice(tr('Sesión lista · palabras clave ', 'Session ready · keywords ') + kw)
                return

    def restore_transport(self, reason):
        """Rollback once; never repeatedly retest a timing that failed this session."""
        elm_gap_active = self.host_gap_tuned or self.host_gap_probing
        if not (self.adapter_p3 or self.p4_fast or elm_gap_active):
            return False
        # These are volatile adapter settings, not ECU calibration writes.
        if self.adapter_p3 and self.adapter_p3_ms < 60:
            self.at('STPTRQ 60')
            self.adapter_p3_ms = 60
        if self.p4_fast:
            self.at('STIP4 5')
            self.p4_fast = False
        self.request_gap = 0.060
        self.adapter_p3 = False
        self.host_gap_tuned = False
        self.host_gap_probing = False
        if elm_gap_active:
            self.elm_timing_probe_disabled = True
        self.repeat = False
        self.timing_fallbacks += 1
        self.adapter_profile = 'STN compatible' if self.is_stn else 'ELM compatible'
        self.journal.write('transport_fallback', reason=reason,
                           host_gap_ms=60, p4_ms=5 if self.is_stn else None,
                           p3_ms=self.adapter_p3_ms,
                           elm_timing_probe_disabled=self.elm_timing_probe_disabled)
        return True

    def optimize_transport(self, mode, notice, publish):
        """Validate STN P4 support, then measure P3 on grouped reads.

        Reference: https://www.obdlink.com/frpm, STPTRQ and STIP4.
        P4=0 needs three valid replies, not a timing comparison dominated by
        host/Bluetooth jitter. P3 keeps its measured acceptance criteria.
        Both settings retain runtime rollback; no firmware or ECU whitelist.
        """
        if not self.is_stn or not self.fast or self.timing_fallbacks:
            return
        self.adapter_profile = 'STN compatible'
        # Configure after ATD/ATSP/ATSI, which can reset protocol settings.
        if self.at('STPTRQ 60', optional=True):
            self.adapter_p3 = True
            self.adapter_p3_ms = 60
            self.request_gap = 0.0
            self.adapter_profile = 'STN P3 adaptador'
        self.journal.write('transport_profile', profile=self.adapter_profile,
                           host_gap_ms=self.request_gap*1000, p3_ms=self.adapter_p3_ms,
                           response_timeout_hex=self.response_timeout)
        # Avoid dozens of individual requests just to benchmark startup.
        if mode != 'grouped':
            return
        notice(tr('OBDLink/STN · comprobando tiempos de lectura', 'OBDLink/STN · checking read timings'))
        try:
            if self.at('STIP4 0', optional=True):
                self.p4_fast = True
                for _ in range(3):
                    publish(self.acquire(mode))
                    if self.timing_fallbacks or not self.fast:
                        self.restore_transport(tr('Atajo de respuesta rechazado durante prueba', 'Response shortcut rejected during trial'))
                        return
                self.adapter_profile = 'STN rápido P4=0'
                self.journal.write('stn_p4_validation', valid_samples=3, p4_ms=0,
                                   profile=self.adapter_profile)
            self._optimize_stn_request_gap(mode, publish)
        except LinkTimeout:
            # No prompt: do not send more commands into an unsynchronised stream.
            raise
        except DiagnosticError as exc:
            self.restore_transport(str(exc))
            self.journal.write('transport_tuning_error', error=str(exc))
        notice(profile_text(self.adapter_profile) + tr(' · lectura preparada', ' · ready to read'))

    def _optimize_stn_request_gap(self, mode, publish):
        """Keep P3=25 only if it beats both 60 ms controls by >=3% and >=8 ms.

        STPTRQ measures from the actual ECU response, unlike the host wait.
        Hold P4 fixed and discard the first cycle after each local command.
        SW404 03B714/000CA8 reports P3min=0x2C*0.5=22 ms in its timing
        limits; 25 ms is a trial candidate, not a guarantee for every ECU.
        Never change ECU timing parameters or retry a failed profile.
        """
        if not self.adapter_p3 or not self.fast or mode != 'grouped' or self.timing_fallbacks:
            return
        results = dict(baseline_ms=[], trial_ms=[], control_ms=[])
        outcome = dict(accepted=False, failed=False, reason=None)
        fallback_count = self.timing_fallbacks

        def collect(count, values):
            self._collect_trial_durations(mode, publish, count, values, fallback_count)

        try:
            collect(3, results['baseline_ms'])
            if not self.at('STPTRQ 25', optional=True):
                outcome['reason'] = 'STPTRQ 25 unsupported'
                return
            self.adapter_p3_ms = 25
            collect(6, results['trial_ms'])
            self.at('STPTRQ 60')
            self.adapter_p3_ms = 60
            collect(3, results['control_ms'])
            baseline = statistics.median(results['baseline_ms'])
            control = statistics.median(results['control_ms'])
            trial = statistics.median(results['trial_ms'])
            reference = min(baseline, control)
            accepted = timing_gain_worthwhile(trial, reference)
            if accepted:
                self.at('STPTRQ 25')
                self.adapter_p3_ms = 25
                self.adapter_profile = 'STN P3=25 ms' + (' · P4=0' if self.p4_fast else '')
            outcome.update(accepted=accepted, baseline_median_ms=baseline,
                           control_median_ms=control, trial_median_ms=trial,
                           gain_ms=reference-trial, gain_pct=(reference-trial)/reference*100)
        except (DiagnosticError, InterruptedError) as exc:
            # The caller restores timings only while the prompt is intact.
            outcome.update(failed=True, reason=str(exc))
            raise
        finally:
            self.journal.write('stn_p3_benchmark', **results, **outcome,
                               selected_p3_ms=self.adapter_p3_ms,
                               p4_ms=0 if self.p4_fast else 5,
                               profile=self.adapter_profile,
                               timing_basis='host_acquisition_not_kline')

    def optimize_elm_transport(self, mode, notice, publish):
        """Automatic timing trial using the normal fixed-group acquisition.

        Change only the host wait setting, never adapter persistent parameters.

        Each phase discards its first cycle and measures steady-state acquisition
        including the host wait. Both initial and final 60 ms controls must show
        a >=3% and >=8 ms gain. A failed profile is never tested again this session.
        The short trial demonstrates observed replies, not physical P3 compliance.
        """
        if (self.is_stn or not self.fast or mode != 'grouped'
                or self.elm_timing_probe_disabled or self.elm_timing_probe_completed):
            return
        self.host_gap_probing = True
        self.host_gap_tuned = False
        fallback_count = self.timing_fallbacks
        results = dict(baseline_ms=[], trial_20_ms=[], trial_0_ms=[], control_ms=[])
        outcome = dict(selected_host_gap_ms=60, gain_ms=0.0, gain_pct=0.0,
                       failed=False, reason=None)
        notice(tr('ELM · comprobando espera del programa (60 / 20 / 0 ms)', 'ELM · testing host wait (60 / 20 / 0 ms)'))

        def collect(gap, count, values):
            self.request_gap = gap
            self._collect_trial_durations(mode, publish, count, values, fallback_count)

        try:
            collect(0.060, 6, results['baseline_ms'])
            collect(0.020, 6, results['trial_20_ms'])
            collect(0.000, 6, results['trial_0_ms'])
            collect(0.060, 3, results['control_ms'])
            baseline = statistics.median(results['baseline_ms'])
            control = statistics.median(results['control_ms'])
            reference = min(baseline, control)
            median_20 = statistics.median(results['trial_20_ms'])
            median_0 = statistics.median(results['trial_0_ms'])
            selected = 0.060
            selected_median = reference
            if timing_gain_worthwhile(median_20, reference):
                selected, selected_median = 0.020, median_20
            if timing_gain_worthwhile(median_0, reference) and (
                    selected == 0.060 or timing_gain_worthwhile(median_0, median_20)):
                selected, selected_median = 0.000, median_0
            self.request_gap = selected
            self.host_gap_tuned = selected < 0.060
            self.adapter_profile = (f'ELM host {selected*1000:.0f} ms'
                                    if self.host_gap_tuned else 'ELM compatible')
            outcome.update(baseline_median_ms=baseline, control_median_ms=control,
                           reference_median_ms=reference, trial_20_median_ms=median_20,
                           trial_0_median_ms=median_0, selected_host_gap_ms=selected*1000,
                           gain_ms=reference-selected_median,
                           gain_pct=(reference-selected_median)/reference*100)
        except LinkTimeout as exc:
            # Never send a recovery command into a stream without a prompt.
            outcome.update(failed=True, reason=str(exc))
            self.elm_timing_probe_disabled = True
            raise
        except InterruptedError:
            outcome.update(failed=True, reason=tr('Prueba interrumpida por el usuario', 'Trial interrupted by user'))
            raise
        except DiagnosticError as exc:
            self.restore_transport(str(exc))
            outcome.update(failed=True, reason=str(exc))
        finally:
            self.host_gap_probing = False
            self.elm_timing_probe_completed = True
            self.journal.write('elm_transport_benchmark', **results, **outcome,
                               profile=self.adapter_profile,
                               timing_basis='host_acquisition_including_wait_not_kline',
                               disabled=self.elm_timing_probe_disabled)
        notice(profile_text(self.adapter_profile) + tr(' · lectura preparada', ' · ready to read'))

    def _collect_trial_durations(self, mode, publish, count, values, fallback_count):
        """Publish count+1 acquisitions; keep each duration except the first.

        The first cycle follows a local adapter command and is discarded. Any
        transport fallback or lost response suffix cancels the timing trial.
        """
        for index in range(count+1):
            sample = self.acquire(mode)
            publish(sample)
            if (self.elm_timing_probe_disabled or self.timing_fallbacks != fallback_count
                    or not self.fast):
                raise DiagnosticError(tr('Prueba cancelada tras recuperar la comunicación', 'Trial cancelled after recovering communication'))
            if not math.isfinite(sample.duration_ms) or sample.duration_ms <= 0:
                raise DiagnosticError(tr('Duración de adquisición inválida durante la prueba', 'Invalid acquisition duration during trial'))
            if index:
                values.append(sample.duration_ms)

    def _read_single_frame(self, payload, decode):
        """Known single-frame reads may finish without the ELM's final timeout.

        Validate the entire positive frame. A clone returning a malformed reply
        gets one conservative read path; no retries after losing the prompt or
        receiving a negative ECU response. Never use this for writes or DTCs.
        """
        try:
            return decode(self.query(payload, allow_repeat=False))
        except (LinkTimeout, NegativeResponse):
            raise
        except DiagnosticError as exc:
            if not self.fast:
                raise
            self.restore_transport(str(exc))
            self.fast = self.repeat = False
            self.journal.write('single_response_disabled', payload=payload, reason=str(exc))
            return decode(self.query(payload, optimized=False, allow_repeat=False))

    def define_group(self):
        # Redefine every position, regardless of the previous diagnostic client.
        for slot in range(1, 13):
            clear = slot > len(IDS)
            ident = 0x04 if clear else IDS[slot-1]
            cmd = definition(slot, ident, clear)
            expected = bytes([0x6C, 0x01, 0xD0 if clear else 0xD2])
            positive(self.query(cmd, optimized=True, allow_repeat=False), 0x2C, expected, 3)
        # This configured group returns one frame; still verify all twelve pairs.
        start = time.monotonic()
        sample = self._read_single_frame('2A0101', grouped)
        return self._complete_sample(sample, start)

    def _complete_sample(self, sample, start):
        ended = time.monotonic()
        sample.at = ended
        sample.duration_ms = (ended-start)*1000
        sample.adapter_voltage_v = self.adapter_voltage_v
        sample.adapter_voltage_age_ms = (max(0.0, (ended-self.adapter_voltage_at)*1000)
                                        if self.adapter_voltage_at is not None else None)
        sample.adapter_voltage_status = self.adapter_voltage_status
        return sample

    def acquire(self, mode):
        start = time.monotonic()
        # ATRV is local: run it before the next ECU request so its duration can
        # consume the remaining bus gap. command() waits only for the remainder.
        self._poll_adapter_voltage()
        if mode == 'grouped':
            sample = grouped(self.query('2A0101'))
        else:
            pairs = []
            for ident in IDS:
                f = positive(self.query(f'2211{ident:02X}'), 0x22,
                             bytes([0x62, 0x11, ident]), 5)
                pairs.append(f[3:])
            sample = from_pairs(pairs)
        return self._complete_sample(sample, start)

    def _read_memory_word(self, address):
        # Custom service 23 returns one LE word from a logical 16-bit address.
        # No length byte. This helper is also used for known ROM identity cells.
        if not isinstance(address, int) or not 0 <= address <= 0xFFFE or address & 1:
            raise ValueError(tr('Dirección de palabra inválida', 'Invalid word address'))
        suffix = bytes([0, address >> 8, address & 255])
        reply = self.query('23' + suffix.hex().upper())
        frame = positive(reply, 0x23, b'\x63' + suffix, 6)
        return int.from_bytes(frame[4:6], 'little')

    def identify_ecu(self, notice):
        """Read-only startup detection; never infer a RAM layout from trim values.

        Probe only the six known ROM string starts. The full software reference
        and its ROM location must match a profile before enabling endpoint reads.
        RAM addresses come from that profile. A lost prompt remains
        fatal: it is unsafe to continue on a desynchronised serial stream.
        """
        self.ecu_profile = None
        self.ecu_software = None
        self.ecu_identification_status = 'unverified'
        notice(tr('Identificando software ECU · leyendo referencia en ROM', 'Identifying ECU software · reading ROM reference'))
        addresses = dict.fromkeys(p.software_address for p in ECU_PROFILES)
        cache = {}

        def word(address):
            if address not in cache:
                cache[address] = self._read_memory_word(address)
            return cache[address].to_bytes(2, 'little')

        reason = tr('No se encontró una referencia de software conocida', 'No known software reference found')
        for address in addresses:
            try:
                # Each reference is 13 ASCII bytes; seven two-byte reads.
                # Cache overlapping locations in the bounded ROM search.
                if word(address) != b'11':
                    continue
                raw = b''.join(word(address+i) for i in range(0, 14, 2))[:13]
                if not re.fullmatch(rb'114\.\d{6}\.\d{2}', raw):
                    continue
                self.ecu_software = raw.decode('ascii')
                profile = ECU_PROFILES_BY_SOFTWARE.get(self.ecu_software)
                if profile is None or profile.software_address != address:
                    self.ecu_identification_status = 'unknown_software'
                    reason = tr('Referencia ROM sin perfil de direcciones validado', 'ROM reference has no verified address profile')
                    break
                self.ecu_profile = profile
                self.ecu_identification_status = 'identified_rom'
                self.journal.write('ecu_identification', software=profile.software,
                    status=self.ecu_identification_status,
                    method='ROM',
                    software_address=f'0x{address:04X}',
                    ltft_low_address=f'0x{profile.ltft_low_address:04X}',
                    ltft_high_address=f'0x{profile.ltft_high_address:04X}',
                    stored_corrections_available=True,
                    additive_address=f'0x{profile.additive_address:04X}',
                    corrections_read_policy='on_demand')
                notice(tr(f'ECU {profile.software} · perfil de correcciones seleccionado', f'ECU {profile.software} · correction profile selected'))
                return profile
            except LinkTimeout:
                raise
            except DiagnosticError as exc:
                self.ecu_identification_status = 'read_error'
                reason = str(exc)
                self.journal.write('ecu_identification_probe_error', stage='ROM',
                                   address=f'0x{address:04X}', error=str(exc))
                # A refused service is not helped by probing further addresses.
                if isinstance(exc, NegativeResponse) and exc.code in (0x11, 0x12, 0x33):
                    break

        self.journal.write('ecu_identification', software=self.ecu_software,
            status=self.ecu_identification_status, reason=reason,
            method='ROM',
            stored_corrections_available=False)
        notice(tr('ECU sin perfil verificado · lectura de correcciones no disponible',
                  'ECU profile unverified · correction readings unavailable'))
        return None

    def read_fuel_corrections(self):
        profile = self.ecu_profile
        if profile is None:
            raise DiagnosticError(tr('Lectura de correcciones no disponible: software ECU sin verificar',
                                     'Correction readings unavailable: unverified ECU software'))
        # Learned signed additive adaptation: SW404 025942..025AC8 (9020),
        # SW643 9220. Map selectors are read only on demand.
        return FuelCorrections(self._read_memory_word(profile.ltft_low_address),
                               self._read_memory_word(profile.ltft_high_address),
                               self._read_memory_word(profile.additive_address),
                               maps=self._read_map_selection(profile))

    def _read_map_selection(self, profile):
        # SW404: 0215F8 saves the DPP1 calibration page; 023F3A selects fuel;
        # 0158E6 selects the shared middle/WOT ignition variant from 9C0D.bit0.
        # SW516+ adds a coolant override for fuel 3 (e.g. SW643 024224..02422E).
        # Coding remains at logical 9C0B..9C0D even on SW643.
        page = self._read_memory_word(profile.map_bank_address) & 255
        b = self._read_memory_word(0x9C0A) >> 8
        cd = self._read_memory_word(0x9C0C)
        cold = False
        if not b & 2 and profile.fuel_cold_threshold_address is not None:
            # Logical addresses use the active calibration bank, including tunes.
            threshold = self._read_memory_word(profile.fuel_cold_threshold_address) & 255
            coolant = self._read_memory_word(0xF734) >> 8
            cold = coolant <= threshold
        return MapSelection(page, b, cd & 255, cd >> 8, cold)

    def close(self):
        self.serial.close()


def adapter_port_metadata(port):
    """Read OS port descriptions only; never infer transport from a COM number."""
    metadata = dict(port_description=None, port_hwid=None)
    try:
        from serial.tools import list_ports
        for item in list_ports.comports():
            if item.device == port:
                metadata.update(port_description=item.description or None,
                                port_hwid=item.hwid or None)
                break
    except (ImportError, OSError):
        pass
    return metadata


def adapter_ports():
    """Enumerate serial USB and Bluetooth SPP ports, including Linux rfcomm."""
    from serial.tools import list_ports
    found = {}
    for p in list_ports.comports():
        # Bluetooth virtual COM ports normally have no USB VID/PID.
        found.setdefault(p.device, (p.description or '', p.hwid or ''))
    if os.name == 'posix':
        # pyserial's Linux enumeration may omit bound RFCOMM serial devices.
        for p in sorted(Path('/dev').glob('rfcomm*')):
            found.setdefault(str(p), ('Bluetooth RFCOMM', ''))
    def priority(item):
        device, metadata = item
        info = ' '.join((device, *metadata)).upper()
        known = any(tag in info for tag in ('OBDLINK', 'ELM', 'STN', 'OBD'))
        # Natural ordering: COM2 before COM10, deterministic within each group.
        natural = tuple((1, int(x)) if x.isdigit() else (0, x.lower())
                        for x in re.split(r'(\d+)', device))
        return (not known, natural)
    return [device for device, _ in sorted(found.items(), key=priority)]


def connect_adapter(args, journal, stop, notice):
    """Select the first responding ELM-compatible serial USB/Bluetooth adapter.

    Bluetooth must already be paired and expose a serial port (Windows COM or
    Linux /dev/rfcommN). BLE-only devices do not expose this serial interface.
    Discovery uses adapter AT commands only, without initializing the ECU.
    """
    if args.port:
        return ELM(args.port, args.baud, journal, stop,
                   fast=not args.conservative, repeat=False)
    try:
        ports = adapter_ports()
    except ImportError as exc:
        raise DiagnosticError(tr('Instala pyserial: python3 -m pip install pyserial', 'Install pyserial: python3 -m pip install pyserial')) from exc
    errors = []
    for port in ports:
        for baud in dict.fromkeys((args.baud, 115200, 38400, 9600, 57600, 19200)):
            if stop.is_set():
                raise InterruptedError
            elm = None
            try:
                notice(tr(f'Buscando adaptador · {port} · {baud} baud', f'Searching for adapter · {port} · {baud} baud'))
                elm = ELM(port, baud, journal, stop,
                          fast=not args.conservative, repeat=False)
                reply = elm.command('ATE0', timeout=1.5)
                if 'OK' not in reply.upper().split():
                    raise DiagnosticError(tr('ATE0 sin OK', 'ATE0 did not return OK'))
                identity = elm.command('ATI', timeout=1.5).strip()
                if not re.search(r'ELM|OBDLINK|STN|OBDII|OBD-II', identity, re.I):
                    raise DiagnosticError(tr('Identidad no reconocida: ', 'Unrecognized identity: ') + identity)
                args.port, args.baud = port, baud
                elm.adapter_identity = identity
                elm.port_metadata = adapter_port_metadata(port)
                journal.write('adapter', port=port, baud=baud, identity=identity,
                               **elm.port_metadata)
                return elm
            except InterruptedError:
                if elm:
                    elm.close()
                raise
            except Exception as exc:
                errors.append(f'{port}@{baud}: {exc}')
                if elm:
                    elm.close()
                else:
                    # An unavailable/busy port cannot be fixed by changing baud.
                    break
    journal.write('discovery_failed', attempts=errors)
    raise DiagnosticError(tr('No se encontró un adaptador serie ELM/OBDLink USB o Bluetooth. '
                          'Comprueba alimentación y permisos, cierra otros programas; '
                          'para Bluetooth, empareja y habilita un puerto serie COM o rfcomm. '
                          'También puedes indicar COM3, /dev/ttyUSB0 o /dev/rfcomm0.', 'No USB or Bluetooth ELM/OBDLink serial adapter found. Check power and permissions, close other programs; for Bluetooth, pair the device and enable a COM or rfcomm serial port. You can also specify COM3, /dev/ttyUSB0 or /dev/rfcomm0.'))
