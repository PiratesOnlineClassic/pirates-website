import tornado
import tornado.web


class SiteModuleManager(object):

    def __init__(self):
        self.modules = {}

    def add_module(self, module, name):
        self.modules[name] = module

module_manager = SiteModuleManager()


class SiteModuleDecorator(object):

    def __init__(self, name):
        self.name = name

    def __call__(self, module):
        module_manager.add_module(module, self.name)

knight_module = SiteModuleDecorator


class WebsiteModule(tornado.web.UIModule):
    """
    Base class for all Website Tornado modules
    """
