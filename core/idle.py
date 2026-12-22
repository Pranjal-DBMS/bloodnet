from time import time

from django.conf import settings
from django.contrib.auth import logout
from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.cache import add_never_cache_headers
from django.views.decorators.http import require_http_methods


def start_idle_timer(sender, request, **kwargs):
    request.session["last_activity"] = time()


class IdleMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = request.user
        if not user.is_authenticated:
            return self.get_response(request)

        now = time()
        limit = settings.SESSION_IDLE_SECONDS
        remaining = limit - (now - request.session.get("last_activity", 0))
        login = reverse("login")
        admin = user.is_superuser or user.role == "Admin"
        request.idle_login = login + ("?portal=admin" if admin else "")
        status = request.path == reverse("session_status")

        if remaining <= 0:
            logout(request)
            if status:
                response = JsonResponse({"expired": True}, status=401)
            elif request.path == login and request.method == "POST":
                response = self.get_response(request)
            else:
                response = redirect(request.idle_login)
        else:
            # Background fetches and status checks must never renew a session.
            navigation = request.headers.get("Sec-Fetch-Mode") == "navigate"
            if not status and navigation and request.method in ("GET", "POST"):
                request.session["last_activity"] = now
                remaining = limit
            request.idle_remaining = int(remaining)
            response = self.get_response(request)
        add_never_cache_headers(response)
        return response


@require_http_methods(["GET", "POST"])
def session_status(request):
    if not request.user.is_authenticated:
        return JsonResponse({"expired": True}, status=401)
    if request.method == "POST":
        request.session["last_activity"] = time()
        request.idle_remaining = settings.SESSION_IDLE_SECONDS
    return JsonResponse({"seconds": request.idle_remaining, "user": str(request.user.pk)})
