#!/usr/bin/env python3
"""De-sensitized live-host vs repository drift checker for google-meet-assistant (windows-pro).

Compares live host files & configuration structure against editions/windows-pro/manifest.yaml
and editions/windows-pro/src/ without printing or saving secrets, MIDs, emails, or real URLs.

Usage:
  python scripts/export_live_state.py --shared-dir "<OPENBOT_SHARED_DIR>\\google_meet_assistant"
  python scripts/export_live_state.py --shared-dir "..." --word-src "<NOTES_ROOT>\\_tools\\src\\MeetNotesToWord.cs" --out live_state_snapshot.json
  python scripts/export_live_state.py --shared-dir "..." --openbot-snapshot openbot_export.json --fail-on-drift

Optional --openbot-snapshot JSON format (collected via sanctioned OpenBot MCP tools):
  {
    "agents": [
      {"name": "Meet助理｜系統維護", "provider": "claude", "model": "claude-opus-5-5", "backup_models": ["codex/gpt-6.3-astra", ...]}
    ],
    "routines": [{"owner_name": "...", "name": "...", "active": true}]
  }
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
EDITION_DIR = ROOT / "editions" / "windows-pro"
MANIFEST_PATH = EDITION_DIR / "manifest.yaml"
TEMPLATE_CONFIG_PATH = EDITION_DIR / "templates" / "meet_config.example.json"
SRC_CORE_DIR = EDITION_DIR / "src" / "google_meet_assistant"

CODE_EXTS = {".py", ".ps1", ".js", ".cmd"}


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def flatten_keys(obj: Any, prefix: str = "") -> set[str]:
    keys: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            full = f"{prefix}.{k}" if prefix else str(k)
            keys.add(full)
            if isinstance(v, dict):
                keys |= flatten_keys(v, full)
    return keys


def compare_core_scripts(shared_dir: Path) -> dict[str, Any]:
    repo_files = {p.name: p for p in sorted(SRC_CORE_DIR.iterdir()) if p.is_file()}
    live_files = {
        p.name: p
        for p in sorted(shared_dir.iterdir())
        if p.is_file() and p.suffix.lower() in CODE_EXTS
    } if shared_dir.is_dir() else {}

    missing_on_live = sorted(set(repo_files) - set(live_files))
    extra_on_live = sorted(set(live_files) - set(repo_files))
    modified_vs_repo: list[dict[str, Any]] = []
    identical_count = 0

    for name in sorted(set(repo_files) & set(live_files)):
        r_hash = sha256_file(repo_files[name])
        l_hash = sha256_file(live_files[name])
        if r_hash == l_hash:
            identical_count += 1
        else:
            modified_vs_repo.append({
                "file": name,
                "repo_sha16": r_hash,
                "live_sha16": l_hash,
                "live_mtime": datetime.fromtimestamp(live_files[name].stat().st_mtime, tz=timezone.utc).isoformat(),
                "note": "differs from de-sensitized repo copy (expected if live script still holds local fallbacks or newer edits)",
            })

    return {
        "repo_core_count": len(repo_files),
        "live_code_count": len(live_files),
        "identical_count": identical_count,
        "missing_on_live": missing_on_live,
        "extra_on_live": extra_on_live,
        "modified_vs_repo": modified_vs_repo,
    }


def compare_meet_config(shared_dir: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    live_cfg_path = shared_dir / "meet_config.json"
    if not live_cfg_path.is_file():
        return {"present": False, "error": "meet_config.json not found"}

    live_cfg = json.loads(live_cfg_path.read_text(encoding="utf-8-sig"))
    tpl_cfg = json.loads(TEMPLATE_CONFIG_PATH.read_text(encoding="utf-8"))

    # Ignore dynamic map keys under line_commanders (user MIDs) when comparing key structure
    def strip_dynamic(d: dict[str, Any]) -> dict[str, Any]:
        out = dict(d)
        if "line_commanders" in out:
            out["line_commanders"] = {}
        return out

    live_keys = flatten_keys(strip_dynamic(live_cfg))
    tpl_keys = flatten_keys(strip_dynamic(tpl_cfg))

    sla = manifest.get("sla_and_timing") or {}
    watcher = live_cfg.get("watcher") or {}
    timing_diffs: list[dict[str, Any]] = []
    timing_map = [
        ("watcher.poll_interval_s", watcher.get("poll_interval_s"), sla.get("lobby_poll_interval_s")),
        ("watcher.in_meeting_poll_s", watcher.get("in_meeting_poll_s"), sla.get("in_meeting_poll_s")),
        ("watcher.min_humans_to_start", watcher.get("min_humans_to_start"), sla.get("min_humans_to_start")),
        ("watcher.min_humans_to_stay", watcher.get("min_humans_to_stay"), sla.get("min_humans_to_stay")),
        ("watcher.join_grace_seconds", watcher.get("join_grace_seconds"), sla.get("join_grace_seconds")),
        ("watcher.presence_stale_seconds", watcher.get("presence_stale_seconds"), sla.get("presence_stale_seconds")),
        ("watcher.rejoin_cooldown_seconds", watcher.get("rejoin_cooldown_seconds"), sla.get("rejoin_cooldown_seconds")),
        ("watcher.ending_timeout_seconds", watcher.get("ending_timeout_seconds"), sla.get("ending_timeout_seconds")),
        ("watcher.start_cooldown_seconds", watcher.get("start_cooldown_seconds"), sla.get("start_cooldown_seconds")),
        ("watcher.end_cooldown_seconds", watcher.get("end_cooldown_seconds"), sla.get("end_cooldown_seconds")),
        ("watcher.word_export_interval_s", watcher.get("word_export_interval_s"), sla.get("word_export_interval_s")),
        ("watcher.auth_retry_seconds", watcher.get("auth_retry_seconds"), sla.get("auth_retry_seconds")),
    ]
    for field, live_val, manifest_val in timing_map:
        if live_val != manifest_val:
            timing_diffs.append({"field": field, "live": live_val, "manifest": manifest_val})

    return {
        "present": True,
        "has_utf8_bom": live_cfg_path.read_bytes().startswith(b"\xef\xbb\xbf"),
        "missing_keys_vs_template": sorted(tpl_keys - live_keys),
        "extra_keys_vs_template": sorted(live_keys - tpl_keys),
        "timing_diffs_vs_manifest": timing_diffs,
    }


def compare_openbot_snapshot(snapshot_path: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    snap = json.loads(snapshot_path.read_text(encoding="utf-8-sig"))
    pool = {m["key"]: f"{m['provider']}/{m['model']}" for m in ((manifest.get("strong_model_pool") or {}).get("models") or [])}
    live_by_name = {a.get("name"): a for a in (snap.get("agents") or []) if isinstance(a, dict)}

    missing_agents: list[str] = []
    model_diffs: list[dict[str, Any]] = []
    for ag in manifest.get("agents") or []:
        name = ag["name"]
        live = live_by_name.get(name)
        if not live:
            missing_agents.append(ag["key"])
            continue
        expected = pool.get(ag.get("model_key", ""))
        actual = f"{live.get('provider')}/{live.get('model')}"
        if expected and actual != expected:
            model_diffs.append({"agent_key": ag["key"], "expected": expected, "live": actual})

    return {
        "checked": True,
        "missing_agents": missing_agents,
        "model_diffs": model_diffs,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Compare live google_meet_assistant state against repo manifest/src.")
    ap.add_argument("--shared-dir", required=True, help="Path to <OPENBOT_SHARED_DIR>\\google_meet_assistant")
    ap.add_argument("--word-src", help="Optional path to live MeetNotesToWord.cs")
    ap.add_argument("--openbot-snapshot", help="Optional JSON snapshot exported via OpenBot MCP tools")
    ap.add_argument("--out", help="Write de-sensitized report JSON to this path")
    ap.add_argument("--fail-on-drift", action="store_true", help="Exit 2 when structural drift is detected")
    args = ap.parse_args()

    try:
        import yaml  # type: ignore
    except ImportError:
        print("ERROR: PyYAML is required (pip install pyyaml)", file=sys.stderr)
        return 1

    manifest = yaml.safe_load(MANIFEST_PATH.read_text(encoding="utf-8"))
    shared_dir = Path(args.shared_dir)

    report: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "edition": manifest.get("edition"),
        "manifest_schema_version": manifest.get("schema_version"),
        "core_scripts": compare_core_scripts(shared_dir),
        "meet_config": compare_meet_config(shared_dir, manifest),
    }

    if args.word_src:
        live_cs = Path(args.word_src)
        repo_cs = EDITION_DIR / "src" / "word_exporter" / "MeetNotesToWord.cs"
        report["word_exporter_cs"] = {
            "live_exists": live_cs.is_file(),
            "identical": live_cs.is_file() and sha256_file(live_cs) == sha256_file(repo_cs),
        }

    if args.openbot_snapshot:
        report["openbot_agents"] = compare_openbot_snapshot(Path(args.openbot_snapshot), manifest)

    has_structural_drift = bool(
        report["core_scripts"]["missing_on_live"]
        or report["core_scripts"]["extra_on_live"]
        or report["meet_config"].get("timing_diffs_vs_manifest")
        or report["meet_config"].get("has_utf8_bom")
        or (report.get("word_exporter_cs") and not report["word_exporter_cs"]["identical"])
        or (report.get("openbot_agents") and (report["openbot_agents"]["missing_agents"] or report["openbot_agents"]["model_diffs"]))
    )
    report["has_structural_drift"] = has_structural_drift

    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)

    if args.fail_on_drift and has_structural_drift:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
