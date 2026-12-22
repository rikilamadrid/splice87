"""Append-only, hash-chained publishing ledger, one SQLite file per brand.

The table layout, the stored state words and the chain are those of the studios already in production, so their history opens
here unchanged. That is why a few stored words are Spanish; code uses the names below.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import timedelta
from pathlib import Path

from .core import Duplicate, Stop, digest, iso, now, pack

SENDING, UNVERIFIED, RECONCILE, VERIFIED, IN_APP = "en curso", "por verificar", "conciliar", "verificada", "declarada"
DONE = (VERIFIED, IN_APP)
BEGIN, VERIFY, PERMIT, RETRACT = "Publicar", "Verificar", "Permiso", "Retirar"
DDL = """
CREATE TABLE IF NOT EXISTS events (n INTEGER PRIMARY KEY, at TEXT NOT NULL, item TEXT NOT NULL, step TEXT NOT NULL,
  payload TEXT NOT NULL, prev TEXT NOT NULL, seal TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS queue (item TEXT PRIMARY KEY, network TEXT NOT NULL, content TEXT NOT NULL, sealed TEXT NOT NULL,
  state TEXT NOT NULL, remote TEXT, url TEXT, published TEXT, at TEXT NOT NULL, error TEXT,
  UNIQUE(network,content), UNIQUE(network,remote));
CREATE TABLE IF NOT EXISTS samples (network TEXT NOT NULL, item TEXT NOT NULL, source TEXT NOT NULL, window TEXT NOT NULL,
  observed TEXT NOT NULL, values_json TEXT NOT NULL, PRIMARY KEY(network,item,source,window,observed));
CREATE TABLE IF NOT EXISTS inventory (network TEXT NOT NULL, item TEXT NOT NULL, checked TEXT NOT NULL, data TEXT NOT NULL,
  PRIMARY KEY(network,item));
CREATE TABLE IF NOT EXISTS decisions (item TEXT PRIMARY KEY, details TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lab (test TEXT PRIMARY KEY, record TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS state (name TEXT PRIMARY KEY, detail TEXT NOT NULL);
"""


class Ledger:
    def __init__(self, path):
        path = Path(path)
        if path.is_symlink() or path.parent.is_symlink():
            raise Stop("The ledger cannot be a symbolic link")
        path.touch(mode=0o600, exist_ok=True)
        path.chmod(0o600)
        self.path, self.db = path, sqlite3.connect(path, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(DDL)
        self.db.execute("PRAGMA synchronous=FULL")

    def close(self):
        self.db.close()

    # ---- chain ----
    def _audit(self, item, step, payload):
        last = self.db.execute("SELECT seal FROM events ORDER BY n DESC LIMIT 1").fetchone()
        stamp, prev = iso(), last[0] if last else ""
        self.db.execute("INSERT INTO events VALUES(NULL,?,?,?,?,?,?)",
                        (stamp, item, step, pack(payload), prev, digest([stamp, item, step, payload, prev])))

    def event(self, item, step, payload):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._audit(item, step, payload)

    def verify(self):
        """Recompute the whole chain. Any edited, removed or reordered event stops the studio."""
        prev, permits = "", {}
        for r in self.db.execute("SELECT * FROM events ORDER BY n"):
            if r["prev"] != prev or r["seal"] != digest([r["at"], r["item"], r["step"], json.loads(r["payload"]), prev]):
                raise Stop(f"The ledger was altered at event {r['n']}")
            prev = r["seal"]
            if r["step"] == PERMIT:
                permits[r["item"]] = json.loads(r["payload"])["hash"]
            elif r["step"] == RETRACT:
                permits.pop(r["item"], None)
        if permits != {k: digest(v) for k, v in self.grants().items()}:
            raise Stop("The recorded permissions differ from the ledger")
        return prev

    def events(self, *steps):
        marks = ",".join("?" * len(steps))
        return [dict(json.loads(r["payload"]), item=r["item"], step=r["step"], at=r["at"])
                for r in self.db.execute(f"SELECT * FROM events WHERE step IN ({marks}) ORDER BY n", steps)]

    def trail(self, item):
        return [dict(r) for r in self.db.execute("SELECT step, at FROM events WHERE item=? ORDER BY n", (item,))]

    # ---- queue: one row per piece and per media content on a platform ----
    def begin(self, item, network, sealed, hashes, primary, grant):
        """Register the attempt before anything is sent. The same media cannot be registered twice on one platform."""
        content = digest(sorted(hashes[k] for k in primary))
        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                self.verify()
                if self.grants().get(item) != grant or grant.get("seal") != sealed:
                    raise Stop("The permission changed before sending")
                self.db.execute("INSERT INTO queue VALUES(?,?,?,?,?,NULL,NULL,NULL,?,NULL)",
                                (item, network, content, sealed, SENDING, iso()))
                self._audit(item, BEGIN, {"network": network, "files": hashes, "seal": sealed})
        except sqlite3.IntegrityError:
            raise Duplicate("This piece or its media is already registered on this platform") from None

    def mark(self, item, step, value):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.entry(item)
            if not row:
                raise Stop("There is no attempt to attach this to")
            if row["state"] in DONE:
                if step == VERIFY and row["remote"] != value["id"]:
                    raise Stop("This piece is already recorded with another platform id")
                return
            if step == VERIFY and row["remote"] and row["remote"] != value["id"]:
                raise Stop("The platform id is not the one that was uploaded")
            if step == "remote":
                self.db.execute("UPDATE queue SET remote=?, state=?, at=? WHERE item=?", (value, UNVERIFIED, iso(), item))
            elif step == "error":
                self.db.execute("UPDATE queue SET state=?, error=?, at=? WHERE item=?", (RECONCILE, value, iso(), item))
            elif step == VERIFY:
                self.db.execute("UPDATE queue SET state=?, remote=?, url=?, published=?, at=?, error=NULL WHERE item=?",
                                (VERIFIED, value["id"], value["url"], value["published"], iso(), item))
            self._audit(item, step, value)

    def release(self, item, reason):
        """Undo an attempt that provably never reached the platform's publish step."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.entry(item)
            if not row:
                return
            if row["remote"]:
                raise Stop("This piece already has a platform id")
            self.db.execute("DELETE FROM queue WHERE item=?", (item,))
            self._audit(item, "Release", {"reason": reason})

    def retire(self, item, reason):
        """Let go of an upload that never went public. Its id stays in the chain; the piece can then be sent again."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.entry(item)
            if not row or row["state"] in DONE:
                raise Stop("Only an unpublished upload can be retired")
            self.db.execute("DELETE FROM queue WHERE item=?", (item,))
            self.db.execute("DELETE FROM decisions WHERE item=?", (item,))
            self._audit(item, RETRACT, {"remote": row["remote"], "reason": reason})

    def entry(self, item):
        r = self.db.execute("SELECT * FROM queue WHERE item=?", (item,)).fetchone()
        return dict(r) if r else None

    def history(self):
        return [dict(r) for r in self.db.execute("SELECT * FROM queue ORDER BY at DESC")]

    # ---- the permission a send runs under ----
    def grant(self, grant):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.entry(grant["id"]):
                raise Stop("A piece that was sent keeps the permission it was sent with")
            self.db.execute("INSERT OR REPLACE INTO decisions VALUES(?,?)", (grant["id"], pack(grant)))
            self._audit(grant["id"], PERMIT, {"hash": digest(grant), "source": grant["receipt"]})

    def grants(self):
        return {r[0]: json.loads(r[1]) for r in self.db.execute("SELECT * FROM decisions")}

    # ---- working notes and readings ----
    def state(self, name, value=None):
        if value is not None:
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO state VALUES(?,?)", (name, pack(value)))
        r = self.db.execute("SELECT detail FROM state WHERE name=?", (name,)).fetchone()
        return json.loads(r[0]) if r else None

    def sample(self, network, item, source, window, values, at=None):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO samples VALUES(?,?,?,?,?,?)",
                            (network, item, source, window, at or iso(), pack(values)))

    def samples(self, source=None):
        return [dict(network=r[0], item=r[1], source=r[2], window=r[3], observed=r[4], values=json.loads(r[5]))
                for r in self.db.execute("SELECT * FROM samples ORDER BY julianday(observed)") if source in (None, r[2])]

    def snapshot(self, network, posts, facts, at=None):
        stamp = at or iso()
        with self.db:
            self.db.execute("DELETE FROM inventory WHERE network=?", (network,))
            for x in posts:
                self.db.execute("INSERT OR REPLACE INTO inventory VALUES(?,?,?,?)", (network, x["id"], stamp, pack(x)))
        if facts:
            self.sample(network, "", "cuenta", "actual", facts, stamp)

    def prune(self, at=None, days=29):
        """Account readings and post lists are platform data: they expire. Our own record of decisions does not."""
        edge = iso((at or now()) - timedelta(days=days))
        with self.db:
            self.db.execute("DELETE FROM samples WHERE source!='Checkpoint' AND julianday(observed)<julianday(?)", (edge,))
            self.db.execute("DELETE FROM inventory WHERE julianday(checked)<julianday(?)", (edge,))

    def forget(self, network=None, item=None):
        """Delete platform data after access is withdrawn or a post is gone."""
        with self.db:
            if item:
                return self.db.execute("DELETE FROM samples WHERE item=?", (item,)).rowcount
            self.db.execute("DELETE FROM inventory WHERE network=?", (network,))
            return self.db.execute("DELETE FROM samples WHERE network=?", (network,)).rowcount
