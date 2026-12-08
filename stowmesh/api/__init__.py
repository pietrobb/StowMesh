"""HTTP API nad doménou Stowmeshu (FastAPI). Spustenie a správa tokenov: python -m stowmesh.api --help"""
from .app import create_app

__all__ = ["create_app"]
