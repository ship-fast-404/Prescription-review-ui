"""Values every page can use."""
from .services import site


def installation(request):
    return {"site_name": site.name()}
