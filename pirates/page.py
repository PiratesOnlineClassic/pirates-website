import os
import logging
import tornado
import tornado.web


class WebsitePageManager(object):

    def __init__(self):
        self.pages = {}

    def add_page(self, page, url):
        self.pages[url] = page

page_manager = WebsitePageManager()


class WebsitePageDecorator(object):

    def __init__(self, url):
        self.url = url

    def __call__(self, handler):
        page_manager.add_page(handler, self.url)

website_page = WebsitePageDecorator


class WebsiteHandlerBase(tornado.web.RequestHandler):
    logger = logging.getLogger()
    SidebarEnabled = False

    @property
    def config(self):
        return self.application.config

    @property
    def game_cluster(self):
        return self.application.game_cluster

    def get_current_user(self):
        token = self.get_secure_cookie('user_token')
        return None #TODO

    def write_error(self, status_code, **kwargs):
        valid_errors = [404, 500]
        if status_code in valid_errors:
           self.render('error/%d.html' % status_code)
        else:
            self.render('error/404.html')

    def render_page(self, filename, **kwargs):
        file_path = os.path.join(self.application.settings['template_path'], filename)
        if not os.path.exists(file_path):
            self.logger.warning('Could not open template file \"%s\"', file_path)
            self.send_error(404)
            return

        game_notice = '' #TODO: Replace Parse
        self.render(filename, game_notice=game_notice, **kwargs)


class Website404Handler(WebsiteHandlerBase):

    def prepare(self):
        self.set_status(404)
