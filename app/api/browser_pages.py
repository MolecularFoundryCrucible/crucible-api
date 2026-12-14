"""The HTML pages the API shows a browser during sign-in, device approval and password links."""
import base64
import secrets
from functools import cache
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.templating import Jinja2Templates
from itsdangerous import BadData, URLSafeTimedSerializer

from app.config import get_secret, get_settings

templates = Jinja2Templates(directory=Path(__file__).resolve().parents[1] / "templates")
_MARK_FILES = {"orcid": "orcid_id.svg", "berkeley-lab": "berkeley_lab.svg"}


@cache
def mark_uri(mark: str) -> str:
    """A shipped mark as a data: URI, for clients that draw provider icons themselves."""
    svg = (Path(templates.env.loader.searchpath[0]) / "marks" / _MARK_FILES[mark]).read_bytes()
    return "data:image/svg+xml;base64," + base64.b64encode(svg).decode()


def browser_headers(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _logo_sources() -> str:
    logos = {provider.logo_uri for provider in get_settings().auth.providers if provider.logo_uri}
    sources = sorted({"data:" if logo.startswith("data:") else "{0.scheme}://{0.netloc}".format(urlsplit(logo)) for logo in logos})
    return f" img-src {' '.join(sources)};" if sources else ""


def page(request: Request, template: str, context: dict, status: int = 200, *, form_action: str = "'none'", scripts: bool = False) -> Response:
    """A template under a CSP that allows only its own nonced style, and its nonced scripts when `scripts` is set."""
    style_nonce, script_nonce = secrets.token_urlsafe(16), secrets.token_urlsafe(16)
    response = templates.TemplateResponse(request, template, {**context, "style_nonce": style_nonce, "script_nonce": script_nonce}, status_code=status)
    script_src = f" script-src 'nonce-{script_nonce}';" if scripts else ""
    response.headers["Content-Security-Policy"] = f"default-src 'none'; style-src 'nonce-{style_nonce}';{script_src}{_logo_sources()} base-uri 'none'; form-action {form_action}; frame-ancestors 'none'"
    response.headers["X-Frame-Options"] = "DENY"
    return browser_headers(response)


async def secret_key() -> str:
    return await run_in_threadpool(get_secret, "CRUCIBLE_SECRET_KEY")


def signed_cookie(request: Request, serializer: URLSafeTimedSerializer, cookie: str, max_age: int, *fields: str) -> dict | None:
    """The cookie's signed payload when it is fresh and every field is a string, else None."""
    try:
        data = serializer.loads(request.cookies.get(cookie, ""), max_age=max_age)
    except BadData:
        return None
    return data if isinstance(data, dict) and all(isinstance(data.get(field), str) for field in fields) else None
