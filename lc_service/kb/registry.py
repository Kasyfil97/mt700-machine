"""Registry knowledge base dengan swap atomik.

Registry menyimpan satu referensi ke ``KBSnapshot``. Pembaca mengambil referensi itu
sekali per request (``current()``) dan memakainya sampai selesai, sehingga reload di
tengah jalan tidak memengaruhi request tersebut (R35, R45). Reload membangun snapshot
baru di samping; hanya jika seluruh pasangan valid, referensi ditukar. Jika gagal,
snapshot lama tetap aktif dan ``KBLoadError`` dilempar ke pemanggil (R34).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path

from lc_service.kb.errors import KBLoadError
from lc_service.kb.loader import load_kb
from lc_service.kb.models import KBSnapshot

logger = logging.getLogger(__name__)

SnapshotLoader = Callable[[Path], KBSnapshot]


class KBRegistry:
    """Pemegang snapshot KB aktif. Aman dipakai dari banyak thread."""

    def __init__(self, root: str | Path, *, loader: SnapshotLoader = load_kb) -> None:
        """Muat snapshot awal dari ``root``. Melempar ``KBLoadError`` jika tidak valid."""
        self._root = Path(root)
        self._loader = loader
        self._reload_lock = threading.Lock()
        self._snapshot: KBSnapshot = loader(self._root)
        _log_loaded("dimuat", self._snapshot)

    @property
    def root(self) -> Path:
        return self._root

    def current(self) -> KBSnapshot:
        """Snapshot aktif. Ambil sekali per request lalu teruskan ke kedua tahap."""
        return self._snapshot

    def reload(self) -> KBSnapshot:
        """Muat ulang dari disk dan tukar secara atomik.

        Mengembalikan snapshot baru. Jika gagal, snapshot lama tetap aktif dan
        ``KBLoadError`` dilempar. Reload yang bersamaan dijalankan berurutan.
        """
        with self._reload_lock:
            try:
                fresh = self._loader(self._root)
            except KBLoadError as exc:
                logger.error(
                    "reload KB gagal; snapshot lama tetap aktif (sha256=%s): %d masalah",
                    self._snapshot.content_sha256,
                    len(exc.issues),
                )
                raise
            self._snapshot = fresh
        _log_loaded("dimuat ulang", fresh)
        return fresh


def _log_loaded(action: str, snapshot: KBSnapshot) -> None:
    logger.info(
        "KB %s: rule set=%s, ekstraksi=%s, sha256=%s",
        action,
        ",".join(f"{rs.version}({rs.status})" for rs in snapshot.rule_sets),
        snapshot.extraction.version,
        snapshot.content_sha256,
    )
