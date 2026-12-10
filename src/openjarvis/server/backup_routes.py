"""Status and manual trigger for durable-state backups (``/v1/system/backup``).

Mounted by ``jarvis serve`` when :mod:`openjarvis.server.persistence` is
configured. Both routes sit under ``/v1`` and are therefore protected by the
API-key middleware.
"""

import asyncio
from typing import Any, Dict

from fastapi import APIRouter, Request


def build_router() -> APIRouter:
    router = APIRouter(prefix="/v1/system/backup", tags=["backup"])

    @router.get("")
    async def backup_status(request: Request) -> Dict[str, Any]:
        manager = getattr(request.app.state, "backup_manager", None)
        if manager is None:
            return {"enabled": False, "configured": False}
        return {"configured": True, **manager.status.as_dict()}

    @router.post("")
    async def backup_run(request: Request) -> Dict[str, Any]:
        manager = getattr(request.app.state, "backup_manager", None)
        if manager is None:
            return {"enabled": False, "configured": False, "uploaded": False}
        uploaded = await asyncio.to_thread(manager.backup_now, True)
        return {"configured": True, "uploaded": uploaded, **manager.status.as_dict()}

    return router


def mount(app: Any, manager: Any) -> None:
    """Attach *manager*, its routes and the final-snapshot shutdown hook.

    The final snapshot must run inside the application's shutdown phase:
    uvicorn re-raises the captured SIGTERM once it has shut down, which ends
    the process before code after ``server.run()`` gets a chance to run.
    """
    app.state.backup_manager = manager

    async def _final_backup() -> None:
        await asyncio.to_thread(manager.stop, True)

    app.router.on_shutdown.append(_final_backup)
    first_new = len(app.router.routes)
    app.include_router(build_router())
    new_routes = app.router.routes[first_new:]
    del app.router.routes[first_new:]
    app.router.routes[0:0] = new_routes


__all__ = ["build_router", "mount"]
