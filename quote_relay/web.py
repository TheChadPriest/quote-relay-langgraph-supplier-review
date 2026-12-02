"""Local dashboard and streaming API."""
import json
import logging
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .contracts import RunRequest
from .graph import run_workflow, sample_purchase

STATIC = Path(__file__).with_name("static")
logger = logging.getLogger(__name__)
app = FastAPI(title="Quote Relay", version="1.0.0")
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/", include_in_schema=False)
def dashboard():
    return FileResponse(STATIC / "index.html")


@app.get("/api/sample")
def sample():
    return {
        "purchase": sample_purchase().model_dump(mode="json"),
        "llm_available": bool(os.getenv("OPENAI_API_KEY")),
    }


@app.post("/api/run")
async def run(request: RunRequest):
    if request.mode == "llm" and not os.getenv("OPENAI_API_KEY"):
        raise HTTPException(status_code=400, detail="Set OPENAI_API_KEY on the server to enable model mode.")

    async def events():
        try:
            async for record in run_workflow(request):
                yield json.dumps(record, ensure_ascii=False) + "\n"
        except Exception:
            logger.exception("Quote review stopped unexpectedly")
            yield json.dumps({
                "type": "error", "message": "The run stopped unexpectedly. Check the server log.",
            }) + "\n"

    return StreamingResponse(
        events(), media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
