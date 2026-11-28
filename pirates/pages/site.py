import tornado.web

from pirates import page


@page.website_page('/')
class HomePageHandler(page.WebsiteHandlerBase):
    NavSection = 'home'

    def get(self):
        self.render_page('index.html', game_stats=None)

@page.website_page('/download')
class DownloadPageHandler(page.WebsiteHandlerBase):
    NavSection = 'download'

    def get(self):
        self.render_page('download.html')

@page.website_page('/team')
class TeamPageHandler(page.WebsiteHandlerBase):
    NavSection = 'team'

    def get(self):
        self.render_page('team.html')

@page.website_page('/help')
class HelpPageHandler(page.WebsiteHandlerBase):
    NavSection = 'help'

    def get(self):
        self.render_page('help.html')
