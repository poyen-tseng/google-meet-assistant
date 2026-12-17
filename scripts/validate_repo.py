#!/usr/bin/env python3
"""Repository guardrails for google-meet-assistant.

Checks:
1. Single-viewer HTML rule + pinned CDN versions in index.html.
2. Generic secret & PII leak scan (scans all tracked text files including this script)
   plus optional local untracked .local-denylist.txt / env EXTRA_DENYLIST and SHA-256 hash list.
3. JSON & YAML syntax + strict JSON Schema validation of every editions/*/manifest.yaml.
4. Cross-reference integrity:
   - agent model_key / backup_model_keys -> strong_model_pool
   - agent skill_keys & templates/skills/*.md -> skills (no orphan skills)
   - line_dispatch_whitelist agent_key -> agents
   - routines.yaml owner_agent_key & workflows.yaml agent_key / edges -> valid keys
   - source_tree.files bijection with editions/<ed>/src/** when in_repo=true
5. Strict {{PLACEHOLDER}} declaration & usage check per edition.
6. Single-source model ID check (model IDs in strong_model_pool must not scatter outside manifest.yaml).
7. Relative Markdown link & image existence.
8. Python AST syntax check + PowerShell UTF-8 BOM check on non-ASCII .ps1 files.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = ROOT / "schemas" / "edition-manifest.schema.json"

SKIP_DIRS = {".git", ".venv", "__pycache__", "node_modules", "generated_avatars"}
SKIP_FILES = {".local-denylist.txt", ".local-denylist-hashes.txt", "live_state_snapshot.json"}
TEXT_EXTS = {".md", ".yaml", ".yml", ".json", ".html", ".py", ".cmd", ".ps1", ".js", ".cs", ".svg", ".txt"}

# Generic structural leak detectors ONLY (no literal private names inside tracked code).
FORBIDDEN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Email address", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("Real Google Meet URL", re.compile(r"meet\.google\.com/([a-z]{3}-[a-z]{4}-[a-z]{3})\b")),
    ("LINE MID (33-char)", re.compile(r"\b[ucr][0-9a-f]{32}\b")),
    ("OpenBot webhook secret", re.compile(r"\bwhsec_[A-Za-z0-9_-]{8,}\b")),
    ("Live OpenBot webhook URL", re.compile(r"signal\.openbot\.run/v1/webhooks/[0-9a-f-]{8,}", re.I)),
    ("Live OpenBot agent UUID", re.compile(r"\bagent-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")),
    ("Hardcoded Windows user path", re.compile(r"[A-Za-z]:\\Users\\(?!Alice\\|{{)[A-Za-z0-9_.-]+")),
    ("Hardcoded local drive path", re.compile(r"(?<![A-Za-z0-9_])[DG]:\\(?!My Drive\\)[A-Za-z0-9_@\\\u4e00-\u9fff.-]+")),
    ("API key prefix", re.compile(r"\b(sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{20,})\b")),
]

ALLOWED_EMAIL_DOMAINS = {"example.com", "users.noreply.github.com"}
ALLOWED_DUMMY_MEET_CODES = {"abc-defg-hij", "klm-nopq-rst", "xxx-xxxx-xxx", "xxx-yyyy-zzz"}
ALLOWED_DUMMY_MIDS = {
    "c0123456789abcdef0123456789abcdef",
    "u0123456789abcdef0123456789abcdef",
    "uabcdef0123456789abcdef0123456789",
    "u99999999999999999999999999999999",
}

PLACEHOLDER_RE = re.compile(r"\{\{([A-Z][A-Z0-9_]*)\}\}")
MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
INLINE_CODE_RE = re.compile(r"`[^`]*`")
CDN_UNPINNED_RE = re.compile(r"cdn\.jsdelivr\.net/npm/([^/@\"'\s]+)@(\d+)(?=/|$)")


def iter_files() -> list[Path]:
    files: list[Path] = []
    for p in ROOT.rglob("*"):
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        if p.is_file() and p.name not in SKIP_FILES:
            files.append(p)
    return sorted(files)


def load_external_denylists() -> tuple[list[str], set[str]]:
    terms: list[str] = []
    hashes: set[str] = set()

    local_terms = ROOT / ".local-denylist.txt"
    if local_terms.is_file():
        for raw in local_terms.read_text(encoding="utf-8-sig").splitlines():
            t = raw.strip()
            if t and not t.startswith("#"):
                terms.append(t)

    env_terms = os.environ.get("EXTRA_DENYLIST", "")
    for raw in re.split(r"[\r\n;]+", env_terms):
        t = raw.strip()
        if t:
            terms.append(t)

    local_hashes = ROOT / ".local-denylist-hashes.txt"
    if local_hashes.is_file():
        for raw in local_hashes.read_text(encoding="utf-8-sig").splitlines():
            h = raw.strip().lower()
            if re.fullmatch(r"[0-9a-f]{64}", h):
                hashes.add(h)

    env_hashes = os.environ.get("EXTRA_DENYLIST_HASHES", "")
    for raw in re.split(r"[\r\n,; ]+", env_hashes):
        h = raw.strip().lower()
        if re.fullmatch(r"[0-9a-f]{64}", h):
            hashes.add(h)

    return terms, hashes


def check_html_and_cdn(files: list[Path], errors: list[str]) -> None:
    html_files = [p for p in files if p.suffix.lower() in {".html", ".htm"}]
    for p in html_files:
        rel = p.relative_to(ROOT).as_posix()
        if rel != "index.html":
            errors.append(f"[SSOT] Extra hand-written HTML forbidden: {rel}")
            continue
        text = p.read_text(encoding="utf-8")
        for m in CDN_UNPINNED_RE.finditer(text):
            errors.append(f"[CDN] Unpinned major-only CDN version in {rel}: {m.group(1)}@{m.group(2)}")


def check_secrets(files: list[Path], errors: list[str]) -> None:
    extra_terms, extra_hashes = load_external_denylists()
    extra_patterns = [(t, re.compile(re.escape(t), re.I)) for t in extra_terms]

    for p in files:
        if p.suffix.lower() not in TEXT_EXTS:
            continue
        rel = p.relative_to(ROOT).as_posix()
        text = p.read_text(encoding="utf-8", errors="replace")
        for line_no, line in enumerate(text.splitlines(), 1):
            for label, pat in FORBIDDEN_PATTERNS:
                for m in pat.finditer(line):
                    val = m.group(0)
                    if label == "Email address":
                        domain = val.split("@", 1)[-1].lower()
                        if domain in ALLOWED_EMAIL_DOMAINS:
                            continue
                    elif label == "Real Google Meet URL":
                        if m.group(1).lower() in ALLOWED_DUMMY_MEET_CODES:
                            continue
                    elif label == "LINE MID (33-char)":
                        if val.lower() in ALLOWED_DUMMY_MIDS:
                            continue
                    elif label == "Hardcoded local drive path" and rel == "scripts/validate_repo.py":
                        continue
                    errors.append(f"[SECRET] {label} in {rel}:{line_no} -> {val!r}")

            for term, pat in extra_patterns:
                if pat.search(line):
                    errors.append(f"[DENYLIST] External denylist term matched in {rel}:{line_no}")

            if extra_hashes:
                tokens = re.findall(r"[A-Za-z0-9\u4e00-\u9fff]+", line)
                candidates = set(t.lower() for t in tokens)
                for idx in range(len(tokens) - 1):
                    candidates.add(f"{tokens[idx]} {tokens[idx + 1]}".lower())
                    candidates.add(f"{tokens[idx]}{tokens[idx + 1]}".lower())
                for cand in candidates:
                    digest = hashlib.sha256(cand.encode("utf-8")).hexdigest()
                    if digest in extra_hashes:
                        errors.append(f"[DENYLIST-HASH] Matched denylist hash in {rel}:{line_no}")


def _validate_edition(manifest_path: Path, data: dict[str, Any], yaml_mod: Any, errors: list[str]) -> None:
    ed_dir = manifest_path.parent
    rel_m = manifest_path.relative_to(ROOT).as_posix()

    # 1. Template paths exist
    for t_key, t_val in (data.get("templates") or {}).items():
        target = (ed_dir / t_val).resolve()
        if not target.exists():
            errors.append(f"[MANIFEST] {rel_m} templates.{t_key} missing: {t_val}")

    # 1b. External git dependencies must pin exact 40-char commit SHA & match interactive_decisions
    ext_commits: dict[str, str] = {}
    for dep in data.get("external_dependencies") or []:
        if dep.get("kind") == "git_repo":
            sha = dep.get("commit") or ""
            if not re.fullmatch(r"[0-9a-f]{40}", sha):
                errors.append(
                    f"[PIN] {rel_m} external_dependencies.{dep.get('key')} (git_repo) must pin a 40-char commit SHA"
                )
            else:
                ext_commits[dep["key"]] = sha

    for dec in data.get("interactive_decisions") or []:
        opts = dec.get("options") or []
        opt_keys = {o["key"] for o in opts}
        default_opt = dec.get("default_option")
        if default_opt and default_opt not in opt_keys:
            errors.append(
                f"[DECISION] {rel_m} interactive_decisions.{dec.get('key')} default_option '{default_opt}' not in options"
            )
        for opt in opts:
            okey = opt["key"]
            if opt.get("repo") and opt.get("branch"):
                osha = opt.get("commit") or ""
                if not re.fullmatch(r"[0-9a-f]{40}", osha):
                    errors.append(
                        f"[PIN] {rel_m} interactive_decisions.{dec.get('key')}.{okey} has repo+branch without 40-char commit SHA"
                    )
                elif okey in ext_commits and ext_commits[okey] != osha:
                    errors.append(
                        f"[PIN] {rel_m} commit SHA mismatch for '{okey}': decision={osha} vs external_dependencies={ext_commits[okey]}"
                    )

    # 2. Strong model pool & agent key cross-references
    pool_models = ((data.get("strong_model_pool") or {}).get("models") or [])
    model_keys = {m["key"] for m in pool_models}
    literal_model_ids = [m["model"] for m in pool_models if m.get("model")]

    skills_list = data.get("skills") or []
    skill_by_key: dict[str, dict[str, Any]] = {}
    declared_skill_paths: set[str] = set()
    for sk in skills_list:
        k = sk["key"]
        if k in skill_by_key:
            errors.append(f"[MANIFEST] Duplicate skill key '{k}' in {rel_m}")
        skill_by_key[k] = sk
        tpath = ed_dir / sk["template"]
        if not tpath.is_file():
            errors.append(f"[MANIFEST] Skill '{k}' template missing: {sk['template']}")
        declared_skill_paths.add(Path(sk["template"]).as_posix())

    # Ensure every file in templates/skills/*.md is declared in manifest.yaml
    skills_dir = ed_dir / "templates" / "skills"
    if skills_dir.is_dir():
        for sk_file in sorted(skills_dir.glob("*.md")):
            rel_sk = sk_file.relative_to(ed_dir).as_posix()
            if rel_sk not in declared_skill_paths:
                errors.append(f"[SKILL] Undeclared skill template in {ed_dir.name}: {rel_sk}")

    agents = data.get("agents") or []
    agent_keys: set[str] = set()
    used_skill_keys: set[str] = set()
    for ag in agents:
        akey = ag["key"]
        if akey in agent_keys:
            errors.append(f"[MANIFEST] Duplicate agent key '{akey}' in {rel_m}")
        agent_keys.add(akey)

        if "model_key" in ag and ag["model_key"] not in model_keys:
            errors.append(f"[REF] Agent '{akey}' references unknown model_key '{ag['model_key']}'")
        for bk in ag.get("backup_model_keys") or []:
            if bk not in model_keys:
                errors.append(f"[REF] Agent '{akey}' references unknown backup_model_key '{bk}'")
        for sk in ag.get("skill_keys") or []:
            if sk not in skill_by_key:
                errors.append(f"[REF] Agent '{akey}' references unknown skill_key '{sk}'")
            else:
                used_skill_keys.add(sk)
        if "agents_md_template" in ag and not (ed_dir / ag["agents_md_template"]).is_file():
            errors.append(f"[MANIFEST] Agent '{akey}' missing agents_md_template: {ag['agents_md_template']}")
        av = ag.get("avatar") or {}
        if av.get("svg_preview") and not (ed_dir / av["svg_preview"]).is_file():
            errors.append(f"[MANIFEST] Agent '{akey}' missing avatar svg_preview: {av['svg_preview']}")
        for extra in ag.get("extra_workspace_files") or []:
            src_ref = extra.get("source", "")
            if src_ref and not (ed_dir / src_ref).is_file():
                errors.append(f"[MANIFEST] Agent '{akey}' missing extra_workspace_files source: {src_ref}")

    for k, sk in skill_by_key.items():
        if sk.get("scope") == "agent" and k not in used_skill_keys:
            errors.append(f"[SKILL] Orphan agent skill '{k}' in {rel_m} (not assigned to any agent)")

    # 3. line_dispatch_whitelist agent_key check
    for item in data.get("line_dispatch_whitelist") or []:
        if item["agent_key"] not in agent_keys:
            errors.append(f"[REF] line_dispatch_whitelist alias '{item['alias']}' -> unknown agent_key '{item['agent_key']}'")

    # 4. routines.yaml & workflows.yaml agent_key + edge checks
    routines_rel = (data.get("templates") or {}).get("routines")
    if routines_rel and (ed_dir / routines_rel).is_file():
        rdata = yaml_mod.safe_load((ed_dir / routines_rel).read_text(encoding="utf-8")) or {}
        for section in ("scheduled_routines", "webhook_routines"):
            for r in rdata.get(section) or []:
                oak = r.get("owner_agent_key")
                if oak not in agent_keys:
                    errors.append(f"[REF] {routines_rel} routine '{r.get('key')}' -> unknown owner_agent_key '{oak}'")

    wf_rel = (data.get("templates") or {}).get("workflows")
    if wf_rel and (ed_dir / wf_rel).is_file():
        wdata = yaml_mod.safe_load((ed_dir / wf_rel).read_text(encoding="utf-8")) or {}
        for wf in wdata.get("workflows") or []:
            node_ids = {n["id"] for n in (wf.get("nodes") or [])}
            for n in wf.get("nodes") or []:
                if n.get("kind") == "agent":
                    ak = n.get("agent_key")
                    if ak not in agent_keys:
                        errors.append(f"[REF] {wf_rel} workflow '{wf.get('key')}' node '{n.get('id')}' -> unknown agent_key '{ak}'")
            for edge in wf.get("edges") or []:
                if edge.get("from") not in node_ids or edge.get("to") not in node_ids:
                    errors.append(f"[REF] {wf_rel} workflow '{wf.get('key')}' invalid edge {edge}")

    # 5. source_tree bijection with editions/<ed>/src/**
    src_tree = data.get("source_tree") or {}
    if src_tree.get("in_repo") is True:
        declared_src: set[str] = set()
        for entry in src_tree.get("files") or []:
            rp = entry.get("repo_path")
            if not rp:
                errors.append(f"[SRC] in_repo=true but entry has null repo_path in {rel_m}: {entry}")
                continue
            norm = Path(rp).as_posix()
            declared_src.add(norm)
            if not (ed_dir / norm).is_file():
                errors.append(f"[SRC] Manifest source_tree file missing on disk: {ed_dir.name}/{norm}")
        src_dir = ed_dir / "src"
        if src_dir.is_dir():
            for disk_file in sorted(src_dir.rglob("*")):
                if disk_file.is_file() and "__pycache__" not in disk_file.parts:
                    rel_src = disk_file.relative_to(ed_dir).as_posix()
                    if rel_src not in declared_src:
                        errors.append(f"[SRC] File on disk missing from manifest source_tree: {ed_dir.name}/{rel_src}")

    # 6. Strict {{PLACEHOLDER}} declaration & usage check
    declared_ph = {p["name"] for p in (data.get("placeholders") or [])}
    used_ph: set[str] = set()
    for f in sorted(ed_dir.rglob("*")):
        if not f.is_file() or f.suffix.lower() not in TEXT_EXTS:
            continue
        rel_ed = f.relative_to(ed_dir).as_posix()
        if rel_ed.startswith("src/"):
            continue
        content = f.read_text(encoding="utf-8", errors="replace")
        for m in PLACEHOLDER_RE.finditer(content):
            name = m.group(1)
            used_ph.add(name)
            if name not in declared_ph:
                errors.append(f"[PLACEHOLDER] Undeclared {{{{{name}}}}} used in {ed_dir.name}/{rel_ed}")

    unused_ph = sorted(declared_ph - used_ph)
    for name in unused_ph:
        errors.append(f"[PLACEHOLDER] Declared in {rel_m} but never used: {{{{{name}}}}}")

    # 7. Single-source model ID check (literal model IDs stay ONLY in manifest.yaml)
    if literal_model_ids:
        for f in sorted(ed_dir.rglob("*")):
            if not f.is_file() or f.name == "manifest.yaml" or f.suffix.lower() not in {".md", ".yaml", ".yml", ".json"}:
                continue
            rel_ed = f.relative_to(ed_dir).as_posix()
            if rel_ed.startswith("src/"):
                continue
            content = f.read_text(encoding="utf-8", errors="replace")
            for mid in literal_model_ids:
                if mid in content:
                    errors.append(
                        f"[SSOT-MODEL] Literal model ID '{mid}' duplicated in {ed_dir.name}/{rel_ed}; "
                        f"reference manifest.yaml#strong_model_pool instead"
                    )


def check_json_yaml_and_schema(files: list[Path], errors: list[str]) -> None:
    try:
        import yaml  # type: ignore
    except ImportError:
        errors.append("[YAML] PyYAML not installed; run: pip install pyyaml jsonschema")
        return

    validator = None
    if SCHEMA_PATH.is_file():
        schema_data = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        try:
            import jsonschema  # type: ignore

            validator = jsonschema.Draft202012Validator(schema_data)
        except ImportError:
            errors.append("[SCHEMA] jsonschema not installed; run: pip install jsonschema")
    else:
        errors.append(f"[SCHEMA] Missing schema file: {SCHEMA_PATH.relative_to(ROOT).as_posix()}")

    for p in files:
        rel = p.relative_to(ROOT).as_posix()
        if p.suffix.lower() == ".json":
            try:
                json.loads(p.read_text(encoding="utf-8"))
            except Exception as exc:
                errors.append(f"[JSON] Invalid JSON in {rel}: {exc}")
        elif p.suffix.lower() in {".yaml", ".yml"}:
            try:
                data = yaml.safe_load(p.read_text(encoding="utf-8"))
            except Exception as exc:
                errors.append(f"[YAML] Invalid YAML in {rel}: {exc}")
                continue
            if p.name == "manifest.yaml":
                if not isinstance(data, dict):
                    errors.append(f"[MANIFEST] {rel} must be a mapping")
                    continue
                if validator is not None:
                    for err in sorted(validator.iter_errors(data), key=lambda e: list(e.path)):
                        loc = ".".join(str(x) for x in err.path) or "<root>"
                        errors.append(f"[SCHEMA] {rel} at {loc}: {err.message}")
                _validate_edition(p, data, yaml, errors)


def strip_code_fences(text: str) -> str:
    out: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            out.append("")
            continue
        out.append("" if in_fence else INLINE_CODE_RE.sub("", line))
    return "\n".join(out)


def check_markdown_links(files: list[Path], errors: list[str]) -> None:
    for p in files:
        if p.suffix.lower() != ".md":
            continue
        rel = p.relative_to(ROOT).as_posix()
        cleaned = strip_code_fences(p.read_text(encoding="utf-8"))
        for line_no, line in enumerate(cleaned.splitlines(), 1):
            for m in MD_LINK_RE.finditer(line):
                raw_target = m.group(1).strip()
                if not raw_target:
                    continue
                raw_target = raw_target.split()[0].strip("<>")
                if not raw_target or raw_target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                path_part = raw_target.split("#", 1)[0].split("?", 1)[0].strip()
                if not path_part:
                    continue
                path_part = unquote(path_part)
                resolved = (ROOT / path_part.lstrip("/")).resolve() if path_part.startswith("/") else (p.parent / path_part).resolve()
                if not resolved.exists():
                    errors.append(f"[LINK] Broken link in {rel}:{line_no} -> {raw_target}")


def check_code_syntax_and_bom(files: list[Path], errors: list[str]) -> None:
    for p in files:
        rel = p.relative_to(ROOT).as_posix()
        if p.suffix.lower() == ".py":
            try:
                ast.parse(p.read_text(encoding="utf-8-sig"), filename=rel)
            except SyntaxError as exc:
                errors.append(f"[PYTHON] Syntax error in {rel}:{exc.lineno}: {exc.msg}")
        elif p.suffix.lower() == ".ps1":
            raw = p.read_bytes()
            text = raw.decode("utf-8-sig", errors="replace")
            if any(ord(ch) > 127 for ch in text) and not raw.startswith(b"\xef\xbb\xbf"):
                errors.append(f"[PS1-BOM] Non-ASCII PowerShell script missing UTF-8 BOM: {rel}")


def main() -> int:
    files = iter_files()
    errors: list[str] = []
    check_html_and_cdn(files, errors)
    check_secrets(files, errors)
    check_json_yaml_and_schema(files, errors)
    check_markdown_links(files, errors)
    check_code_syntax_and_bom(files, errors)

    if errors:
        print(f"VALIDATION FAILED ({len(errors)} issue(s)):")
        for err in errors:
            print(f"  - {err}")
        return 1

    print(
        f"VALIDATION PASSED: {len(files)} files checked "
        "(schema, key-refs, placeholders, src bijection, single-source models, CDN pins, secrets, links, AST, PS1 BOM)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
