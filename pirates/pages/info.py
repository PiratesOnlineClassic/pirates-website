"""
The site's information pages: the rules, terms of service and privacy policy,
the hidden component style guide, and the root files crawlers and browsers
ask for (/robots.txt, /favicon.ico).
"""

import os

import tornado.web

from pirates import page


class InfoPageHandler(page.WebsiteHandlerBase):
    NavSection = ''
    Template = None

    def get(self):
        self.render_page(self.Template)


@page.website_page('/rules')
class RulesPageHandler(InfoPageHandler):
    Template = 'info/rules.html'


@page.website_page('/terms')
class TermsPageHandler(InfoPageHandler):
    Template = 'info/terms.html'


@page.website_page('/privacy')
class PrivacyPageHandler(InfoPageHandler):
    Template = 'info/privacy.html'


@page.website_page('/styleguide')
class StyleGuidePageHandler(page.WebsiteHandlerBase):
    """Every shared component on one page, for checking other pages against. Debug builds and staff only."""

    def get(self):
        if not (self.application.settings.get('debug') or self.has_access(page.ACCESS_MODERATOR)):
            raise tornado.web.HTTPError(404)

        self.set_header('X-Robots-Tag', 'noindex')
        self.render_page('info/styleguide.html')


class RootStaticFileHandler(page.WebsiteHandlerBase):
    """Serves one file from static/ at the site root, where crawlers and browsers look for it."""
    Filename = None
    ContentType = 'text/plain; charset=utf-8'

    def get(self):
        path = os.path.join(self.application.settings['static_path'], self.Filename)
        with open(path, 'rb') as handle:
            data = handle.read()

        self.set_header('Content-Type', self.ContentType)
        self.set_header('Cache-Control', 'public, max-age=86400')
        self.write(data)


@page.website_page('/robots.txt')
class RobotsFileHandler(RootStaticFileHandler):
    Filename = 'robots.txt'


@page.website_page('/favicon.ico')
class FaviconFileHandler(RootStaticFileHandler):
    Filename = 'favicon.ico'
    ContentType = 'image/x-icon'
