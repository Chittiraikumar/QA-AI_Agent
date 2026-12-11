import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.routes import router
from app.db.session import init_db
from app.errors import install_handlers
from app.orchestrator import runner

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    n = runner.recover_interrupted()
    if n:
        logging.getLogger("app").warning("%d interrupted cycle(s) marked FAILED (resumable)", n)
    yield


app = FastAPI(title="Agent API", version="0.1.0", lifespan=lifespan)
install_handlers(app)
app.include_router(router)
