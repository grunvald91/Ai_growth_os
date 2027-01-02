import importlib.util
from pathlib import Path
from sqlalchemy import create_engine, inspect
from unittest.mock import patch

from app.db.migration_foundation_0001 import Base as FoundationBase
from app.db.models import Base as CurrentBase

EXPECTED_TABLES = {
    "products", "goals", "tasks", "agent_runs", "artifacts", "experiments",
    "decisions", "metrics", "approvals", "tool_calls", "cost_records", "publications",
}


def test_foundation_snapshot_is_independent_of_current_models():
    assert FoundationBase is not CurrentBase
    assert set(FoundationBase.metadata.tables) == EXPECTED_TABLES
    assert "experiment_key" not in FoundationBase.metadata.tables["experiments"].c
    assert "experiment_key" in CurrentBase.metadata.tables["experiments"].c
    assert set(CurrentBase.metadata.tables) > EXPECTED_TABLES


def test_revision_0001_creates_historical_tables_not_current_columns():
    path = Path(__file__).resolve().parents[1] / "alembic/versions/0001_initial_foundation.py"
    spec = importlib.util.spec_from_file_location("foundation_revision_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn, patch.object(module.op, "get_bind", return_value=conn):
        module.upgrade()
        i = inspect(conn)
        assert set(i.get_table_names()) == EXPECTED_TABLES
        assert "experiment_key" not in {x["name"] for x in i.get_columns("experiments")}
        assert "uq_experiments_product_key" not in {x["name"] for x in i.get_unique_constraints("experiments")}
    engine.dispose()
