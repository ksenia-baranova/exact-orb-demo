"""Accepted-event journal and recoverable human-readable projections."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import uuid

from .contracts import ProcessError, Task, require
from .sources import decision_projection, digest, finding_body, read_document, safe_path, write_document


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def atomic_write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def card_text(item):
    card = Task.model_validate(item["card"])
    status = (f"# {card.id} — {card.kind}\n\n"
              f"**Статус:** {card.status} · **Итог:** {card.resolution or '—'}  \n"
              f"**Обновлено:** {card.updated_at} · **Ожидание / остановка:** {card.status_reason or 'нет'}\n\n"
              f"## Основание и готовность\n{card.work_ref.id or card.work_ref.event_ref or card.work_ref.path}; "
              f"профиль {card.check_profile}.\n\n## Результат\n")
    return write_document(card.model_dump(mode="json", exclude_none=False), status + item.get("summary", "") + "\n")


class Store:
    def __init__(self, root: Path, change: str):
        require(bool(change) and all(c.islower() or c.isdigit() or c == "-" for c in change), "invalid_change", change)
        self.root, self.change = root.resolve(), change
        self.directory = safe_path(self.root, "docs/project_management/changes/" + change)
        self.journal = self.directory / "events.jsonl"
        self.runtime = safe_path(self.root, ".orchestrator/" + change)

    @contextmanager
    def lock(self, *, global_scope=False):
        directory = self.root / ".orchestrator" if global_scope else self.runtime
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / ("workspace.lock" if global_scope else "lock")
        with path.open("a+b") as stream:
            if stream.seek(0, 2) == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise ProcessError("busy", "change is locked") from exc
            try:
                yield
            finally:
                stream.seek(0)
                if os.name == "nt":
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(stream, fcntl.LOCK_UN)

    def events(self):
        if not self.journal.exists():
            return []
        raw = self.journal.read_bytes()
        fingerprint = digest(raw)
        if getattr(self, "_event_fingerprint", None) == fingerprint:
            return self._cached_events
        events, previous, ids = [], None, set()
        try:
            for line in raw.decode("utf-8").splitlines():
                require(bool(line), "corrupt_journal", "empty event")
                event = json.loads(line)
                checksum = event.pop("sha256")
                require(digest(event) == checksum and event["previous"] == previous
                        and event["seq"] == len(events) + 1 and event["event_id"] not in ids
                        and bool(event["actor"]), "corrupt_journal", "event chain")
                event["sha256"] = checksum
                previous = checksum
                ids.add(event["event_id"])
                events.append(event)
        except (KeyError, json.JSONDecodeError, UnicodeError) as exc:
            raise ProcessError("corrupt_journal", str(exc)) from exc
        self._event_fingerprint, self._cached_events = fingerprint, events
        return events

    def load(self, *, coherent=True):
        events = self.events()
        require(bool(events), "missing_input", "change has no accepted events")
        state = deepcopy(events[-1]["state"])
        require(state["controller"] == str(self.root), "wrong_controller", state["controller"])
        if coherent:
            self.check_projections(state)
        return state

    def check_projections(self, state):
        for item in state["tasks"].values():
            path = self.directory / "tasks" / (item["card"]["id"] + ".md")
            require(path.exists() and path.read_text(encoding="utf-8") == card_text(item),
                    "projection_mismatch", str(path))
        path = self.directory / "change.md"
        require(path.exists(), "projection_mismatch", str(path))
        meta, _ = read_document(path.read_text(encoding="utf-8"))
        require(meta.get("status") == state["status"] and meta.get("process_version") == "3.1"
                and meta.get("last_event_id") == state["last_event_id"], "projection_mismatch", "change.md")
        for collection, folder in (("bugs", "bugs"), ("dps", "dp")):
            for object_id, item in state[collection].items():
                path = self.directory / folder / (object_id + ".md")
                require(path.exists(), "projection_mismatch", str(path))
                meta, body = read_document(path.read_text(encoding="utf-8"))
                decision, block = decision_projection(item.get("decision"))
                require(meta.get("status") == item["meta"]["status"] and meta.get("registered_decision") == decision
                        and (not block or body.endswith(block)), "projection_mismatch", str(path))
                verification, _ = decision_projection(item.get("verification"))
                require(meta.get("verification_assignment") == verification, "projection_mismatch", str(path))

    def project(self, state):
        for item in state["tasks"].values():
            path = self.directory / "tasks" / (item["card"]["id"] + ".md")
            text = card_text(item)
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                atomic_write(path, text)
        meta = {"id": self.change, "process_version": "3.1", "status": state["status"],
                "cycle": state["cycle"], "last_event_id": state["last_event_id"]}
        atomic_write(self.directory / "change.md", write_document(meta, state["change_body"]))
        for collection, folder in (("bugs", "bugs"), ("dps", "dp")):
            for object_id, item in state[collection].items():
                meta = dict(item["meta"])
                decision, block = decision_projection(item.get("decision"))
                if decision:
                    meta["registered_decision"] = decision
                verification, _ = decision_projection(item.get("verification"))
                if verification:
                    meta["verification_assignment"] = verification
                body = finding_body(item["body"]) + ("\n" + block if block else "")
                atomic_write(self.directory / folder / (object_id + ".md"), write_document(meta, body))

    def accept(self, state, event_type, actor, *, details=None):
        require(bool(actor and actor.strip()), "invalid_actor", "actor required")
        events = self.events()
        old = events[-1]["state"] if events else {"tasks": {}}
        event_id, ts = uuid.uuid4().hex, now()
        for task_id, item in state["tasks"].items():
            if item != old["tasks"].get(task_id):
                item["card"].update(updated_at=ts, last_event_id=event_id)
                Task.model_validate(item["card"])
        state["last_event_id"] = event_id
        body_path = self.directory / "change.md"
        if body_path.exists() and state["change_body"] == old.get("change_body"):
            _, state["change_body"] = read_document(body_path.read_text(encoding="utf-8"))
        event = {"event_id": event_id, "seq": len(events) + 1, "ts": ts, "type": event_type,
                 "actor": actor, "previous": events[-1]["sha256"] if events else None,
                 "from": old.get("status"), "to": state["status"], "details": details or {}, "state": state}
        event["sha256"] = digest(event)
        self.directory.mkdir(parents=True, exist_ok=True)
        with self.journal.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        self._event_fingerprint = digest(self.journal.read_bytes())
        self._cached_events = [*events, deepcopy(event)]
        # A durable event is the recovery basis; success requires projections too.
        self.project(state)
        self.check_projections(state)
        return event_id
