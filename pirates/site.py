import tornado.web

from pirates import page, module


class GameServerStats(object):

    def __init__(self):
        self.accounts_registered = 0
        self.users_online = 0

@page.website_page('/')
class HomePageHandler(page.WebsiteHandlerBase):

    async def get(self):
        self.render_page('index.html', game_stats=None)

@page.website_page('/download')
class DownloadPageHandler(page.WebsiteHandlerBase):

    @tornado.web.authenticated
    async def get(self):
        self.render_page('download.html')

@page.website_page('/team')
class TeamPageHandler(page.WebsiteHandlerBase):

    async def get(self):
        self.render_page('team.html')

@page.website_page('/help')
class HelpPageHandler(page.WebsiteHandlerBase):

    async def get(self):
        self.render_page('help.html')
