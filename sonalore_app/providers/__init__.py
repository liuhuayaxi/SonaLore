"""Pluggable Course & Video Source Provider Registry for SonaLore."""
from __future__ import annotations

import importlib
import importlib.util
import json
import logging
from pathlib import Path
from typing import Any

from ..paths import PRIVATE_ROOT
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
from .custom_source import (
    RESOLVER_TYPES,
    CustomSourceProvider,
    build_manifest_from_spec,
    normalize_custom_provider_spec,
)

PROVIDERS_DIR = Path(__file__).resolve().parent
_PREFERRED_ORDER = ("njupt_smartclass", "bilibili")
_BUILTIN_IDS = frozenset({"njupt_smartclass", "bilibili", "template_university"})


class ProviderRegistry:
    """Discovers and manages built-in, external plugin, and user-defined custom providers."""

    def __init__(
        self,
        root: Path | None = None,
        *,
        settings_path: Path | None = None,
        plugins_dir: Path | None = None,
    ) -> None:
        self.root = Path(root) if root is not None else PROVIDERS_DIR
        self._settings_path_override = Path(settings_path) if settings_path is not None else None
        self._plugins_dir_override = Path(plugins_dir) if plugins_dir is not None else None
        self._providers: dict[str, CourseProvider] = {}
        self._manifests: dict[str, dict[str, Any]] = {}
        self._intrinsic_default_modes: dict[str, str] = {}

    @property
    def settings_path(self) -> Path:
        if self._settings_path_override is not None:
            return self._settings_path_override
        return PRIVATE_ROOT / "providers" / "registry-settings.json"

    @property
    def plugins_dir(self) -> Path:
        if self._plugins_dir_override is not None:
            return self._plugins_dir_override
        return PRIVATE_ROOT / "providers" / "plugins"

    # ---- Registry Settings Persistence ----

    def get_settings(self) -> dict[str, Any]:
        """Load provider registry settings from PRIVATE_ROOT/providers/registry-settings.json."""
        raw: dict[str, Any] = {}
        path = self.settings_path
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    raw = loaded
            except (OSError, ValueError):
                raw = {}

        enabled_raw = raw.get("enabled")
        enabled: dict[str, bool] = {}
        if isinstance(enabled_raw, dict):
            for k, v in enabled_raw.items():
                if k:
                    enabled[str(k)] = bool(v)

        order_raw = raw.get("order")
        order: list[str] = []
        if isinstance(order_raw, list):
            for item in order_raw:
                s = str(item or "").strip()
                if s and s not in order:
                    order.append(s)

        modes_raw = raw.get("default_modes")
        default_modes: dict[str, str] = {}
        if isinstance(modes_raw, dict):
            for k, v in modes_raw.items():
                k_str = str(k or "").strip()
                v_str = str(v or "").strip()
                if k_str and v_str in IMPORT_MODES:
                    default_modes[k_str] = v_str

        custom_raw = raw.get("custom_providers")
        custom_providers: list[dict[str, Any]] = []
        if isinstance(custom_raw, list):
            for item in custom_raw:
                if isinstance(item, dict) and item.get("id") and item.get("name"):
                    try:
                        custom_providers.append(normalize_custom_provider_spec(item))
                    except ValueError:
                        continue

        return {
            "enabled": enabled,
            "order": order,
            "default_modes": default_modes,
            "custom_providers": custom_providers,
        }

    def save_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Validate and persist provider registry settings (`enabled`, `order`, `default_modes`)."""
        if not isinstance(payload, dict):
            raise ValueError("设置内容必须为 JSON 对象")

        current = self.get_settings()

        if "enabled" in payload:
            raw_enabled = payload["enabled"]
            if not isinstance(raw_enabled, dict):
                raise ValueError("enabled 必须为映射对象")
            new_enabled = dict(current["enabled"])
            for k, v in raw_enabled.items():
                k_str = str(k or "").strip()
                if k_str:
                    new_enabled[k_str] = bool(v)
            current["enabled"] = new_enabled

        if "order" in payload:
            raw_order = payload["order"]
            if not isinstance(raw_order, list):
                raise ValueError("order 必须为列表")
            new_order: list[str] = []
            for item in raw_order:
                s = str(item or "").strip()
                if s and s not in new_order:
                    new_order.append(s)
            current["order"] = new_order

        if "default_modes" in payload:
            raw_modes = payload["default_modes"]
            if not isinstance(raw_modes, dict):
                raise ValueError("default_modes 必须为映射对象")
            new_modes = dict(current["default_modes"])
            for k, v in raw_modes.items():
                k_str = str(k or "").strip()
                if not k_str:
                    continue
                if v is None or v == "":
                    new_modes.pop(k_str, None)
                    continue
                v_str = str(v).strip()
                if v_str not in IMPORT_MODES:
                    raise ValueError(f"无效的导入模式: {v_str!r}")
                new_modes[k_str] = v_str
            current["default_modes"] = new_modes

        if "custom_providers" in payload:
            raw_custom = payload["custom_providers"]
            if not isinstance(raw_custom, list):
                raise ValueError("custom_providers 必须为列表")
            normalized_list: list[dict[str, Any]] = []
            seen_ids: set[str] = set()
            for item in raw_custom:
                norm = normalize_custom_provider_spec(item)
                if norm["id"] in _BUILTIN_IDS:
                    raise ValueError(f"自定义来源 ID 不能与内置插件冲突: {norm['id']}")
                if norm["id"] not in seen_ids:
                    seen_ids.add(norm["id"])
                    normalized_list.append(norm)
            current["custom_providers"] = normalized_list

        # Sync custom_providers' enabled flag with current["enabled"]
        for cspec in current["custom_providers"]:
            cid = cspec["id"]
            if cid in current["enabled"]:
                cspec["enabled"] = bool(current["enabled"][cid])

        private_json(self.settings_path, current)
        self._sync_custom_and_settings(current)
        return current

    def upsert_custom_provider(self, spec: dict[str, Any]) -> dict[str, Any]:
        """Create or update a user-defined custom video/course source provider."""
        if not isinstance(spec, dict):
            raise ValueError("自定义来源配置必须为 JSON 对象")

        normalized = normalize_custom_provider_spec(spec)
        pid = normalized["id"]
        self._load_directory_plugins(self.root, source="builtin", force=False)
        if pid in _BUILTIN_IDS or (
            pid in self._providers and getattr(self._providers[pid], "_source", "") == "builtin"
        ):
            raise ValueError(f"不能覆盖内置课程来源插件: {pid}")

        settings = self.get_settings()
        custom_list = list(settings["custom_providers"])
        replaced = False
        for idx, existing in enumerate(custom_list):
            if existing.get("id") == pid:
                custom_list[idx] = normalized
                replaced = True
                break
        if not replaced:
            custom_list.append(normalized)

        settings["custom_providers"] = custom_list
        settings["enabled"][pid] = bool(normalized.get("enabled", True))
        if "default_import_mode" in spec and normalized["default_import_mode"] in IMPORT_MODES:
            settings["default_modes"][pid] = normalized["default_import_mode"]

        private_json(self.settings_path, settings)

        # Instantiate and persist optional cookie in provider's credentials.json
        provider = CustomSourceProvider(spec=spec)
        self._providers[pid] = provider
        self._manifests[pid] = dict(provider.manifest)
        self._intrinsic_default_modes[pid] = normalized["default_import_mode"]
        self._apply_mode_overrides(settings)
        return self._admin_info_for(provider, settings)

    def delete_custom_provider(self, provider_id: str) -> bool:
        """Delete a user-defined custom provider and its saved credentials."""
        pid = str(provider_id or "").strip()
        if not pid:
            return False
        if pid in _BUILTIN_IDS:
            raise ValueError(f"内置课程来源插件不可删除: {pid}")

        settings = self.get_settings()
        before_len = len(settings["custom_providers"])
        settings["custom_providers"] = [
            item for item in settings["custom_providers"] if item.get("id") != pid
        ]
        removed_from_settings = len(settings["custom_providers"]) < before_len

        existing_provider = self._providers.get(pid)
        is_custom_instance = bool(existing_provider and getattr(existing_provider, "_is_custom", False))
        if not removed_from_settings and not is_custom_instance:
            return False

        settings["enabled"].pop(pid, None)
        settings["default_modes"].pop(pid, None)
        if pid in settings["order"]:
            settings["order"] = [x for x in settings["order"] if x != pid]
        private_json(self.settings_path, settings)

        if existing_provider is not None:
            try:
                existing_provider.forget_account()
            except Exception:
                pass
        self._providers.pop(pid, None)
        self._manifests.pop(pid, None)
        self._intrinsic_default_modes.pop(pid, None)
        return True

    def is_enabled(self, provider_id: str, settings: dict[str, Any] | None = None) -> bool:
        cfg = settings if settings is not None else self.get_settings()
        return bool(cfg["enabled"].get(provider_id, True))

    # ---- Plugin & Custom Source Discovery ----

    def _iter_manifest_paths(self, base_dir: Path) -> list[Path]:
        if not base_dir.is_dir():
            return []
        found: dict[str, Path] = {}
        try:
            for p in sorted(base_dir.glob("*/manifest.json")):
                found[str(p)] = p
        except OSError:
            pass
        try:
            for child in sorted(base_dir.iterdir()):
                if child.is_dir():
                    mpath = child / "manifest.json"
                    if mpath.exists():
                        found[str(mpath)] = mpath
        except OSError:
            pass
        return [found[k] for k in sorted(found)]

    def _load_directory_plugins(self, base_dir: Path, *, source: str, force: bool = False) -> None:
        for manifest_path in self._iter_manifest_paths(base_dir):
            folder = manifest_path.parent
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                logging.warning("Skipping invalid provider manifest %s: %s", manifest_path, exc)
                continue
            if not isinstance(manifest, dict) or not manifest.get("id"):
                continue
            provider_id = str(manifest["id"])
            # Built-in plugins cannot be shadowed by external plugins
            if source != "builtin" and (
                provider_id in _BUILTIN_IDS
                or (
                    provider_id in self._providers
                    and getattr(self._providers[provider_id], "_source", "") == "builtin"
                )
            ):
                continue
            self._manifests[provider_id] = manifest
            if provider_id in self._providers and not force:
                continue
            entrypoint = str(manifest.get("entrypoint") or "provider:Provider")
            module_name, _, class_name = entrypoint.partition(":")
            module_name = module_name.strip() or "provider"
            class_name = class_name.strip() or "Provider"
            try:
                if base_dir == PROVIDERS_DIR:
                    pkg = f"{__package__}.{folder.name}.{module_name}"
                    mod = importlib.import_module(pkg)
                else:
                    spec = importlib.util.spec_from_file_location(
                        f"sonalore_provider_{source}_{folder.name}_{module_name}",
                        folder / f"{module_name}.py",
                    )
                    if spec is None or spec.loader is None:
                        continue
                    mod = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(mod)
                cls = getattr(mod, class_name)
                instance = cls(manifest=manifest)
                instance._source = source  # type: ignore[attr-defined]
                instance._is_custom = False  # type: ignore[attr-defined]
                self._intrinsic_default_modes[provider_id] = instance.default_import_mode
                self._providers[provider_id] = instance
            except Exception as exc:
                logging.warning("Could not load provider %s (%s): %s", provider_id, manifest_path, exc)

    def _sync_custom_and_settings(self, settings: dict[str, Any] | None = None) -> None:
        cfg = settings if settings is not None else self.get_settings()
        custom_specs = {item["id"]: item for item in cfg.get("custom_providers", [])}

        # Remove stale custom providers that were deleted from settings
        stale_ids = [
            pid
            for pid, p in list(self._providers.items())
            if getattr(p, "_is_custom", False) and pid not in custom_specs
        ]
        for pid in stale_ids:
            self._providers.pop(pid, None)
            self._manifests.pop(pid, None)
            self._intrinsic_default_modes.pop(pid, None)

        # Add or update configured custom providers
        for pid, cspec in custom_specs.items():
            if pid in _BUILTIN_IDS:
                continue
            existing = self._providers.get(pid)
            if isinstance(existing, CustomSourceProvider):
                # Preserve injected transport/http_client/command_runner if already registered in tests
                provider = CustomSourceProvider(
                    spec=cspec,
                    state_dir=existing.state_dir,
                    http_client=existing._http_client,
                    transport=existing._transport,
                    command_runner=existing._command_runner,
                )
            else:
                provider = CustomSourceProvider(spec=cspec)
            self._providers[pid] = provider
            self._manifests[pid] = dict(provider.manifest)
            self._intrinsic_default_modes[pid] = cspec.get("default_import_mode") or "video_direct_no_asr"

        self._apply_mode_overrides(cfg)

    def _apply_mode_overrides(self, settings: dict[str, Any]) -> None:
        default_modes = settings.get("default_modes") or {}
        for pid, provider in self._providers.items():
            intrinsic = self._intrinsic_default_modes.get(pid) or provider.default_import_mode
            override = default_modes.get(pid)
            target_mode = (
                override
                if (override in IMPORT_MODES and override in provider.supported_import_modes)
                else intrinsic
            )
            caps = dict(provider.manifest.get("capabilities") or {})
            caps["default_import_mode"] = target_mode
            provider.manifest["capabilities"] = caps

    def discover(self, *, force: bool = False) -> None:
        """Scan built-in folders, external user plugin folders, and custom source definitions."""
        if force:
            self._providers.clear()
            self._manifests.clear()
            self._intrinsic_default_modes.clear()
        self._load_directory_plugins(self.root, source="builtin", force=force)
        self._load_directory_plugins(self.plugins_dir, source="external_plugin", force=force)
        self._sync_custom_and_settings()

    def register_provider(self, provider: CourseProvider) -> CourseProvider:
        """Register or replace a provider instance directly (useful for tests or runtime plugins)."""
        pid = provider.provider_id
        if not pid:
            raise ValueError("Provider must have a non-empty provider_id")
        if not hasattr(provider, "_source"):
            provider._source = "custom" if getattr(provider, "_is_custom", False) else "builtin"  # type: ignore[attr-defined]
        self._providers[pid] = provider
        self._manifests[pid] = dict(provider.manifest)
        self._intrinsic_default_modes[pid] = provider.default_import_mode
        return provider

    def get_provider(
        self,
        provider_id: str,
        *,
        include_templates: bool = False,
    ) -> CourseProvider | None:
        """Retrieve a loaded provider by ID, discovering newly added folders/configs if needed."""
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

    def _sort_providers(
        self,
        items: list[CourseProvider],
        settings: dict[str, Any],
    ) -> list[CourseProvider]:
        user_order = settings.get("order") or []

        def sort_key(p: CourseProvider) -> tuple[int, int, str]:
            pid = p.provider_id
            if pid in user_order:
                user_rank = user_order.index(pid)
            else:
                user_rank = len(user_order)
            try:
                pref_rank = _PREFERRED_ORDER.index(pid)
            except ValueError:
                pref_rank = len(_PREFERRED_ORDER)
            return (user_rank, pref_rank, pid)

        return sorted(items, key=sort_key)

    def list_providers(
        self,
        *,
        include_templates: bool = False,
        include_disabled: bool = False,
    ) -> list[CourseProvider]:
        """Return active providers in user-configured display order."""
        self.discover()
        settings = self.get_settings()
        items = [
            p
            for p in self._providers.values()
            if (include_templates or not self._is_template(p))
            and (include_disabled or self.is_enabled(p.provider_id, settings))
        ]
        return self._sort_providers(items, settings)

    def list_public_info(
        self,
        *,
        include_templates: bool = False,
        include_disabled: bool = False,
    ) -> list[dict[str, Any]]:
        """Return serializable metadata dicts for active providers."""
        return [
            p.public_info()
            for p in self.list_providers(
                include_templates=include_templates,
                include_disabled=include_disabled,
            )
        ]

    def _admin_info_for(self, provider: CourseProvider, settings: dict[str, Any]) -> dict[str, Any]:
        info = dict(provider.public_info())
        pid = provider.provider_id
        source = str(getattr(provider, "_source", "builtin") or "builtin")
        is_custom = bool(getattr(provider, "_is_custom", False))
        info.update(
            enabled=self.is_enabled(pid, settings),
            builtin=(source == "builtin" and not is_custom),
            custom=is_custom,
            source=source,
            default_import_mode=provider.default_import_mode,
        )
        if hasattr(provider, "public_spec"):
            info["custom_spec"] = provider.public_spec()
        return info

    def list_all_providers_admin(self, *, include_templates: bool = False) -> list[dict[str, Any]]:
        """Return all providers (including disabled ones) with administrative status fields."""
        self.discover()
        settings = self.get_settings()
        providers = self.list_providers(include_templates=include_templates, include_disabled=True)
        return [self._admin_info_for(p, settings) for p in providers]

    @staticmethod
    def _is_template(provider: CourseProvider) -> bool:
        return bool(
            provider.manifest.get("template") is True
            or provider.provider_id == "template_university"
        )


provider_registry = ProviderRegistry()


def get_provider(provider_id: str, *, include_templates: bool = False) -> CourseProvider | None:
    return provider_registry.get_provider(provider_id, include_templates=include_templates)


def list_providers(
    *,
    include_templates: bool = False,
    include_disabled: bool = False,
) -> list[CourseProvider]:
    return provider_registry.list_providers(
        include_templates=include_templates,
        include_disabled=include_disabled,
    )


def register_provider(provider: CourseProvider) -> CourseProvider:
    return provider_registry.register_provider(provider)


__all__ = [
    "IMPORT_MODES",
    "RESOLVER_TYPES",
    "AuthIdentity",
    "AuthStatus",
    "CourseCatalogItem",
    "CourseProvider",
    "CustomSourceProvider",
    "LessonGroupItem",
    "LessonMediaManifest",
    "MediaTrackSpec",
    "ProviderError",
    "ProviderLoginRequired",
    "ProviderRegistry",
    "ProviderVerificationRequired",
    "build_manifest_from_spec",
    "get_provider",
    "list_providers",
    "normalize_custom_provider_spec",
    "private_json",
    "provider_registry",
    "register_provider",
]
