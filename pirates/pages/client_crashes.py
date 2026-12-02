"""Receive client tracebacks and let administrators review them."""

import json

import tornado.ioloop
import tornado.web

from pirates import db, page
from pirates.pages import accounts, staff, status

MAX_BODY_BYTES = 200 * 1024
MAX_TRACEBACK_LENGTH = 32000
MAX_REPORTS = 5000
REPORTS_PER_HOUR = 60
RETENTION_SECONDS = 90 * 86400
PAGE_SIZE = 25
FIELD_LIMITS = {'traceback': MAX_TRACEBACK_LENGTH, 'platform': 64,
                'python_version': 32, 'client_version': 64}

db.register_schema('client_crashes', [
    """
    CREATE TABLE client_crash_reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at INTEGER NOT NULL,
        traceback TEXT NOT NULL,
        platform TEXT NOT NULL,
        python_version TEXT NOT NULL,
        client_version TEXT NOT NULL,
        reviewed_at INTEGER,
        reviewed_by INTEGER REFERENCES users(id) ON DELETE SET NULL
    );
    CREATE INDEX client_crash_reports_created ON client_crash_reports(created_at);
    CREATE INDEX client_crash_reports_reviewed ON client_crash_reports(reviewed_at, id);
    """,
])


def prune_expired_reports(application):
    application.db.execute('DELETE FROM client_crash_reports WHERE created_at <= ?',
        (db.now() - RETENTION_SECONDS,))


@page.on_application_start
def start_crash_report_cleanup(application):
    prune_expired_reports(application)
    callback = tornado.ioloop.PeriodicCallback(lambda: prune_expired_reports(application), 24 * 3600 * 1000)
    application.crash_report_cleanup = callback
    callback.start()


def report_limiter(application):
    limiter = getattr(application, 'client_crash_limiter', None)
    if limiter is None:
        limiter = application.client_crash_limiter = accounts.RateLimiter(REPORTS_PER_HOUR, 3600)
    return limiter


@page.website_page('/api/client/crashes')
@tornado.web.stream_request_body
class ClientCrashReportHandler(page.WebsiteHandlerBase):
    def initialize(self):
        self._body = bytearray()

    def set_default_headers(self):
        self.set_header('Content-Type', 'application/json; charset=UTF-8')
        self.set_header('Cache-Control', 'no-store')
        self.set_header('X-Content-Type-Options', 'nosniff')

    def check_xsrf_cookie(self):
        # This endpoint uses no browser session or credentials.
        pass

    def write_error(self, status_code, **kwargs):
        self.finish({'success': False, 'error': self._reason})

    def prepare(self):
        self.request.connection.set_max_body_size(MAX_BODY_BYTES)
        if self.request.method != 'POST':
            return

        limiter = report_limiter(self.application)
        client_ip = self.request.remote_ip or 'unknown'
        if limiter.is_limited(client_ip):
            raise tornado.web.HTTPError(429)
        limiter.hit(client_ip)

        content_type = self.request.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
        if content_type != 'application/json':
            raise tornado.web.HTTPError(415)
        length = self.request.headers.get('Content-Length')
        if length is not None:
            try:
                length = int(length)
            except ValueError:
                raise tornado.web.HTTPError(400)
            if length < 0:
                raise tornado.web.HTTPError(400)
            if length > MAX_BODY_BYTES:
                raise tornado.web.HTTPError(413)

    def data_received(self, chunk):
        self._body.extend(chunk)

    def post(self):
        try:
            data = json.loads(self._body.decode('utf-8'))
        except (ValueError, UnicodeDecodeError, RecursionError):
            raise tornado.web.HTTPError(400)
        if not isinstance(data, dict) or set(data) != set(FIELD_LIMITS):
            raise tornado.web.HTTPError(400)
        for field, limit in FIELD_LIMITS.items():
            value = data[field]
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise tornado.web.HTTPError(400)
            try:
                value.encode('utf-8')
            except UnicodeEncodeError:
                raise tornado.web.HTTPError(400)

        with self.db.transaction():
            self.db.execute(
                'INSERT INTO client_crash_reports '
                '(created_at, traceback, platform, python_version, client_version) VALUES (?, ?, ?, ?, ?)',
                (db.now(), data['traceback'], data['platform'], data['python_version'], data['client_version']))
            self.db.execute(
                'DELETE FROM client_crash_reports WHERE id < '
                '(SELECT id FROM client_crash_reports ORDER BY id DESC LIMIT 1 OFFSET ?)', (MAX_REPORTS - 1,))
        self.set_status(201)
        self.finish({'success': True})


@page.website_page('/staff/crashes')
class ClientCrashQueueHandler(staff.StaffHandlerBase):
    @page.require_access(page.ACCESS_ADMIN)
    def get(self):
        report_status = self.get_query_argument('status', 'pending')
        if report_status not in ('pending', 'reviewed'):
            raise tornado.web.HTTPError(400)
        condition = 'reviewed_at IS NULL' if report_status == 'pending' else 'reviewed_at IS NOT NULL'
        total = self.db.query_one('SELECT COUNT(*) AS count FROM client_crash_reports WHERE ' + condition)['count']
        try:
            page_number = max(int(self.get_query_argument('page', '1')), 1)
        except ValueError:
            raise tornado.web.HTTPError(400)
        page_number = min(page_number, max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE))
        reports = self.db.query('SELECT * FROM client_crash_reports WHERE ' + condition +
            ' ORDER BY id DESC LIMIT ? OFFSET ?', (PAGE_SIZE, (page_number - 1) * PAGE_SIZE))
        self.set_header('Cache-Control', 'private, no-store')
        self.set_header('X-Robots-Tag', 'noindex')
        self.render_page('staff/crashes.html', reports=reports, report_status=report_status, total=total,
            page_number=page_number, has_more=page_number * PAGE_SIZE < total,
            format_timestamp=status.format_timestamp)


@page.website_page(r'/staff/crashes/([0-9]+)/review')
class ClientCrashReviewHandler(staff.StaffHandlerBase):
    @page.require_access(page.ACCESS_ADMIN)
    def post(self, report_id):
        try:
            report_id = int(report_id)
        except ValueError:
            raise tornado.web.HTTPError(404)
        if report_id > 2**63 - 1:
            raise tornado.web.HTTPError(404)
        with self.db.transaction():
            result = self.db.execute(
                'UPDATE client_crash_reports SET reviewed_at = ?, reviewed_by = ? '
                'WHERE id = ? AND reviewed_at IS NULL', (db.now(), self.current_user['id'], report_id))
            if not result.rowcount:
                raise tornado.web.HTTPError(404)
            staff.audit(self, 'crash.review', 'report %d' % report_id)
        self.flash('Crash report marked as reviewed.', 'success')
        self.redirect('/staff/crashes')
