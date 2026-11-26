"""File locations. Everything lives inside the project folder so it is easy to back up or delete."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

ROOT = Path(os.environ.get("SP2YT_HOME", Path.cwd()))
DATA = ROOT / "data"          # exported library, matches, transfer state, reports
SECRETS = ROOT / ".secrets"   # tokens / cookies — never commit

LIBRARY = DATA / "spotify_library.json"
MATCHES = DATA / "matches.json"
STATE = DATA / "transfer_state.json"
REVIEW_CSV = DATA / "review.csv"
REPORT = DATA / "verification_report.md"

SPOTIFY_TOKEN = SECRETS / "spotify_token.json"
YTM_BROWSER_AUTH = SECRETS / "browser.json"
YTM_OAUTH_AUTH = SECRETS / "oauth.json"


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: Any) -> None:
    """Atomic write so an interrupted run never leaves a half-written state file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    if path.parent == SECRETS:
        os.chmod(path, 0o600)
