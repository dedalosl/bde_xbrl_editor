"""Namespace-qualified locator resolution for label and definition linkbases."""

from __future__ import annotations

from collections.abc import Callable
from functools import cache
from pathlib import Path
from urllib.parse import urljoin

from bde_xbrl_editor.taxonomy.models import QName
from bde_xbrl_editor.taxonomy.zip_cache import staged_entry_url, staged_url


def make_locator_resolver(
    linkbase_path: Path,
    concept_map: dict[str, QName],
    ns_qualified_map: dict[str, QName] | None,
    schema_ns_map: dict[str, str] | None,
    *,
    archive_aliases: bool = False,
) -> Callable[[str], QName | None]:
    """Reuse schema lookups across locators in one linkbase parse."""
    directory = linkbase_path.parent
    qualified = ns_qualified_map or {}
    schemas = schema_ns_map or {}

    @cache
    def schema_namespace(schema_url: str) -> str | None:
        if schema_url.startswith(("http://", "https://")):
            return schemas.get(schema_url)
        try:
            namespace = schemas.get(str((directory / schema_url).resolve()))
        except (OSError, RuntimeError, ValueError):
            namespace = None
        if namespace is None and archive_aliases:
            # Adjacent logical URLs can be staged in separate archive trees.
            for base in (staged_entry_url(linkbase_path), staged_url(linkbase_path)):
                if base is not None:
                    namespace = schemas.get(urljoin(base, schema_url))
                    if namespace is not None:
                        break
        return namespace

    def resolve(href: str) -> QName | None:
        schema_url, marker, fragment = href.rpartition("#")
        if not marker or not fragment:
            return None
        if schema_url or archive_aliases:
            namespace = schema_namespace(schema_url)
            if namespace and (qname := qualified.get(f"{namespace}#{fragment}")):
                return qname
        # An explicit document must match its namespace, even if a different
        # schema declares an element with the same XML ID.
        return None if schema_url else concept_map.get(fragment)

    return resolve
