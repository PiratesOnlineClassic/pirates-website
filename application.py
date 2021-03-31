import os
import sys
import logging
import tornado.ioloop
import tornado.web

from tornado.options import parse_command_line, define, options
from pirates import config

define('config', default='config/config.json', help='Json config file to use')

logger = logging.getLogger()


def main():
    parse_command_line()

    config_file = options.config

    logger.info('Loading config file %s...' % config_file)
    config_object = config.ConfigFile.load_from_json_file(config_file)

    # Start website
    from pirates import server
    web_app = server.PiratesWebsiteApplication(config_object)
    web_app.listen(config_object.get_value('tornado.port', default=8888))
    tornado.ioloop.IOLoop.current().start()
    return 0

if __name__ == "__main__":
    sys.exit(main())
