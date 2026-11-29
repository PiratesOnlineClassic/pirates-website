import os
import time
import logging
import secrets
import tornado.web
import tornado.log

from pirates import db, module, page, pages


class PiratesStaticFileHandler(tornado.web.StaticFileHandler):
    """Gives .ico files the same Content-Type on every OS, whatever its mimetypes table says."""

    def get_content_type(self):
        if self.absolute_path.endswith('.ico'):
            return 'image/x-icon'

        return super().get_content_type()


class PiratesWebsiteApplication(tornado.web.Application):
    logger = logging.getLogger()

    def __init__(self, config, database=None):
        self._config = config
        self.setup_logging()

        # every section of the website registers it's pages and tables on import:
        pages.load_all()

        self.db = database or db.Database(self.config.get_value('database.path', default='data/website.db'))
        self.game_cluster = None

        cookie_secret = self.config.get_value('tornado.cookie_secret', default='')
        if not cookie_secret:
            self.logger.warning('No tornado.cookie_secret configured, sign ins will not survive a restart!')
            cookie_secret = secrets.token_hex(32)

        self.logger.info('Loading %d pages...' % len(page.page_manager.pages))
        handlers = []
        for url in page.page_manager.pages:
            handler = page.page_manager.pages[url]
            handlers.append((url, handler))

        self.logger.info('Loading %d modules...' % len(module.module_manager.modules))
        settings = dict(
            cookie_secret=cookie_secret,
            template_path=os.path.join(os.path.dirname(__file__), "../templates"),
            static_path=os.path.join(os.path.dirname(__file__), "../static"),
            static_handler_class=PiratesStaticFileHandler,
            ui_modules=module.module_manager.modules,
            xsrf_cookies=True,
            xsrf_cookie_kwargs=dict(httponly=True, samesite='Lax',
                secure=bool(self.config.get_value('tornado.secure_cookies', default=False))),
            login_url="/account/login",
            default_handler_class=page.Website404Handler,
            **self.config.get_value('tornado.settings', default={})
        )

        tornado.web.Application.__init__(self, handlers, **settings)

    @property
    def config(self):
        return self._config

    def setup_logging(self):
        # check if a log folder exists. if file logging is enabled and it does not. Create it
        log_path = self.config.get_value('logging.log_path', default='logs/')
        file_logging = self.config.get_value('logging.file_logging', default=False)
        if file_logging and not os.path.exists(log_path):
            os.mkdir(log_path)

        if file_logging:
            # Generate a log file path is a timestamp suffix
            ltime = time.localtime()
            suffix = '%02d%02d%02d_%02d%02d%02d' % (ltime[0] - 2000, ltime[1], ltime[2], ltime[3], ltime[4], ltime[5])
            log_file = 'serverlog-%s.log' % suffix
            log_path = '%s%s%s' % (log_path, os.sep, log_file)

            handler = logging.FileHandler(log_path)
            handler.setFormatter(logging.Formatter('[%(levelname)1.1s %(asctime)s %(module)s:%(lineno)d] %(message)s'))
            self.logger.addHandler(handler)
