"""Unit tests for camelCase serialization of audit schemas.

Audit response schemas must inherit from APIModel so that the API exposes
camelCase field names (by_alias serialization), consistent with the rest
of the API.
"""

from datetime import UTC, datetime
from uuid import uuid4

from app.schemas.audit.activity import ActivityResponse
from app.schemas.audit.http import HttpLogResponse
from app.schemas.audit.sql import SqlLogResponse, SqlLogStatsSummary


def _activity_data() -> dict:
    return {
        "id": uuid4(),
        "user_id": uuid4(),
        "user_name": "John Doe",
        "action": "UPDATE",
        "entity_type": "batiment",
        "entity_id": uuid4(),
        "description": "Modification du bâtiment 'Bâtiment 4'",
        "old_values": {"niveau_hpe": "non_renseigne"},
        "new_values": {"niveau_hpe": "atteint"},
        "request_id": uuid4(),
        "op_id": "219400801",
        "op_name": "VINCENNES",
        "entity_name": "Bâtiment 4",
        "parent_entity_type": "site",
        "parent_entity_id": uuid4(),
        "parent_entity_name": "Dojo",
        "created_at": datetime.now(UTC),
    }


class TestActivityResponseCamelCase:
    """ActivityResponse must serialize with camelCase aliases."""

    def test_dump_by_alias_uses_camel_case_keys(self):
        """GIVEN an activity built from snake_case data
        WHEN dumping with by_alias=True (FastAPI response default)
        THEN keys are camelCase, not snake_case
        """
        response = ActivityResponse.model_validate(_activity_data())

        dumped = response.model_dump(by_alias=True)

        assert "userId" in dumped
        assert "userName" in dumped
        assert "entityType" in dumped
        assert "parentEntityName" in dumped
        assert "createdAt" in dumped
        assert "user_id" not in dumped
        assert "entity_type" not in dumped
        assert "created_at" not in dumped

    def test_old_and_new_values_keys_are_camelized(self):
        """GIVEN stored old/new values with DB column names (snake_case)
        WHEN dumping with by_alias=True
        THEN the dict keys are camelized but the values stay untouched
        """
        response = ActivityResponse.model_validate(_activity_data())

        dumped = response.model_dump(by_alias=True)

        assert dumped["oldValues"] == {"niveauHpe": "non_renseigne"}
        assert dumped["newValues"] == {"niveauHpe": "atteint"}

    def test_old_and_new_values_camelize_nested_and_none(self):
        """GIVEN nested dicts/lists in new_values and a None old_values
        WHEN dumping with by_alias=True
        THEN keys are camelized recursively and None passes through
        """
        data = _activity_data()
        data["old_values"] = None
        data["new_values"] = {
            "essence_valeur": "gaz",
            "sous_objet": {"date_debut": "2026-01-01"},
            "liste_items": [{"type_energie": "elec"}],
        }
        response = ActivityResponse.model_validate(data)

        dumped = response.model_dump(by_alias=True)

        assert dumped["oldValues"] is None
        assert dumped["newValues"] == {
            "essenceValeur": "gaz",
            "sousObjet": {"dateDebut": "2026-01-01"},
            "listeItems": [{"typeEnergie": "elec"}],
        }

    def test_accepts_snake_case_input(self):
        """GIVEN snake_case input (ORM attributes)
        WHEN validating
        THEN the model is populated (populate_by_name)
        """
        response = ActivityResponse.model_validate(_activity_data())

        assert response.user_name == "John Doe"
        assert response.entity_type == "batiment"


class TestHttpLogResponseCamelCase:
    """HttpLogResponse must serialize with camelCase aliases."""

    def test_dump_by_alias_uses_camel_case_keys(self):
        response = HttpLogResponse.model_validate(
            {
                "id": uuid4(),
                "user_id": uuid4(),
                "user_name": "John Doe",
                "method": "GET",
                "path": "/api/v1/sites",
                "status_code": 200,
                "duration_ms": 150,
                "ip_address": "10.0.0.1",
                "created_at": datetime.now(UTC),
            }
        )

        dumped = response.model_dump(by_alias=True)

        assert "userId" in dumped
        assert "statusCode" in dumped
        assert "durationMs" in dumped
        assert "ipAddress" in dumped
        assert "createdAt" in dumped
        assert "status_code" not in dumped
        assert "duration_ms" not in dumped


class TestSqlLogResponseCamelCase:
    """SqlLogResponse and SqlLogStatsSummary must serialize with camelCase aliases."""

    def _sql_log_data(self) -> dict:
        return {
            "id": uuid4(),
            "request_id": uuid4(),
            "user_id": uuid4(),
            "operation": "UPDATE",
            "table_name": "batiment",
            "statement": "UPDATE batiment SET nom = :nom",
            "rows_affected": 1,
            "duration_ms": 12.5,
            "created_at": datetime.now(UTC),
        }

    def test_dump_by_alias_uses_camel_case_keys(self):
        response = SqlLogResponse.model_validate(self._sql_log_data())

        dumped = response.model_dump(by_alias=True)

        assert "requestId" in dumped
        assert "tableName" in dumped
        assert "rowsAffected" in dumped
        assert "durationMs" in dumped
        assert "createdAt" in dumped
        assert "table_name" not in dumped

    def test_stats_summary_dump_by_alias_uses_camel_case_keys(self):
        summary = SqlLogStatsSummary.model_validate(
            {
                "total_queries": 10,
                "operations_count": {"UPDATE": 10},
                "tables_count": {"batiment": 10},
                "avg_duration_ms": 5.0,
                "slowest_queries": [self._sql_log_data()],
            }
        )

        dumped = summary.model_dump(by_alias=True)

        assert "totalQueries" in dumped
        assert "operationsCount" in dumped
        assert "avgDurationMs" in dumped
        assert "slowestQueries" in dumped
        assert "total_queries" not in dumped
