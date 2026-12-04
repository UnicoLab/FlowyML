"""WebSocket log subscriptions scoped to the selected run and execution attempt."""

import asyncio
import contextlib
from datetime import datetime

import anyio
from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect

from flowyml.ui.backend.security import is_websocket_authorized

router = APIRouter()

WS_POLICY_VIOLATION = 1008


async def _reject_unauthorized(websocket: WebSocket) -> bool:
    """Refuse an unauthenticated handshake. Returns True when rejected.

    Closing *before* accepting makes the handshake itself fail (Starlette
    answers HTTP 403), so an unauthorized client never reaches an open socket.
    Accepting first and closing afterwards would leave the client believing the
    connection succeeded.
    """
    if is_websocket_authorized(websocket.headers, websocket.cookies):
        return False

    await websocket.close(code=WS_POLICY_VIOLATION)
    return True


def _channel(run, step):
    return run["run_id"], run.get("project"), run.get("run_file_id") or run.get("start_time"), step


class ConnectionManager:
    def __init__(self):
        self.active_connections = {}
        self._lock = asyncio.Lock()

    async def connect(self, websocket, channel):
        await websocket.accept()
        async with self._lock:
            self.active_connections.setdefault(channel, set()).add(websocket)

    async def disconnect(self, websocket, channel):
        async with self._lock:
            peers = self.active_connections.get(channel)
            if peers is not None:
                peers.discard(websocket)
                if not peers:
                    del self.active_connections[channel]

    async def broadcast_log(self, run, step_name, log_content):
        async with self._lock:
            peers = set(self.active_connections.get(_channel(run, step_name), ()))
            peers.update(self.active_connections.get(_channel(run, "__all__"), ()))
        message = {"type": "log", "step": step_name, "content": log_content, "timestamp": datetime.now().isoformat()}
        for websocket in peers:
            with contextlib.suppress(Exception):
                await websocket.send_json(message)


manager = ConnectionManager()


async def _serve_logs(websocket, run_id, step_name, project):
    if await _reject_unauthorized(websocket):
        return
    from flowyml.ui.backend.routers.runs import _find_run

    try:
        run, _ = await anyio.to_thread.run_sync(_find_run, run_id, project)
    except HTTPException as exc:
        await websocket.close(code=1008, reason=f"Run selection failed (HTTP {exc.status_code})")
        return
    if run is None and project is not None:
        await websocket.close(code=1008, reason="Run not found in this project")
        return
    channel = _channel(run or {"run_id": run_id}, step_name)
    await manager.connect(websocket, channel)
    try:
        while True:
            try:
                if await asyncio.wait_for(websocket.receive_text(), timeout=30) == "ping":
                    await websocket.send_text("pong")
            except TimeoutError:
                await websocket.send_json({"type": "heartbeat"})
    except WebSocketDisconnect:
        pass
    finally:
        await manager.disconnect(websocket, channel)


@router.websocket("/ws/runs/{run_id}/logs")
async def websocket_logs(websocket: WebSocket, run_id: str, step_name: str = "__all__", project: str | None = None):
    await _serve_logs(websocket, run_id, step_name, project)


@router.websocket("/ws/runs/{run_id}/steps/{step_name}/logs")
async def websocket_step_logs(websocket: WebSocket, run_id: str, step_name: str, project: str | None = None):
    await _serve_logs(websocket, run_id, step_name, project)
