import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path


class ManifestError(Exception):
    """The manifest file exists but cannot be read."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Manifest:
    def __init__(self, path: str):
        self.path = Path(path)
        self.documents = {}
        self._hashes = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.documents = data["documents"]
        except (json.JSONDecodeError, KeyError, TypeError) as error:
            raise ManifestError(
                f"Manifest {self.path} is damaged ({error}). "
                "Fix it or move it away; it was not changed."
            )
        self._hashes = {entry["sha256"]: doc_id for doc_id, entry in self.documents.items()}

    def __len__(self) -> int:
        return len(self.documents)

    def has_document(self, doc_id: str) -> bool:
        return doc_id in self.documents

    def has_hash(self, sha256: str) -> bool:
        return sha256 in self._hashes

    def record(self, doc_id: str, doc_date: str, url: str, file_path: str, sha256: str, size: int) -> None:
        self.documents[doc_id] = {
            "date": doc_date,
            "url": url,
            "file": file_path,
            "sha256": sha256,
            "size": size,
            "downloaded_at": datetime.now(timezone.utc).isoformat(),
        }
        self._hashes[sha256] = doc_id
        self.save()

    def save(self) -> None:
        """Write to a temporary file first, then swap it in, so a crash
        in the middle never leaves a half-written manifest."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(self.path.suffix + ".tmp")
        temp.write_text(
            json.dumps({"documents": self.documents}, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(temp, self.path)