import os

from django.core.wsgi import get_wsgi_application


os.environ.setdefault("DJANGO_SETTINGS_MODULE", "tradeflow_api.settings")

application = get_wsgi_application()

# One-time desktop restart handoff. Only resume an already-running bot.
if os.environ.pop("TRADEFLOW_RESUME_FILTERED", "") == "1" and os.getenv("TRADEFLOW_EDGE_POLICY"):
    from platform_api.services.trading_bot import TradingBotManager
    TradingBotManager.get_status()
