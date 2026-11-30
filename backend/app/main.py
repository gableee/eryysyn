import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from app.core.config import settings
from app.db.session import pool
from fastapi.middleware.cors import CORSMiddleware
from app.api import workspaces, documents, search, conversations
from app.services import claim_check   # the MODULE: tests swap warm_up for a fake


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Load the fact-check model now, so the first answer does not pay for it (seconds).
    # In a thread: startup does not wait, and the app serves requests while the model loads.
    # daemon=True: a load still running never keeps the server from stopping.
    # warm_up never raises. If it fails, the checker is paused (claim_check.FAILURE_PAUSE_SECONDS): answers in that
    # time are saved "not checked" without a load attempt, then the next answer tries the load once more.
    if settings.claim_check_warm_up:
        threading.Thread(target=claim_check.warm_up, name="claim-check-warm-up", daemon=True).start()
    yield


app = FastAPI(title="Eryysyn", lifespan=lifespan)
app.include_router(workspaces.router)
app.include_router(documents.router)
app.include_router(search.router)
app.include_router(conversations.router)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/health")
def health():
    with pool.connection() as conn:
        row = conn.execute("select 1").fetchone()
    return {"status": "ok", "db": row[0] == 1}
