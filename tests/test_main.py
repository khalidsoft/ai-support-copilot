from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.incident_service import IncidentAnalyzer
from app.database import IncidentStore
from app.main import app, get_analyzer, get_incident_store, get_settings
from app.models import IncidentAnalysis
from app.rate_limit import reset_rate_limits
from app.settings import Settings


client = TestClient(app)
TEST_API_TOKEN = "test-api-token"


@pytest.fixture(autouse=True)
def clear_dependency_overrides(tmp_path):
    app.dependency_overrides.clear()
    reset_rate_limits()
    incident_store = IncidentStore(str(tmp_path / "incidents.db"))
    app.dependency_overrides[get_incident_store] = lambda: incident_store
    yield
    app.dependency_overrides.clear()
    reset_rate_limits()


def configure_authentication():
    app.dependency_overrides[get_settings] = lambda: Settings(
        openai_api_key="test-key",
        api_auth_token=TEST_API_TOKEN,
        rate_limit_requests=2,
    )


def test_health():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_returns_request_id():
    response = client.get("/health")
    assert response.headers["X-Request-ID"]


def test_client_request_id_is_preserved():
    response = client.get(
        "/health",
        headers={"X-Request-ID": "training-request-123"},
    )
    assert response.headers["X-Request-ID"] == "training-request-123"


def test_request_is_logged_as_safe_json(caplog):
    with caplog.at_level("INFO", logger="ai_support_copilot"):
        response = client.get(
            "/health",
            headers={"X-Request-ID": "logging-test-123"},
        )

    assert response.status_code == 200
    log_record = next(
        record for record in caplog.records if record.name == "ai_support_copilot"
    )
    log_entry = __import__("json").loads(log_record.message)
    assert log_entry["request_id"] == "logging-test-123"
    assert log_entry["method"] == "GET"
    assert log_entry["path"] == "/health"
    assert log_entry["status"] == 200
    assert "headers" not in log_entry
    assert "incident" not in log_entry


def test_analyze_incident_with_mocked_analyzer():
    mocked = IncidentAnalyzer.__new__(IncidentAnalyzer)
    mocked.analyze = AsyncMock(
        return_value=IncidentAnalysis(
            category="database",
            severity="high",
            summary="Database connectivity problems after deployment",
            potential_causes=["Connection configuration may have changed"],
            troubleshooting_steps=["Review stack traces", "Verify database connectivity"],
            requires_human_review=True,
        )
    )
    app.dependency_overrides[get_analyzer] = lambda: mocked
    configure_authentication()

    try:
        response = client.post(
            "/api/incidents/analyze",
            json={
                "description": "Our Java API returns 500 after deployment and users cannot process orders."
            },
            headers={"X-API-Key": TEST_API_TOKEN},
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["category"] == "database"
    assert body["severity"] == "high"
    assert body["requires_human_review"] is True


def test_analyzed_incident_is_saved_and_listed():
    configure_authentication()
    mock_analyzer = IncidentAnalyzer.__new__(IncidentAnalyzer)
    mock_analyzer.analyze = AsyncMock(
        return_value=IncidentAnalysis(
            category="database",
            severity="high",
            summary="Database connectivity problem",
            troubleshooting_steps=["Check database configuration"],
        )
    )
    app.dependency_overrides[get_analyzer] = lambda: mock_analyzer

    analyze_response = client.post(
        "/api/incidents/analyze",
        json={"description": "Database connections are failing."},
        headers={"X-API-Key": TEST_API_TOKEN},
    )

    history_response = client.get(
        "/api/incidents",
        headers={"X-API-Key": TEST_API_TOKEN},
    )

    assert analyze_response.status_code == 200
    assert history_response.status_code == 200
    records = history_response.json()
    assert len(records) == 1
    assert records[0]["description"] == "Database connections are failing."
    assert records[0]["request_id"] == analyze_response.headers["X-Request-ID"]


def test_empty_description_is_rejected():
    configure_authentication()
    response = client.post(
        "/api/incidents/analyze",
        json={"description": ""},
        headers={"X-API-Key": TEST_API_TOKEN},
    )
    assert response.status_code == 422


def test_missing_api_key_is_rejected():
    configure_authentication()
    response = client.post(
        "/api/incidents/analyze",
        json={"description": "Database queries are timing out."},
    )
    assert response.status_code == 401


def test_invalid_api_key_is_rejected():
    configure_authentication()
    response = client.post(
        "/api/incidents/analyze",
        json={"description": "Database queries are timing out."},
        headers={"X-API-Key": "wrong-token"},
    )
    assert response.status_code == 403


def test_rate_limit_is_enforced():
    configure_authentication()
    mock_analyzer = IncidentAnalyzer.__new__(IncidentAnalyzer)
    mock_analyzer.analyze = AsyncMock(
        return_value=IncidentAnalysis(
            category="other",
            severity="low",
            summary="Test incident",
            troubleshooting_steps=["Review the application logs"],
        )
    )
    app.dependency_overrides[get_analyzer] = lambda: mock_analyzer
    request = {
        "description": "Database queries are timing out.",
    }
    headers = {"X-API-Key": TEST_API_TOKEN}

    assert client.post("/api/incidents/analyze", json=request, headers=headers).status_code == 200
    assert client.post("/api/incidents/analyze", json=request, headers=headers).status_code == 200

    blocked = client.post("/api/incidents/analyze", json=request, headers=headers)
    assert blocked.status_code == 429
    assert blocked.headers["Retry-After"].isdigit()


def test_incident_review_is_saved_and_filtered():
    configure_authentication()
    store = app.dependency_overrides[get_incident_store]()
    analysis = IncidentAnalysis(
        category="application",
        severity="high",
        summary="Application is unavailable",
        troubleshooting_steps=["Check application logs"],
    )
    incident = store.save("review-request-1", "The application is unavailable.", analysis)

    first_response = client.patch(
        "/api/incidents/review-request-1/review",
        json={"status": "reviewing", "reviewer": "Ada", "notes": "Investigating"},
        headers={"X-API-Key": TEST_API_TOKEN},
    )
    second_response = client.patch(
        "/api/incidents/review-request-1/review",
        json={"status": "resolved", "reviewer": "Ada", "notes": "Root cause fixed"},
        headers={"X-API-Key": TEST_API_TOKEN},
    )

    assert first_response.status_code == 200
    assert second_response.status_code == 200
    body = second_response.json()
    assert body["status"] == "resolved"
    assert body["resolved_at"] is not None
    assert len(body["review_history"]) == 2

    filtered = client.get(
        "/api/incidents?status=resolved&severity=high",
        headers={"X-API-Key": TEST_API_TOKEN},
    )
    assert filtered.status_code == 200
    assert [record["request_id"] for record in filtered.json()] == [incident.request_id]


def test_review_unknown_incident_returns_404():
    configure_authentication()
    response = client.patch(
        "/api/incidents/missing-request/review",
        json={"status": "closed", "reviewer": "Ada"},
        headers={"X-API-Key": TEST_API_TOKEN},
    )
    assert response.status_code == 404
