"""A patched session list must equal the full list it replaces."""
import importlib.util
import pathlib
import random

_spec = importlib.util.spec_from_file_location(
    "gah_session_rows",
    pathlib.Path(__file__).resolve().parents[1] / "ga_harness" / "plugins" / "ui-web" / "session_rows.py")
session_rows = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(session_rows)


def apply(rows, patch):
    """The steps frontend/src/rows.ts takes."""
    replaced = {row["id"] for _, row in patch["rows"]} | set(patch["gone"])
    out = [row for row in rows if row["id"] not in replaced]
    for at, row in patch["rows"]:
        out.insert(at, row)
    assert len(out) == patch["total"]
    return out


def chat(sid, updated):
    return {"id": sid, "title": "", "updated": updated, "pinned": 0, "running": False}


def listing(chats):
    return [dict(row) for row in sorted(chats.values(), key=lambda row: (-row["pinned"], -row["updated"]))]


def test_patches_rebuild_the_list_from_any_revision():
    rnd = random.Random(7)
    store = session_rows.SessionRows("e")
    chats = {f"s{i}": chat(f"s{i}", i) for i in range(40)}
    removed, held = [], {}
    ops = ["write", "write", "write", "pin", "rename", "run", "new", "delete", "restore", "idle"]
    for clock in range(100, 500):
        row, op = chats[rnd.choice(sorted(chats))], rnd.choice(ops)
        if op == "write":
            row["updated"] = clock
        elif op == "pin":
            row["pinned"] = 0 if row["pinned"] else clock
        elif op == "rename":
            row["title"] = str(clock)
        elif op == "run":
            row["running"] = not row["running"]
        elif op == "new":
            chats[f"n{clock}"] = chat(f"n{clock}", clock)
        elif op == "delete" and len(chats) > 5:
            removed.append(chats.pop(row["id"]))
        elif op == "restore" and removed:
            back = removed.pop(rnd.randrange(len(removed)))
            chats[back["id"]] = back
        rows, token = store.publish(store.ticket(), listing(chats))
        assert rows == listing(chats)
        held[store.since(token)] = rows
        for since in rnd.sample(sorted(held), min(5, len(held))):
            assert apply(held[since], store.patch(since)) == rows
    assert len(held) > 200


def test_one_write_sends_one_row():
    store = session_rows.SessionRows("e")
    rows = [chat(str(i), 9 - i) for i in range(5)]
    _, token = store.publish(store.ticket(), rows)
    # Nothing changed: same revision, empty patch.
    assert store.publish(store.ticket(), [dict(row) for row in rows]) == (rows, token)
    assert store.patch(store.since(token))["rows"] == []
    moved = chat("3", 20)
    store.publish(store.ticket(), [moved] + [row for row in rows if row["id"] != "3"])
    assert store.patch(store.since(token)) == {
        "since": 1, "rev": "e-2", "total": 5, "rows": [[0, moved]], "gone": []}


def test_unchanged_rows_that_swap_places_are_all_placed_again():
    store = session_rows.SessionRows("e")
    rows = [chat("a", 1), chat("b", 1), chat("c", 0)]
    _, token = store.publish(store.ticket(), rows)
    swapped = [rows[1], rows[0], rows[2]]
    store.publish(store.ticket(), swapped)
    assert apply(rows, store.patch(store.since(token))) == swapped


def test_slow_reader_cannot_publish_older_rows():
    store = session_rows.SessionRows("e")
    slow = store.ticket()
    newest = store.publish(store.ticket(), [chat("a", 2)])
    assert store.publish(slow, [chat("a", 1)]) == newest


def test_out_of_range_revisions_need_the_full_list(monkeypatch):
    monkeypatch.setattr(session_rows, "MAX_GONE", 2)
    store = session_rows.SessionRows("e")
    for n in range(5):  # every list drops the previous chat; only the last two removals are kept
        store.publish(store.ticket(), [chat(str(n), n)])
    assert [n for n in range(7) if store.patch(n) is not None] == [3, 4, 5]
    assert store.since("e-3") == 3
    for token in (None, "", "e", "e-", "e-x", "other-3", "e-" + "9" * 5000):
        assert store.since(token) is None
    assert store.patch(None) is None
