"""Settings > Data structure: ``GET /api/schema`` for the vendored viewer.

The vendored ``schema_router`` runs on the shared thread pool, so this route
calls its payload function on a named one. The databases are the ones
``create_app()`` declares. Structure only: the reply holds no row and no path.
"""

from __future__ import annotations

# Standard library imports
from typing import Any, Dict, List, Sequence

# Third-party imports
from fastapi import APIRouter, Depends, Request, Response

from app.webapp.middleware import require_authenticated
from app.webapp.route_pools import DATABASE_FILES, run_on
from src.schema_routes import SchemaDatabase, database_payload

router = APIRouter()


def _read(databases: Sequence[SchemaDatabase]) -> List[Dict[str, Any]]:
    return [database_payload(database) for database in databases]


@router.get("/api/schema", dependencies=[Depends(require_authenticated)])
async def get_schema(request: Request, response: Response) -> Dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    return {"databases": await run_on(DATABASE_FILES, _read, request.app.state.schema_databases)}
