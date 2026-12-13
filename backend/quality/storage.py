"""Local storage plus a database-bytes fallback."""
import os, pathlib

class QualityStorage:
    def __init__(self, base=None):
        self.base = pathlib.Path(base or os.getenv("QUALITY_STORAGE_DIR", "quality-storage"))
        self.base.mkdir(parents=True, exist_ok=True)
    def put(self, sha256, mime, bytes_):
        key = sha256 + (".jpg" if mime == "image/jpeg" else "")
        path = self.base / key
        if not path.exists():
            path.write_bytes(bytes_)
        return str(path)
    def get(self, key):
        path = pathlib.Path(key)
        return path.read_bytes() if path.exists() else None
