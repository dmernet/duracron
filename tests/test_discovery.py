"""Check discovery against real requests to isolated instances."""
from fastapi.testclient import TestClient

from app import __version__
from app.main import create_app
from app.task_engine.parser import NODE_TYPES


def test_documented_workflow(client):
    spec = client.get("/openapi.json").json()
    paths = spec["paths"]
    info = client.get("/").json()["data"]
    meta = client.get(info["links"]["metadata"]).json()["data"]
    assert info["version"] == meta["engine_version"] == spec["info"]["version"] == __version__
    assert client.get(info["links"]["api"]).json()["data"] == info
    assert set(meta["node_types"]) == NODE_TYPES
    assert set(meta["discovery"].values()) <= paths.keys()
    assert all(client.get(url).status_code == 200 for url in info["links"].values())
    for key in ("methods", "functions", "plugins"):
        assert "items" in client.get(meta["discovery"][key]).json()["data"]

    def sample(path):
        return paths[path]["post"]["requestBody"]["content"]["application/json"]["example"]

    def post(path, code, body=None):
        response = client.post(path, json=body)
        assert response.status_code == code, response.text
        assert str(code) in paths[path]["post"]["responses"]
        return response.json()["data"]

    validate = "/api/v1/tasks/validate"
    assert post(validate, 200, sample(validate))["valid"]
    draft = post("/api/v1/tasks", 201, sample("/api/v1/tasks"))
    version = "/api/v1/tasks/{task_id}/versions/{version}"
    publish = version + "/publish"
    response = client.post(publish.format(**draft))
    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "published"
    for path in ("/api/v1/routes", "/api/v1/schedules"):
        assert post(path, 201, sample(path))["enabled"] is False
    run = version + "/run"
    response = client.post(run.format(**draft), json=sample(run))
    assert response.status_code == 201, response.text
    assert "201" in paths[run]["post"]["responses"]
    assert client.get("/tasks").status_code == 200
    assert "/tasks" not in paths


def test_instance_specific_contract(settings_factory):
    settings = settings_factory(admin_token="not-a-real-key", developer_tools=False,
                                debug_db_api=True, debug_db_write=False, metrics_enabled=False)
    with TestClient(create_app(settings)) as client:
        assert client.get("/").status_code == 200
        assert client.get("/api/v1/meta").status_code == 401
        response = client.get("/openapi.json")
        assert settings.admin_token not in response.text
        spec = response.json()
        paths = spec["paths"]
        assert "/metrics" not in paths
        assert "/debug/db/tables" in paths
        assert not any("/business/" in path or "/developer-tools/" in path for path in paths)
        assert paths["/api/v1/meta"]["get"]["security"] == [{"AdminBearer": []}]
        assert "security" not in paths["/"]["get"]
        assert "security" not in paths["/webhooks/{route_path}"]["post"]
        client.headers["Authorization"] = "Bearer " + settings.admin_token
        meta = client.get("/api/v1/meta").json()["data"]
        assert not meta["features"]["developer_tools"]
        assert set(meta["discovery"].values()) <= paths.keys()


def test_schema_integrity(client):
    spec = client.get("/openapi.json").json()
    definitions = spec["components"]["schemas"]
    assert set(definitions["TaskNode"]["discriminator"]["mapping"]) == NODE_TYPES
    assert "/debug/db/query" not in spec["paths"]

    def visit(value):
        if isinstance(value, dict):
            if "$ref" in value:
                assert value["$ref"].split("/")[-1] in definitions
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(spec)
    ids = set()
    for operations in spec["paths"].values():
        for operation in operations.values():
            assert operation["operationId"] not in ids
            ids.add(operation["operationId"])
            params = operation.get("parameters", [])
            assert len({(p["name"], p["in"]) for p in params}) == len(params)
