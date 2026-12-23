"""Applied to every request: a size limit, headers for the browser, and counting errors."""

from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import monitoring
from app.config import settings

# The largest upload is a notice attachment of 5 MB.
MAX_BODY = 6_000_000

HEADERS = {
    # Answers hold personal data, so no browser or proxy may keep them.
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}
API_HEADERS = {"Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'"}
HTTPS_HEADERS = {"Strict-Transport-Security": "max-age=31536000"}


class _TooLarge(Exception):
    pass


class Guard:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # FastAPI turns an error while it reads the body into a 400, so the size that is announced
        # is checked first. A body without one is cut off below.
        announced = dict(scope["headers"]).get(b"content-length", b"0")
        started = False
        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > MAX_BODY:
                raise _TooLarge
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                extra = HEADERS | (HTTPS_HEADERS if settings.secure_cookies else {})
                if scope["path"].startswith("/api/"):
                    extra |= API_HEADERS
                for name, value in extra.items():
                    headers.setdefault(name, value)
            await send(message)

        try:
            if announced.isdigit() and int(announced) > MAX_BODY:
                raise _TooLarge
            await self.app(scope, limited_receive, guarded_send)
        except _TooLarge:
            if started:
                raise
            response = JSONResponse({"detail": "This is too large to send."}, 413)
            await response(scope, receive, guarded_send)
        except Exception as error:
            # The address as written in the code, without anyone's id. The message of the error
            # is left out too, because it can quote what was typed.
            route = getattr(scope.get("route"), "path", "an unknown address")
            monitoring.note(
                monitoring.Trouble.ERROR, f"{scope['method']} {route}: {type(error).__name__}"
            )
            raise
