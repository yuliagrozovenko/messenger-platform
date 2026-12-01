"""Observe cursor dispatch on one existing PostgreSQL/asyncpg connection.

Connection before/after_cursor_execute cover compiled Core and exec_driver_sql.
The error hook belongs to the Engine and filters the exact original Connection.
Raw cursor/context/error references remain private; summaries expose counts and
flags only. No SQL, connection creation, transaction control, cancellation,
result materialization/close or physical-server transaction witness occurs here.
The caller retains this observer and its original transaction/task on unknown.
Native transaction control and global quiescence remain separate obligations.
"""
import math
import re
import time

from sqlalchemy import event


__all__ = ["CursorDispatchBoundary", "CursorDispatchBoundaryError"]
_now = time.monotonic
_FIRST_WORD = re.compile(r"\s*([A-Za-z]+)\b", re.ASCII)


class CursorDispatchBoundaryError(ValueError):
    """Fixed diagnostic without SQL, bound values or underlying driver text."""

    def __init__(self):
        super().__init__("media_scan_cursor_boundary_invalid")


class _Dispatch:
    __slots__ = ("cursor", "context", "category", "normal_return")

    def __init__(self, cursor, context, category):
        self.cursor, self.context, self.category = cursor, context, category
        self.normal_return = False


class CursorDispatchBoundary:
    """One-shot hooks with a caller-supplied original absolute deadline.

    Construct before command dispatch. Attach to the exact synchronous
    SQLAlchemy Connection and its current active RootTransaction; detach after
    known command completion, before caller rollback/commit/close. This does not
    identify a server XID or cover operations outside these cursor events.
    """

    def __init__(self, connection, *, deadline):
        self._connection, self._deadline = connection, deadline
        self._transaction = self._engine = None
        self._stopped = self._unknown = self._attached = self._detached = False
        self._attach_attempted = self._detach_attempted = False
        self._depth, self._pending = 0, None
        self._records, self._completed, self._arrivals, self._errors, self._own_errors = [], [], [], [], []
        self._installed, self._removed = [], []
        # Keep these exact bound-method objects for both listen and remove.
        self._before_listener = self._before_cursor_execute
        self._after_listener = self._after_cursor_execute
        self._error_listener = self._handle_error
        try:
            self._guard(type(deadline) in (int, float) and math.isfinite(deadline))
            self._guard(connection.dialect.name == "postgresql" and connection.dialect.driver == "asyncpg"
                and connection.dialect.paramstyle == "numeric_dollar"
                and connection.closed is False and connection.invalidated is False
                and connection.in_transaction() is True)
            self._transaction = connection.get_transaction()
            self._guard(self._transaction is not None and self._transaction.is_active is True)
            self._engine = connection.engine
            self._guard(self._engine is not None)
        except BaseException as error:
            self._failure(error)

    def _fail(self, *, unknown=False):
        self._stopped = True
        self._unknown = self._unknown or unknown or self._pending is not None
        error = CursorDispatchBoundaryError()
        self._own_errors.append(error)
        raise error from None

    def _guard(self, value, *, unknown=False):
        if value is not True:
            self._fail(unknown=unknown)

    def _failure(self, error, *, unknown=False):
        self._stopped = True
        self._unknown = self._unknown or unknown or self._pending is not None
        if any(error is own for own in self._own_errors):
            raise error from None
        self._errors.append(error)
        if isinstance(error, Exception):
            self._fail(unknown=unknown)
        raise error

    def _check(self, *, sql=True):
        self._guard(not self._stopped and not self._unknown)
        self._guard(_now() < self._deadline - (2.0 if sql else 0.001))
        connection = self._connection
        self._guard(connection.closed is False and connection.invalidated is False
            and connection.in_transaction() is True and connection.get_transaction() is self._transaction
            and self._transaction.is_active is True)
        # A caller-defined property could have caught a reentrant refusal.
        self._guard(not self._stopped and not self._unknown)

    def _identity(self, connection, cursor, context):
        self._guard(connection is self._connection and cursor is not None and context is not None)
        self._guard(context.root_connection is self._connection and context.connection is self._connection)

    def _enter(self):
        self._guard(self._depth == 0, unknown=True)
        self._depth += 1

    @staticmethod
    def _category(statement, context):
        if type(statement) is not str:
            raise CursorDispatchBoundaryError() from None
        if context.compiled is None:
            return "driver"
        matched = _FIRST_WORD.match(statement)
        first = matched.group(1).upper() if matched is not None else ""
        return {"SELECT": "core_select", "UPDATE": "core_update"}.get(first, "core_other")

    def attach(self):
        try:
            self._guard(not self._attach_attempted and not self._detached and self._depth == 0)
            self._attach_attempted = True
            self._check()
            for target, name, listener in (
                    (self._connection, "before_cursor_execute", self._before_listener),
                    (self._connection, "after_cursor_execute", self._after_listener),
                    (self._engine, "handle_error", self._error_listener)):
                try:
                    event.listen(target, name, listener)
                except BaseException as error:
                    self._failure(error, unknown=True)
                self._installed.append((target, name, listener))
            self._guard(not self._stopped and not self._unknown)
            self._attached = True
            return None
        except BaseException as error:
            self._failure(error)

    def _before_cursor_execute(self, connection, cursor, statement, parameters, context, executemany):
        self._arrivals.append((cursor, context))
        self._enter()
        try:
            self._guard(self._attached and not self._detached)
            self._guard(self._pending is None)
            self._check()
            self._identity(connection, cursor, context)
            self._guard(type(executemany) is bool)
            category = self._category(statement, context)
            self._check()
            self._guard(self._pending is None)
            record = _Dispatch(cursor, context, category)
            self._records.append(record)
            self._pending = record
            return None
        except BaseException as error:
            self._failure(error)
        finally:
            self._depth -= 1

    def _after_cursor_execute(self, connection, cursor, statement, parameters, context, executemany):
        self._arrivals.append((cursor, context))
        self._enter()
        try:
            self._guard(self._attached and not self._detached, unknown=True)
            record = self._pending
            self._guard(record is not None and record.cursor is cursor and record.context is context, unknown=True)
            self._identity(connection, cursor, context)
            # The matching after event proves normal driver return. Preserve
            # it and clear pending BEFORE a late/stopped/scope postcheck.
            record.normal_return = True
            self._completed.append(record)
            self._pending = None
            self._check()
            self._guard(type(executemany) is bool)
            return None
        except BaseException as error:
            self._failure(error, unknown=True)
        finally:
            self._depth -= 1

    def _handle_error(self, exception_context):
        # Engine errors from any other Connection, including connectionless
        # checkout failures, are not ours. An owned error may have no cursor
        # execution_context; retain it rather than hiding such failures.
        if exception_context.connection is not self._connection:
            return None
        self._depth += 1
        try:
            original = exception_context.original_exception
            context = exception_context.execution_context
            self._errors.append((original, context, exception_context))
            if any(original is own for own in self._own_errors):
                # SQLAlchemy also invokes handle_error for our own before/after
                # guard errors. Preserve the existing known/unknown classification.
                return None
            self._stopped = self._unknown = True
            # Pending is not cleared on error. Even a trailing post_exec error after
            # a normal after event prevents qualification and unsafe detachment.
            return None
        finally:
            self._depth -= 1

    def assert_settled(self):
        try:
            self._guard(self._depth == 0 and (self._attached or self._detached))
            self._guard(self._pending is None and not self._unknown)
            self._check(sql=False)
            return None
        except BaseException as error:
            self._failure(error)

    def stop(self):
        """Permanently refuse future dispatch after the caller loses admission.

        Zero SQL and idempotent. Mark the scope conservatively unknown; retain
        pending records, raw references and installed listeners. A matching late
        after event still records its normal driver ACK before refusing. This
        neither detaches hooks nor cancels/finalizes any caller operation.
        """
        self._stopped = self._unknown = True
        return None

    def detach(self):
        try:
            self._guard(self._attached and not self._detached and not self._detach_attempted)
            self._guard(self._depth == 0 and self._pending is None and not self._unknown)
            self._detach_attempted = True
            for target, name, listener in reversed(self._installed):
                try:
                    event.remove(target, name, listener)
                except BaseException as error:
                    self._failure(error, unknown=True)
                self._removed.append((target, name, listener))
            self._attached, self._detached = False, True
            return None
        except BaseException as error:
            self._failure(error)

    def summary(self):
        categories = {name: sum(record.category == name for record in self._records)
            for name in ("core_select", "core_update", "driver", "core_other")}
        return {"started_count": len(self._records), "completed_count": len(self._completed),
            "pending_count": int(self._pending is not None), "stopped": self._stopped, "unknown": self._unknown,
            "attached": self._attached, "detached": self._detached,
            "core_select_count": categories["core_select"], "core_update_count": categories["core_update"],
            "driver_count": categories["driver"], "core_other_count": categories["core_other"]}
