"""Pure model for the Sessions popup: a searchable host and session tree."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .finder import _match
from .names import Target
from .sessions import AUTH_STATUSES
from .workspace import Host, Workspace, valid_session_name

Key = tuple[str, ...]  # (host,) for a host, (host, name) for a session or create row, () for add host
ADD_HOST: Key = ()


@dataclass(frozen=True)
class Row:
    key: Key
    kind: Literal["host", "create", "session", "add_host"]
    label: str
    depth: int
    host: Host | None = None
    session: str = ""
    tracked: bool = False
    highlights: frozenset[int] = frozenset()
    has_children: bool = False
    expanded: bool = False

    @property
    def available(self) -> bool:
        return self.host is None or (self.host.available if self.kind == "host" else self.host.addable)

    @property
    def target(self) -> Target | None:
        return self.host.target(self.session) if self.host and self.session else None

    @property
    def action(self) -> str:
        """What Enter does to the row, as a menu label; empty when it does nothing."""
        if self.kind == "session":
            return "Switch" if self.tracked else "Track and open"
        if self.kind == "host":
            if self.host.status in AUTH_STATUSES:
                return "Authenticate"
            return ("Collapse" if self.expanded else "Expand") if self.has_children else ""
        return "Create" if self.kind == "create" else "Add host"

    @property
    def summary(self) -> str:
        """The action spelled out with its session and host, for the footer."""
        if self.host is None:
            return self.action
        if not self.session:
            return f"{self.action} {self.host.label}".lstrip()
        verb = "Switch to" if self.tracked else self.action
        return f"{verb} {self.session} on {self.host.label}"


def _score(fields: list[tuple[str, int]], terms: list[str]):
    """Return (score, highlights) when every term matches some field."""
    matches = []
    for term in terms:
        choices = [(match[0], offset, match[1]) for text, offset in fields
                   if (match := _match(text, term)) is not None]
        if not choices:
            return None
        matches.append(min(choices, key=lambda choice: choice[0]))
    score = (sum(rank[0] == 2 for rank, *_ in matches), sum(rank[0] == 1 for rank, *_ in matches),
             sum(rank[1] for rank, *_ in matches))
    return score, frozenset(offset + i for _, offset, positions in matches for i in positions)


def create_name(host: Host, terms: list[str]) -> str | None:
    """The session name a query offers to create on host, if any."""
    if len(terms) > 1:
        terms = [term for term in terms if _match(host.label, term.casefold()) is None]
    if len(terms) != 1 or not host.addable:
        return None
    name = terms[0]
    return name if valid_session_name(name) and name not in host.sessions else None


class Adder:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace
        self.query = ""
        self.selected: Key | None = None
        self.rows: list[Row] = []
        self.collapsed: set[str] = set()
        self._rebuild(choose=True)

    @property
    def selected_row(self) -> Row | None:
        return next((row for row in self.rows if row.key == self.selected), None)

    def set_query(self, text: str) -> None:
        if text != self.query:
            self.query = text
            self.collapsed.clear()
            self._rebuild(choose=True)

    def move(self, delta: int) -> None:
        if not self.rows:
            return
        index = next((i for i, row in enumerate(self.rows) if row.key == self.selected), None)
        index = 0 if index is None else max(0, min(len(self.rows) - 1, index + delta))
        self.selected = self.rows[index].key

    def select(self, key: Key) -> None:
        if any(row.key == key for row in self.rows):
            self.selected = key

    def toggle(self, key: Key | None = None) -> None:
        row = next((row for row in self.rows if row.key == (self.selected if key is None else key)), None)
        if row is None or row.kind not in ("host", "session") or row.host is None:
            return
        host_row = next(r for r in self.rows if r.key == (row.host.name,))
        if not host_row.has_children:
            return
        self.collapsed.symmetric_difference_update({row.host.name})
        self.selected = host_row.key
        self._rebuild()

    def update(self, workspace: Workspace) -> None:
        # Before the first snapshot only ADD_HOST exists, so that selection isn't deliberate.
        choose = self.selected is None or not self.workspace.hosts
        self.workspace = workspace
        self._rebuild(choose=choose)

    def _rebuild(self, choose: bool = False) -> None:
        raw = self.query.split()
        terms = [term.casefold() for term in raw]
        tracked = {session.target for session in self.workspace.sessions}
        groups = []
        for order, host in enumerate(self.workspace.hosts):
            sessions = []
            for name in host.sessions:
                label = f"{name} @{host.label}"
                match = _score([(name, 0), (host.label, len(name) + 2)], terms)
                if match is not None:
                    sessions.append((match[0], Row((host.name, name), "session", label, 1, host, name,
                                                   host.target(name) in tracked, match[1])))
            if terms:
                sessions.sort(key=lambda item: item[0])
            children = [row for _, row in sessions]
            name = create_name(host, raw) if terms else None
            if name is not None:
                children.insert(0, Row((host.name, name), "create", name, 1, host, name))
            own = _score([(host.label, 0)], terms)
            if terms and not children and own is None:
                continue
            scores = [score for score, _ in sessions] + ([own[0]] if own else [])
            best = min(scores, default=(len(terms) + 1, 0, 0))
            groups.append((best if terms else (0, 0, 0), order, host, children, own[1] if own else frozenset()))
        groups.sort(key=lambda group: group[:2])
        rows: list[Row] = []
        for _, _, host, children, highlights in groups:
            expanded = bool(children) and host.name not in self.collapsed
            label = host.label if host.available else f"{host.label}: {host.status}"
            rows.append(Row((host.name,), "host", label, 0, host, highlights=highlights,
                            has_children=bool(children), expanded=expanded))
            if expanded:
                rows.extend(children)
        rows.append(Row(ADD_HOST, "add_host", "add host", 0))
        self.rows = rows
        if not choose and any(row.key == self.selected for row in rows):
            return
        # Groups sort by their best session and sessions by score, so the first session is the best match.
        best = (next((row for row in rows if row.kind == "session"), None)
                or next((row for row in rows if row.kind == "create"), None) or rows[0])
        self.selected = best.key

