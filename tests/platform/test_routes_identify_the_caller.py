from fastapi.routing import APIRoute, iter_route_contexts

from app.api.main import app
from app.auth.authentication import authorize_user

PUBLIC = {
    "/docs", "/docs/oauth2-redirect", "/redoc", "/metrics", "/health", "/health/live", "/health/ready",
    "/auth/methods", "/.well-known/oauth-authorization-server", "/ingestors", "/ingestors/details",
}


def _dependencies(dependant):
    yield dependant.call
    for dependency in dependant.dependencies:
        yield from _dependencies(dependency)


def test_every_route_outside_sign_in_identifies_the_caller():
    routes = [(context.path, context.original_route) for context in iter_route_contexts(app.routes)
              if isinstance(context.original_route, APIRoute)]
    assert len(routes) > 200
    unchecked = sorted(
        f"{','.join(route.methods)} {path}" for path, route in routes
        if path not in PUBLIC and not path.startswith("/oauth/") and authorize_user not in _dependencies(route.dependant)
    )
    assert unchecked == [], "Take the caller from Depends(authorize_user), which also applies the privilege mode, or list the route in PUBLIC"
