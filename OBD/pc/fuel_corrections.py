"""On-demand correction results, with optional reader-defined physical values."""
from dataclasses import dataclass

if __package__:
    from .me21_measurements import trim_percent
else:
    from me21_measurements import trim_percent


@dataclass(frozen=True)
class CorrectionMeasurements:
    low_percent: float | None = None
    high_percent: float | None = None
    additive_ms: float | None = None
    additive_raw: int | None = None


@dataclass(frozen=True)
class MapSelection:
    bank_page_raw: int
    coding_b: int
    coding_c: int
    coding_d: int
    fuel_cold_override: bool = False

    @property
    def bank(self):
        return {1: 1, 12: 2}.get(self.bank_page_raw)

    @property
    def ignition(self):
        return 1 if self.coding_d & 1 else 2

    @property
    def fuel(self):
        if not self.coding_b & 2:
            return 1 if self.fuel_cold_override else 3
        return 2 if self.coding_c & 128 else 1


@dataclass(frozen=True)
class FuelCorrections:
    low: int
    high: int
    additive: int
    measurements: CorrectionMeasurements | None = None
    maps: MapSelection | None = None

    @classmethod
    def from_measurements(cls, values):
        return cls(0, 0, 0, values)

    @property
    def additive_signed(self):
        return self.additive - 65536 if self.additive & 0x8000 else self.additive

    def values(self, tick_us=8/3):
        return self.measurements if self.measurements is not None else CorrectionMeasurements(
            trim_percent(self.low), trim_percent(self.high),
            self.additive_signed * tick_us / 1000, self.additive_signed)

    def log_values(self, tick_us):
        values = self.values(tick_us)
        legacy = self.measurements is None
        return dict(map_bank=self.maps.bank if self.maps else None,
                    ignition_table=self.maps.ignition if self.maps else None,
                    fuel_table=self.maps.fuel if self.maps else None,
                    map_page_raw=self.maps.bank_page_raw if self.maps else None,
                    map_coding_raw=[self.maps.coding_b, self.maps.coding_c, self.maps.coding_d] if self.maps else None,
                    ltft_low_raw=self.low if legacy else None, ltft_high_raw=self.high if legacy else None,
                    ltft_low_pct=values.low_percent, ltft_high_pct=values.high_percent,
                    additive_raw=self.additive if legacy else None, additive_signed_raw=values.additive_raw,
                    additive_ms=values.additive_ms,
                    additive_tick_us_assumed=tick_us if legacy else None)
