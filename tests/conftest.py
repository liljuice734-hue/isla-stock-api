import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db import meta
from app.demo import fill
from app.main import create_app

PASSWORD = "only-for-tests"


@pytest.fixture
def api(tmp_path):
    """The service with the invented data. Set TEST_DATABASE_URL to an empty PostgreSQL database to test with that."""
    url = os.environ.get("TEST_DATABASE_URL")
    app = create_app(url or f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    if url:
        with app.state.engine.begin() as c:
            c.execute(text("TRUNCATE " + ", ".join(t.name for t in meta.sorted_tables) + " RESTART IDENTITY CASCADE"))
    key = fill(app.state.engine, PASSWORD)
    with TestClient(app) as client:
        client.app_key = {"Authorization": f"Bearer {key}"}

        def sign_in(role):
            answer = client.post("/v1/sign-in", json={"email": f"{role}@stock.example", "password": PASSWORD})
            return {"Authorization": f"Bearer {answer.json()['token']}"}

        client.role = sign_in
        yield client
