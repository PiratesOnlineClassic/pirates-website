import os
import time
import logging
import tornado.web
import tornado.log
import xmlrpc.client

from tornado.options import define, options
from pirates import module, page, site


class PiratesWebsiteApplication(tornado.web.Application):
    logger = logging.getLogger()

    def __init__(self, config):
        self._config = config
        self.setup_logging()

        # Initialize Tornado
        self.logger.info('Loading %d pages...' % len(page.page_manager.pages))
        handlers = []
        for url in page.page_manager.pages:
            handler = page.page_manager.pages[url]
            handlers.append((url, handler))

        self.logger.info('Loading %d modules...' % len(module.module_manager.modules))
        settings = dict(
            cookie_secret=self.config.get_value('tornado.cookie_secret', default=''),
            template_path=os.path.join(os.path.dirname(__file__), "../templates"),
            static_path=os.path.join(os.path.dirname(__file__), "../static"),
            ui_modules=module.module_manager.modules,
            xsrf_cookies=True,
            login_url="/auth/login",
            default_handler_class=page.Website404Handler,
            **self.config.get_value('tornado.settings', default={})
        )

        tornado.web.Application.__init__(self, handlers, **settings)

        # TODO:
        # Initialize RPC connection
        #rpc_url = self.config.get_value('cluster.rpc_url', default=None)
        #if rpc_url is not None:
        #    self.logger.info('Connecting to %s...' % rpc_url)
        #    self.game_cluster = xmlrpc.client.ServerProxy(rpc_url)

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
            handler.setFormatter(logging.Formatter('[%(levelname)1.1s %(asctime)s %(module)s:%(lineno)d]%(end_color)s %(message)s'))
            self.logger.addHandler(handler)
