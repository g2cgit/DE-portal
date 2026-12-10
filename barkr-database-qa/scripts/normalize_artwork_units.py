"""Replace missing-unit markers with JSON null only on undimensioned Artwork.

Preserves every other source character. --write saves an original backup before
atomically replacing each changed input. Reports and database rows are untouched.
"""
import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import uuid
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
from src.artwork_normalization import normalize_artwork_record


def _replace_unit_token(raw, decoder):
    """Locate the top-level value rather than touching strings or nested keys."""
    pos = 1
    while True:
        while raw[pos].isspace() or raw[pos] == ',':
            pos += 1
        key, pos = decoder.raw_decode(raw, pos)
        while raw[pos].isspace():
            pos += 1
        if raw[pos] != ':':
            raise ValueError('Invalid object separator')
        pos += 1
        while raw[pos].isspace():
            pos += 1
        start = pos
        _, pos = decoder.raw_decode(raw, pos)
        if key == 'unit':
            return raw[:start] + 'null' + raw[pos:]
        if raw[pos:].lstrip().startswith('}'):
            raise ValueError('Top-level unit was not found')


def rewrite_units(reader, writer, chunk_size=1024 * 1024):
    decoder = json.JSONDecoder()
    buffer = reader.read(chunk_size)
    opening = re.match(r'\ufeff?\s*\[', buffer)
    if not opening:
        raise ValueError('Expected an input JSON array')
    writer.write(buffer[:opening.end()])
    buffer = buffer[opening.end():]
    count = 0
    changes = []
    after_record = False
    can_end = True
    while True:
        while True:
            stripped = buffer.lstrip()
            writer.write(buffer[:len(buffer) - len(stripped)])
            buffer = stripped
            if buffer:
                break
            buffer = reader.read(chunk_size)
            if not buffer:
                raise ValueError('Unexpected end of input array')
        if buffer.startswith(']'):
            if not can_end:
                raise ValueError('Trailing comma in input array')
            writer.write(']')
            buffer = buffer[1:]
            while True:
                if buffer.strip():
                    raise ValueError('Unexpected content after input array')
                writer.write(buffer)
                buffer = reader.read(chunk_size)
                if not buffer:
                    return {'records': count, 'changed_records': len(changes), 'changes': changes}
        if after_record:
            if not buffer.startswith(','):
                raise ValueError('Expected comma between records')
            writer.write(',')
            buffer = buffer[1:]
            after_record = False
            can_end = False
            continue
        while True:
            try:
                record, end = decoder.raw_decode(buffer)
                break
            except json.JSONDecodeError:
                chunk = reader.read(chunk_size)
                if not chunk:
                    raise
                buffer += chunk
        if not isinstance(record, dict):
            raise ValueError('Every array record must be an object')
        count += 1
        raw = buffer[:end]
        if str(record.get('asset_type', '')).strip().casefold() == 'artwork':
            normalized = normalize_artwork_record(record)
            if record.get('unit') is not None and normalized.get('unit') is None:
                raw = _replace_unit_token(raw, decoder)
                changes.append({'record_index': count, 'json_id': record.get('ID'), 'old_unit': record['unit'], 'new_unit': None})
        writer.write(raw)
        buffer = buffer[end:]
        after_record = True
        can_end = True


class _Discard:
    def write(self, value):
        return len(value)


def clean_file(path, *, write=False, backup_dir=None):
    path = path.resolve(strict=True)
    before = path.stat()
    temporary = None
    try:
        if write:
            output = tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='', dir=path.parent,
                                                 prefix='.' + path.name + '.', suffix='.tmp', delete=False)
            temporary = Path(output.name)
        else:
            output = _Discard()
        try:
            with path.open(encoding='utf-8', newline='') as source:
                result = rewrite_units(source, output)
        finally:
            if write:
                output.close()
        result['file'] = str(path)
        result['written'] = False
        if write and result['changed_records']:
            current = path.stat()
            if (current.st_size, current.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
                raise RuntimeError('Input changed during cleanup; original file was not replaced')
            if backup_dir is None:
                backup_dir = PROJECT_ROOT.parent / '.tmp' / 'artwork-unit-cleanup' / (datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + uuid.uuid4().hex[:8])
            backup_dir.mkdir(parents=True, exist_ok=True)
            backup = backup_dir / path.name
            if backup.exists():
                raise FileExistsError('Backup already exists: ' + str(backup))
            shutil.copy2(path, backup)
            os.replace(temporary, path)
            result.update(written=True, backup=str(backup))
            (backup_dir / (path.name + '.changes.json')).write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
        return result
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('files', nargs='+', type=Path)
    parser.add_argument('--write', action='store_true', help='Apply changes after backing up each original file')
    args = parser.parse_args()
    for path in args.files:
        result = clean_file(path, write=args.write)
        print(json.dumps({k: v for k, v in result.items() if k != 'changes'}), flush=True)


if __name__ == '__main__':
    main()
