"""Remove synthesized FinderInfo from an unmounted makehybrid HFS+ image.

Layout offsets follow the installed SDK's hfs/hfs_format.h. Only catalog
FinderInfo inside the named application is changed; file data and BSD modes
(including symbolic links) are untouched. Refuse fragmented catalog overflow.
"""
import struct
from pathlib import Path


def clean(image, app_name='Zotify Desktop.app'):
    image = Path(image)
    with image.open('r+b') as stream:
        prefix = stream.read(1024 * 1024)
        if prefix[:2] != b'ER': raise ValueError('Expected makehybrid driver descriptor map')
        sector = struct.unpack_from('>H', prefix, 2)[0]
        partitions = []
        for offset in range(sector, min(len(prefix)-512, sector*64), sector):
            if prefix[offset:offset+2] != b'PM': break
            partition_type = prefix[offset+48:offset+80].split(b'\0')[0]
            if partition_type == b'Apple_HFS':
                partitions.append(struct.unpack_from('>I', prefix, offset+8)[0]*sector)
        if len(partitions) != 1: raise ValueError('Expected one HFS+ partition')
        base = partitions[0]
        header = base+1024
        if prefix[header:header+4] != b'H+\x00\x04': raise ValueError('Expected HFS+ version 4')
        block = struct.unpack_from('>I', prefix, header+40)[0]
        fork = prefix[header+272:header+352]
        logical, _, blocks = struct.unpack_from('>QII', fork)
        extents = [struct.unpack_from('>II', fork, 16+n*8) for n in range(8)]
        if sum(count for _, count in extents) != blocks:
            raise ValueError('Catalog overflow extents are not supported')
        catalog = bytearray()
        mapping = []
        for start, count in extents:
            if not count: continue
            offset = base + start*block
            mapping.append((len(catalog), offset, count*block))
            stream.seek(offset); catalog.extend(stream.read(count*block))
        node_size = struct.unpack_from('>H', catalog, 32)[0]
        if node_size < 512 or node_size & (node_size-1): raise ValueError('Invalid catalog node size')
        records = []
        folders = {}
        for node in range(0, logical, node_size):
            if catalog[node+8] != 255: continue  # leaf node
            count = struct.unpack_from('>H', catalog, node+10)[0]
            for index in range(count):
                offset = struct.unpack_from('>H', catalog, node+node_size-2*(index+1))[0]
                key = node+offset
                length, parent, chars = struct.unpack_from('>HIH', catalog, key)
                name = catalog[key+8:key+8+chars*2].decode('utf-16-be')
                record = key+2+length
                kind = struct.unpack_from('>h', catalog, record)[0]
                if kind not in (1, 2): continue
                item_id = struct.unpack_from('>I', catalog, record+8)[0]
                if kind == 1: folders[item_id] = (parent, name)
                records.append((parent, name, record, kind))
        roots = [item for item, (_, name) in folders.items() if name == app_name]
        if len(roots) != 1: raise ValueError('Application folder not uniquely identified')
        root = roots[0]
        def in_app(parent):
            visited = set()
            while parent in folders and parent not in visited:
                if parent == root: return True
                visited.add(parent); parent = folders[parent][0]
            return False
        changed = 0
        for parent, name, record, kind in records:
            if not (in_app(parent) or (kind == 1 and name == app_name)): continue
            # A signed application must not contain resource forks.
            if kind == 2 and struct.unpack_from('>Q', catalog, record+168)[0]:
                raise ValueError('Unexpected resource fork in application')
            if any(catalog[record+48:record+80]):
                catalog[record+48:record+80] = bytes(32); changed += 1
        for relative, absolute, length in mapping:
            stream.seek(absolute); stream.write(catalog[relative:relative+length])
    return changed

if __name__ == '__main__':
    import sys
    print('Cleared synthesized FinderInfo records:', clean(sys.argv[1]))
