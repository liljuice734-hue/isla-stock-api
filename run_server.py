"""Start the service: python run_server.py. Settings: DATABASE_URL, HOST and PORT."""

import os

import uvicorn

if __name__ == "__main__":
    uvicorn.run("app.main:from_environment", factory=True, host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8000")))
