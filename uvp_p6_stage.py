"""P6.1: inert, source-preserving foreign skill bundle -> Hermes plugin.

Not an installer or runtime executor. Unsupported MCP, hook and command
semantics are never silently ported. Imported docs are untrusted instructions.
"""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
from pathlib import Path

if __package__:
    from .port_core import (
        PortError, enumerate_files, detect, discover_skills, load_json,
        source_fingerprint, copy_dir_filtered, safe_child, slug,
        checked_local_path, checked_path,
    )
    from .claude_command import HERMES_INLINE_SHELL
else:
    from port_core import (
        PortError, enumerate_files, detect, discover_skills, load_json,
        source_fingerprint, copy_dir_filtered, safe_child, slug,
        checked_local_path, checked_path,
    )
    from claude_command import HERMES_INLINE_SHELL

_SHA = re.compile(r"^[0-9a-f]{40}$")
_HOST_TOKENS = ("$ARGUMENTS", "${CLAUDE_PLUGIN_ROOT}", "${CLAUDE_PLUGIN_DATA}", "~~")
_EXTRA_HOST_TOKENS = ("${PLUGIN_ROOT}", "${PLUGIN_DATA}", "${CODEX_PLUGIN_ROOT}")
# Documents a skill may carry without extra review; everything else in a
# registered skill folder is listed as untrusted (it can be read or run).
_DOC_SUFFIXES = frozenset({".md", ".markdown", ".txt", ".rst", ".png", ".jpg", ".jpeg",
                           ".gif", ".svg", ".webp", ".csv"})
_INERT_ROOT_FILES = frozenset({"plugin.json", ".gitignore", ".gitattributes", ".editorconfig"})
_MANIFEST_DIRS = frozenset({".codex-plugin", ".antigravity-plugin", ".claude-plugin", ".cursor-plugin"})
_MANIFEST_FILES = frozenset({"plugin.json", "marketplace.json"})
_INERT_DIRS = frozenset({"assets"})
_INERT_ROOT_STEMS = ("readme", "license", "licence", "notice", "changelog",
                     "contributing", "security", "code_of_conduct", "authors")
_SECRET_NAMES = frozenset({".netrc", "_netrc", ".npmrc", ".pypirc", ".git-credentials",
                           "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "auth.json",
                           "credentials.json", "token.json", "tokens.json", "client_secret.json",
                           "service-account.json", "secrets.json", "secrets.yaml", "secrets.yml",
                           "secrets.toml"})
_SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".keystore", ".jks")
_MCP_FILES = (".mcp.json", "mcp.json", "mcp_config.json")


def _secret_like(name: str) -> bool:
    n = name.casefold()
    return (n in _SECRET_NAMES or n == ".env" or n.startswith(".env.")
            or n.endswith(_SECRET_SUFFIXES))


def _inert_entry(parts: tuple, skill_tops: set) -> bool:
    """True only for plain documentation and manifest metadata.

    Matching is by file type, never by name stem alone: README.sh or a
    security/ folder is listed for review like any other entry.
    """
    name = parts[-1].casefold()
    suffix = Path(name).suffix
    is_doc = suffix in _DOC_SUFFIXES
    top = parts[0].casefold()
    if len(parts) == 1:
        if name in _INERT_ROOT_FILES:
            return True
        return name.split(".", 1)[0] in _INERT_ROOT_STEMS and (is_doc or suffix == "")
    if parts[0] in skill_tops:
        return is_doc
    if top in _MANIFEST_DIRS:
        return is_doc or (len(parts) == 2 and name in _MANIFEST_FILES)
    if top in _INERT_DIRS:
        return is_doc
    return False


def _foreign_mcp(root: Path, manifest: dict, admitted: set) -> tuple[dict, bool]:
    """Names of every MCP server a Codex/Antigravity source declares.

    All conventional file names are checked case-insensitively, plus a
    manifest path or inline object. Configs are read for names only and are
    never copied into the generated plugin outside original/.
    """
    by_name = {f.name.casefold(): f for f in admitted if f.parent == root}
    paths = [by_name[n] for n in _MCP_FILES if n in by_name]
    declared = manifest.get("mcpServers")
    seen = bool(paths) or "mcpServers" in manifest
    servers: dict = {}
    if isinstance(declared, str):
        p = safe_child(root, declared)
        if p in admitted:
            paths.append(p)
        elif checked_path(p) is not None:
            # Present but skipped (e.g. under node_modules/.git): never read it.
            raise PortError("Declared MCP file is outside the admitted file set")
    elif isinstance(declared, dict):
        servers.update(declared.get("mcpServers", declared)
                       if isinstance(declared.get("mcpServers", declared), dict) else {})
    elif declared is not None:
        raise PortError("Invalid foreign MCP source declaration")
    for p in dict.fromkeys(paths):
        found = load_json(p).get("mcpServers", {})
        if not isinstance(found, dict):
            raise PortError("Invalid foreign MCP source declaration")
        servers.update(found)
    return servers, seen or bool(servers)


def stage_claude_skill_bundle(source: str, output_root: str, *,
                              approved: bool = False,
                              allow_partial: bool = False,
                              declared_source_commit: str = "") -> dict:
    """Preserve the pinned Claude/Cowork pilot's original entry point."""
    return stage_skill_bundle(source, output_root, source_profile="claude-code",
                              approved=approved, allow_partial=allow_partial,
                              declared_source_commit=declared_source_commit)


def stage_skill_bundle(source: str, output_root: str, *, source_profile: str,
                       approved: bool = False, allow_partial: bool = False,
                       declared_source_commit: str = "") -> dict:
    """Stage a minimal Hermes skill-plugin, never install/enable/run it.

    declared_source_commit is operator-supplied lineage metadata, NOT
    independently proven provenance. The exact source fingerprint is computed
    locally, and an earlier pinned GitHub fetch must independently prove the
    connection between this local folder and its claimed upstream commit.
    """
    if approved is not True:
        raise PortError("Explicit staging approval is required")
    if not isinstance(declared_source_commit, str) or not _SHA.fullmatch(declared_source_commit):
        raise PortError("Supply a declared full 40-character upstream commit")
    # Absolute, link-free spelling: no symlink, junction or reparse point
    # anywhere on the source path (catalog hardening, port_core).
    root = checked_local_path(Path(source).expanduser())
    files = enumerate_files(root)
    admitted = set(files)
    secrets = sorted(f.relative_to(root).as_posix() for f in files if _secret_like(f.name))
    if secrets:
        raise PortError("Credential-like files in source; remove them before staging: " + ", ".join(secrets))
    profile = source_profile
    if profile == "claude-code":
        detected, manifest = detect(root)
        if detected != profile:
            raise PortError("P6.1 only accepts a Claude Code/Cowork plugin")
    elif profile in {"codex", "antigravity"}:
        layouts = {
            "codex": (".codex-plugin/plugin.json",),
            "antigravity": (".antigravity-plugin/plugin.json", "plugin.json"),
        }
        manifest_path = next((part for part in layouts[profile] if (root / part).is_file()), None)
        if manifest_path is None:
            raise PortError("No manifest for selected source profile: " + profile)
        # Do not read skipped trees or linked manifest paths.
        if (root / manifest_path) not in admitted:
            raise PortError("Manifest is outside the admitted file set")
        manifest = load_json(root / manifest_path)
    else:
        raise PortError("Unsupported skills-only source profile: " + profile)
    if not isinstance(manifest.get("name"), str) or not manifest["name"].strip():
        raise PortError("Source must have a named manifest: " + profile)

    skill_manifest = manifest
    if profile == "antigravity":
        extra = manifest.get("skills", [])
        if isinstance(extra, str):
            extra = [extra]
        if not isinstance(extra, list) or not all(isinstance(x, str) for x in extra):
            raise PortError("Invalid Antigravity skills field")
        # Antigravity's declared directories are additive, unlike Codex.
        roots = list(dict.fromkeys(safe_child(root, x).relative_to(root).as_posix()
                                   for x in ["skills", *extra]))
        skill_manifest = {**manifest, "skills": roots}
    skills = discover_skills(root, skill_manifest, profile)
    if not skills:
        raise PortError("No SKILL.md files discovered")
    if any(root / s["path"] / "SKILL.md" not in admitted for s in skills):
        raise PortError("Skill is outside the admitted file set")
    if any(Path(s["path"]) == Path(".") for s in skills):
        # "skills": "." would register the whole plugin (manifests, hooks,
        # MCP configs, scripts) as one readable skill folder.
        raise PortError("A skill folder cannot be the source root")
    names = [s["name"] for s in skills]
    if len(names) != len(set(names)):
        raise PortError("Duplicate normalized skill names")

    unsupported = []
    if profile == "claude-code":
        # Claude/Cowork exclusion rules are unchanged; path checks are shared.
        connectors = load_json(root / ".mcp.json").get("mcpServers", {})
        if not isinstance(connectors, dict):
            raise PortError("Invalid foreign MCP source declaration")
        if connectors:
            unsupported.append("Claude MCP/OAuth connectors are not ported")
        for name in ("hooks", "agents", "commands"):
            if (root / name).exists() or name in manifest:
                unsupported.append("Foreign host component not ported: " + name)
    else:
        connectors, mcp_seen = _foreign_mcp(root, manifest, admitted)
        if mcp_seen:
            unsupported.append(profile + " MCP/OAuth connectors are not ported")
        for key in ("hooks", "agents", "commands", "rules", "apps", "lspServers",
                    "scripts", "workflows", "outputStyles"):
            if key in manifest:
                unsupported.append("Foreign host component not ported: " + key)
        skill_dirs = {root / s["path"] for s in skills}
        # Every source entry outside the staged skill folders stays in
        # original/ only and is never registered: list it for review.
        skill_tops = {p.relative_to(root).parts[0] for p in skill_dirs}
        outside = set()
        for f in files:
            if any(f.is_relative_to(d) for d in skill_dirs):
                continue
            parts = f.relative_to(root).parts
            if _inert_entry(parts, skill_tops):
                continue
            # Name the file itself inside known folders; else the top entry.
            known = parts[0] in skill_tops or parts[0].casefold() in _MANIFEST_DIRS | _INERT_DIRS
            outside.add("/".join(parts) if known else parts[0])
        outside = sorted(outside, key=str.casefold)
        if outside:
            unsupported.append("Source entries outside the staged skills are not ported: " + ", ".join(outside))
        # Files inside a registered skill folder are readable via skill_view
        # and may be run by the model; anything but documents needs review.
        active = sorted(f.relative_to(root).as_posix() for f in files
                        if any(f.is_relative_to(d) for d in skill_dirs)
                        and f.name != "SKILL.md" and f.suffix.casefold() not in _DOC_SUFFIXES)
        if active:
            unsupported.append("Non-document files in skill folders are retained as untrusted files; "
                               "execution not verified: " + ", ".join(active[:20])
                               + (" (+%d more)" % (len(active) - 20) if len(active) > 20 else ""))
    if unsupported and allow_partial is not True:
        raise PortError("SKILLS_ONLY_PARTIAL needs explicit approval: " + "; ".join(unsupported))

    destbase = checked_local_path(Path(output_root).expanduser())
    if destbase == root or destbase.is_relative_to(root) or root.is_relative_to(destbase):
        raise PortError("Output cannot overlap source")
    name = slug("ported-" + ("" if profile == "claude-code" else profile + "-") + manifest["name"])
    destbase.mkdir(parents=True, exist_ok=True)
    target = destbase / name
    if checked_path(target) is not None:
        raise PortError("Existing staged plugin cannot be overwritten")

    sha = source_fingerprint(root, files)
    hashes = {f.relative_to(root).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest()
              for f in files}
    review = []
    host_tokens = _HOST_TOKENS + (_EXTRA_HOST_TOKENS if profile != "claude-code" else ())
    for item in skills:
        # Hash the ORIGINAL FILE BYTES, never a read_text() round-trip.
        # Windows read_text() normalizes CRLF to LF, so re-encoding text
        # gives a different digest from the byte-preserved source snapshot.
        rel = (Path(item["path"]) / "SKILL.md").as_posix()
        original_bytes = (root / rel).read_bytes()
        # Bind the review to the hashed bytes. The snapshot is later sealed
        # against the same hashes, so the staged file is the reviewed file.
        if hashlib.sha256(original_bytes).hexdigest() != hashes.get(rel):
            raise PortError("Source changed while staging; nothing was staged")
        try:
            raw = original_bytes.decode("utf-8")
        except UnicodeError as exc:
            raise PortError("Skill is not valid UTF-8: " + item["name"]) from exc
        # Literal Hermes inline-shell syntax would execute when viewed. Never
        # distribute an unreviewed raw Skill that could acquire that effect.
        if HERMES_INLINE_SHELL.search(raw):
            raise PortError("Hermes inline-shell syntax requires a separately reviewed safe adaptation: " + item["name"])
        review.append({
            "skill": item["name"],
            "source_path": item["path"] + "/SKILL.md",
            "original_sha256": hashlib.sha256(original_bytes).hexdigest(),
            "copied_verbatim": True,
            "foreign_host_syntax_detected": any(tok in raw for tok in host_tokens),
            "runtime_equivalence_verified": False,
            "requires_manual_review": True,
        })

    with tempfile.TemporaryDirectory(prefix=".p6-stage-", dir=destbase) as temp:
        out = Path(temp) / name
        out.mkdir()
        snapshot = out / "original"
        copy_dir_filtered(root, snapshot)
        # Seal: the snapshot must be exactly the hashed, admitted file set.
        # Skill folders are then copied from the snapshot, never re-read from
        # the (possibly changing) source.
        sealed = {f.relative_to(snapshot).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest()
                  for f in enumerate_files(snapshot)}
        if sealed != hashes:
            raise PortError("Source changed while staging; nothing was staged")
        for item in skills:
            copy_dir_filtered(snapshot / item["path"], out / "skills" / item["name"])
        # Only static, trusted-generated Python is ever imported in Hermes.
        # The original source is packaged as inert data, not executable code.
        init = (
            '"""Static generated Hermes skill registration; untrusted docs need review."""\n'
            'from pathlib import Path\n'
            '_SKILLS = ' + repr(tuple(names)) + '\n'
            'def register(ctx):\n'
            '    base = Path(__file__).resolve().parent / "skills"\n'
            '    for name in _SKILLS:\n'
            '        path = base / name / "SKILL.md"\n'
            '        if not path.is_file() or path.is_symlink():\n'
            '            raise RuntimeError("Staged skill unavailable")\n'
            '        ctx.register_skill(name, path)\n'
        )
        (out / "__init__.py").write_text(init, encoding="utf-8")
        (out / "plugin.yaml").write_text(
            f"name: {name}\nversion: 0.6.0\n"
            f"description: Staged {'Claude' if profile == 'claude-code' else profile} skill bundle; requires review before activation.\n",
            encoding="utf-8",
        )
        manifest_out = {
            "schema": "universal-port.p6-stage/1",
            "status": "SKILLS_ONLY_PARTIAL" if unsupported else "STAGED_UNVERIFIED",
            "source_profile": profile,
            "source_name": manifest["name"],
            "declared_source_commit_unverified": declared_source_commit,
            "source_fingerprint_sha256": sha,
            "registered_skill_names": names,
            "skill_reviews": review,
            "unsupported_source_components": unsupported,
            "unported_connector_names": sorted(connectors),
            "installation_performed": False,
            "runtime_execution_performed": False,
            "domain_defaults_changed": False,
            "model_rewrites_performed": False,
            "scope_note": "No model adaptation, approval prompts, installation or host execution in P6.1",
        }
        (out / "SOURCE_HASHES.json").write_text(
            json.dumps(hashes, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        (out / "PORTING_REPORT.json").write_text(
            json.dumps(manifest_out, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8")
        (out / "REVIEW_REQUIRED.md").write_text(
            "# Inert conversion checkpoint\n\n"
            "No plugin was installed, enabled, or executed. Source SKILL.md "
            "files were byte-preserved. Review foreign syntax, permissions and "
            "connector gaps before approving runtime use.\n\n"
            "All foreign MCP connectors remain disconnected.\n",
            encoding="utf-8",
        )
        out.replace(target)
    return {
        "status": manifest_out["status"],
        "staged_path": str(target),
        "source_fingerprint_sha256": sha,
        "skills_staged": len(skills),
        "unported_connectors": len(connectors),
        "installation_performed": False,
        "execution_performed": False,
        "domain_defaults_changed": False,
        "next_gate": "Hermes Doctor + validate + exact-delta review before any install",
    }
