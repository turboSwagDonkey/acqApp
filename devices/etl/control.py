"""Electrically tunable lens (path 2): an Optotune EL-16-40-TC on an ECC-1C
controller, over its USB serial cable, held at a focal-power setpoint.

The ECC-1C's ASCII "simple mode" (its firmware docs, Communication page):
one command per line, CR LF; answers OK / NO / OL (below limit) / OU (over)
/ ERROR. In focal-power mode the controller applies the lens's temperature
and creep compensation itself. Every write goes to the recording sink, so
the file holds the setpoint on the session clock.

Only one program can hold the port: Optotune Cockpit must be closed.
"""

from __future__ import annotations

import re
from typing import Any, Callable

from acqApp.acq.devices import Sink
from acqApp.devices.etl.settings import EtlSettings, narrowed

_BAUD = 115200          # the ECC-1C detects the rate itself
_TIMEOUT_S = 0.5        # per answer; writes happen on the GUI thread
_NUMBER = re.compile(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")
_REFUSALS = {"NO": "command not understood", "OL": "below the lens's limit",
             "OU": "over the lens's limit", "ERROR": "controller in error"}


class Ecc1cError(RuntimeError):
    pass


class EtlController:
    """Raises from `__init__` if the controller doesn't answer, so the
    adapter swaps in the mock (an inert one would pass for a live lens)."""

    def __init__(self, port: str, settings: EtlSettings | None = None,
                 opener: Callable[..., Any] | None = None):
        if opener is None:
            from serial import Serial as opener
        self._s = settings or EtlSettings()
        self._port = port
        self._sink: Sink | None = None
        self._dpt: float | None = None
        self._ser = opener(port, _BAUD, timeout=_TIMEOUT_S,
                           write_timeout=_TIMEOUT_S)
        try:
            got = self._ask("START")
            if got != "OK":
                raise Ecc1cError(
                    f"no handshake on {port} (answered {got!r}; Cockpit open, "
                    f"or the controller left in its binary mode? power-cycle it)")
            self._limits = narrowed(self._s.limits, (self._number("GETFPMIN"),
                                                     self._number("GETFPMAX")))
            # Answers "DeviceSN: ANAE2209" (seen on the rig, 2026-11-23).
            self._info = {"lens_sn": self._ask("GETDEVICESN").split(":", 1)[-1].strip(),
                          "firmware": self._ask("GETVERSION")}
        except Exception:
            self._ser.close()
            raise

    # ── the serial exchange ──
    def _ask(self, cmd: str) -> str:
        """One command, its first non-empty answer line. Leftovers of an
        earlier answer are dropped first, so answers never pair up wrong."""
        self._ser.reset_input_buffer()
        self._ser.write(f"{cmd}\r\n".encode("ascii"))
        for _ in range(4):
            line = self._ser.readline()
            if not line:
                raise Ecc1cError(f"{cmd}: no answer from {self._port}")
            text = line.decode("ascii", "replace").strip()
            if text:
                return text
        raise Ecc1cError(f"{cmd}: only blank lines from {self._port}")

    def _number(self, cmd: str) -> float:
        got = self._ask(cmd)
        m = _NUMBER.search(got)
        if m is None:
            raise Ecc1cError(f"{cmd}: {_REFUSALS.get(got.upper(), repr(got))}")
        return float(m.group())

    def _command(self, cmd: str) -> None:
        got = self._ask(cmd)
        if got.upper() != "OK":
            raise Ecc1cError(f"{cmd}: {_REFUSALS.get(got.upper(), repr(got))}")

    # ── the surface ──
    @property
    def channel(self) -> str:
        return self._port

    @property
    def limits(self) -> tuple[float, float]:
        """The settings' cap within the lens's own range."""
        return self._limits

    @property
    def info(self) -> dict[str, str]:
        return dict(self._info)

    @property
    def dpt(self) -> float | None:
        """Last value written; None before the first."""
        return self._dpt

    def temperature_c(self) -> float | None:
        """The lens's temperature, None if it can't be read."""
        try:
            return self._number("GETTEMP")
        except Exception:       # noqa: BLE001 — metadata must not fail on it
            return None

    def set_sink(self, sink: Sink | None) -> None:
        self._sink = sink

    def apply_settings(self, settings: EtlSettings) -> None:
        v = settings.clamped(self._limits)
        self._command(f"SETFP={v:.4f}")     # first: a refused write must not be recorded
        self._dpt = v
        if self._sink is not None:
            self._sink(v)

    def close(self) -> None:
        try:
            self._command("SETCURRENT=0")   # rest unpowered: no heat in the lens
        except Exception:       # noqa: BLE001
            pass
        self._ser.close()


class MockEtlController:
    """The same surface, no controller."""

    def __init__(self, port: str = "", settings: EtlSettings | None = None,
                 opener: Callable[..., Any] | None = None):
        self._s = settings or EtlSettings()
        self._port = port
        self._sink: Sink | None = None
        self._dpt: float | None = None
        self._limits = self._s.limits

    @property
    def channel(self) -> str:
        return self._port

    @property
    def limits(self) -> tuple[float, float]:
        return self._limits

    @property
    def info(self) -> dict[str, str]:
        return {}

    @property
    def dpt(self) -> float | None:
        return self._dpt

    def temperature_c(self) -> float | None:
        return None

    def set_sink(self, sink: Sink | None) -> None:
        self._sink = sink

    def apply_settings(self, settings: EtlSettings) -> None:
        self._dpt = settings.clamped(self._limits)
        if self._sink is not None:
            self._sink(self._dpt)

    def close(self) -> None:
        self._dpt = None
