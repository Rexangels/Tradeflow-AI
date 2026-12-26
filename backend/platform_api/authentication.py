"""Session writes use DRF SessionAuthentication, including a protected login."""
from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.views.decorators.http import require_GET


@require_GET
def csrf_token(request):
    return JsonResponse({"csrfToken": get_token(request)})
