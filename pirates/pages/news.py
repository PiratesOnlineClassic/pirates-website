"""
The home page, the news and the staff news editor.

A post is a draft, published, or scheduled. Published and scheduled posts both
carry the time they go public in published_at, so the public pages only ever
ask for posts that aren't drafts and whose published_at has passed, and a
scheduled post appears by itself once its time comes.
"""

import datetime
import email.utils
import logging
import math
import re
import unicodedata
import xml.etree.ElementTree as ElementTree

import tornado.web

from pirates import db, markup, page

try:
    from pirates import game_cluster
except ImportError:
    game_cluster = None

logger = logging.getLogger()

CATEGORIES = [
    ('announcement', 'Announcement'),
    ('patch-notes', 'Patch Notes'),
    ('event', 'Event'),
    ('dev-blog', 'Dev Blog'),
    ('community', 'Community'),
]
CATEGORY_NAMES = dict(CATEGORIES)

STATUS_DRAFT = 'draft'
STATUS_PUBLISHED = 'published'
STATUS_SCHEDULED = 'scheduled'

POSTS_PER_PAGE = 10
FEED_POSTS = 20
HOME_POSTS = 3

MAX_TITLE = 150
MAX_SLUG = 80
MAX_SUMMARY = 400
MAX_BODY = 100000
MAX_COVER = 500

SLUG_PATTERN = '[a-z0-9]+(?:-[a-z0-9]+)*'

PUBLIC = "news_posts.status != 'draft' AND news_posts.published_at <= ?"


db.register_schema('news', [
    """
    CREATE TABLE news_posts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        slug TEXT NOT NULL UNIQUE,
        category TEXT NOT NULL,
        summary TEXT NOT NULL DEFAULT '',
        body TEXT NOT NULL DEFAULT '',
        cover_image TEXT NOT NULL DEFAULT '',
        author_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
        pinned INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'draft',
        publish_at INTEGER,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL,
        published_at INTEGER
    );
    CREATE INDEX news_posts_public ON news_posts(status, published_at);
    """,
    # the launch posts:
    """
    INSERT INTO news_posts (title, slug, category, summary, body, cover_image, pinned, status,
        created_at, updated_at, published_at)
    VALUES (
        'Welcome Aboard, Pirates!',
        'welcome-aboard',
        'announcement',
        'The Caribbean be open again! Pirates Online Classic has weighed anchor, and every soul with a taste for adventure is welcome aboard. Here''s how to make yer first voyage.',
        'Ahoy, and welcome to **Pirates Online Classic**!

For years the waters of the Caribbean lay still. The cannons fell silent, the taverns emptied and the Black Pearl slipped beyond the horizon. Well, mates, the tide has turned. The original 2007 world of *Pirates of the Caribbean Online* is back, and her gangplank is down for anyone brave enough to climb aboard.

## What awaits ye

- **Port Royal, Tortuga and Padres Del Fuego**, just as ye left them
- Sword fighting, pistols and grenades, and the dark arts of **voodoo**
- Yer very own ship to sail, crew and sink yer enemies with
- Crews and guilds to share the plunder with
- Buried treasure, cursed undead and the Royal Navy hot on yer heels

## Making yer first voyage

1. [Sign up for an account](/account/register). It''s free, and always will be.
2. [Download the launcher](/download) and log in.
3. Make yer pirate and wash up on the shore of Port Royal. Jack''s waiting.

> "Take what you can, give nothing back!"

This be a fan project made by players, for players. There are no subscriptions, no advertisements and nothing to buy. If ye find a bug or a barnacle, tell us about it on our Discord and we''ll set the carpenters to work.

Fair winds, and we''ll see ye on the seas!

*The Pirates Online Classic crew*',
        '/static/img/home/hero_port_royal.jpg',
        1,
        'published',
        CAST(strftime('%s', 'now') AS INTEGER) - 60,
        CAST(strftime('%s', 'now') AS INTEGER) - 60,
        CAST(strftime('%s', 'now') AS INTEGER) - 60
    );
    INSERT INTO news_posts (title, slug, category, summary, body, cover_image, pinned, status,
        created_at, updated_at, published_at)
    VALUES (
        'Patch Notes: Launch Day',
        'patch-notes-launch-day',
        'patch-notes',
        'The first set of fixes for the open seas: smoother sailing, steadier swords and a few stubborn bugs sent to the brig.',
        'Our first patch since the gangplank went down. Here''s what changed:

## Sailing

- Ships no longer stall when turning hard into the wind
- Cannon reload times now show correctly on the ship panel

## Combat

- Fixed sword combos sometimes stopping after the second swing
- Voodoo staff charge attacks no longer cost double the voodoo

## Known issues

- The kraken is restless. If yer ship vanishes beneath ye, it was probably not a bug.

Found something else? Report it on our Discord with the steps to make it happen again.',
        '',
        0,
        'published',
        CAST(strftime('%s', 'now') AS INTEGER),
        CAST(strftime('%s', 'now') AS INTEGER),
        CAST(strftime('%s', 'now') AS INTEGER)
    );
    """,
    """
    INSERT INTO news_posts (title, slug, category, summary, body, cover_image, pinned, status,
        created_at, updated_at, published_at)
    VALUES (
        'Captain''s Log: Smoother Seas and New Shores Ahead',
        'captains-log-smoother-seas-new-shores',
        'patch-notes',
        'A look at recent launcher, sailing, authentication and server improvements, plus the new shores being prepared for a future client build.',
        'Ahoy, crew! We''ve been busy below decks, tightening the rigging, mending the fleet and charting new waters. Here''s a full account of the latest work on Pirates Online Classic.

## In the latest releases

- **Smoother seas:** The ocean surface update now runs about 2.5 times faster on the CPU, keeping more of yer machine free for the world around ye.
- **A better first voyage:** The tutorial now unlocks the Sweep skill before asking ye to spend a point on it.
- **A tidier client:** Game resources are packed into phase archives for a cleaner, more dependable install.
- **A sharper launcher:** The launcher checks for updates even after starting from its cache, verifies game files against the official release, and brings the Ship''s Log aboard. Launcher version **2.2.2** includes the Windows self-update fixes.
- **Safer sign-in:** The account name and authentication token now travel separately. The game server can verify tokens with the website instead of trusting a username alone.
- **Clearer status:** The website and game server now share status information, with support for live player and server statistics.
- **World details restored:** Wreck target practice is back, and tavern NPCs behave properly in headless server sessions. Interior lighting is also limited to the active interior.
- **Sturdier server operations:** Server data is kept outside the code checkout, missing checkouts can be recovered, installs ensure the Python runtime is ready, and critical server errors trigger an automatic restart.

## Shipwright work

We''ve corrected several ship lifecycle problems: boarding waits for the required world updates before hiding the loading screen; empty player ships are put away when their last crew member departs; and an owner''s ships are unloaded cleanly at logout so they can be restored on the next voyage. A further server-side fix keeps the ship''s AI attached while it is put away, allowing its cannons and steering wheel to be rebuilt when the ship is deployed again.

These ship fixes are in the server code and will reach the fleet with the server update.

## New shores on the chart

Bilgewater and four mysterious isles have been added to the world data, with their supporting models, buildings and music now in the resource library. They''re being prepared for a future client build; hold fast for the word that these waters are ready to explore.

Fair winds, steady hands and sharp eyes, mates. We''ll see ye out there!

*The Pirates Online Classic crew*',
        '',
        0,
        'published',
        CAST(strftime('%s', 'now') AS INTEGER),
        CAST(strftime('%s', 'now') AS INTEGER),
        CAST(strftime('%s', 'now') AS INTEGER)
    );
    """,
])


def slugify(text):
    """Turns a title into a url slug, like "Welcome Aboard!" to "welcome-aboard"."""
    text = unicodedata.normalize('NFKD', text or '').encode('ascii', 'ignore').decode('ascii')
    text = re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')
    return text[:MAX_SLUG].strip('-')


def format_date(timestamp):
    if not timestamp:
        return ''

    moment = datetime.datetime.fromtimestamp(timestamp, datetime.timezone.utc)
    return '%d %s' % (moment.day, moment.strftime('%B %Y'))


def format_datetime(timestamp):
    if not timestamp:
        return ''

    moment = datetime.datetime.fromtimestamp(timestamp, datetime.timezone.utc)
    return '%s, %s UTC' % (format_date(timestamp), moment.strftime('%H:%M'))


def iso_datetime(timestamp):
    if not timestamp:
        return ''

    return datetime.datetime.fromtimestamp(timestamp, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def datetime_input_value(timestamp):
    """A timestamp as a datetime-local input's value, in UTC."""
    if not timestamp:
        return ''

    return datetime.datetime.fromtimestamp(timestamp, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M')


def parse_datetime_input(value):
    """Reads a datetime-local input's value as UTC, None if it isn't one."""
    for fmt in ('%Y-%m-%dT%H:%M', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d %H:%M'):
        try:
            moment = datetime.datetime.strptime((value or '').strip(), fmt)
        except ValueError:
            continue

        return int(moment.replace(tzinfo=datetime.timezone.utc).timestamp())

    return None


def display_status(post, now=None):
    """The status staff see, a scheduled post whose time has passed is published."""
    if post['status'] == STATUS_SCHEDULED and post['published_at'] <= (now or db.now()):
        return STATUS_PUBLISHED

    return post['status']


def is_public(post, now=None):
    return post['status'] != STATUS_DRAFT and post['published_at'] is not None \
        and post['published_at'] <= (now or db.now())


def latest_posts(database, limit):
    return database.query(
        'SELECT news_posts.*, users.username AS author_name FROM news_posts '
        'LEFT JOIN users ON users.id = news_posts.author_id '
        'WHERE ' + PUBLIC + ' ORDER BY published_at DESC, id DESC LIMIT ?',
        (db.now(), limit))


def server_status(application):
    """The game's status from the game integration, None when it isn't available."""
    if game_cluster is None:
        return None

    try:
        return game_cluster.get_cached_status(application)
    except Exception:
        logger.exception('Could not read the game status')
        return None


class NewsHandlerBase(page.WebsiteHandlerBase):
    NavSection = 'news'

    def get_template_namespace(self):
        namespace = super().get_template_namespace()
        namespace.update(
            categories=CATEGORIES,
            category_name=lambda key: CATEGORY_NAMES.get(key, key),
            format_date=format_date,
            format_datetime=format_datetime,
            iso_datetime=iso_datetime,
            render_markup=markup.render,
            ACCESS_GAME_MASTER=page.ACCESS_GAME_MASTER,
        )
        return namespace

    def find_post(self, post_id):
        post = self.db.query_one(
            'SELECT news_posts.*, users.username AS author_name FROM news_posts '
            'LEFT JOIN users ON users.id = news_posts.author_id WHERE news_posts.id = ?', (int(post_id),))
        if post is None:
            raise tornado.web.HTTPError(404)

        return post


@page.website_page('/')
class HomePageHandler(NewsHandlerBase):
    NavSection = 'home'

    def get(self):
        self.render_page('index.html',
            posts=latest_posts(self.db, HOME_POSTS),
            status=server_status(self.application),
            discord_url=self.config.get_value('site.discord_url', default=''))


@page.website_page('/news')
class NewsListHandler(NewsHandlerBase):

    def get(self):
        category = self.get_argument('category', '')
        if category not in CATEGORY_NAMES:
            category = ''

        try:
            page_number = max(1, int(self.get_argument('page', '1')))
        except ValueError:
            page_number = 1

        where = PUBLIC
        params = [db.now()]
        if category:
            where += ' AND category = ?'
            params.append(category)

        total = self.db.query_one('SELECT COUNT(*) AS count FROM news_posts WHERE ' + where, params)['count']
        pages = max(1, int(math.ceil(total / float(POSTS_PER_PAGE))))
        if page_number > pages:
            raise tornado.web.HTTPError(404)

        posts = self.db.query(
            'SELECT * FROM news_posts WHERE ' + where +
            ' ORDER BY pinned DESC, published_at DESC, id DESC LIMIT ? OFFSET ?',
            params + [POSTS_PER_PAGE, (page_number - 1) * POSTS_PER_PAGE])

        self.render_page('news/list.html', posts=posts, active_category=category, page_number=page_number,
            pages=pages, total=total)


@page.website_page('/news/feed.xml')
class NewsFeedHandler(NewsHandlerBase):

    def get(self):
        site_url = self.config.get_value('site.url', default='').rstrip('/') or \
            '%s://%s' % (self.request.protocol, self.request.host)
        site_name = self.config.get_value('site.name', default='Pirates Online Classic')
        posts = latest_posts(self.db, FEED_POSTS)

        ElementTree.register_namespace('atom', 'http://www.w3.org/2005/Atom')
        rss = ElementTree.Element('rss', version='2.0')
        channel = ElementTree.SubElement(rss, 'channel')
        ElementTree.SubElement(channel, 'title').text = '%s News' % site_name
        ElementTree.SubElement(channel, 'link').text = site_url + '/news'
        ElementTree.SubElement(channel, 'description').text = 'News, patch notes and events from %s.' % site_name
        ElementTree.SubElement(channel, 'language').text = 'en'
        ElementTree.SubElement(channel, '{http://www.w3.org/2005/Atom}link',
            href=site_url + '/news/feed.xml', rel='self', type='application/rss+xml')
        if posts:
            ElementTree.SubElement(channel, 'lastBuildDate').text = \
                email.utils.formatdate(posts[0]['published_at'], usegmt=True)

        for post in posts:
            link = '%s/news/%s' % (site_url, post['slug'])
            item = ElementTree.SubElement(channel, 'item')
            ElementTree.SubElement(item, 'title').text = post['title']
            ElementTree.SubElement(item, 'link').text = link
            ElementTree.SubElement(item, 'guid', isPermaLink='true').text = link
            ElementTree.SubElement(item, 'pubDate').text = email.utils.formatdate(post['published_at'], usegmt=True)
            ElementTree.SubElement(item, 'category').text = CATEGORY_NAMES.get(post['category'], post['category'])
            ElementTree.SubElement(item, 'description').text = post['summary']

        self.set_header('Content-Type', 'application/rss+xml; charset=UTF-8')
        self.write(b'<?xml version="1.0" encoding="UTF-8"?>\n' + ElementTree.tostring(rss, encoding='utf-8',
            xml_declaration=False))


@page.website_page('/news/(%s)' % SLUG_PATTERN)
class NewsPostHandler(NewsHandlerBase):

    def get(self, slug):
        post = self.db.query_one(
            'SELECT news_posts.*, users.username AS author_name FROM news_posts '
            'LEFT JOIN users ON users.id = news_posts.author_id WHERE slug = ?', (slug,))

        # staff can read drafts and scheduled posts before they go out, nobody else knows they exist:
        if post is None or (not is_public(post) and not self.has_access(page.ACCESS_MODERATOR)):
            raise tornado.web.HTTPError(404)

        older = newer = None
        if is_public(post):
            older = self.db.query_one(
                'SELECT title, slug FROM news_posts WHERE ' + PUBLIC +
                ' AND (published_at < ? OR (published_at = ? AND id < ?)) ORDER BY published_at DESC, id DESC LIMIT 1',
                (db.now(), post['published_at'], post['published_at'], post['id']))
            newer = self.db.query_one(
                'SELECT title, slug FROM news_posts WHERE ' + PUBLIC +
                ' AND (published_at > ? OR (published_at = ? AND id > ?)) ORDER BY published_at ASC, id ASC LIMIT 1',
                (db.now(), post['published_at'], post['published_at'], post['id']))

        self.render_page('news/post.html', post=post, older=older, newer=newer, public=is_public(post),
            post_status=display_status(post))


# Staff pages:

class StaffNewsHandlerBase(NewsHandlerBase):
    NavSection = 'staff'


@page.website_page('/staff/news')
class StaffNewsListHandler(StaffNewsHandlerBase):

    @page.require_access(page.ACCESS_MODERATOR)
    def get(self):
        posts = self.db.query(
            'SELECT news_posts.*, users.username AS author_name FROM news_posts '
            'LEFT JOIN users ON users.id = news_posts.author_id '
            "ORDER BY status = 'draft' DESC, COALESCE(published_at, updated_at) DESC, id DESC")
        self.render_page('news/staff_list.html', posts=posts, display_status=display_status,
            can_write=self.has_access(page.ACCESS_GAME_MASTER))


class NewsEditorHandlerBase(StaffNewsHandlerBase):
    """Shared by the new post and edit post pages."""

    def read_form(self):
        return dict(
            title=self.get_argument('title', '').strip(),
            slug=self.get_argument('slug', '').strip(),
            category=self.get_argument('category', ''),
            summary=self.get_argument('summary', '').strip(),
            body=self.get_argument('body', '').replace('\r\n', '\n').strip('\n'),
            cover_image=self.get_argument('cover_image', '').strip(),
            pinned=bool(self.get_argument('pinned', '')),
            publish_at=self.get_argument('publish_at', '').strip(),
        )

    def validate(self, form, action, post_id=None):
        errors = {}
        if not form['title']:
            errors['title'] = 'Give the post a title.'
        elif len(form['title']) > MAX_TITLE:
            errors['title'] = 'Keep the title under %d characters.' % MAX_TITLE

        if form['slug']:
            slug = slugify(form['slug'])
            if not slug:
                errors['slug'] = 'The slug needs some letters or numbers.'
            elif self.db.query_one('SELECT id FROM news_posts WHERE slug = ? AND id != ?', (slug, post_id or 0)):
                errors['slug'] = 'Another post already uses this slug.'

            form['slug'] = slug

        if form['category'] not in CATEGORY_NAMES:
            errors['category'] = 'Choose a category.'

        if not form['summary']:
            errors['summary'] = 'Write a short summary for the news list.'
        elif len(form['summary']) > MAX_SUMMARY:
            errors['summary'] = 'Keep the summary under %d characters.' % MAX_SUMMARY

        if not form['body'].strip():
            errors['body'] = 'The post needs some words.'
        elif len(form['body']) > MAX_BODY:
            errors['body'] = 'The post is too long.'

        if form['cover_image'] and (len(form['cover_image']) > MAX_COVER or
                                    not markup.is_safe_image(form['cover_image'])):
            errors['cover_image'] = 'Use an http(s) image URL or a /static/ path.'

        if action == 'schedule':
            publish_at = parse_datetime_input(form['publish_at'])
            if publish_at is None:
                errors['publish_at'] = 'Choose when the post goes out.'
            elif publish_at <= db.now():
                errors['publish_at'] = 'Choose a time in the future, or publish it now.'

        return errors

    def unique_slug(self, title, post_id=None):
        base = slugify(title) or 'post'
        slug = base
        suffix = 2
        while self.db.query_one('SELECT id FROM news_posts WHERE slug = ? AND id != ?', (slug, post_id or 0)):
            slug = '%s-%d' % (base[:MAX_SLUG - 6], suffix)
            suffix += 1

        return slug

    def render_editor(self, form, post=None, errors=None, preview=False):
        self.render_page('news/editor.html', form=form, post=post, errors=errors or {},
            preview=preview, post_status=display_status(post) if post else STATUS_DRAFT)

    def form_from_post(self, post):
        return dict(title=post['title'], slug=post['slug'], category=post['category'], summary=post['summary'],
            body=post['body'], cover_image=post['cover_image'], pinned=bool(post['pinned']),
            publish_at=datetime_input_value(post['publish_at'] if post['status'] == STATUS_SCHEDULED else None))

    def save(self, post=None):
        action = self.get_argument('action', 'draft')
        if action not in ('preview', 'draft', 'publish', 'schedule'):
            raise tornado.web.HTTPError(400)

        form = self.read_form()
        post_id = post['id'] if post else None
        if action == 'preview':
            self.render_editor(form, post, preview=True)
            return

        errors = self.validate(form, action, post_id)
        if errors:
            self.set_status(400)
            self.render_editor(form, post, errors)
            return

        now = db.now()
        # an existing post keeps its address unless it's changed by hand, so links to it keep working:
        slug = form['slug'] or (post['slug'] if post else self.unique_slug(form['title']))
        if action == 'publish':
            status, publish_at = STATUS_PUBLISHED, None
            # a post that's already out keeps its date when it's corrected:
            published_at = post['published_at'] if post and is_public(post) else now
        elif action == 'schedule':
            status = STATUS_SCHEDULED
            publish_at = published_at = parse_datetime_input(form['publish_at'])
        else:
            status, publish_at, published_at = STATUS_DRAFT, None, None

        values = (form['title'], slug, form['category'], form['summary'], form['body'], form['cover_image'],
            int(form['pinned']), status, publish_at, published_at, now)
        if post is None:
            post_id = self.db.insert(
                'INSERT INTO news_posts (title, slug, category, summary, body, cover_image, pinned, status, '
                'publish_at, published_at, updated_at, author_id, created_at) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                values + (self.current_user['id'], now))
        else:
            self.db.execute(
                'UPDATE news_posts SET title = ?, slug = ?, category = ?, summary = ?, body = ?, cover_image = ?, '
                'pinned = ?, status = ?, publish_at = ?, published_at = ?, updated_at = ? WHERE id = ?',
                values + (post_id,))

        self.flash({
            'publish': 'The post is published.',
            'schedule': 'The post is scheduled for %s.' % format_datetime(publish_at),
            'draft': 'The draft is saved.',
        }[action], 'success')
        self.redirect('/staff/news/%d/edit' % post_id)


@page.website_page('/staff/news/new')
class StaffNewsNewHandler(NewsEditorHandlerBase):

    @page.require_access(page.ACCESS_GAME_MASTER)
    def get(self):
        self.render_editor(dict(title='', slug='', category='announcement', summary='', body='', cover_image='',
            pinned=False, publish_at=''))

    @page.require_access(page.ACCESS_GAME_MASTER)
    def post(self):
        self.save()


@page.website_page('/staff/news/([0-9]+)/edit')
class StaffNewsEditHandler(NewsEditorHandlerBase):

    @page.require_access(page.ACCESS_GAME_MASTER)
    def get(self, post_id):
        post = self.find_post(post_id)
        self.render_editor(self.form_from_post(post), post)

    @page.require_access(page.ACCESS_GAME_MASTER)
    def post(self, post_id):
        self.save(self.find_post(post_id))


@page.website_page('/staff/news/preview')
class StaffNewsPreviewHandler(StaffNewsHandlerBase):
    """Renders markup for the editor's live preview, with the same rules as the published post."""

    @page.require_access(page.ACCESS_GAME_MASTER)
    def post(self):
        self.set_header('Content-Type', 'text/html; charset=UTF-8')
        self.set_header('X-Content-Type-Options', 'nosniff')
        self.write(markup.render(self.get_argument('body', '')[:MAX_BODY]))


@page.website_page('/staff/news/([0-9]+)/pin')
class StaffNewsPinHandler(StaffNewsHandlerBase):

    @page.require_access(page.ACCESS_GAME_MASTER)
    def post(self, post_id):
        post = self.find_post(post_id)
        pinned = not post['pinned']
        self.db.execute('UPDATE news_posts SET pinned = ?, updated_at = ? WHERE id = ?',
            (int(pinned), db.now(), post['id']))
        self.flash('"%s" is %s.' % (post['title'], 'pinned' if pinned else 'unpinned'), 'success')
        self.redirect('/staff/news')


@page.website_page('/staff/news/([0-9]+)/delete')
class StaffNewsDeleteHandler(StaffNewsHandlerBase):

    @page.require_access(page.ACCESS_GAME_MASTER)
    def get(self, post_id):
        self.render_page('news/delete.html', post=self.find_post(post_id))

    @page.require_access(page.ACCESS_GAME_MASTER)
    def post(self, post_id):
        post = self.find_post(post_id)
        self.db.execute('DELETE FROM news_posts WHERE id = ?', (post['id'],))
        self.flash('"%s" is deleted.' % post['title'], 'success')
        self.redirect('/staff/news')
