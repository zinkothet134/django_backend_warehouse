"""Read-only display metadata, intentionally public so the login can be branded."""
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from .branding import current_branding


class BusinessBrandingView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    http_method_names = ["get", "head", "options"]

    def get(self, request):
        response = Response(current_branding())
        response["Cache-Control"] = "no-store, private"
        return response
