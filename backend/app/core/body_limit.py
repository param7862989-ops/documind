from fastapi import HTTPException, status

from app.config import settings

MB = 1024 * 1024


class BodySizeLimitMiddleware:
    """
    Stops reading a request once its body is larger than the route allows.
    Counts bytes as they arrive, so a missing or false Content-Length does not help the caller.
    """

    def __init__(self, app, upload_path: str):
        self.app = app
        self.upload_path = upload_path

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        # The extra megabyte leaves room for the multipart wrapping around the file.
        limit = MB + (settings.MAX_FILE_SIZE_MB * MB if scope["path"] == self.upload_path else 0)
        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail=f"Request is too large. The limit is {limit // MB} MB.",
                )
            return message

        return await self.app(scope, limited_receive, send)
