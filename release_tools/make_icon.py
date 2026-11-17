#!/usr/bin/env python3
"""Convert the supplied square raster artwork to all standard macOS icon sizes."""
import argparse
import hashlib
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

SIZES = [(16, 1), (16, 2), (32, 1), (32, 2), (128, 1), (128, 2),
         (256, 1), (256, 2), (512, 1), (512, 2)]


def validate_icns(path):
    data = Path(path).read_bytes()
    if len(data) < 16 or data[:4] != b'icns' or struct.unpack('>I', data[4:8])[0] != len(data):
        raise ValueError('Invalid ICNS header or length')
    cursor, types = 8, []
    while cursor < len(data):
        if cursor + 8 > len(data): raise ValueError('Truncated ICNS record')
        size = struct.unpack('>I', data[cursor+4:cursor+8])[0]
        if size < 8 or cursor + size > len(data): raise ValueError('Invalid ICNS record')
        types.append(data[cursor:cursor+4].decode('ascii'))
        cursor += size
    if 'ic10' not in types: raise ValueError('Missing 1024-pixel retina icon')
    return types


def convert(source, destination):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    details = subprocess.check_output(['sips', '-g', 'pixelWidth', '-g', 'pixelHeight', str(source)], text=True)
    values = dict(line.strip().split(': ', 1) for line in details.splitlines()[1:] if ': ' in line)
    width, height = int(values['pixelWidth']), int(values['pixelHeight'])
    if width != height or width < 1024:
        raise ValueError('Use square source artwork at least 1024 × 1024 pixels; artwork will not be cropped or stretched')
    original = hashlib.sha256(source.read_bytes()).hexdigest()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='zotify-icon-') as directory:
        iconset = Path(directory) / 'Zotify.iconset'
        iconset.mkdir()
        for logical, scale in SIZES:
            pixels = logical * scale
            suffix = '@2x' if scale == 2 else ''
            target = iconset / f'icon_{logical}x{logical}{suffix}.png'
            subprocess.run(['sips', '-s', 'format', 'png', '-z', str(pixels), str(pixels), str(source), '--out', str(target)],
                           check=True, stdout=subprocess.DEVNULL)
        candidate = Path(directory) / 'Zotify.icns'
        result = subprocess.run(['iconutil', '-c', 'icns', str(iconset), '-o', str(candidate)], capture_output=True)
        if result.returncode != 0 or not candidate.exists():
            # Some CLT installations reject otherwise valid iconsets. Modern macOS
            # accepts PNG-backed ICNS records directly; retain all ten representations.
            codes = ['icp4', 'ic11', 'icp5', 'ic12', 'ic07', 'ic13', 'ic08', 'ic14', 'ic09', 'ic10']
            records = []
            for (logical, scale), code in zip(SIZES, codes):
                suffix = '@2x' if scale == 2 else ''
                png = (iconset / f'icon_{logical}x{logical}{suffix}.png').read_bytes()
                records.append(code.encode('ascii') + struct.pack('>I', len(png) + 8) + png)
            body = b''.join(records)
            candidate.write_bytes(b'icns' + struct.pack('>I', len(body) + 8) + body)
        validate_icns(candidate)
        shutil.copy2(candidate, destination)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == original
    return destination


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    print(convert(args.source, args.destination))
