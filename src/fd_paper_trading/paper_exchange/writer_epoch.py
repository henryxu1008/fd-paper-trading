"""Order database commits against the election transaction, including in-flight requests."""

from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy import event, text
from sqlalchemy.orm import Session

from ..errors import APIError

# This row changes only on election, never on heartbeat. A shared row lock
# lasts through COMMIT. A replacement must update the same row before it
# becomes leader. Under READ COMMITTED a waiter rechecks the lease predicate.
LOCK_SQL = "SELECT 1 FROM exchange_work.writer WHERE singleton AND lease=:writer_lease FOR SHARE"
_LOCK = text(LOCK_SQL)


def unavailable():
    return APIError("unavailable", "Writer changed. Check the original request.", 503)


_job = ContextVar("writer_job", default=None)


@contextmanager
def job_epoch(runtime):
    """Pin background work and its children to the lease that scheduled it."""
    token = _job.set((runtime, runtime.lease))
    try:
        yield
    finally:
        _job.reset(token)


class WriterSession(Session):
    def __init__(self, *args, runtime, **kwargs):
        super().__init__(*args, **kwargs)
        scheduled = _job.get()
        self.writer, self.epoch = scheduled if scheduled is not None else (runtime, runtime.lease)
        # Never inherit the replacement's lease on reconnect. Non-elected
        # offline tools and unit fixtures do not run a venue scheduler.
        self.guarded = self.writer.scheduler is not None or self.writer.retired or self.epoch is not None
        self.changed = False
        self.locked_transaction = None

    def check_writer(self):
        if self.epoch is None or self.epoch != self.writer.lease or not self.writer.leader:
            raise unavailable()
        return self.epoch


@event.listens_for(WriterSession, "after_flush")
def _flushed(session, context):
    session.changed = True


@event.listens_for(WriterSession, "do_orm_execute")
def _statement(execution):
    if execution.is_insert or execution.is_update or execution.is_delete:
        execution.session.changed = True


@event.listens_for(WriterSession, "before_commit")
def _fence(session):
    # A savepoint release does not expose the posting. Only fence the root
    # transaction. Read-only snapshots must never attempt a row lock.
    if session.in_nested_transaction() or not session.guarded:
        return
    if not (session.changed or session.new or session.dirty or session.deleted):
        return
    lease = session.check_writer()
    if session.locked_transaction is not None and session.locked_transaction is session.get_transaction():
        return
    session.flush()
    if not session.scalar(_LOCK, {"writer_lease": lease}):
        raise unavailable()


@event.listens_for(WriterSession, "after_transaction_end")
def _finished(session, transaction):
    if transaction.parent is None:
        session.changed = False
        session.locked_transaction = None
