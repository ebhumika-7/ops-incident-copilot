from fastapi.testclient import TestClient

from app.main import app

# Not used as a context manager, so the lifespan (and the database pool) is skipped.
client = TestClient(app)


def test_health_ok():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
