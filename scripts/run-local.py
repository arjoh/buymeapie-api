#!/usr/bin/env python3

import os

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "buymeapie_api.app:create_app",
        factory=True,
        host="127.0.0.1",
        port=int(os.environ.get("API_PORT") or "8000"),
        root_path=os.environ.get("UVICORN_ROOT_PATH", ""),
        reload=True,
        reload_dirs=["buymeapie_api"],
    )
