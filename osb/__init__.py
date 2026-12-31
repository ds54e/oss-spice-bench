# SPDX-License-Identifier: Apache-2.0
"""osb/3 — Clean-Slate All-Open OSS SPICE Benchmark Core (v0.3+)."""

OSB_SCHEMA_VERSION = "osb/3"
OSB_PROTOCOL_ID = "osb-allopen-v0.3"
OSB_BUCKETS = (
    "RF_BICMOS_PLL",
    "DATA_CONVERTER",
    "ANALOG_POWER",
    "MIXED_SIGNAL_TIMING",
    "DIGITAL_MEMORY_MUX",
)
DOLAN_MORE_TAUS = (1.05, 1.25, 1.5, 2.0, 4.0, 8.0, 16.0, float("inf"))
HOST_SPREAD_MAX = 0.05
ORACLE_AGREE_MAX_FRACTION = 0.20
