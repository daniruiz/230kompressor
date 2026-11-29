#!/usr/bin/env python3
"""Verify/fix all 16 ROM page checksums in supported 256 KiB ME2.1 images.

Lengths come from the firmware's referenced page-length table. Each checksum
is an unsigned sum of little-endian 16-bit words, stored at 0x3FFB0 + page*4.
The final page excludes the checksum directory. Unknown layouts are rejected.
"""

from __future__ import annotations

import argparse
import struct
from pathlib import Path

FLASH_SIZE = 0x40000

PAGE_SIZE = 0x4000
CHECKSUM_OFFSET = 0x3FFB0


def page_lengths(data: bytes | bytearray) -> tuple[int, ...]:
    if len(data) != FLASH_SIZE:
        raise ValueError(f"Expected a 256 KiB image, got 0x{len(data):X} bytes")
    candidates = []
    for address in range(0, 0x10000 - 32, 2):
        lengths = struct.unpack_from('<16H', data, address)
        if (all(n == PAGE_SIZE for i, n in enumerate(lengths) if i not in (3, 15))
                and lengths[3] in (0x2000, 0x2F00) and lengths[15] == 0x3FB0
                and data.count(b'\xd4\x27' + struct.pack('<H', address)) >= 2):
            candidates.append(lengths)
    if len(candidates) != 1:
        raise ValueError('Unsupported or ambiguous ME2.1 checksum length table')
    return candidates[0]


def sum_u16le(data: bytes | bytearray, start: int, end: int) -> int:
    if not 0 <= start <= end <= len(data) or (end - start) % 2:
        raise ValueError('Invalid checksum block bounds')
    return sum(v[0] for v in struct.iter_unpack('<H', memoryview(data)[start:end])) & 0xFFFFFFFF


def calculate(data: bytes | bytearray) -> tuple[int, ...]:
    return tuple(sum_u16le(data, page * PAGE_SIZE, page * PAGE_SIZE + length)
                 for page, length in enumerate(page_lengths(data)))


def stored(data: bytes | bytearray) -> tuple[int, ...]:
    if len(data) != FLASH_SIZE:
        raise ValueError('Expected a 256 KiB image')
    return struct.unpack_from('<16I', data, CHECKSUM_OFFSET)


def fix(data: bytes | bytearray) -> bytearray:
    values = calculate(data)
    out = bytearray(data)
    struct.pack_into('<16I', out, CHECKSUM_OFFSET, *values)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify/fix Mercedes 28F200 checksums")
    ap.add_argument("bin", type=Path, help="256 KiB ECU binary")
    ap.add_argument("-o", "--output", type=Path, help="write corrected image here")
    ap.add_argument("--in-place", action="store_true", help="overwrite the input file")
    args = ap.parse_args()

    if args.output and args.in_place:
        ap.error("use either --output or --in-place, not both")

    try:
        data = args.bin.read_bytes()
        lengths = page_lengths(data)
        calculated, previous = calculate(data), stored(data)
        for page, (length, old, new) in enumerate(zip(lengths, previous, calculated)):
            start = page * PAGE_SIZE
            print(f"Page {page:02d} [0x{start:05X}:0x{start+length:05X}] "
                  f"@0x{CHECKSUM_OFFSET+4*page:05X}: "
                  f"0x{old:08X} -> 0x{new:08X} {'OK' if old == new else 'BAD'}")
        dst = args.bin if args.in_place else args.output
        if dst is not None:
            dst.write_bytes(fix(data))
            print(f"Written: {dst}")
            return 0
        return 0 if previous == calculated else 1
    except (OSError, ValueError) as error:
        ap.exit(2, f"Error: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
