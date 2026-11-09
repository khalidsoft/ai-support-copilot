import sqlite3
import json
from datetime import datetime, timezone
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator
import psycopg
from azure.cosmos import CosmosClient, PartitionKey
from app.models import IncidentAnalysis, IncidentRecord, IncidentReviewRequest, ReviewHistoryEntry


class IncidentStore:
    def __init__(self, database_path: str) -> None:
        self._database_path = database_path
        Path(database_path).parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self._database_path, timeout=30)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA busy_timeout = 30000")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS incidents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    request_id TEXT NOT NULL UNIQUE,
                    description TEXT NOT NULL,
                    analysis TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(incidents)").fetchall()
            }
            migrations = {
                "status": "ALTER TABLE incidents ADD COLUMN status TEXT NOT NULL DEFAULT 'new'",
                "reviewer": "ALTER TABLE incidents ADD COLUMN reviewer TEXT",
                "review_notes": "ALTER TABLE incidents ADD COLUMN review_notes TEXT",
                "updated_at": "ALTER TABLE incidents ADD COLUMN updated_at TEXT",
                "resolved_at": "ALTER TABLE incidents ADD COLUMN resolved_at TEXT",
                "review_history": "ALTER TABLE incidents ADD COLUMN review_history TEXT NOT NULL DEFAULT '[]'",
            }
            for column, statement in migrations.items():
                if column not in columns:
                    connection.execute(statement)

    def save(self, request_id: str, description: str, analysis: IncidentAnalysis) -> IncidentRecord:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO incidents (request_id, description, analysis, created_at)
                VALUES (?, ?, ?, datetime('now'))
                """,
                (request_id, description, analysis.model_dump_json()),
            )
            row = connection.execute(
                "SELECT * FROM incidents WHERE id = ?",
                (cursor.lastrowid or 0,),
            ).fetchone()
        if row is None:
            raise LookupError(f"Incident {cursor.lastrowid} was not found")
        return self._to_record(row)

    def get_by_id(self, incident_id: int) -> IncidentRecord:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM incidents WHERE id = ?",
                (incident_id,),
            ).fetchone()
        if row is None:
            raise LookupError(f"Incident {incident_id} was not found")
        return self._to_record(row)

    def list(self, limit: int = 100, status: str | None = None) -> list[IncidentRecord]:
        if status:
            with self._connect() as connection:
                rows = connection.execute(
                    """
                    SELECT * FROM incidents
                    WHERE status = ?
                    ORDER BY created_at DESC, id DESC
                    LIMIT ?
                    """,
                    (status, limit),
                ).fetchall()
            return [self._to_record(row) for row in rows]
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM incidents ORDER BY created_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._to_record(row) for row in rows]

    def update_review(self, request_id: str, review: IncidentReviewRequest) -> IncidentRecord:
        current = self.get_by_request_id(request_id)
        changed_at = datetime.now(timezone.utc).isoformat()
        history = [entry.model_dump(mode="json") for entry in current.review_history]
        history.append(
            ReviewHistoryEntry(
                status=review.status,
                reviewer=review.reviewer,
                notes=review.notes,
                changed_at=changed_at,
            ).model_dump(mode="json")
        )
        resolved_at = changed_at if review.status in {"resolved", "closed"} else None
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE incidents
                SET status = ?, reviewer = ?, review_notes = ?, updated_at = ?,
                resolved_at = ?, review_history = ?
                WHERE request_id = ?
                """,
                (
                    review.status,
                    review.reviewer,
                    review.notes,
                    changed_at,
                    resolved_at,
                    json.dumps(history),
                    request_id,
                ),
            )
            if cursor.rowcount == 0:
                raise LookupError(f"Incident {request_id} was not found")
        return self.get_by_request_id(request_id)

    def get_by_request_id(self, request_id: str) -> IncidentRecord:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM incidents WHERE request_id = ?",
                (request_id,),
            ).fetchone()
        if row is None:
            raise LookupError(f"Incident {request_id} was not found")
        return self._to_record(row)

    def _to_record(self, row: sqlite3.Row) -> IncidentRecord:
        import json
        return IncidentRecord(
            id=row["id"],
            request_id=row["request_id"],
            description=row["description"],
            analysis=IncidentAnalysis.model_validate_json(row["analysis"]),
            created_at=row["created_at"],
            status=row["status"],
            reviewer=row["reviewer"],
            review_notes=row["review_notes"],
            updated_at=row["updated_at"],
            resolved_at=row["resolved_at"],
            review_history=[ReviewHistoryEntry.model_validate(entry) for entry in json.loads(row["review_history"])],
        )


class PostgreSQLIncidentStore:
    def __init__(self, database_url: str, database_host: str = "", database_user: str = "", database_password: str = "", database_name: str = "", sslmode: str = "require") -> None:
        if database_url:
            self._connection_kwargs = {"conninfo": database_url}
        else:
            self._connection_kwargs = {
                "host": database_host,
                "user": database_user,
                "password": database_password,
                "dbname": database_name,
                "sslmode": sslmode,
            }
        self.initialize()

    def initialize(self) -> None:
        with psycopg.connect(**self._connection_kwargs) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS incidents (
                    id BIGSERIAL PRIMARY KEY,
                    request_id TEXT NOT NULL UNIQUE,
                    description TEXT NOT NULL,
                    analysis JSONB NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            connection.execute(
                """
                ALTER TABLE incidents ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'new';
                ALTER TABLE incidents ADD COLUMN IF NOT EXISTS reviewer TEXT;
                ALTER TABLE incidents ADD COLUMN IF NOT EXISTS review_notes TEXT;
                ALTER TABLE incidents ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ;
                ALTER TABLE incidents ADD COLUMN IF NOT EXISTS resolved_at TIMESTAMPTZ;
                ALTER TABLE incidents ADD COLUMN IF NOT EXISTS review_history JSONB NOT NULL DEFAULT '[]'::jsonb;
                """
            )

    def save(self, request_id: str, description: str, analysis: IncidentAnalysis) -> IncidentRecord:
        with psycopg.connect(**self._connection_kwargs) as connection:
            row = connection.execute(
                """
                INSERT INTO incidents (request_id, description, analysis)
                VALUES (%s, %s, %s::jsonb)
                RETURNING id, request_id, description, analysis, created_at
                """,
                (request_id, description, analysis.model_dump_json()),
            ).fetchone()
        if row is None:
            raise RuntimeError("PostgreSQL incident insertion returned no row")
        return self._to_record(row)

    def list(self, limit: int = 100) -> list[IncidentRecord]:
        with psycopg.connect(**self._connection_kwargs) as connection:
            rows = connection.execute(
                """
                SELECT id, request_id, description, analysis, created_at, status, reviewer,
                       review_notes, updated_at, resolved_at, review_history
                FROM incidents
                ORDER BY created_at DESC, id DESC
                LIMIT %s
                """,
                (limit,),
            ).fetchall()
        return [self._to_record(row) for row in rows]

    def update_review(self, request_id: str, review: IncidentReviewRequest) -> IncidentRecord:
        changed_at = datetime.now(timezone.utc)
        current = self.get_by_request_id(request_id)
        history = [entry.model_dump(mode="json") for entry in current.review_history]
        history.append(
            ReviewHistoryEntry(
                status=review.status,
                reviewer=review.reviewer,
                notes=review.notes,
                changed_at=changed_at,
            ).model_dump(mode="json")
        )
        resolved_at = changed_at if review.status in {"resolved", "closed"} else None
        with psycopg.connect(**self._connection_kwargs) as connection:
            row = connection.execute(
                """
                UPDATE incidents
                SET status = %s, reviewer = %s, review_notes = %s, updated_at = %s,
                    resolved_at = %s, review_history = %s::jsonb
                WHERE request_id = %s
                RETURNING id, request_id, description, analysis, created_at, status, reviewer,
                          review_notes, updated_at, resolved_at, review_history
                """,
                (review.status, review.reviewer, review.notes, changed_at, resolved_at,
                 json.dumps(history), request_id),
            ).fetchone()
        if row is None:
            raise LookupError(f"Incident {request_id} was not found")
        return self._to_record(row)

    def get_by_request_id(self, request_id: str) -> IncidentRecord:
        with psycopg.connect(**self._connection_kwargs) as connection:
            row = connection.execute(
                """
                SELECT id, request_id, description, analysis, created_at, status, reviewer,
                       review_notes, updated_at, resolved_at, review_history
                FROM incidents
                WHERE request_id = %s
                """,
                (request_id,),
            ).fetchone()
        if row is None:
            raise LookupError(f"Incident {request_id} was not found")
        return self._to_record(row)

    def _to_record(self, row: tuple) -> IncidentRecord:
        analysis = row[3]
        if isinstance(analysis, str):
            analysis = IncidentAnalysis.model_validate_json(analysis)
        else:
            analysis = IncidentAnalysis.model_validate(analysis)
        return IncidentRecord(
            id=row[0],
            request_id=row[1],
            description=row[2],
            analysis=analysis,
            created_at=row[4],
            status=row[5],
            reviewer=row[6],
            review_notes=row[7],
            updated_at=row[8],
            resolved_at=row[9],
            review_history=[
                ReviewHistoryEntry.model_validate(entry)
                for entry in (row[10] if isinstance(row[10], list) else json.loads(row[10]))
            ] if len(row) > 10 else [],
        )


class CosmosIncidentStore:
    def __init__(self, endpoint: str, key: str, database_name: str, container_name: str) -> None:
        client = CosmosClient(endpoint, credential=key)
        database = client.create_database_if_not_exists(id=database_name)
        self._container = database.create_container_if_not_exists(
            id=container_name,
            partition_key=PartitionKey(path="/request_id"),
        )

    def save(self, request_id: str, description: str, analysis: IncidentAnalysis) -> IncidentRecord:
        from time import time_ns
        from datetime import datetime, timezone

        document = {
            "id": request_id,
            "request_id": request_id,
            "record_id": time_ns(),
            "description": description,
            "analysis": analysis.model_dump(mode="json"),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "status": "new",
            "reviewer": None,
            "review_notes": None,
            "updated_at": None,
            "resolved_at": None,
            "review_history": [],
        }
        saved = self._container.upsert_item(document)
        return self._to_record(saved)

    def list(self, limit: int = 100) -> list[IncidentRecord]:
        documents = self._container.query_items(
            query="SELECT * FROM incidents c ORDER BY c.created_at DESC",
            enable_cross_partition_query=True,
        )
        return [self._to_record(document) for document in list(documents)[:limit]]

    def update_review(self, request_id: str, review: IncidentReviewRequest) -> IncidentRecord:
        document = self._container.read_item(item=request_id, partition_key=request_id)
        changed_at = datetime.now(timezone.utc).isoformat()
        history = document.get("review_history", [])
        history.append(
            {
                "status": review.status,
                "reviewer": review.reviewer,
                "notes": review.notes,
                "changed_at": changed_at,
            }
        )
        document["status"] = review.status
        document["reviewer"] = review.reviewer
        document["review_notes"] = review.notes
        document["updated_at"] = changed_at
        document["review_history"] = history
        if review.status in {"resolved", "closed"}:
            document["resolved_at"] = changed_at
        saved = self._container.replace_item(item=request_id, body=document)
        return self._to_record(saved)

    def _to_record(self, document: dict) -> IncidentRecord:
        return IncidentRecord(
            id=document["record_id"],
            request_id=document["request_id"],
            description=document["description"],
            analysis=IncidentAnalysis.model_validate(document["analysis"]),
            created_at=document["created_at"],
            status=document.get("status", "new"),
            reviewer=document.get("reviewer"),
            review_notes=document.get("review_notes"),
            updated_at=document.get("updated_at"),
            resolved_at=document.get("resolved_at"),
            review_history=[
                ReviewHistoryEntry.model_validate(entry)
                for entry in document.get("review_history", [])
            ],
        )


def create_incident_store(settings) -> IncidentStore | PostgreSQLIncidentStore | CosmosIncidentStore:
    if settings.cosmos_endpoint and settings.cosmos_key:
        return CosmosIncidentStore(
            settings.cosmos_endpoint,
            settings.cosmos_key,
            settings.cosmos_database,
            settings.cosmos_container,
        )
    if settings.database_url:
        return PostgreSQLIncidentStore(settings.database_url)
    if settings.database_host:
        return PostgreSQLIncidentStore(
            "",
            database_host=settings.database_host,
            database_user=settings.database_user,
            database_password=settings.database_password,
            database_name=settings.database_name,
            sslmode=settings.database_sslmode,
        )
    return IncidentStore(settings.database_path)
