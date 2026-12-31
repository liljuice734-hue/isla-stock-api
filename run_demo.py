"""Try it with invented data: python run_demo.py. The demo database is made again on every start."""

import os
import secrets
import sys
import threading
from pathlib import Path

import uvicorn
from fastapi.responses import FileResponse

from app.demo import fill
from app.main import create_app

PORT = int(os.environ.get("DEMO_PORT", "8070"))
data = Path(__file__).parent / "data"
data.mkdir(exist_ok=True)
name = os.environ.get("DEMO_DB", "demo.db")
for old in data.glob(f"{name}*"):
    old.unlink()

password = os.environ.get("DEMO_PASSWORD") or secrets.token_urlsafe(9)
app = create_app(f"sqlite:///{(data / name).as_posix()}")
key = os.environ.get("DEMO_KEY")
made = fill(app.state.engine, password)
if key:  # lets the demo shop know the key before this starts
    from sqlalchemy import update

    from app.db import keys
    from app.security import digest

    with app.state.engine.begin() as c:
        c.execute(update(keys).values(secret=digest(key)))
    made = key


@app.get("/", include_in_schema=False)
def page():
    return FileResponse(Path(__file__).parent / "app" / "web" / "demo.html")


@app.get("/demo/start", include_in_schema=False)
def start():
    """Only in the demo: gives the demo page its app key and staff sign-in."""
    return {"key": made, "email": "admin@stock.example", "password": password}


def stop_with_parent():
    """The demo shop starts this program and holds its input open. When the shop ends, so does this."""
    sys.stdin.read()
    os._exit(0)


if __name__ == "__main__":
    if os.environ.get("DEMO_STOP_WITH_PARENT"):
        threading.Thread(target=stop_with_parent, daemon=True).start()
    print(f"\n  Demo page:     http://127.0.0.1:{PORT}\n  Documentation: http://127.0.0.1:{PORT}/docs"
          f"\n  Sign in as admin@stock.example, staff@stock.example or viewer@stock.example\n  Password: {password}\n", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
