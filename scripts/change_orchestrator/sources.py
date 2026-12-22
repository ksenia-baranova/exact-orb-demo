"""Read pinned sources and instruction sections without an LLM context builder."""
from __future__ import annotations

import hashlib
from functools import lru_cache
import json
from pathlib import Path
import re
import subprocess

import yaml

from .contracts import ProcessError, SourceRef, fixed_sha, relative_path, require

KIT = "docs/development_approach/process"


def digest(value) -> str:
    if not isinstance(value, bytes):
        value = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(value).hexdigest()


def git(root: Path, *args: str) -> str:
    p = subprocess.run(["git", "--no-replace-objects", "-c", "core.longpaths=true", "-C", str(root), *args], capture_output=True)
    require(p.returncode == 0, "git_error", p.stderr.decode("utf-8", errors="replace").strip())
    return p.stdout.decode("utf-8")


@lru_cache(maxsize=512)
def commit(root: Path, sha: str) -> str:
    fixed_sha(sha)
    require(git(root, "rev-parse", sha + "^{commit}").strip() == sha, "invalid_sha", sha)
    return sha


@lru_cache(maxsize=1024)
def blob(root: Path, sha: str, path: str) -> str:
    commit(root, sha)
    relative_path(path)
    return git(root, "show", f"{sha}:{path}")


class UniqueLoader(yaml.SafeLoader):
    pass


def unique_mapping(loader, node):
    out = {}
    for k, v in node.value:
        key = loader.construct_object(k)
        require(key not in out, "invalid_document", f"duplicate key {key}")
        out[key] = loader.construct_object(v)
    return out


UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, unique_mapping)
UniqueLoader.add_constructor("tag:yaml.org,2002:timestamp", lambda loader, node: loader.construct_scalar(node))


def load_yaml(text):
    try:
        return yaml.load(text, Loader=UniqueLoader)
    except yaml.YAMLError as exc:
        raise ProcessError("invalid_document", "malformed YAML") from exc


def read_document(text: str) -> tuple[dict, str]:
    if not text.startswith("---\n") and not text.startswith("---\r\n"):
        return {}, text
    chunks = re.split(r"^---\s*$", text, maxsplit=2, flags=re.M)
    require(len(chunks) == 3, "invalid_document", "unclosed frontmatter")
    meta = load_yaml(chunks[1])
    require(isinstance(meta, dict), "invalid_document", "frontmatter object required")
    try:
        json.dumps(meta)
    except (TypeError, ValueError) as exc:
        raise ProcessError("invalid_document", "frontmatter must contain JSON-compatible values") from exc
    return meta, chunks[2].lstrip("\r\n")


def write_document(meta: dict, body: str) -> str:
    # JSON is a YAML 1.2 subset, preserving strict scalar types in generated cards.
    return "---\n" + json.dumps(meta, ensure_ascii=False, indent=2) + "\n---\n" + body


def headings(text: str):
    """Ignore fenced examples when locating normative Markdown units."""
    out, fence = [], False
    for match in re.finditer(r"^.*(?:\n|$)", text, re.M):
        line = match[0]
        if re.match(r"^\s*```", line):
            fence = not fence
        if not fence:
            h = re.match(r"^(#{1,6})\s+(.+?)\s*\n?$", line)
            if h:
                out.append((match.start(), len(h[1]), h[2]))
    return out


def select(text: str, selector: str, object_id: str | None = None) -> str:
    if selector == "whole":
        if object_id:
            meta, _ = read_document(text)
            require(meta.get("id") == object_id or bool(re.search(r"(?<![\w-])" + re.escape(object_id) + r"(?![\w-])", text)),
                    "missing_input", object_id)
        return text
    kind, value = selector.split(":", 1)
    if kind == "lines":
        start, end = map(int, value.split("-"))
        lines = text.splitlines(keepends=True)
        require(1 <= start <= end <= len(lines), "missing_input", selector)
        return "".join(lines[start - 1:end])
    hs = headings(text)
    if kind == "heading":
        hits = [i for i, h in enumerate(hs) if h[2] == value]
    else:
        require(not object_id or value == object_id, "invalid_ref", "id/selector mismatch")
        hits = [i for i, h in enumerate(hs) if re.match(re.escape(value) + r"(?:\s|$)", h[2])]
    if not hits and kind in {"as", "test"}:
        lines = text.splitlines(keepends=True)
        matches = [i for i, line in enumerate(lines) if re.match(r"^\s*" + re.escape(value) + r"\s*:", line)]
        require(len(matches) == 1, "missing_input", f"ambiguous/missing {value}")
        i = matches[0]
        end = next((j for j in range(i + 1, len(lines)) if re.match(r"^(?:#{1,6}\s|\s*(?:AS-|T-)\S+\s*:)", lines[j])), len(lines))
        return "".join(lines[i:end])
    require(len(hits) == 1, "missing_input", f"ambiguous/missing {selector}")
    i = hits[0]
    start, level, _ = hs[i]
    end = next((h[0] for h in hs[i + 1:] if h[1] <= level), len(text))
    return text[start:end]


def normalize_ref(value, source_sha: str, index: dict | None = None) -> SourceRef:
    if isinstance(value, SourceRef):
        ref = value.model_copy(deep=True)
    elif isinstance(value, str):
        if re.fullmatch(r"(?:REQ|CONTRACT|AS)-[\w-]+", value):
            hits = (index or {}).get(value, [])
            locations = {ref.get("path") for ref in hits}
            require(len(locations) == 1 and None not in locations, "missing_input", f"ambiguous/missing ID {value}")
            kind = "requirement" if value.startswith("REQ-") else "contract" if value.startswith("CONTRACT-") else "acceptance_scenario"
            ref = {"type": kind, "path": next(iter(locations)), "id": value, "sha": source_sha}
            return normalize_ref(ref, source_sha)
        match = re.fullmatch(r"(.+?)#(.+?)(?:\s+@\s+([0-9a-f]{40}))?", value)
        require(match is not None, "invalid_ref", value)
        object_id = match[2]
        kind = next((t for prefix, t in (("REQ-", "requirement"), ("CONTRACT-", "contract"), ("AS-", "acceptance_scenario"))
                     if object_id.startswith(prefix) and re.fullmatch(r"[A-Z0-9_-]+", object_id)), None)
        ref = SourceRef(type=kind, path=match[1], id=object_id, sha=match[3]) if kind else SourceRef(
            type="document", path=match[1], selector="heading:" + object_id, sha=match[3])
    else:
        ref = SourceRef.model_validate(value)
    if ref.path and not ref.sha:
        ref.sha = source_sha
    return ref


class Resolver:
    def __init__(self, root: Path, events=None, known_refs=None):
        self.root = root
        self.events = events or {}
        self.known_refs = known_refs or {}

    def resolve(self, value, source_sha: str):
        ref = normalize_ref(value, source_sha)
        if ref.event_ref:
            require(ref.event_ref in self.events, "missing_input", ref.event_ref)
            text = json.dumps(self.events[ref.event_ref], ensure_ascii=False, sort_keys=True)
        else:
            text = blob(self.root, ref.sha, ref.path)
            if ref.type in {"bug", "dp"}:
                meta, _ = read_document(text)
                require(meta.get("id") == ref.id, "invalid_ref", "finding ID differs from source document")
            selector = ref.selector
            if selector.startswith("heading:") and not any(h[2] == selector[8:] for h in headings(text)):
                slug = selector[8:]
                matches = [h[2] for h in headings(text) if re.sub(r"[^\w\s-]", "", h[2].lower()).replace(" ", "-") == slug]
                require(len(matches) == 1, "missing_input", selector)
                selector = "heading:" + matches[0]
                ref.selector = selector
            text = select(text, selector, ref.id)
        return {"ref": ref.model_dump(exclude_none=True), "sha256": digest(text.encode()), "text": text}

    def manifest(self, task, profile: dict, *, origin_kind=None, budget=120000):
        refs = [task.work_ref, *task.acceptance_refs, *task.inputs]
        index = {key: list(values) for key, values in self.known_refs.items()}
        for key, values in profile.get("ref_index", {}).items():
            index[key] = list(values)
        indexed = set()
        def index_file(ref):
            if not ref.path:
                return
            key = (ref.path, ref.sha or task.source_sha)
            if key in indexed:
                return
            indexed.add(key)
            full = blob(self.root, key[1], key[0])
            ids = {m[1] for m in re.finditer(r"^(?:#{1,6}\s+)?((?:REQ|CONTRACT|AS)-[\w-]+)(?:\s|:|$)", full, re.M)}
            for object_id in ids:
                kind = "requirement" if object_id.startswith("REQ-") else "contract" if object_id.startswith("CONTRACT-") else "acceptance_scenario"
                value = {"type": kind, "path": key[0], "sha": key[1], "id": object_id}
                bucket = index.setdefault(object_id, [])
                bucket[:] = [r for r in bucket if r.get("path") != key[0]]
                if value not in bucket:
                    bucket.append(value)
        for ref in refs:
            index_file(ref)
        # Recursively follow declared relations only; do not infer normative rules.
        items, seen = [], {}
        while refs:
            item = self.resolve(refs.pop(0), task.source_sha)
            index_file(SourceRef.model_validate(item["ref"]))
            key = (item["ref"].get("path", item["ref"].get("event_ref")), item["ref"].get("sha"), item["sha256"])
            if key in seen:
                existing = seen[key]
                if item["ref"] != existing["ref"] and item["ref"] not in existing.setdefault("aliases", []):
                    existing["aliases"].append(item["ref"])
                continue
            seen[key] = item
            items.append(item)
            meta, body = read_document(item["text"])
            declared = []
            for field in ("contract_refs", "acceptance_refs", "source_refs", "depends_on_refs", "req_refs", "reqs"):
                values = meta.get(field, [])
                require(isinstance(values, list), "invalid_ref", field)
                declared.extend(values)
            for field in ("req_ref", "contract_ref", "decision_ref"):
                if meta.get(field):
                    declared.append(meta[field])
            if meta.get("req") and re.fullmatch(r"REQ-[\w-]+", str(meta["req"])):
                declared.append(meta["req"])
            in_fence = False
            for line in body.splitlines():
                if line.startswith("```"):
                    in_fence = not in_fence
                if in_fence:
                    continue
                m = re.match(r"^(contract_refs|acceptance_refs|source_refs|depends_on_refs):\s*(.+)$", line)
                if m:
                    values = load_yaml(m[2])
                    require(isinstance(values, list), "invalid_ref", m[1])
                    declared.extend(values)
            inherited = item["ref"].get("sha", task.source_sha)
            for value in declared:
                if isinstance(value, dict) and value.get("path"):
                    index_file(normalize_ref(value, inherited, index))
            for value in declared:
                refs.append(normalize_ref(value, inherited, index))
        instruction_path = profile.get("instruction_path")
        instructions = []
        if instruction_path:
            full = blob(self.root, task.source_sha, instruction_path)
            # Frontmatter, role preamble/rules, applicable kind and quality tail.
            preamble = full.split("## ", 1)[0]
            sections = [select(full, "heading:Правила роли"), select(full, "heading:" + task.kind)]
            if task.kind == "apply_decisions":
                require(bool(origin_kind), "invalid_assignment", "origin kind required")
                sections.append(select(full, "heading:" + origin_kind))
            for h in ("Качество проверок", "Качество тестов"):
                if any(x[2] == h for x in headings(full)):
                    sections.append(select(full, "heading:" + h))
            instructions.append({"path": instruction_path, "sha": task.source_sha, "text": preamble + "\n".join(sections)})
        for path in profile.get("common_paths", []):
            instructions.append({"path": path, "sha": task.source_sha, "text": blob(self.root, task.source_sha, path)})
        stable_card = task.model_dump(exclude={"status", "resolution", "status_reason", "updated_at", "last_event_id"})
        reserve = 8192
        size = (sum(len(x["text"].encode()) for x in items + instructions)
                + len(json.dumps(stable_card, ensure_ascii=False).encode())
                + len(json.dumps(profile, ensure_ascii=False).encode()) + reserve + 512)
        require(size <= budget, "budget_exceeded", f"input bytes {size} exceed {budget}; no truncation")
        manifest = {"sources": items, "instructions": instructions, "profile": profile,
                    "input_bytes": size, "reserved_bytes": reserve, "budget_bytes": budget, "source_sha": task.source_sha}
        manifest["sha256"] = digest(manifest)
        return manifest


def safe_path(root: Path, value: str) -> Path:
    relative_path(value)
    path = (root / value).resolve()
    require(path.is_relative_to(root.resolve()), "invalid_path", value)
    return path


DECISION_START = "<!-- v31:registered-decision -->"
DECISION_END = "<!-- /v31:registered-decision -->"


def finding_body(text):
    return re.sub(re.escape(DECISION_START) + r".*?" + re.escape(DECISION_END) + r"\s*", "", text, flags=re.S).rstrip() + "\n"


def decision_projection(record):
    if not record:
        return None, ""
    fields = {k: record.get(k) for k in ("author", "recorded_by", "recorded_at", "sha", "choice", "detail",
                                        "changes_reqs", "temporary_rule", "return_condition")}
    fields["source_ref"] = record["source"]["ref"]
    block = (DECISION_START + "\n## Зарегистрированное решение\n"
             + "\n".join(f"- {key}: {json.dumps(value, ensure_ascii=False)}" for key, value in fields.items())
             + "\n" + DECISION_END + "\n")
    return fields, block


def delivery_path(path: str, change: str) -> bool:
    """Keep the normative increment even though the journal and reports live beside it."""
    prefix = f"docs/project_management/changes/{change}/"
    if path.startswith(prefix):
        relative = path[len(prefix):]
        return relative == "requirements.md" or relative.startswith(("contracts/", "sequences/"))
    return not path.startswith(".orchestrator/") or path == ".orchestrator/config.json"


def delivery_diff(root: Path, before: str, after: str, change: str) -> list[str]:
    # Comparing only blob IDs would miss executable-bit changes.
    paths = git(root, "diff-tree", "-r", "-z", "--no-commit-id", "--name-only",
                "--no-renames", "--ignore-submodules=none", before, after, "--").split("\0")
    return [path for path in paths if path and delivery_path(path, change)]


def has_increment(root: Path, sha: str, change: str, files) -> bool:
    """Only a delivered requirement/contract calls for a normative transfer."""
    prefix = f"docs/project_management/changes/{change}/"
    for path in files:
        if path == prefix + "requirements.md" or (path.startswith(prefix + "contracts/") and path.endswith(".md")):
            for unit in units(blob(root, sha, path)).values():
                meta = unit_meta(unit)
                if meta.get("delivered", "true") == "true" and meta.get("deferred", "false") == "false":
                    return True
    return False


def inventory(root: Path, change: str, *, delivery=False):
    prefix = f"docs/project_management/changes/{change}/"
    paths = git(root, "ls-files", "-c", "-o", "--exclude-standard", "-z").split("\0")
    out, regular = {}, []
    for rel in sorted(set(paths) - {""}):
        if rel.startswith(prefix + "tasks/") or rel == prefix + "events.jsonl":
            continue
        if (delivery or rel.startswith(".orchestrator/")) and not delivery_path(rel, change):
            continue
        path = safe_path(root, rel)
        if path.is_file():
            if rel == prefix + "change.md":
                _, body = read_document(path.read_text(encoding="utf-8"))
                content = body.encode()
            elif rel.startswith((prefix + "bugs/", prefix + "dp/")) and rel.endswith(".md"):
                meta, body = read_document(path.read_text(encoding="utf-8"))
                stable = {k: v for k, v in meta.items() if k not in {"status", "fixed_snapshot", "changes_reqs", "registered_decision", "verification_assignment"}}
                content = json.dumps([stable, finding_body(body)], ensure_ascii=False, sort_keys=True).encode()
            else:
                regular.append(rel)
                continue
            out[rel] = digest(content)
    if regular:
        attrs = subprocess.run(["git", "-C", str(root), "check-attr", "--stdin", "-z", "filter"],
                               input=("\0".join(regular) + "\0").encode(), capture_output=True)
        require(attrs.returncode == 0, "git_error", "cannot inspect clean filters")
        fields = attrs.stdout.decode("utf-8").split("\0")
        require(all(fields[i] in {"unspecified", "unset"} for i in range(2, len(fields) - 1, 3)),
                "unsupported_filter", "custom Git clean filters require an explicit adapter")
        names = "".join(json.dumps(path, ensure_ascii=False) + "\n" for path in regular)
        hashes = subprocess.run(["git", "-c", "core.longpaths=true", "-C", str(root), "hash-object", "--stdin-paths"],
                                input=names.encode(), capture_output=True)
        require(hashes.returncode == 0, "git_error", hashes.stderr.decode("utf-8", errors="replace"))
        ids = hashes.stdout.decode("ascii").splitlines()
        require(len(ids) == len(regular), "git_error", "incomplete worktree hashes")
        out.update(zip(regular, ids))
    return out


def commit_inventory(root: Path, sha: str, change: str):
    commit(root, sha)
    objects = {}
    for entry in git(root, "ls-tree", "-r", "-z", sha).split("\0"):
        if not entry:
            continue
        metadata, path = entry.split("\t", 1)
        mode, kind, oid = metadata.split()
        if not delivery_path(path, change):
            continue
        require(kind == "blob" and mode != "120000", "invalid_path", "submodule/symlink delivery: " + path)
        objects[path] = oid
    return objects


def units(text: str):
    result = {}
    hs = headings(text)
    for start, level, title in hs:
        m = re.match(r"((?:REQ|CONTRACT)-[\w-]+)(?:\s|$)", title)
        if not m:
            continue
        end = next((h[0] for h in hs if h[0] > start and h[1] <= level), len(text))
        require(m[1] not in result, "invalid_document", f"duplicate {m[1]}")
        result[m[1]] = text[start:end]
    return result


CONTROL_FIELDS = {"action", "base", "target", "source", "goal", "priority", "delivered", "deferred"}


def unit_header(text: str):
    """Control fields belong to the contiguous header, never to payload examples."""
    fields = {}
    for index, line in enumerate(text.splitlines(keepends=True)[1:], 1):
        match = re.fullmatch(r"([a-z_]+):[ \t]*(.*?)\r?\n?", line)
        if not match:
            break
        if match[1] in CONTROL_FIELDS:
            require(match[1] not in {value[0] for value in fields.values()}, "invalid_transfer", "duplicate control field")
            fields[index] = (match[1], match[2].strip())
    return fields


def unit_meta(text: str):
    return dict(unit_header(text).values())


def normative(text: str):
    text = text.replace("\r\n", "\n")
    controls = unit_header(text)
    return "".join(line for index, line in enumerate(text.splitlines(keepends=True)) if index not in controls).strip()


def validate_transfer(root: Path, increment: str, source_sha: str, baseline=None, *, preflight=False):
    changed = units(increment)
    require(bool(changed), "invalid_transfer", "no REQ/CONTRACT units")
    for object_id, unit in changed.items():
        meta = unit_meta(unit)
        action = meta.get("action")
        require(action in {"ADD", "MODIFY", "REMOVE"}, "invalid_transfer", object_id + " action")
        require(bool(meta.get("source")), "invalid_transfer", object_id + " source")
        require(meta.get("delivered", "true") == "true" and meta.get("deferred", "false") == "false",
                "invalid_transfer", object_id + " not delivered")
        if action != "ADD":
            base = normalize_ref(meta.get("base", ""), source_sha)
            require(bool(re.search(r" @ [0-9a-f]{40}$", meta.get("base", ""))), "invalid_transfer", "full base SHA required")
            base_unit = Resolver(root).resolve(base, source_sha)["text"]
        else:
            base_unit = None
        if action != "REMOVE":
            target = normalize_ref(meta.get("target", ""), source_sha)
            require(target.path.startswith("docs/requirements/") and not target.path.startswith(("docs/requirements/changes/", "docs/requirements/decisions/")),
                    "invalid_transfer", "target must be an active normative path")
            path = safe_path(root, target.path)
            current = path.read_text(encoding="utf-8") if path.exists() else ""
            current_units = units(current)
            if preflight:
                if action == "ADD":
                    require(object_id not in current_units, "invalid_transfer", object_id + " ADD already exists")
                else:
                    base_path = safe_path(root, base.path)
                    old_units = current_units if object_id in current_units else units(base_path.read_text(encoding="utf-8"))
                    require(object_id in old_units and normative(old_units[object_id]) == normative(base_unit),
                            "stale_assignment", object_id + " target base differs")
            if baseline is not None:
                old = baseline.get(target.path, "")
                old_units = units(old)
                if action == "MODIFY" and object_id in old_units:
                    require(normative(old_units[object_id]) == normative(base_unit), "stale_assignment", object_id + " target base differs")
                require(object_id in current_units and normative(current_units[object_id]) == normative(unit),
                        "invalid_transfer", object_id + " incomplete target")
                if base_unit is not None and base.path != target.path:
                    old_path = safe_path(root, base.path)
                    require(not old_path.exists() or object_id not in units(old_path.read_text(encoding="utf-8")),
                            "invalid_transfer", object_id + " still defined at old normative path")
            require(len(normative(unit).splitlines()) >= 3, "invalid_transfer", object_id + " empty normative body")
        else:
            # A REMOVE keeps history, but must cease to be normative at its base.
            path = safe_path(root, base.path)
            if preflight:
                old_units = units(path.read_text(encoding="utf-8")) if path.exists() else {}
                require(object_id in old_units and normative(old_units[object_id]) == normative(base_unit),
                        "stale_assignment", object_id + " REMOVE base differs")
            if baseline is not None and path.exists():
                require(object_id not in units(path.read_text(encoding="utf-8")), "invalid_transfer", object_id + " still normative")
        if preflight or baseline is not None:
            definitions = []
            normative_root = root / "docs/requirements"
            for path in normative_root.rglob("*.md") if normative_root.exists() else []:
                relative = path.relative_to(normative_root).as_posix()
                if relative.startswith(("changes/", "decisions/")):
                    continue
                safe_path(root, path.relative_to(root).as_posix())
                if object_id in units(path.read_text(encoding="utf-8")):
                    definitions.append(path)
            required_count = (0 if action == "ADD" else 1) if preflight else (0 if action == "REMOVE" else 1)
            require(len(definitions) == required_count, "invalid_transfer", f"{object_id}: {len(definitions)} normative definitions; expected {required_count}")
    return changed
