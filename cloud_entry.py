"""Entrypoint Cloud Terpadu (1 Port) untuk Deploy di Render, Railway, atau Docker."""
import os
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI

from hrm_app.main import create_app
from hrm_app.seed_data import seed_database


@asynccontextmanager
async def cloud_lifespan(app: FastAPI):
    seed_database(theme_key="manufaktur", force_reset=False)
    yield


def create_cloud_app() -> FastAPI:
    base_app = create_app()
    base_app.router.lifespan_context = cloud_lifespan
    return base_app


app = create_cloud_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    print(f"[HRM Kel. 12 Cloud] http://127.0.0.1:{port}")
    uvicorn.run("cloud_entry:app", host="0.0.0.0", port=port, reload=False)
