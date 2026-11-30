import html.parser
import unittest
import xml.etree.ElementTree as ElementTree

from pirates import db, markup
from pirates.pages import news
from tests.helpers import WebsiteTestCase


class _TagCollector(html.parser.HTMLParser):
    """Parses rendered markup like a browser would, to see which tags and attributes came out."""

    def __init__(self):
        super().__init__()
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, attrs))


class MarkupTests(unittest.TestCase):

    def test_blocks(self):
        html = markup.render('## Heading\n### Smaller\n\nFirst line\nsame paragraph\n\n- one\n* two\n\n1. first\n2. second\n\n> quoted\n> > nested')
        self.assertIn('<h2>Heading</h2>', html)
        self.assertIn('<h3>Smaller</h3>', html)
        self.assertIn('<p>First line\nsame paragraph</p>', html)
        self.assertIn('<ul>\n<li>one</li>\n<li>two</li>\n</ul>', html)
        self.assertIn('<ol>\n<li>first</li>\n<li>second</li>\n</ol>', html)
        self.assertIn('<blockquote>\n<p>quoted</p>\n<blockquote>\n<p>nested</p>', html)

    def test_inline(self):
        html = markup.render('**bold** *italic* _also_ snake_case_name `<b>code</b>` [home](/news) [out](https://example.com/?a=1&b=2)')
        self.assertIn('<strong>bold</strong>', html)
        self.assertIn('<em>italic</em>', html)
        self.assertIn('<em>also</em>', html)
        self.assertIn('snake_case_name', html)
        self.assertIn('<code>&lt;b&gt;code&lt;/b&gt;</code>', html)
        self.assertIn('<a href="/news">home</a>', html)
        self.assertIn('<a href="https://example.com/?a=1&amp;b=2" rel="noopener nofollow">out</a>', html)

    def test_images(self):
        self.assertIn('<img src="/static/img/a.png" alt="A ship" loading="lazy">', markup.render('![A ship](/static/img/a.png)'))
        self.assertIn('<img src="https://example.com/a.png"', markup.render('![x](https://example.com/a.png)'))
        for url in ('/news/a.png', '//evil.example/a.png', 'javascript:alert(1)', 'data:image/png;base64,AAAA',
                    '/static/../config/config.json', 'a.png'):
            self.assertNotIn('<img', markup.render('![x](%s)' % url), url)

    def test_emphasis_never_reaches_inside_urls(self):
        html = markup.render('[a](https://example.com/*x*/_y_) ![b](/static/*z*.png)')
        self.assertIn('href="https://example.com/*x*/_y_"', html)
        self.assertIn('src="/static/*z*.png"', html)

    def test_xss(self):
        attacks = [
            '<script>alert(1)</script>',
            '<img src=x onerror=alert(1)>',
            '[click](javascript:alert(1))',
            '[click](JavaScript:alert(1))',
            '[click](  javascript:alert(1))',
            '[click](java\tscript:alert(1))',
            '[click](vbscript:msgbox(1))',
            '[click](data:text/html;base64,PHNjcmlwdD4=)',
            '[click](&#106;avascript:alert(1))',
            '[click](https://example.com/"onmouseover="alert(1))',
            "[click](https://example.com/'onmouseover='alert(1))",
            '![x" onerror="alert(1)](/static/a.png)',
            '![x](/static/a.png"onerror="alert(1))',
            '[x](https://a.com)<svg onload=alert(1)>',
            '**<b>bold</b>**',
            '> <iframe src="https://evil.example"></iframe>',
            '## <style>body{}</style>',
            '`</code><script>alert(1)</script>`',
            '[`x`](https://a.com) [![x](/static/a.png)](javascript:alert(1))',
            '\x00<script>\x00',
        ]
        for attack in attacks:
            html = markup.render(attack)
            parser = _TagCollector()
            parser.feed(html)
            parser.close()
            for tag, attributes in parser.tags:
                self.assertIn(tag, ('p', 'h2', 'h3', 'strong', 'em', 'a', 'ul', 'ol', 'li', 'blockquote', 'code', 'img'),
                    '%r rendered %r' % (attack, html))
                for name, value in attributes:
                    self.assertIn(name, ('href', 'src', 'alt', 'rel', 'loading'), '%r rendered %r' % (attack, html))
                    if name in ('href', 'src'):
                        self.assertTrue(markup.is_safe_link(value), '%r rendered %r' % (attack, html))

    def test_safe_links(self):
        for url in ('https://example.com', 'http://example.com/a?b=c#d', '/news', 'news/a', '#top', '?page=2'):
            self.assertTrue(markup.is_safe_link(url), url)

        for url in ('javascript:alert(1)', 'mailto:a@b.c', '//evil.example', 'ftp://x', '', 'a b', '\\\\evil'):
            self.assertFalse(markup.is_safe_link(url), url)


class SlugTests(unittest.TestCase):

    def test_slugify(self):
        self.assertEqual(news.slugify('Welcome Aboard, Pirates!'), 'welcome-aboard-pirates')
        self.assertEqual(news.slugify('  Patch Notes: 1.2.3  '), 'patch-notes-1-2-3')
        self.assertEqual(news.slugify('Café Tortuga'), 'cafe-tortuga')
        self.assertEqual(news.slugify('!!!'), '')
        self.assertLessEqual(len(news.slugify('a' * 200)), news.MAX_SLUG)


class NewsTestCase(WebsiteTestCase):

    def xsrf_token(self):
        # tornado accepts a plain token in the xsrf cookie, so the tests don't need a page with a form:
        return super().xsrf_token() or self.cookies.setdefault('_xsrf', 'f00dfacecafe1234')

    def add_post(self, title, status='published', published_at=None, category='announcement', pinned=False,
                 slug=None, summary='A summary.', body='Some *words*.', cover_image=''):
        now = db.now()
        if published_at is None and status != 'draft':
            published_at = now - 10

        return self.database.insert(
            'INSERT INTO news_posts (title, slug, category, summary, body, cover_image, pinned, status, publish_at, '
            'created_at, updated_at, published_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (title, slug or news.slugify(title), category, summary, body, cover_image, int(pinned), status,
             published_at if status == 'scheduled' else None, now, now, published_at))

    def clear_posts(self):
        self.database.execute('DELETE FROM news_posts')

    def post_row(self, post_id):
        return self.database.query_one('SELECT * FROM news_posts WHERE id = ?', (post_id,))

    def sign_in_with_access(self, access_level, username='staffer'):
        user_id = self.create_user(username, access_level=access_level)
        self.sign_in_as(user_id)
        return user_id


class PublicNewsTests(NewsTestCase):

    def test_launch_posts_are_seeded(self):
        body = self.body(self.get('/news'))
        self.assertIn('Welcome Aboard, Pirates!', body)
        self.assertIn('Patch Notes: Launch Day', body)
        self.assertIn('Captain&#x27;s Log: Smoother Seas and New Shores Ahead', body)
        response = self.get('/news/welcome-aboard')
        self.assertEqual(response.code, 200)
        self.assertIn('<h2>What awaits ye</h2>', self.body(response))
        update = self.get('/news/captains-log-smoother-seas-new-shores')
        self.assertEqual(update.code, 200)
        self.assertIn('four mysterious isles', self.body(update))

    def test_list_pins_first_and_hides_drafts_and_future_posts(self):
        self.clear_posts()
        self.add_post('Old pinned post', published_at=db.now() - 5000, pinned=True)
        self.add_post('Newest post', published_at=db.now() - 10)
        self.add_post('Secret draft', status='draft')
        self.add_post('Future post', status='scheduled', published_at=db.now() + 3600)
        body = self.body(self.get('/news'))
        self.assertLess(body.index('Old pinned post'), body.index('Newest post'))
        self.assertNotIn('Secret draft', body)
        self.assertNotIn('Future post', body)
        self.assertEqual(self.get('/news/secret-draft').code, 404)
        self.assertEqual(self.get('/news/future-post').code, 404)
        self.assertNotIn('Future post', self.body(self.get('/news/feed.xml')))
        self.assertNotIn('Secret draft', self.body(self.get('/')))

    def test_scheduled_post_appears_once_its_time_passes(self):
        post_id = self.add_post('Treasure hunt', status='scheduled', published_at=db.now() + 3600)
        self.assertEqual(self.get('/news/treasure-hunt').code, 404)
        self.database.execute('UPDATE news_posts SET published_at = ?, publish_at = ? WHERE id = ?',
            (db.now() - 1, db.now() - 1, post_id))
        self.assertEqual(self.get('/news/treasure-hunt').code, 200)
        self.assertIn('Treasure hunt', self.body(self.get('/news')))

    def test_category_filter(self):
        self.add_post('Regatta this weekend', category='event')
        body = self.body(self.get('/news?category=event'))
        self.assertIn('Regatta this weekend', body)
        self.assertNotIn('Welcome Aboard', body)
        # an unknown category shows everything:
        self.assertIn('Welcome Aboard', self.body(self.get('/news?category=<script>')))

    def test_pagination(self):
        self.clear_posts()
        for number in range(news.POSTS_PER_PAGE + 3):
            self.add_post('Post number %02d' % number, published_at=db.now() - 1000 + number)

        first = self.body(self.get('/news'))
        self.assertIn('Post number 12', first)
        self.assertNotIn('Post number 02', first)
        self.assertIn('page=2', first)
        second = self.body(self.get('/news?page=2'))
        self.assertIn('Post number 02', second)
        self.assertNotIn('Post number 12', second)
        self.assertEqual(self.get('/news?page=3').code, 404)
        self.assertEqual(self.get('/news?page=nope').code, 200)

    def test_post_shows_cover_and_prev_next(self):
        self.clear_posts()
        self.add_post('First voyage', published_at=db.now() - 300)
        self.add_post('Second voyage', published_at=db.now() - 200, cover_image='/static/img/home/port_royal.jpg')
        self.add_post('Third voyage', published_at=db.now() - 100)
        self.add_post('Draft voyage', status='draft')
        body = self.body(self.get('/news/second-voyage'))
        self.assertIn('href="/news/first-voyage" rel="prev"', body)
        self.assertIn('href="/news/third-voyage" rel="next"', body)
        self.assertIn('/static/img/home/port_royal.jpg', body)
        body = self.body(self.get('/news/third-voyage'))
        self.assertNotIn('rel="next"', body)
        self.assertNotIn('draft-voyage', body)

    def test_missing_slug_is_a_404(self):
        self.assertEqual(self.get('/news/no-such-post').code, 404)
        self.assertEqual(self.get('/news/Bad_Slug!').code, 404)

    def test_user_content_is_escaped(self):
        self.add_post('<script>alert("title")</script>', slug='xss', summary='<img src=x onerror=alert(1)>',
            body='<script>alert("body")</script>')
        for path in ('/news', '/news/xss', '/'):
            body = self.body(self.get(path))
            self.assertNotIn('<script>alert(', body, path)
            self.assertNotIn('<img src=x', body, path)

        self.assertNotIn('<script>alert(', self.body(self.get('/news/feed.xml')))

    def test_feed(self):
        self.clear_posts()
        for number in range(news.FEED_POSTS + 5):
            self.add_post('Feed post %02d' % number, published_at=db.now() - 1000 + number, summary='Summary & more')

        self.add_post('Hidden draft', status='draft')
        response = self.get('/news/feed.xml')
        self.assertEqual(response.code, 200)
        self.assertIn('application/rss+xml', response.headers['Content-Type'])
        rss = ElementTree.fromstring(response.body)
        self.assertEqual(rss.tag, 'rss')
        self.assertEqual(rss.get('version'), '2.0')
        channel = rss.find('channel')
        for tag in ('title', 'link', 'description'):
            self.assertTrue(channel.find(tag).text)

        items = channel.findall('item')
        self.assertEqual(len(items), news.FEED_POSTS)
        self.assertEqual(items[0].find('title').text, 'Feed post 24')
        self.assertEqual(items[0].find('link').text, 'http://localhost/news/feed-post-24')
        self.assertEqual(items[0].find('description').text, 'Summary & more')
        self.assertRegex(items[0].find('pubDate').text, r'^\w{3}, \d{2} \w{3} \d{4} \d{2}:\d{2}:\d{2} GMT$')
        self.assertNotIn('Hidden draft', self.body(response))


class HomePageTests(NewsTestCase):

    def test_home_page(self):
        response = self.get('/')
        self.assertEqual(response.code, 200)
        body = self.body(response)
        self.assertIn('What is Pirates Online Classic?', body)
        self.assertIn('href="/account/register"', body)
        self.assertIn('href="/download"', body)
        self.assertIn('Welcome Aboard, Pirates!', body)
        self.assertNotIn('lorem', body.lower())

    def test_latest_three_posts(self):
        self.clear_posts()
        for number in range(5):
            self.add_post('Home post %d' % number, published_at=db.now() - 100 + number)

        body = self.body(self.get('/'))
        for number in (2, 3, 4):
            self.assertIn('Home post %d' % number, body)

        self.assertNotIn('Home post 1', body)

    def test_signed_in_players_get_play(self):
        self.sign_in_with_access(100)
        self.assertIn('<a class="btn btn-gold home-hero-btn" href="/play">', self.body(self.get('/')))

    def test_discord_link(self):
        self.assertIn('href="#" rel="noopener"', self.body(self.get('/')))

    def test_status_unavailable(self):
        original = news.game_cluster
        news.game_cluster = None
        try:
            self.assertIn('Status unavailable', self.body(self.get('/')))
        finally:
            news.game_cluster = original

    def test_status_from_the_game_cluster(self):
        statuses = []

        class FakeCluster(object):
            @staticmethod
            def get_cached_status(application):
                return statuses[-1]

        original = news.game_cluster
        news.game_cluster = FakeCluster
        try:
            statuses.append({'online': True, 'population': 1234, 'districts': [{}, {}], 'updated_at': db.now()})
            body = self.body(self.get('/'))
            self.assertIn('Online', body)
            self.assertIn('1,234', body)

            statuses.append({'online': False, 'population': 0, 'districts': [], 'updated_at': db.now()})
            self.assertIn('Offline', self.body(self.get('/')))

            statuses.append(None)
            self.assertIn('Status unavailable', self.body(self.get('/')))
        finally:
            news.game_cluster = original

    def test_a_broken_status_does_not_break_the_page(self):
        class BrokenCluster(object):
            @staticmethod
            def get_cached_status(application):
                raise RuntimeError('the rpc server sank')

        original = news.game_cluster
        news.game_cluster = BrokenCluster
        try:
            response = self.get('/')
            self.assertEqual(response.code, 200)
            self.assertIn('Status unavailable', self.body(response))
        finally:
            news.game_cluster = original


class StaffNewsPermissionTests(NewsTestCase):

    def form(self, **overrides):
        data = dict(title='Kraken sighted', slug='', category='event', summary='Beware the deep.',
            body='It **rises**.', cover_image='', action='publish')
        data.update(overrides)
        return data

    def test_signed_out_visitors_are_sent_to_sign_in(self):
        for path in ('/staff/news', '/staff/news/new', '/staff/news/1/edit', '/staff/news/1/delete'):
            response = self.get(path)
            self.assertEqual(response.code, 302, path)
            self.assertIn('/account/login', response.headers['Location'])

        for path in ('/staff/news/new', '/staff/news/1/edit', '/staff/news/1/delete', '/staff/news/1/pin',
                     '/staff/news/preview'):
            self.assertEqual(self.post(path, self.form()).code, 403, path)

        self.assertEqual(self.database.query_one('SELECT COUNT(*) AS count FROM news_posts')['count'], 3)

    def test_players_are_refused(self):
        self.sign_in_with_access(100)
        for path in ('/staff/news', '/staff/news/new', '/staff/news/1/edit', '/staff/news/1/delete'):
            self.assertEqual(self.get(path).code, 403, path)

        for path in ('/staff/news/new', '/staff/news/1/edit', '/staff/news/1/delete', '/staff/news/1/pin'):
            self.assertEqual(self.post(path, self.form()).code, 403, path)

        self.assertEqual(self.get('/news/' + news.slugify('draft')).code, 404)

    def test_moderators_can_view_but_not_write(self):
        draft_id = self.add_post('Moderator eyes only', status='draft')
        self.sign_in_with_access(300)
        body = self.body(self.get('/staff/news'))
        self.assertIn('Moderator eyes only', body)
        self.assertNotIn('/staff/news/new', body)
        self.assertNotIn('/edit', body)

        response = self.get('/news/moderator-eyes-only')
        self.assertEqual(response.code, 200)
        self.assertIn('Only staff can see this post', self.body(response))

        for path in ('/staff/news/new', '/staff/news/%d/edit' % draft_id, '/staff/news/%d/delete' % draft_id):
            self.assertEqual(self.get(path).code, 403, path)

        for path in ('/staff/news/new', '/staff/news/%d/edit' % draft_id, '/staff/news/%d/delete' % draft_id,
                     '/staff/news/%d/pin' % draft_id, '/staff/news/preview'):
            self.assertEqual(self.post(path, self.form()).code, 403, path)

        self.assertEqual(self.post_row(draft_id)['status'], 'draft')

    def test_writes_need_the_xsrf_token(self):
        self.sign_in_with_access(400)
        response = self.request('/staff/news/new', method='POST', body='title=x&action=publish')
        self.assertEqual(response.code, 403)
        response = self.request('/staff/news/1/delete', method='POST', body='')
        self.assertEqual(response.code, 403)
        self.assertIsNotNone(self.post_row(1))


class StaffNewsEditorTests(NewsTestCase):

    def setUp(self):
        super().setUp()
        self.user_id = self.sign_in_with_access(400, 'gamemaster')

    def form(self, **overrides):
        data = dict(title='Kraken sighted', slug='', category='event', summary='Beware the deep.',
            body='It **rises**.', cover_image='', action='publish')
        data.update(overrides)
        return data

    def newest_post(self):
        return self.database.query_one('SELECT * FROM news_posts ORDER BY id DESC LIMIT 1')

    def test_editor_pages_render(self):
        self.assertEqual(self.get('/staff/news').code, 200)
        self.assertEqual(self.get('/staff/news/new').code, 200)
        self.assertEqual(self.get('/staff/news/1/edit').code, 200)
        self.assertEqual(self.get('/staff/news/999/edit').code, 404)
        self.assertIn('Delete this post?', self.body(self.get('/staff/news/1/delete')))

    def test_publish_now(self):
        response = self.post('/staff/news/new', self.form())
        self.assertEqual(response.code, 302)
        post = self.newest_post()
        self.assertEqual(post['slug'], 'kraken-sighted')
        self.assertEqual(post['status'], 'published')
        self.assertEqual(post['author_id'], self.user_id)
        self.assertLessEqual(abs(post['published_at'] - db.now()), 2)
        self.assertEqual(response.headers['Location'], '/staff/news/%d/edit' % post['id'])
        body = self.body(self.get('/news/kraken-sighted'))
        self.assertIn('<strong>rises</strong>', body)
        self.assertIn('gamemaster', body)

    def test_save_draft_then_publish_keeps_its_date_when_edited(self):
        self.post('/staff/news/new', self.form(action='draft'))
        post = self.newest_post()
        self.assertEqual(post['status'], 'draft')
        self.assertIsNone(post['published_at'])
        self.sign_in_with_access(100, 'deckhand')
        self.assertEqual(self.get('/news/kraken-sighted').code, 404)

        self.sign_in_as(self.user_id)
        self.post('/staff/news/%d/edit' % post['id'], self.form(action='publish'))
        self.database.execute('UPDATE news_posts SET published_at = 1000 WHERE id = ?', (post['id'],))
        self.post('/staff/news/%d/edit' % post['id'], self.form(action='publish', title='Kraken sighted again'))
        post = self.post_row(post['id'])
        self.assertEqual(post['title'], 'Kraken sighted again')
        self.assertEqual(post['published_at'], 1000)
        # the slug stays put when the title changes, so links keep working:
        self.assertEqual(post['slug'], 'kraken-sighted')

    def test_schedule(self):
        response = self.post('/staff/news/new', self.form(action='schedule', publish_at='2999-01-02T03:04'))
        self.assertEqual(response.code, 302)
        post = self.newest_post()
        self.assertEqual(post['status'], 'scheduled')
        self.assertEqual(post['published_at'], news.parse_datetime_input('2999-01-02T03:04'))
        self.assertEqual(post['publish_at'], post['published_at'])
        self.assertIn('Scheduled', self.body(self.get('/staff/news')))
        self.assertIn('value="2999-01-02T03:04"', self.body(self.get('/staff/news/%d/edit' % post['id'])))

        self.sign_in_as(self.create_user('deckhand'))
        self.assertEqual(self.get('/news/kraken-sighted').code, 404)

    def test_schedule_needs_a_future_time(self):
        for value in ('', 'not a date', '2001-01-01T00:00'):
            response = self.post('/staff/news/new', self.form(action='schedule', publish_at=value))
            self.assertEqual(response.code, 400, value)

        self.assertEqual(self.database.query_one('SELECT COUNT(*) AS count FROM news_posts')['count'], 3)

    def test_validation(self):
        response = self.post('/staff/news/new', self.form(title='', summary='', body='', category='pirate-gossip',
            cover_image='javascript:alert(1)'))
        self.assertEqual(response.code, 400)
        body = self.body(response)
        for message in ('Give the post a title.', 'Write a short summary', 'The post needs some words.',
                        'Choose a category.', 'Use an http(s) image URL'):
            self.assertIn(message, body)

        # the form keeps what was typed, escaped:
        response = self.post('/staff/news/new', self.form(summary='', title='"><script>x</script>'))
        self.assertIn('value="&quot;&gt;&lt;script&gt;', self.body(response))

    def test_slugs(self):
        self.post('/staff/news/new', self.form())
        self.post('/staff/news/new', self.form())
        self.assertEqual(self.newest_post()['slug'], 'kraken-sighted-2')

        self.post('/staff/news/new', self.form(slug='My Custom Slug'))
        self.assertEqual(self.newest_post()['slug'], 'my-custom-slug')

        response = self.post('/staff/news/new', self.form(slug='welcome-aboard'))
        self.assertEqual(response.code, 400)
        self.assertIn('Another post already uses this slug.', self.body(response))

        post_id = self.newest_post()['id']
        self.post('/staff/news/%d/edit' % post_id, self.form(slug='my-custom-slug', title='Renamed'))
        self.assertEqual(self.post_row(post_id)['slug'], 'my-custom-slug')

    def test_preview_does_not_save(self):
        response = self.post('/staff/news/new', self.form(action='preview', body='## Preview <script>'))
        self.assertEqual(response.code, 200)
        body = self.body(response)
        self.assertIn('<h2>Preview &lt;script&gt;</h2>', body)
        self.assertIn('nothing is saved yet', body)
        self.assertEqual(self.database.query_one('SELECT COUNT(*) AS count FROM news_posts')['count'], 3)

    def test_live_preview(self):
        response = self.post('/staff/news/preview', {'body': '**hi** <script>alert(1)</script>'})
        self.assertEqual(response.code, 200)
        self.assertEqual(self.body(response), '<p><strong>hi</strong> &lt;script&gt;alert(1)&lt;/script&gt;</p>')

    def test_pin_and_unpin(self):
        post_id = self.add_post('Pin me')
        self.post('/staff/news/%d/pin' % post_id)
        self.assertEqual(self.post_row(post_id)['pinned'], 1)
        self.post('/staff/news/%d/pin' % post_id)
        self.assertEqual(self.post_row(post_id)['pinned'], 0)
        self.assertEqual(self.post('/staff/news/999/pin').code, 404)

    def test_pin_from_the_editor(self):
        self.post('/staff/news/new', self.form(pinned='1'))
        self.assertEqual(self.newest_post()['pinned'], 1)

    def test_unpublish(self):
        post_id = self.add_post('Take me down')
        self.post('/staff/news/%d/edit' % post_id, self.form(title='Take me down', action='draft'))
        self.assertEqual(self.post_row(post_id)['status'], 'draft')
        self.sign_in_as(self.create_user('deckhand'))
        self.assertEqual(self.get('/news/take-me-down').code, 404)

    def test_delete(self):
        post_id = self.add_post('Walk the plank')
        response = self.post('/staff/news/%d/delete' % post_id)
        self.assertEqual(response.code, 302)
        self.assertIsNone(self.post_row(post_id))
        self.assertEqual(self.get('/news/walk-the-plank').code, 404)
        self.assertEqual(self.post('/staff/news/%d/delete' % post_id).code, 404)

    def test_bad_action(self):
        self.assertEqual(self.post('/staff/news/new', self.form(action='sink')).code, 400)
