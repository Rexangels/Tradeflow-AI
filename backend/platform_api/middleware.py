from urllib.parse import urlparse

from django.conf import settings
from django.http import HttpResponse


class SimpleCorsMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method == "OPTIONS":
            response = HttpResponse(status=204)
        else:
            response = self.get_response(request)
        origin = request.headers.get("Origin")
        parsed_origin = urlparse(origin or "")
        try:
            origin_port = parsed_origin.port
        except ValueError:
            origin_port = None
        is_local_desktop_origin = (
            parsed_origin.scheme == "http"
            and parsed_origin.hostname in {"localhost", "127.0.0.1"}
            and origin_port is not None
        )
        if origin and (origin in settings.CORS_ALLOWED_ORIGINS or is_local_desktop_origin):
            response["Access-Control-Allow-Origin"] = origin
            response["Access-Control-Allow-Credentials"] = "true"
            response["Access-Control-Allow-Headers"] = "Content-Type"
            response["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
        return response
