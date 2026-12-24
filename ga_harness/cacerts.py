"""Hand CA bundles to OpenSSL as data instead of as a file path.

On Windows OpenSSL 3.0 reads a PEM ``cafile`` about two bytes per system call: certifi's 220 KB
bundle takes some 110,000 reads, more than a second of CPU. requests loads that bundle again for
every new HTTPS connection, so each model call of each parallel session paid for it. Loading the
same certificates from memory takes about 50 ms.
"""
import base64
import os
import re
import ssl

_PEM = re.compile(rb"-----BEGIN ([^-\r\n]+)-----(.*?)-----END \1-----", re.S)
_bundles = {}  # path -> ((mtime_ns, size), DER certificates or None)


def _der(path):
    """The bundle's certificates as DER, or None when it holds anything but plain certificates."""
    key = os.path.abspath(os.fsdecode(path))
    info = os.stat(key)
    stamp = (info.st_mtime_ns, info.st_size)
    known = _bundles.get(key)
    if known is None or known[0] != stamp:
        with open(key, "rb") as f:
            raw = f.read()
        blocks = _PEM.findall(raw)
        plain = (blocks and len(blocks) == raw.count(b"-----BEGIN ")
                 and all(kind == b"CERTIFICATE" for kind, _ in blocks))
        known = (stamp, b"".join(base64.b64decode(body) for _, body in blocks) if plain else None)
        _bundles[key] = known
    return known[1]


def install():
    """Patch ssl.SSLContext for this process. Safe to call more than once."""
    original = ssl.SSLContext.load_verify_locations
    if getattr(original, "_gah_from_memory", False):
        return

    def load_verify_locations(self, cafile=None, capath=None, cadata=None):
        if cafile and not capath and not cadata:
            try:
                der = _der(cafile)
                if der:
                    return original(self, cadata=der)
            except (OSError, TypeError, ValueError):  # includes ssl.SSLError and binascii.Error
                pass  # let OpenSSL read the file and report the problem its own way
        return original(self, cafile, capath, cadata)

    load_verify_locations._gah_from_memory = True
    ssl.SSLContext.load_verify_locations = load_verify_locations
