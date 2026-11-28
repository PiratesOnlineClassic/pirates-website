import os
import sys
import logging
import tornado.ioloop
import tornado.web

from tornado.options import parse_command_line, define, options
from pirates import config

define('config', default='config/config.json', help='Json config file to use')
define('local_config', default='config/local.json',
    help='Json config file with this server\'s secrets, merged over --config when it exists')

logger = logging.getLogger()


def main():
    parse_command_line()

    logger.info('Loading config file %s...' % options.config)
    config_object = config.ConfigFile.load_from_json_file(options.config)
    if options.local_config and os.path.exists(options.local_config):
        logger.info('Loading local config file %s...' % options.local_config)
        config_object = config_object.merged(config.ConfigFile.load_from_json_file(options.local_config))

    # Start website
    from pirates import server
    web_app = server.PiratesWebsiteApplication(config_object)
    web_app.listen(config_object.get_value('tornado.port', default=8888),
        xheaders=bool(config_object.get_value('tornado.xheaders', default=False)))

    # start background work, such as polling the game's status, right away
    # rather than when the first visitor arrives:
    from pirates import page
    page.run_start_hooks(web_app)
    tornado.ioloop.IOLoop.current().start()
    return 0

if __name__ == "__main__":
    sys.exit(main())
