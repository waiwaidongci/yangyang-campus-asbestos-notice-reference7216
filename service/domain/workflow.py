"""Wire each guide's actions through the same transactional operator interface."""
from . import audiences, decisions, desk, handover, index, releases


def configure(db):
    releases.configure(db)
    audiences.configure(db)
    index.configure(db)
    desk.configure(db)
    handover.configure(db)


def stage(db, data):
    return releases.stage(db, data, decisions.validate, index.write)


ACTIONS = {
    "open-evidence-shelf": releases.create,
    "advance-evidence-clock": releases.advance,
    "stage-campus-public-notices": stage,
    "publish-campus-notice-edition": releases.publish,
    "register-audience": audiences.grant,
    "revoke-audience": audiences.revoke,
    "show-audience": audiences.inspect,
    "check-audience-export": audiences.check_export,
    "review-audience-transfer": audiences.review_transfer,
    "reader-epoch-history": audiences.replay_summary,
    "compare-audience-epoch": audiences.profile_change,
    "locate-closure-notice": index.answer,
    "verify-reference": index.verify,
    "recheck-proof-set": index.compare_proof_set,
    "compare-evidence-questions": index.compare,
    "explain-retrieved-excerpts": index.explain,
    "open-campus-notice-file": desk.open_file,
    "refine-evidence-question": desk.follow,
    "read-current-evidence": desk.reread,
    "list-evidence-turns": desk.recent_turns,
    "prepare-evidence-copy": desk.prepare,
    "issue-evidence-copy": desk.issue,
    "withdraw-evidence-copy": desk.withdraw,
    # 移交复核：已签发副本随原签发版本冻结，按接收人现范围隔离落去向。
    "review-copy-handover": handover.review,
    "register-copy-handover": handover.review,
    "submit-copy-handover": handover.review,
    "review-evidence-copy-handover": handover.review,
    "review-copy-handoff": handover.review,
    "review-evidence-handoff": handover.review,
    "review-evidence-copy": handover.review,
    "review-copy-transfer": handover.review,
    "transfer-evidence-copy": handover.review,
    "handover-evidence-copy": handover.review,
    "register-copy-destination": handover.review,
    "record-copy-destination": handover.review,
    "register-handover-disposition": handover.review,
    "create-copy-disposition": handover.review,
    "read-copy-handover": handover.read,
    "locate-copy-handover": handover.read,
    "inspect-copy-handover": handover.read,
    "trace-copy-destination": handover.read,
    "read-copy-handoff": handover.read,
    "read-evidence-handoff": handover.read,
    "read-copy-destination": handover.read,
    "query-copy-handover": handover.read,
    "get-copy-handover": handover.read,
    "read-handover-disposition": handover.read,
    "list-copy-handovers": handover.list_orders,
    "list-copy-handover-orders": handover.list_orders,
    "list-evidence-handoffs": handover.list_orders,
}

REPLAY_ACTIONS = set()
