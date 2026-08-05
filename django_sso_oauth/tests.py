import os
from unittest import mock
from urllib.parse import parse_qs, urlparse

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.db import SessionStore
from django.core import signing
from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.urls import path, reverse

from . import views
from .middleware import OauthSessionMiddleware

User = get_user_model()

ENV = {
    'DJANGO_SSO_OAUTH_BASE_URL'     : 'https://sso.example.com',
    'DJANGO_SSO_OAUTH_CLIENT_ID'    : 'client-id',
    'DJANGO_SSO_OAUTH_CLIENT_SECRET': 'client-secret',
    'DJANGO_SSO_OAUTH_REDIRECT_URL' : 'https://app.example.com/sso/callback/',
}


def index(request):
    return HttpResponse('index')


urlpatterns = [
    path('admin/login/', views.login_admin),
    path('user/login/', views.login_user, name='userlogin'),
    path('user/logout/', views.logout_user, name='userlogout'),
    path('admin/', admin.site.urls),
    path('sso/callback/', views.oauth_redirect),
    path('index/', index, name='index'),
]


def state_of(response):
    query = parse_qs(urlparse(response['Location']).query)
    return signing.loads(query['state'][0])


class LoginViewTests(TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, ENV)
        env.start()
        self.addCleanup(env.stop)

    def test_login_admin_redirects_to_authorize(self):
        resp = self.client.get('/admin/login/')
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp['Location'].startswith('https://sso.example.com/authorize?'))
        self.assertEqual(state_of(resp), {'t': 'admin', 'n': ''})

    def test_login_user_redirects_to_authorize(self):
        resp = self.client.get('/user/login/')
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(state_of(resp), {'t': 'user', 'n': ''})

    def test_authorize_url_carries_client_id_and_redirect_uri(self):
        resp = self.client.get('/user/login/')
        query = parse_qs(urlparse(resp['Location']).query)
        self.assertEqual(query['client_id'], ['client-id'])
        self.assertEqual(query['redirect_uri'], ['https://app.example.com/sso/callback/'])
        self.assertEqual(query['response_type'], ['code'])

    def test_login_user_carries_next_into_state(self):
        resp = self.client.get('/user/login/?next=/dashboard/')
        self.assertEqual(state_of(resp), {'t': 'user', 'n': '/dashboard/'})

    def test_login_admin_already_logged_in_as_staff(self):
        User.objects.create_user(username='staff@example.com', is_staff=True)
        session = self.client.session
        session['username'] = 'staff@example.com'
        session.save()
        resp = self.client.get('/admin/login/')
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp['Location'], reverse('admin:index'))

    def test_login_admin_already_logged_in_as_non_staff(self):
        User.objects.create_user(username='user@example.com')
        session = self.client.session
        session['username'] = 'user@example.com'
        session.save()
        resp = self.client.get('/admin/login/')
        self.assertEqual(resp.status_code, 403)
        self.assertNotIn('username', self.client.session)

    def test_login_user_already_logged_in(self):
        User.objects.create_user(username='user@example.com')
        session = self.client.session
        session['username'] = 'user@example.com'
        session.save()
        resp = self.client.get('/user/login/')
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp['Location'], reverse('index'))

    def test_logout_user_clears_session(self):
        User.objects.create_user(username='user@example.com')
        session = self.client.session
        session['username'] = 'user@example.com'
        session.save()
        resp = self.client.get('/user/logout/')
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp['Location'], reverse('index'))
        self.assertNotIn('username', self.client.session)


class OauthRedirectTests(TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, ENV)
        env.start()
        self.addCleanup(env.stop)

    def callback(self, target='user', next_url='', email='user@example.com', code='auth-code'):
        """Drive the callback with a valid signed state and a stubbed token exchange."""
        token_resp = mock.Mock(status_code=200)
        token_resp.json.return_value = {'access_token': 'an-access-token'}
        state = signing.dumps({'t': target, 'n': next_url})
        with mock.patch.object(views.requests, 'request', return_value=token_resp), \
                mock.patch.object(views.jwt, 'decode', return_value={'upn': email}):
            return self.client.get('/sso/callback/', {'code': code, 'state': state})

    def test_missing_code(self):
        resp = self.client.get('/sso/callback/', {'state': signing.dumps({'t': 'user', 'n': ''})})
        self.assertEqual(resp.status_code, 400)

    def test_missing_state(self):
        resp = self.client.get('/sso/callback/', {'code': 'auth-code'})
        self.assertEqual(resp.status_code, 400)

    def test_forged_state(self):
        resp = self.client.get('/sso/callback/', {'code': 'auth-code', 'state': 'not-a-signed-value'})
        self.assertEqual(resp.status_code, 400)

    def test_expired_state(self):
        with mock.patch.object(views, 'STATE_MAX_AGE', -1):
            resp = self.callback()
        self.assertEqual(resp.status_code, 400)

    def test_admin_target_with_non_staff_user_is_rejected(self):
        User.objects.create_user(username='user@example.com')
        resp = self.callback(target='admin')
        self.assertEqual(resp.status_code, 403)
        self.assertNotIn('username', self.client.session)

    def test_admin_target_with_staff_user(self):
        User.objects.create_user(username='staff@example.com', is_staff=True)
        resp = self.callback(target='admin', email='staff@example.com')
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp['Location'], reverse('admin:index'))
        self.assertEqual(self.client.session['username'], 'staff@example.com')

    def test_user_target_with_non_staff_user(self):
        User.objects.create_user(username='user@example.com')
        resp = self.callback(target='user')
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp['Location'], reverse('index'))
        self.assertEqual(self.client.session['username'], 'user@example.com')

    def test_unknown_user_is_rejected(self):
        resp = self.callback()
        self.assertEqual(resp.status_code, 403)
        self.assertNotIn('username', self.client.session)

    def test_inactive_user_is_rejected(self):
        User.objects.create_user(username='user@example.com', is_active=False)
        resp = self.callback()
        self.assertEqual(resp.status_code, 403)

    def test_email_is_lowercased(self):
        User.objects.create_user(username='user@example.com')
        resp = self.callback(email='User@Example.com')
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.client.session['username'], 'user@example.com')

    def test_same_host_next_is_honoured(self):
        User.objects.create_user(username='user@example.com')
        resp = self.callback(next_url='/dashboard/')
        self.assertEqual(resp['Location'], '/dashboard/')

    def test_other_host_next_is_ignored(self):
        User.objects.create_user(username='user@example.com')
        resp = self.callback(next_url='https://evil.example.net/steal')
        self.assertEqual(resp['Location'], reverse('index'))

    def test_after_login_url_env_overrides(self):
        User.objects.create_user(username='user@example.com')
        with mock.patch.dict(os.environ, {'DJANGO_SSO_OAUTH_USER_AFTER_LOGIN_URL': '/home/'}):
            resp = self.callback()
        self.assertEqual(resp['Location'], '/home/')

    def test_token_request_failure(self):
        token_resp = mock.Mock(status_code=400, text='nope')
        state = signing.dumps({'t': 'user', 'n': ''})
        with mock.patch.object(views.requests, 'request', return_value=token_resp):
            resp = self.client.get('/sso/callback/', {'code': 'auth-code', 'state': state})
        self.assertEqual(resp.status_code, 400)

    def test_token_without_identity_claim(self):
        token_resp = mock.Mock(status_code=200)
        token_resp.json.return_value = {'access_token': 'an-access-token'}
        state = signing.dumps({'t': 'user', 'n': ''})
        with mock.patch.object(views.requests, 'request', return_value=token_resp), \
                mock.patch.object(views.jwt, 'decode', return_value={'sub': 'no-email'}):
            resp = self.client.get('/sso/callback/', {'code': 'auth-code', 'state': state})
        self.assertEqual(resp.status_code, 400)

    def test_unique_name_claim_is_used_as_fallback(self):
        User.objects.create_user(username='user@example.com')
        token_resp = mock.Mock(status_code=200)
        token_resp.json.return_value = {'access_token': 'an-access-token'}
        state = signing.dumps({'t': 'user', 'n': ''})
        with mock.patch.object(views.requests, 'request', return_value=token_resp), \
                mock.patch.object(views.jwt, 'decode', return_value={'unique_name': 'user@example.com'}):
            resp = self.client.get('/sso/callback/', {'code': 'auth-code', 'state': state})
        self.assertEqual(resp.status_code, 302)


class MiddlewareTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.middleware = OauthSessionMiddleware(lambda request: HttpResponse())

    def make_request(self, username=None):
        request = self.factory.get('/')
        request.session = SessionStore()
        if username is not None:
            request.session['username'] = username
        return request

    def test_no_sso_session_leaves_user_untouched(self):
        request = self.make_request()
        sentinel = object()
        request.user = sentinel
        self.middleware.process_request(request)
        self.assertIs(request.user, sentinel)

    def test_sets_user_from_session(self):
        user = User.objects.create_user(username='user@example.com')
        request = self.make_request('user@example.com')
        self.middleware.process_request(request)
        self.assertEqual(request.user, user)
        self.assertEqual(request._cached_user, user)

    def test_stale_username_is_dropped(self):
        request = self.make_request('ghost@example.com')
        sentinel = object()
        request.user = sentinel
        self.middleware.process_request(request)
        self.assertNotIn('username', request.session)
        self.assertIs(request.user, sentinel)

    def test_inactive_user_is_dropped(self):
        User.objects.create_user(username='user@example.com', is_active=False)
        request = self.make_request('user@example.com')
        self.middleware.process_request(request)
        self.assertNotIn('username', request.session)

    def test_request_without_session(self):
        request = self.factory.get('/')
        self.middleware.process_request(request)
        self.assertFalse(hasattr(request, 'user'))
