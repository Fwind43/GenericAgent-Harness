"""Versioned session list: a page that already holds it is sent only the rows that changed.

With many chats the list is most of a snapshot, while a parallel run changes one row at a time.
Every distinct list gets a revision, and ``patch(since)`` leads from an older revision to the
newest. ``None`` means the page is out of range and needs the full list.
"""
import threading

MAX_GONE = 512  # removed ids remembered for patches; pages further behind get the full list


class SessionRows:
    def __init__(self, epoch):
        self.epoch = epoch  # tokens issued by another host process never match
        self._lock = threading.Lock()
        self._rows = []     # newest list, in display order
        self._rev = 0
        self._changed = {}  # id -> revision that last changed or moved the row
        self._gone = {}     # id -> revision that removed it, oldest first
        self._floor = 0     # oldest revision a patch can start from
        self._issued = self._seen = 0

    def ticket(self):
        """Take one while reading the list, so a slower reader cannot publish older rows later."""
        with self._lock:
            self._issued += 1
            return self._issued

    def publish(self, ticket, rows):
        """Record a list; returns ``(rows, token)`` of the newest one known."""
        with self._lock:
            if ticket > self._seen:
                self._seen = ticket
                self._record(rows)
            return list(self._rows), self._token()

    def since(self, token):
        """Revision in a page's token, or None if this process did not issue it."""
        epoch, _, rev = (token or "").rpartition("-")
        return int(rev) if epoch == self.epoch and rev.isdecimal() and len(rev) < 16 else None

    def patch(self, since):
        """Everything that changed after revision ``since``, or None if the full list is needed."""
        with self._lock:
            if since is None or not self._floor <= since <= self._rev:
                return None
            return {"since": since, "rev": self._token(), "total": len(self._rows),
                    "rows": [[at, row] for at, row in enumerate(self._rows)
                             if self._changed[row["id"]] > since],
                    "gone": [sid for sid, rev in self._gone.items() if rev > since]}

    def fit(self, payload, token):
        """``payload`` with its session list cut down to what a page holding ``token`` lacks."""
        patch = self.patch(self.since(token))
        if patch is None:
            return payload
        rest = {key: value for key, value in payload.items() if key not in ("sessions", "sessions_rev")}
        return {**rest, "sessions_patch": patch}

    def _token(self):
        return f"{self.epoch}-{self._rev}"

    def _record(self, rows):
        old = {row["id"]: row for row in self._rows}
        ids = [row["id"] for row in rows]
        present = set(ids)
        changed = {row["id"] for row in rows if old.get(row["id"]) != row}
        gone = [sid for sid in old if sid not in present]
        kept = [sid for sid in old if sid in present and sid not in changed]
        if kept != [sid for sid in ids if sid not in changed]:
            changed = present  # unchanged rows swapped places, so a patch has to place all of them
        if not changed and not gone:
            return
        self._rev += 1
        for sid in changed:
            self._changed[sid] = self._rev
            self._gone.pop(sid, None)
        for sid in gone:
            self._changed.pop(sid, None)
            self._gone[sid] = self._rev
        while len(self._gone) > MAX_GONE:
            self._floor = self._gone.pop(next(iter(self._gone)))
        self._rows = list(rows)
