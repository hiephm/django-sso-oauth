from django.utils.deprecation import MiddlewareMixin
from django.contrib.auth import get_user_model
User = get_user_model()


class OauthSessionMiddleware(MiddlewareMixin):
    def process_request(self, request):
        username = request.session.get('username') if hasattr(request, 'session') else None
        if not username:
            # No SSO session: leave request.user to AuthenticationMiddleware
            return
        user = User.objects.filter(username=username).first()
        if user is None or not user.is_active:
            request.session.pop('username', None)
            return
        request.user = user
        request._cached_user = user
