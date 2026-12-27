import os

from django.core.asgi import get_asgi_application


os.environ.setdefault("DJANGO_SETTINGS_MODULE", "tradeflow_api.settings")

application = get_asgi_application()

from platform_api.services.startup import reconcile_on_startup

startup_ready = reconcile_on_startup()
