// Live preview for the staff news editor. The server renders the markup with the
// same rules as a published post, so the preview never trusts anything here.
document.addEventListener('DOMContentLoaded', function () {
    var body = document.getElementById('news-body');
    var title = document.getElementById('news-title');
    var preview = document.getElementById('news-preview');
    var heading = document.getElementById('news-preview-heading');
    if (!body || !preview || !window.fetch) {
        return;
    }

    var form = body.form;
    var timer = null;
    var latest = 0;

    function refresh() {
        var request = ++latest;
        var data = new URLSearchParams();
        data.append('_xsrf', form.elements._xsrf.value);
        data.append('body', body.value);
        fetch(body.getAttribute('data-preview-url'), {method: 'POST', body: data, credentials: 'same-origin'})
            .then(function (response) {
                return response.ok ? response.text() : Promise.reject(response.status);
            })
            .then(function (html) {
                // only show the newest render if replies arrive out of order:
                if (request === latest) {
                    preview.innerHTML = html;
                }
            })
            .catch(function () {});
    }

    body.addEventListener('input', function () {
        clearTimeout(timer);
        timer = setTimeout(refresh, 400);
    });

    if (title && heading) {
        title.addEventListener('input', function () {
            heading.textContent = title.value || 'Untitled post';
        });
    }
});
