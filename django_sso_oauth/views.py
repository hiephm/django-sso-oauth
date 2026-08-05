import os, requests, jwt
from urllib.parse import urlencode
from django.shortcuts import redirect
from django.core import signing
from django.http.response import HttpResponse, HttpResponseRedirect, HttpResponseForbidden
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.contrib.auth import get_user_model, logout
User = get_user_model()

STATE_MAX_AGE = 600


def http_response(content, status):
    return HttpResponse(content, status=status)


def forbidden(content):
    resp = HttpResponseForbidden()
    resp.content = content
    return resp


def resolve_url(value):
    # Env values may be either a URL name ('admin:index') or a path ('/dashboard/')
    return value if value.startswith('/') else reverse(value)


def authorize_redirect(request, target):
    state = signing.dumps({'t': target, 'n': request.GET.get('next') or ''})
    query = urlencode({
        'response_type': 'code',
        'scope'        : 'openid',
        'client_id'    : os.getenv('DJANGO_SSO_OAUTH_CLIENT_ID'),
        'redirect_uri' : os.getenv('DJANGO_SSO_OAUTH_REDIRECT_URL'),
        'state'        : state,
    })
    return redirect('{base_url}/authorize?{query}'.format(
        base_url=os.getenv('DJANGO_SSO_OAUTH_BASE_URL'),
        query=query
    ))


def success_redirect(request, next_url, env_name, env_default):
    if next_url and url_has_allowed_host_and_scheme(
            next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return HttpResponseRedirect(next_url)
    return HttpResponseRedirect(resolve_url(os.getenv(env_name, default=env_default)))


def login_admin(request):
    username = request.session.get('username')
    if username:
        user = User.objects.filter(username=username).first()
        if user and user.is_active and user.is_staff:
            return success_redirect(request, request.GET.get('next'),
                                    'DJANGO_SSO_OAUTH_AFTER_LOGIN_URL', 'admin:index')
        logout(request)
        return forbidden('User "{}" is not allowed to access the admin site.'.format(username))
    return authorize_redirect(request, 'admin')


def login_user(request):
    username = request.session.get('username')
    if username:
        user = User.objects.filter(username=username).first()
        if user and user.is_active:
            return success_redirect(request, request.GET.get('next'),
                                    'DJANGO_SSO_OAUTH_USER_AFTER_LOGIN_URL', 'index')
        logout(request)
        return forbidden('User "{}" is not allowed to access this site.'.format(username))
    return authorize_redirect(request, 'user')


def logout_user(request):
    logout(request)
    after_logout_url = os.getenv('DJANGO_SSO_OAUTH_AFTER_LOGOUT_URL') or os.getenv(
        'DJANGO_SSO_OAUTH_USER_AFTER_LOGIN_URL', default='index')
    return HttpResponseRedirect(resolve_url(after_logout_url))


def oauth_redirect(request):
    auth_code = request.GET.get('code')
    if not auth_code:
        return http_response("Bad request parameters: No authorization code", 400)
    try:
        state = signing.loads(request.GET.get('state') or '', max_age=STATE_MAX_AGE)
    except signing.BadSignature:
        return http_response("Bad request parameters: Invalid or expired state", 400)
    target = state.get('t')
    next_url = state.get('n')

    redirect_uri = os.getenv("DJANGO_SSO_OAUTH_REDIRECT_URL")
    client_id = os.getenv('DJANGO_SSO_OAUTH_CLIENT_ID')
    client_secret = os.getenv('DJANGO_SSO_OAUTH_CLIENT_SECRET')
    auth_data = {
        "client_id"    : client_id,
        "client_secret": client_secret,
        "grant_type"   : "authorization_code",
        "code"         : auth_code,
        "redirect_uri" : redirect_uri
    }
    resp = requests.request('POST', f'{os.getenv("DJANGO_SSO_OAUTH_BASE_URL")}/token', data=auth_data)
    if resp.status_code != 200:
        return http_response("Failed when request access code: {}".format(resp.text), 400)
    resp_json = resp.json()
    if not resp_json or not resp_json.get('access_token'):
        return http_response("Failed when request access code: {}".format(resp.text), 400)

    id_token = resp_json.get('access_token')
    decoded_token = jwt.decode(id_token, verify=False, algorithms=["HS256"], options={"verify_signature": False})
    # logger.info('====== Decoded token: {}'.format(decoded_token))
    if decoded_token.get('upn'):
        email = decoded_token.get('upn').lower()
    elif decoded_token.get('unique_name'):
        email = decoded_token.get('unique_name').lower()
    else:
        return http_response("User information is not found", 400)

    user = User.objects.filter(username=email).first()
    if not user or not user.is_active:
        return forbidden('You are not allowed to access this site.')
    if target == 'admin' and not user.is_staff:
        return forbidden('User "{}" is not allowed to access the admin site.'.format(email))

    request.session['username'] = email
    if target == 'admin':
        return success_redirect(request, next_url, 'DJANGO_SSO_OAUTH_AFTER_LOGIN_URL', 'admin:index')
    return success_redirect(request, next_url, 'DJANGO_SSO_OAUTH_USER_AFTER_LOGIN_URL', 'index')
