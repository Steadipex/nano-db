"""Checksummed, framed write-ahead log and atomic snapshot storage."""
import json
import os
import struct
import zlib
from pathlib import Path
from .errors import StorageError

MAGIC = b'NDB1'
HEADER = struct.Struct('>4sQI')
MAX_RECORD = 256 * 1024 * 1024


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')


def frame(obj):
    data = encode(obj)
    if len(data) > MAX_RECORD:
        raise StorageError('Record exceeds 256 MiB')
    return HEADER.pack(MAGIC, len(data), zlib.crc32(data)) + data


def read_frame(f):
    header = f.read(HEADER.size)
    if not header: return None, False
    if len(header) < HEADER.size: return None, True
    magic, size, crc = HEADER.unpack(header)
    if magic != MAGIC or size > MAX_RECORD:
        raise StorageError('Invalid storage record header')
    data = f.read(size)
    if len(data) < size: return None, True
    if zlib.crc32(data) != crc:
        raise StorageError('Storage checksum mismatch; refusing to discard data')
    try:
        return json.loads(data), False
    except (ValueError, UnicodeError) as exc:
        raise StorageError('Invalid storage record') from exc


class Storage:
    def __init__(self, path):
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)
        self.snapshot = self.path / 'snapshot.ndb'
        self.wal = self.path / 'wal.ndb'
        self.lock = (self.path / 'database.lock').open('a+b')
        self.poisoned = False
        try:
            if os.name == 'nt':
                import msvcrt
                self.lock.seek(0, 2)
                if self.lock.tell() == 0: self.lock.write(b'0'); self.lock.flush()
                self.lock.seek(0); msvcrt.locking(self.lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.lock.close()
            raise StorageError('Database is already open or cannot be locked') from exc

    def load(self):
        state = {'version':1,'seq':0,'tables':{}}
        if self.snapshot.exists():
            with self.snapshot.open('rb') as f:
                state, partial = read_frame(f)
                if partial or state is None or f.read(1):
                    raise StorageError('Invalid snapshot')
            if state.get('version') != 1:
                raise StorageError('Unsupported snapshot version')
        records = []
        with self.wal.open('a+b') as f:
            f.seek(0)
            last = state['seq']
            while True:
                start = f.tell()
                rec, partial = read_frame(f)
                if partial:
                    # Only incomplete tail records are discarded after a crash.
                    f.seek(start); f.truncate(); f.flush(); os.fsync(f.fileno()); break
                if rec is None: break
                if rec['seq'] <= state['seq']: continue
                if rec['seq'] != last + 1: raise StorageError('WAL sequence gap')
                records.append(rec); last = rec['seq']
        self._sync_dir()
        return state, records

    def append(self, seq, ops):
        if self.poisoned: raise StorageError('Reopen database after a storage failure')
        data = frame({'seq':seq,'ops':ops})
        try:
            with self.wal.open('ab') as f:
                f.write(data); f.flush(); os.fsync(f.fileno())
        except OSError as exc:
            self.poisoned = True
            raise StorageError('Commit outcome uncertain; close and reopen database') from exc

    def _sync_dir(self):
        if os.name != 'nt':
            fd = os.open(self.path, os.O_RDONLY)
            try: os.fsync(fd)
            finally: os.close(fd)

    def checkpoint(self, seq, tables):
        if self.poisoned: raise StorageError('Reopen database after a storage failure')
        data = frame({'version':1,'seq':seq,'tables':tables})
        tmp = self.path / 'snapshot.tmp'
        try:
            with tmp.open('wb') as f:
                f.write(data); f.flush(); os.fsync(f.fileno())
            os.replace(tmp, self.snapshot)
            self._sync_dir()
            with self.wal.open('wb') as f:
                f.flush(); os.fsync(f.fileno())
        except OSError as exc:
            self.poisoned = True
            raise StorageError('Checkpoint failed; close and reopen database') from exc

    def close(self):
        self.lock.close()
