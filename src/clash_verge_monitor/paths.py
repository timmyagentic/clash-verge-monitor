"""Optional sample-time configuration context, separate from observed chains."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path


class Profile:
    def __init__(self, path: Path):
        self.path = path
        self.stamp = None
        self.paths: dict[str, tuple[str, str]] = {}
        self.load = json.loads
        self.errors = (ValueError, OSError, RecursionError, OverflowError)
        if path.suffix.lower() != ".json":
            try:
                import yaml
            except ImportError:
                raise ValueError("YAML profiles require PyYAML in the sampler interpreter") from None
            self.load = yaml.safe_load
            self.errors += (yaml.YAMLError,)

    def snapshot(self) -> dict[str, tuple[str, str]]:
        try:
            stat = self.path.stat()
            stamp = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
            if stamp != self.stamp:
                self.paths = self._parse(self.load(self.path.read_text(encoding="utf-8")))
                self.stamp = stamp
        except self.errors:
            # An invalid or missing file must never reuse the previous mapping.
            self.paths = {}
            self.stamp = None
        return self.paths

    @staticmethod
    def _parse(document: object) -> dict[str, tuple[str, str]]:
        if not isinstance(document, dict) or not isinstance(document.get("proxies"), list):
            return {}
        hops = {}
        for node in document["proxies"]:
            if not isinstance(node, dict):
                return {}
            name = node.get("name")
            if not isinstance(name, str) or not name or name in hops or len(name) > 512:
                return {}
            hop = node.get("dialer-proxy")
            if hop is not None and not isinstance(hop, str):
                return {}
            hops[name] = hop
        revision = hashlib.sha256(json.dumps(hops, sort_keys=True).encode()).hexdigest()[:24]
        paths = {}
        for name, hop in hops.items():
            if not hop:
                continue
            chain = [name]
            while hop and hop in hops and hop not in chain and len(chain) < 8:
                chain.append(hop)
                hop = hops[hop]
            if not hop:
                paths[name] = (revision, json.dumps(chain[::-1], ensure_ascii=False))
        return paths
