import csv
import io
import json
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Iterator
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from playwright.sync_api import Browser, Page, Route, sync_playwright


APP_DIRECTORY = Path(__file__).parents[1] / "app"
TEST_API_TOKEN = "dashboard-test-token"


class QuietStaticHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


def create_incident(
    index: int,
    *,
    description: str | None = None,
    severity: str | None = None,
    status: str = "new",
    created_at: str = "2026-11-09T12:00:00Z",
) -> dict[str, object]:
    return {
        "id": index,
        "request_id": f"request-{index}",
        "description": description or f"Synthetic incident {index}",
        "analysis": {
            "category": "application",
            "severity": severity or ("high" if index % 2 else "low"),
            "summary": f"Incident {index} summary",
            "potential_causes": ["A synthetic potential cause"],
            "troubleshooting_steps": ["Check synthetic application logs"],
            "knowledge_sources": [],
            "requires_human_review": True,
        },
        "created_at": created_at,
        "status": status,
        "reviewer": None,
        "review_notes": None,
        "updated_at": None,
        "resolved_at": None,
        "review_history": [],
    }


def fulfill_api_request(route: Route, backend: dict[str, object]) -> None:
    request = route.request
    backend["requests"].append(
        {
            "method": request.method,
            "url": request.url,
            "headers": request.headers,
            "body": request.post_data,
        }
    )

    if request.method == "GET" and urlsplit(request.url).path == "/api/incidents":
        records = list(backend["records"])
        query = parse_qs(urlsplit(request.url).query)
        if query.get("status"):
            records = [record for record in records if record["status"] == query["status"][0]]
        if query.get("severity"):
            records = [
                record
                for record in records
                if record["analysis"]["severity"] == query["severity"][0]
            ]
        if query.get("search"):
            search_term = query["search"][0].casefold()
            records = [
                record
                for record in records
                if search_term
                in " ".join(
                    (
                        record["request_id"],
                        record["description"],
                        record["analysis"]["summary"],
                    )
                ).casefold()
            ]
        if query.get("created_from"):
            records = [
                record
                for record in records
                if record["created_at"][:10] >= query["created_from"][0]
            ]
        if query.get("created_to"):
            records = [
                record
                for record in records
                if record["created_at"][:10] <= query["created_to"][0]
            ]

        page = int(query.get("page", ["1"])[0])
        page_size = int(query.get("page_size", ["10"])[0])
        total_count = len(records)
        total_pages = (total_count + page_size - 1) // page_size
        needs_review_count = sum(
            record["status"] in {"new", "reviewing"} for record in records
        )
        high_severity_count = sum(
            record["analysis"]["severity"] in {"high", "critical"} for record in records
        )
        page_records = records[(page - 1) * page_size : page * page_size]
        route.fulfill(
            json=page_records,
            headers={
                "X-Total-Count": str(total_count),
                "X-Total-Pages": str(total_pages),
                "X-Page": str(page),
                "X-Page-Size": str(page_size),
                "X-Needs-Review-Count": str(needs_review_count),
                "X-High-Severity-Count": str(high_severity_count),
            },
        )
        return

    if request.method == "POST" and urlsplit(request.url).path == "/api/incidents/analyze":
        description = json.loads(request.post_data or "{}")["description"]
        analysis = {
            "category": "database",
            "severity": "high",
            "summary": "Synthetic database connectivity issue",
            "potential_causes": ["A synthetic connection configuration issue"],
            "troubleshooting_steps": ["Check the synthetic database connection"],
            "knowledge_sources": [
                {
                    "source_id": "oracle-ora-12170",
                    "title": "Oracle Database Error Help: ORA-12170",
                    "url": "https://docs.oracle.com/en/error-help/db/ora-12170/",
                }
            ],
            "requires_human_review": True,
        }
        backend["records"].insert(
            0,
            {
                **create_incident(
                    len(backend["records"]) + 1,
                    description=description,
                    severity="high",
                ),
                "analysis": analysis,
            },
        )
        route.fulfill(json=analysis)
        return

    if request.method == "PATCH" and "/review" in urlsplit(request.url).path:
        request_id = unquote(urlsplit(request.url).path.split("/")[-2])
        record = next(
            (item for item in backend["records"] if item["request_id"] == request_id),
            None,
        )
        if record is None:
            route.fulfill(status=404, json={"detail": "Incident was not found"})
            return
        review = json.loads(request.post_data or "{}")
        record.update(
            status=review["status"],
            reviewer=review["reviewer"],
            review_notes=review.get("notes"),
            updated_at="2026-11-10T12:00:00Z",
        )
        record["review_history"].append(
            {
                "status": review["status"],
                "reviewer": review["reviewer"],
                "notes": review.get("notes"),
                "changed_at": "2026-11-10T12:00:00Z",
            }
        )
        route.fulfill(json=record)
        return

    route.fulfill(status=404, json={"detail": "Unexpected test API request"})


@pytest.fixture(scope="session")
def dashboard_url() -> Iterator[str]:
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0),
        partial(QuietStaticHandler, directory=str(APP_DIRECTORY)),
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/static/index.html"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.fixture(scope="session")
def browser() -> Iterator[Browser]:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture
def dashboard(browser: Browser, dashboard_url: str) -> Iterator[tuple[Page, dict[str, object]]]:
    context = browser.new_context()
    page = context.new_page()
    backend: dict[str, object] = {
        "records": [],
        "requests": [],
    }
    page.route("**/api/**", lambda route: fulfill_api_request(route, backend))
    page.goto(dashboard_url)
    try:
        yield page, backend
    finally:
        context.close()


def connect_dashboard(page: Page) -> None:
    page.get_by_label("API token").fill(TEST_API_TOKEN)
    page.get_by_role("button", name="Save token").click()


def test_dashboard_token_search_filters_and_pagination(
    dashboard: tuple[Page, dict[str, object]],
) -> None:
    page, backend = dashboard
    backend["records"] = [
        create_incident(
            index,
            severity="high" if index % 2 else "low",
            status="resolved" if index == 11 else "new",
        )
        for index in range(12)
    ]

    connect_dashboard(page)
    page.locator(".incident-card").nth(9).wait_for()
    assert page.locator(".incident-card").count() == 10
    assert page.locator("#stat-total").inner_text() == "12"
    assert page.locator("#stat-open").inner_text() == "11"
    assert page.locator("#stat-high").inner_text() == "6"
    assert page.locator("#pagination-page").inner_text() == "Page 1 of 2"

    page.get_by_role("button", name="Next").click()
    page.locator("#pagination-page").get_by_text("Page 2 of 2").wait_for()
    assert page.locator(".incident-card").count() == 2

    with page.expect_response(
        lambda response: "/api/incidents?" in response.url
        and "search=Incident" in response.url
    ):
        page.get_by_role("searchbox", name="Search incidents").fill("Incident 11")
    page.locator(".incident-card").first.wait_for()
    assert page.locator(".incident-card").count() == 1
    assert page.locator(".incident-title").inner_text() == "Incident 11 summary"
    assert page.locator("#pagination-page").inner_text() == "Page 1 of 1"
    assert page.evaluate("sessionStorage.getItem('ai-support-copilot-api-token')") == TEST_API_TOKEN
    assert all(
        request["headers"].get("x-api-key") == TEST_API_TOKEN
        for request in backend["requests"]
    )

    with page.expect_response(
        lambda response: "/api/incidents?" in response.url and "status=resolved" in response.url
    ):
        page.get_by_label("Filter by review status").select_option("resolved")
    with page.expect_response(
        lambda response: "/api/incidents?" in response.url
        and "status=resolved" in response.url
        and "severity=high" in response.url
    ):
        page.get_by_label("Filter by severity").select_option("high")
    last_request = backend["requests"][-1]
    query = parse_qs(urlsplit(last_request["url"]).query)
    assert query["status"] == ["resolved"]
    assert query["severity"] == ["high"]
    assert page.locator("#stat-open").inner_text() == "0"
    assert page.locator("#stat-high").inner_text() == "1"
    assert len(backend["records"]) == 12


def test_dashboard_analyzes_incident_and_saves_human_review(
    dashboard: tuple[Page, dict[str, object]],
) -> None:
    page, backend = dashboard
    connect_dashboard(page)

    description = "Synthetic database timeout after a deployment."
    page.get_by_label("Incident description").fill(description)
    page.get_by_role("button", name="Analyze incident").click()

    result = page.locator("#analysis-result")
    result.wait_for(state="visible")
    assert result.get_by_role("heading", name="Synthetic database connectivity issue").is_visible()
    citation = page.locator(".analysis-result .knowledge-sources a")
    assert citation.inner_text() == "Oracle Database Error Help: ORA-12170"
    assert citation.get_attribute("href") == "https://docs.oracle.com/en/error-help/db/ora-12170/"
    assert citation.get_attribute("rel") == "noopener noreferrer"
    assert page.locator(".incident-card").count() == 1
    assert page.locator(".incident-description").inner_text() == description

    review_form = page.locator(".review-form")
    review_form.locator("select[name=status]").select_option("resolved")
    review_form.locator("input[name=reviewer]").fill("Test reviewer")
    review_form.locator("textarea[name=notes]").fill("Synthetic issue verified.")
    review_form.get_by_role("button", name="Save review").click()

    page.get_by_text("Review saved.").wait_for()
    assert page.locator(".incident-card .status-resolved").is_visible()
    analysis_request = next(
        request
        for request in backend["requests"]
        if request["method"] == "POST"
    )
    review_request = next(
        request
        for request in backend["requests"]
        if request["method"] == "PATCH"
    )
    assert json.loads(analysis_request["body"]) == {"description": description}
    assert json.loads(review_request["body"]) == {
        "status": "resolved",
        "reviewer": "Test reviewer",
        "notes": "Synthetic issue verified.",
    }
    assert analysis_request["headers"]["x-api-key"] == TEST_API_TOKEN
    assert review_request["headers"]["x-api-key"] == TEST_API_TOKEN


def test_dashboard_exports_all_matching_incidents_across_pages(
    dashboard: tuple[Page, dict[str, object]],
) -> None:
    page, backend = dashboard
    backend["records"] = [
        create_incident(
            index + 1,
            description=(
                '=HYPERLINK("https://example.test","open"),\nExport batch incident 1'
                if index == 0
                else f"Export batch incident {index + 1}"
            ),
            severity="high",
            status="new",
            created_at=(
                "2026-10-31T23:59:59+00:00"
                if index == 204
                else "2026-11-09T12:00:00+00:00"
            ),
        )
        for index in range(205)
    ]
    backend["records"].extend(
        [
            create_incident(206, description="Export batch closed incident", severity="high", status="closed"),
            create_incident(207, description="Export batch low incident", severity="low", status="new"),
            create_incident(208, description="Unrelated incident", severity="high", status="new"),
        ]
    )

    connect_dashboard(page)
    page.locator(".incident-card").first.wait_for()
    with page.expect_response(
        lambda response: "/api/incidents?" in response.url and "status=new" in response.url
    ):
        page.get_by_label("Filter by review status").select_option("new")
    with page.expect_response(
        lambda response: "/api/incidents?" in response.url
        and "status=new" in response.url
        and "severity=high" in response.url
    ):
        page.get_by_label("Filter by severity").select_option("high")
    with page.expect_response(
        lambda response: "/api/incidents?" in response.url and "search=Export" in response.url
    ):
        page.get_by_role("searchbox", name="Search incidents").fill("Export batch")
    with page.expect_response(
        lambda response: "/api/incidents?" in response.url
        and "created_from=2026-11-09" in response.url
    ):
        page.get_by_label("Created from date (UTC)").fill("2026-11-09")
    with page.expect_response(
        lambda response: "/api/incidents?" in response.url
        and "created_to=2026-11-09" in response.url
    ):
        page.get_by_label("Created through date (UTC)").fill("2026-11-09")
    assert page.locator("#stat-total").inner_text() == "204"
    assert page.locator("#stat-open").inner_text() == "204"
    assert page.locator("#stat-high").inner_text() == "204"

    with page.expect_download() as download_info:
        page.get_by_role("button", name="Export CSV").click()
    download = download_info.value
    assert download.suggested_filename.endswith(".csv")
    csv_text = Path(download.path()).read_text(encoding="utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(csv_text, newline="")))

    assert len(rows) == 204
    assert rows[0]["request_id"] == "request-1"
    assert rows[0]["description"] == (
        "'=HYPERLINK(\"https://example.test\",\"open\"),\nExport batch incident 1"
    )
    assert rows[-1]["request_id"] == "request-204"
    assert "Exported 204 matching incidents as CSV" in page.locator("#history-feedback").inner_text()

    export_requests = [
        request
        for request in backend["requests"]
        if request["method"] == "GET"
        and parse_qs(urlsplit(request["url"]).query).get("page_size") == ["100"]
    ]
    assert [parse_qs(urlsplit(request["url"]).query)["page"] for request in export_requests] == [
        ["1"],
        ["2"],
        ["3"],
    ]
    assert all(
        parse_qs(urlsplit(request["url"]).query)["status"] == ["new"]
        and parse_qs(urlsplit(request["url"]).query)["severity"] == ["high"]
        and parse_qs(urlsplit(request["url"]).query)["search"] == ["Export batch"]
        and parse_qs(urlsplit(request["url"]).query)["created_from"] == ["2026-11-09"]
        and parse_qs(urlsplit(request["url"]).query)["created_to"] == ["2026-11-09"]
        and request["headers"]["x-api-key"] == TEST_API_TOKEN
        for request in export_requests
    )
