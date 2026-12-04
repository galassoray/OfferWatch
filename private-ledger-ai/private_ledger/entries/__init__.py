"""Human-entered journal entries: form, plain-English quick entry and bulk CSV upload.

Everything here only builds the validator's payload format, pre-checks it with
the pure validator, and queues it through ``review_queue.enqueue``. Nothing
here approves, posts or writes ledger tables (enforced by tests/test_architecture.py).
"""
