"""Electrically tunable lens (path 2) — the settings model. No Qt (the
widgets are in `panel.py`).

The ETL offsets path 2's focal plane from path 1's. The setpoint is focal
power (dpt); the controller turns it into current with the lens's own
temperature compensation. Calibrated as a line:
offset_um = (dpt - cofocal_dpt) * um_per_dpt, along stage Z (so a positive
offset is path 2 focusing where +Z would take path 1). The optics may bend
that line; a calibration holds near where it was measured.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class EtlSettings:
    dpt:     float = 0.0        # the focal-power setpoint held on the lens
    # A cap inside the lens's own range (read from it on connect). No widget:
    # edited in acqapp_local.json. -2..+3 dpt fits every EL-16-40-TC variant.
    min_dpt: float = -2.0
    max_dpt: float = 3.0
    # Measured: both paths in focus on one plane at cofocal_dpt, and the
    # stage Z that refocuses path 1 per dpt. 0 = not calibrated (dpt only).
    cofocal_dpt: float = 0.0
    um_per_dpt:  float = 0.0

    @property
    def limits(self) -> tuple[float, float]:
        lo, hi = float(self.min_dpt), float(self.max_dpt)
        return (lo, hi) if lo <= hi else (hi, lo)

    def clamped(self, limits: tuple[float, float] | None = None) -> float:
        lo, hi = limits or self.limits
        return min(hi, max(lo, float(self.dpt)))

    @property
    def calibrated(self) -> bool:
        return bool(self.um_per_dpt)

    def offset_um(self) -> float | None:
        """The held (clamped) setpoint as µm, or None uncalibrated."""
        if not self.calibrated:
            return None
        return (self.clamped() - self.cofocal_dpt) * self.um_per_dpt

    def dpt_for(self, offset_um: float) -> float:
        """The setpoint for `offset_um` (unclamped; the write clamps)."""
        if not self.calibrated:
            raise ValueError("ETL not calibrated: no µm per dpt")
        return self.cofocal_dpt + offset_um / self.um_per_dpt


def narrowed(cap: tuple[float, float], device: tuple[float, float]) -> tuple[float, float]:
    """The cap within the lens's range; the lens's range if they don't meet."""
    lo, hi = max(cap[0], device[0]), min(cap[1], device[1])
    return (lo, hi) if lo <= hi else device
