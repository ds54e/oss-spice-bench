# SPDX-License-Identifier: Apache-2.0
"""SPICE3 binary/ASCII `.raw` waveform reader and linear interpolation helper."""
from __future__ import annotations

from bisect import bisect_left
from pathlib import Path
import math
import re
import struct


def _vector_name(name: str, kind: str, axis: bool) -> str:
    name = name.lower()
    if name.endswith("#branch"):
        return f"i({name[:-7]})"
    if not axis and kind.lower() == "voltage" and not re.fullmatch(r"v\(.+\)", name):
        return f"v({name})"
    return name


def read_plots(path: Path | str):
    """Yield one dict of column lists per plot (native-endian SPICE3 doubles)."""
    with Path(path).open("rb") as stream:
        while True:
            header: dict[str, str] = {}
            for line in stream:
                if not line.strip():
                    continue
                key, colon, val = line.decode().partition(":")
                if not colon:
                    raise ValueError("malformed raw header")
                key = key.strip().lower()
                if key == "variables":
                    break
                header[key] = val.strip()
            else:
                if header:
                    raise ValueError("missing Variables")
                return
            n = int(header.get("no. variables", 0))
            points = int(header.get("no. points", 0))
            flags = set(header.get("flags", "").lower().split())
            if min(n, points) < 1 or len(flags & {"complex", "real"}) != 1 or "unpadded" in flags:
                raise ValueError("invalid dimensions or flags")
            columns: dict[str, list[float | complex]] = {}
            for i in range(n):
                fields = stream.readline().decode().split()
                if len(fields) < 3 or int(fields[0]) != i:
                    raise ValueError("invalid raw variable table")
                axis = i == 0 and header.get("plotname", "").lower() != "operating point"
                name = _vector_name(fields[1], fields[2], axis)
                if name in columns:
                    raise ValueError("duplicate raw variable: " + name)
                columns[name] = []
            form = stream.readline().strip().lower()
            is_complex = "complex" in flags
            if form == b"binary:":
                row = struct.Struct("=" + ("dd" if is_complex else "d") * n)
                for _ in range(points):
                    buf = stream.read(row.size)
                    if len(buf) != row.size:
                        raise ValueError("truncated binary plot")
                    values = iter(row.unpack(buf))
                    for col in columns.values():
                        x = next(values)
                        col.append(complex(x, next(values)) if is_complex else x)
            elif form == b"values:":
                for i in range(points):
                    tokens: list[bytes] = []
                    while len(tokens) < n + 1:
                        line = stream.readline()
                        if not line:
                            raise ValueError("truncated ASCII plot")
                        tokens.extend(re.sub(rb"\s*,\s*", b",", line).split())
                    if len(tokens) != n + 1 or int(tokens[0]) != i:
                        raise ValueError("invalid ASCII point")
                    for col, tok in zip(columns.values(), tokens[1:]):
                        if is_complex:
                            real, imag = tok.strip(b"()").split(b",")
                            col.append(complex(float(real), float(imag)))
                        else:
                            col.append(float(tok))
            else:
                raise ValueError("missing raw data section")
            yield columns


def read_raw(path: Path | str) -> dict[str, list[float | complex]]:
    """Read a single-plot SPICE3 `.raw` file."""
    plots = iter(read_plots(path))
    first = next(plots, None)
    if first is None or next(plots, None) is not None:
        raise ValueError("expected exactly one plot")
    return first


def interpolate(t: list[float], y: list[float], grid: list[float]) -> list[float]:
    """Linearly interpolate `(t, y)` onto strictly ascending target `grid`."""
    out: list[float] = []
    for x in grid:
        if x > t[-1] and math.isclose(x, t[-1], rel_tol=1e-12):
            x = t[-1]
        if not (t[0] <= x <= t[-1]):
            raise ValueError("sample outside trajectory")
        j = bisect_left(t, x)
        if t[j] == x:
            out.append(y[j])
        else:
            w = (x - t[j - 1]) / (t[j] - t[j - 1])
            out.append(y[j - 1] * (1.0 - w) + y[j] * w)
    return out
