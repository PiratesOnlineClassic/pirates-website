import json
import tornado.web

from tornado import gen
from pirates import page


class RestfulHandler(page.WebsiteHandlerBase):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.response = dict()

    @gen.coroutine
    def prepare(self):
        if self.request.body:
            try:
                json_data = tornado.escape.json_decode(self.request.body)
                self.request.arguments.update(json_data)
            except ValueError:
                message = 'Unable to parse JSON.'
                self.send_error(400, message=message)

    def set_default_headers(self):
        return self.set_header('Content-Type', 'application/json')

    def write_error(self, status_code, **kwargs):
        if 'message' not in kwargs:
            if status_code == 405:
                kwargs['message'] = 'Invalid HTTP method.'
            else:
                kwargs['message'] = 'Unknown error.'

        self.build_response(code=status_code, message=kwargs['message'])
        self.write_json()

    def build_response(self, data=None, code=200, message='Success!'):
        self.response['code'] = code
        self.response['message'] = message
        if data:
            self.response['data'] = data

    def write_json(self):
        output = json.dumps(self.response)
        self.write(output)
