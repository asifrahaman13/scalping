"""
Config loader utilities.

We keep configuration split into:
- configs/shared.yaml
- configs/service_a.yaml
- configs/service_b.yaml
- configs/service_c.yaml

Each service loads its own file and deep-merges it on top of shared.yaml.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import yaml


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    """Deep-merge dictionaries (override wins)."""
    out: Dict[str, Any] = dict(base)
    for k, v in (override or {}).items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _load_yaml_file(path: Path) -> Dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        if not isinstance(data, dict):
            raise ValueError("YAML root must be a mapping/object")
        return data
    except Exception as e:
        raise ValueError(f"Failed to load config from {path}: {e}") from e


def load_config(config_path: str) -> Dict[str, Any]:
    """
    Load configuration.

    If `config_path` lives next to a `shared.yaml`, deep-merge shared.yaml + config_path.
    Otherwise, load config_path as a standalone config (legacy mode).
    """
    p = Path(config_path).expanduser().resolve()
    if not p.exists():
        raise ValueError(f"Config file not found: {p}")

    shared_path = p.parent / "shared.yaml"
    if p.name != "shared.yaml" and shared_path.exists():
        shared = _load_yaml_file(shared_path)
        svc = _load_yaml_file(p)
        return _deep_merge(shared, svc)

    return _load_yaml_file(p)
