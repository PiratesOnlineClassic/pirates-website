// The play page: copy buttons for the play token and launch commands, and a
// countdown to when the token expires.
document.addEventListener('DOMContentLoaded', function () {
    function copyText(text) {
        if (navigator.clipboard && window.isSecureContext) {
            return navigator.clipboard.writeText(text);
        }

        var field = document.createElement('textarea');
        field.value = text;
        field.setAttribute('readonly', '');
        field.style.position = 'absolute';
        field.style.left = '-9999px';
        document.body.appendChild(field);
        field.select();
        try {
            document.execCommand('copy');
        } finally {
            document.body.removeChild(field);
        }
        return Promise.resolve();
    }

    document.querySelectorAll('[data-copy]').forEach(function (button) {
        var label = button.textContent;
        button.addEventListener('click', function () {
            var source = document.getElementById(button.getAttribute('data-copy'));
            if (!source) {
                return;
            }

            copyText(source.textContent).then(function () {
                button.textContent = 'Copied!';
                button.classList.add('copied');
                setTimeout(function () {
                    button.textContent = label;
                    button.classList.remove('copied');
                }, 2000);
            });
        });
    });

    var expiry = document.querySelector('[data-expires]');
    if (expiry) {
        var expiresAt = parseInt(expiry.getAttribute('data-expires'), 10) * 1000;
        var update = function () {
            var left = Math.round((expiresAt - Date.now()) / 60000);
            if (left <= 0) {
                expiry.innerHTML = 'This token has expired. <a href="/play">Get a new token</a>.';
                return false;
            }

            expiry.firstChild.textContent = 'This token expires in ' + left + ' minute' + (left === 1 ? '' : 's') + '. ';
            return true;
        };
        if (update()) {
            var timer = setInterval(function () {
                if (!update()) {
                    clearInterval(timer);
                }
            }, 30000);
        }
    }
});
