"""Recovery uses the same fixed scoped predicate as its additive partial index."""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex

from messenger_platform_api import dispatch_models as dm, models as m
from messenger_platform_jobs.max_dispatch import PENDING_RESULT
from test_billing_payment_migration import ROOT, _load


def test_pending_observed_max_result_index_matches_recovery_predicate_and_order():
    # Loading dispatch_models registers the attempt index without introducing
    # another owner table or changing existing attempt/result semantics.
    assert dm.m.attempts is m.attempts
    migration = _load(ROOT / "apps/api/migrations/versions/0027_max_result_projection_pending.py",
        "max_pending_result_index_contract")
    assert migration.revision == "0027" and migration.down_revision == "0026"
    indexes = [index for index in m.attempts.indexes if index.name == "ix_max_result_projection_pending"]
    assert len(indexes) == 1
    index = indexes[0]
    assert [column.name for column in index.columns] == ["tenant_id", "account_id", "created_at", "id"]
    assert not index.unique
    predicate = str(index.dialect_options["postgresql"]["where"])
    assert predicate == str(PENDING_RESULT).removeprefix("message_attempts.")
    assert " ".join(str(CreateIndex(index).compile(dialect=postgresql.dialect())).split()) == migration.INDEX_SQL
    assert "result_evidence @>" in predicate and '"projection_pending": true' in predicate
    assert index.dialect_options["postgresql"]["where"].compile(dialect=postgresql.dialect()).params == {}
    assert sa.text(migration.INDEX_SQL).compile(dialect=postgresql.dialect()).params == {}
