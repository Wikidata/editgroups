from django.contrib.auth.models import AnonymousUser, User
from django.template.loader import render_to_string
from django.test import TestCase
from social_django.models import UserSocialAuth


class WikiUsernameTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='internaluser')

    def render_username(self):
        return render_to_string('editgroups/common.html', {'user': self.user})

    def test_displays_wiki_username(self):
        UserSocialAuth.objects.create(
            user=self.user,
            provider='mediawiki',
            uid='123',
            extra_data={'userinfo': {'name': 'Élodie (Example)'}},
        )
        self.assertInHTML('<a href="#">Élodie (Example)</a>', self.render_username())

    def test_falls_back_without_oauth_data(self):
        self.assertInHTML('<a href="#">internaluser</a>', self.render_username())

    def test_falls_back_without_wiki_username(self):
        UserSocialAuth.objects.create(
            user=self.user, provider='mediawiki', uid='123', extra_data={},
        )
        self.assertInHTML('<a href="#">internaluser</a>', self.render_username())

    def test_ignores_other_providers(self):
        UserSocialAuth.objects.create(
            user=self.user,
            provider='other',
            uid='123',
            extra_data={'userinfo': {'name': 'Other user'}},
        )
        self.assertInHTML('<a href="#">internaluser</a>', self.render_username())

    def test_falls_back_for_ambiguous_wiki_accounts(self):
        for uid, name in [('123', 'First'), ('456', 'Second')]:
            UserSocialAuth.objects.create(
                user=self.user, provider='mediawiki', uid=uid,
                extra_data={'userinfo': {'name': name}},
            )
        self.assertInHTML('<a href="#">internaluser</a>', self.render_username())

    def test_escapes_display_name(self):
        UserSocialAuth.objects.create(
            user=self.user, provider='mediawiki', uid='123',
            extra_data={'userinfo': {'name': 'Name & <text>'}},
        )
        self.assertIn('Name &amp; &lt;text&gt;', self.render_username())

    def test_anonymous_user_can_still_log_in(self):
        html = render_to_string('editgroups/common.html', {'user': AnonymousUser()})
        self.assertIn('>Login</a>', html)
        self.assertNotIn('>Logout</a>', html)
