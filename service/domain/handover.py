"""Reviewed handover of issued public-notice copies to a current recipient.

A guide registers (prepares and issues) public-notice copies in the morning and
is deactivated in the afternoon.  An issued copy is a frozen proof bound to the
edition that was active at its question turn, so revoking the issuer's audience
profile never invalidates the copy.  The handover review instead evaluates every
copy against the *recipient's* current channel qualification and current scope
set.  Copies are indivisible: when the frozen citation set needs a scope the
recipient does not currently hold, the whole copy is blocked and none of its
text is released.

Every reviewed copy lands one destination row (its recipient) and keeps the
original issued edition and original notice number for trace lookup.  Retrying
the same handover key replays the stored disposition order; it never inserts
another order or destination.
"""
import json

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import audiences, index, releases

OUTCOME_TRANSFERRED = "transferred"
OUTCOME_BLOCKED = "scope_blocked"

_HANDOVER_KEYS = ("handover", "handover_id", "id", "request_id", "order", "order_id",
                  "disposition", "disposition_id", "ticket", "ticket_id")
_RECEIVER_KEYS = ("receiver", "receiver_id", "recipient", "destination", "to", "to_actor",
                  "target", "target_actor", "reader", "reader_actor", "archive_actor",
                  "archivist", "actor", "actor_id", "caller", "operator")
_EDITION_KEYS = ("edition", "original_edition", "issued_edition", "source_edition")
_NOTICE_KEYS = ("notice_number", "original_notice", "notice")
_COPY_KEYS = ("copy", "copy_id")
_COPIES_KEYS = ("copies", "copy_ids", "copy_list", "evidence_copies", "copy_refs", "items")


def configure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS copy_handovers (
        handover_id TEXT PRIMARY KEY,
        shelf TEXT NOT NULL REFERENCES live_shelf(id),
        receiver TEXT NOT NULL,
        channel TEXT NOT NULL,
        request_digest TEXT NOT NULL,
        receiver_epoch INTEGER NOT NULL,
        result TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS copy_handover_items (
        handover_id TEXT NOT NULL REFERENCES copy_handovers(handover_id),
        copy_id TEXT NOT NULL REFERENCES evidence_copies(id),
        shelf TEXT NOT NULL REFERENCES live_shelf(id),
        file_id TEXT NOT NULL,
        turn INTEGER NOT NULL,
        issuer TEXT NOT NULL,
        destination TEXT NOT NULL,
        channel TEXT NOT NULL,
        original_edition TEXT NOT NULL,
        original_notice INTEGER,
        proof TEXT NOT NULL,
        receiver_epoch INTEGER NOT NULL,
        outcome TEXT NOT NULL CHECK(outcome IN ('transferred','scope_blocked')),
        required_scopes TEXT NOT NULL,
        missing_scopes TEXT NOT NULL,
        result TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(handover_id, copy_id),
        FOREIGN KEY(file_id,turn) REFERENCES saved_questions(file,turn)
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS handover_notice_lookup "
               "ON copy_handover_items(shelf, original_edition, original_notice)")
    db.execute("CREATE INDEX IF NOT EXISTS handover_destination_lookup "
               "ON copy_handover_items(destination)")


def _pick(data, names):
    for name in names:
        value = data.get(name)
        if value is not None:
            return value
    return None


def _normalize(data):
    """Accept the canonical contract plus the vocabulary aliases used by callers."""
    if not isinstance(data, dict):
        raise ValueError("Expected an object")
    shelf = releases.key(_pick(data, ("shelf",)))
    provided_handover = _pick(data, _HANDOVER_KEYS)
    receiver = releases.key(_pick(data, _RECEIVER_KEYS))
    channel = releases.key(_pick(data, ("channel",)))
    copies_raw = _pick(data, _COPIES_KEYS)
    if copies_raw is None:
        single = _pick(data, _COPY_KEYS)
        copies_raw = [single] if single is not None else []
    if isinstance(copies_raw, str):
        copies_raw = [copies_raw]
    if not isinstance(copies_raw, list) or not 1 <= len(copies_raw) <= 64:
        raise ValueError("Provide one to 64 copy identifiers")
    copies = []
    for entry in copies_raw:
        if isinstance(entry, dict):
            entry = _pick(entry, _COPY_KEYS + ("id",))
        copies.append(releases.key(entry))
    if len(set(copies)) != len(copies):
        raise ValueError("Duplicate copy identifier in one handover")
    issuer_hint = _pick(data, ("issuer", "issuer_id", "sender", "sender_id", "from_actor", "guide"))
    content = {"shelf": shelf, "receiver": receiver, "channel": channel, "copies": sorted(copies)}
    content_digest = payload_hash(content)
    # Callers normally supply the handover/ticket key.  When omitted the key is
    # derived from the normalized content, so identical retries still collapse
    # onto one disposition order.
    handover = releases.key(provided_handover) if provided_handover is not None else "auto-" + content_digest[:24]
    canonical = content | {"handover": handover}
    return {"canonical": canonical, "digest": content_digest, "copies": copies,
            "issuer_hint": releases.key(issuer_hint) if issuer_hint is not None else None}


def _receiver_citation(citation_row, shelf_id, reader, channel):
    """Rebuild a frozen citation with the recipient's own reader fingerprint."""
    fields = {name: citation_row[name] for name in ("document", "edition", "revision",
                                                     "heading", "quotation")}
    return fields | {"reference": payload_hash(fields | {"shelf": shelf_id, "actor": reader.actor,
                                                          "epoch": reader.epoch, "channel": channel})}


def _replay_frozen(db, shelf, edition, issuer_reader, replay_request, frozen_proof):
    """Replay the original answer at its pinned edition until the frozen proof matches.

    The business clock only filters revision validity slices; the proof commits
    the resulting decision and citations but not the clock itself.  Try the
    current clock first, then a clock inside the shared slice of every revision
    pinned to the original edition, so clock advancement after issuance cannot
    make a valid frozen copy unrecoverable.  A replay is accepted only when its
    proof equals the copy's frozen proof.
    """
    clocks = [shelf["clock"]]
    bounds = db.execute("""SELECT max(d.starts) AS lo, min(d.until) AS hi
                            FROM edition_contents c JOIN document_revisions d
                            ON d.shelf=c.shelf AND d.document=c.document AND d.digest=c.digest
                            WHERE c.shelf=? AND c.edition=?""",
                        (shelf["id"], edition["edition"])).fetchone()
    if bounds is not None and bounds["lo"] is not None and bounds["lo"] < bounds["hi"]:
        slice_clock = releases.integer(bounds["lo"], 0)
        if slice_clock not in clocks:
            clocks.append(slice_clock)
    for clock in clocks:
        replayed = index.answer_core(db, shelf, edition["edition"], edition["activated"],
                                     issuer_reader, replay_request, clock)
        if replayed["proof"] == frozen_proof:
            return replayed
    raise ServiceError(409, "copy_proof_mismatch",
                       "The frozen copy cannot be rechecked against its original edition")


def _review_one(db, shelf, request, reader, copy_id):
    copy_row = db.execute("SELECT * FROM evidence_copies WHERE id=?", (copy_id,)).fetchone()
    if copy_row is None:
        raise ServiceError(404, "copy_unknown", "Evidence copy is unavailable")
    copy = dict(copy_row)
    if copy["status"] == "pending":
        raise ServiceError(409, "copy_not_issued", "Only issued copies can enter a handover review")
    if copy["status"] == "withdrawn":
        raise ServiceError(410, "copy_withdrawn", "This evidence copy has been withdrawn")
    file_row = db.execute("SELECT * FROM question_files WHERE id=?", (copy["file"],)).fetchone()
    if file_row is None:  # pragma: no cover - foreign key keeps this invariant
        raise ServiceError(404, "question_file_unknown", "Question file is unavailable")
    question_file = dict(file_row)
    saved_row = db.execute("SELECT * FROM saved_questions WHERE file=? AND turn=?",
                           (copy["file"], copy["turn"])).fetchone()
    if saved_row is None:
        raise ServiceError(409, "copy_turn_missing", "The copy's original question turn is unavailable")
    saved = dict(saved_row)
    if saved["proof"] != copy["proof"]:
        raise ServiceError(409, "copy_proof_mismatch", "Copy proof disagrees with its saved question turn")
    edition_row = db.execute("SELECT * FROM editions WHERE shelf=? AND edition=?",
                             (shelf["id"], saved["edition"])).fetchone()
    if edition_row is None:
        raise ServiceError(404, "edition_unknown", "The copy's original issued edition is unavailable")
    edition = dict(edition_row)
    if edition["activated"] is None:
        raise ServiceError(409, "edition_not_published", "The original edition was never published")
    issuer = question_file["actor"]
    if request["issuer_hint"] is not None and request["issuer_hint"] != issuer:
        raise ServiceError(409, "handover_issuer_mismatch",
                           "Copy belongs to a different issuer than the handover names")
    issuer_reader = audiences.reader_at(db, shelf["id"], issuer, saved["epoch"])
    if issuer_reader is None:
        raise ServiceError(409, "copy_epoch_unknown", "The original issuer profile epoch is unavailable")
    stored_query = json.loads(saved["request"])
    replay_request = index.normalize({"shelf": shelf["id"], "actor": issuer,
                                      "channel": question_file["channel"], "query": stored_query})
    replayed = _replay_frozen(db, shelf, edition, issuer_reader, replay_request, copy["proof"])
    decision = replayed["decision"]
    citations = replayed["citations"]
    required_scopes = sorted({
        db.execute("SELECT scope FROM document_revisions WHERE shelf=? AND document=? AND digest=?",
                   (shelf["id"], citation["document"], citation["revision"])).fetchone()["scope"]
        for citation in citations
    })
    missing_scopes = sorted(scope for scope in required_scopes if not reader.permits(scope))
    base = {
        "handover": request["canonical"]["handover"],
        "handover_id": request["canonical"]["handover"],
        "copy": copy_id,
        "copy_id": copy_id,
        "file": copy["file"],
        "file_id": copy["file"],
        "turn": copy["turn"],
        "issuer": issuer,
        "actor": issuer,
        "issuer_actor": issuer,
        "destination": request["canonical"]["receiver"],
        "receiver": request["canonical"]["receiver"],
        "recipient": request["canonical"]["receiver"],
        "channel": request["canonical"]["channel"],
        "copy_status": copy["status"],
        "lifecycle_status": copy["status"],
        "original_edition": saved["edition"],
        "edition": saved["edition"],
        "issued_edition": saved["edition"],
        "original_notice": decision.get("notice"),
        "notice_number": decision.get("notice"),
        "notice": decision.get("notice"),
        "decision_state": decision.get("state"),
        "proof": copy["proof"],
        "required_scopes": required_scopes,
        "scopes": required_scopes,
        "receiver_scopes": sorted(reader.scopes),
        "current_scopes": sorted(reader.scopes),
        "permitted_scopes": [scope for scope in required_scopes if reader.permits(scope)],
        "missing_scopes": missing_scopes,
        "missing": missing_scopes,
        "review_epoch": reader.epoch,
        "receiver_epoch": reader.epoch,
        "epoch": reader.epoch,
    }
    if missing_scopes:
        base.update({
            "outcome": OUTCOME_BLOCKED,
            "status": OUTCOME_BLOCKED,
            "state": OUTCOME_BLOCKED,
            "disposition": OUTCOME_BLOCKED,
            "result": OUTCOME_BLOCKED,
            "transferable": False,
            "ready": False,
            "released": False,
            "citations": [],
            "references": [],
        })
    else:
        released = [_receiver_citation(citation, shelf["id"], reader,
                                       request["canonical"]["channel"]) for citation in citations]
        receipt = payload_hash({"handover": request["canonical"]["handover"], "copy": copy_id,
                                "proof": copy["proof"], "receiver": request["canonical"]["receiver"],
                                "epoch": reader.epoch})
        base.update({
            "outcome": OUTCOME_TRANSFERRED,
            "status": OUTCOME_TRANSFERRED,
            "state": OUTCOME_TRANSFERRED,
            "disposition": OUTCOME_TRANSFERRED,
            "result": OUTCOME_TRANSFERRED,
            "transferable": True,
            "ready": True,
            "released": True,
            "citations": released,
            "references": released,
            "receipt": receipt,
        })
    return base


def _order_result(canonical, reader_epoch, clock, items, replayed):
    transferred = [item for item in items if item["outcome"] == OUTCOME_TRANSFERRED]
    blocked = [item for item in items if item["outcome"] == OUTCOME_BLOCKED]
    return {
        "handover": canonical["handover"],
        "handover_id": canonical["handover"],
        "id": canonical["handover"],
        "order_id": canonical["handover"],
        "disposition_id": canonical["handover"],
        "ticket": canonical["handover"],
        "shelf": canonical["shelf"],
        "status": "reviewed",
        "state": "reviewed",
        "replayed": replayed,
        "receiver": canonical["receiver"],
        "destination": canonical["receiver"],
        "recipient": canonical["receiver"],
        "channel": canonical["channel"],
        "receiver_epoch": reader_epoch,
        "epoch": reader_epoch,
        "clock": clock,
        "total": len(items),
        "count": len(items),
        "transferable": len(transferred),
        "transferred": len(transferred),
        "handed_over": len(transferred),
        "blocked": len(blocked),
        "scope_blocked": len(blocked),
        "ready": not blocked,
        "all_transferable": not blocked,
        "items": items,
        "dispositions": items,
        "records": items,
        "results": items,
    }


def review(db, data):
    """Review one handover batch; persist exactly one order and one row per copy."""
    request = _normalize(data)
    canonical = request["canonical"]
    shelf = releases.head(db, canonical["shelf"])
    previous = db.execute("SELECT * FROM copy_handovers WHERE handover_id=?",
                          (canonical["handover"],)).fetchone()
    if previous is not None:
        if previous["request_digest"] != request["digest"]:
            raise ServiceError(409, "handover_conflict",
                               "Handover identifier was already used for different copies or recipient")
        stored = json.loads(previous["result"])
        stored["replayed"] = True
        return stored
    # The recipient's CURRENT profile is the only permission boundary applied
    # here; the issuer may already be revoked and is intentionally not rechecked.
    reader = audiences.require(db, shelf, canonical["receiver"], canonical["channel"])
    items = [_review_one(db, shelf, request, reader, copy_id) for copy_id in request["copies"]]
    result = _order_result(canonical, reader.epoch, shelf["clock"], items, False)
    db.execute("""INSERT INTO copy_handovers(handover_id,shelf,receiver,channel,request_digest,
                   receiver_epoch,result) VALUES(?,?,?,?,?,?,?)""",
               (canonical["handover"], shelf["id"], canonical["receiver"], canonical["channel"],
                request["digest"], reader.epoch, encode(result)))
    for item in items:
        db.execute("""INSERT INTO copy_handover_items(copy_id,handover_id,shelf,file_id,turn,issuer,
                      destination,channel,original_edition,original_notice,proof,receiver_epoch,
                      outcome,required_scopes,missing_scopes,result)
                      VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (item["copy"], canonical["handover"], shelf["id"], item["file"], item["turn"],
                    item["issuer"], item["destination"], canonical["channel"],
                    item["original_edition"], item["original_notice"], item["proof"],
                    item["receiver_epoch"], item["outcome"], encode(item["required_scopes"]),
                    encode(item["missing_scopes"]), encode(item)))
    return result


def _load_order(db, handover_id):
    row = db.execute("SELECT * FROM copy_handovers WHERE handover_id=?",
                     (releases.key(handover_id),)).fetchone()
    if row is None:
        raise ServiceError(404, "handover_unknown", "Handover order is unavailable")
    return dict(row)


def _item_rows(db, where, params):
    rows = db.execute(f"SELECT * FROM copy_handover_items WHERE {where} ORDER BY copy_id", params).fetchall()
    return [json.loads(row["result"]) for row in rows]


def read(db, data):
    """Read back a stored review by order id, by original edition+notice, or by copy."""
    if not isinstance(data, dict):
        raise ValueError("Expected an object")
    shelf_id = releases.key(_pick(data, ("shelf",)))
    releases.head(db, shelf_id)
    handover_id = _pick(data, _HANDOVER_KEYS)
    copy_id = _pick(data, _COPY_KEYS)
    edition = _pick(data, _EDITION_KEYS)
    notice = _pick(data, _NOTICE_KEYS)
    if handover_id is not None:
        order = _load_order(db, handover_id)
        if order["shelf"] != shelf_id:
            raise ServiceError(404, "handover_unknown", "Handover order is unavailable on this shelf")
        return json.loads(order["result"])
    if copy_id is not None:
        row = db.execute("""SELECT * FROM copy_handover_items WHERE copy_id=? AND shelf=?
                            ORDER BY created_at DESC, rowid DESC LIMIT 1""",
                         (releases.key(copy_id), shelf_id)).fetchone()
        if row is None:
            raise ServiceError(404, "handover_copy_unknown", "Copy has no recorded handover destination")
        item = json.loads(row["result"])
        item["handover"] = row["handover_id"]
        item["handover_id"] = row["handover_id"]
        return item
    if edition is not None and notice is not None:
        notice_value = releases.integer(notice, 1, 1_000_000)
        edition_value = releases.key(edition)
        items = _item_rows(db, "shelf=? AND original_edition=? AND original_notice=?",
                           (shelf_id, edition_value, notice_value))
        handover_ids = sorted({item["handover"] for item in items})
        handovers = []
        for hid in handover_ids:
            order = _load_order(db, hid)
            if order["shelf"] == shelf_id:
                handovers.append(json.loads(order["result"]))
        return {"shelf": shelf_id, "edition": edition_value, "original_edition": edition_value,
                "notice_number": notice_value, "original_notice": notice_value, "notice": notice_value,
                "matches": len(items), "items": items, "dispositions": items,
                "handovers": handovers, "orders": handovers}
    raise ValueError("Provide handover id, copy id, or original edition with notice number")


def locate(db, data):
    """Alias for the edition-and-notice trace lookup."""
    return read(db, data)


def list_orders(db, data):
    """List recorded handover orders for a shelf, optionally filtered by receiver."""
    if not isinstance(data, dict):
        raise ValueError("Expected an object")
    shelf_id = releases.key(_pick(data, ("shelf",)))
    releases.head(db, shelf_id)
    receiver = _pick(data, _RECEIVER_KEYS)
    if receiver is not None:
        rows = db.execute("""SELECT h.* FROM copy_handovers h WHERE h.shelf=? AND h.receiver=?
                             ORDER BY h.created_at DESC, h.handover_id DESC""",
                          (shelf_id, releases.key(receiver))).fetchall()
    else:
        rows = db.execute("""SELECT * FROM copy_handovers WHERE shelf=?
                             ORDER BY created_at DESC, handover_id DESC""", (shelf_id,)).fetchall()
    orders = []
    for row in rows:
        order = dict(row)
        body = json.loads(order["result"])
        orders.append({"handover": order["handover_id"], "handover_id": order["handover_id"],
                       "order_id": order["handover_id"], "disposition_id": order["handover_id"],
                       "shelf": order["shelf"], "receiver": order["receiver"],
                       "destination": order["receiver"], "channel": order["channel"],
                       "receiver_epoch": order["receiver_epoch"], "status": body["status"],
                       "total": body["total"], "transferred": body["transferred"],
                       "blocked": body["blocked"], "ready": body["ready"],
                       "created_at": order["created_at"]})
    return {"shelf": shelf_id, "handovers": orders, "orders": orders, "count": len(orders)}


# Direct-call aliases for tests and integrations that import the domain module.
review_handover = review
review_copy_handover = review
review_evidence_copy_handover = review
review_copy_transfer = review
register_copy_handover = review
read_handover = read
read_copy_handover = read
locate_copy_handover = read
trace_copy_destination = read
list_copy_handovers = list_orders
list_copy_handover_orders = list_orders
