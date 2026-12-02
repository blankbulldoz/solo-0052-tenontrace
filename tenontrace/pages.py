from pathlib import Path

ASSETS = {
    "/static/workspace.css": "text/css",
    "/static/workspace.js": "text/javascript",
    "/static/http.js": "text/javascript",
    "/static/panels.js": "text/javascript",
    "/static/lane.js": "text/javascript",
    "/static/maintenance.js": "text/javascript",
}
ROOT = Path(__file__).resolve().parent


def asset(path):
    if path == "/":
        return (ROOT / "templates/workbench.html").read_bytes(), "text/html"
    content_type = ASSETS.get(path)
    if content_type:
        return (ROOT / path.lstrip("/")).read_bytes(), content_type
    return None
