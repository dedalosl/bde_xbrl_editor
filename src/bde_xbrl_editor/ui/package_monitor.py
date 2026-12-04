"""Non-blocking, metadata-only checks of the BdE distribution archives."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest

from bde_xbrl_editor.taxonomy.zip_cache import managed_zip_dir
from bde_xbrl_editor.taxonomy_catalog.models import ModuleFile
from bde_xbrl_editor.taxonomy_catalog.package_sync import OFFICIAL_PACKAGE_URLS, package_name
from bde_xbrl_editor.ui.widgets.loader_settings_dialog import _read_raw, _write_raw

_STATE_KEY = "bde_package_observations"


def remote_date(value: str | None) -> datetime | None:
    try:
        result = parsedate_to_datetime(value) if value else None
        return result if result and result.tzinfo else None
    except (ValueError, OverflowError, TypeError):
        return None


@dataclass(frozen=True)
class PackageObservation:
    checked_at: str
    etag: str | None = None
    last_modified: str | None = None
    content_length: int | None = None
    pending: bool = False

    def resource(self, name: str) -> ModuleFile:
        return ModuleFile(
            label=name, url=OFFICIAL_PACKAGE_URLS[name], etag=self.etag,
            last_modified=self.last_modified, content_length=self.content_length,
        )


def _changed(old: PackageObservation, new: PackageObservation) -> bool:
    for before, after in (
        (old.etag, new.etag),
        (remote_date(old.last_modified), remote_date(new.last_modified)),
        (old.content_length, new.content_length),
    ):
        if before is not None and after is not None and before != after:
            return True
    return False


def installed_revision(root: Path, name: str) -> PackageObservation | None:
    try:
        url, etag, last_modified, size = json.loads((root / (name + ".revision")).read_text(encoding="utf-8"))
        if package_name(url) == name and (etag or last_modified) and (root / name).is_file():
            return PackageObservation("", etag, last_modified, size)
    except (OSError, TypeError, ValueError, AttributeError):
        pass
    return None


def update_available(name: str, info: PackageObservation, root: Path) -> bool:
    target = root / name
    if not target.is_file():
        return True
    local = installed_revision(root, name)
    try:
        if info.content_length and target.stat().st_size != info.content_length:
            return True
    except OSError:
        return True
    if local and ((local.etag and info.etag) or (
        remote_date(local.last_modified) and remote_date(info.last_modified)
    )):
        return _changed(local, info)
    return info.pending


class PackageMonitor(QObject):
    changed = Signal()

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self._network = QNetworkAccessManager(self)
        self._replies = set()
        self.observations: dict[str, PackageObservation] = {}
        raw = _read_raw().get(_STATE_KEY)
        if isinstance(raw, dict):
            for name in OFFICIAL_PACKAGE_URLS:
                if isinstance(saved := raw.get(name), dict):
                    try:
                        self.observations[name] = PackageObservation(**saved)
                    except TypeError:
                        continue

    def start(self) -> None:
        if self._replies:
            return
        for name, url in OFFICIAL_PACKAGE_URLS.items():
            request = QNetworkRequest(QUrl(url))
            request.setAttribute(
                QNetworkRequest.Attribute.RedirectPolicyAttribute,
                QNetworkRequest.RedirectPolicy.ManualRedirectPolicy,
            )
            request.setRawHeader(b"User-Agent", b"BDE-XBRL-Editor")
            request.setRawHeader(b"Accept-Encoding", b"identity")
            request.setTransferTimeout(5000)
            reply = self._network.head(request)
            self._replies.add(reply)
            reply.finished.connect(lambda n=name, r=reply: self._finished(n, r))

    def stop(self) -> None:
        replies, self._replies = self._replies, set()
        for reply in replies:
            reply.abort()

    def _finished(self, name, reply) -> None:
        active = reply in self._replies
        self._replies.discard(reply)
        try:
            if active and reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) == 200:
                self._observe(name, reply)
        finally:
            reply.deleteLater()

    def _observe(self, name, reply) -> None:
        headers = {
            bytes(key).lower(): bytes(value).decode("latin-1").strip()
            for key, value in reply.rawHeaderPairs()
        }
        size = headers.get(b"content-length")
        info = PackageObservation(
            datetime.now(UTC).isoformat(timespec="seconds"), headers.get(b"etag") or None,
            headers.get(b"last-modified") or None,
            int(size) if size and len(size) <= 16 and size.isascii() and size.isdecimal() else None,
        )
        old = self.observations.get(name)
        if old is not None and (old.pending or _changed(old, info)):
            info = replace(info, pending=True)
        self.observations[name] = info
        try:
            settings = _read_raw()
            settings[_STATE_KEY] = {key: asdict(value) for key, value in self.observations.items()}
            _write_raw(settings)
        except OSError:
            pass
        self.changed.emit()

    def available(self) -> tuple[ModuleFile, ...]:
        root = managed_zip_dir()
        return tuple(
            info.resource(name) for name, info in self.observations.items()
            if update_available(name, info, root)
        )
