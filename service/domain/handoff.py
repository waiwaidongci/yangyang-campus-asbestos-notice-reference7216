"""Compatibility façade for the copy handover review.

The service vocabulary uses both "handoff" (the evidence-copy flow in
``desk``) and "handover" (the reviewed transfer to a recipient).  The
implementation lives in :mod:`service.domain.handover`; this module exposes
the same operations under the handoff naming.
"""
from .handover import (
    OUTCOME_BLOCKED,
    OUTCOME_TRANSFERRED,
    configure,
    list_orders,
    locate,
    read,
    review,
)

review_handoff = review
review_copy_handoff = review
review_evidence_handoff = review
read_handoff = read
read_copy_handoff = read
read_evidence_handoff = read
locate_handoff = read
list_handoffs = list_orders
list_evidence_handoffs = list_orders

__all__ = [
    "configure", "review", "read", "list_orders", "locate",
    "review_handoff", "review_copy_handoff", "review_evidence_handoff",
    "read_handoff", "read_copy_handoff", "read_evidence_handoff",
    "locate_handoff", "list_handoffs", "list_evidence_handoffs",
    "OUTCOME_TRANSFERRED", "OUTCOME_BLOCKED",
]
