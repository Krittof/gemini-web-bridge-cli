"""Media persistence store for images received from Gemini Web or uploaded via Companion UI."""

from __future__ import annotations

import base64
import json
import mimetypes
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

MIME_TO_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}


class MediaStore:
    def __init__(self, media_dir: Path, base_http_url: str = "http://127.0.0.1:18765") -> None:
        self.media_dir = media_dir
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self.base_http_url = base_http_url.rstrip("/")
        self.index_path = self.media_dir / "_index.json"
        self._items: List[Dict[str, Any]] = self._load_index()

    def _load_index(self) -> List[Dict[str, Any]]:
        if self.index_path.exists():
            try:
                data = json.loads(self.index_path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return [item for item in data if (self.media_dir / item.get("filename", "")).exists()]
            except Exception:
                pass
        # Rebuild from existing image files on disk
        items: List[Dict[str, Any]] = []
        for p in sorted(self.media_dir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
            if not p.is_file() or p.name.startswith("_"):
                continue
            if p.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
                continue
            items.append(self._build_record(p, source="disk", alt=p.stem))
        return items

    def _save_index(self) -> None:
        try:
            self.index_path.write_text(
                json.dumps(self._items[:200], ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _next_filename(self, ext: str, prefix: str = "") -> str:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        base = f"{prefix}{stamp}" if prefix else stamp
        for seq in range(1, 100):
            candidate = f"{base}_{seq:02d}{ext}"
            if not (self.media_dir / candidate).exists():
                return candidate
        return f"{base}_{int(datetime.now().timestamp() * 1000)}{ext}"

    def _build_record(self, path: Path, source: str, alt: str = "", mime_type: Optional[str] = None) -> Dict[str, Any]:
        mime = mime_type or mimetypes.guess_type(str(path))[0] or "image/png"
        abs_posix = path.resolve().as_posix()
        file_url = f"file:///{abs_posix}"
        return {
            "id": path.stem,
            "filename": path.name,
            "path": str(path.resolve()),
            "file_url": file_url,
            "http_url": f"/media/{path.name}",
            "mime_type": mime,
            "size_bytes": path.stat().st_size if path.exists() else 0,
            "source": source,
            "alt": alt or path.name,
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }

    def save_base64_image(
        self,
        data_base64: str,
        mime_type: str = "image/png",
        source: str = "gemini",
        alt: str = "",
    ) -> Dict[str, Any]:
        raw = base64.b64decode(data_base64)
        ext = MIME_TO_EXT.get(mime_type.lower().split(";")[0].strip(), ".png")
        filename = self._next_filename(ext)
        dest = self.media_dir / filename
        dest.write_bytes(raw)
        rec = self._build_record(dest, source=source, alt=alt, mime_type=mime_type)
        self._items.insert(0, rec)
        self._save_index()
        return rec

    def save_bytes(
        self,
        raw_bytes: bytes,
        mime_type: str = "image/png",
        source: str = "upload",
        alt: str = "",
    ) -> Dict[str, Any]:
        ext = MIME_TO_EXT.get(mime_type.lower().split(";")[0].strip(), ".png")
        filename = self._next_filename(ext, prefix="up_")
        dest = self.media_dir / filename
        dest.write_bytes(raw_bytes)
        rec = self._build_record(dest, source=source, alt=alt, mime_type=mime_type)
        self._items.insert(0, rec)
        self._save_index()
        return rec

    def list_media(self, limit: int = 60) -> List[Dict[str, Any]]:
        self._items = [it for it in self._items if (self.media_dir / it["filename"]).exists()]
        return self._items[:limit]

    def resolve_safe_path(self, filename: str) -> Optional[Path]:
        if not filename or "/" in filename or "\\" in filename or ".." in filename:
            return None
        target = (self.media_dir / filename).resolve()
        if target.parent != self.media_dir.resolve() or not target.exists():
            return None
        return target
