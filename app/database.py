import sqlite3
import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, List
import psycopg
from azure.cosmos import CosmosClient, PartitionKey
from app.models import IncidentAnalysis, IncidentRecord, IncidentReviewRequest, ReviewHistoryEntry


@dataclass(frozen=True)
class IncidentMetrics:
    total_count: int
    needs_review_count: int
    high_severity_count: int


def _escape_like(value: str) -> str:
    return value.replace("!", "!!").replace("%", "!%").replace("_", "!_")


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
                "created_by_id": "ALTER TABLE incidents ADD COLUMN created_by_id TEXT",
                "created_by_name": "ALTER TABLE incidents ADD COLUMN created_by_name TEXT",
                "reviewer": "ALTER TABLE incidents ADD COLUMN reviewer TEXT",
                "reviewer_id": "ALTER TABLE incidents ADD COLUMN reviewer_id TEXT",
                "review_notes": "ALTER TABLE incidents ADD COLUMN review_notes TEXT",
                "updated_at": "ALTER TABLE incidents ADD COLUMN updated_at TEXT",
                "resolved_at": "ALTER TABLE incidents ADD COLUMN resolved_at TEXT",
                "review_history": "ALTER TABLE incidents ADD COLUMN review_history TEXT NOT NULL DEFAULT '[]'",
            }
            for column, statement in migrations.items():
                if column not in columns:
                    connection.execute(statement)

    def save(
        self,
        request_id: str,
        description: str,
        analysis: IncidentAnalysis,
        created_by_id: str | None = None,
        created_by_name: str | None = None,
    ) -> IncidentRecord:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO incidents (
                    request_id, description, analysis, created_at, created_by_id, created_by_name
                )
                VALUES (?, ?, ?, datetime('now'), ?, ?)
                """,
                (request_id, description, analysis.model_dump_json(), created_by_id, created_by_name),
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

    def list(
        self,
        limit: int = 100,
        status: str | None = None,
        severity: str | None = None,
    ) -> list[IncidentRecord]:
        records, _ = self.list_page(limit=limit, status=status, severity=severity)
        return records

    def list_page(
        self,
        limit: int = 100,
        offset: int = 0,
        status: str | None = None,
        severity: str | None = None,
        search: str | None = None,
        created_from: date | None = None,
        created_to: date | None = None,
    ) -> tuple[List[IncidentRecord], IncidentMetrics]:
        conditions = []
        parameters = []
        if status is not None:
            conditions.append("status = ?")
            parameters.append(status)
        if severity is not None:
            conditions.append("json_extract(analysis, '$.severity') = ?")
            parameters.append(severity)
        if search is not None:
            conditions.append(
                "(request_id LIKE ? ESCAPE '!' OR description LIKE ? ESCAPE '!' "
                "OR json_extract(analysis, '$.summary') LIKE ? ESCAPE '!')"
            )
            search_pattern = f"%{_escape_like(search)}%"
            parameters.extend([search_pattern, search_pattern, search_pattern])
        if created_from is not None:
            conditions.append("date(created_at) >= ?")
            parameters.append(created_from.isoformat())
        if created_to is not None:
            conditions.append("date(created_at) <= ?")
            parameters.append(created_to.isoformat())

        # Build WHERE clause only if conditions exist; prevents invalid SQL syntax
        if conditions:
            where_clause = " WHERE " + " AND ".join(conditions)
        else:
            where_clause = ""

        count_query = (
            "SELECT COUNT(*), "
            "COALESCE(SUM(CASE WHEN status IN ('new', 'reviewing') THEN 1 ELSE 0 END), 0), "
            "COALESCE(SUM(CASE WHEN json_extract(analysis, '$.severity') "
            "IN ('high', 'critical') THEN 1 ELSE 0 END), 0) "
            "FROM incidents"
            + where_clause
        )
        query = "SELECT * FROM incidents" + where_clause
        query_parameters = list(parameters)
        query += " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?"
        query_parameters.extend([limit, offset])

        with self._connect() as connection:
            counts = connection.execute(count_query, parameters).fetchone()
            rows = connection.execute(query, query_parameters).fetchall()
        metrics = IncidentMetrics(
            total_count=counts[0],
            needs_review_count=counts[1],
            high_severity_count=counts[2],
        )
        return [self._to_record(row) for row in rows], metrics

    def update_review(
        self,
        request_id: str,
        review: IncidentReviewRequest,
        reviewer_id: str | None = None,
        reviewer_name: str | None = None,
    ) -> IncidentRecord:
        current = self.get_by_request_id(request_id)
        changed_at = datetime.now(timezone.utc).isoformat()
        history = [entry.model_dump(mode="json") for entry in current.review_history]
        history.append(
            ReviewHistoryEntry(
                status=review.status,
                reviewer=reviewer_name,
                reviewer_id=reviewer_id,
                notes=review.notes,
                changed_at=changed_at,
            ).model_dump(mode="json")
        )
        resolved_at = changed_at if review.status in {"resolved", "closed"} else None
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE incidents
                SET status = ?, reviewer = ?, reviewer_id = ?, review_notes = ?, updated_at = ?,
                resolved_at = ?, review_history = ?
                WHERE request_id = ?
                """,
                (
                    review.status,
                    reviewer_name,
                    reviewer_id,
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
            created_by_id=row["created_by_id"],
            created_by_name=row["created_by_name"],
            reviewer=row["reviewer"],
            reviewer_id=row["reviewer_id"],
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
                ALTER TABLE incidents ADD COLUMN IF NOT EXISTS created_by_id TEXT;
                ALTER TABLE incidents ADD COLUMN IF NOT EXISTS created_by_name TEXT;
                ALTER TABLE incidents ADD COLUMN IF NOT EXISTS reviewer TEXT;
                ALTER TABLE incidents ADD COLUMN IF NOT EXISTS reviewer_id TEXT;
                ALTER TABLE incidents ADD COLUMN IF NOT EXISTS review_notes TEXT;
                ALTER TABLE incidents ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ;
                ALTER TABLE incidents ADD COLUMN IF NOT EXISTS resolved_at TIMESTAMPTZ;
                ALTER TABLE incidents ADD COLUMN IF NOT EXISTS review_history JSONB NOT NULL DEFAULT '[]'::jsonb;
                """
            )

    def save(
        self,
        request_id: str,
        description: str,
        analysis: IncidentAnalysis,
        created_by_id: str | None = None,
        created_by_name: str | None = None,
    ) -> IncidentRecord:
        with psycopg.connect(**self._connection_kwargs) as connection:
            row = connection.execute(
                """
                INSERT INTO incidents (
                    request_id, description, analysis, created_by_id, created_by_name
                )
                VALUES (%s, %s, %s::jsonb, %s, %s)
                RETURNING id, request_id, description, analysis, created_at, status,
                          created_by_id, created_by_name, reviewer, reviewer_id,
                          review_notes, updated_at, resolved_at, review_history
                """,
                (
                    request_id,
                    description,
                    analysis.model_dump_json(),
                    created_by_id,
                    created_by_name,
                ),
            ).fetchone()
        if row is None:
            raise RuntimeError("PostgreSQL incident insertion returned no row")
        return self._to_record(row)

    def list(
        self,
        limit: int = 100,
        status: str | None = None,
        severity: str | None = None,
    ) -> list[IncidentRecord]:
        records, _ = self.list_page(limit=limit, status=status, severity=severity)
        return records

    def list_page(
        self,
        limit: int = 100,
        offset: int = 0,
        status: str | None = None,
        severity: str | None = None,
        search: str | None = None,
        created_from: date | None = None,
        created_to: date | None = None,
    ) -> tuple[List[IncidentRecord], IncidentMetrics]:
        conditions = []
        parameters = []
        if status is not None:
            conditions.append("status = %s")
            parameters.append(status)
        if severity is not None:
            conditions.append("analysis ->> 'severity' = %s")
            parameters.append(severity)
        if search is not None:
            conditions.append(
                "(request_id ILIKE %s ESCAPE '!' OR description ILIKE %s ESCAPE '!' "
                "OR analysis ->> 'summary' ILIKE %s ESCAPE '!')"
            )
            search_pattern = f"%{_escape_like(search)}%"
            parameters.extend([search_pattern, search_pattern, search_pattern])
        if created_from is not None:
            conditions.append("created_at >= (%s::date::timestamp AT TIME ZONE 'UTC')")
            parameters.append(created_from)
        if created_to is not None:
            conditions.append("created_at < ((%s::date + 1)::timestamp AT TIME ZONE 'UTC')")
            parameters.append(created_to)

        where_clause = " WHERE " + " AND ".join(conditions) if conditions else ""
        count_query = (
            "SELECT COUNT(*), "
            "COALESCE(SUM(CASE WHEN status IN ('new', 'reviewing') THEN 1 ELSE 0 END), 0), "
            "COALESCE(SUM(CASE WHEN analysis ->> 'severity' "
            "IN ('high', 'critical') THEN 1 ELSE 0 END), 0) "
            "FROM incidents"
            + where_clause
        )
        query = """
            SELECT id, request_id, description, analysis, created_at, status,
                   created_by_id, created_by_name, reviewer, reviewer_id,
                   review_notes, updated_at, resolved_at, review_history
            FROM incidents
        """ + where_clause + " ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s"
        query_parameters = [*parameters, limit, offset]

        with psycopg.connect(**self._connection_kwargs) as connection:
            counts = connection.execute(count_query, parameters).fetchone()
            rows = connection.execute(query, query_parameters).fetchall()
        metrics = IncidentMetrics(
            total_count=counts[0],
            needs_review_count=counts[1],
            high_severity_count=counts[2],
        )
        return [self._to_record(row) for row in rows], metrics

    def update_review(
        self,
        request_id: str,
        review: IncidentReviewRequest,
        reviewer_id: str | None = None,
        reviewer_name: str | None = None,
    ) -> IncidentRecord:
        changed_at = datetime.now(timezone.utc)
        current = self.get_by_request_id(request_id)
        history = [entry.model_dump(mode="json") for entry in current.review_history]
        history.append(
            ReviewHistoryEntry(
                status=review.status,
                reviewer=reviewer_name,
                reviewer_id=reviewer_id,
                notes=review.notes,
                changed_at=changed_at,
            ).model_dump(mode="json")
        )
        resolved_at = changed_at if review.status in {"resolved", "closed"} else None
        with psycopg.connect(**self._connection_kwargs) as connection:
            row = connection.execute(
                """
                UPDATE incidents
                SET status = %s, reviewer = %s, reviewer_id = %s, review_notes = %s, updated_at = %s,
                    resolved_at = %s, review_history = %s::jsonb
                WHERE request_id = %s
                RETURNING id, request_id, description, analysis, created_at, status,
                          created_by_id, created_by_name, reviewer, reviewer_id,
                          review_notes, updated_at, resolved_at, review_history
                """,
                (
                    review.status,
                    reviewer_name,
                    reviewer_id,
                    review.notes,
                    changed_at,
                    resolved_at,
                    json.dumps(history),
                    request_id,
                ),
            ).fetchone()
        if row is None:
            raise LookupError(f"Incident {request_id} was not found")
        return self._to_record(row)

    def get_by_request_id(self, request_id: str) -> IncidentRecord:
        with psycopg.connect(**self._connection_kwargs) as connection:
            row = connection.execute(
                """
                SELECT id, request_id, description, analysis, created_at, status,
                       created_by_id, created_by_name, reviewer, reviewer_id,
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
            created_by_id=row[6],
            created_by_name=row[7],
            reviewer=row[8],
            reviewer_id=row[9],
            review_notes=row[10],
            updated_at=row[11],
            resolved_at=row[12],
            review_history=[
                ReviewHistoryEntry.model_validate(entry)
                for entry in (row[13] if isinstance(row[13], list) else json.loads(row[13]))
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

    def save(
        self,
        request_id: str,
        description: str,
        analysis: IncidentAnalysis,
        created_by_id: str | None = None,
        created_by_name: str | None = None,
    ) -> IncidentRecord:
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
            "created_by_id": created_by_id,
            "created_by_name": created_by_name,
            "reviewer": None,
            "reviewer_id": None,
            "review_notes": None,
            "updated_at": None,
            "resolved_at": None,
            "review_history": [],
        }
        saved = self._container.upsert_item(document)
        return self._to_record(saved)

    def list(
        self,
        limit: int = 100,
        status: str | None = None,
        severity: str | None = None,
    ) -> list[IncidentRecord]:
        records, _ = self.list_page(limit=limit, status=status, severity=severity)
        return records

    def list_page(
        self,
        limit: int = 100,
        offset: int = 0,
        status: str | None = None,
        severity: str | None = None,
        search: str | None = None,
        created_from: date | None = None,
        created_to: date | None = None,
    ) -> tuple[List[IncidentRecord], IncidentMetrics]:
        conditions = []
        filter_parameters = []
        if status is not None:
            conditions.append("c.status = @status")
            filter_parameters.append({"name": "@status", "value": status})
        if severity is not None:
            conditions.append("c.analysis.severity = @severity")
            filter_parameters.append({"name": "@severity", "value": severity})
        if search is not None:
            conditions.append(
                "(CONTAINS(c.request_id, @search, true) "
                "OR CONTAINS(c.description, @search, true) "
                "OR CONTAINS(c.analysis.summary, @search, true))"
            )
            filter_parameters.append({"name": "@search", "value": search})
        if created_from is not None:
            conditions.append("c.created_at >= @created_from")
            filter_parameters.append(
                {
                    "name": "@created_from",
                    "value": f"{created_from.isoformat()}T00:00:00+00:00",
                }
            )
        if created_to is not None:
            conditions.append("c.created_at <= @created_to")
            filter_parameters.append(
                {
                    "name": "@created_to",
                    "value": f"{created_to.isoformat()}T23:59:59.999999+00:00",
                }
            )

        where_clause = " WHERE " + " AND ".join(conditions) if conditions else ""
        metrics_query = (
            "SELECT VALUE { "
            "total_count: COUNT(1), "
            "needs_review_count: SUM(IIF(c.status IN ('new', 'reviewing'), 1, 0)), "
            "high_severity_count: SUM(IIF(c.analysis.severity IN ('high', 'critical'), 1, 0)) "
            "} FROM incidents c"
            + where_clause
        )
        metrics_results = self._container.query_items(
            query=metrics_query,
            parameters=filter_parameters,
            enable_cross_partition_query=True,
        )
        counts = next(
            iter(metrics_results),
            {"total_count": 0, "needs_review_count": 0, "high_severity_count": 0},
        )

        query = (
            "SELECT * FROM incidents c"
            + where_clause
            + " ORDER BY c.created_at DESC OFFSET @offset LIMIT @limit"
        )
        parameters = [
            *filter_parameters,
            {"name": "@offset", "value": offset},
            {"name": "@limit", "value": limit},
        ]
        documents = self._container.query_items(
            query=query,
            parameters=parameters,
            enable_cross_partition_query=True,
        )
        metrics = IncidentMetrics(
            total_count=int(counts.get("total_count", 0) or 0),
            needs_review_count=int(counts.get("needs_review_count", 0) or 0),
            high_severity_count=int(counts.get("high_severity_count", 0) or 0),
        )
        return [self._to_record(document) for document in documents], metrics

    def update_review(
        self,
        request_id: str,
        review: IncidentReviewRequest,
        reviewer_id: str | None = None,
        reviewer_name: str | None = None,
    ) -> IncidentRecord:
        document = self._container.read_item(item=request_id, partition_key=request_id)
        changed_at = datetime.now(timezone.utc).isoformat()
        history = document.get("review_history", [])
        history.append(
            {
                "status": review.status,
                "reviewer": reviewer_name,
                "reviewer_id": reviewer_id,
                "notes": review.notes,
                "changed_at": changed_at,
            }
        )
        document["status"] = review.status
        document["reviewer"] = reviewer_name
        document["reviewer_id"] = reviewer_id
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
            created_by_id=document.get("created_by_id"),
            created_by_name=document.get("created_by_name"),
            reviewer=document.get("reviewer"),
            reviewer_id=document.get("reviewer_id"),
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
