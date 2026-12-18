"""Domain route modules extracted from app.py."""
from .ai_task_routes import register_ai_task_routes
from .ideashell_routes import register_ideashell_routes
from .library_routes import register_library_routes
from .live_ws_routes import register_live_ws_routes
from .recording_routes import register_recording_routes
from .settings_service import register_settings_service
from .summary_routes import register_summary_routes

__all__ = [
    "register_ai_task_routes",
    "register_ideashell_routes",
    "register_library_routes",
    "register_live_ws_routes",
    "register_recording_routes",
    "register_settings_service",
    "register_summary_routes",
]
