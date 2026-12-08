"""Handover review: issued copies survive issuer deactivation and are isolated
by the recipient's current scope/channel profile, with one readable destination
per copy and idempotent retries."""
import json
import subprocess
import sys
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread

from service.domain import handover, handoff, workflow
from service.errors import ServiceError
from service.http_api import ApiServer
from tests.test_cycle import EvidenceCase

ROOT = Path(__file__).resolve().parents[1]

SHELF = "handover-room"
GUIDE = "guide-lin"
ARCHIVIST = "archivist-chen"
CHANNEL = "public-notice"
EDITION = "handover-morning"
FILE_28 = "ho-file-28"
FILE_32 = "ho-file-32"
FILE_PENDING = "ho-file-pending"
FILE_WITHDRAWN = "ho-file-withdrawn"
COPY_28 = "ho-copy-28"
COPY_32 = "ho-copy-32"
COPY_PENDING = "ho-copy-pending"
COPY_WITHDRAWN = "ho-copy-withdrawn"
HANDOVER = "ho-handover-001"

QUERY_28 = {
    "words": "北园 连廊 公告",
    "campus": "songlan",
    "building_hint": "北园 学习楼",
    "zone_hint": "连廊 206",
    "visit_hour": 670,
}
QUERY_32 = {
    "words": "北园 连廊 引导",
    "campus": "songlan",
    "building_hint": "北园 学习楼",
    "zone_hint": "连廊 203",
    "visit_hour": 670,
}


def notice_row(document, scope, number, zone, zones, quotation, heading=None):
    return {
        "operation": "upsert",
        "scope": scope,
        "starts": 10,
        "until": 100,
        "document": document,
        "record": {
            "heading": heading or f"公开告示第 {number} 号",
            "quotation": quotation,
            "campus": "songlan",
            "building": "north-learning",
            "aliases": ["北园 学习楼", "北园 教学楼"],
            "zone_id": zone,
            "zones": zones,
            "window": [650, 702],
            "kind": "announcement",
            "notice_number": number,
        },
    }


ROWS = [
    notice_row("ho-b28-public", "published", 28, "ho-hall-206",
               ["连廊 206", "206 corridor"],
               "松岚北园 206 连廊自 650 小时起停止公众通行，公告窗口到 702 小时。",
               "北园连廊第 28 号公开告示（公众版）"),
    notice_row("ho-b28-archive", "campus-archive", 28, "ho-hall-206",
               ["连廊 206", "档案留存 206"],
               "档案留存原文：206 连廊停用登记副本含内部归档备注 ARCHIVE-ONLY-SECRET，随第 28 号编号一并封存。",
               "北园连廊第 28 号公开告示（档案留存版）"),
    notice_row("ho-b32", "published", 32, "ho-hall-203",
               ["连廊 203"],
               "203 连廊告示单独编号第 32 号，与 206 连廊分开登载，窗口同为 650 至 702 小时。",
               "203 连廊引导说明（第 32 号）"),
]


class HandoverReviewTests(EvidenceCase):
    def story(self, receiver_scopes=("published",), receiver_channels=(CHANNEL,),
              grant_receiver=True, revoke_receiver=False):
        """Build the morning copy registration and the afternoon deactivation."""
        self.call("open-evidence-shelf", {"shelf": SHELF, "clock": 10})
        self.call("register-audience", {
            "shelf": SHELF, "actor": GUIDE, "expected_epoch": 0, "expires": 300,
            "role": "editor", "channels": [CHANNEL],
            "scopes": ["published", "campus-archive"], "sponsor": "none"})
        staged = self.call("stage-campus-public-notices", {
            "shelf": SHELF, "edition": EDITION, "expected_generation": 0, "rows": ROWS})
        self.assertEqual(staged["accepted"], 3, staged)
        self.call("publish-campus-notice-edition", {
            "shelf": SHELF, "edition": EDITION, "expected_generation": 0})

        self.call("open-campus-notice-file", {
            "shelf": SHELF, "actor": GUIDE, "channel": CHANNEL, "file": FILE_28, "query": QUERY_28})
        self.call("prepare-evidence-copy",
                  {"file": FILE_28, "actor": GUIDE, "turn": 1, "copy": COPY_28})
        issued_28 = self.call("issue-evidence-copy",
                              {"file": FILE_28, "actor": GUIDE, "copy": COPY_28})
        self.assertEqual(issued_28["status"], "issued")

        self.call("open-campus-notice-file", {
            "shelf": SHELF, "actor": GUIDE, "channel": CHANNEL, "file": FILE_32, "query": QUERY_32})
        self.call("prepare-evidence-copy",
                  {"file": FILE_32, "actor": GUIDE, "turn": 1, "copy": COPY_32})
        issued_32 = self.call("issue-evidence-copy",
                              {"file": FILE_32, "actor": GUIDE, "copy": COPY_32})
        self.assertEqual(issued_32["status"], "issued")

        # A prepared-but-unissued copy and a withdrawn copy for rejection cases.
        self.call("open-campus-notice-file", {
            "shelf": SHELF, "actor": GUIDE, "channel": CHANNEL, "file": FILE_PENDING, "query": QUERY_28})
        self.call("prepare-evidence-copy",
                  {"file": FILE_PENDING, "actor": GUIDE, "turn": 1, "copy": COPY_PENDING})
        self.call("open-campus-notice-file", {
            "shelf": SHELF, "actor": GUIDE, "channel": CHANNEL, "file": FILE_WITHDRAWN, "query": QUERY_32})
        self.call("prepare-evidence-copy",
                  {"file": FILE_WITHDRAWN, "actor": GUIDE, "turn": 1, "copy": COPY_WITHDRAWN})
        self.call("issue-evidence-copy",
                  {"file": FILE_WITHDRAWN, "actor": GUIDE, "copy": COPY_WITHDRAWN})
        self.call("withdraw-evidence-copy",
                  {"file": FILE_WITHDRAWN, "actor": GUIDE, "copy": COPY_WITHDRAWN})

        # Afternoon: the guide is deactivated. Their own interactive reads now fail.
        self.call("revoke-audience", {"shelf": SHELF, "actor": GUIDE, "expected_epoch": 1})
        self.expect_error("read-current-evidence",
                          {"file": FILE_28, "actor": GUIDE, "turn": 1}, 403, "profile_unavailable")
        with self.app.storage.connection() as db:
            statuses = {row["id"]: row["status"] for row in db.execute(
                "SELECT id,status FROM evidence_copies")}
        self.assertEqual(statuses[COPY_28], "issued")
        self.assertEqual(statuses[COPY_32], "issued")

        # The archivist has just earned same-channel qualification with a partial scope.
        receiver_epoch = None
        if grant_receiver:
            granted = self.call("register-audience", {
                "shelf": SHELF, "actor": ARCHIVIST, "expected_epoch": 0, "expires": 300,
                "role": "coordinator", "channels": list(receiver_channels),
                "scopes": list(receiver_scopes), "sponsor": "none"})
            receiver_epoch = granted["epoch"]
            if revoke_receiver:
                self.call("revoke-audience",
                          {"shelf": SHELF, "actor": ARCHIVIST, "expected_epoch": receiver_epoch})
        return {"issued_28": issued_28, "issued_32": issued_32, "receiver_epoch": receiver_epoch}

    def handover_data(self, copies=(COPY_28, COPY_32), handover=HANDOVER, receiver=ARCHIVIST,
                      channel=CHANNEL):
        return {"shelf": SHELF, "handover": handover, "receiver": receiver,
                "channel": channel, "copies": list(copies)}

    def counts(self):
        with self.app.storage.connection() as db:
            orders = db.execute("SELECT count(*) FROM copy_handovers").fetchone()[0]
            items = db.execute("SELECT count(*) FROM copy_handover_items").fetchone()[0]
        return orders, items

    def test_aliases_point_to_same_handover_operation(self):
        self.assertIs(workflow.ACTIONS["review-copy-handover"], handover.review)
        self.assertIs(workflow.ACTIONS["review-copy-handoff"], handover.review)
        self.assertIs(workflow.ACTIONS["locate-copy-handover"], handover.read)
        self.assertIs(handoff.review_handoff, handover.review)
        self.assertIn("review-copy-handover", self.app.actions)

    def test_omitted_handover_key_derives_stable_idempotent_order(self):
        self.story()
        payload = {"shelf": SHELF, "receiver": ARCHIVIST, "channel": CHANNEL, "copy": COPY_32}
        first = self.call("review-evidence-copy", payload)
        self.assertTrue(first["handover"].startswith("auto-"))
        self.assertEqual(first["items"][0]["outcome"], "transferred")
        second = self.call("review-copy-transfer", payload)
        self.assertTrue(second["replayed"])
        self.assertEqual(second["handover"], first["handover"])
        self.assertEqual(self.counts(), (1, 1))

    def test_review_isolates_partial_scope_and_records_destinations(self):
        story = self.story()
        result = self.call("review-copy-handover", self.handover_data())
        self.assertFalse(result["replayed"])
        self.assertEqual(result["handover_id"], HANDOVER)
        self.assertEqual(result["receiver"], ARCHIVIST)
        self.assertEqual(result["destination"], ARCHIVIST)
        self.assertEqual((result["total"], result["transferred"], result["blocked"]), (2, 1, 1))
        self.assertFalse(result["ready"])
        by_copy = {item["copy"]: item for item in result["items"]}

        blocked = by_copy[COPY_28]
        self.assertEqual(blocked["outcome"], "scope_blocked")
        self.assertEqual(blocked["status"], "scope_blocked")
        self.assertFalse(blocked["transferable"])
        self.assertEqual(blocked["destination"], ARCHIVIST)
        self.assertEqual(blocked["issuer"], GUIDE)
        self.assertEqual(blocked["original_edition"], EDITION)
        self.assertEqual(blocked["original_notice"], 28)
        self.assertEqual(blocked["notice_number"], 28)
        self.assertEqual(blocked["required_scopes"], ["campus-archive", "published"])
        self.assertEqual(blocked["missing_scopes"], ["campus-archive"])
        self.assertEqual(blocked["citations"], [])
        self.assertEqual(blocked["references"], [])
        # No out-of-scope text may appear anywhere in the review result.
        self.assertNotIn("ARCHIVE-ONLY-SECRET", json.dumps(result, ensure_ascii=False))

        transferred = by_copy[COPY_32]
        self.assertEqual(transferred["outcome"], "transferred")
        self.assertTrue(transferred["transferable"])
        self.assertEqual(transferred["original_edition"], EDITION)
        self.assertEqual(transferred["original_notice"], 32)
        self.assertEqual(transferred["required_scopes"], ["published"])
        self.assertEqual(transferred["missing_scopes"], [])
        self.assertEqual(len(transferred["citations"]), 1)
        citation = transferred["citations"][0]
        self.assertEqual(citation["document"], "ho-b32")
        self.assertEqual(citation["edition"], EDITION)
        self.assertEqual(len(citation["revision"]), 64)
        self.assertTrue(citation["reference"])
        self.assertIn("第 32 号", citation["quotation"])
        # The released fingerprint is bound to the recipient's current epoch and
        # therefore differs from the guide's original issuer-bound fingerprint.
        self.assertEqual(transferred["review_epoch"], 1)
        issuer_reference = story["issued_32"]["citations"][0]["reference"]
        self.assertNotEqual(citation["reference"], issuer_reference)
        self.assertEqual(self.counts(), (1, 2))

    def test_retry_same_handover_replays_without_new_dispositions(self):
        self.story()
        first = self.call("review-copy-handover", self.handover_data())
        self.assertEqual(self.counts(), (1, 2))
        second, transport_replayed = self.app.dispatch(
            "review-copy-handover", self.handover_data(), "retry-key-1")
        self.assertFalse(transport_replayed)  # business idempotency lives in the order key
        self.assertTrue(second["replayed"])
        self.assertEqual(second["items"], first["items"])
        self.assertEqual(self.counts(), (1, 2))
        third = self.call("review-copy-handover", self.handover_data())
        self.assertTrue(third["replayed"])
        self.assertEqual(self.counts(), (1, 2))
        # Same handover id with different content is a conflict, not a new ticket.
        self.expect_error("review-copy-handover",
                          self.handover_data(copies=(COPY_32,)), 409, "handover_conflict")
        self.assertEqual(self.counts(), (1, 2))

    def test_full_overlap_releases_every_indivisible_copy(self):
        story = self.story(receiver_scopes=("published", "campus-archive"))
        result = self.call("review-copy-handover", self.handover_data())
        self.assertTrue(result["ready"])
        self.assertEqual((result["transferred"], result["blocked"]), (2, 0))
        by_copy = {item["copy"]: item for item in result["items"]}
        wide = by_copy[COPY_28]
        self.assertEqual(wide["outcome"], "transferred")
        self.assertEqual(len(wide["citations"]), 2)
        self.assertIn("ARCHIVE-ONLY-SECRET", json.dumps(wide["citations"], ensure_ascii=False))
        # Recipient-bound fingerprints differ from the guide's original fingerprints.
        original_28 = story["issued_28"]["citations"]
        self.assertEqual({c["document"] for c in wide["citations"]},
                         {c["document"] for c in original_28})
        self.assertNotEqual(
            sorted(c["reference"] for c in wide["citations"]),
            sorted(c["reference"] for c in original_28))

    def test_receiver_without_current_qualification_is_denied(self):
        self.story(grant_receiver=False)
        self.expect_error("review-copy-handover", self.handover_data(),
                          403, "profile_unavailable")
        self.assertEqual(self.counts(), (0, 0))

    def test_receiver_without_same_channel_is_denied(self):
        self.story(receiver_channels=("campus-desk",))
        self.expect_error("review-copy-handover", self.handover_data(),
                          403, "channel_denied")
        self.assertEqual(self.counts(), (0, 0))

    def test_revoked_receiver_is_denied(self):
        self.story(revoke_receiver=True)
        self.expect_error("review-copy-handover", self.handover_data(),
                          403, "profile_unavailable")
        self.assertEqual(self.counts(), (0, 0))

    def test_bad_copy_states_and_unknown_copy_reject_before_commit(self):
        self.story()
        self.expect_error("review-copy-handover",
                          self.handover_data(copies=(COPY_PENDING,), handover="ho-h-pending"),
                          409, "copy_not_issued")
        self.expect_error("review-copy-handover",
                          self.handover_data(copies=(COPY_WITHDRAWN,), handover="ho-h-withdrawn"),
                          410, "copy_withdrawn")
        self.expect_error("review-copy-handover",
                          self.handover_data(copies=("missing-copy",), handover="ho-h-missing"),
                          404, "copy_unknown")
        self.assertEqual(self.counts(), (0, 0))

    def test_readback_by_edition_notice_order_and_copy(self):
        self.story()
        reviewed = self.call("review-copy-handover", self.handover_data())

        trace_28 = self.call("locate-copy-handover", {
            "shelf": SHELF, "edition": EDITION, "notice_number": 28})
        self.assertEqual(trace_28["matches"], 1)
        self.assertEqual(trace_28["items"][0]["copy"], COPY_28)
        self.assertEqual(trace_28["items"][0]["outcome"], "scope_blocked")
        self.assertEqual(trace_28["handovers"][0]["handover_id"], HANDOVER)

        trace_32 = self.call("read-copy-handover", {
            "shelf": SHELF, "original_edition": EDITION, "notice": 32})
        self.assertEqual(trace_32["matches"], 1)
        self.assertEqual(trace_32["items"][0]["outcome"], "transferred")

        order = self.call("read-copy-handover", {"shelf": SHELF, "handover": HANDOVER})
        self.assertEqual(order["items"], reviewed["items"])

        one = self.call("read-copy-handover", {"shelf": SHELF, "copy": COPY_32})
        self.assertEqual(one["outcome"], "transferred")
        self.assertEqual(one["handover_id"], HANDOVER)

        empty = self.call("locate-copy-handover", {
            "shelf": SHELF, "edition": EDITION, "notice_number": 999})
        self.assertEqual(empty["matches"], 0)
        self.assertEqual(empty["items"], [])
        self.expect_error("read-copy-handover", {"shelf": SHELF, "handover": "nope"},
                          404, "handover_unknown")
        with self.assertRaises(ServiceError) as caught:
            self.call("read-copy-handover", {"shelf": SHELF})
        self.assertEqual(caught.exception.status, 422)

    def test_disposition_is_durable_across_reconnect(self):
        self.story()
        self.call("review-copy-handover", self.handover_data())
        self.reopen()
        trace = self.call("locate-copy-handover", {
            "shelf": SHELF, "edition": EDITION, "notice_number": 28})
        self.assertEqual(trace["items"][0]["missing_scopes"], ["campus-archive"])
        order = self.call("read-copy-handover", {"shelf": SHELF, "handover": HANDOVER})
        self.assertEqual(order["blocked"], 1)
        self.assertTrue(self.app.storage.ready())

    def test_clock_advancing_past_revision_slice_still_traces_frozen_copy(self):
        self.story()
        self.call("advance-evidence-clock", {"shelf": SHELF, "expected": 10, "clock": 120})
        result = self.call("review-copy-handover", self.handover_data())
        self.assertEqual(result["blocked"], 1)
        self.assertEqual(result["transferred"], 1)
        trace = self.call("locate-copy-handover", {
            "shelf": SHELF, "edition": EDITION, "notice_number": 32})
        self.assertEqual(trace["items"][0]["outcome"], "transferred")

    def test_list_orders_filters_by_receiver(self):
        self.story()
        self.call("review-copy-handover", self.handover_data())
        listed = self.call("list-copy-handovers", {"shelf": SHELF})
        self.assertEqual(listed["count"], 1)
        self.assertEqual(listed["handovers"][0]["handover_id"], HANDOVER)
        as_archivist = self.call("list-copy-handovers", {"shelf": SHELF, "receiver": ARCHIVIST})
        self.assertEqual(as_archivist["count"], 1)
        other = self.call("list-copy-handovers", {"shelf": SHELF, "receiver": "someone-else"})
        self.assertEqual(other["count"], 0)

    def test_http_endpoint_serves_review_and_discovery(self):
        self.story()
        api = ApiServer(("127.0.0.1", 0), self.app)
        self.addCleanup(api.server_close)
        worker = Thread(target=api.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        self.addCleanup(api.shutdown)
        conn = HTTPConnection(*api.server_address, timeout=3)
        self.addCleanup(conn.close)

        def post(action, payload):
            conn.request("POST", f"/v1/actions/{action}", json.dumps(payload).encode("utf-8"),
                         {"Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, json.loads(response.read())

        status, body = post("review-copy-handover", self.handover_data())
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["blocked"], 1)
        self.assertFalse(body["replayed"])

        conn.request("GET", "/v1/actions")
        discovery = json.loads(conn.getresponse().read())
        self.assertIn("review-copy-handover", discovery["actions"])
        self.assertIn("locate-copy-handover", discovery["actions"])

    def test_cli_runs_handover_scenario_fixture(self):
        db_path = self.db.parent / "cli-handover.sqlite3"
        completed = subprocess.run(
            [sys.executable, "-m", "service", "--db", str(db_path),
             "demo", "--scenario", "fixtures/handover-demo.json"],
            cwd=ROOT, check=False, capture_output=True, text=True, timeout=60)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        report = json.loads(completed.stdout)
        self.assertEqual(report["passed"], 22)
        actions = subprocess.run(
            [sys.executable, "-m", "service", "actions"], cwd=ROOT,
            check=True, capture_output=True, text=True, timeout=30)
        self.assertIn("review-copy-handover", actions.stdout)
        self.assertIn("read-copy-handover", actions.stdout)
