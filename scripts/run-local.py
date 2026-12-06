#!/usr/bin/env python3

import os

import uvicorn
from dotenv import load_dotenv

if __name__ == "__main__":
    load_dotenv(".env")
    uvicorn.run(
        "buymeapie_api.app:create_app",
        factory=True,
        host="127.0.0.1",
        port=int(os.environ.get("API_PORT") or "8000"),
        reload=True,
        reload_dirs=["buymeapie_api"],
    )
