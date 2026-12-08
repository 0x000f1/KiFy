from pathlib import Path
import re
from typing import Any, Dict, Optional

try:
    import yaml as _yaml
except ImportError:
    _yaml = None


def _parse_simple_yaml(text: str) -> Dict[str, Any]:
    """Fallback parser for flat/1-level-nested YAML datasheet files."""
    data: Dict[str, Any] = {}
    cur_section = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        k, _, v = line.strip().partition(":")
        v = v.strip()
        if indent == 0:
            if not v:
                cur_section = {}
                data[k] = cur_section
            else:
                cur_section = None
                data[k] = _parse_val(v)
        elif cur_section is not None:
            cur_section[k] = _parse_val(v)
    return data


def _parse_val(v: str) -> Any:
    if v.startswith("[") and v.endswith("]"):
        items = [x.strip().strip('"').strip("'") for x in v[1:-1].split(",") if x.strip()]
        return items
    if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
        return v[1:-1]
    try:
        return float(v)
    except ValueError:
        return v


class DatasheetDB:
    """Optional YAML override database for hidden IC parameters not stored in KiCad."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.specs: Dict[str, Dict[str, Any]] = {}
        self.load_folder(folder)

    def load_folder(self, folder: Path) -> None:
        self.specs.clear()
        if not folder.exists():
            return
        for path in sorted(folder.glob("*.yaml")):
            text = path.read_text(encoding="utf-8")
            data = (_yaml.safe_load(text) if _yaml else _parse_simple_yaml(text)) or {}
            if "part" in data:
                self.specs[data["part"]] = data

    def match(self, value: str) -> Optional[Dict[str, Any]]:
        for spec in self.specs.values():
            pattern = spec.get("match_regex")
            if pattern and re.search(pattern, value, re.IGNORECASE):
                return spec
        return None
