"""
Every module in this package is a section of the website. Importing a module
registers its handlers with page.website_page and its database tables with
db.register_schema, the server imports them all on start up.
"""

import importlib
import pkgutil


def load_all():
    modules = []
    for info in sorted(pkgutil.iter_modules(__path__), key=lambda info: info.name):
        modules.append(importlib.import_module('%s.%s' % (__name__, info.name)))

    return modules
