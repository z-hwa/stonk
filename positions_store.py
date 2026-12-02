"""
持倉與自選股儲存抽象層
  POSITIONS_BACKEND=local  → 本機檔案 cache/_positions.json (預設,本機開發用)
  POSITIONS_BACKEND=gcs    → Google Cloud Storage (Cloud Run / 跨機共用)
"""
import json
import os
from typing import Any, Dict, List


class _LocalJSONBackend:
    """Atomic local JSON file read/write helper."""

    def __init__(self, path: str, default_factory):
        self.path = path
        self._default_factory = default_factory
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)

    def load(self) -> Any:
        if not os.path.exists(self.path):
            return self._default_factory()
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return self._default_factory()

    def save(self, payload: Any) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        os.replace(tmp, self.path)


class _GCSJSONBackend:
    """GCS blob JSON read/write helper."""

    def __init__(self, bucket: str, blob_name: str, default_factory):
        # 延遲 import,本機開發不必裝 google-cloud-storage
        from google.cloud import storage  # type: ignore

        self._client = storage.Client()
        self._bucket = self._client.bucket(bucket)
        self._blob_name = blob_name
        self._default_factory = default_factory

    def load(self) -> Any:
        blob = self._bucket.blob(self._blob_name)
        if not blob.exists():
            return self._default_factory()
        try:
            return json.loads(blob.download_as_text())
        except json.JSONDecodeError:
            return self._default_factory()

    def save(self, payload: Any) -> None:
        blob = self._bucket.blob(self._blob_name)
        blob.upload_from_string(
            json.dumps(payload, indent=2, ensure_ascii=False),
            content_type="application/json",
        )


class PositionsStore:
    def load(self) -> Dict[str, dict]:
        raise NotImplementedError

    def save(self, positions: Dict[str, dict]) -> None:
        raise NotImplementedError

    def add(
        self,
        symbol: str,
        entry_price: float,
        entry_date: str,
        shares: Any = None,
    ) -> Dict[str, dict]:
        positions = self.load()
        entry: Dict[str, Any] = {
            "entry_price": float(entry_price),
            "entry_date": entry_date,
        }
        if shares is not None and str(shares).strip() != "":
            entry["shares"] = float(shares)
        positions[symbol.upper()] = entry
        self.save(positions)
        return positions

    def remove(self, symbol: str) -> Dict[str, dict]:
        positions = self.load()
        positions.pop(symbol.upper(), None)
        self.save(positions)
        return positions


class LocalPositionsStore(PositionsStore):
    def __init__(self, path: str):
        self.path = path
        self._backend = _LocalJSONBackend(path, dict)

    def load(self) -> Dict[str, dict]:
        return self._backend.load()

    def save(self, positions: Dict[str, dict]) -> None:
        self._backend.save(positions)


class GCSPositionsStore(PositionsStore):
    def __init__(self, bucket: str, blob_name: str = "_positions.json"):
        self._blob_name = blob_name
        self._backend = _GCSJSONBackend(bucket, blob_name, dict)

    def load(self) -> Dict[str, dict]:
        return self._backend.load()

    def save(self, positions: Dict[str, dict]) -> None:
        self._backend.save(positions)


class WatchlistStore:
    def load(self) -> List[str]:
        raise NotImplementedError

    def save(self, watchlist: List[str]) -> None:
        raise NotImplementedError

    def add(self, symbol: str) -> List[str]:
        wl = self.load()
        sym = symbol.upper()
        if sym not in wl:
            wl.append(sym)
            wl.sort()
            self.save(wl)
        return wl

    def remove(self, symbol: str) -> List[str]:
        wl = self.load()
        sym = symbol.upper()
        wl = [s for s in wl if s != sym]
        self.save(wl)
        return wl


class LocalWatchlistStore(WatchlistStore):
    def __init__(self, path: str):
        self.path = path
        self._backend = _LocalJSONBackend(path, list)

    def load(self) -> List[str]:
        return self._backend.load()

    def save(self, watchlist: List[str]) -> None:
        self._backend.save(watchlist)


class GCSWatchlistStore(WatchlistStore):
    def __init__(self, bucket: str, blob_name: str = "_watchlist.json"):
        self._blob_name = blob_name
        self._backend = _GCSJSONBackend(bucket, blob_name, list)

    def load(self) -> List[str]:
        return self._backend.load()

    def save(self, watchlist: List[str]) -> None:
        self._backend.save(watchlist)


def _get_backend_config():
    backend = os.getenv("POSITIONS_BACKEND", "local").lower()
    if backend == "gcs":
        bucket = os.getenv("POSITIONS_GCS_BUCKET")
        if not bucket:
            raise RuntimeError("POSITIONS_BACKEND=gcs 但未設定 POSITIONS_GCS_BUCKET")
        return backend, bucket
    cache_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")
    return backend, cache_dir


def get_store() -> PositionsStore:
    """根據環境變數選擇持倉後端"""
    backend, target = _get_backend_config()
    if backend == "gcs":
        blob = os.getenv("POSITIONS_GCS_BLOB", "_positions.json")
        return GCSPositionsStore(bucket=target, blob_name=blob)
    return LocalPositionsStore(os.path.join(target, "_positions.json"))


def get_watchlist_store() -> WatchlistStore:
    """根據環境變數選擇自選股後端"""
    backend, target = _get_backend_config()
    if backend == "gcs":
        blob = os.getenv("WATCHLIST_GCS_BLOB", "_watchlist.json")
        return GCSWatchlistStore(bucket=target, blob_name=blob)
    return LocalWatchlistStore(os.path.join(target, "_watchlist.json"))
