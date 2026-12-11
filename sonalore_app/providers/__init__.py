"""Pluggable Course & Video Source Provider Registry for SonaLore."""
from __future__ import annotations

import importlib
import json
import logging
from pathlib import Path
from typing import Any

from .base import (
    IMPORT_MODES,
    AuthIdentity,
    AuthStatus,
    CourseCatalogItem,
    CourseProvider,
    LessonGroupItem,
    LessonMediaManifest,
    MediaTrackSpec,
    ProviderError,
    ProviderLoginRequired,
    ProviderVerificationRequired,
    private_json,
)

PROVIDERS_DIR = Path(__file__).resolve().parent
_PREFERRED_ORDER = ("njupt_smartclass", "bilibili")


class ProviderRegistry:
    """Discovers and manages course/video source provider plugins."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root is not None else PROVIDERS_DIR
        self._providers: dict[str, CourseProvider] = {}
        self._manifests: dict[str, dict[str, Any]] = {}

    def discover(self, *, force: bool = False) -> None:
        """Scan provider directories for manifest.json and instantiate providers."""
        if force:
            self._providers.clear()
            self._manifests.clear()
        if not self.root.is_dir():
            return
        for manifest_path in sorted(self.root.glob("*/manifest.json")):
            folder = manifest_path.parent
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                logging.warning("Skipping invalid provider manifest %s: %s", manifest_path, exc)
                continue
            if not isinstance(manifest, dict) or not manifest.get("id"):
                continue
            provider_id = str(manifest["id"])
            self._manifests[provider_id] = manifest
            if provider_id in self._providers and not force:
                continue
            entrypoint = str(manifest.get("entrypoint") or "provider:Provider")
            module_name, _, class_name = entrypoint.partition(":")
            module_name = module_name.strip() or "provider"
            class_name = class_name.strip() or "Provider"
            try:
                if self.root == PROVIDERS_DIR:
                    pkg = f"{__package__}.{folder.name}.{module_name}"
                    mod = importlib.import_module(pkg)
                else:
                    spec = importlib.util.spec_from_file_location(
                        f"sonalore_provider_{folder.name}_{module_name}",
                        folder / f"{module_name}.py",
                    )
                    if spec is None or spec.loader is None:
                        continue
                    mod = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(mod)
                cls = getattr(mod, class_name)
                instance = cls(manifest=manifest)
                self._providers[provider_id] = instance
            except Exception as exc:
                logging.warning("Could not load provider %s (%s): %s", provider_id, manifest_path, exc)

    def register_provider(self, provider: CourseProvider) -> CourseProvider:
        """Register or replace a provider instance directly (useful for tests or runtime plugins)."""
        pid = provider.provider_id
        if not pid:
            raise ValueError("Provider must have a non-empty provider_id")
        self._providers[pid] = provider
        self._manifests[pid] = dict(provider.manifest)
        return provider

    def get_provider(self, provider_id: str, *, include_templates: bool = False) -> CourseProvider | None:
        """Retrieve a loaded provider by ID, discovering newly added folders if needed."""
        provider_id = str(provider_id or "").strip()
        if not provider_id:
            return None
        if provider_id not in self._providers:
            self.discover()
        provider = self._providers.get(provider_id)
        if provider is None:
            return None
        if not include_templates and self._is_template(provider):
            return None
        return provider

    def get(self, provider_id: str, *, include_templates: bool = False) -> CourseProvider | None:
        """Alias for get_provider()."""
        return self.get_provider(provider_id, include_templates=include_templates)

    def list_providers(self, *, include_templates: bool = False) -> list[CourseProvider]:
        """Return all active providers in deterministic display order."""
        self.discover()
        items = [
            p for p in self._providers.values()
            if include_templates or not self._is_template(p)
        ]

        def sort_key(p: CourseProvider) -> tuple[int, str]:
            try:
                rank = _PREFERRED_ORDER.index(p.provider_id)
            except ValueError:
                rank = len(_PREFERRED_ORDER)
            return (rank, p.provider_id)

        return sorted(items, key=sort_key)

    def list_public_info(self, *, include_templates: bool = False) -> list[dict[str, Any]]:
        """Return serializable metadata dicts for all active providers."""
        return [p.public_info() for p in self.list_providers(include_templates=include_templates)]

    @staticmethod
    def _is_template(provider: CourseProvider) -> bool:
        return bool(
            provider.manifest.get("template") is True
            or provider.provider_id == "template_university"
        )


provider_registry = ProviderRegistry()


def get_provider(provider_id: str, *, include_templates: bool = False) -> CourseProvider | None:
    return provider_registry.get_provider(provider_id, include_templates=include_templates)


def list_providers(*, include_templates: bool = False) -> list[CourseProvider]:
    return provider_registry.list_providers(include_templates=include_templates)


def register_provider(provider: CourseProvider) -> CourseProvider:
    return provider_registry.register_provider(provider)


__all__ = [
    "IMPORT_MODES",
    "AuthIdentity",
    "AuthStatus",
    "CourseCatalogItem",
    "CourseProvider",
    "LessonGroupItem",
    "LessonMediaManifest",
    "MediaTrackSpec",
    "ProviderError",
    "ProviderLoginRequired",
    "ProviderRegistry",
    "ProviderVerificationRequired",
    "get_provider",
    "list_providers",
    "private_json",
    "provider_registry",
    "register_provider",
]
